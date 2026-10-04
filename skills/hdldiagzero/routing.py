#!/usr/bin/env python3
"""Obstacle-aware orthogonal wire router.

Author: Leonardo Capossio - bard0 design - hello@bard0.com
Year:   2026

The skill's premise is that the renderer owns geometry so the model never has
to pick coordinates. A single-bend Manhattan route cannot honour that premise:
it has no idea what sits between its two endpoints, so any edge spanning an
occupied cell drives straight through a block and the spec author is pushed
into hand-written waypoints.

This router searches instead. It lays a lattice of lines down the free bands
between blocks - the drawing's natural wiring channels - and runs A* over it
from one port stub to the other, charging for length, corners, crossing an
already-routed wire, and running on top of one. Blocks are hard obstacles: a
move whose segment enters a block's interior simply does not exist in the
graph, so a route through a block is not something the search can return.

Everything here works in pre-title coordinates (the caller adds the title-bar
offset afterwards), matching the rest of the renderer.
"""

import bisect
import heapq
import itertools

from geometry import (
    EPS,
    collinear_overlap,
    inflate,
    on_segment,
    parallel_gap,
    path_length,
    seg_rect_clip,
    segments_cross,
    simplify_path,
)

# Kept between a wire and any block it does not terminate on. Large enough that
# a route never looks like it grazes a block, small enough to fit a lane in a
# default 120px gutter.
CLEARANCE = 12.0

# Search costs, in px-equivalents. Length is the base unit; a corner is worth
# about a quarter cell, crossing another wire about half a cell, and sharing a
# lane with one is worth more than any plausible detour - overlapping wires
# read as a single wire, which is a correctness problem, not an aesthetic one.
TURN_COST = 55.0
CROSS_COST = 110.0
SHARE_COST = 900.0
# Two wires running closer than this read as one bundle - the validator's
# SPACING rule draws the line at 15px, so the router aims comfortably past it.
NEAR_COST = 240.0
MIN_LANE_SEP = 20.0

# Sub-lanes placed across each free band. A band gets lines at these fractions
# of its width, so several wires can run down one gutter without touching.
BAND_FRACTIONS = (0.25, 0.5, 0.75)
MIN_BAND_W = 2 * CLEARANCE  # narrower bands cannot hold a wire at all

SIDE_DELTA = {
    "right": (1, 0),
    "left": (-1, 0),
    "bottom": (0, 1),
    "top": (0, -1),
}


def _axis_lines(obstacles, lo_bound, hi_bound, axis):
    """Candidate lattice lines along one axis.

    Every block edge coordinate splits the drawing into bands. Free bands get
    sub-lanes so parallel wires have somewhere to go; block interiors get their
    centre line, which is what a wire needs to reach a port on a top or bottom
    face. Moves that would actually enter a block are rejected later by the
    obstacle test, so an unusable line here costs nothing but a graph node.
    """
    i0, i1 = (0, 2) if axis == "x" else (1, 3)
    lines = set()
    edges = sorted({r[i0] for r in obstacles} | {r[i1] for r in obstacles})
    if not edges:
        return [lo_bound, hi_bound]
    for r in obstacles:
        lines.add((r[i0] + r[i1]) / 2.0)
    for a, b in itertools.pairwise(edges):
        if b - a < MIN_BAND_W:
            # Too narrow for a lane of its own, but the midpoint still costs
            # nothing and occasionally completes a channel.
            lines.add((a + b) / 2.0)
            continue
        for f in BAND_FRACTIONS:
            lines.add(a + (b - a) * f)
    # Outer ring: wires that have to go around everything need a lane outside
    # the block field on each side.
    lines.add(min(edges[0] - CLEARANCE * 2, lo_bound))
    lines.add(max(edges[-1] + CLEARANCE * 2, hi_bound))
    return sorted(lines)


class Lattice:
    """The wiring channels of one diagram, shared by every edge it routes."""

    def __init__(self, obstacles, bounds):
        self.blocks = [tuple(r) for r in obstacles]
        self.obstacles = [inflate(r, CLEARANCE) for r in obstacles]
        x0, y0, x1, y1 = bounds
        self.xs_base = _axis_lines(obstacles, x0, x1, "x")
        self.ys_base = _axis_lines(obstacles, y0, y1, "y")

    def blocked(self, seg, allow=()):
        """Is this segment inside any block it is not allowed to touch?

        `allow` names the wire's own two endpoint blocks. They are exempt from
        the *clearance halo* only: the port stub starts on the block face, so
        it necessarily begins inside the inflated rect and would otherwise be
        unroutable. The block itself is still solid. Exempting an endpoint
        block outright let a port-side hint send the wire straight back
        through the very block it had just left.
        """
        for i, r in enumerate(self.obstacles):
            if i in allow:
                # Deflated a hair so a segment running along the face counts as
                # outside; leaving tangentially is the PERPENDICULAR check's
                # business, not the obstacle test's.
                if seg_rect_clip(seg, inflate(self.blocks[i], -EPS)):
                    return True
                continue
            if seg_rect_clip(seg, r):
                return True
        return False


