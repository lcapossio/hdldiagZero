#!/usr/bin/env python3
"""Validate an HDL block-diagram SVG for layout violations.

Author: Leonardo Capossio - bard0 design - hello@bard0.com
Year:   2026

Checks:
  1. CROSSING    - arrow paths passing through blocks they don't connect to
  2. SPACING     - parallel arrows closer than MIN_SPACING px (unreadable bundles)
  3. OVERLAP     - two arrow segments sharing the exact same route
  4. STUB        - arrows whose shaft is shorter than ~1.5x the arrowhead
  5. TEXT_BLOCK  - a block overlapping text that is not its own label
                   (TEXT_LEGEND: the legend card over diagram text)
  6. TEXT_ARROW  - an arrow passing through text that is not its own edge label
  7. TEXT_TEXT   - significant overlap between two separate text labels
  8. PORT        - two arrows attaching to the same block within MIN_PORT_SEP px
                   (i.e. effectively meeting at the same point)
  9. BITWIDTH    - an arrow longer than BITWIDTH_MIN_ARROW_LEN carrying no
                   label at all (no bitwidth or protocol name on the wire)
 10. DIAGONAL    - an arrow segment that is neither horizontal nor vertical.
                   The layout language is strictly orthogonal; diagonals are
                   always a routing bug.
 11. ENDPOINT    - an arrow start/end point is not attached to any block edge.
 12. PERPENDICULAR - an arrow endpoint touching a block must leave/enter
                   perpendicular to that block side, not run tangentially.
 13. LOOP        - a route loops away even though the connected ports are
                   collinear, facing each other, and have clear space.
 14. CANVAS_BOUNDS - a block, text label, or arrow extends past the SVG canvas
                   edge and is clipped by the viewBox.
 15. SELF_CROSSING - an arrow crosses, touches or doubles back over its own
                   path.

Warnings (reported, but never fail the run - these describe legal output that
is probably not what was meant):
  ARROW_CROSSING  - two wires cross each other.
  ARROW_NEAR_BLOCK - a wire passes within NEAR_BLOCK_GAP px of a block it
                   does not connect to, where it reads as part of the border.
  ISOLATED        - a block that no wire attaches to.

Exit code: 1 if there is at least one violation, else 0. Writes a structured
report to stdout that the calling agent can feed back into the next generation
pass.

Caveats:
  - Assumes a flat coordinate space (no nested <g transform="...">).
  - Path parser handles M/L/H/V/Z. Curves (C/Q/A) are sampled at endpoints only.
  - Block detection: rects the renderer marked `data-role="block"`. For SVGs
    from elsewhere it falls back to size (width >= 40, height >= 25) and skips
    ids prefixed group_/lane_/band_/legend_.
  - Text bbox width is estimated by summing per-glyph advance widths (Adobe AFM
    metrics for the Helvetica / Arial-class sans stack) at the element's
    font-size; height is the font-size. No hinting / kerning, but far closer
    than a fixed monospace ratio for proportional strings.
"""

import math
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from geometry import (
    collinear_overlap,
    rect_overlap_area,
    seg_rect_clip,
    segments_cross,
    text_box_width,
)
from gridmodel import ACCENT_LABEL_GAP

MIN_SPACING = 15.0       # px - parallel arrows closer than this are unreadable
MIN_OVERLAP = 8.0        # px - ignore only tiny endpoint/rounding coincidences
EDGE_TOLERANCE = 4.0     # px - endpoint within this distance of rect edge = connected
MIN_BLOCK_W = 40.0
MIN_BLOCK_H = 25.0
STUB_RATIO = 1.5         # shaft length must be >= STUB_RATIO * marker width
MIN_PORT_SEP = 12.0      # px - two arrow endpoints on the same block must be this far apart
DEFAULT_FONT_SIZE = 12.0
TEXT_LABEL_PROXIMITY = 12.0  # px - roughly one label font size from an arrow path
TEXT_TEXT_MIN_OVERLAP = 150.0 # px^2 - about one 12px text row of overlap
BITWIDTH_MIN_ARROW_LEN = 50.0  # px - arrows shorter than this are exempt from bitwidth check
LOOP_EXCESS = 10.0       # px - one small Manhattan nudge before calling a loop
CANVAS_BOUNDS_TOL = 2.0  # px - content within this of the canvas edge isn't clipped
CLEARANCE_SLACK = 1.0    # px - endpoint attachment slack on top of EDGE_TOLERANCE
NEAR_BLOCK_GAP = 6.0     # px - half the router's 12px clearance; closer reads as border

SVG_NS = "http://www.w3.org/2000/svg"
NS = {"svg": SVG_NS}

@dataclass
class Block:
    id: str
    label: str
    x: float
    y: float
    w: float
    h: float

    @property
    def rect(self):
        return (self.x, self.y, self.x + self.w, self.y + self.h)


@dataclass
class Arrow:
    id: str
    points: list
    marker_id: str | None = None
    stroke_width: float = 1.0
    # Block ids this edge connects, from data-from / data-to. Matching an
    # arrow to its blocks by substring instead - which is what the port checks
    # used to do - pairs 'dma' with 'edge_ic_to_dma2'.
    from_id: str = ""
    to_id: str = ""
    # data-net: members of one net share their trunk on purpose, so overlap,
    # spacing, crossing and shared-port checks do not apply between them.
    net: str = ""
    # False for a path that lifts the pen (a moveto to a new point) or has
    # curves, which parse_path reduces to chords: SELF_CROSSING cannot judge
    # it as one straight-segment wire.
    single: bool = True


def same_net(a, b):
    return bool(a.net) and a.net == b.net


def is_legend(arrow):
    """A swatch in the legend key, not a wire of the drawing.

    The renderer names them legend-arrow-<kind>; SVGs from elsewhere are
    matched by the same id prefix as legend blocks. A prefix, not a
    substring: edge ids are built from block ids, and an edge to a block
    named 'legend_src' is still a wire.
    """
    return arrow.id.lower().startswith("legend")


@dataclass
class Marker:
    id: str
    width: float
    height: float


@dataclass
class TextBox:
    text: str
    x1: float
    y1: float
    x2: float
    y2: float
    # Set from data-role / data-owner when the renderer marked the element.
    # Guessing ownership by proximity - which is all this could do before -
    # hands a label to whichever wire happens to pass nearest, so a dense
    # region could strip a wire of its own bitwidth label and blame the wire.
    role: str = ""
    owner: str = ""

    @property
    def rect(self):
        return (self.x1, self.y1, self.x2, self.y2)

    @property
    def cx(self):
        return (self.x1 + self.x2) / 2

    @property
    def cy(self):
        return (self.y1 + self.y2) / 2


