#!/usr/bin/env python3
"""Render an HDL block-diagram SVG from a JSON architecture spec.

Author: Leonardo Capossio - bard0 design - hello@bard0.com
Year:   2026

Usage:
    python render.py [--theme light|dark] <spec.json> <output.svg>

The model emits a small JSON spec; this script handles all the SVG geometry.
That separation is the whole point: the model's intuition is bad at routing
coordinates, so we deny it the chance.

The full schema lives in references/schema.md - that file, not this docstring,
is the contract. A sketch of the required shape:

{
  "title":   "<diagram title>",         # optional
  "grid":    {...},                     # optional; see gridmodel.DEFAULT_GRID
  "domains": {"<name>": {"freq_mhz": <n>, "color": "#rrggbb"}},   # required
  "blocks":  [{"id": ..., "label": ..., "domain": ..., "row": n, "col": n}],
  "edges":   [{"from": ..., "to": ..., "kind": ..., "width": ...}]
}

Block placement is explicit (row, col) and belongs to the author. Wire routing
belongs to routing.py, which searches the free channels between blocks, so a
route never passes through a block and the author never writes a coordinate.
Ports are distributed along each block side in neighbour order, so wires do
not cross on the way out of a block.
"""

import argparse
import copy
import hashlib
import itertools
import json
import math
import re
import sys

import validate_spec
from geometry import (
    path_after,
    rect_overlap_area,
    seg_rect_clip,
    text_rect_from_baseline,
    text_width,
)
from gridmodel import (
    MAX_REGION_DEPTH,
    _side_axis_key,
    accent_bar_rect,
    accent_sides,
    block_label_rows,
    block_rect,
    cdc_face,
    grid_of,
    region_span,
)
from routing import MIN_END_SEGMENT, Lattice, route_all_edges, short_end

FONT_STACK = ("ui-sans-serif, system-ui, -apple-system, 'Segoe UI', "
              "Roboto, 'Helvetica Neue', Arial, sans-serif")

BLOCK_RX    = 8
CDC_DASH    = "6,3"
CONTROL_DASH = "1.5,3.5"
JUNCTION_R  = 3.5
EXTERNAL_DASH = "7,4"
# Optional blocks (generate-if / parameter-gated) get a tighter dash than
# external ports so the two read apart.
OPTIONAL_DASH = "3,3"
MONO_STACK = ("ui-monospace, SFMono-Regular, Menlo, Consolas, "
              "'Liberation Mono', monospace")
SUBTITLE_H = 24
NOTE_STEP  = 18
GROUP_DASH  = "6,4"
GROUP_PAD_X    = 16
GROUP_PAD_TOP  = 28
GROUP_PAD_BOT  = 14

# Clock-domain lanes (full-width tinted bands behind blocks). How far they
# reach past their cells is gridmodel's REGION_PAD_*, shared with
# validate_spec's stacking check.
LANE_SIDE_PAD   = 10
LANE_FILL_OPACITY = 0.13
BAND_FILL_OPACITY = 0.10
REGION_EDGE_OPACITY = 0.45

# Top-right legend card.
LEGEND_W           = 240
LEGEND_PAD_OUTER   = 16
LEGEND_PAD_INNER   = 14
LEGEND_HEADER_H    = 22
LEGEND_ROW_H       = 22
LEGEND_SECTION_GAP = 8
LEGEND_SWATCH_W    = 22
LEGEND_SWATCH_H    = 14
LEGEND_ARROW_W     = 42

# Two themes. Switch via spec["theme"] = "dark" or --theme dark on the CLI.
# Blocks are neutral cards and wires are neutral ink: colour is kept for one
# meaning, the clock domain (or role), drawn as an accent bar inside each card.
# The protocol of a wire is written on its label and set apart by weight,
# arrowhead and dash. Every pair here clears WCAG AA: 4.5:1 for text, 3:1 for
# lines and card edges (tests.py measures them).
THEMES = {
    "light": {
        "ink":          "#0f172a",   # titles, block names, legend text
        "ink_soft":     "#334155",   # detail lines, wire labels, notes
        "border":       "#7b8798",   # card edge
        "bg":           "#ffffff",   # canvas
        "card":         "#ffffff",   # block fill
        "wire":         "#1e293b",   # data buses
        "wire_soft":    "#475569",   # sideband, control, CDC and generic wires
        "ext_border":   "#475569",   # dashed off-chip / optional outline
        "legend_bg":    "#ffffff",
        "legend_bord":  "#cbd5e1",
    },
    "dark": {
        "ink":          "#e5e7eb",
        "ink_soft":     "#94a3b8",
        "border":       "#64748b",
        "bg":           "#0b1120",
        "card":         "#111827",
        "wire":         "#cbd5e1",
        "wire_soft":    "#94a3b8",
        "ext_border":   "#94a3b8",
        "legend_bg":    "#111827",
        "legend_bord":  "#334155",
    },
}

# Accent bars, lane headers and legend swatches must read against the card.
# The bar geometry (ACCENT_BAR_*) lives in gridmodel, where validate_spec.py
# can keep labels clear of it.
ACCENT_CONTRAST = 4.5

# Material-ish domain palette, assigned when a domain has no colour: (color,
# border) = (400 shade, 900 shade). A domain draws its accent from `color` in
# both themes, darkened or lightened only as far as contrast needs; see
# domain_accent().
DEFAULT_DOMAIN_PALETTE = [
    ("#42A5F5", "#0D47A1"),  # blue
    ("#66BB6A", "#1B5E20"),  # green
    ("#FFA726", "#E65100"),  # orange
    ("#AB47BC", "#4A148C"),  # purple
    ("#EF5350", "#B71C1C"),  # red
    ("#26A69A", "#004D40"),  # teal
    ("#FFCA28", "#F57F17"),  # amber
    ("#EC407A", "#880E4F"),  # pink
]


# Role (function) palette, per theme: (color, border). A role block is a
# card like any other; its accent bar takes the border, which is a strong
# shade in both themes. A role the author gave only a `color` takes its
# accent from that colour instead; the palette's own `color` is not drawn.
ROLE_PALETTE = {
    "light": [
        ("#DBEAFE", "#2563EB"),  # blue
        ("#DCFCE7", "#16A34A"),  # green
        ("#FEF3C7", "#D97706"),  # amber
        ("#F3E8FF", "#9333EA"),  # purple
        ("#FFE4E6", "#E11D48"),  # rose
        ("#CCFBF1", "#0D9488"),  # teal
        ("#E0E7FF", "#4F46E5"),  # indigo
        ("#F1F5F9", "#475569"),  # slate
    ],
    "dark": [
        ("#172554", "#60A5FA"),
        ("#052E16", "#4ADE80"),
        ("#451A03", "#FBBF24"),
        ("#3B0764", "#C084FC"),
        ("#4C0519", "#FB7185"),
        ("#042F2E", "#2DD4BF"),
        ("#1E1B4B", "#818CF8"),
        ("#1E293B", "#94A3B8"),
    ],
}


KIND_PREFIXES = {
    "axi-mm":     "AXI-MM",
    "axi-stream": "AXI-S",
    "axi-lite":   "AXI-L",
    "tilelink":   "TL",
    "cdc":        "CDC",
    "control":    "",
    "generic":    "",
}

# Names that already say which bus an edge is. When `width` holds one the
# kind prefix is not added again: "64b AXI-Stream" stays as written. A name
# counts unless a letter or digit comes before it or a letter comes after
# it, so "AXI4", "TL-UL", "TL32b" and "AXI-MM-64b" name their bus while
# "TLB miss", "CTL 8b" and (for AXI-Stream) "AXI-SG" do not.
KIND_NAMES = {
    "axi-mm":     ("AXI-MM", "AXI"),
    "axi-stream": ("AXI-S", "AXI-Stream", "AXI4-Stream", "AXIS", "AXI4S"),
    "axi-lite":   ("AXI-L", "AXI-Lite", "AXI4-Lite"),
    "tilelink":   ("TL", "TileLink"),
    "cdc":        ("CDC",),
}


def names_bus(width, kind):
    """True when `width` already names the bus of `kind` (KIND_NAMES)."""
    return any(
        re.search(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z])",
                  width, re.IGNORECASE)
        for name in KIND_NAMES.get(kind, ()))


def kind_attrs_for(theme):
    """Per-kind line/marker attributes against the active theme.

    Buses are drawn in full ink and sideband wires in soft ink; no kind takes
    a hue, so colour stays the clock domain's. The bus heads tell the buses
    apart: AXI-MM and TileLink solid (TileLink's label says "TL"), AXI-Lite
    an open triangle, AXI-Stream an open chevron. CDC is dashed and control
    dotted. Widths and marker
    sizes are unchanged from the coloured style, so the validator's stub
    rule (marker width x stroke width) reads every diagram as before."""
    return {
        "axi-mm":     {"stroke_width": 2.5, "stroke": theme["wire"],
                           "marker": "ah-solid",  "dash": None},
        "axi-stream": {"stroke_width": 2.2, "stroke": theme["wire"],
                           "marker": "ah-stream", "dash": None},
        "axi-lite":   {"stroke_width": 2.5, "stroke": theme["wire"],
                           "marker": "ah-axil",   "dash": None},
        "tilelink":   {"stroke_width": 2.4, "stroke": theme["wire"],
                           "marker": "ah-tilelink", "dash": None},
        "cdc":        {"stroke_width": 1.8, "stroke": theme["wire_soft"],
                           "marker": "ah-cdc",    "dash": CDC_DASH},
        "control":    {"stroke_width": 1.6, "stroke": theme["wire_soft"],
                           "marker": "ah-ctl",    "dash": CONTROL_DASH,
                           "cap": "round"},
        "generic":    {"stroke_width": 1.4, "stroke": theme["wire_soft"],
                           "marker": "ah-thin",   "dash": None},
    }


def theme_name_of(spec, override=None):
    """The requested theme: "light", "dark", or "auto" (follows the viewer)."""
    name = override or spec.get("theme", "light")
    return name if name in THEMES or name == "auto" else "light"


def legend_mode_of(spec):
    mode = spec.get("legend", "right")
    if mode is False or mode == "none":
        return "none"
    if mode == "compact":
        return "compact"
    return "right"


def side_facing_canvas(block):
    """Return the side of an edge-placed external block that faces inward."""
    side = block.get("side")
    if side == "left":
        return "right"
    if side == "right":
        return "left"
    if side == "top":
        return "bottom"
    if side == "bottom":
        return "top"
    return None


