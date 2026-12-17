"""Shared text metrics and orthogonal-geometry primitives.

Author: Leonardo Capossio - bard0 design - hello@bard0.com
Year:   2026

render.py places labels and routes wires; validate.py re-derives the same
quantities from the emitted SVG and validate_spec.py predicts them from the
JSON. All three must measure identically or the validators fight the renderer,
so the metrics table and the rectangle / segment predicates live here once
instead of being copied per file.
"""

import itertools

# Per-glyph advance widths (1/1000 em) for the Helvetica / Arial-class sans
# stack the renderer emits, from the Adobe AFM metrics. Summing real advances
# is what makes the text checks honest: a monospace "len * 0.55" ratio scores
# "WWMM" and "iiil" identically, which produces both phantom text overlaps and
# missed real ones. Arial is metrically near-identical to Helvetica and these
# ratios are stable across the sans faces in the stack, so this beats a flat
# factor even when the viewer substitutes a font.
GLYPH_ADVANCE = {
    " ": 278, "!": 278, '"': 355, "#": 556, "$": 556, "%": 889, "&": 667,
    "'": 191, "(": 333, ")": 333, "*": 389, "+": 584, ",": 278, "-": 333,
    ".": 278, "/": 278, "0": 556, "1": 556, "2": 556, "3": 556, "4": 556,
    "5": 556, "6": 556, "7": 556, "8": 556, "9": 556, ":": 278, ";": 278,
    "<": 584, "=": 584, ">": 584, "?": 556, "@": 1015, "A": 667, "B": 667,
    "C": 722, "D": 722, "E": 667, "F": 611, "G": 778, "H": 722, "I": 278,
    "J": 500, "K": 667, "L": 556, "M": 833, "N": 722, "O": 778, "P": 667,
    "Q": 778, "R": 722, "S": 667, "T": 611, "U": 722, "V": 667, "W": 944,
    "X": 667, "Y": 667, "Z": 611, "[": 278, "\\": 278, "]": 278, "^": 469,
    "_": 556, "`": 333, "a": 556, "b": 556, "c": 500, "d": 556, "e": 556,
    "f": 278, "g": 556, "h": 556, "i": 222, "j": 222, "k": 500, "l": 222,
    "m": 833, "n": 556, "o": 556, "p": 556, "q": 556, "r": 333, "s": 500,
    "t": 278, "u": 556, "v": 500, "w": 722, "x": 500, "y": 500, "z": 500,
    "{": 334, "|": 260, "}": 334, "~": 584,
}
GLYPH_ADVANCE_DEFAULT = 556  # unknown / non-ASCII glyph: a typical lowercase advance

# Bold faces are wider than book at the same size. One flat ratio over the book
# metrics is far closer than ignoring weight, which is what block labels
# (weight 600/700) need so their overflow check isn't optimistic.
BOLD_WIDTH_RATIO = 1.06

# Monospace faces (Consolas, Menlo, DejaVu Sans Mono) advance ~0.6 em per
# glyph whatever the weight; the proportional table would under-measure them.
MONO_ADVANCE = 0.6

EPS = 1e-6


def text_width(s, font_size, bold=False, mono=False):
    """Rendered advance width of *s* at *font_size* px, via proportional metrics."""
    if mono:
        return len(str(s)) * MONO_ADVANCE * font_size
    ems = sum(GLYPH_ADVANCE.get(ch, GLYPH_ADVANCE_DEFAULT) for ch in str(s))
    w = ems / 1000.0 * font_size
    return w * BOLD_WIDTH_RATIO if bold else w


# A box is never narrower than one average glyph: "I" or "1" measures under
# a third of an em, but the ink still needs room around it.
MIN_TEXT_EM = 0.6


def text_box_width(s, font_size, bold=False, mono=False):
    """Width both validators box *s* at: its advance, at least MIN_TEXT_EM."""
    return max(text_width(s, font_size, bold=bold, mono=mono),
               font_size * MIN_TEXT_EM)


def text_rect_from_baseline(lx, ly, text_w, text_h):
    """Bounding box of centred text drawn with its baseline at (lx, ly)."""
    return (
        lx - text_w / 2,
        ly - text_h * 0.85,
        lx + text_w / 2,
        ly + text_h * 0.15,
    )


def rect_overlap_area(r1, r2):
    """Area shared by two (x1, y1, x2, y2) rectangles; 0.0 when disjoint."""
    x1a, y1a, x2a, y2a = r1
    x1b, y1b, x2b, y2b = r2
    return max(0.0, min(x2a, x2b) - max(x1a, x1b)) * max(
        0.0, min(y2a, y2b) - max(y1a, y1b)
    )


def rects_overlap(r1, r2, tol=0.0):
    """Do two rectangles share interior area, allowing *tol* px of slop?

    `tol` shrinks both boxes, so rectangles that merely touch or overlap by a
    rounding artefact are not reported.
    """
    x1a, y1a, x2a, y2a = r1
    x1b, y1b, x2b, y2b = r2
    return (
        min(x2a, x2b) - max(x1a, x1b) > tol
        and min(y2a, y2b) - max(y1a, y1b) > tol
    )


def inflate(rect, pad):
    x1, y1, x2, y2 = rect
    return (x1 - pad, y1 - pad, x2 + pad, y2 + pad)