def localname(tag):
    return tag.split("}", 1)[-1] if "}" in tag else tag


def find_label_for_rect(root, rect_elem, block):
    """Find a <text> element near the rect to use as a human-readable label."""
    cx = block.x + block.w / 2
    cy = block.y + block.h / 2
    best = None
    best_dist = float("inf")
    for t in root.iter():
        if localname(t.tag) != "text":
            continue
        try:
            tx = float(t.get("x", 0))
            ty = float(t.get("y", 0))
        except (TypeError, ValueError):
            continue
        if not (block.x - 5 <= tx <= block.x + block.w + 5):
            continue
        if not (block.y - 5 <= ty <= block.y + block.h + 5):
            continue
        d = math.hypot(tx - cx, ty - cy)
        if d < best_dist:
            best_dist = d
            best = (t.text or "").strip()
    return best or rect_elem.get("id", "")


_PATH_TOKEN = re.compile(r"[MLHVZmlhvzCcQqAaSsTt]|-?\d*\.?\d+(?:[eE][+-]?\d+)?")


def text_bbox(elem):
    """Estimate the bounding box of an SVG <text> element."""
    try:
        x = float(elem.get("x", 0))
        y = float(elem.get("y", 0))
    except (TypeError, ValueError):
        return None
    s = (elem.text or "").strip()
    if not s:
        return None
    fs = elem.get("font-size", "")
    font = DEFAULT_FONT_SIZE
    if fs:
        m = re.search(r"-?\d*\.?\d+", fs)
        if m:
            try:
                font = float(m.group(0))
            except ValueError:
                pass
    anchor = elem.get("text-anchor", "start")
    bold = (elem.get("font-weight", "") or "").strip() in {"600", "700", "800", "900", "bold"}
    mono = "monospace" in (elem.get("font-family", "") or "")
    width = text_box_width(s, font, bold=bold, mono=mono)
    # letter-spacing adds its amount after every glyph, so tracked text
    # (region headers, group labels, the title) runs past the plain estimate.
    m = re.search(r"-?\d*\.?\d+", elem.get("letter-spacing", "") or "")
    if m:
        width += float(m.group(0)) * len(s)
    height = font
    if anchor == "middle":
        x -= width / 2
    elif anchor == "end":
        x -= width
    # SVG text y is the baseline; bbox spans ~85% above and ~15% below.
    return TextBox(
        s, x, y - height * 0.85, x + width, y + height * 0.15,
        role=elem.get("data-role", "") or "",
        owner=elem.get("data-owner", "") or "",
    )


def parse_path(d, lifts=None):
    """Parse SVG path 'd' to a list of (x,y) waypoints. Curves -> endpoints only.

    When *lifts* is a list, the index of every point a moveto jumps to (away
    from the current point, after the first) is appended to it."""
    tokens = _PATH_TOKEN.findall(d)
    points = []
    cx = cy = 0.0
    sx = sy = 0.0
    cmd = None
    i = 0
    n = len(tokens)
    def take_num():
        nonlocal i
        v = float(tokens[i]); i += 1
        return v
    while i < n:
        t = tokens[i]
        if t.isalpha():
            cmd = t
            i += 1
            if cmd in "Zz":
                points.append((sx, sy))
                cx, cy = sx, sy
            continue
        if cmd is None:
            i += 1
            continue
        rel = cmd.islower()
        c = cmd.upper()
        if c == "M":
            x = take_num(); y = take_num()
            if rel and points:
                x += cx; y += cy
            if lifts is not None and points and (x, y) != (cx, cy):
                lifts.append(len(points))
            cx, cy = x, y
            sx, sy = cx, cy
            points.append((cx, cy))
            cmd = "l" if rel else "L"
        elif c == "L":
            x = take_num(); y = take_num()
            if rel:
                x += cx; y += cy
            cx, cy = x, y
            points.append((cx, cy))
        elif c == "H":
            x = take_num()
            if rel: x += cx
            cx = x
            points.append((cx, cy))
        elif c == "V":
            y = take_num()
            if rel: y += cy
            cy = y
            points.append((cx, cy))
        elif c == "C":
            take_num(); take_num(); take_num(); take_num()
            x = take_num(); y = take_num()
            if rel: x += cx; y += cy
            cx, cy = x, y
            points.append((cx, cy))
        elif c == "S" or c == "Q":
            take_num(); take_num()
            x = take_num(); y = take_num()
            if rel: x += cx; y += cy
            cx, cy = x, y
            points.append((cx, cy))
        elif c == "T":
            x = take_num(); y = take_num()
            if rel: x += cx; y += cy
            cx, cy = x, y
            points.append((cx, cy))
        elif c == "A":
            take_num(); take_num(); take_num(); take_num(); take_num()
            x = take_num(); y = take_num()
            if rel: x += cx; y += cy
            cx, cy = x, y
            points.append((cx, cy))
        else:
            i += 1
    return points


