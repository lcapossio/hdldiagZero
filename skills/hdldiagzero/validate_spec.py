#!/usr/bin/env python3
"""
Validate the JSON architecture spec before invoking the renderer. Catches
structural problems that would otherwise produce a broken or visually wrong
SVG: missing block ids in edges, duplicate cells, unknown domains, wrong
field types, malformed colors, etc.

Author: Leonardo Capossio - bard0 design - hello@bard0.com
Year:   2026

Usage:
    python validate_spec.py <spec.json>

Exit code: 0 on PASS (possibly with warnings), 1 on FAIL (with numbered
reasons), 2 on usage error.
"""

import json
import re
import sys
from pathlib import Path

from geometry import rects_overlap, text_box_width, text_rect_from_baseline
from gridmodel import (
    ACCENT_LABEL_GAP,
    MAX_REGION_DEPTH,
    OPPOSITE_SIDE,
    accent_bar_rect,
    accent_sides,
    block_label_layout,
    block_label_rows,
    block_rect,
    cdc_face,
    cdc_side_of,
    face_reach,
    grid_of,
    rect_gap,
    region_depth,
    where_from,
)

VALID_KINDS = {
    "axi-mm", "axi-lite", "axi-stream", "tilelink", "cdc", "control", "generic",
}
# Bus widths as engineers actually write them. The old pattern rejected ':',
# '[', ']' and '.', so the very form validate.py recommends in its own
# BITWIDTH message - '[31:0]' - was refused by the spec validator, and so were
# '1.5 Gbps' and 'x4'.
WIDTH_RE = re.compile(r"^(\d+b?|[A-Za-z0-9_/+\-.:\[\]x× ]{1,32})$")
VALID_THEMES = {"light", "dark", "auto"}
VALID_ROUTE_MODES = {"auto", "direct", "orthogonal"}
VALID_LEGENDS = {"right", "compact", "none"}
VALID_SIDES = {"left", "right", "top", "bottom"}
VALID_DIRS = {"forward", "both"}
GRID_FIELDS = {"cell_w", "cell_h", "gutter_x", "gutter_y", "margin"}
DOMAIN_FIELDS = {"freq_mhz", "color", "border"}
ROLE_FIELDS = {"label", "color", "border"}
GROUP_FIELDS = {"label"}
LANE_FIELDS = {"rows", "cols"}
BAND_FIELDS = {"label", "rows", "cols", "color", "border"}
BLOCK_FIELDS = {
    "id", "label", "sublabel", "domain", "domain_b", "external", "row", "col",
    "group", "w", "h", "side", "cdc_side", "lines", "role", "optional", "mono",
}
EDGE_FIELDS = {"from", "to", "kind", "width", "route", "label", "dir",
               "from_side", "to_side", "net"}
ROUTE_FIELDS = {"mode", "points"}
LABEL_FIELDS = {"dx", "dy", "segment", "t"}
TOP_FIELDS = {
    "title", "subtitle", "notes", "top", "theme", "legend", "grid", "domains", "roles",
    "groups", "lanes", "bands", "blocks", "edges",
}

_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _is_int(v) -> bool:
    """True for genuine ints. Rejects bool (Python's bool is int)."""
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v) -> bool:
    return _is_int(v) or isinstance(v, float)


def _is_grid_coord(v) -> bool:
    """True for non-bool ints/floats on the 0.25 placement grid."""
    if not _is_number(v) or isinstance(v, bool):
        return False
    return abs(float(v) * 4 - round(float(v) * 4)) < 1e-9


def _is_color(v) -> bool:
    return isinstance(v, str) and bool(_HEX_COLOR.match(v))


def _check_unknown_keys(d, known, prefix, errors):
    for k in d:
        if k not in known:
            errors.append(f"{prefix}: unknown field '{k}'")


