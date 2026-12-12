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
    is_horizontal,
    is_vertical,
    on_segment,
    parallel_gap,
    path_length,
    seg_rect_clip,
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
# Closest the outer ring lane comes to the left / top canvas edge: enough for
# half of the widest stroke (2.5px) to stay on the canvas.
RING_EDGE_PAD = 4.0

# Sub-lanes placed across each free band. A band gets lines at these fractions
# of its width, so several wires can run down one gutter without touching.
BAND_FRACTIONS = (0.25, 0.5, 0.75)
MIN_BAND_W = 2 * CLEARANCE  # narrower bands cannot hold a wire at all

# The clearances a wire is searched with, in order: the full halo, then, for a
# wire with no channel that wide, half of it, and last a gap still visible
# between the wire's stroke and a block border. Never zero: a wire run along a
# border is drawn on top of it and vanishes. validate.py's ARROW_NEAR_BLOCK
# warning reports wires closer than CLEARANCE / 2.
SEARCH_PADS = (CLEARANCE, CLEARANCE / 2, 3.0)

# How far a port's stub stays from a block ahead of it that the wire does
# not connect to (see _stub_point): just past the half-clearance retry, so
# that search can still leave the stub.
STUB_KEEP = SEARCH_PADS[1] + 1.0

# A bent wire's first and last segments must be longer than this to read as
# leaving / entering their block perpendicularly - validate.py's
# EDGE_TOLERANCE. Two staggered ports facing each other across a gap of
# twice this or less cannot both get one (see short_end).
MIN_END_SEGMENT = 4.0


# Search directions; a state's direction is an index into this.
DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1))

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
    # the block field on each side, a full lane separation beyond the port
    # stubs (which sit CLEARANCE off every face). Any closer and a second
    # wire on the ring is priced as hugging the stub lane, so the search
    # runs it along its own block's face instead. The canvas cannot grow left
    # or up. Where the full ring still lands on the canvas, it stays there:
    # separation decides whether wires validate, while a lane within a stroke
    # of the edge only shaves the stroke. Only where the ring would land off
    # the canvas (or under the title bar) does it come in, to RING_EDGE_PAD
    # off the edge - but never inside the blocks' clearance, or the wires
    # that need it become unroutable. The canvas grows right and down to fit
    # any path, so the high side needs no clamp.
    ring = CLEARANCE + MIN_LANE_SEP
    low = edges[0] - ring
    if low < lo_bound:
        low = min(lo_bound + RING_EDGE_PAD, edges[0] - CLEARANCE)
    lines.add(low)
    lines.add(edges[-1] + ring)
    return sorted(lines)


class Lattice:
    """The wiring channels of one diagram, shared by every edge it routes."""

    def __init__(self, obstacles, bounds):
        self.blocks = [tuple(r) for r in obstacles]
        self._halos = {}
        x0, y0, x1, y1 = bounds
        self.xs_base = _axis_lines(obstacles, x0, x1, "x")
        self.ys_base = _axis_lines(obstacles, y0, y1, "y")

    def blocked(self, seg, pad=CLEARANCE, own=None):
        """Is this segment inside a block's clearance halo (*pad* wide)?

        *pad* is CLEARANCE, or smaller in the cramped retries (SEARCH_PADS).
        `own` overrides the pad for the wire's own endpoint blocks (see
        _own_pads): they keep a halo too, or the search would run a wire
        along its own block's face and simplify_path would fold the stub into
        a zero-length end segment drawn on the border.
        """
        halos = self._halos.get(pad)
        if halos is None:
            halos = self._halos[pad] = [inflate(r, pad) for r in self.blocks]
        for i, r in enumerate(halos):
            if own and i in own:
                r = inflate(self.blocks[i], own[i])
            if seg_rect_clip(seg, r):
                return True
        return False