def parse_svg(path):
    tree = ET.parse(path)
    root = tree.getroot()

    # Build the set of elements that live inside support containers so we can
    # skip them when collecting blocks/arrows/texts. Marker arrowhead paths are
    # NOT real arrows; mask clearance rects are NOT real blocks; etc.
    support_descendants = set()
    for support in root.iter():
        if localname(support.tag) not in {"defs", "mask"}:
            continue
        for child in support.iter():
            support_descendants.add(id(child))

    markers = {}
    for m in root.iter():
        if localname(m.tag) != "marker":
            continue
        mid = m.get("id", "")
        try:
            mw = float(m.get("markerWidth", 0))
            mh = float(m.get("markerHeight", 0))
        except (TypeError, ValueError):
            continue
        markers[mid] = Marker(mid, mw, mh)

    # SVG canvas dimensions, used to skip background rects that span the whole
    # drawing.
    try:
        svg_w = float(root.get("width", 0))
        svg_h = float(root.get("height", 0))
    except (TypeError, ValueError):
        svg_w = svg_h = 0.0

    blocks = []
    for r in root.iter():
        if localname(r.tag) != "rect":
            continue
        if id(r) in support_descendants:
            continue
        try:
            x = float(r.get("x", 0))
            y = float(r.get("y", 0))
            w = float(r.get("width", 0))
            h = float(r.get("height", 0))
        except (TypeError, ValueError):
            continue
        bid = r.get("id", f"rect{len(blocks)}")
        role = r.get("data-role", "")
        if role:
            # The renderer says what this rect is. Trust it: matching on an id
            # prefix instead used to erase real blocks from validation entirely
            # whenever a design legitimately named one `lane_ctrl` or `band_sel`.
            if role != "block":
                continue
        else:
            if w < MIN_BLOCK_W or h < MIN_BLOCK_H:
                continue
            # Skip the canvas background rect (spans the full SVG).
            if svg_w and svg_h and w >= svg_w * 0.95 and h >= svg_h * 0.95:
                continue
            # Fallback for SVGs this renderer did not produce: hierarchical
            # group containers, clock-domain lane backgrounds and the legend
            # card are decorative, and edges are expected to cross them.
            if bid.startswith(("group_", "lane_", "band_", "legend_")):
                continue
        b = Block(bid, bid, x, y, w, h)
        b.label = find_label_for_rect(root, r, b)
        blocks.append(b)

    arrows = []
    for elem in root.iter():
        if id(elem) in support_descendants:
            continue
        tag = localname(elem.tag)
        marker_attr = elem.get("marker-end") or elem.get("marker-start") or ""
        m = re.search(r"url\(#([^)]+)\)", marker_attr)
        mid = m.group(1) if m else None
        sw = 1.0
        try:
            sw = float(elem.get("stroke-width", 1))
        except (TypeError, ValueError):
            pass
        if tag == "path":
            d = elem.get("d", "")
            lifts = []
            pts = parse_path(d, lifts)
            if len(pts) < 2:
                continue
            aid = elem.get("id", f"path{len(arrows)}")
            arrows.append(Arrow(
                aid, pts, mid, sw,
                from_id=elem.get("data-from", "") or "",
                to_id=elem.get("data-to", "") or "",
                net=elem.get("data-net", "") or "",
                single=not lifts and not re.search(r"[CcSsQqTtAa]", d),
            ))
        elif tag == "line":
            try:
                x1 = float(elem.get("x1", 0)); y1 = float(elem.get("y1", 0))
                x2 = float(elem.get("x2", 0)); y2 = float(elem.get("y2", 0))
            except (TypeError, ValueError):
                continue
            aid = elem.get("id", f"line{len(arrows)}")
            arrows.append(Arrow(aid, [(x1, y1), (x2, y2)], mid, sw))
        elif tag == "polyline":
            pts_attr = elem.get("points", "")
            nums = [float(n) for n in re.findall(r"-?\d*\.?\d+", pts_attr)]
            pts = list(zip(nums[0::2], nums[1::2]))
            if len(pts) < 2:
                continue
            aid = elem.get("id", f"polyline{len(arrows)}")
            arrows.append(Arrow(aid, pts, mid, sw))

    texts = []
    for t in root.iter():
        if localname(t.tag) != "text":
            continue
        if id(t) in support_descendants:
            continue
        bb = text_bbox(t)
        if bb is not None:
            texts.append(bb)

    return blocks, arrows, markers, texts, svg_w, svg_h


def segments(arrow):
    return list(zip(arrow.points, arrow.points[1:]))


def endpoint_on_rect(point, rect, tol=EDGE_TOLERANCE):
    px, py = point
    x1, y1, x2, y2 = rect
    near_left = abs(px - x1) <= tol
    near_right = abs(px - x2) <= tol
    near_top = abs(py - y1) <= tol
    near_bot = abs(py - y2) <= tol
    in_x = (x1 - tol) <= px <= (x2 + tol)
    in_y = (y1 - tol) <= py <= (y2 + tol)
    return ((near_left or near_right) and in_y) or ((near_top or near_bot) and in_x)


def endpoint_side(point, rect, tol=EDGE_TOLERANCE):
    """Return the nearest side name when `point` lies on a rect edge."""
    if not endpoint_on_rect(point, rect, tol):
        return None
    px, py = point
    x1, y1, x2, y2 = rect
    candidates = [
        ("left", abs(px - x1)),
        ("right", abs(px - x2)),
        ("top", abs(py - y1)),
        ("bottom", abs(py - y2)),
    ]
    side, dist = min(candidates, key=lambda item: item[1])
    return side if dist <= tol else None


def side_normal(side):
    return {
        "left": (-1.0, 0.0),
        "right": (1.0, 0.0),
        "top": (0.0, -1.0),
        "bottom": (0.0, 1.0),
    }[side]


def endpoint_block_side(point, blocks):
    for b in blocks:
        side = endpoint_side(point, b.rect)
        if side is not None:
            return b, side
    return None, None


def endpoint_block_side_candidates(point, blocks):
    candidates = []
    for b in blocks:
        side = endpoint_side(point, b.rect)
        if side is not None:
            candidates.append((b, side))
    return candidates


def check_floating_endpoints(blocks, arrows):
    """Every real arrow must begin and end on some block edge."""
    violations = []
    for a in arrows:
        if is_legend(a):
            continue
        for which, endpoint in (("start", a.points[0]), ("end", a.points[-1])):
            b, _side = endpoint_block_side(endpoint, blocks)
            if b is not None:
                continue
            violations.append(
                f"ENDPOINT: arrow '{a.id}' {which} endpoint "
                f"({endpoint[0]:.0f},{endpoint[1]:.0f}) is not attached to "
                f"any block edge. Move the endpoint onto the source/target "
                f"block boundary."
            )
    return violations


def wire_blocks(arrow, blocks):
    """Ids of the blocks a wire connects, one per end.

    The renderer names them in data-from / data-to; trust a name over
    geometry, or a wire ending within EDGE_TOLERANCE of a foreign block
    would count as attached to it and could run through it unreported. An
    end with no name, or a name that matches no block (SVGs from elsewhere),
    falls back to the blocks whose edge that end lies on.
    """
    ids = {b.id for b in blocks}
    out = set()
    for name, end in ((arrow.from_id, arrow.points[0]), (arrow.to_id, arrow.points[-1])):
        if name in ids:
            out.add(name)
        else:
            out.update(b.id for b in blocks if endpoint_on_rect(end, b.rect))
    return out