def validate(spec):
    errors = []

    if not isinstance(spec, dict):
        return ["spec: top level must be an object"]

    _check_unknown_keys(spec, TOP_FIELDS, "spec", errors)

    # title / top
    for f in ("title", "subtitle", "top"):
        if f in spec and not isinstance(spec[f], str):
            errors.append(f"{f}: must be a string")
    notes = spec.get("notes")
    if notes is not None and not (
        isinstance(notes, list) and notes
        and all(isinstance(n, str) and n.strip() for n in notes)
    ):
        errors.append("notes: must be a non-empty list of non-empty strings")

    # theme
    theme = spec.get("theme")
    if theme is not None and theme not in VALID_THEMES:
        errors.append(f"theme: '{theme}' is not one of {sorted(VALID_THEMES)}")

    # legend
    legend = spec.get("legend")
    if legend is not None:
        if isinstance(legend, bool):
            pass
        elif not isinstance(legend, str) or legend not in VALID_LEGENDS:
            errors.append(
                f"legend: must be a boolean or one of {sorted(VALID_LEGENDS)} "
                f"(got {legend!r})"
            )

    # grid
    grid = spec.get("grid")
    if grid is not None:
        if not isinstance(grid, dict):
            errors.append("grid: must be an object")
        else:
            _check_unknown_keys(grid, GRID_FIELDS, "grid", errors)
            for k, v in grid.items():
                if k not in GRID_FIELDS:
                    continue
                # Pixel-like dimensions: positive ints. Reject floats (NaN/inf
                # would produce broken SVG) and bools (subclass of int).
                if not _is_int(v):
                    errors.append(
                        f"grid.{k}: must be a non-negative int "
                        f"(got {type(v).__name__} = {v!r})"
                    )
                elif v < 0:
                    errors.append(f"grid.{k}: must be non-negative")

    # domains
    domains = spec.get("domains", {})
    if not isinstance(domains, dict):
        errors.append("domains: must be an object (key -> {color, freq_mhz, ...})")
        domains = {}
    else:
        for name, info in domains.items():
            if not isinstance(name, str) or not name:
                errors.append(f"domains: key '{name!r}' must be a non-empty string")
                continue
            if not isinstance(info, dict):
                errors.append(f"domain '{name}': must be an object")
                continue
            _check_unknown_keys(info, DOMAIN_FIELDS, f"domain '{name}'", errors)
            if "freq_mhz" in info and not _is_number(info["freq_mhz"]):
                errors.append(f"domain '{name}': freq_mhz must be a number")
            if "color" in info and not _is_color(info["color"]):
                errors.append(
                    f"domain '{name}': color must be a hex color string "
                    f"like '#42A5F5' (got {info['color']!r})"
                )
            if "border" in info and not _is_color(info["border"]):
                errors.append(
                    f"domain '{name}': border must be a hex color string "
                    f"(got {info['border']!r})"
                )

    # roles (optional). Functional colouring: a block with a `role` takes its
    # role's accent instead of its clock domain's. In a single-clock design every
    # block shares one domain colour, which carries no information at all.
    roles = spec.get("roles")
    if roles is not None and not isinstance(roles, dict):
        errors.append("roles: must be an object (key -> {label, color, border})")
        roles = {}
    elif isinstance(roles, dict):
        for name, info in roles.items():
            if not isinstance(name, str) or not name:
                errors.append(f"roles: key '{name!r}' must be a non-empty string")
                continue
            if not isinstance(info, dict):
                errors.append(f"role '{name}': must be an object")
                continue
            _check_unknown_keys(info, ROLE_FIELDS, f"role '{name}'", errors)
            if "label" in info and not isinstance(info["label"], str):
                errors.append(f"role '{name}': label must be a string")
            for f in ("color", "border"):
                if f in info and not _is_color(info[f]):
                    errors.append(
                        f"role '{name}': {f} must be a hex color string "
                        f"(got {info[f]!r})"
                    )
    else:
        roles = {}

    # groups (optional). Hierarchical containers drawn as dashed rectangles
    # around member blocks at depth > 1.
    groups = spec.get("groups")
    if groups is not None and not isinstance(groups, dict):
        errors.append("groups: must be an object (key -> {label})")
        groups = {}
    elif isinstance(groups, dict):
        for name, info in groups.items():
            if not isinstance(name, str) or not name:
                errors.append(f"groups: key '{name!r}' must be a non-empty string")
                continue
            if not isinstance(info, dict):
                errors.append(f"group '{name}': must be an object")
                continue
            _check_unknown_keys(info, GROUP_FIELDS, f"group '{name}'", errors)
            if "label" in info and not isinstance(info["label"], str):
                errors.append(f"group '{name}': label must be a string")
    else:
        groups = {}

    # bands (optional). Functional background bands independent of domains.
    bands = spec.get("bands")
    if bands is not None and not isinstance(bands, dict):
        errors.append("bands: must be an object (band key -> {label, rows/cols})")
    elif isinstance(bands, dict):
        for name, info in bands.items():
            prefix_b = f"band '{name}'"
            if not isinstance(name, str) or not name:
                errors.append(f"bands: key '{name!r}' must be a non-empty string")
                continue
            if not isinstance(info, dict):
                errors.append(f"{prefix_b}: must be an object")
                continue
            _check_unknown_keys(info, BAND_FIELDS, prefix_b, errors)
            if (
                "label" in info
                and info["label"] is not None
                and not isinstance(info["label"], str)
            ):
                errors.append(f"{prefix_b}: label must be a string or null")
            for f in ("color", "border"):
                if f in info and not _is_color(info[f]):
                    errors.append(
                        f"{prefix_b}: {f} must be a hex color string "
                        f"(got {info[f]!r})"
                    )
            rows = info.get("rows")
            cols = info.get("cols")
            if (rows is None) == (cols is None):
                errors.append(
                    f"{prefix_b}: must specify exactly one of 'rows' or 'cols'"
                )
            for axis, vals in (("rows", rows), ("cols", cols)):
                if vals is None:
                    continue
                if not isinstance(vals, list) or not vals:
                    errors.append(
                        f"{prefix_b}: '{axis}' must be a non-empty list of "
                        f"non-negative numbers in 0.25 steps"
                    )
                else:
                    for v in vals:
                        if not _is_grid_coord(v) or v < 0:
                            errors.append(
                                f"{prefix_b}: '{axis}' entries must be "
                                f"non-negative numbers in 0.25 steps "
                                f"(got {v!r}; booleans not accepted)"
                            )

    # lanes (optional). Full-width tinted backgrounds per clock domain. Each
    # entry maps a declared domain key to the rows that domain's blocks occupy.
    lanes = spec.get("lanes")
    if lanes is not None and not isinstance(lanes, dict):
        errors.append("lanes: must be an object (domain key -> {rows: [...]})")
        lanes = {}
    elif isinstance(lanes, dict):
        for dname, info in lanes.items():
            prefix_l = f"lane '{dname}'"
            if not isinstance(dname, str) or not dname:
                errors.append(f"lanes: key '{dname!r}' must be a non-empty string")
                continue
            if not isinstance(info, dict):
                errors.append(f"{prefix_l}: must be an object")
                continue
            _check_unknown_keys(info, LANE_FIELDS, prefix_l, errors)
            if isinstance(domains, dict) and dname not in domains:
                errors.append(
                    f"{prefix_l}: domain '{dname}' is not declared in 'domains'"
                )
            rows = info.get("rows")
            cols = info.get("cols")
            if (rows is None) == (cols is None):
                errors.append(
                    f"{prefix_l}: must specify exactly one of 'rows' or 'cols' "
                    f"(rows -> horizontal band, cols -> vertical band)"
                )
            for axis, vals in (("rows", rows), ("cols", cols)):
                if vals is None:
                    continue
                if not isinstance(vals, list) or not vals:
                    errors.append(
                        f"{prefix_l}: '{axis}' must be a non-empty list of "
                        f"non-negative numbers in 0.25 steps"
                    )
                else:
                    for v in vals:
                        if not _is_grid_coord(v) or v < 0:
                            errors.append(
                                f"{prefix_l}: '{axis}' entries must be "
                                f"non-negative numbers in 0.25 steps "
                                f"(got {v!r}; booleans not accepted)"
                            )

    # blocks
    blocks = spec.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        errors.append("blocks: must be a non-empty list")
        return errors

    block_ids = set()
    cells = {}
    any_domain_block = False
    for i, b in enumerate(blocks):
        prefix = f"blocks[{i}]"
        if not isinstance(b, dict):
            errors.append(f"{prefix}: must be an object")
            continue
        _check_unknown_keys(b, BLOCK_FIELDS, prefix, errors)
        bid = b.get("id")
        if not isinstance(bid, str) or not bid:
            errors.append(f"{prefix}: 'id' must be a non-empty string")
            continue
        if bid in block_ids:
            errors.append(f"{prefix}: duplicate id '{bid}'")
        block_ids.add(bid)
        prefix = f"block '{bid}'"

        for f in ("label", "sublabel"):
            if f in b and not isinstance(b[f], str):
                errors.append(f"{prefix}: '{f}' must be a string")

        lines = b.get("lines")
        if lines is not None:
            if not isinstance(lines, list) or not lines:
                errors.append(f"{prefix}: 'lines' must be a non-empty list of strings")
            else:
                for j, line in enumerate(lines):
                    if not isinstance(line, str):
                        errors.append(
                            f"{prefix}: lines[{j}] must be a string "
                            f"(got {type(line).__name__})"
                        )

        side = b.get("side")
        if side is not None and side not in VALID_SIDES:
            errors.append(f"{prefix}: side '{side}' is not one of {sorted(VALID_SIDES)}")
        if side is not None and not b.get("external", False):
            errors.append(f"{prefix}: side is only valid when external=true")

        for f in ("w", "h"):
            if f in b:
                v = b[f]
                if not _is_int(v):
                    errors.append(
                        f"{prefix}: '{f}' must be a positive int "
                        f"(got {type(v).__name__} = {v!r})"
                    )
                elif v <= 0:
                    errors.append(f"{prefix}: '{f}' must be positive")

        row = b.get("row")
        col = b.get("col")
        if not _is_grid_coord(row) or row < 0:
            errors.append(
                f"{prefix}: 'row' must be a non-negative number in 0.25 steps "
                f"(got {row!r}; booleans not accepted)"
            )
        if not _is_grid_coord(col) or col < 0:
            errors.append(
                f"{prefix}: 'col' must be a non-negative number in 0.25 steps "
                f"(got {col!r}; booleans not accepted)"
            )
        if _is_grid_coord(row) and _is_grid_coord(col):
            cell = (row, col)
            if cell in cells:
                errors.append(
                    f"{prefix}: cell ({row},{col}) is also occupied by "
                    f"'{cells[cell]}'"
                )
            else:
                cells[cell] = bid

        group_ref = b.get("group")
        if group_ref is not None:
            if not isinstance(group_ref, str):
                errors.append(f"{prefix}: 'group' must be a string")
            elif not groups or group_ref not in groups:
                errors.append(
                    f"{prefix}: group '{group_ref}' is not declared in 'groups'"
                )

        ext_raw = b.get("external")
        external = False
        if ext_raw is not None:
            if not isinstance(ext_raw, bool):
                errors.append(
                    f"{prefix}: 'external' must be a JSON boolean "
                    f"(got {type(ext_raw).__name__} = {ext_raw!r})"
                )
            external = bool(ext_raw)

        for f in ("optional", "mono"):
            if f in b and not isinstance(b[f], bool):
                errors.append(
                    f"{prefix}: '{f}' must be a JSON boolean "
                    f"(got {type(b[f]).__name__} = {b[f]!r})"
                )
        if b.get("optional") is True and external:
            errors.append(
                f"{prefix}: 'optional' does not apply to external blocks; their "
                f"border is already dashed"
            )

        domain = b.get("domain")
        domain_b = b.get("domain_b")
        cdc_side = b.get("cdc_side")
        role = b.get("role")

        if role is not None:
            if not isinstance(role, str):
                errors.append(f"{prefix}: 'role' must be a string")
                role = None
            elif role not in roles:
                errors.append(f"{prefix}: role '{role}' is not declared in 'roles'")
            if external:
                errors.append(
                    f"{prefix}: 'role' does not apply to external blocks; they "
                    f"are drawn as off-chip ports"
                )
            if domain_b is not None:
                errors.append(
                    f"{prefix}: 'role' and 'domain_b' both set the accent; a CDC "
                    f"block keeps one bar per clock, so drop one"
                )

        if cdc_side is not None:
            if not isinstance(cdc_side, str) or cdc_side not in VALID_SIDES:
                errors.append(
                    f"{prefix}: cdc_side '{cdc_side}' is not one of "
                    f"{sorted(VALID_SIDES)}"
                )
            if domain_b is None:
                errors.append(f"{prefix}: 'cdc_side' requires 'domain_b'")

        if external:
            # A clocked off-chip block may share a rendered domain with an
            # on-chip interface. `external` remains a placement/style signal;
            # the dashed border distinguishes it from internal blocks.
            if domain is not None:
                any_domain_block = True
                if not isinstance(domain, str):
                    errors.append(f"{prefix}: 'domain' must be a string")
                elif domain not in domains:
                    errors.append(
                        f"{prefix}: domain '{domain}' is not declared in 'domains'"
                    )
            if domain_b is not None:
                errors.append(
                    f"{prefix}: 'external': true blocks cannot set 'domain_b' "
                    f"(got '{domain_b}'). CDC concept doesn't apply to off-chip blocks."
                )
        else:
            # A role colours the block, so a role-only block needs no domain.
            if domain is not None or role is None:
                any_domain_block = True
            if domain is None:
                if role is None:
                    errors.append(
                        f"{prefix}: must set 'domain', 'role', or 'external': true"
                    )
            elif not isinstance(domain, str):
                errors.append(f"{prefix}: 'domain' must be a string")
            elif domain not in domains:
                errors.append(
                    f"{prefix}: domain '{domain}' is not declared in 'domains'"
                )
            if domain_b is not None:
                if not isinstance(domain_b, str):
                    errors.append(f"{prefix}: 'domain_b' must be a string")
                elif domain_b not in domains:
                    errors.append(
                        f"{prefix}: domain_b '{domain_b}' is not declared in 'domains'"
                    )
                elif domain_b == domain:
                    errors.append(
                        f"{prefix}: 'domain_b' must differ from 'domain' "
                        f"(both = '{domain}')"
                    )

    if any_domain_block and not domains:
        errors.append(
            "domains: required when any block declares or requires a domain "
            "(cannot color blocks without declared domains)"
        )

    # edges
    edges = spec.get("edges")
    if not isinstance(edges, list):
        errors.append("edges: must be a list (may be empty)")
        return errors

    edge_pairs = {}
    net_kinds = {}
    for i, e in enumerate(edges):
        prefix = f"edges[{i}]"
        if not isinstance(e, dict):
            errors.append(f"{prefix}: must be an object")
            continue
        _check_unknown_keys(e, EDGE_FIELDS, prefix, errors)
        for endpoint in ("from", "to"):
            v = e.get(endpoint)
            if not isinstance(v, str) or not v:
                errors.append(f"{prefix}: '{endpoint}' must be a non-empty string")
            elif v not in block_ids:
                errors.append(
                    f"{prefix}: '{endpoint}' = '{v}' does not match any block id"
                )
        if (
            isinstance(e.get("from"), str)
            and e.get("from") == e.get("to")
        ):
            errors.append(
                f"{prefix}: self-edge ('{e['from']}' to itself) not supported"
            )
        # Two edges between the same pair are legal - a request bus and its
        # response bus are two wires, and telling the author to invent an
        # intermediate block to dodge an SVG id collision was the tool's
        # problem leaking into the design. The renderer suffixes the ids.
        pair = (e.get("from"), e.get("to"))
        if pair[0] in block_ids and pair[1] in block_ids:
            edge_pairs.setdefault(pair, i)

        # A net is one source fanning out to several targets over a shared
        # trunk, so its members must agree on what the wire is.
        net = e.get("net")
        if net is not None:
            if not isinstance(net, str) or not net:
                errors.append(f"{prefix}: 'net' must be a non-empty string")
            else:
                key = (e.get("from"), net)
                kind_here = e.get("kind", "generic")
                first = net_kinds.setdefault(key, (i, kind_here))
                if first[1] != kind_here:
                    errors.append(
                        f"{prefix}: net '{net}' from '{e.get('from')}' mixes kind "
                        f"'{kind_here}' with '{first[1]}' (edges[{first[0]}]); "
                        f"one trunk is one kind of wire"
                    )
                if e.get("dir") == "both":
                    errors.append(
                        f"{prefix}: 'dir: both' cannot be used on a net member; "
                        f"a shared trunk has one source"
                    )
                # A non-object route is reported by the route check below.
                route = e.get("route")
                if isinstance(route, dict) and route.get("points"):
                    errors.append(
                        f"{prefix}: a net member cannot carry 'route.points'; "
                        f"the router draws the shared trunk"
                    )
                if isinstance(route, dict) and route.get("mode") == "direct":
                    errors.append(
                        f"{prefix}: a net member cannot use 'route.mode: direct'; "
                        f"the router draws the shared trunk"
                    )

        direction = e.get("dir")
        if direction is not None and direction not in VALID_DIRS:
            errors.append(
                f"{prefix}: dir '{direction}' is not one of {sorted(VALID_DIRS)}"
            )

        for f in ("from_side", "to_side"):
            side_hint = e.get(f)
            if side_hint is not None and side_hint not in VALID_SIDES:
                errors.append(
                    f"{prefix}: {f} '{side_hint}' is not one of "
                    f"{sorted(VALID_SIDES)}"
                )
        # 'direct' is the single-bend route, which knows nothing of the blocks
        # in its way. A face hint can ask it for a pair it cannot draw (right
        # to right along one row runs straight through every block between),
        # so a hinted wire is always left to the router. Waypoints override
        # the mode outright, so with 'points' the single-bend route never runs.
        route = e.get("route")
        hinted = [f for f in ("from_side", "to_side") if e.get(f) is not None]
        if (isinstance(route, dict) and route.get("mode") == "direct"
                and not route.get("points") and hinted):
            errors.append(
                f"{prefix}: 'route.mode: direct' cannot be combined with "
                f"{' / '.join(hinted)}; drop 'direct' and the router honours "
                f"the face while going around blocks"
            )
        kind = e.get("kind", "generic")
        if not isinstance(kind, str) or kind not in VALID_KINDS:
            errors.append(
                f"{prefix}: kind '{kind}' is not one of {sorted(VALID_KINDS)}"
            )
        width = e.get("width")
        if width is not None and not (_is_int(width) or isinstance(width, str)):
            errors.append(
                f"{prefix}: 'width' must be int or string "
                f"(got {type(width).__name__} = {width!r})"
            )
        elif isinstance(width, str) and not WIDTH_RE.match(width):
            errors.append(
                f"{prefix}: width string must match "
                r"^\d+b?$|^[\w/+\- ]{1,24}$ "
                f"(got {width!r})"
            )

        route = e.get("route")
        if route is not None:
            if not isinstance(route, dict):
                errors.append(f"{prefix}: 'route' must be an object")
            else:
                _check_unknown_keys(route, ROUTE_FIELDS, f"{prefix}.route", errors)
                mode = route.get("mode")
                if mode is not None and mode not in VALID_ROUTE_MODES:
                    errors.append(
                        f"{prefix}.route: mode '{mode}' is not one of "
                        f"{sorted(VALID_ROUTE_MODES)}"
                    )
                pts = route.get("points")
                if pts is not None:
                    if not isinstance(pts, list) or len(pts) < 2:
                        errors.append(
                            f"{prefix}.route.points: must be a list of at least 2 "
                            f"[x, y] pairs (got {pts!r})"
                        )
                    else:
                        well_formed = True
                        for j, p in enumerate(pts):
                            if not (
                                isinstance(p, list)
                                and len(p) == 2
                                and _is_number(p[0])
                                and _is_number(p[1])
                            ):
                                errors.append(
                                    f"{prefix}.route.points[{j}]: must be "
                                    f"[x, y] with numeric coords (got {p!r})"
                                )
                                well_formed = False
                        # Every consecutive pair must share x or y. Diagonal
                        # wires are banned outright - the whole layout language
                        # is orthogonal.
                        if well_formed:
                            for j in range(len(pts) - 1):
                                x1, y1 = pts[j]
                                x2, y2 = pts[j + 1]
                                if (
                                    abs(float(x1) - float(x2)) > 1e-6
                                    and abs(float(y1) - float(y2)) > 1e-6
                                ):
                                    errors.append(
                                        f"{prefix}.route.points[{j}..{j+1}]: "
                                        f"diagonal segment from ({x1},{y1}) to "
                                        f"({x2},{y2}). Consecutive points must "
                                        f"share x or y; insert an intermediate "
                                        f"orthogonal waypoint."
                                    )

        label = e.get("label")
        if label is not None:
            if isinstance(label, str):
                # Text, not placement. Accepting this is the point: a string
                # label is what an author writes first, and it is now what the
                # renderer draws.
                if len(label) > 48:
                    errors.append(
                        f"{prefix}: 'label' text is {len(label)} chars; keep it "
                        f"under 48 so it fits in a gutter"
                    )
            elif not isinstance(label, dict):
                errors.append(
                    f"{prefix}: 'label' must be a string (the text to draw) or "
                    f"an object (placement overrides), "
                    f"got {type(label).__name__}"
                )
            else:
                _check_unknown_keys(label, LABEL_FIELDS, f"{prefix}.label", errors)
                for f in ("dx", "dy"):
                    if f in label and not _is_number(label[f]):
                        errors.append(
                            f"{prefix}.label.{f}: must be a number "
                            f"(got {type(label[f]).__name__} = {label[f]!r})"
                        )
                if "segment" in label and not _is_int(label["segment"]):
                    errors.append(
                        f"{prefix}.label.segment: must be an int "
                        f"(got {type(label['segment']).__name__} = {label['segment']!r})"
                    )
                if "t" in label:
                    tv = label["t"]
                    if not _is_number(tv) or not (0.0 <= float(tv) <= 1.0):
                        errors.append(
                            f"{prefix}.label.t: must be a number in [0, 1] "
                            f"(got {tv!r})"
                        )

    # Geometry predicts the rendered layout, so it needs a spec the renderer
    # could lay out: on a malformed one (a non-list 'lines', a bad grid) it
    # would read fields already reported as wrong. Report the structural
    # errors first; geometry follows once they are fixed.
    if not errors:
        errors += _check_block_geometry(spec)
        errors += _check_region_depth(spec)

    return errors