def _sorted_insert(values, extra):
    out = set(values)
    out.update(extra)
    return sorted(out)


def _nearest_index(values, v):
    best, best_d = 0, None
    for i, x in enumerate(values):
        d = abs(x - v)
        if best_d is None or d < best_d:
            best, best_d = i, d
    return best


def _stub_point(pt, side, rect):
    """First point outside the block: exactly CLEARANCE clear of its face.

    The stub is *not* snapped to an existing lattice line. Snapping was a bug:
    on a crowded side the nearest line could sit beyond a neighbouring block,
    so the wire left its port, ran tangentially along the neighbour's face and
    entered non-perpendicularly. Placing the stub at a fixed clearance and
    inserting that coordinate into the lattice keeps every port perpendicular
    and every first segment short.
    """
    dx, dy = SIDE_DELTA[side]
    x1, y1, x2, y2 = rect
    if dx > 0:
        return (x2 + CLEARANCE, pt[1])
    if dx < 0:
        return (x1 - CLEARANCE, pt[1])
    if dy > 0:
        return (pt[0], y2 + CLEARANCE)
    return (pt[0], y1 - CLEARANCE)


def _penalty(seg, routed_segments):
    """Cost of laying *seg* alongside the wires already routed."""
    cost = 0.0
    for other in routed_segments:
        overlap = collinear_overlap(seg, other, min_len=1.0)
        if overlap is not None:
            cost += SHARE_COST
            continue
        if segments_cross(seg, other) is not None:
            cost += CROSS_COST
            continue
        gap = parallel_gap(seg, other)
        if gap is not None and gap < MIN_LANE_SEP:
            cost += NEAR_COST
    return cost


def _astar(lattice, xs, ys, starts, goal, routed_segments, allow):
    """Shortest penalised orthogonal path from any of `starts` to `goal`.

    Several starts at zero cost is what grows a net: every node already on the
    net's tree is a free place to branch from."""
    gx, gy = goal
    nx, ny = len(xs), len(ys)

    def h(ix, iy):
        return abs(xs[ix] - xs[gx]) + abs(ys[iy] - ys[gy])

    # State carries the arrival direction so corners can be charged.
    best = {}
    heap = []
    for sx, sy in starts:
        state = (sx, sy, -1)
        best[state] = 0.0
        heap.append((h(sx, sy), 0.0, state, None))
    heapq.heapify(heap)
    came = {}
    seen = set()
    while heap:
        _, cost, state, parent = heapq.heappop(heap)
        if state in seen:
            continue
        seen.add(state)
        came[state] = parent
        ix, iy, d = state
        if (ix, iy) == (gx, gy):
            path = []
            cur = state
            while cur is not None:
                path.append((xs[cur[0]], ys[cur[1]]))
                cur = came[cur]
            return list(reversed(path))
        for nd, (stepx, stepy) in enumerate(((1, 0), (-1, 0), (0, 1), (0, -1))):
            jx, jy = ix + stepx, iy + stepy
            if not (0 <= jx < nx and 0 <= jy < ny):
                continue
            nstate = (jx, jy, nd)
            if nstate in seen:
                continue
            seg = ((xs[ix], ys[iy]), (xs[jx], ys[jy]))
            if lattice.blocked(seg, allow=allow):
                continue
            step = abs(seg[1][0] - seg[0][0]) + abs(seg[1][1] - seg[0][1])
            if step < EPS:
                continue
            ncost = cost + step + _penalty(seg, routed_segments)
            if d != -1 and nd != d:
                ncost += TURN_COST
            if ncost < best.get(nstate, float("inf")) - EPS:
                best[nstate] = ncost
                heapq.heappush(heap, (ncost + h(jx, jy), ncost, nstate, state))
    return None


def route_edge(lattice, from_pt, to_pt, from_side, to_side,
               from_rect, to_rect, from_idx, to_idx, routed_segments):
    """Route one wire, or return None when the lattice offers no path.

    The caller keeps ownership of the fallback: an unroutable edge should still
    be drawn (a diagram with one ugly wire beats a crash), and the validator
    will report whatever the fallback produced.
    """
    src = _stub_point(from_pt, from_side, from_rect)
    dst = _stub_point(to_pt, to_side, to_rect)
    xs = _sorted_insert(lattice.xs_base, (from_pt[0], to_pt[0], src[0], dst[0]))
    ys = _sorted_insert(lattice.ys_base, (from_pt[1], to_pt[1], src[1], dst[1]))

    start = (_nearest_index(xs, src[0]), _nearest_index(ys, src[1]))
    goal = (_nearest_index(xs, dst[0]), _nearest_index(ys, dst[1]))

    allow = {from_idx, to_idx}
    path = _astar(lattice, xs, ys, [start], goal, routed_segments, allow)
    if path is None:
        return None
    return simplify_path([from_pt] + path + [to_pt])


