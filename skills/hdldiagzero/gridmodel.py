"""Grid placement model: where a block lands and what text it draws.

Author: Leonardo Capossio - bard0 design - hello@bard0.com
Year:   2026

render.py draws from this and validate_spec.py predicts from it. Keeping the
cell arithmetic and the label rows in one module is what lets the spec
validator tell an author their blocks will overlap or their label will not fit
*before* anything is rendered - it is computing the same geometry the renderer
will.
"""

DEFAULT_GRID = {
    "cell_w": 220, "cell_h": 90, "gutter_x": 120, "gutter_y": 70, "margin": 36,
}


def grid_of(spec):
    g = dict(DEFAULT_GRID)
    g.update(spec.get("grid", {}))
    return g


# Lanes and bands (regions) are tinted rects behind the blocks. Along the axis
# they span (rows -> y, cols -> x) each reaches REGION_PAD_BEFORE past its
# first cell, for its header, and REGION_PAD_AFTER past its last.
REGION_PAD_BEFORE = 30
REGION_PAD_AFTER = 14
# At most this many tints may stack at one point. Every tint darkens or
# lightens the canvas, and text crossing the edge of a stack must read on the
# bare canvas and on the stack alike: three tints of the most extreme colour
# still leave an ink that clears 4.5:1 on both (6.1:1 in dark, 8.8:1 in
# light), four as little as 4.53:1, and five white lanes on the dark canvas
# 3.5:1. Three keeps a margin over the hard limit of four.
MAX_REGION_DEPTH = 3


def region_span(g, info):
    """("rows", y1, y2) or ("cols", x1, x2): where a region reaches along the
    axis it spans, y measured from the top of the grid (the renderer adds the
    title above). None when it names no rows or cols."""
    for axis, cell, gutter in (("rows", "cell_h", "gutter_y"),
                               ("cols", "cell_w", "gutter_x")):
        cells = info.get(axis) or []
        if cells:
            pitch = g[cell] + g[gutter]
            lo = g["margin"] + min(cells) * pitch - REGION_PAD_BEFORE
            hi = g["margin"] + max(cells) * pitch + g[cell] + REGION_PAD_AFTER
            return axis, lo, hi
    return None


def region_depth(g, infos):
    """The most region tints stacked at any one point.

    A row region spans the grid's width and a column region its height, so
    within the grid every row region crosses every column region: the
    deepest point is the deepest pile of row regions plus the deepest pile
    of column regions. That is an upper bound: a region placed past the
    blocks is counted as crossing even where the drawing ends first.
    Regions that only touch edge to edge do not stack."""
    spans = {"rows": [], "cols": []}
    for info in infos:
        span = region_span(g, info)
        if span:
            spans[span[0]].append(span[1:])
    depth = 0
    for intervals in spans.values():
        ends = sorted([(lo, 1) for lo, _ in intervals] + [(hi, -1) for _, hi in intervals])
        pile = most = 0
        for _, step in ends:  # an end sorts before a start at the same place
            pile += step
            most = max(most, pile)
        depth += most
    return depth


def block_rect(g, b):
    x = g["margin"] + b["col"] * (g["cell_w"] + g["gutter_x"])
    y = g["margin"] + b["row"] * (g["cell_h"] + g["gutter_y"])
    w = b.get("w", g["cell_w"])
    h = b.get("h", g["cell_h"])
    return x, y, w, h


def block_label_layout(b):
    """The text rows a block will draw, as (text, font_size, bold, mono).

    The renderer and validate_spec.py both need this: one to draw the rows,
    the other to tell the author *before* rendering that a label will not fit
    inside the block. Deriving it twice is how the two drift apart.
    """
    mono = bool(b.get("mono"))
    if b.get("lines"):
        lines = [str(line) for line in b["lines"]]
        font = 17 if len(lines) == 2 else 14
        return [(line, font, i == 0, mono and i == 0) for i, line in enumerate(lines)]
    label = str(b.get("label", b["id"]))
    sublabel = b.get("sublabel")
    if sublabel:
        return [(label, 18, True, mono), (str(sublabel), 15, False, False)]
    return [(label, 18, True, mono)]