def _check_region_depth(spec):
    """Reject lanes and bands stacked deeper than MAX_REGION_DEPTH.

    Each tint shifts the ground a header, wire label or group label sits on,
    and a text crossing the edge of a stack has to read on both sides of it.
    Three tints of the most extreme colour leave an ink 6.1:1 on both, four
    as little as 4.53:1, five none that reaches 4.5:1 (see MAX_REGION_DEPTH)."""
    infos = [info for section in ("lanes", "bands")
             for info in (spec.get(section) or {}).values()]
    depth = region_depth(grid_of(spec), infos)
    if depth <= MAX_REGION_DEPTH:
        return []
    return [(
        f"regions: {depth} lanes/bands overlap at one point; at most "
        f"{MAX_REGION_DEPTH} may (a row region crosses every column region). "
        f"Text crossing the edge of a deeper stack is not sure to reach 4.5:1 "
        f"contrast on both sides. Merge bands that mark the same thing, or "
        f"split their rows/cols so fewer cover one cell."
    )]


# Two blocks may not share a cell - but that check only ever compared (row,
# col). Quarter-step placement puts blocks 85px apart on a 220px cell, and
# `w` / `h` overrides are unbounded, so the two commonest ways to break a
# layout both slipped through to a renderer that has no overlap test either
# and a validator that only sees the SVG, where an overlapped block is just
# two rectangles. These predict the rendered geometry from the spec instead.
BLOCK_OVERLAP_TOL = 1.0    # px of slop before touching counts as overlapping
LABEL_FIT_PAD = 12.0       # px of horizontal padding a label needs inside a block