def determine_sides(a, b, g=None, edge=None, clock_faces=True):
    """Pick which side the edge exits A and enters B.

    Priority: the edge's own `from_side` / `to_side` hint, then the clock
    face of a crossing block (`cdc_face`, skipped when `clock_faces` is
    false), then an external block's
    inward-facing side, then geometry - the dominant centre-to-centre
    delta wins, so a block two columns over but one row down leaves
    horizontally while one directly below leaves vertically. Comparing real
    centres (not just `col`) keeps `w`/`h` and quarter-step placement honest.

    The hints exist because steering one wire used to mean moving a whole
    block, which perturbs every other wire attached to it. They name a face,
    not a coordinate: the router still finds the path."""
    e = edge or {}
    hint_from = e.get("from_side") or (cdc_face(a, b, e) if clock_faces else None)
    hint_to = e.get("to_side") or (cdc_face(b, a, e) if clock_faces else None)
    opposite = {"right": "left", "left": "right", "top": "bottom", "bottom": "top"}
    if hint_from and hint_to:
        return hint_from, hint_to

    # Geometry, used for whichever end nothing pins down.
    if g is not None:
        ax, ay, aw, ah = block_rect(g, a)
        bx, by, bw, bh = block_rect(g, b)
        dx = (bx + bw / 2) - (ax + aw / 2)
        dy = (by + bh / 2) - (ay + ah / 2)
    else:
        dx = b["col"] - a["col"]
        dy = b["row"] - a["row"]
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        raise ValueError(f"edge between co-located blocks {a['id']} and {b['id']}")
    if abs(dx) >= abs(dy):
        geo_from, geo_to = ("right", "left") if dx > 0 else ("left", "right")
    else:
        geo_from, geo_to = ("bottom", "top") if dy > 0 else ("top", "bottom")

    ext_from = side_facing_canvas(a) if a.get("external") else None
    ext_to = side_facing_canvas(b) if b.get("external") else None

    # A hint pins its own end only. Opposing the other end off a single hint
    # would force a face geometry disagrees with, which routes the wire into
    # the far side of its target and enters it tangentially. An external
    # block still implies its counterpart: its port faces inward by
    # definition, so the block across from it faces back.
    if hint_from:
        return hint_from, (hint_to or ext_to or geo_to)
    if hint_to:
        return (ext_from or geo_from), hint_to
    if ext_from and ext_to:
        return ext_from, ext_to
    if ext_from:
        return ext_from, opposite[ext_from]
    if ext_to:
        return opposite[ext_to], ext_to
    return geo_from, geo_to


def side_endpoint(g, block, side, idx, total):
    """Endpoint on `side` of `block`, position `idx` of `total` (1-indexed-fraction)."""
    x, y, w, h = block_rect(g, block)
    frac = (idx + 1) / (total + 1)
    if side == "right":
        return (x + w, y + frac * h)
    if side == "left":
        return (x, y + frac * h)
    if side == "top":
        return (x + frac * w, y)
    if side == "bottom":
        return (x + frac * w, y + h)
    raise ValueError(side)


def manhattan(g, from_pt, to_pt, from_side, to_side, lane_offset=0):
    """Single-bend orthogonal route with the bend placed in a gutter.

    `lane_offset` shifts the bend within the gutter so multiple parallel edges
    sharing the same channel don't sit on top of each other."""
    fx, fy = from_pt
    tx, ty = to_pt
    out = [(fx, fy)]

    def add(pt):
        if out[-1] != pt:
            out.append(pt)

    def row_lane(y):
        """Return the nearest horizontal gutter lane above/below a same-row edge."""
        above = y - g["cell_h"] / 2 - g["gutter_y"] / 2
        below = y + g["cell_h"] / 2 + g["gutter_y"] / 2
        return above if above >= g["margin"] else below

    def col_lane(x):
        """Return the nearest vertical gutter lane left/right of a same-column edge."""
        left = x - g["cell_w"] / 2 - g["gutter_x"] / 2
        right = x + g["cell_w"] / 2 + g["gutter_x"] / 2
        return left if left >= g["margin"] else right

    horiz_pair = {("right", "left"), ("left", "right")}
    vert_pair = {("bottom", "top"), ("top", "bottom")}

    if (from_side, to_side) in horiz_pair:
        # bend in the horizontal gutter between the two columns
        bend_x = (fx + tx) / 2 + lane_offset
        if abs(fy - ty) < 1e-6:
            if from_side == "right":
                src_lane_x = fx + g["gutter_x"] / 2
                dst_lane_x = tx - g["gutter_x"] / 2
            else:
                src_lane_x = fx - g["gutter_x"] / 2
                dst_lane_x = tx + g["gutter_x"] / 2
            if abs(src_lane_x - dst_lane_x) < 1e-6:
                add((bend_x, fy))
            else:
                lane_y = row_lane(fy)
                add((src_lane_x, fy))
                add((src_lane_x, lane_y))
                add((dst_lane_x, lane_y))
                add((dst_lane_x, ty))
        else:
            add((bend_x, fy))
            add((bend_x, ty))
    elif (from_side, to_side) in vert_pair:
        bend_y = (fy + ty) / 2 + lane_offset
        if abs(fx - tx) < 1e-6:
            if from_side == "bottom":
                src_lane_y = fy + g["gutter_y"] / 2
                dst_lane_y = ty - g["gutter_y"] / 2
            else:
                src_lane_y = fy - g["gutter_y"] / 2
                dst_lane_y = ty + g["gutter_y"] / 2
            if abs(src_lane_y - dst_lane_y) < 1e-6:
                add((fx, bend_y))
            else:
                lane_x = col_lane(fx)
                add((fx, src_lane_y))
                add((lane_x, src_lane_y))
                add((lane_x, dst_lane_y))
                add((tx, dst_lane_y))
        else:
            add((fx, bend_y))
            add((tx, bend_y))
    elif from_side in ("right", "left") and to_side in ("top", "bottom"):
        add((tx, fy))
    elif from_side in ("top", "bottom") and to_side in ("right", "left"):
        add((fx, ty))
    else:
        # Same side on both ends -> u-turn around the outside.
        if from_side == "right":
            mx = max(fx, tx) + g["gutter_x"] / 2
            add((mx, fy)); add((mx, ty))
        elif from_side == "left":
            mx = min(fx, tx) - g["gutter_x"] / 2
            add((mx, fy)); add((mx, ty))
        elif from_side == "bottom":
            my = max(fy, ty) + g["gutter_y"] / 2
            add((fx, my)); add((tx, my))
        else:
            my = min(fy, ty) - g["gutter_y"] / 2
            add((fx, my)); add((tx, my))

    add((tx, ty))
    return out


def path_d(points):
    cmds = [f"M {points[0][0]:.1f},{points[0][1]:.1f}"]
    for x, y in points[1:]:
        cmds.append(f"L {x:.1f},{y:.1f}")
    return " ".join(cmds)


def label_anchor(points, label_cfg=None):
    """Anchor the label on the path, and report the segment it sits on.

    `label_cfg` (optional) supports per-edge overrides:
        segment: int  index into the path's segments (0..N-2). Negative wraps.
        t:       0..1 fractional position along that segment.
        dx, dy:  pixel offsets added to the chosen anchor.

    Without `segment`/`t` the longest segment wins, so larger labels get the
    most clear space. The chosen segment is returned as well: clamping a label
    to the straight run it labels is the only way to keep it on its own wire
    once routes have more than one bend."""
    cfg = label_cfg or {}
    segs = list(itertools.pairwise(points))
    if "segment" in cfg or "t" in cfg:
        n_segs = len(segs)
        seg_idx = int(cfg.get("segment", 0))
        if seg_idx < 0:
            seg_idx += n_segs
        seg_idx = max(0, min(seg_idx, n_segs - 1))
        a, b = segs[seg_idx]
        t = float(cfg.get("t", 0.5))
        x = a[0] + (b[0] - a[0]) * t
        y = a[1] + (b[1] - a[1]) * t
    else:
        best = (0, points[0], points[-1])
        for a, b in segs:
            length = abs(a[0] - b[0]) + abs(a[1] - b[1])
            if length > best[0]:
                best = (length, a, b)
        _, a, b = best
        x = (a[0] + b[0]) / 2
        y = (a[1] + b[1]) / 2
    orient = "h" if abs(a[0] - b[0]) >= abs(a[1] - b[1]) else "v"
    x += float(cfg.get("dx", 0))
    y += float(cfg.get("dy", 0))
    return x, y, orient, (a, b)


def label_cfg_of(e):
    """Per-edge label placement overrides, or None.

    A string `label` is text, not placement, so it never reaches the anchor.
    """
    cfg = e.get("label")
    return cfg if isinstance(cfg, dict) else None


def edge_label(e):
    """The text drawn on an edge.

    A string `label` wins outright - it is what an author reaches for first,
    and silently ignoring it (or rejecting the spec) is the single most likely
    first-attempt failure. Otherwise the kind prefix is prepended to `width`,
    except when the width already names the bus (KIND_NAMES): "AXI-MM 64b"
    used to render as "AXI-MM AXI-MM 64b". "I TL-UL" and "32b TileLink" name
    TileLink; "CTL 8b" and "TLB miss" do not.
    """
    explicit = e.get("label")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    kind = e.get("kind", "generic")
    prefix = KIND_PREFIXES.get(kind, "")
    width = e.get("width", "")
    if isinstance(width, bool):
        width = ""
    elif isinstance(width, int):
        width = f"{width}b"
    width = str(width).strip()
    if prefix and width:
        return width if names_bus(width, kind) else f"{prefix} {width}"
    return prefix or width or ""


LABEL_GAP = 8  # px between a wire and the label beside it


def label_baseline(mx, my, orient, text_w, text_h, flip=False):
    """Baseline for a label beside the wire at (mx, my).

    Above a horizontal run (below with `flip`), right of a vertical one (left
    with `flip`). Explicit placement and the automatic candidates share this,
    so an author's `dx` / `dy` moves the label exactly as far as asked.
    """
    if orient == "h":
        if flip:
            return mx, my + text_h * 0.85 + LABEL_GAP
        return mx, my - text_h * 0.15 - LABEL_GAP
    if flip:
        return mx - text_w / 2 - LABEL_GAP, my + text_h * 0.35
    return mx + text_w / 2 + LABEL_GAP, my + text_h * 0.35


def edge_label_candidates(host_seg, orient, text_w, text_h):
    """Baseline positions to try for one edge label, best-first.

    Offering only "just above" and "just below" the segment midpoint - which is
    all this used to do - leaves a label nowhere to go when the midpoint is
    crowded, so it lands on a block or another wire and the validator blames
    the route. Sliding along the run it labels gives placement somewhere to go
    without ever leaving the wire it belongs to.
    """
    (x1, y1), (x2, y2) = host_seg
    out = []
    for t in (0.5, 0.35, 0.65, 0.2, 0.8):
        mx = x1 + (x2 - x1) * t
        my = y1 + (y2 - y1) * t
        out.append(label_baseline(mx, my, orient, text_w, text_h))
        out.append(label_baseline(mx, my, orient, text_w, text_h, flip=True))
    return out


