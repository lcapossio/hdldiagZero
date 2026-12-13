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
        opposite = {"right": "left", "left": "right", "top": "bottom", "bottom": "top"}
        side_b = b.get("cdc_side", "right")
        side_b = side_b if side_b in opposite else "right"
        return [opposite[side_b], side_b]
    return []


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