def _check_block_geometry(spec):
    """Reject specs whose blocks would overlap or whose labels would not fit,
    either inside the block or clear of its own domain bars."""
    errors = []
    blocks = spec.get("blocks")
    if not isinstance(blocks, list):
        return errors
    usable = [
        b for b in blocks
        if isinstance(b, dict) and isinstance(b.get("id"), str)
        and _is_grid_coord(b.get("row")) and _is_grid_coord(b.get("col"))
    ]
    if not usable:
        return errors
    try:
        g = grid_of(spec)
        rects = {}
        for b in usable:
            x, y, w, h = block_rect(g, b)
            rects[b["id"]] = (x, y, x + w, y + h)
    except (TypeError, ValueError, KeyError):
        return errors

    for i, a in enumerate(usable):
        for b in usable[i + 1:]:
            ra, rb = rects[a["id"]], rects[b["id"]]
            if rects_overlap(ra, rb, tol=BLOCK_OVERLAP_TOL):
                errors.append(
                    f"blocks '{a['id']}' and '{b['id']}' overlap on the canvas "
                    f"({ra[0]:.0f}..{ra[2]:.0f} x {ra[1]:.0f}..{ra[3]:.0f} vs "
                    f"{rb[0]:.0f}..{rb[2]:.0f} x {rb[1]:.0f}..{rb[3]:.0f}). "
                    f"Move one to a free cell, or shrink the 'w'/'h' override "
                    f"that made it spill into its neighbour."
                )

    for b in usable:
        x1, _, x2, _ = rects[b["id"]]
        avail = (x2 - x1) - LABEL_FIT_PAD
        for text, font, bold, mono in block_label_layout(b):
            w = text_box_width(text, font, bold=bold, mono=mono)
            if w > avail:
                errors.append(
                    f"block '{b['id']}': label {text!r} needs {w:.0f}px but the "
                    f"block is only {x2 - x1:.0f}px wide. Split it with 'lines', "
                    f"shorten it, or widen the block (grid.cell_w, or this "
                    f"block's 'w')."
                )

    # A label that fits the block can still run into the bar marking its
    # clock domain: a top/bottom CDC bar in a short block crosses the text,
    # and a left/right bar sits where a label at the fit limit ends.
    roles = spec.get("roles") if isinstance(spec.get("roles"), dict) else {}
    for b in usable:
        sides = accent_sides(b, roles)
        if not sides:
            continue
        x, y, w, h = block_rect(g, b)
        for text, font, bold, mono, cx, base in block_label_rows(b, x, y, w, h):
            tw = text_box_width(text, font, bold=bold, mono=mono)
            box = text_rect_from_baseline(cx, base, tw, font)
            for side in sides:
                bx, by, bw, bh = accent_bar_rect(x, y, w, h, side)
                gap = rect_gap(box, (bx, by, bx + bw, by + bh))
                if gap < ACCENT_LABEL_GAP:
                    grow = ("taller (this block's 'h')" if side in ("top", "bottom")
                            else "wider (grid.cell_w, or this block's 'w')")
                    errors.append(
                        f"block '{b['id']}': label {text!r} would run into the "
                        f"domain bar on its {side} edge ({gap:.1f}px apart, "
                        f"{ACCENT_LABEL_GAP:.0f}px needed). Make the block "
                        f"{grow}, shorten the label"
                        + (", or put the crossing on a left/right 'cdc_side'."
                           if side in ("top", "bottom") else ".")
                    )
                    break
    return errors