def choose_edge_label_position(host_seg, orient, text_w, text_h,
                               block_rects, all_segments, own_segments,
                               placed_rects, min_x=0.0, min_y=0.0):
    """Pick the clearest spot for one edge label.

    Scored against blocks, every wire except this edge's own, and the labels
    already placed - labels are placed one at a time so each sees the ones
    before it, which is what stops two of them landing on the same corner.
    """
    best = None
    # By value: all_segments and own_segments are built separately, so the
    # same wire is two different tuple objects.
    own = set(own_segments)
    for idx, (lx, ly) in enumerate(
        edge_label_candidates(host_seg, orient, text_w, text_h)
    ):
        rect = text_rect_from_baseline(lx, ly, text_w, text_h)
        block_penalty = sum(rect_overlap_area(rect, b) for b in block_rects)
        wire_penalty = sum(
            1 for seg in all_segments
            if seg not in own and seg_rect_clip(seg, rect)
        )
        label_penalty = sum(rect_overlap_area(rect, r) for r in placed_rects)
        # The canvas can grow right and down but not up or left, so a label
        # placed above the title bar is simply clipped. Rank those last rather
        # than emitting one and letting CANVAS_BOUNDS report it.
        clipped = rect[0] < min_x or rect[1] < min_y
        score = (clipped, block_penalty, wire_penalty, label_penalty, idx)
        if best is None or score < best[0]:
            best = (score, lx, ly)
    return best[1], best[2]


def net_key(e, from_side):
    """Edges with the same key are drawn as one tree with a shared trunk."""
    net = e.get("net")
    return (e["from"], net, from_side) if net else None


def net_attr_value(key):
    """`data-net` for a net key: readable, and equal only for equal keys.

    Ids and net names are free-form, so each part has its backslashes and
    slashes escaped before joining; a bare `from/net` made `a/b` + `c` and
    `a` + `b/c` the same net, and dropping the face merged two separate
    trees."""
    return "/".join(str(p).replace("\\", "\\\\").replace("/", "\\/") for p in key)


def route_all(spec, blocks_by_id, g, unpinned=()):
    """Assign each edge a side and a port position on both of its blocks.

    Edges whose index is in `unpinned` ignore the clock faces of a crossing
    block and take their sides from hints, external blocks and geometry.

    Ports on one side are ordered by where the *other* block actually sits, so
    the wire leaving toward the topmost neighbour leaves from the topmost port.
    Ordering by neighbour id instead (which is what this used to do) made
    wires cross each other on the way out of any block with a fan-out.

    Edges carrying explicit `route.points` are skipped entirely: they do not
    occupy a port, because they never use one. Counting them shifted every
    other port on the block and produced visible jogs on wires that had nothing
    to do with the hand-routed edge.

    Members of one `net` that leave the same face share a single source port:
    they are one wire until the router branches them."""
    auto_edges = [
        i for i, e in enumerate(spec["edges"])
        if not (e.get("route") or {}).get("points")
    ]

    side_slots = {}
    edge_sides = {}
    net_port = {}   # (from, net, side) -> edge index owning the shared port
    port_owner = {}
    for i in auto_edges:
        e = spec["edges"][i]
        a = blocks_by_id[e["from"]]
        b = blocks_by_id[e["to"]]
        fs, ts = determine_sides(a, b, g, e, clock_faces=i not in unpinned)
        edge_sides[i] = (fs, ts)
        key = net_key(e, fs)
        if key is not None and key in net_port:
            port_owner[i] = net_port[key]
        else:
            if key is not None:
                net_port[key] = i
            side_slots.setdefault((a["id"], fs), []).append(
                (_side_axis_key(g, b, fs), e["from"], e["to"], i)
            )
        side_slots.setdefault((b["id"], ts), []).append(
            (_side_axis_key(g, a, ts), e["from"], e["to"], i)
        )

    side_counts = {key: len(slots) for key, slots in side_slots.items()}
    side_slot_index = {}
    for key, slots in side_slots.items():
        for pos, slot in enumerate(sorted(slots)):
            side_slot_index[(key, slot[3])] = pos

    routed = []
    for i, e in enumerate(spec["edges"]):
        if i not in edge_sides:
            # Hand-routed: sides are still needed for reporting, but no port.
            a = blocks_by_id[e["from"]]
            b = blocks_by_id[e["to"]]
            fs, ts = determine_sides(a, b, g, e)
            routed.append((e, None, None, fs, ts))
            continue
        fs, ts = edge_sides[i]
        a = blocks_by_id[e["from"]]
        b = blocks_by_id[e["to"]]
        ia = side_slot_index[((a["id"], fs), port_owner.get(i, i))]
        ib = side_slot_index[((b["id"], ts), i)]
        from_pt = side_endpoint(g, a, fs, ia, side_counts[(a["id"], fs)])
        to_pt = side_endpoint(g, b, ts, ib, side_counts[(b["id"], ts)])
        routed.append((e, from_pt, to_pt, fs, ts))
    return routed


_ID_SAFE = re.compile(r"[^A-Za-z0-9_.:-]")


def svg_id(s):
    """Make an SVG id reference-safe without changing its shape.

    Spec ids are free-form strings, but `url(#...)` references break on spaces
    and slashes, so a block id with a space or a slash broke every reference
    to it. Only the offending characters change; the `edge_<from>_to_<to>`
    shape callers rely on is preserved.
    """
    return _ID_SAFE.sub("_", str(s))


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


def region_rect(info, g, content_y0, grid_w, canvas_w, regions_h, span_canvas_w):
    span = region_span(g, info)
    if span is None:
        return None
    axis, lo, hi = span
    if axis == "rows":
        x2 = (canvas_w if span_canvas_w else grid_w) - LANE_SIDE_PAD
        return LANE_SIDE_PAD, lo + content_y0, x2, hi + content_y0
    return lo, content_y0 + LANE_SIDE_PAD, hi, regions_h - LANE_SIDE_PAD


def region_top_room(g, spec):
    """px a row region on the first row reaches above the grid, which the
    title area must leave free: with a small grid margin its header padding
    would otherwise cover the title and subtitle, or leave the canvas."""
    lows = [span[1] for regions in (spec.get("bands"), spec.get("lanes"))
            for info in (regions.values() if isinstance(regions, dict) else ())
            if (span := region_span(g, info)) and span[0] == "rows"]
    return max(0, -min(lows, default=0))


REGION_EDGE_ROOM = 1  # px past a region's rect its 1px edge stroke reaches, rounded up
REGION_HEADER_FONT = 13
REGION_HEADER_TRACKING = 0.4  # letter-spacing, px per glyph
REGION_HEADER_DX, REGION_HEADER_DY = 14, 18


def region_header_box(rect, label):
    """Box the header of the region at `rect` covers, letter-spacing included."""
    label = str(label)
    hx, hy = rect[0] + REGION_HEADER_DX, rect[1] + REGION_HEADER_DY
    w = (text_width(label, REGION_HEADER_FONT, bold=True)
         + REGION_HEADER_TRACKING * len(label))
    return text_rect_from_baseline(hx + w / 2, hy, w, REGION_HEADER_FONT)


GROUP_LABEL_FONT = 14
GROUP_LABEL_TRACKING = 1.2  # letter-spacing, px per glyph


def group_label_box(gbox, label):
    """Box the label of the group drawn at `gbox` covers, letter-spacing included."""
    w = text_width(label, GROUP_LABEL_FONT, bold=True) + GROUP_LABEL_TRACKING * len(label)
    return text_rect_from_baseline(round(gbox[0]) + 14 + w / 2, round(gbox[1]) + 18,
                                   w, GROUP_LABEL_FONT)


def region_entries(spec, domains, theme):
    """(id, info, label, fill, border, opacity, span_canvas_w) for every band
    then every lane, in drawing order; region_rect places each one."""
    entries = []
    bands = spec.get("bands") or {}
    for bid, info in (bands.items() if isinstance(bands, dict) else ()):
        entries.append((
            f"band_{bid}", info, info.get("label", bid),
            info.get("color", "#64748b"),
            info.get("border", theme["ink_soft"]), BAND_FILL_OPACITY, False,
        ))
    lanes = spec.get("lanes") or {}
    for dname, info in (lanes.items() if isinstance(lanes, dict) else ()):
        dinfo = domains.get(dname, {})
        freq = dinfo.get("freq_mhz")
        hdr = f"{dname} domain  {freq} MHz" if freq is not None else f"{dname} domain"
        entries.append((
            f"lane_{dname}", info, hdr, dinfo.get("color", "#cccccc"),
            dinfo.get("accent", theme["border"]), LANE_FILL_OPACITY, True,
        ))
    return entries


def region_grounds(box, layers, bg):
    """Every colour that can show under `box`: the canvas with each region
    tint in `layers` ((rect, fill, opacity), drawing order) blended over it
    where its rect reaches. The box is cut along every rect edge inside it
    and each piece is blended separately, so stacked regions are measured
    as the pixels they make, not one tint at a time."""
    bx1, by1, bx2, by2 = box
    xs = sorted({bx1, bx2} | {v for r, _, _ in layers for v in (r[0], r[2])
                              if bx1 < v < bx2})
    ys = sorted({by1, by2} | {v for r, _, _ in layers for v in (r[1], r[3])
                              if by1 < v < by2})
    grounds = []
    for xa, xb in itertools.pairwise(xs):
        for ya, yb in itertools.pairwise(ys):
            mx, my = (xa + xb) / 2, (ya + yb) / 2
            ground = bg
            for (x1, y1, x2, y2), fill, opacity in layers:
                if x1 <= mx <= x2 and y1 <= my <= y2:
                    ground = mix_hex(ground, fill, opacity)
            if ground not in grounds:
                grounds.append(ground)
    return grounds


def legible_ink(color, box, layers, bg, what, shortfalls):
    """`color` with its lightness moved until text in it reads at
    ACCENT_CONTRAST on every ground under `box` (region_grounds).

    validate_spec keeps region stacks shallow enough (MAX_REGION_DEPTH) that
    such an ink always exists. A spec drawn with --skip-spec-check may stack
    deeper; the best ink is used and (`what`, ratio) goes on `shortfalls`."""
    grounds = region_grounds(box, layers, bg)
    ink = ensure_contrast_all(color, grounds)
    worst = min(contrast_ratio(ink, g) for g in grounds)
    if worst < ACCENT_CONTRAST:
        shortfalls.append((what, worst))
    return ink