def _own_pads(lattice, src, dst, from_idx, to_idx):
    """Halo pads for a wire's own two endpoint blocks, by block index.

    An endpoint block keeps its halo, so the search cannot run a wire along
    its own block's face, but only CLEARANCE - EPS of it: each stub sits
    CLEARANCE off its face, on the halo's edge, and seg_rect_clip counts a
    segment lying along an edge as inside. Where a stub is closer than that -
    shortened between facing blocks (see _stub_point), or the other end's
    stub when the two blocks stand close - the halo shrinks for this wire
    only, just enough to keep both stubs outside it.
    """
    own = {}
    for idx in (from_idx, to_idx):
        x1, y1, x2, y2 = lattice.blocks[idx]
        pad = CLEARANCE - EPS
        for sx, sy in (src, dst):
            gap = max(x1 - sx, sx - x2, y1 - sy, sy - y2)
            pad = min(pad, gap - EPS)
        own[idx] = max(pad, -EPS)
    return own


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


def _stub_point(pt, side, rect, blocks=(), partner=None, partner_side=None):
    """First point outside the block: CLEARANCE clear of its face.

    The stub is *not* snapped to an existing lattice line. Snapping was a bug:
    on a crowded side the nearest line could sit beyond a neighbouring block,
    so the wire left its port, ran tangentially along the neighbour's face and
    entered non-perpendicularly. Placing the stub at a fixed clearance and
    inserting that coordinate into the lattice keeps every port perpendicular
    and every first segment short.

    A block in *blocks* standing ahead of the face (beyond it along the
    stub's direction) can shorten the stub:

    * *partner*, the block at the wire's other end, closer than two
      clearances and either squarely in front - its span across the face
      covers the port - or wired on the face looking back at this one
      (*partner_side* opposite *side*): the stub stops halfway across the
      gap. Two facing ports then bend on one line down the middle and both
      end segments keep the same length, instead of one stub reaching
      across the other's and leaving a 3px end. Both ends must agree: with
      the partner just past one port's line, only that end used to halve,
      the other stub landed beyond it, and every path into the port crossed
      the wire's own first run. A facing partner off the port's line is
      only halved toward while each half stays over MIN_END_SEGMENT: in a
      narrower gap the search can still go round, where halving could only
      draw ends too short to read as perpendicular. A partner off to the
      side on any other face is left to _own_pads. (Halving toward a
      facing partner far off the port's line can put a third wire in a
      gap others already use; keeping both full stubs there instead made
      them overshoot and detour. Neither rule wins on the stress specs.)
    * Any other block, squarely in front or off to the side, that the full
      stub would land closer than STUB_KEEP to (measured as its halo is):
      the stub stops STUB_KEEP short of it, or halfway when the gap is
      narrower than that - but only when that takes the stub farther from
      the block, and to an end of MIN_END_SEGMENT or less only when the
      full stub sits within the last search pad (SEARCH_PADS[-1]), where no
      search could leave it. Halving toward every nearby block put the
      stubs of unrelated wires leaving two facing blocks on one mid-gap
      line, where they overlapped; ignoring a block just off the port line
      left the stub inside its halo, with no way out; cutting the stub
      toward a block beside it gained no clearance and left an end too
      short to read as perpendicular.
    """
    dx, dy = SIDE_DELTA[side]
    x1, y1, x2, y2 = rect
    face = (x2 if dx > 0 else x1) if dx else (y2 if dy > 0 else y1)
    sign = dx or dy
    across = pt[1] if dx else pt[0]
    full = (face + sign * CLEARANCE, pt[1]) if dx else (pt[0], face + sign * CLEARANCE)
    partner = tuple(partner) if partner is not None else None
    facing = (partner_side is not None
              and SIDE_DELTA[partner_side] == (-dx, -dy))

    def gap_to(r, p):
        # Distance from point p to block r, as its halo measures it.
        return max(r[0] - p[0], p[0] - r[2], r[1] - p[1], p[1] - r[3])

    length = CLEARANCE
    for r in blocks:
        r = tuple(r)
        if r == tuple(rect):
            continue
        rx1, ry1, rx2, ry2 = r
        if dx:
            ahead = (rx1 - face) if dx > 0 else (face - rx2)
        else:
            ahead = (ry1 - face) if dy > 0 else (face - ry2)
        if ahead <= 0:
            continue
        if r == partner:
            lo, hi = (ry1, ry2) if dx else (rx1, rx2)
            covers = lo - EPS <= across <= hi + EPS
            # A facing partner off the port's line leaves room to go round;
            # halving pays only while each half still reads as perpendicular.
            roomy = ahead > 2 * MIN_END_SEGMENT + EPS
            if (covers or (facing and roomy)) and ahead < 2 * CLEARANCE - EPS:
                length = min(length, ahead / 2)
            continue
        off = gap_to(r, full)
        if off >= STUB_KEEP - EPS:
            continue
        cut = max(ahead / 2, ahead - STUB_KEEP)
        at = (face + sign * cut, pt[1]) if dx else (pt[0], face + sign * cut)
        if gap_to(r, at) <= off + EPS:
            continue    # beside the stub: shortening gains no clearance
        if cut <= MIN_END_SEGMENT + EPS and off > SEARCH_PADS[-1] + EPS:
            continue    # the last search can still leave the full stub
        length = min(length, cut)
    if dx:
        return (face + sign * length, pt[1])
    return (pt[0], face + sign * length)