def block_label_rows(b, x, y, w, h):
    """Where each label row lands: (text, font, bold, mono, cx, baseline).

    The renderer draws exactly these; validate_spec.py boxes them to keep the
    text clear of the block's own accent bars."""
    rows = block_label_layout(b)
    cx = x + w / 2
    if b.get("lines"):
        step = 17 if len(rows) == 2 else 15
        start = y + h / 2 - step * (len(rows) - 1) / 2 + 5
        baselines = [start + i * step for i in range(len(rows))]
    elif len(rows) == 2:
        baselines = [y + h / 2 - 2, y + h / 2 + 14]
    else:
        baselines = [y + h / 2 + 5]
    return [row + (cx, base) for row, base in zip(rows, baselines)]


# A card's clock domain is a bar drawn inside one of its edges.
ACCENT_BAR_W = 4        # px thick
ACCENT_BAR_INSET = 2    # px from the card edge
ACCENT_BAR_END = 12     # px kept clear of the rounded corners, at most
ACCENT_LABEL_GAP = 2.0  # px a block's label keeps from its own bars


def accent_sides(b, roles):
    """The faces a block draws a bar on, in the order its colours come.

    A role block or a single-domain block has one bar, down the left edge. A
    crossing block has one per clock: `domain` on the face opposite
    `cdc_side`, `domain_b` on `cdc_side`, so the bars say which face belongs
    to which clock."""
    if b.get("role") in roles or (b.get("domain") and not b.get("domain_b")):
        return ["left"]
    if b.get("domain_b"):
        side_b = cdc_side_of(b)
        return [OPPOSITE_SIDE[side_b], side_b]
    return []


OPPOSITE_SIDE = {"right": "left", "left": "right", "top": "bottom", "bottom": "top"}


def side_name(value):
    """`value` when it names a face, else None. A spec can carry anything in
    a side field (a list, a number); a lookup keyed on it must not raise."""
    return value if isinstance(value, str) and value in OPPOSITE_SIDE else None


def cdc_side_of(block):
    """The face a crossing block draws its `domain_b` bar on: `cdc_side`,
    or right when that is unset or not a face."""
    return side_name(block.get("cdc_side")) or "right"


def cdc_face(block, other, edge=None):
    """The face of a crossing block that a wire to `other` must use, or None.

    A crossing block (`domain_b` set) draws one clock bar on `cdc_side` and
    the other on the face opposite, so each of those faces belongs to one
    clock. A wire carries the clock the two ends share, and it lands on the
    face of that clock: a wire from the AXI fabric enters an AXI-to-APB
    bridge on its AXI face even when the fabric sits on the APB side.

    None when nothing ties the wire to one face: the block has one clock, the
    edge is a `cdc` crossing, the ends share no clock or both of them, or
    the wire is drawn by hand (`route.points`) or as a single bend
    (`route.mode: "direct"`), which cannot steer around a block to reach a
    pinned face and is barred from side hints for that reason."""
    edge = edge or {}
    route = edge.get("route")
    if isinstance(route, dict) and (route.get("points") or route.get("mode") == "direct"):
        return None
    if not isinstance(block.get("domain_b"), str) or edge.get("kind") == "cdc":
        return None
    own = {v for v in (block.get("domain"), block["domain_b"]) if isinstance(v, str)}
    shared = own & {v for v in (other.get("domain"), other.get("domain_b")) if isinstance(v, str)}
    if len(shared) != 1:
        return None
    side_b = cdc_side_of(block)
    return side_b if shared.pop() == block["domain_b"] else OPPOSITE_SIDE[side_b]