def append_regions(out, regions, layers, bg, shortfalls):
    """Tinted bands behind blocks, each with a hairline edge and a header.

    `regions` is (id, rect, label, fill, border, opacity) in drawing order,
    and `layers` their (rect, fill, opacity). Every rect goes down before any
    header, so no region covers another's header; each header is then held
    to ACCENT_CONTRAST against every blend of canvas and tints under it."""
    for rid, (x1, y1, x2, y2), _, fill, border, opacity in regions:
        out.append(
            f'  <rect id="{esc(rid)}" x="{x1:.0f}" y="{y1:.0f}" '
            f'width="{x2 - x1:.0f}" height="{y2 - y1:.0f}" '
            f'fill="{fill}" fill-opacity="{opacity}" '
            f'stroke="{border}" stroke-opacity="{REGION_EDGE_OPACITY}" '
            f'stroke-width="1" rx="10" data-role="region"/>'
        )
    for _, rect, label, _, border, _ in regions:
        if not label:
            continue
        header = legible_ink(border, region_header_box(rect, label), layers, bg,
                             label, shortfalls)
        out.append(
            f'  <text x="{rect[0] + REGION_HEADER_DX:.0f}" '
            f'y="{rect[1] + REGION_HEADER_DY:.0f}" '
            f'font-size="{REGION_HEADER_FONT}" font-weight="600" '
            f'letter-spacing="{REGION_HEADER_TRACKING}" '
            f'fill="{header}" data-role="region-header">{esc(label)}</text>'
        )


def _relative_luminance(r, g, b):
    """WCAG relative luminance from 0..255 sRGB channels."""
    def chan(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * chan(r) + 0.7152 * chan(g) + 0.0722 * chan(b)


_HEX_COLOR = re.compile(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})")
UNPARSED_COLOR = (148, 163, 184)  # slate-400


def _rgb(color):
    """0..255 channels of a #RGB or #RRGGBB colour.

    validate_spec rejects any other form, but --skip-spec-check lets one
    through; it is measured as a neutral grey rather than crashing."""
    m = _HEX_COLOR.fullmatch(str(color).strip())
    if not m:
        return UNPARSED_COLOR
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _px(v):
    """A coordinate to one decimal, written without a trailing .0."""
    return f"{v:.1f}".rstrip("0").rstrip(".")


def _hex(rgb):
    return "#" + "".join(f"{round(c):02x}" for c in rgb)


# HLS conversion as in CPython 3.12's colorsys. Python 3.10 and 3.11 compute
# the saturation of a light colour as rangec / (2 - sumc), which differs from
# 3.12's rangec / (2 - maxc - minc) in the last bit (gh-106498); a lightness
# step landing on a rounding boundary then picks a different 8-bit ink, so
# the same spec drew a different colour on each Python. Kept here so every
# supported Python draws the same diagram.
def _rgb_to_hls(r, g, b):
    maxc, minc = max(r, g, b), min(r, g, b)
    sumc, rangec = maxc + minc, maxc - minc
    lit = sumc / 2.0
    if minc == maxc:
        return 0.0, lit, 0.0
    sat = rangec / sumc if lit <= 0.5 else rangec / (2.0 - maxc - minc)
    rc, gc, bc = ((maxc - c) / rangec for c in (r, g, b))
    if r == maxc:
        hue = bc - gc
    elif g == maxc:
        hue = 2.0 + rc - bc
    else:
        hue = 4.0 + gc - rc
    return (hue / 6.0) % 1.0, lit, sat


def _hls_to_rgb(hue, lit, sat):
    if sat == 0.0:
        return lit, lit, lit
    m2 = lit * (1.0 + sat) if lit <= 0.5 else lit + sat - (lit * sat)
    m1 = 2.0 * lit - m2

    def channel(h):
        h %= 1.0
        if h < 1.0 / 6.0:
            return m1 + (m2 - m1) * h * 6.0
        if h < 0.5:
            return m2
        if h < 2.0 / 3.0:
            return m1 + (m2 - m1) * (2.0 / 3.0 - h) * 6.0
        return m1

    return channel(hue + 1.0 / 3.0), channel(hue), channel(hue - 1.0 / 3.0)


def mix_hex(a, b, t):
    """`a` blended toward `b` by t (0 gives a, 1 gives b)."""
    return _hex(x + (y - x) * t for x, y in zip(_rgb(a), _rgb(b)))


def contrast_ratio(a, b):
    """WCAG contrast ratio between two #RRGGBB colours."""
    la, lb = (_relative_luminance(*_rgb(c)) for c in (a, b))
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def ensure_contrast(color, against, ratio=ACCENT_CONTRAST):
    """`color`, darkened (on a light ground) or lightened (on a dark one) just
    enough to reach `ratio` against `against`. A spec's palette is chosen for
    hue, not for the canvas it lands on: Material amber is 1.6:1 on white.

    Only the lightness moves; hue and saturation stay, so a pale tint such as
    #DBEAFE comes out a clear blue rather than the grey that mixing toward
    black gives every pastel alike."""
    src = _rgb(color)
    if contrast_ratio(_hex(src), against) >= ratio:
        return _hex(src)
    hue, light, sat = _rgb_to_hls(*(c / 255 for c in src))
    darken = _relative_luminance(*_rgb(against)) > 0.18
    for step in range(1, 101):
        t = step / 100
        lit = light * (1 - t) if darken else light + (1 - light) * t
        cand = _hex(c * 255 for c in _hls_to_rgb(hue, lit, sat))
        if contrast_ratio(cand, against) >= ratio:
            return cand
    return "#000000" if darken else "#ffffff"


def ensure_contrast_all(color, grounds, ratio=ACCENT_CONTRAST):
    """`color` moved the fewest steps toward black or white (each step 1% of
    the way, as in ensure_contrast) that reach `ratio` on every ground at
    once, hue and saturation kept.

    Grounds can lie on both sides of mid-grey - text running from bare canvas
    onto a stack of tints - so each step tries darker and lighter alike
    rather than following any one ground: a direction chosen per ground can
    lighten text that only darker ink would carry. When no lightness clears
    them all, the one with the best worst ratio is returned; callers check."""
    def worst(c):
        return min(contrast_ratio(c, g) for g in grounds)

    src = _hex(_rgb(color))
    if worst(src) >= ratio:
        return src
    hue, light, sat = _rgb_to_hls(*(c / 255 for c in _rgb(src)))
    # Ties go the way ensure_contrast would turn for the hardest ground.
    hardest = min(grounds, key=lambda g: contrast_ratio(src, g))
    first_dark = _relative_luminance(*_rgb(hardest)) > 0.18
    best = src
    for step in range(1, 101):
        t = step / 100
        for darken in (first_dark, not first_dark):
            lit = light * (1 - t) if darken else light + (1 - light) * t
            cand = _hex(c * 255 for c in _hls_to_rgb(hue, lit, sat))
            if worst(cand) >= ratio:
                return cand
            if worst(cand) > worst(best):
                best = cand
    return best


def domain_accent(info, theme):
    """The accent a domain draws with: its bar, lane header and legend swatch.

    The hue is the domain's `color`, or its `border` when that is all it has,
    in both themes, so a domain keeps its hue when an `auto` diagram follows
    the OS theme. Only its lightness moves, to reach ACCENT_CONTRAST against
    the card."""
    base = info.get("color") or info.get("border") or "#94a3b8"
    return ensure_contrast(base, theme["card"])


def sanitize_unchecked(spec, quiet=False):
    """Make what --skip-spec-check lets through drawable, in place.

    render() runs it once on the spec it read; build_svg runs it again for
    other callers, which finds nothing left to change. A null roles/bands/
    lanes table means no table, as validate_spec reads it, and becomes an
    empty one silently. validate_spec rejects the rest; without this the
    renderer either crashed or drew something other than what it measured:
    - a table that is not an object (a null domains table included, which
      validate_spec rejects) is replaced by an empty one, and an entry in
      one that is not an object is dropped (both used to raise
      AttributeError or TypeError);
    - an empty colour ("", null, false, 0) is removed, so the default applies
      (a band wrote fill="" and was painted black but measured grey);
    - any other colour that is not #RGB or #RRGGBB becomes UNPARSED_COLOR, the
      grey every contrast sum measures it as (a browser painted "red" as a red
      lane tint behind a grey bar)."""
    def warn(msg):
        if not quiet:
            print(f"warning: {msg}", file=sys.stderr)

    for section in ("domains", "roles", "bands", "lanes"):
        if section not in spec:
            continue
        entries = spec[section]
        if entries is None and section != "domains":
            spec[section] = {}
            continue
        if not isinstance(entries, dict):
            warn(f"{section} is not an object; ignored.")
            spec[section] = {}
            continue
        for name in list(entries):
            info = entries[name]
            if not isinstance(info, dict):
                warn(f"{section[:-1]} {name!r} is not an object; ignored.")
                del entries[name]
                continue
            if section == "lanes":
                continue
            for field in ("color", "border"):
                if field not in info:
                    continue
                value = info[field]
                if not value:
                    warn(f"{section[:-1]} {name!r} {field} {value!r} is empty; "
                         f"the default is used.")
                    del info[field]
                elif not (isinstance(value, str)
                          and _HEX_COLOR.fullmatch(value.strip())):
                    info[field] = _hex(UNPARSED_COLOR)
                    warn(f"{section[:-1]} {name!r} {field} {value!r} is not a "
                         f"#RGB or #RRGGBB colour; drawn as {info[field]}.")