def _step_crosses(seg, other):
    """Does the wire drawn along *seg* (from seg[0] to seg[1]) cross *other*?

    segments_cross() only counts a meeting strictly inside both segments,
    which is right for judging two whole wires. The search prices a wire one
    lattice step at a time, though, and every routed wire lies on lattice
    lines, so a crossing always lands on a node - the end of one step and the
    start of the next - and the strict test never charged one. Here the
    meeting point only has to be strictly inside *other*, and on *seg*
    after its start, up to and including its end: consecutive steps share
    nodes, so each crossing is counted once.
    """
    # `along`: the axis *seg* runs on, which *other* spans across at `at`.
    if is_horizontal(seg) and is_vertical(other):
        along, across = 0, 1
    elif is_vertical(seg) and is_horizontal(other):
        along, across = 1, 0
    else:
        return False
    at = other[0][along]
    o1, o2 = sorted((other[0][across], other[1][across]))
    if not (o1 + EPS < seg[0][across] < o2 - EPS):
        return False
    start, end = seg[0][along], seg[1][along]
    if end >= start:
        return start + EPS < at <= end + EPS
    return end - EPS <= at < start - EPS


def _penalty(seg, routed_segments):
    """Cost of laying *seg* alongside the wires already routed."""
    cost = 0.0
    for other in routed_segments:
        overlap = collinear_overlap(seg, other, min_len=1.0)
        if overlap is not None:
            cost += SHARE_COST
            continue
        if _step_crosses(seg, other):
            cost += CROSS_COST
            continue
        gap = parallel_gap(seg, other)
        if gap is not None and gap < MIN_LANE_SEP:
            cost += NEAR_COST
    return cost