def _prefix_to(path, pt):
    """`path` from its start up to `pt`, which lies on it."""
    for i, seg in enumerate(itertools.pairwise(path)):
        if on_segment(pt, seg):
            return path[:i + 1] + [pt]
    return None


def _index_range(values, lo, hi):
    lo, hi = min(lo, hi), max(lo, hi)
    return range(bisect.bisect_left(values, lo - EPS), bisect.bisect_right(values, hi + EPS))


def route_branch(lattice, tree, to_pt, to_side, to_rect, from_idx, to_idx,
                 routed_segments):
    """Route one more member of a net off the net's existing tree.

    `tree` holds the full paths already drawn for the net, each starting at
    the shared source port. Every lattice node on them is a zero-cost start,
    so the new wire branches from wherever on the tree is cheapest and the
    shared part is drawn once. Returns (full_path, junction) - the full path
    runs from the source port along the tree to the junction and then on to
    the target - or None when the lattice offers no path.
    """
    dst = _stub_point(to_pt, to_side, to_rect)
    # The port itself (each path's first point) is not a branch point: a wire
    # leaving there would hug the source block's face.
    tree_pts = [p for path in tree for p in path[1:]]
    xs = _sorted_insert(lattice.xs_base, [p[0] for p in tree_pts] + [to_pt[0], dst[0]])
    ys = _sorted_insert(lattice.ys_base, [p[1] for p in tree_pts] + [to_pt[1], dst[1]])
    starts = set()
    for path in tree:
        for a, b in itertools.pairwise(path[1:]):
            for ix in _index_range(xs, a[0], b[0]):
                for iy in _index_range(ys, a[1], b[1]):
                    starts.add((ix, iy))
    if not starts:
        return None
    goal = (_nearest_index(xs, dst[0]), _nearest_index(ys, dst[1]))
    path = _astar(lattice, xs, ys, sorted(starts), goal, routed_segments,
                  {from_idx, to_idx})
    if path is None:
        return None
    junction = path[0]
    prefix = next(
        (pre for pre in (_prefix_to(t, junction) for t in tree) if pre), None
    )
    if prefix is None:
        return None
    return simplify_path(prefix + path[1:] + [to_pt]), junction


def route_all_edges(lattice, requests):
    """Route every edge, hardest first, so long wires claim channels early.

    Ordering by descending straight-line distance matters: a short edge that
    grabs the one clear lane through a crowded gutter forces the long edge into
    a detour around the whole drawing, which is exactly the failure the samples
    used to work around by hand.

    The tie-break is geometric, never the caller's index: routes already
    placed change what later routes cost, so ordering by list position would
    make the drawing depend on the order edges happen to appear in the spec.
    Results come back in the caller's order regardless.
    """

    def key(i):
        r = requests[i]
        span = (abs(r["from_pt"][0] - r["to_pt"][0])
                + abs(r["from_pt"][1] - r["to_pt"][1]))
        return (-span, r["from_pt"], r["to_pt"], r["from_side"], r["to_side"])

    order = sorted(range(len(requests)), key=key)
    # (segment, net) for every wire drawn so far. A net's own segments are
    # left out of its members' penalties: sharing them is the point.
    routed = []
    trees = {}
    results = [None] * len(requests)
    junctions = [None] * len(requests)
    for i in order:
        r = requests[i]
        net = r.get("net")
        others = [seg for seg, n in routed if net is None or n != net]
        pts = None
        if net is not None and trees.get(net):
            found = route_branch(
                lattice, trees[net], r["to_pt"], r["to_side"], r["to_rect"],
                r["from_idx"], r["to_idx"], others,
            )
            if found:
                pts, junctions[i] = found
                # Only the new branch is new wire; the shared prefix is
                # already in `routed`.
                k = next(k for k, seg in enumerate(itertools.pairwise(pts))
                         if on_segment(junctions[i], seg))
                branch = simplify_path([junctions[i], *pts[k + 1:]])
                routed.extend((seg, net) for seg in itertools.pairwise(branch))
        if pts is None:
            pts = route_edge(
                lattice, r["from_pt"], r["to_pt"], r["from_side"], r["to_side"],
                r["from_rect"], r["to_rect"], r["from_idx"], r["to_idx"],
                others,
            )
            if pts:
                routed.extend((seg, net) for seg in itertools.pairwise(pts))
        results[i] = pts
        if pts and net is not None:
            trees.setdefault(net, []).append(pts)
    return results, junctions


def route_cost_summary(points):
    """Length and corner count, for diagnostics."""
    return path_length(points), max(0, len(points) - 2)