def lint(spec):
    """Return non-fatal authoring hints for a structurally valid spec."""
    warnings = []
    if not isinstance(spec, dict):
        return warnings

    domains = spec.get("domains")
    blocks = spec.get("blocks")
    edges = spec.get("edges")
    if not isinstance(domains, dict) or not isinstance(blocks, list):
        return warnings

    # Every declared domain appears in the legend, but only domains used by a
    # block or lane paint diagram pixels. Domain-colored external blocks count:
    # they now deliberately retain their off-chip identity via a dashed border.
    legend = spec.get("legend")
    legend_visible = legend is not False and legend != "none"
    if legend_visible:
        used_domains = set()
        for block in blocks:
            if not isinstance(block, dict):
                continue
            for field in ("domain", "domain_b"):
                value = block.get(field)
                if isinstance(value, str):
                    used_domains.add(value)
        lanes = spec.get("lanes")
        if isinstance(lanes, dict):
            used_domains.update(name for name in lanes if isinstance(name, str))
        for name in domains:
            if name not in used_domains:
                warnings.append(
                    f'LEGEND_UNUSED: domain "{name}" is declared but no rendered '
                    "block or lane uses it. Remove it from 'domains', or attach "
                    "it to a block or lane that runs on this clock."
                )

    warnings += _lint_single_domain(spec, domains, blocks)

    if not isinstance(edges, list):
        return warnings
    blocks_by_id = {
        block.get("id"): block
        for block in blocks
        if isinstance(block, dict) and isinstance(block.get("id"), str)
    }
    warnings += _lint_cdc_faces(spec, blocks, blocks_by_id, edges)
    warnings += _lint_chain_wrap(blocks_by_id, edges)
    return warnings