def check_self_crossings(arrows):
    """Report a wire that crosses, touches or doubles back over itself.

    Nothing else catches one: every other wire rule compares two different
    arrows, and a net member is exempt from them against its own trunk. A
    wire meeting its own path is never a better drawing - it could have
    turned at the meeting point - so it is a router bug or a stray
    waypoint, and it reads as a junction that is not there.
    """
    violations = []
    for a in arrows:
        if is_legend(a) or not a.single:
            continue
        p0, p1 = a.points[0], a.points[-1]
        if abs(p0[0] - p1[0]) + abs(p0[1] - p1[1]) < 1e-6:
            continue    # a closed outline, not a wire
        # A repeated waypoint draws nothing; dropping it keeps the wire's
        # real neighbours adjacent.
        segs = [s for s in segments(a)
                if abs(s[0][0] - s[1][0]) + abs(s[0][1] - s[1][1]) > 1e-6]
        hit = None
        for i, s1 in enumerate(segs):
            for j in range(i + 1, len(segs)):
                s2 = segs[j]
                if j == i + 1:
                    # Neighbours share a corner; they only collide by
                    # reversing along one line.
                    hit = reversal(s1, s2)
                elif all(is_axis(s) for s in (s1, s2)):
                    hit = axis_meet(s1, s2)
                else:
                    hit = any_meet(s1, s2)
                if hit is not None:
                    break
            if hit is not None:
                break
        if hit is not None:
            violations.append(
                f"SELF_CROSSING: arrow '{a.id}' runs into its own path near "
                f"({hit[0]:.0f},{hit[1]:.0f}): it crosses, touches or doubles "
                f"back over itself. With `route.points`, drop the waypoint "
                f"that turns back; otherwise report it as a router bug."
            )
    return violations


def is_axis(seg):
    return (abs(seg[0][0] - seg[1][0]) < 1e-6) or (abs(seg[0][1] - seg[1][1]) < 1e-6)


def reversal(s1, s2, min_len=0.5):
    """The shared corner when s2 turns straight back along s1 by at least
    *min_len* px, or None. Any slope."""
    (ax, ay), (bx, by) = s1
    cx, cy = s2[1]
    v1x, v1y, v2x, v2y = bx - ax, by - ay, cx - bx, cy - by
    n1, n2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
    if min(n1, n2) < min_len:
        return None
    if abs(v1x * v2y - v1y * v2x) > 1e-6 * n1 * n2:
        return None
    return (bx, by) if v1x * v2x + v1y * v2y < 0 else None


def any_meet(s1, s2, tol=1e-6):
    """A point two straight segments of any slope share (ends included), or
    None. Collinear segments meet at the middle of their overlap."""
    (ax, ay), (bx, by) = s1
    (cx, cy), (dx, dy) = s2
    rx, ry, sx, sy = bx - ax, by - ay, dx - cx, dy - cy
    den = rx * sy - ry * sx
    qx, qy = cx - ax, cy - ay
    if abs(den) < tol:
        if abs(qx * ry - qy * rx) > tol * max(1.0, abs(rx) + abs(ry)):
            return None    # parallel, apart
        rr = rx * rx + ry * ry
        if rr < tol:
            return None
        t0 = (qx * rx + qy * ry) / rr
        t1 = ((dx - ax) * rx + (dy - ay) * ry) / rr
        lo, hi = max(0.0, min(t0, t1)), min(1.0, max(t0, t1))
        if lo > hi + tol:
            return None
        t = (lo + hi) / 2
        return (ax + t * rx, ay + t * ry)
    t = (qx * sy - qy * sx) / den
    u = (qx * ry - qy * rx) / den
    if -tol <= t <= 1 + tol and -tol <= u <= 1 + tol:
        return (ax + t * rx, ay + t * ry)
    return None


def axis_meet(s1, s2, tol=1e-3):
    """A point two axis-aligned segments share (ends included), or None."""
    lo_x = max(min(s1[0][0], s1[1][0]), min(s2[0][0], s2[1][0]))
    hi_x = min(max(s1[0][0], s1[1][0]), max(s2[0][0], s2[1][0]))
    lo_y = max(min(s1[0][1], s1[1][1]), min(s2[0][1], s2[1][1]))
    hi_y = min(max(s1[0][1], s1[1][1]), max(s2[0][1], s2[1][1]))
    if lo_x <= hi_x + tol and lo_y <= hi_y + tol:
        return ((lo_x + hi_x) / 2, (lo_y + hi_y) / 2)
    return None


def check_crossings(blocks, arrows):
    violations = []
    for a in arrows:
        connected = wire_blocks(a, blocks)
        for seg in segments(a):
            for b in blocks:
                if b.id in connected:
                    continue
                if seg_rect_clip(seg, b.rect):
                    mx = (seg[0][0] + seg[1][0]) / 2
                    my = (seg[0][1] + seg[1][1]) / 2
                    violations.append(
                        f"CROSSING: arrow '{a.id}' passes through block "
                        f"'{b.label}' near ({mx:.0f},{my:.0f}). "
                        f"Reroute around block (which occupies "
                        f"x={b.x:.0f}..{b.x+b.w:.0f}, y={b.y:.0f}..{b.y+b.h:.0f})."
                    )
                    break
    return violations


def check_perpendicular_ports(blocks, arrows):
    """Block endpoints must use normal entry/exit stubs.

    Auto-routed edges do this naturally. Explicit `route.points` can bypass the
    router, so validate the final SVG shape: a wire on a left/right side must
    start or end horizontally; a wire on a top/bottom side must start or end
    vertically. The segment must also point away from the block interior.
    """
    violations = []
    for a in arrows:
        if is_legend(a):
            continue
        if len(a.points) < 2:
            continue
        checks = (
            ("start", a.points[0], a.points[1], "leave"),
            ("end", a.points[-1], a.points[-2], "enter"),
        )
        for which, endpoint, neighbor, verb in checks:
            candidates = endpoint_block_side_candidates(endpoint, blocks)
            if not candidates:
                continue
            endpoints = {a.from_id, a.to_id} - {""}
            if endpoints:
                id_matches = [(b, side) for b, side in candidates
                              if b.id in endpoints]
            else:
                id_matches = [(b, side) for b, side in candidates
                              if b.id.lower() in a.id.lower()]
            candidates = id_matches or candidates
            failures = []
            for b, side in candidates:
                nx, ny = side_normal(side)
                vx = neighbor[0] - endpoint[0]
                vy = neighbor[1] - endpoint[1]
                normal_dist = vx * nx + vy * ny
                tangent_dist = abs(vy) if nx else abs(vx)
                if tangent_dist <= EDGE_TOLERANCE and normal_dist > EDGE_TOLERANCE:
                    failures = []
                    break
                failures.append((b, side))
            if failures:
                b, side = failures[0]
                violations.append(
                    f"PERPENDICULAR: arrow '{a.id}' {which} endpoint on "
                    f"block '{b.label}' {side} side must {verb} "
                    f"perpendicular to the block. First/last segment is "
                    f"from ({endpoint[0]:.0f},{endpoint[1]:.0f}) to "
                    f"({neighbor[0]:.0f},{neighbor[1]:.0f})."
                )
    return violations