def _astar(lattice, xs, ys, starts, goal, routed_segments, pad, own):
    """Shortest penalised orthogonal path from any of `starts` to `goal`.

    `starts` maps (ix, iy, direction) states to the cost already paid to reach
    them; direction -1 means the wire has no heading yet, so its first move is
    not a corner. Several starts is what grows a net: every node on the net's
    tree is a place to branch from, priced at what the wire costs to get there
    along the tree and heading the way the tree runs there, so turning off it
    is a corner like any other.

    Returns (points, start state), or None when no path exists."""
    gx, gy = goal
    nx, ny = len(xs), len(ys)

    def h(ix, iy):
        return abs(xs[ix] - xs[gx]) + abs(ys[iy] - ys[gy])

    # State carries the arrival direction so corners can be charged.
    best = {}
    heap = []
    for state, c0 in starts.items():
        best[state] = c0
        heap.append((c0 + h(state[0], state[1]), c0, state, None))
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
            cur = first = state
            while cur is not None:
                path.append((xs[cur[0]], ys[cur[1]]))
                first, cur = cur, came[cur]
            return list(reversed(path)), first
        for nd, (stepx, stepy) in enumerate(DIRS):
            jx, jy = ix + stepx, iy + stepy
            if not (0 <= jx < nx and 0 <= jy < ny):
                continue
            nstate = (jx, jy, nd)
            if nstate in seen:
                continue
            seg = ((xs[ix], ys[iy]), (xs[jx], ys[jy]))
            if lattice.blocked(seg, pad, own):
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
               from_rect, to_rect, from_idx, to_idx, routed_segments,
               pad=CLEARANCE):
    """Route one wire, or return None when the lattice offers no path.

    `pad` is the clearance to keep (see SEARCH_PADS). The caller keeps
    ownership of the last-resort fallback: an unroutable edge should still be
    drawn (a diagram with one ugly wire beats a crash), and the validator
    will report whatever the fallback produced.
    """
    src = _stub_point(from_pt, from_side, from_rect, lattice.blocks, to_rect, to_side)
    dst = _stub_point(to_pt, to_side, to_rect, lattice.blocks, from_rect, from_side)
    xs = _sorted_insert(lattice.xs_base, (from_pt[0], to_pt[0], src[0], dst[0]))
    ys = _sorted_insert(lattice.ys_base, (from_pt[1], to_pt[1], src[1], dst[1]))

    start = (_nearest_index(xs, src[0]), _nearest_index(ys, src[1]))
    goal = (_nearest_index(xs, dst[0]), _nearest_index(ys, dst[1]))

    own = _own_pads(lattice, src, dst, from_idx, to_idx)
    found = _astar(lattice, xs, ys, {(*start, -1): 0.0}, goal, routed_segments, pad, own)
    if found is None:
        return None
    return simplify_path([from_pt] + found[0] + [to_pt])