def _placed(block, g):
    """True when `block` has the numbers block_rect needs."""
    return (all(_is_number(block.get(k)) for k in ("row", "col"))
            and all(_is_number(block[k]) for k in ("w", "h") if k in block)
            and all(_is_number(g.get(k)) for k in ("margin", "cell_w", "cell_h",
                                                    "gutter_x", "gutter_y")))


def _lint_cdc_faces(spec, blocks, blocks_by_id, edges):
    """Hints for wires on a crossing block's clock faces.

    The renderer lands each wire of a crossing block on the face of the clock
    it carries (`cdc_face`), and `cdc_side` decides which face that is. For
    each `cdc_side`, `face_reach` grades every wire: 1 when its neighbour
    lies wholly beyond its face, -1 when the neighbour's middle lies past the
    opposite face, so the wire goes around the block, and 0.5 / -0.5 when
    the neighbour sits partly level with the block, on the face's half or
    the far half. The best `cdc_side` sends the fewest wires around, then
    doubles back the fewest, then sends the most straight at their
    neighbour. That is a geometric estimate: the router can still bend a
    wire further in a crowded gap.

    CDC_ORIENTATION names a better `cdc_side` than the one set; when none is
    better, CDC_WRAP names each wire that still goes around, so a block has
    to move. CDC_PORT_SIDE flags a `from_side` / `to_side` hint that puts a
    wire on the other clock's face. Hand-drawn and `direct` wires are not
    pinned and not scored, and neither is an end with a side hint."""
    warnings = []
    if not isinstance(spec.get("grid", {}), dict):
        return warnings
    g = grid_of(spec)
    for block in blocks:
        if not isinstance(block, dict):
            continue
        bid, domain, domain_b = block.get("id"), block.get("domain"), block.get("domain_b")
        if not all(isinstance(v, str) for v in (bid, domain, domain_b)) or not _placed(block, g):
            continue
        actual = cdc_side_of(block)
        wires = []   # (other block, clock)
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            for end, far, hint_key in (("from", "to", "from_side"), ("to", "from", "to_side")):
                far_id = edge.get(far)
                other = blocks_by_id.get(far_id) if isinstance(far_id, str) else None
                if edge.get(end) != bid or not isinstance(other, dict) or other is block:
                    continue
                face = cdc_face(block, other, edge)
                if face is None:
                    continue
                clock = domain_b if face == actual else domain
                hint = edge.get(hint_key)
                if hint is not None:
                    if hint == OPPOSITE_SIDE[face]:
                        warnings.append(
                            f'CDC_PORT_SIDE: {hint_key} "{hint}" puts the {clock} wire '
                            f'between "{edge.get("from")}" and "{edge.get("to")}" on the '
                            f'other clock\'s face of "{bid}". Drop the hint so the wire '
                            f'lands on the {face} face, the {clock} side.'
                        )
                    continue
                if _placed(other, g):
                    wires.append((other, clock))
        if not wires:
            continue

        def face_of(clock, side_b, domain_b=domain_b):
            return side_b if clock == domain_b else OPPOSITE_SIDE[side_b]

        # Fewest wires around the block first, then fewest doubling back
        # around a corner, then most straight at their neighbour, then most
        # bending toward it.
        scores = {}
        for side_b in ("right", "left", "bottom", "top"):
            reach = [face_reach(g, block, other, face_of(clock, side_b)) for other, clock in wires]
            scores[side_b] = (-reach.count(-1), -reach.count(-0.5),
                              reach.count(1), reach.count(0.5))
        best = max(scores.values())
        if scores[actual] < best:
            sides = [side for side, score in scores.items() if score == best]
            choice = " or ".join(f'"{side}"' for side in sides)
            warnings.append(
                f'CDC_ORIENTATION: block "{bid}" crosses {domain} -> {domain_b} with '
                f'the domain_b bar on the {actual}, but its wires reach their neighbors '
                f'more directly with it on the {" or ".join(sides)} side. Each wire lands on the '
                f'face of its own clock. Set \'cdc_side\' to {choice}.'
            )
            continue
        warned = set()
        for other, clock in wires:
            face = face_of(clock, actual)
            if (other["id"], face) in warned:
                continue
            warned.add((other["id"], face))
            if face_reach(g, block, other, face) == -1:
                warnings.append(
                    f'CDC_WRAP: the {clock} wire to "{other["id"]}" lands on the {face} '
                    f'face of "{bid}", where its {clock} bar is, but "{other["id"]}" sits '
                    f'{where_from(g, block, other)}, so the wire goes around the block, '
                    f'and no cdc_side does better. Move "{other["id"]}" toward the '
                    f'{face} side of "{bid}", or move "{bid}".'
                )
    return warnings