def direct_route_has_channel_conflict(direct, arrow, arrows, texts):
    for other in arrows:
        if (other is arrow or is_legend(other)
                or same_net(arrow, other)):
            # A straight member wire would run along its own net's trunk,
            # which is sharing, not a conflict.
            continue
        for seg in segments(other):
            if not is_parallel(direct, seg):
                continue
            if not projections_overlap(direct, seg):
                continue
            d = seg_distance(direct, seg)
            if d < MIN_SPACING:
                return True
    for t in texts:
        if seg_rect_clip(direct, t.rect):
            return True
    return False


def check_unnecessary_loops(blocks, arrows, texts):
    """Flag routes that detour when a clear straight port-to-port path exists.

    This is intentionally narrow: only collinear, face-to-face ports are checked.
    Non-collinear routes, same-side u-turns, paths blocked by another block,
    routes that would collide with another arrow lane, and paths that would
    pierce text are left to the normal router/other validators.
    """
    violations = []
    for a in arrows:
        if is_legend(a):
            continue
        if len(a.points) < 3:
            continue
        start = a.points[0]
        end = a.points[-1]
        sb, ss = endpoint_block_side(start, blocks)
        eb, es = endpoint_block_side(end, blocks)
        if sb is None or eb is None or sb.id == eb.id:
            continue

        horiz = (
            ((ss, es) == ("right", "left") and end[0] >= start[0])
            or ((ss, es) == ("left", "right") and end[0] <= start[0])
        )
        vert = (
            ((ss, es) == ("bottom", "top") and end[1] >= start[1])
            or ((ss, es) == ("top", "bottom") and end[1] <= start[1])
        )
        if horiz and abs(start[1] - end[1]) > EDGE_TOLERANCE:
            continue
        if vert and abs(start[0] - end[0]) > EDGE_TOLERANCE:
            continue
        if not (horiz or vert):
            continue

        direct = (start, end)
        blocked = False
        for b in blocks:
            if b.id in (sb.id, eb.id):
                continue
            if seg_rect_clip(direct, b.rect):
                blocked = True
                break
        if blocked:
            continue
        if direct_route_has_channel_conflict(direct, a, arrows, texts):
            continue

        direct_len = math.hypot(end[0] - start[0], end[1] - start[1])
        actual_len = path_length(a)
        if actual_len > direct_len + LOOP_EXCESS:
            violations.append(
                f"LOOP: arrow '{a.id}' detours {actual_len - direct_len:.0f}px "
                f"even though blocks '{sb.label}' and '{eb.label}' have a clear "
                f"direct {ss}-to-{es} connection. Use a direct route or remove "
                f"unnecessary waypoints."
            )
    return violations


def point_seg_dist(p, seg):
    (ax, ay), (bx, by) = seg
    px, py = p
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def seg_distance(s1, s2):
    return min(
        point_seg_dist(s1[0], s2),
        point_seg_dist(s1[1], s2),
        point_seg_dist(s2[0], s1),
        point_seg_dist(s2[1], s1),
    )


def seg_angle(seg):
    (ax, ay), (bx, by) = seg
    return math.degrees(math.atan2(by - ay, bx - ax)) % 180


def projections_overlap(s1, s2):
    """Do the two parallel segments share any along-axis overlap?"""
    a = seg_angle(s1)
    if abs(a - 90) < 5:
        a1, a2 = sorted([s1[0][1], s1[1][1]])
        b1, b2 = sorted([s2[0][1], s2[1][1]])
    else:
        a1, a2 = sorted([s1[0][0], s1[1][0]])
        b1, b2 = sorted([s2[0][0], s2[1][0]])
    return max(a1, b1) < min(a2, b2)


def is_parallel(s1, s2, angle_tol=5):
    a = abs(seg_angle(s1) - seg_angle(s2))
    return a < angle_tol or abs(a - 180) < angle_tol


def check_spacing(arrows):
    violations = []
    seen = set()
    for i, a in enumerate(arrows):
        for j, b in enumerate(arrows):
            if i >= j or same_net(a, b):
                continue
            for s1 in segments(a):
                for s2 in segments(b):
                    if not is_parallel(s1, s2):
                        continue
                    if not projections_overlap(s1, s2):
                        continue
                    d = seg_distance(s1, s2)
                    if 0 < d < MIN_SPACING:
                        key = (a.id, b.id)
                        if key in seen:
                            continue
                        seen.add(key)
                        mx = (s1[0][0] + s1[1][0]) / 2
                        my = (s1[0][1] + s1[1][1]) / 2
                        violations.append(
                            f"SPACING: arrows '{a.id}' and '{b.id}' run parallel "
                            f"only {d:.0f}px apart (min {MIN_SPACING:.0f}px) "
                            f"near ({mx:.0f},{my:.0f}). Increase separation or "
                            f"merge them into a single bus arrow."
                        )
    return violations


def segment_overlap(s1, s2):
    """Overlapping length of two collinear orthogonal segments, or None."""
    return collinear_overlap(s1, s2, min_len=MIN_OVERLAP)


def check_overlapping_segments(arrows):
    violations = []
    seen = set()
    for i, a in enumerate(arrows):
        if is_legend(a):
            continue
        for b in arrows[i + 1:]:
            if is_legend(b) or same_net(a, b):
                continue
            for s1 in segments(a):
                for s2 in segments(b):
                    overlap = segment_overlap(s1, s2)
                    if not overlap:
                        continue
                    key = (a.id, b.id)
                    if key in seen:
                        continue
                    seen.add(key)
                    length, mid = overlap
                    violations.append(
                        f"OVERLAP: arrows '{a.id}' and '{b.id}' share the "
                        f"same route for {length:.0f}px near "
                        f"({mid[0]:.0f},{mid[1]:.0f}). Move one route into "
                        f"a different gutter or add a non-overlapping detour."
                    )
    return violations


def path_length(arrow):
    total = 0.0
    for (x1, y1), (x2, y2) in segments(arrow):
        total += math.hypot(x2 - x1, y2 - y1)
    return total


def rects_overlap(r1, r2):
    x1a, y1a, x2a, y2a = r1
    x1b, y1b, x2b, y2b = r2
    return not (x2a <= x1b or x2b <= x1a or y2a <= y1b or y2b <= y1a)


def point_in_rect(px, py, rect):
    x1, y1, x2, y2 = rect
    return x1 <= px <= x2 and y1 <= py <= y2


def point_rect_dist(point, rect):
    px, py = point
    x1, y1, x2, y2 = rect
    dx = max(x1 - px, 0.0, px - x2)
    dy = max(y1 - py, 0.0, py - y2)
    return math.hypot(dx, dy)