def _heading(a, b):
    """Index into DIRS of the orthogonal move from a to b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    if abs(dx) >= abs(dy):
        return 0 if dx > 0 else 1
    return 2 if dy > 0 else 3


def _near_target(pt, tree):
    """Is `pt` on the stretch of a tree path that enters its target block?

    A junction dot there reads as the new wire coming out of that block. Only
    the entry segment counts, and only its last 2 * CLEARANCE: in a narrow
    gutter every point is close to the target face, and the source's own stub
    there is still a fine place to branch."""
    for path in tree:
        end = path[-1]
        if (on_segment(pt, (path[-2], end))
                and abs(pt[0] - end[0]) + abs(pt[1] - end[1]) < 2 * CLEARANCE):
            return True
    return False


def _index_range(values, lo, hi):
    lo, hi = min(lo, hi), max(lo, hi)
    return range(bisect.bisect_left(values, lo - EPS), bisect.bisect_right(values, hi + EPS))


def _branch_starts(tree, xs, ys, avoid_targets):
    """Every lattice state on the tree a branch may leave from, with its cost.

    A state is a node plus the direction the tree runs there, priced at the
    length and corners along the tree from the source. Returns (starts,
    origin), origin naming the (tree path, segment) that priced each state.
    """
    starts = {}
    origin = {}
    for t, path in enumerate(tree):
        walked = 0.0
        for k, (a, b) in enumerate(itertools.pairwise(path)):
            heading = _heading(a, b)
            for ix in _index_range(xs, a[0], b[0]):
                for iy in _index_range(ys, a[1], b[1]):
                    along = walked + abs(xs[ix] - a[0]) + abs(ys[iy] - a[1])
                    # Not at the source port: the trunk's first segment must
                    # still read as leaving the block (MIN_END_SEGMENT). The
                    # source block's own halo (_own_pads) keeps a branch off
                    # its face; a CLEARANCE cut-off here instead hid the
                    # only junction where a stub is cut short by a block in
                    # front, and the member went round and crossed its own
                    # trunk to reach it.
                    if along < MIN_END_SEGMENT + EPS:
                        continue
                    if avoid_targets and _near_target((xs[ix], ys[iy]), tree):
                        continue
                    # k corners passed on the way. A node on corner k+1 is
                    # also a start of segment k+1, heading the new way.
                    state = (ix, iy, heading)
                    cost = along + TURN_COST * k
                    if cost < starts.get(state, float("inf")) - EPS:
                        starts[state] = cost
                        origin[state] = (t, k)
            walked += abs(b[0] - a[0]) + abs(b[1] - a[1])
    return starts, origin


def route_branch(lattice, tree, src, to_pt, to_side, to_rect, from_idx, to_idx,
                 routed_segments, from_side=None):
    """Route one more member of a net off the net's existing tree.

    `tree` holds the full paths already drawn for the net, each starting at
    the shared source port. Every lattice node on them is a start, priced at
    its length and corners along the tree from the source: the member pays for
    the whole wire it draws, shared part included, and only the penalties for
    crowding other wires are waived on the trunk. Starting every tree node at
    zero instead let a member run the full length of the trunk to save a few
    pixels of new wire, so a target beside the source went the long way round.

    Returns (full_path, junction, branch) - the full path runs from the source
    port along the tree to the junction and then on to the target, the branch
    is only the new part from the junction on - or None when the lattice
    offers no path.
    """
    dst = _stub_point(to_pt, to_side, to_rect, lattice.blocks,
                      lattice.blocks[from_idx], from_side)
    tree_pts = [p for path in tree for p in path]
    xs = _sorted_insert(lattice.xs_base, [p[0] for p in tree_pts] + [to_pt[0], dst[0]])
    ys = _sorted_insert(lattice.ys_base, [p[1] for p in tree_pts] + [to_pt[1], dst[1]])
    goal = (_nearest_index(xs, dst[0]), _nearest_index(ys, dst[1]))
    # Branch points away from other targets first; if that leaves none (a very
    # short tree), any point but the source port, so the member still joins
    # the tree with a dot instead of falling back to a wire of its own.
    for avoid_targets in (True, False):
        starts, origin = _branch_starts(tree, xs, ys, avoid_targets)
        if starts:
            break
    if not starts:
        return None
    own = _own_pads(lattice, src, dst, from_idx, to_idx)
    found = _astar(lattice, xs, ys, starts, goal, routed_segments, CLEARANCE, own)
    if found is None:
        return None
    path, first = found
    junction = path[0]
    t, k = origin[first]
    prefix = tree[t][:k + 1] + [junction]
    branch = simplify_path(path + [to_pt])
    return simplify_path(prefix + path[1:] + [to_pt]), junction, branch


def _hugs_foreign_block(lattice, pts, from_idx, to_idx):
    """Does the drawn wire come within CLEARANCE of a block it does not end on?

    Judged on the finished path rather than on the clearance it was searched
    with: a net member that branches off a squeezed trunk draws that trunk
    too, and a stub cut short by a block in front of it (_stub_point) sits
    close to that block whatever the search kept.
    """
    segs = list(itertools.pairwise(pts))
    for i, r in enumerate(lattice.blocks):
        if i in (from_idx, to_idx):
            continue
        halo = inflate(r, CLEARANCE - EPS)
        if any(seg_rect_clip(seg, halo) for seg in segs):
            return True
    return False


def short_end(pts):
    """Does a bent wire start or end with a segment too short to read as
    perpendicular to its block (MIN_END_SEGMENT or less)?

    The router only draws one where the blocks leave no room: two ports that
    do not line up, facing each other across a gap of 2 * MIN_END_SEGMENT
    or less, where the stubs meet halfway (_stub_point).
    """
    if len(pts) < 3:
        return False
    return any(
        abs(a[0] - b[0]) + abs(a[1] - b[1]) <= MIN_END_SEGMENT + EPS
        for a, b in ((pts[0], pts[1]), (pts[-1], pts[-2]))
    )


def route_all_edges(lattice, requests, fixed=()):
    """Route every edge, hardest first, so long wires claim channels early.

    Ordering by descending straight-line distance matters: a short edge that
    grabs the one clear lane through a crowded gutter forces the long edge into
    a detour around the whole drawing, which is exactly the failure the samples
    used to work around by hand.

    The tie-break is geometric, never the caller's index: routes already
    placed change what later routes cost, so ordering by list position would
    make the drawing depend on the order edges happen to appear in the spec.
    Results come back in the caller's order regardless.

    `fixed` holds wires the search does not place (hand-written waypoints,
    `direct` routes) as point lists. They are drawn all the same, so every
    search is priced against them like any other routed wire.

    A wire with no clear channel is searched again with smaller clearances
    (SEARCH_PADS). Blocks are hard obstacles and clearance is a preference,
    so a wire squeezed past a block beats the caller's last resort, which
    knows nothing of blocks. `cramped[i]` marks every wire drawn closer than
    CLEARANCE to a block it does not end on (_hugs_foreign_block). A request
    left None had no path even then.

    Returns (results, junctions, cramped), each in the caller's order.
    """

    def key(i):
        r = requests[i]
        span = (abs(r["from_pt"][0] - r["to_pt"][0])
                + abs(r["from_pt"][1] - r["to_pt"][1]))
        return (-span, r["from_pt"], r["to_pt"], r["from_side"], r["to_side"])

    order = sorted(range(len(requests)), key=key)
    # (segment, net) for every wire drawn so far. A branch is priced against
    # all of them, its own net included: the tree is shared through the
    # search's starts, and new wire laid on top of it, crossing it or hugging
    # it is a branch that should have left the tree further along. Only a
    # member that falls back to a wire of its own is let off its net's
    # segments, since from the shared port it has to run beside them.
    routed = [(seg, None) for path in fixed for seg in itertools.pairwise(path)]
    trees = {}
    # The source stub each net's trunk was drawn from. It depends on the
    # first member's target (_stub_point's partner), so a later member must
    # not recompute it for its own: its own-block halos (_own_pads) would
    # then be cut to a stub the trunk does not use, swallow the real one,
    # and the member would hairpin back across its own trunk.
    trunk_stubs = {}
    results = [None] * len(requests)
    junctions = [None] * len(requests)
    cramped = [False] * len(requests)
    for i in order:
        r = requests[i]
        net = r.get("net")
        others = [seg for seg, n in routed if net is None or n != net]
        pts = None
        if net is not None and trees.get(net):
            found = route_branch(
                lattice, trees[net], trunk_stubs[net], r["to_pt"], r["to_side"], r["to_rect"],
                r["from_idx"], r["to_idx"], [seg for seg, _ in routed],
                from_side=r["from_side"],
            )
            if found:
                # Only the branch is new wire; the shared prefix is already
                # in `routed`.
                pts, junctions[i], branch = found
                routed.extend((seg, net) for seg in itertools.pairwise(branch))
        for pad in SEARCH_PADS:
            if pts is not None:
                break
            pts = route_edge(
                lattice, r["from_pt"], r["to_pt"], r["from_side"], r["to_side"],
                r["from_rect"], r["to_rect"], r["from_idx"], r["to_idx"],
                others, pad,
            )
            if pts:
                routed.extend((seg, net) for seg in itertools.pairwise(pts))
        results[i] = pts
        if pts:
            cramped[i] = _hugs_foreign_block(lattice, pts, r["from_idx"], r["to_idx"])
        if pts and net is not None:
            if net not in trunk_stubs:
                trunk_stubs[net] = _stub_point(r["from_pt"], r["from_side"],
                                               r["from_rect"], lattice.blocks,
                                               r["to_rect"], r["to_side"])
            trees.setdefault(net, []).append(pts)

    return results, junctions, cramped


def route_cost_summary(points):
    """Length and corner count, for diagnostics."""
    return path_length(points), max(0, len(points) - 2)