def seg_rect_clip(seg, rect):
    """Does the segment overlap the closed rectangle for more than a point?
    (Liang-Barsky.)

    Used for both orthogonal and arbitrary segments. A segment running along
    a rectangle edge counts - it lies in the closed rectangle for its whole
    shared length - while one that only touches it at a single point (a
    corner, or an endpoint on an edge) does not. The router leans on the
    first: a wire laid on a halo's edge is inside the halo.
    """
    (px1, py1), (px2, py2) = seg
    x1, y1, x2, y2 = rect
    dx = px2 - px1
    dy = py2 - py1
    t_min, t_max = 0.0, 1.0
    for p, q in ((-dx, px1 - x1), (dx, x2 - px1), (-dy, py1 - y1), (dy, y2 - py1)):
        if p == 0:
            if q < 0:
                return False
        else:
            t = q / p
            if p < 0:
                if t > t_max:
                    return False
                t_min = max(t_min, t)
            else:
                if t < t_min:
                    return False
                t_max = min(t_max, t)
    return (t_max - t_min) > 1e-3


def is_horizontal(seg):
    return abs(seg[0][1] - seg[1][1]) < EPS


def is_vertical(seg):
    return abs(seg[0][0] - seg[1][0]) < EPS


def seg_bounds(seg):
    (x1, y1), (x2, y2) = seg
    return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)


def segments_cross(s1, s2, tol=EPS):
    """Intersection point of a horizontal and a vertical segment, or None.

    Only genuine crossings count: the two segments must meet strictly inside
    both spans, so wires that merely touch end-to-end (a shared corner, a
    T-junction at a port) are not reported as crossing each other.
    """
    if is_horizontal(s1) and is_vertical(s2):
        h, v = s1, s2
    elif is_vertical(s1) and is_horizontal(s2):
        h, v = s2, s1
    else:
        return None
    hy = h[0][1]
    vx = v[0][0]
    hx1, hx2 = sorted((h[0][0], h[1][0]))
    vy1, vy2 = sorted((v[0][1], v[1][1]))
    if hx1 + tol < vx < hx2 - tol and vy1 + tol < hy < vy2 - tol:
        return (vx, hy)
    return None


def collinear_overlap(s1, s2, min_len=0.0):
    """Overlap of two parallel, collinear segments as (length, midpoint).

    Returns None when the segments are not collinear or share less than
    *min_len* px.
    """
    if is_horizontal(s1) and is_horizontal(s2) and abs(s1[0][1] - s2[0][1]) < EPS:
        a1, a2 = sorted((s1[0][0], s1[1][0]))
        b1, b2 = sorted((s2[0][0], s2[1][0]))
        lo, hi = max(a1, b1), min(a2, b2)
        if hi - lo >= min_len:
            return hi - lo, ((lo + hi) / 2, s1[0][1])
        return None
    if is_vertical(s1) and is_vertical(s2) and abs(s1[0][0] - s2[0][0]) < EPS:
        a1, a2 = sorted((s1[0][1], s1[1][1]))
        b1, b2 = sorted((s2[0][1], s2[1][1]))
        lo, hi = max(a1, b1), min(a2, b2)
        if hi - lo >= min_len:
            return hi - lo, (s1[0][0], (lo + hi) / 2)
        return None
    return None


def parallel_gap(s1, s2):
    """Perpendicular distance between two parallel segments whose spans overlap.

    Returns None when the segments are not parallel or do not run alongside
    each other at all. Two wires closer than a label's height read as one
    bundle, so both the router and the validator need this measure.
    """
    if is_horizontal(s1) and is_horizontal(s2):
        a1, a2 = sorted((s1[0][0], s1[1][0]))
        b1, b2 = sorted((s2[0][0], s2[1][0]))
        if min(a2, b2) - max(a1, b1) <= 0:
            return None
        return abs(s1[0][1] - s2[0][1])
    if is_vertical(s1) and is_vertical(s2):
        a1, a2 = sorted((s1[0][1], s1[1][1]))
        b1, b2 = sorted((s2[0][1], s2[1][1]))
        if min(a2, b2) - max(a1, b1) <= 0:
            return None
        return abs(s1[0][0] - s2[0][0])
    return None


def simplify_path(points):
    """Drop duplicate and collinear intermediate points from an orthogonal path."""
    pts = [points[0]]
    for p in points[1:]:
        if abs(p[0] - pts[-1][0]) < EPS and abs(p[1] - pts[-1][1]) < EPS:
            continue
        pts.append(p)
    if len(pts) < 3:
        return pts
    out = [pts[0]]
    for prev, cur, nxt in zip(pts, pts[1:], pts[2:], strict=False):
        same_x = abs(prev[0] - cur[0]) < EPS and abs(cur[0] - nxt[0]) < EPS
        same_y = abs(prev[1] - cur[1]) < EPS and abs(cur[1] - nxt[1]) < EPS
        if not (same_x or same_y):
            out.append(cur)
    out.append(pts[-1])
    return out


def on_segment(pt, seg):
    """Does `pt` lie on the orthogonal segment `seg` (ends included)?"""
    (x1, y1), (x2, y2) = seg
    return (min(x1, x2) - EPS <= pt[0] <= max(x1, x2) + EPS
            and min(y1, y2) - EPS <= pt[1] <= max(y1, y2) + EPS)


def path_after(points, pt):
    """The tail of `points` from `pt`, which lies on the path, to the end."""
    for i, seg in enumerate(itertools.pairwise(points)):
        if on_segment(pt, seg):
            return [pt, *points[i + 1:]]
    return None


def path_length(points):
    return sum(
        abs(a[0] - b[0]) + abs(a[1] - b[1])
        for a, b in itertools.pairwise(points)
    )