def seg_rect_dist(seg, rect):
    if seg_rect_clip(seg, rect):
        return 0.0
    x1, y1, x2, y2 = rect
    corners = ((x1, y1), (x2, y1), (x2, y2), (x1, y2))
    return min(
        point_rect_dist(seg[0], rect),
        point_rect_dist(seg[1], rect),
        *(point_seg_dist(corner, seg) for corner in corners),
    )


def check_text_overlap(blocks, arrows, texts):
    """A block can overlap its own label; an arrow can pass through its own
    edge label. Anything else is a violation."""
    violations = []
    by_id = {b.id: b for b in blocks}
    for tb in texts:
        owner_block = by_id.get(tb.owner) if tb.role == "block-label" else None
        if owner_block is None and not tb.role:
            # Smallest block containing the text centroid, for SVGs whose text
            # carries no role at all. Text the renderer marked as anything but
            # a block label belongs to no block: a region header or group
            # label adopted this way was excused while a card hid it.
            for b in blocks:
                if point_in_rect(tb.cx, tb.cy, b.rect) and (
                    owner_block is None or (b.w * b.h) < (owner_block.w * owner_block.h)
                ):
                    owner_block = b
        owner_arrow_id = tb.owner if tb.role == "edge-label" else None
        if owner_arrow_id is None and tb.role != "block-label":
            best = TEXT_LABEL_PROXIMITY
            for a in arrows:
                for seg in segments(a):
                    d = seg_rect_dist(seg, tb.rect)
                    if d < best:
                        best = d
                        owner_arrow_id = a.id

        for b in blocks:
            if owner_block is not None and b.id == owner_block.id:
                continue
            if rects_overlap(tb.rect, b.rect):
                violations.append(
                    f"TEXT_BLOCK: block '{b.label}' (x={b.x:.0f}..{b.x+b.w:.0f}, "
                    f"y={b.y:.0f}..{b.y+b.h:.0f}) overlaps the text '{tb.text}' "
                    f"at ({tb.cx:.0f},{tb.cy:.0f}). Move the block or the text "
                    f"so they don't intersect."
                )
        for a in arrows:
            if a.id == owner_arrow_id:
                continue
            for seg in segments(a):
                if seg_rect_clip(seg, tb.rect):
                    violations.append(
                        f"TEXT_ARROW: arrow '{a.id}' passes through text "
                        f"'{tb.text}' at ({tb.cx:.0f},{tb.cy:.0f}). Reroute the "
                        f"arrow around the text, or move the text label to "
                        f"clear space."
                    )
                    break
    return violations


def check_text_text_overlap(texts):
    """Flag significant label collisions.

    Adjacent multi-line labels can have tiny estimated bbox overlaps because
    we do not have real font metrics. Only report overlaps with enough area to
    be visibly confusing.
    """
    violations = []
    for i, a in enumerate(texts):
        for b in texts[i + 1:]:
            area = rect_overlap_area(a.rect, b.rect)
            if area < TEXT_TEXT_MIN_OVERLAP:
                continue
            violations.append(
                f"TEXT_TEXT: text '{a.text}' at ({a.cx:.0f},{a.cy:.0f}) "
                f"overlaps text '{b.text}' at ({b.cx:.0f},{b.cy:.0f}) "
                f"(overlap area {area:.0f}px^2). Move one label with its "
                f"own spec field (`label.dx` / `label.dy`, band `label`, or "
                f"block `lines`) or suppress the duplicate header."
            )
    return violations


def check_port_separation(blocks, arrows):
    """Two arrow endpoints attached to the same block must be visibly distinct."""
    violations = []
    by_block = {}
    for a in arrows:
        for ep in (a.points[0], a.points[-1]):
            for b in blocks:
                if endpoint_on_rect(ep, b.rect):
                    by_block.setdefault(b.id, []).append((a.id, ep, b, a.net))
                    break
    seen = set()
    for bid, eps in by_block.items():
        for i in range(len(eps)):
            for j in range(i + 1, len(eps)):
                aid_i, p_i, bi, net_i = eps[i]
                aid_j, p_j, _, net_j = eps[j]
                if aid_i == aid_j or (net_i and net_i == net_j):
                    continue
                d = math.hypot(p_i[0] - p_j[0], p_i[1] - p_j[1])
                if d < MIN_PORT_SEP:
                    key = tuple(sorted([aid_i, aid_j])) + (bid,)
                    if key in seen:
                        continue
                    seen.add(key)
                    violations.append(
                        f"PORT: arrows '{aid_i}' and '{aid_j}' both attach to "
                        f"block '{bi.label}' only {d:.1f}px apart at "
                        f"({p_i[0]:.0f},{p_i[1]:.0f}) and "
                        f"({p_j[0]:.0f},{p_j[1]:.0f}) (min {MIN_PORT_SEP:.0f}px). "
                        f"Spread the connection points along the block edge."
                    )
    return violations


def arrow_midpoint(arrow):
    """Return (x,y) at half the path length along the arrow."""
    total = path_length(arrow)
    half = total / 2
    accum = 0.0
    for (x1, y1), (x2, y2) in segments(arrow):
        seg_len = math.hypot(x2 - x1, y2 - y1)
        if seg_len <= 0:
            continue
        if accum + seg_len >= half:
            t = (half - accum) / seg_len
            return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))
        accum += seg_len
    return arrow.points[0]


def check_bitwidth_labels(arrows, texts):
    """Each long arrow must have a text label (containing a digit) within
    TEXT_LABEL_PROXIMITY of its path. Short arrows and legend swatches
    (is_legend) are exempt."""
    violations = []
    arrow_owned_texts = {a.id: [] for a in arrows}
    for tb in texts:
        if tb.role == "block-label":
            continue
        owner_id = tb.owner if tb.role == "edge-label" else None
        if owner_id is None:
            best = TEXT_LABEL_PROXIMITY
            for a in arrows:
                for seg in segments(a):
                    d = seg_rect_dist(seg, tb.rect)
                    if d < best:
                        best = d
                        owner_id = a.id
        if owner_id in arrow_owned_texts:
            arrow_owned_texts[owner_id].append(tb.text)
    for a in arrows:
        if path_length(a) < BITWIDTH_MIN_ARROW_LEN:
            continue
        if is_legend(a):
            continue
        labels = arrow_owned_texts[a.id]
        if not any(t.strip() for t in labels):
            mx, my = arrow_midpoint(a)
            violations.append(
                f"BITWIDTH: arrow '{a.id}' has no label near its midpoint "
                f"(~{mx:.0f},{my:.0f}). Add a text label (bitwidth like '32' "
                f"or '[31:0]', or a protocol name like 'RGMII' / 'AXI-S 64b') "
                f"within {TEXT_LABEL_PROXIMITY:.0f}px of the arrow path."
            )
    return violations