def _target_box(g, other):
    """Where a wire to `other` arrives: the block itself, or for an off-chip
    block on a canvas edge the point just outside its inward-facing port."""
    x, y, w, h = block_rect(g, other)
    inward = OPPOSITE_SIDE.get(side_name(other.get("side"))) if other.get("external") else None
    point = {"right": (x + w + 1, y + h / 2), "left": (x - 1, y + h / 2),
             "bottom": (x + w / 2, y + h + 1), "top": (x + w / 2, y - 1)}.get(inward)
    return (*point, *point) if point else (x, y, x + w, y + h)


def _beyond(g, block, other):
    """The faces of `block` that `other` lies wholly beyond."""
    x, y, w, h = block_rect(g, block)
    ox1, oy1, ox2, oy2 = _target_box(g, other)
    return {side for side, past in (("top", oy2 <= y), ("bottom", oy1 >= y + h),
                                    ("left", ox2 <= x), ("right", ox1 >= x + w)) if past}


def _centre_past(g, block, other):
    """The faces of `block` whose line the middle of `other` lies past."""
    x, y, w, h = block_rect(g, block)
    ox1, oy1, ox2, oy2 = _target_box(g, other)
    cx, cy = (ox1 + ox2) / 2, (oy1 + oy2) / 2
    return {side for side, past in (("top", cy <= y), ("bottom", cy >= y + h),
                                    ("left", cx <= x), ("right", cx >= x + w)) if past}


def face_reach(g, block, other, face):
    """How a wire leaving `face` of `block` meets `other`.

    1 when `other` lies wholly beyond that face, so the wire heads straight
    for it. -1 when the middle of `other` lies past the opposite face, so
    the wire has to travel back across the whole block, over, under or
    beside it. Otherwise `other` sits off to one side of the face, partly
    level with the block: 0.5 when its middle is on the face's half of the
    block, so the wire bends toward it, -0.5 when it is on the far half, so
    the wire doubles back around a corner, and 0 when it is centred."""
    if face in _beyond(g, block, other):
        return 1
    if OPPOSITE_SIDE[face] in _centre_past(g, block, other):
        return -1
    x, y, w, h = block_rect(g, block)
    ox1, oy1, ox2, oy2 = _target_box(g, other)
    if face in ("left", "right"):
        offset = (ox1 + ox2) / 2 - (x + w / 2)
    else:
        offset = (oy1 + oy2) / 2 - (y + h / 2)
    if face in ("left", "top"):
        offset = -offset
    return 0.5 if offset > 0 else -0.5 if offset < 0 else 0


def where_from(g, block, other):
    """'above', 'below and to the right', ...: where the middle of `other`
    (the port of an off-chip block) sits from `block`."""
    past = _centre_past(g, block, other)
    parts = [word for side, word in (("top", "above"), ("bottom", "below"),
                                     ("left", "to the left"), ("right", "to the right"))
             if side in past]
    return " and ".join(parts) or "level with it"


def accent_bar_rect(x, y, w, h, side):
    """The (x, y, w, h) of a bar on `side` of a card.

    The bar stops short of the corners by ACCENT_BAR_END, or by a quarter of
    the edge on a small card, so it always keeps half the edge's length."""
    if side in ("left", "right"):
        end = min(ACCENT_BAR_END, h / 4)
        bx = x + ACCENT_BAR_INSET if side == "left" else x + w - ACCENT_BAR_INSET - ACCENT_BAR_W
        return bx, y + end, ACCENT_BAR_W, h - 2 * end
    end = min(ACCENT_BAR_END, w / 4)
    by = y + ACCENT_BAR_INSET if side == "top" else y + h - ACCENT_BAR_INSET - ACCENT_BAR_W
    return x + end, by, w - 2 * end, ACCENT_BAR_W


def rect_gap(r1, r2):
    """Clearance between two (x1, y1, x2, y2) rects; negative when they overlap."""
    dx = max(r1[0] - r2[2], r2[0] - r1[2])
    dy = max(r1[1] - r2[3], r2[1] - r1[3])
    return max(dx, dy)


def _side_axis_key(g, block, side):
    """Coordinate used to order ports along a block side."""
    x, y, w, h = block_rect(g, block)
    if side in ("left", "right"):
        return y + h / 2
    return x + w / 2