# Below this many internal blocks a uniform colour is not worth a hint.
SINGLE_DOMAIN_MIN_BLOCKS = 4


def _lint_single_domain(spec, domains, blocks):
    """Hint at roles when one clock domain paints every block the same."""
    if len(domains) != 1 or spec.get("roles") or spec.get("lanes"):
        return []
    internal = [
        b for b in blocks
        if isinstance(b, dict) and not b.get("external")
    ]
    if len(internal) < SINGLE_DOMAIN_MIN_BLOCKS:
        return []
    name = next(iter(domains))
    return [
        (
            f'SINGLE_DOMAIN: every block is on clock domain "{name}", so block '
            "colour carries no information. Declare 'roles' (for example "
            "datapath / control / entropy) and set 'role' on each block to "
            "colour by function instead."
        )
    ]


# A pipeline link is an internal edge whose source has no other outgoing data
# edge and whose target has no other incoming one; a pipeline is a run of at
# least CHAIN_MIN_LINKS such links. Wrapping a long pipeline row-major (every
# row left-to-right) leaves one link running back across the whole drawing; a
# U-turn keeps every stage beside its successor. Shorter runs are left alone:
# in a SoC, a lone one-to-one link is usually not a pipeline.
CHAIN_WRAP_CELLS = 3
CHAIN_MIN_LINKS = 3


