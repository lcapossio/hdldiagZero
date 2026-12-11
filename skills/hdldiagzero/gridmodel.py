#!/usr/bin/env python3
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


def block_label_lines(b):
    if b.get("lines"):
        return [str(line) for line in b["lines"]]
    label = b.get("label", b["id"])
    sublabel = b.get("sublabel")
    return [label, sublabel] if sublabel else [label]


def _side_axis_key(g, block, side):
    """Coordinate used to order ports along a block side."""
    x, y, w, h = block_rect(g, block)
    if side in ("left", "right"):
        return y + h / 2
    return x + w / 2