def build_svg(spec, theme_name, quiet=False):
    """Lay out and draw `spec` in one fixed theme; returns the SVG lines.

    Fills palette colours into `spec`, so a caller building twice passes
    copies. `quiet` silences the layout warnings, which are the same in both
    themes; a text that cannot reach ACCENT_CONTRAST is warned about always,
    since that depends on the theme."""
    shortfalls = []
    theme = THEMES[theme_name]
    sanitize_unchecked(spec, quiet)
    kind_attrs = kind_attrs_for(theme)

    g = grid_of(spec)
    blocks = spec["blocks"]
    blocks_by_id = {b["id"]: b for b in blocks}
    legend_mode = legend_mode_of(spec)

    # Fill in a domain's colour pair from the palette when it has no colour,
    # then derive the accent it draws with in this theme. A domain given only
    # a border keeps that hue for its lane tint too: a palette colour of
    # another hue would contradict it.
    domains = spec.setdefault("domains", {})
    palette_idx = 0
    for info in domains.values():
        if not info.get("color"):
            fill, border = DEFAULT_DOMAIN_PALETTE[palette_idx % len(DEFAULT_DOMAIN_PALETTE)]
            info["color"] = info.get("border") or fill
            info.setdefault("border", border)
            palette_idx += 1
        info["accent"] = domain_accent(info, theme)

    # Roles colour by function. A role's accent is its border, or its own
    # colour when the author gave a colour alone - a palette border of another
    # hue would contradict it.
    roles = spec.get("roles") or {}
    role_palette = ROLE_PALETTE[theme_name]
    for i, info in enumerate(roles.values()):
        fill, border = role_palette[i % len(role_palette)]
        base = info.get("border") or info.get("color") or border
        info.setdefault("color", fill)
        info.setdefault("border", border)
        info["accent"] = ensure_contrast(base, theme["card"])
    used_roles = []
    for b in blocks:
        r = b.get("role")
        if r in roles and r not in used_roles:
            used_roles.append(r)

    # A domain whose only blocks are coloured by role paints nothing, so it
    # stays out of the legend. Specs without roles keep every declared domain.
    painted = set()
    for b in blocks:
        if not b.get("role") and b.get("domain"):
            painted.add(b["domain"])
        if b.get("domain_b"):
            painted.add(b["domain_b"])
    painted.update(spec.get("lanes") or {})
    role_only = {b.get("domain") for b in blocks if b.get("role")} - painted
    legend_domains = {k: v for k, v in domains.items() if k not in role_only}

    max_col = max(b["col"] for b in blocks)
    max_row = max(b["row"] for b in blocks)
    # Header: title, then an optional one-line subtitle under it.
    title_h = 30 if spec.get("title") else 0
    subtitle_y = title_h + 17
    if spec.get("subtitle"):
        title_h += SUBTITLE_H
    title_h += region_top_room(g, spec)
    has_optional = any(b.get("optional") for b in blocks)
    used_kinds = []
    seen = set()
    for e in spec.get("edges", []):
        k = e.get("kind", "generic")
        if k in kind_attrs and k not in seen:
            seen.add(k)
            used_kinds.append(k)

    # Legend card lives at the top-right of the canvas, so we reserve a column
    # of width LEGEND_W + 2 * LEGEND_PAD_OUTER on the right side of the grid.
    legend_sections = []
    if legend_domains:
        legend_sections.append(len(legend_domains))
    if used_roles:
        legend_sections.append(len(used_roles))
    if has_optional:
        legend_sections.append(1)
    if used_kinds and legend_mode != "compact":
        legend_sections.append(len(used_kinds))
    has_legend = legend_mode != "none" and bool(legend_sections)
    legend_h = 0
    if has_legend:
        legend_h += sum(LEGEND_HEADER_H + n * LEGEND_ROW_H for n in legend_sections)
        legend_h += LEGEND_SECTION_GAP * (len(legend_sections) - 1)
        legend_h += LEGEND_PAD_INNER * 2

    grid_w = g["margin"] * 2 + (max_col + 1) * g["cell_w"] + max_col * g["gutter_x"]
    legend_area_w = (LEGEND_W + LEGEND_PAD_OUTER * 2) if has_legend else 0
    canvas_w = grid_w + legend_area_w
    grid_h = (g["margin"] * 2 + (max_row + 1) * g["cell_h"] + max_row * g["gutter_y"]
              + title_h)
    legend_min_h = (title_h + LEGEND_PAD_OUTER + legend_h + g["margin"]) if has_legend else 0
    canvas_h = max(grid_h, legend_min_h)
    content_y0 = title_h

    routed = route_all(spec, blocks_by_id, g)

    # Two edges may legitimately connect the same pair (a request bus and its
    # response bus), so ids are disambiguated here rather than forbidden in
    # the spec.
    # A suffixed id can equal another pair's base id ('a'->'b' twice and
    # 'a'->'b-2' both give "edge_a_to_b-2"), so every base is reserved up front
    # and a suffix is taken only when nothing else uses it.
    bases = [svg_id(f"edge_{e['from']}_to_{e['to']}") for e in spec["edges"]]
    taken = set(bases)
    edge_ids = []
    first_use = set()
    for base in bases:
        if base not in first_use:
            first_use.add(base)
            edge_ids.append(base)
            continue
        n = 2
        while f"{base}-{n}" in taken:
            n += 1
        taken.add(f"{base}-{n}")
        edge_ids.append(f"{base}-{n}")

    # Pre-compute every drawn primitive's geometry so the canvas can be sized to
    # enclose it. Blocks, edge paths, edge labels, and group boxes can all
    # extend past the bare grid - most commonly an edge label placed in the
    # bottom gutter, below the last block row - yet the <svg> width/height are
    # emitted before that geometry would otherwise be known. Nothing here
    # touches `out`; the drawing code below reuses these lists verbatim.
    block_rects = []
    for b in blocks:
        x, y, w, h = block_rect(g, b)
        block_rects.append((x, y + content_y0, x + w, y + content_y0 + h))

    # Route in pre-title coordinates; the title offset is applied after.
    raw_rects = [block_rect(g, b) for b in blocks]
    raw_rects = [(x, y, x + w, y + h) for x, y, w, h in raw_rects]
    block_index = {b["id"]: i for i, b in enumerate(blocks)}
    lattice = Lattice(
        raw_rects,
        (0, 0, grid_w, grid_h - title_h),
    )

    def search(routed):
        edge_nets = [net_key(e, fs) for e, _, _, fs, _ in routed]
        requests = []
        request_edge = []
        fixed_paths = []
        for idx, (e, from_pt, to_pt, fs, ts) in enumerate(routed):
            route_cfg = e.get("route") or {}
            if route_cfg.get("points"):
                # Waypoints are final SVG coordinates; the search works pre-title.
                fixed_paths.append(
                    [(float(p[0]), float(p[1]) - content_y0) for p in route_cfg["points"]]
                )
                continue
            if route_cfg.get("mode") == "direct":
                fixed_paths.append(manhattan(g, from_pt, to_pt, fs, ts))
                continue
            requests.append({
                "from_pt": from_pt, "to_pt": to_pt,
                "from_side": fs, "to_side": ts,
                "from_rect": raw_rects[block_index[e["from"]]],
                "to_rect": raw_rects[block_index[e["to"]]],
                "from_idx": block_index[e["from"]],
                "to_idx": block_index[e["to"]],
                "net": edge_nets[idx],
            })
            request_edge.append(idx)
        return (edge_nets, request_edge) + tuple(route_all_edges(lattice, requests, fixed_paths))

    edge_nets, request_edge, searched, junctions, cramped = search(routed)
    # A wire held to its clock face can find no path from it, usually because
    # a block stands too close to that face. Drawn anyway, it would fall back
    # to a straight route through blocks. Such a wire may give up the clock
    # face for the side it would have had without one. Its ports move, so
    # every wire is routed again, and the new routing is kept only if fewer
    # wires are left without a path. A wire that gave up its face and still
    # found no path takes it back: routed once more without it, the routing
    # is kept unless that leaves more wires without a path. When it does,
    # the wire stays off its face with no path and both warnings name it;
    # fewer wires without a path matters more.
    walled = set()
    for idx, pts in zip(request_edge, searched):
        e = routed[idx][0]
        a, b = blocks_by_id[e["from"]], blocks_by_id[e["to"]]
        if pts is None and determine_sides(a, b, g, e) != determine_sides(
                a, b, g, e, clock_faces=False):
            walled.add(idx)

    def lost(result):
        return sum(p is None for p in result[2])

    gave_up_face = []
    if walled:
        retry = route_all(spec, blocks_by_id, g, unpinned=walled)
        second = search(retry)
        if lost(second) < sum(p is None for p in searched):
            unpinned = walled
            helped = {i for i, p in zip(second[1], second[2]) if i in walled and p is not None}
            if helped and helped != walled:
                narrow = route_all(spec, blocks_by_id, g, unpinned=helped)
                third = search(narrow)
                if lost(third) <= lost(second):
                    retry, second, unpinned = narrow, third, helped
            routed = retry
            edge_nets, request_edge, searched, junctions, cramped = second
            gave_up_face = [f"{routed[i][0]['from']} -> {routed[i][0]['to']}"
                            for i in sorted(unpinned)]
    searched_by_edge = dict(zip(request_edge, searched))
    squeezed = [
        f"{routed[idx][0]['from']} -> {routed[idx][0]['to']}"
        for idx, tight in zip(request_edge, cramped) if tight
    ]
    no_bend_room = [
        f"{routed[idx][0]['from']} -> {routed[idx][0]['to']}"
        for idx, pts in zip(request_edge, searched) if pts and short_end(pts)
    ]
    # Where each net member leaves its tree, in final (post-title) coordinates.
    junction_by_edge = {
        idx: (j[0], j[1] + content_y0)
        for idx, j in zip(request_edge, junctions) if j is not None
    }

    unroutable = []
    rendered_edges = []
    for idx, (e, from_pt, to_pt, fs, ts) in enumerate(routed):
        kind = e.get("kind", "generic")
        attrs = kind_attrs.get(kind, kind_attrs["generic"])
        route_cfg = e.get("route") or {}
        explicit_points = route_cfg.get("points")
        if explicit_points:
            # Explicit waypoints are final SVG coordinates: the title-bar offset
            # is already baked in, so do NOT re-apply content_y0.
            pts = [(float(p[0]), float(p[1])) for p in explicit_points]
            from_pt = pts[0]
            to_pt = pts[-1]
        else:
            pts = searched_by_edge.get(idx)
            if pts is None:
                # `direct` asks for the plain single-bend route, and an edge the
                # search could not place still has to be drawn - a diagram with
                # one awkward wire is more useful than a traceback.
                if route_cfg.get("mode") != "direct":
                    unroutable.append(f"{e['from']} -> {e['to']}")
                pts = manhattan(g, from_pt, to_pt, fs, ts)
            pts = [(p[0], p[1] + content_y0) for p in pts]
        rendered_edges.append((e, from_pt, to_pt, attrs, pts, edge_ids[idx]))

    # A net member's label belongs on its own branch, past the last point
    # where any other member of the net leaves the shared trunk; on the trunk
    # it would sit on wire that every member draws.
    label_paths = {}
    for edge_idx, (e, *_, pts, eid) in enumerate(rendered_edges):
        key = edge_nets[edge_idx]
        if key is None:
            continue
        own = pts
        net_junctions = [
            j for idx, j in junction_by_edge.items() if edge_nets[idx] == key
        ]
        for j in net_junctions:
            tail = path_after(own, j)
            if tail and len(tail) >= 2 and tail[0] != tail[-1]:
                own = tail
        label_paths[eid] = own

    if squeezed and not quiet:
        print(
            "warning: no clear channel for "
            + ", ".join(squeezed)
            + " - routed closer to a block than the clearance. Widen "
            "`grid.gutter_x` / `gutter_y`, or move the blocks apart.",
            file=sys.stderr,
        )
    if no_bend_room and not quiet:
        print(
            "warning: no room to bend for "
            + ", ".join(no_bend_room)
            + " - a block stands so close to a port, in front of it or just "
            f"off its line, that the wire bends within {MIN_END_SEGMENT:.0f}px "
            "of the port and does not read as leaving the block "
            "perpendicularly. Move the blocks apart, or line two facing "
            "blocks up so their ports meet straight on.",
            file=sys.stderr,
        )
    if gave_up_face and not quiet:
        print(
            "warning: no path from the clock face for "
            + ", ".join(gave_up_face)
            + " - drawn on another face of its crossing block, so the wire "
            "does not land on its own clock's bar. Move the blocks apart, "
            "or move the block next to that face.",
            file=sys.stderr,
        )
    if unroutable and not quiet:
        print(
            "warning: no path at all for "
            + ", ".join(unroutable)
            + " - fell back to a direct route, which can cross blocks. Widen "
            "`grid.gutter_x` / `gutter_y`, or move the blocks apart.",
            file=sys.stderr,
        )

    all_segments = [
        (a, b)
        for *_, pts, _ in rendered_edges
        for a, b in itertools.pairwise(pts)
    ]

    label_infos = []
    placed_label_rects = []
    for e, from_pt, to_pt, attrs, pts, eid in rendered_edges:
        label = edge_label(e)
        if not label:
            continue
        cfg = label_cfg_of(e)
        # An explicit `segment` / `t` indexes the edge's whole path, as the
        # schema documents; only automatic placement is confined to a net
        # member's own branch.
        explicit_pos = bool(cfg) and ("segment" in cfg or "t" in cfg)
        host_path = pts if explicit_pos else label_paths.get(eid, pts)
        mx, my, orient, host_seg = label_anchor(host_path, cfg)
        font = 15
        text_w = max(text_width(label, font), font * 0.6)
        text_h = font
        own_segments = list(itertools.pairwise(pts))
        if cfg:
            # Explicit placement wins outright; the author asked for it. The
            # anchor already carries dx / dy.
            lx, ly = label_baseline(mx, my, orient, text_w, text_h)
        else:
            lx, ly = choose_edge_label_position(
                host_seg, orient, text_w, text_h,
                block_rects, all_segments, own_segments, placed_label_rects,
                min_x=2.0, min_y=content_y0 + 2.0,
            )
        rect = text_rect_from_baseline(lx, ly, text_w, text_h)
        placed_label_rects.append(rect)
        label_infos.append((eid, label, lx, ly, font, rect))

    # Group boxes (dashed hierarchy containers) extend past their member blocks
    # by GROUP_PAD_*; compute them once here for both canvas bounds and drawing.
    group_boxes = {}
    groups = spec.get("groups", {})
    if isinstance(groups, dict) and groups:
        members_by_group = {gid: [] for gid in groups}
        for b in blocks:
            gid = b.get("group")
            if gid in members_by_group:
                members_by_group[gid].append(b)
        for gid, members in members_by_group.items():
            if not members:
                continue
            xs1, ys1, xs2, ys2 = [], [], [], []
            for b in members:
                bx, by, bw, bh = block_rect(g, b)
                xs1.append(bx)
                ys1.append(by + content_y0)
                xs2.append(bx + bw)
                ys2.append(by + content_y0 + bh)
            group_boxes[gid] = (
                min(xs1) - GROUP_PAD_X, min(ys1) - GROUP_PAD_TOP,
                max(xs2) + GROUP_PAD_X, max(ys2) + GROUP_PAD_BOT,
            )

    # Grow the canvas so no primitive is clipped at the right or bottom edge.
    # Blocks fill the grid exactly, so only labels / group boxes / edge paths
    # can exceed it; keep a full margin of breathing room beyond the farthest.
    content_right = grid_w - g["margin"]
    content_bottom = grid_h - g["margin"]
    bound_boxes = list(block_rects) + list(group_boxes.values())
    bound_boxes += [info[-1] for info in label_infos]
    # Region headers and group labels are text too: the canvas, and the
    # legend card right of it, make room for them. A region's own far edge
    # (one placed past the blocks) needs only to fit inside the canvas, its
    # 1px edge included, since it carries its own padding: a row region runs
    # across the grid and a column region down the drawing, so only the end
    # along its own axis counts. Neither depends on the canvas size, so the
    # final size is not needed to find them.
    region_list = region_entries(spec, domains, theme)
    region_right = region_bottom = 0
    for _, info, label, *_ in region_list:
        rect = region_rect(info, g, content_y0, grid_w, grid_w, canvas_h,
                           span_canvas_w=False)
        if rect is None:
            continue
        if region_span(g, info)[0] == "cols":
            region_right = max(region_right, rect[2] + REGION_EDGE_ROOM)
        else:
            region_bottom = max(region_bottom, rect[3] + REGION_EDGE_ROOM)
        if label:
            bound_boxes.append(region_header_box(rect, label))
    group_labels = {gid: str(groups[gid].get("label") or gid).upper()
                    for gid in group_boxes}
    bound_boxes += [group_label_box(box, group_labels[gid])
                    for gid, box in group_boxes.items()]
    for *_, pts, _ in rendered_edges:
        for px, py in pts:
            content_right = max(content_right, px)
            content_bottom = max(content_bottom, py)
    for _, _, x2, y2 in bound_boxes:
        content_right = max(content_right, x2)
        content_bottom = max(content_bottom, y2)
    # Column lanes and bands run to the bottom of the drawing, which ends
    # above the notes: the footnotes are not inside any clock domain.
    regions_h = math.ceil(max(canvas_h, content_bottom + g["margin"], region_bottom))
    # Notes are a footnote under everything else, legend card and background
    # regions included, and the canvas widens if one runs past the drawing.
    notes = spec.get("notes") or []
    notes_y0 = 0
    if notes:
        if has_legend:
            content_bottom = max(content_bottom, title_h + LEGEND_PAD_OUTER + legend_h)
        for regions in (spec.get("bands"), spec.get("lanes")):
            for info in (regions.values() if isinstance(regions, dict) else ()):
                rect = region_rect(info, g, content_y0, grid_w, grid_w, regions_h,
                                   span_canvas_w=False)
                if rect is not None:
                    content_bottom = max(content_bottom, rect[3])
        notes_y0 = content_bottom + 30
        content_bottom = notes_y0 + NOTE_STEP * (len(notes) - 1) + 4
        widest = max(text_width(n, 13) for n in notes)
        content_right = max(content_right, g["margin"] + widest - legend_area_w)
    # Round up so the canvas dims stay integers and always fully enclose the
    # (possibly fractional) content extents.
    canvas_w = math.ceil(max(grid_w, content_right + g["margin"], region_right)
                         + legend_area_w)
    canvas_h = math.ceil(max(canvas_h, content_bottom + g["margin"], region_bottom))

    out = []
    out.append('<?xml version="1.0" encoding="UTF-8"?>')
    # The `style="background:..."` attribute fills the SVG element's render
    # area even when the viewer letterboxes or pads around the viewBox; the
    # explicit <rect> below covers the viewBox proper.
    out.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="{canvas_w}" '
               f'height="{canvas_h}" viewBox="0 0 {canvas_w} {canvas_h}" '
               f'font-family="{FONT_STACK}" role="img" '
               f'style="background:{theme["bg"]}">')
    # Accessible name: a README embeds this as an <img>, and the title is
    # what a screen reader announces for it.
    out.append(f'  <title>{esc(spec.get("title") or spec.get("top") or "Block diagram")}'
               f'</title>')

    out.append('  <defs>')
    # `dir: "both"` points marker-start at `<id>-start`. Those used to be
    # referenced but never defined, so the start head silently vanished; they
    # are emitted only for the markers a bidirectional edge actually uses.
    start_markers = {
        kind_attrs.get(e.get("kind", "generic"), kind_attrs["generic"])["marker"]
        for e in spec["edges"] if e.get("dir") == "both"
    }
    # Per-kind arrowheads, matched to the line stroke so they read as one.
    # The buses share one weight and ink, so the head is what tells them
    # apart: AXI-Lite an open triangle, AXI-Stream an open chevron.
    # The open triangle's outline has a round join, so its tip reaches
    # half the outline width (0.4) past the vertex: the vertex sits at 7.6
    # and the drawn tip lands on refX, neither into the block nor short of
    # it. Its hollow is the canvas colour, which it sits on in the gutter.
    solid_head = "M0,0 L0,6 L8,3 z"
    open_head = "M0.6,0.8 L0.6,5.2 L7.6,3 z"
    chevron_head = "M1,0.8 L7.4,3 L1,5.2"
    for marker_id, color, shape in [
        ("ah-solid",  theme["wire"], solid_head),
        ("ah-thin",   theme["wire_soft"], solid_head),
        ("ah-stream", theme["wire"], chevron_head),
        ("ah-axil",   theme["wire"], open_head),
        ("ah-tilelink", theme["wire"], solid_head),
        ("ah-cdc",    theme["wire_soft"], solid_head),
        ("ah-ctl",    theme["wire_soft"], solid_head),
    ]:
        if shape is open_head:
            paint = (f'fill="{theme["bg"]}" stroke="{color}" stroke-width="0.8" '
                     f'stroke-linejoin="round"')
        elif shape is chevron_head:
            paint = (f'fill="none" stroke="{color}" stroke-width="1.2" '
                     f'stroke-linecap="round" stroke-linejoin="round"')
        else:
            paint = f'fill="{color}"'
        for suffix, orient in (("", "auto"), ("-start", "auto-start-reverse")):
            if suffix and marker_id not in start_markers:
                continue
            out.append(f'    <marker id="{marker_id}{suffix}" markerWidth="9" '
                       f'markerHeight="9" refX="8" refY="3" orient="{orient}">'
                       f'<path d="{shape}" {paint}/></marker>')
    out.append('  </defs>')

    out.append(f'  <rect width="{canvas_w}" height="{canvas_h}" '
               f'fill="{theme["bg"]}" id="_canvas_bg"/>')

    if spec.get("title"):
        # Title is centered on the GRID portion of the canvas, not the full
        # canvas - otherwise the legend column pulls the title visually off to
        # the right and away from the diagram it describes.
        out.append(f'  <text x="{grid_w/2:.1f}" y="24" text-anchor="middle" '
                   f'font-size="21" font-weight="600" fill="{theme["ink"]}" '
                   f'letter-spacing="0.2">{esc(spec["title"])}</text>')
    if spec.get("subtitle"):
        out.append(f'  <text x="{grid_w/2:.1f}" y="{subtitle_y}" text-anchor="middle" '
                   f'font-size="14" fill="{theme["ink_soft"]}">'
                   f'{esc(spec["subtitle"])}</text>')

    # Background regions. Bands and lanes share geometry; lanes are just
    # domain-colored regions with a generated domain label.
    regions = []
    for rid, info, label, fill, border, opacity, span_w in region_list:
        rect = region_rect(info, g, content_y0, grid_w, canvas_w, regions_h,
                           span_canvas_w=span_w)
        if rect is not None:
            regions.append((rid, rect, label, fill, border, opacity))
    # What text drawn on the canvas sits over: every region tint, in order.
    layers = [(rect, fill, opacity) for _, rect, _, fill, _, opacity in regions]
    append_regions(out, regions, layers, theme["bg"], shortfalls)

    def soft_text(box, what):
        """ink_soft held to ACCENT_CONTRAST over the tints under `box`."""
        return legible_ink(theme["ink_soft"], box, layers, theme["bg"], what,
                           shortfalls)

    # Group containers (hierarchy depth > 1). Drawn BEFORE blocks so the dashed
    # outline tucks behind member blocks and only shows through the gutters.
    # IDs prefixed `group_` so the geometry validator can skip them - they're
    # not real blocks and arrows are allowed to cross their borders.
    for gid, (gx1, gy1, gx2, gy2) in group_boxes.items():
        out.append(
            f'  <rect id="group_{esc(gid)}" x="{gx1:.0f}" y="{gy1:.0f}" '
            f'width="{gx2 - gx1:.0f}" height="{gy2 - gy1:.0f}" fill="none" '
            f'stroke="{theme["border"]}" stroke-width="1.2" '
            f'stroke-dasharray="{GROUP_DASH}" rx="10" data-role="region"/>'
        )
        glabel = group_labels[gid]
        ink = soft_text(group_label_box((gx1, gy1), glabel), glabel)
        out.append(
            f'  <text x="{gx1 + 14:.0f}" y="{gy1 + 18:.0f}" '
            f'font-size="{GROUP_LABEL_FONT}" font-weight="600" '
            f'letter-spacing="{GROUP_LABEL_TRACKING}" '
            f'fill="{ink}" data-role="group-label">{esc(glabel)}</text>'
        )

    for b in blocks:
        x, y, w, h = block_rect(g, b)
        y += content_y0
        # Every block is a card; what it belongs to is the accent bar, so a
        # block's text is always ink on the card and never fights its fill.
        border_color = theme["border"]
        dash_attr = ""
        if b.get("external"):
            border_color = theme["ext_border"]
            dash_attr = f' stroke-dasharray="{EXTERNAL_DASH}"'
        if b.get("optional"):
            border_color = theme["ext_border"]
            dash_attr = f' stroke-dasharray="{OPTIONAL_DASH}"'
        if b.get("role") in roles:
            accents = [roles[b["role"]]["accent"]]
        else:
            accents = [domains.get(b.get(f, ""), {}).get("accent", theme["border"])
                       for f in ("domain", "domain_b") if b.get(f)]
        text_fill, detail_fill = theme["ink"], theme["ink_soft"]
        out.append(f'  <rect id="{esc(b["id"])}" x="{x:.0f}" y="{y:.0f}" '
                   f'width="{w}" height="{h}" fill="{theme["card"]}" '
                   f'stroke="{border_color}" stroke-width="1.2" '
                   f'rx="{BLOCK_RX}"{dash_attr} data-role="block"/>')
        for side, color in zip(accent_sides(b, roles), accents):
            # One decimal, not whole pixels: on a sliver of a block the bar
            # is under a pixel, and rounding it to 0 would drop it.
            bx, by, bw, bh = (_px(v) for v in accent_bar_rect(x, y, w, h, side))
            out.append(f'  <rect x="{bx}" y="{by}" width="{bw}" '
                       f'height="{bh}" rx="{min(2, float(bw) / 2, float(bh) / 2):g}" '
                       f'fill="{color}" '
                       f'data-role="accent" data-owner="{esc(b["id"])}" '
                       f'data-side="{side}"/>')
        rows = block_label_rows(b, x, y, w, h)
        cx = rows[0][4]
        # The module name in monospace, so it reads as the RTL identifier.
        mono_attr = f' font-family="{MONO_STACK}"' if b.get("mono") else ""
        explicit_lines = b.get("lines")
        if explicit_lines:
            # Two-line blocks can use near-standard label size. Three or more
            # lines switch to compact type so dense SoC blocks keep text inside
            # the rectangle even when local `h` overrides make blocks short
            # (gridmodel.block_label_rows sets the sizes and baselines).
            # The first line is the block's name; the rest are detail, set
            # lighter so the name still reads first in a dense block.
            for i, (line, font, _, _, _, base) in enumerate(rows):
                style = (f'font-weight="600"{mono_attr} fill="{text_fill}"' if i == 0
                         else f'font-weight="400" fill="{detail_fill}"')
                out.append(f'  <text data-role="block-label" '
                           f'data-owner="{esc(b["id"])}" '
                           f'x="{cx:.0f}" y="{base:.0f}" '
                           f'text-anchor="middle" font-size="{font}" '
                           f'{style}>{esc(line)}</text>')
        else:
            label = b.get("label", b["id"])
            sublabel = b.get("sublabel")
            if sublabel:
                cy_main, cy_sub = rows[0][5], rows[1][5]
                out.append(f'  <text data-role="block-label" '
                           f'data-owner="{esc(b["id"])}" '
                           f'x="{cx:.0f}" y="{cy_main:.0f}" '
                           f'text-anchor="middle" font-size="18" font-weight="600"'
                           f'{mono_attr} fill="{text_fill}">{esc(label)}</text>')
                out.append(f'  <text data-role="block-label" '
                           f'data-owner="{esc(b["id"])}" '
                           f'x="{cx:.0f}" y="{cy_sub:.0f}" '
                           f'text-anchor="middle" font-size="15" '
                           f'fill="{detail_fill}">{esc(sublabel)}</text>')
            else:
                lines = [label]
                cy = rows[0][5]
                out.append(f'  <text data-role="block-label" '
                           f'data-owner="{esc(b["id"])}" '
                           f'x="{cx:.0f}" y="{cy:.0f}" '
                           f'text-anchor="middle" font-size="18" font-weight="600"'
                           f'{mono_attr} fill="{text_fill}">{esc(lines[0])}</text>')

    if label_infos:
        out.append('  <mask id="edge-label-clearance" maskUnits="userSpaceOnUse">')
        out.append(f'    <rect width="{canvas_w}" height="{canvas_h}" fill="#ffffff"/>')
        for _, _, _, _, _, rect in label_infos:
            x1, y1, x2, y2 = rect
            pad = 2
            out.append(
                f'    <rect x="{x1 - pad:.1f}" y="{y1 - pad:.1f}" '
                f'width="{x2 - x1 + pad * 2:.1f}" '
                f'height="{y2 - y1 + pad * 2:.1f}" fill="#000000"/>'
            )
        out.append('  </mask>')

    mask_attr = ' mask="url(#edge-label-clearance)"' if label_infos else ""

    for edge_idx, (e, from_pt, to_pt, attrs, pts, eid) in enumerate(rendered_edges):
        d = path_d(pts)
        dash_attr = f' stroke-dasharray="{attrs["dash"]}"' if attrs.get("dash") else ""
        if attrs.get("cap"):
            dash_attr += f' stroke-linecap="{attrs["cap"]}"'
        # `dir: "both"` is how a bus that carries traffic in both directions
        # gets drawn as one wire instead of two edges fighting for the same
        # channel - and two edges was the only way to say it before.
        start_attr = ""
        if e.get("dir") == "both":
            start_attr = f' marker-start="url(#{attrs["marker"]}-start)"'
        # Members of a net overlap along their shared trunk on purpose; the
        # validator reads data-net to tell that apart from two wires colliding.
        key = edge_nets[edge_idx]
        net_attr = f' data-net="{esc(net_attr_value(key))}"' if key else ""
        out.append(f'  <path id="{esc(eid)}" d="{d}" '
                   f'stroke="{attrs["stroke"]}" stroke-width="{attrs["stroke_width"]}" '
                   f'fill="none" marker-end="url(#{attrs["marker"]})"{start_attr}'
                   f'{dash_attr}{mask_attr} data-role="edge" '
                   f'data-from="{esc(e["from"])}" data-to="{esc(e["to"])}"{net_attr}/>')

    # A dot where a net branches, so a tee reads as a connection and not as
    # two wires that happen to touch.
    for idx, (e, *_, attrs, pts, eid) in enumerate(rendered_edges):
        j = junction_by_edge.get(idx)
        if j is not None:
            out.append(f'  <circle cx="{j[0]:.1f}" cy="{j[1]:.1f}" r="{JUNCTION_R}" '
                       f'fill="{attrs["stroke"]}" data-role="junction"/>')

    for eid, label, lx, ly, font, rect in label_infos:
        ink = soft_text(rect, label)
        out.append(f'  <text data-role="edge-label" data-owner="{esc(eid)}" '
                   f'x="{lx:.1f}" y="{ly:.1f}" text-anchor="middle" '
                   f'font-size="{font}" fill="{ink}">{esc(label)}</text>')

    if has_legend:
        lx = canvas_w - LEGEND_W - LEGEND_PAD_OUTER
        ly = title_h + LEGEND_PAD_OUTER
        out.append(
            f'  <rect id="legend_card" x="{lx}" y="{ly}" '
            f'width="{LEGEND_W}" height="{legend_h}" '
            f'fill="{theme["legend_bg"]}" stroke="{theme["legend_bord"]}" '
            f'stroke-width="1" rx="6" data-role="legend"/>'
        )
        cur_y = ly + LEGEND_PAD_INNER

        def legend_header(text):
            out.append(
                f'  <text x="{lx + LEGEND_W / 2:.0f}" '
                f'y="{cur_y + 14:.0f}" text-anchor="middle" font-size="13" '
                f'font-weight="700" fill="{theme["ink"]}" '
                f'letter-spacing="0.4">{text}</text>'
            )

        swatch_sections = []
        if legend_domains:
            swatch_sections.append(("Clock domains", [
                (info, f'{name}  {info["freq_mhz"]} MHz'
                 if info.get("freq_mhz") is not None else name)
                for name, info in legend_domains.items()
            ]))
        if used_roles:
            swatch_sections.append(("Functions", [
                (roles[r], roles[r].get("label") or r) for r in used_roles
            ]))
        if has_optional:
            swatch_sections.append(("Blocks", [
                ({"dash": OPTIONAL_DASH}, "Optional (generate)"),
            ]))
        for n, (header, rows) in enumerate(swatch_sections):
            if n:
                cur_y += LEGEND_SECTION_GAP
            legend_header(header)
            cur_y += LEGEND_HEADER_H
            for info, txt in rows:
                sw_x = lx + LEGEND_PAD_INNER
                sw_y = cur_y + (LEGEND_ROW_H - LEGEND_SWATCH_H) / 2
                # A miniature card: the same edge and accent bar as a block.
                edge = theme["ext_border"] if info.get("dash") else theme["border"]
                out.append(
                    f'  <rect x="{sw_x}" y="{sw_y:.0f}" '
                    f'width="{LEGEND_SWATCH_W}" height="{LEGEND_SWATCH_H}" '
                    f'fill="{theme["card"]}" stroke="{edge}" '
                    f'stroke-width="1" rx="3"'
                    + (f' stroke-dasharray="{info["dash"]}"' if info.get("dash") else "")
                    + '/>'
                )
                if info.get("accent"):
                    out.append(
                        f'  <rect x="{sw_x + 2}" y="{sw_y + 3:.0f}" width="4" '
                        f'height="{LEGEND_SWATCH_H - 6}" rx="1" '
                        f'fill="{info["accent"]}" data-role="legend-accent" '
                        f'data-owner="{esc(txt)}"/>'
                    )
                out.append(
                    f'  <text x="{sw_x + LEGEND_SWATCH_W + 10}" '
                    f'y="{cur_y + LEGEND_ROW_H / 2 + 5:.0f}" font-size="13" '
                    f'fill="{theme["ink"]}">{esc(txt)}</text>'
                )
                cur_y += LEGEND_ROW_H
        if used_kinds and legend_mode != "compact":
            if swatch_sections:
                cur_y += LEGEND_SECTION_GAP
            legend_header("Connection styles")
            cur_y += LEGEND_HEADER_H
            descriptions = {
                "axi-mm":     "AXI-MM data bus",
                "axi-lite":   "AXI4-Lite control",
                "axi-stream": "AXI-Stream",
                "tilelink":   "TileLink / TL-UL",
                "cdc":        "CDC traversal (re-clocked)",
                "control":    "Control / sequencing",
                "generic":    "Generic / discrete",
            }
            for k in used_kinds:
                attrs = kind_attrs[k]
                dash = (f' stroke-dasharray="{attrs["dash"]}"'
                        if attrs.get("dash") else "")
                if attrs.get("cap"):
                    dash += f' stroke-linecap="{attrs["cap"]}"'
                arrow_x = lx + LEGEND_PAD_INNER
                arrow_y = cur_y + LEGEND_ROW_H / 2
                out.append(
                    f'  <path id="legend-arrow-{esc(k)}" '
                    f'd="M {arrow_x},{arrow_y:.1f} '
                    f'L {arrow_x + LEGEND_ARROW_W},{arrow_y:.1f}" '
                    f'stroke="{attrs["stroke"]}" '
                    f'stroke-width="{attrs["stroke_width"]}" fill="none" '
                    f'marker-end="url(#{attrs["marker"]})"{dash}/>'
                )
                out.append(
                    f'  <text x="{arrow_x + LEGEND_ARROW_W + 10}" '
                    f'y="{cur_y + LEGEND_ROW_H / 2 + 5:.0f}" font-size="13" '
                    f'fill="{theme["ink"]}">'
                    f'{esc(descriptions.get(k, k))}</text>'
                )
                cur_y += LEGEND_ROW_H

    # Notes sit under every region (regions_h ends above notes_y0): plain ink.
    for i, note in enumerate(notes):
        out.append(f'  <text x="{g["margin"]}" y="{notes_y0 + i * NOTE_STEP:.0f}" '
                   f'font-size="13" font-style="italic" fill="{theme["ink_soft"]}" '
                   f'data-role="note">{esc(note)}</text>')

    for what, ratio in shortfalls:
        print(f"warning: {theme_name} theme: {str(what)!r} reads at only "
              f"{ratio:.2f}:1 over the lanes and bands stacked under it; "
              f"validate_spec allows at most {MAX_REGION_DEPTH} to overlap.",
              file=sys.stderr)
    out.append('</svg>')
    return out