def _lint_chain_wrap(blocks_by_id, edges):
    data_edges = [
        e for e in edges
        if isinstance(e, dict) and e.get("kind", "generic") != "control"
        and all(isinstance(e.get(k), str) and e[k] in blocks_by_id for k in ("from", "to"))
    ]
    out_deg, in_deg = {}, {}
    for e in data_edges:
        out_deg[e["from"]] = out_deg.get(e["from"], 0) + 1
        in_deg[e["to"]] = in_deg.get(e["to"], 0) + 1
    links = {}
    for e in data_edges:
        src, dst = e["from"], e["to"]
        if out_deg[src] != 1 or in_deg[dst] != 1:
            continue
        if blocks_by_id[src].get("external") or blocks_by_id[dst].get("external"):
            continue
        links[src] = dst

    # Length of the chain each link belongs to, walking both ways.
    prev = {dst: src for src, dst in links.items()}
    warnings = []
    for src, dst in links.items():
        n, cur, seen = 1, src, {src, dst}
        while cur in prev and prev[cur] not in seen:
            cur = prev[cur]; seen.add(cur); n += 1
        cur = dst
        while cur in links and links[cur] not in seen:
            cur = links[cur]; seen.add(cur); n += 1
        if n < CHAIN_MIN_LINKS:
            continue
        a, b = blocks_by_id[src], blocks_by_id[dst]
        if not all(_is_number(blk.get(k)) for blk in (a, b) for k in ("row", "col")):
            continue
        drow = abs(float(b["row"]) - float(a["row"]))
        dcol = abs(float(b["col"]) - float(a["col"]))
        if drow >= 1 and drow + dcol >= CHAIN_WRAP_CELLS:
            warnings.append(
                f'CHAIN_WRAP: pipeline link "{src}" -> "{dst}" jumps '
                f"{drow:g} row(s) and {dcol:g} column(s). For a pipeline that "
                "wraps onto another row, run the next row in the opposite "
                f'direction (a U-turn) so "{dst}" sits beside "{src}".'
            )
    return warnings


def main():
    if len(sys.argv) != 2:
        print("Usage: validate_spec.py <spec.json>", file=sys.stderr)
        return 2
    raw_path = sys.argv[1]
    spec_path = Path(raw_path)
    if not spec_path.is_file():
        print(f"ERROR: not a file: {raw_path}", file=sys.stderr)
        return 2
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"ERROR: invalid JSON in {raw_path}: {e}", file=sys.stderr)
        return 1
    errors = validate(spec)
    if errors:
        print(f"FAIL: {len(errors)} issue(s) in {raw_path}")
        for n, err in enumerate(errors, 1):
            print(f"  {n}. {err}")
        return 1
    warnings = lint(spec)
    if warnings:
        print(f"WARN: {len(warnings)} authoring hint(s) in {raw_path}")
        for n, warning in enumerate(warnings, 1):
            print(f"  {n}. {warning}")
    print(f"PASS: {raw_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