def check_diagonal_arrows(arrows):
    """Every arrow segment must be horizontal or vertical. A segment that moves
    in both x and y is a diagonal - banned outright.

    Tolerance of 0.5px absorbs sub-pixel float drift from upstream coord
    computation without admitting visibly-diagonal segments."""
    violations = []
    seen = set()
    for a in arrows:
        if is_legend(a):
            continue
        for (x1, y1), (x2, y2) in segments(a):
            if abs(x1 - x2) > 0.5 and abs(y1 - y2) > 0.5:
                if a.id in seen:
                    break
                seen.add(a.id)
                violations.append(
                    f"DIAGONAL: arrow '{a.id}' has a diagonal segment from "
                    f"({x1:.0f},{y1:.0f}) to ({x2:.0f},{y2:.0f}). All wires "
                    f"must be strictly horizontal or vertical; insert an "
                    f"orthogonal bend."
                )
                break
    return violations


def check_stub_arrows(arrows, markers):
    violations = []
    for a in arrows:
        if is_legend(a):
            continue
        if not a.marker_id or a.marker_id not in markers:
            continue
        m = markers[a.marker_id]
        marker_px = m.width * a.stroke_width
        plen = path_length(a)
        if plen < marker_px * STUB_RATIO:
            violations.append(
                f"STUB: arrow '{a.id}' shaft is {plen:.0f}px but arrowhead is "
                f"~{marker_px:.0f}px wide. Move the source/target blocks farther "
                f"apart or reroute so the shaft is at least "
                f"{marker_px * STUB_RATIO:.0f}px."
            )
    return violations


def check_arrow_crossings(arrows):
    """Report wires that cross each other.

    Reported as a warning, not a violation: some topologies are genuinely
    non-planar and no router can draw them without a crossing. The router
    prices crossings heavily, so a crossing here means either the layout left
    it no channel or the diagram really needs one - both worth seeing, neither
    worth failing the run over.
    """
    warnings = []
    seen = set()
    for i, a in enumerate(arrows):
        if is_legend(a):
            continue
        for b in arrows[i + 1:]:
            if is_legend(b) or same_net(a, b):
                continue
            if (a.id, b.id) in seen:
                continue
            for s1 in segments(a):
                for s2 in segments(b):
                    pt = segments_cross(s1, s2)
                    if pt is None:
                        continue
                    seen.add((a.id, b.id))
                    warnings.append(
                        f"ARROW_CROSSING: arrows '{a.id}' and '{b.id}' cross "
                        f"at ({pt[0]:.0f},{pt[1]:.0f}). Reorder the blocks so "
                        f"the two wires run in different channels, or accept "
                        f"the crossing if the topology requires it."
                    )
                    break
                if (a.id, b.id) in seen:
                    break
    return warnings


def check_arrows_near_blocks(blocks, arrows):
    """Report wires passing closer than NEAR_BLOCK_GAP to a foreign block.

    The router keeps a 12px clearance, and only gives it up for a wire that
    has no channel that wide. A wire a few pixels off a block border it does
    not connect to is hard to tell from the border, and a wire in a seam
    between two blocks can vanish into both. A warning: the wire is legal and
    may be the only path, but the layout usually has a better answer. Running
    into a block is a CROSSING; this rule only covers the gap outside it.
    """
    warnings = []
    for a in arrows:
        if is_legend(a):
            continue
        connected = wire_blocks(a, blocks)
        for b in blocks:
            if b.id in connected:
                continue
            segs = segments(a)
            # A wire into the block (or along its border, which seg_rect_clip
            # counts as inside) is a CROSSING, reported there. One that only
            # touches a corner is the closest near miss there is: 0px.
            if any(seg_rect_clip(seg, b.rect) for seg in segs):
                continue
            near = [seg_rect_dist(seg, b.rect) for seg in segs]
            near = [g for g in near if g < NEAR_BLOCK_GAP - 1e-6]
            if near:
                warnings.append(
                    f"ARROW_NEAR_BLOCK: arrow '{a.id}' passes {min(near):.0f}px "
                    f"from block '{b.label}', which it does not connect to "
                    f"(the router keeps 12px). Widen the gutter it runs in, "
                    f"or move the blocks so it has a clear channel."
                )
    return warnings


def check_isolated_blocks(blocks, arrows):
    """Report blocks no wire touches.

    A block drawn with no connection reads as "this is not on the bus", which
    is a claim about the design. Usually it means an edge was dropped while
    fighting the layout, so it is worth surfacing - as a warning, since a
    legitimately standalone block (a PLL, a pad ring) does exist.
    """
    warnings = []
    for b in blocks:
        touched = False
        for a in arrows:
            if is_legend(a):
                continue
            for pt in (a.points[0], a.points[-1]):
                if endpoint_on_rect(pt, b.rect, tol=EDGE_TOLERANCE + CLEARANCE_SLACK):
                    touched = True
                    break
            if touched:
                break
        if not touched:
            warnings.append(
                f"ISOLATED: block '{b.label}' has no edge attached. Either "
                f"connect it or drop it - an unconnected block claims the "
                f"design does not connect it."
            )
    return warnings


# Text the renderer draws in the diagram itself, as opposed to the legend's
# own rows (which carry no role) and the title.
DIAGRAM_TEXT_ROLES = {"block-label", "edge-label", "region-header", "group-label",
                      "note"}


def parse_legend(path):
    """The legend card rects the renderer marked data-role="legend"."""
    cards = []
    for elem in ET.parse(path).getroot().iter():
        if localname(elem.tag) != "rect" or elem.get("data-role") != "legend":
            continue
        try:
            x, y = float(elem.get("x", 0)), float(elem.get("y", 0))
            w, h = float(elem.get("width", 0)), float(elem.get("height", 0))
        except (TypeError, ValueError):
            continue
        cards.append((x, y, x + w, y + h))
    return cards


def check_text_legend(texts, cards):
    """TEXT_LEGEND: diagram text the legend card is drawn over. The card is
    opaque and comes after the drawing, so whatever it overlaps is hidden.
    render.py widens the canvas past region headers, group labels and wire
    labels, and validate_spec keeps block labels inside their blocks, so
    this points at a block label that overflows (drawn with
    --skip-spec-check) or an SVG edited after rendering."""
    violations = []
    for t in texts:
        if t.role not in DIAGRAM_TEXT_ROLES:
            continue
        for card in cards:
            if rects_overlap(t.rect, card):
                violations.append(
                    f"TEXT_LEGEND: the legend card covers the text '{t.text}' at "
                    f"({t.cx:.0f},{t.cy:.0f}). render.py leaves room for region "
                    f"headers, group labels and wire labels, and validate_spec.py "
                    f"keeps block labels inside their blocks: shorten a block label "
                    f"that overflows, or render the spec again if the SVG was "
                    f"edited by hand."
                )
                break
    return violations