# Attributes that may differ between the light and dark renders of one spec.
# Everything else - geometry, ids, text - must match, or the two layouts have
# diverged and merging them would draw nonsense.
THEMED_ATTRS = {"fill", "stroke"}
_TAG_RE = re.compile(r"<[^<>]+>")
_ATTR_RE = re.compile(r'([\w:-]+)="([^"]*)"')


def merge_auto_theme(light, dark):
    """Fold a dark render into a light one as `prefers-color-scheme` CSS.

    Layout does not depend on the theme, so the two renders are the same
    elements in the same order and differ only in colour. Each colour that
    differs keeps its light value as the presentation attribute and gains a
    class that a dark-scheme rule overrides: CSS beats presentation
    attributes, and a renderer without CSS falls back to the light theme.
    The canvas background moves from the inline `style` (which would beat the
    stylesheet) into the stylesheet itself.

    Every rule is scoped to an id on the root `<svg>`, derived from the
    drawing so it is stable across renders. An SVG inlined into an HTML page
    shares the page's stylesheet: a bare `svg` selector painted every SVG on
    the page, and two inlined diagrams overrode each other's classes.
    """
    if len(light) != len(dark):
        raise RuntimeError("auto theme: light and dark renders diverged")
    classes = {}
    backgrounds = None
    out = []
    for lline, dline in zip(light, dark):
        if lline == dline:
            out.append(lline)
            continue
        ltags, dtags = _TAG_RE.findall(lline), _TAG_RE.findall(dline)
        if len(ltags) != len(dtags) or _TAG_RE.sub("", lline) != _TAG_RE.sub("", dline):
            raise RuntimeError(f"auto theme: renders diverged at {lline.strip()!r}")
        merged = []
        for ltag, dtag in zip(ltags, dtags):
            if ltag == dtag:
                merged.append(ltag)
                continue
            la, da = dict(_ATTR_RE.findall(ltag)), dict(_ATTR_RE.findall(dtag))
            diff = {k: da.get(k) for k in la.keys() | da.keys() if la.get(k) != da.get(k)}
            if not set(diff) <= THEMED_ATTRS | {"style"} or "class" in la:
                raise RuntimeError(f"auto theme: renders diverged at {ltag!r}")
            if "style" in diff:
                backgrounds = (la["style"], da["style"])
                ltag = ltag.replace(f' style="{la["style"]}"', "")
            css = tuple(sorted((k, v) for k, v in diff.items() if k != "style"))
            if css:
                cls = classes.setdefault(css, f"hd-dk{len(classes)}")
                end = "/>" if ltag.endswith("/>") else ">"
                ltag = f'{ltag[:-len(end)]} class="{cls}"{end}'
            merged.append(ltag)
        texts = _TAG_RE.split(lline)
        out.append("".join(t + m for t, m in zip(texts, [*merged, ""])))

    # Both renders feed the id: two specs can draw the same light theme yet
    # differ in dark (an explicit role colour), and sharing an id would let
    # one's dark rules repaint the other. Length-prefixed, so no split of the
    # two texts is ambiguous.
    light_text, dark_text = "\n".join(light), "\n".join(dark)
    digest = hashlib.sha1(f"{len(light_text)}:{light_text}{dark_text}".encode())
    root = "hd-" + digest.hexdigest()[:10]
    dark_rules = [
        f"      #{root} .{cls} {{ {'; '.join(f'{k}: {v}' for k, v in css)} }}"
        for css, cls in classes.items()
    ]
    style = ["  <style>"]
    if backgrounds:
        style.append(f"    #{root} {{ {backgrounds[0]} }}")
        dark_rules.insert(0, f"      #{root} {{ {backgrounds[1]} }}")
    style += ["    @media (prefers-color-scheme: dark) {", *dark_rules, "    }",
              "  </style>"]
    # Ahead of everything it styles, but after <title>, which accessibility
    # tools expect as the first child.
    at = next(i for i, line in enumerate(out) if line.startswith("<svg"))
    out[at] = out[at].replace("<svg ", f'<svg id="{root}" ', 1)
    at += 1
    if out[at].lstrip().startswith("<title>"):
        at += 1
    return out[:at] + style + out[at:]