def parse_accents(path):
    """Accent bars by owning block: {owner: [(side, (x1, y1, x2, y2))]}."""
    accents = {}
    for elem in ET.parse(path).getroot().iter():
        if localname(elem.tag) != "rect" or elem.get("data-role") != "accent":
            continue
        try:
            x, y = float(elem.get("x", 0)), float(elem.get("y", 0))
            w, h = float(elem.get("width", 0)), float(elem.get("height", 0))
        except (TypeError, ValueError):
            continue
        accents.setdefault(elem.get("data-owner", ""), []).append(
            (elem.get("data-side", "?"), (x, y, x + w, y + h)))
    return accents


# validate_spec keeps ACCENT_LABEL_GAP on unrounded geometry; the SVG writes
# the bar to 0.1px and the text anchor to whole pixels, so allow 1px for that.
ACCENT_TEXT_MIN_GAP = ACCENT_LABEL_GAP - 1.0


def check_accent_text(texts, accents):
    """A block's own label must not touch the bar marking its clock domain,
    and every bar must have a real size (a zero or negative one is not drawn,
    so the block silently loses its domain)."""
    violations = []
    for owner, bars in accents.items():
        for side, (x1, y1, x2, y2) in bars:
            if x2 - x1 <= 0 or y2 - y1 <= 0:
                violations.append(
                    f"ACCENT_SIZE: block '{owner}' has a {x2 - x1:.0f}x{y2 - y1:.0f} "
                    f"accent bar on its {side} edge, which draws nothing."
                )
    for t in texts:
        if t.role != "block-label" or t.owner not in accents:
            continue
        box = (t.x1, t.y1, t.x2, t.y2)
        for side, bar in accents[t.owner]:
            dx = max(box[0] - bar[2], bar[0] - box[2])
            dy = max(box[1] - bar[3], bar[1] - box[3])
            gap = max(dx, dy)
            if gap < ACCENT_TEXT_MIN_GAP:
                violations.append(
                    f"ACCENT_TEXT: block '{t.owner}' label {t.text!r} is "
                    f"{gap:.1f}px from its {side} domain bar (needs "
                    f"{ACCENT_TEXT_MIN_GAP:.0f}px)."
                )
    return violations


def check_canvas_bounds(blocks, arrows, texts, svg_w, svg_h):
    """Flag any drawn primitive clipped by the canvas edge.

    The renderer must size the canvas to enclose every block, edge path, edge
    label, and group box; anything outside [0, svg_w] x [0, svg_h] is clipped by
    the viewBox. The other geometry rules only compare primitives to each other,
    so a canvas-sizing regression (e.g. an edge label placed below the last row)
    slips past them - this rule is the backstop."""
    violations = []
    if not (svg_w and svg_h):
        return violations
    t = CANVAS_BOUNDS_TOL

    def report(kind, ident, x1, y1, x2, y2):
        edges = []
        if x1 < -t:
            edges.append(f"left by {-x1:.0f}px")
        if y1 < -t:
            edges.append(f"top by {-y1:.0f}px")
        if x2 > svg_w + t:
            edges.append(f"right by {x2 - svg_w:.0f}px")
        if y2 > svg_h + t:
            edges.append(f"bottom by {y2 - svg_h:.0f}px")
        if edges:
            violations.append(
                f"CANVAS_BOUNDS: {kind} '{ident}' extends past the "
                f"{svg_w:.0f}x{svg_h:.0f} canvas ({', '.join(edges)}) and is "
                f"clipped. The renderer must grow the canvas to enclose it."
            )

    for b in blocks:
        report("block", b.id, b.x, b.y, b.x + b.w, b.y + b.h)
    for tb in texts:
        report("text", tb.text, tb.x1, tb.y1, tb.x2, tb.y2)
    for a in arrows:
        xs = [p[0] for p in a.points]
        ys = [p[1] for p in a.points]
        report("arrow", a.id, min(xs), min(ys), max(xs), max(ys))
    return violations


def main():
    if len(sys.argv) < 2:
        print("Usage: validate.py <svg-file>", file=sys.stderr)
        sys.exit(2)
    svg_path = sys.argv[1]
    blocks, arrows, markers, texts, svg_w, svg_h = parse_svg(svg_path)

    violations = []
    violations += check_crossings(blocks, arrows)
    violations += check_self_crossings(arrows)
    violations += check_spacing(arrows)
    violations += check_overlapping_segments(arrows)
    violations += check_stub_arrows(arrows, markers)
    violations += check_text_overlap(blocks, arrows, texts)
    violations += check_text_text_overlap(texts)
    violations += check_port_separation(blocks, arrows)
    violations += check_bitwidth_labels(arrows, texts)
    violations += check_diagonal_arrows(arrows)
    violations += check_floating_endpoints(blocks, arrows)
    violations += check_perpendicular_ports(blocks, arrows)
    violations += check_unnecessary_loops(blocks, arrows, texts)
    violations += check_canvas_bounds(blocks, arrows, texts, svg_w, svg_h)
    violations += check_accent_text(texts, parse_accents(svg_path))
    violations += check_text_legend(texts, parse_legend(svg_path))

    # Warnings describe output that is legal but probably not what was meant.
    # They never set the exit code: a non-planar topology cannot be drawn
    # without a crossing, and failing the run for one would push the caller
    # into hand-editing the SVG, which is exactly what this skill forbids.
    warnings = []
    warnings += check_arrow_crossings(arrows)
    warnings += check_arrows_near_blocks(blocks, arrows)
    warnings += check_isolated_blocks(blocks, arrows)

    summary = (
        f"{len(blocks)} blocks, {len(arrows)} arrows, "
        f"{len(markers)} markers, {len(texts)} texts"
    )
    if violations:
        print(f"FAIL: {summary}, {len(violations)} violations")
        for i, v in enumerate(violations, 1):
            print(f"  {i}. {v}")
    else:
        print(f"PASS: {summary}, 0 violations")
    if warnings:
        print(f"  {len(warnings)} warning(s) - legal output, but check them:")
        for i, w in enumerate(warnings, 1):
            print(f"    W{i}. {w}")
    sys.exit(1 if violations else 0)


if __name__ == "__main__":
    main()