def render(spec_path, out_path, theme_override=None):
    with open(spec_path, encoding="utf-8") as f:
        spec = json.load(f)
    theme_name = theme_name_of(spec, theme_override)
    # Once, before any copy: the summary below reads the cleaned spec too.
    sanitize_unchecked(spec)
    if theme_name == "auto":
        light = build_svg(copy.deepcopy(spec), "light")
        dark = build_svg(copy.deepcopy(spec), "dark", quiet=True)
        out = merge_auto_theme(light, dark)
    else:
        out = build_svg(spec, theme_name)
    # LF on every OS, so a sample rendered on Windows matches the tracked one.
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out))
    print(f"Wrote {out_path}: {len(spec['blocks'])} blocks, {len(spec['edges'])} edges, "
          f"{len(spec.get('domains') or {})} domains, theme={theme_name}")


def main():
    parser = argparse.ArgumentParser(
        prog="render.py",
        description="Render an HDL block-diagram SVG from a JSON architecture spec.",
    )
    parser.add_argument("spec", help="input spec (.json)")
    parser.add_argument("output", help="output diagram (.svg)")
    parser.add_argument("--theme", choices=("light", "dark", "auto"),
                        help="override the spec's theme")
    parser.add_argument("--skip-spec-check", action="store_true",
                        help="render without validating the spec first "
                             "(not recommended; the checks are cheap)")
    args = parser.parse_args()

    # Validate before rendering rather than trusting the caller to run three
    # commands in the right order. A spec missing a required field used to die
    # in the middle of layout with a bare KeyError traceback.
    if not args.skip_spec_check:
        try:
            with open(args.spec, encoding="utf-8") as f:
                spec = json.load(f)
        except FileNotFoundError:
            print(f"error: no such spec file: {args.spec}", file=sys.stderr)
            return 2
        except json.JSONDecodeError as exc:
            print(f"error: {args.spec} is not valid JSON: {exc}", file=sys.stderr)
            return 2
        errors = validate_spec.validate(spec)
        if errors:
            print(f"error: {args.spec} has {len(errors)} spec problem(s); "
                  f"nothing was rendered:", file=sys.stderr)
            for i, e in enumerate(errors, 1):
                print(f"  {i}. {e}", file=sys.stderr)
            return 1

    render(args.spec, args.output, args.theme)
    return 0


if __name__ == "__main__":
    sys.exit(main())
