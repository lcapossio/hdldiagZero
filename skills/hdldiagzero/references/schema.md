# JSON spec schema

Reference for the JSON the renderer expects. Validate with `validate_spec.py`
before rendering - it catches structural errors (missing block ids in edges,
duplicate cells, unknown domains) that would otherwise produce a broken SVG.

## Example

```json
{
  "title": "Diagram title (optional)",
  "top": "soc_top",
  "theme": "light",
  "domains": {
    "axi":   {"freq_mhz": 100, "color": "#42A5F5", "border": "#0D47A1"},
    "video": {"freq_mhz": 148, "color": "#FFA726", "border": "#E65100"},
    "ddr":   {"freq_mhz": 333, "color": "#66BB6A", "border": "#1B5E20"}
  },
  "blocks": [
    {"id": "phy",          "label": "Video Source",    "external": true,                     "row": 0, "col": 0, "sublabel": "[16 lanes x 16b]"},
    {"id": "pix_packer",   "label": "pix_packer",      "domain": "video", "domain_b": "axi", "row": 0, "col": 1, "sublabel": "video / axi CDC"},
    {"id": "rx_dma",       "label": "RX DMA",          "domain": "axi",                      "row": 0, "col": 2},
    {"id": "interconnect", "label": "AXI Interconnect", "domain": "axi",                     "row": 0, "col": 3},
    {"id": "cpu",          "label": "SoftCore MCU",    "domain": "axi",                      "row": 1, "col": 3},
    {"id": "ddr_ctrl",     "label": "DDR Ctrl",        "domain": "ddr",                      "row": 0, "col": 4}
  ],
  "edges": [
    {"from": "phy",        "to": "pix_packer",   "kind": "generic",    "width": "16x16b"},
    {"from": "pix_packer", "to": "rx_dma",       "kind": "axi-stream", "width": 64},
    {"from": "rx_dma",     "to": "interconnect", "kind": "axi-mm",     "width": 64},
    {"from": "cpu",        "to": "interconnect", "kind": "axi-lite",   "width": 32},
    {"from": "interconnect","to": "ddr_ctrl",    "kind": "axi-mm",     "width": 128}
  ]
}
```

## Top-level fields

| Field     | Type   | Required  | Description |
|-----------|--------|-----------|-------------|
| `title`   | string | optional  | Title rendered at top-center. |
| `subtitle` | string | optional | One line under the title in muted type: block order, clocking, languages - context a reader needs before the blocks. |
| `notes`   | string[] | optional | Footnote lines under the drawing (and under the legend), in muted italics. For caveats that belong to no single block, such as "output has no backpressure". The canvas widens to fit. |
| `top`     | string | optional  | Informational; identifies the top module. |
| `theme`   | string | optional  | `"light"` (default), `"dark"`, or `"auto"`. `auto` draws the light theme and adds a `prefers-color-scheme: dark` stylesheet that switches it to the dark theme, so one SVG suits both GitHub themes; viewers without CSS show light. The stylesheet is scoped to an id on the root `<svg>`, so inlining the SVG in a web page leaves the page's other SVGs alone. |
| `legend`  | bool \| string | optional | `true` / `"right"` (default), `false` / `"none"` to hide, or `"compact"` to show only clock-domain colors. |
| `grid`    | object | optional  | Grid sizing overrides; see *grid*. |
| `domains` | object | required* | Map of domain key -> `{freq_mhz, color, border}`. *Required unless every block is external or coloured by `role`. |
| `roles`   | object | optional  | Map of role key -> `{label, color, border}`. Colour blocks by function instead of clock domain. See *roles*. |
| `groups`  | object | optional  | Map of group id -> `{label}`. Dashed hierarchy containers around member blocks (depth > 1). See *groups*. |
| `lanes`   | object | optional  | Map of domain id -> `{rows \| cols}`. Full-canvas tinted band per clock domain. See *lanes*. |
| `bands`   | object | optional  | Map of band id -> `{label, rows \| cols, color, border}`. Regions that are not pure clock domains. See *bands*. |
| `blocks`  | array  | required  | One or more blocks. |
| `edges`   | array  | required  | May be empty. |

## domains[name]

| Field      | Type   | Required | Description |
|------------|--------|----------|-------------|
| `freq_mhz` | number | optional | Shown in the legend. Omit when unknown; never use placeholders like `?` or `? MHz`. |
| `color`    | string | optional | The domain's colour (`#RRGGBB`): the hue of its accent bar, lane header and legend swatch in both themes, and the tint of its lane. The renderer moves only its lightness, just enough to reach 4.5:1 against the card, so a pale or a vivid colour both read. Auto-assigned from a Material palette if missing. |
| `border`   | string | optional | Used in place of `color` when the domain has no `color`, so a domain given only a border keeps that hue everywhere. Ignored when `color` is set. |

## blocks[]

| Field      | Type    | Required  | Description |
|------------|---------|-----------|-------------|
| `id`       | string  | required  | Unique non-empty string. |
| `label`    | string  | optional  | Defaults to `id`. |
| `sublabel` | string  | optional  | Terse italic line under the label. |
| `lines`    | string[] | optional | Explicit compact label lines. When present, this is the complete block text and `label` / `sublabel` are ignored. Set only one text model per block. |
| `domain`   | string  | required* | Domain key from `domains`. *Optional if `external=true` or `role` is set. |
| `optional` | boolean | optional  | Block exists only under a generate / parameter (e.g. `RGB_INPUT=1`). Draws a tight dotted border and adds an *Optional (generate)* row to the legend. Not valid on `external` blocks. |
| `mono`     | boolean | optional  | Sets the block's name (first `lines` entry, or `label`) in monospace so it reads as the RTL module identifier. Use it on blocks named after a module; leave functional names ("frame control", "Host") proportional. |
| `role`     | string  | optional  | Role key from `roles`. Colours the block's accent bar by function instead of by domain. Not valid on `external` blocks or together with `domain_b`. |
| `domain_b` | string  | optional  | Internal CDC blocks only; draws a second accent bar, on the `cdc_side` face, with `domain`'s bar on the face opposite. Must be a declared domain **different** from `domain`. |
| `cdc_side` | string  | optional  | CDC blocks only: the face whose accent bar is `domain_b`: `left`, `right` (default), `top`, or `bottom`. `domain` takes the opposite face. Each wire lands on the face of the clock it carries (the clock it shares with the block at its other end), so point each face toward the blocks on that clock: a wire whose neighbour sits on the other side goes around the block. A `from_side` / `to_side` hint still wins. A `cdc` edge, a wire to a block that shares both clocks or neither, a hand-drawn wire (`route.points`) and a `direct` wire follow geometry, and so does a wire the router finds no path for from its clock face but does from its old side (the renderer warns; a wire with no path either way takes its clock face back unless that strands another wire). A `net` whose members carry different clocks leaves from both faces. |
| `external` | boolean | optional  | True = off-chip/off-die. Drawn with a dashed edge; with `domain`, it also keeps the domain's accent bar. Cannot set `domain_b`. |
| `side`     | string  | optional  | `external` blocks only: `left`/`right`/`top`/`bottom` canvas edge; the inward-facing side becomes the preferred port. **It must agree with the block's `(row, col)`** - `side: "right"` belongs in the rightmost column. A contradiction points the port off-canvas and is reported as `CANVAS_BOUNDS`. |
| `row`      | number  | required  | 0-indexed grid row, in 0.25 steps. |
| `col`      | number  | required  | 0-indexed grid column, in 0.25 steps. One block per `(row, col)`. |
| `w`        | int     | optional  | Per-block width override, px (positive int). Defaults to `grid.cell_w`. An oversized block spills into neighbouring cells; `validate_spec.py` rejects the resulting overlap, so leave those cells free. |
| `h`        | int     | optional  | Per-block height override, px (positive int). Defaults to `grid.cell_h`. |
| `group`    | string  | optional  | Group id from `groups` (the parent module at depth > 1). Members are wrapped in a dashed rectangle. |

## roles (optional)

Colour by function. In a single-clock design every block shares one domain
colour, which tells the reader nothing; roles ("datapath", "control",
"entropy coding") make the colour carry the architecture instead. A block
with `role` takes the role's accent bar. Its `domain` may still be set
for the record, but a domain painted only by role blocks is left out of the
legend. The legend lists the roles in use under *Functions*.

| Field    | Type   | Required | Description |
|----------|--------|----------|-------------|
| `label`  | string | optional | Legend text. Defaults to the role key. |
| `color`  | string | optional | The role's accent (`#RRGGBB`) when `border` is not given; a pale tint works, since only its lightness is moved to reach 4.5:1 against the card. |
| `border` | string | optional | The role's accent bar (`#RRGGBB`), its lightness moved to reach 4.5:1 against the card. Auto-assigned from a palette if neither is given. |

```json
"roles": {
  "transform": {"label": "Transform"},
  "control":   {"label": "Control"},
  "entropy":   {"label": "Entropy coding"}
}
```

`validate_spec.py` prints a `SINGLE_DOMAIN` hint when one domain colours
every block of a design with four or more internal blocks.

## lanes (optional)

Clock-domain swim lanes: a low-opacity tint of the domain's color with a
hairline edge and a `<name> domain  <freq> MHz` header in the domain's accent
(held to 4.5:1 against the tint). Each entry keys
a **declared** domain id. Use `rows` (horizontal, data flows top-to-bottom
through CDCs) or `cols` (vertical, data flows left-to-right, one column per
domain) - **exactly one** per entry. Lanes should not overlap; the renderer
doesn't prevent visual collisions, so skip lanes when rows/cols mix domains.
Lanes and bands together may stack at most 3 deep at any point (a row region
crosses every column region); `validate_spec.py` rejects a deeper stack.
Text crossing a stack's edge must reach 4.5:1 on both sides: 3 tints of
the most extreme colour leave 6.1:1, 4 as little as 4.53:1.

| Field  | Type   | Required | Description |
|--------|--------|----------|-------------|
| `rows` | number[] | one of | Non-empty grid rows in 0.25 steps. Spans `min`..`max`. Horizontal band. |
| `cols` | number[] | one of | Non-empty grid columns in 0.25 steps. Spans `min`..`max`. Vertical band. |

```json
"lanes": {"usb": {"rows": [0]}, "acq": {"rows": [1]}, "ui": {"rows": [2]}}
```
```json
"lanes": {"host": {"cols": [0]}, "sys": {"cols": [1, 2]}, "phy": {"cols": [3]}}
```

## bands (optional)

Like lanes but not tied to clock domains - use for broad regions ("core + bus",
"secure services", "peripherals + AON") where rows/cols mix domains. Same
`rows` xor `cols` rule as lanes.

| Field    | Type   | Required | Description |
|----------|--------|----------|-------------|
| `label`  | string \| null | optional | Header at top-left. Defaults to the band id; set `""` or `null` to suppress it (e.g. when a group header already labels the region). |
| `rows`   | number[] | one of | Non-empty grid rows in 0.25 steps. Spans `min`..`max`. |
| `cols`   | number[] | one of | Non-empty grid columns in 0.25 steps. Spans `min`..`max`. |
| `color`  | string | optional | Fill (`#RRGGBB`). Defaults to slate. |
| `border` | string | optional | Edge/header color (`#RRGGBB`); the header is pushed to 4.5:1 against the band's tint. Defaults to soft ink. |

```json
"bands": {
  "core_bus": {"label": "core + bus fabric", "rows": [0], "color": "#DBEAFE", "border": "#2563EB"},
  "secure": {"label": "secure services", "rows": [1, 2], "color": "#FEE2E2", "border": "#B91C1C"}
}
```

## groups (optional)

Hierarchical containers. At depth > 1, expanded children reference a group
whose id is the parent module name. The renderer draws a dashed rectangle
around the members' bounding box with an uppercase header; arrows cross group
borders freely and the validator excludes `group_*` rects from its block list.

| Field   | Type   | Required | Description |
|---------|--------|----------|-------------|
| `label` | string | optional | Header at top-left of the dashed rect. Defaults to the group id. |

```json
"groups": {"tx_path": {"label": "tx_path"}, "rx_path": {"label": "rx_path"}}
```

## edges[]

| Field   | Type          | Required | Description |
|---------|---------------|----------|-------------|
| `from`  | string        | required | Block id (must exist). |
| `to`    | string        | required | Block id (must exist). |
| `kind`  | string        | required | One of `axi-mm`, `axi-lite`, `axi-stream`, `tilelink`, `cdc`, `control`, `generic`. |
| `width` | int \| string | optional | Bit width int (rendered `<n>b`) or short protocol/parameter label. Bus notation is fine: `64`, `"[31:0]"`, `"1.5 Gbps"`, `"x4"`. Long unlabeled arrows fail the BITWIDTH check. |
| `from_side` | string     | optional | Force which face of the **source** block this wire leaves (`left`, `right`, `top`, `bottom`). Names a face, not a coordinate - the router still finds the path. |
| `to_side`   | string     | optional | Same for the face of the **target** block it enters. |
| `dir`   | string        | optional | `"forward"` (default) draws one arrowhead; `"both"` draws a head at each end for a bus that carries traffic both ways. |
| `net`   | string        | optional | Fan-out id. Edges from one block with the same `net` are drawn as one tree: a shared trunk from a single port, branching to each target. See *edges[].net*. |
| `label` | string \| object | optional | A **string** is the text to draw (max 48 chars), replacing the kind prefix + `width`. An **object** is a placement override; see *edges[].label*. |
| `route` | object        | optional | Escape hatch. See *edges[].route* - you should not need it. |

`from` -> `to` is the **initiator -> target** direction: the arrowhead points
at the block being accessed, not at the block the data happens to flow toward.
A CPU reading memory is `cpu -> mem`. Use `dir: "both"` when the link is
genuinely symmetric, and two edges when request and response deserve separate
labels.

The kind prefix is not added when `width` already names the bus:
`kind: "axi-mm"` with `width: "AXI-MM 64b"` renders `AXI-MM 64b`, not
`AXI-MM AXI-MM 64b`, and `64b AXI-Stream` or `32b TileLink` stay as written.
The names recognised are `AXI-MM` and `AXI` for `axi-mm`; `AXI-S`,
`AXI-Stream`, `AXI4-Stream`, `AXIS` and `AXI4S` for `axi-stream`; `AXI-L`,
`AXI-Lite` and `AXI4-Lite` for `axi-lite`; `TL` and `TileLink` for
`tilelink`; `CDC` for `cdc`; in any case. A name counts unless a letter or
digit comes before it or a letter comes after it: `AXI4`, `TL-UL`, `TL32b`
and `AXI-MM-64b` name their bus, while `TLB miss`, `CTL 8b` and (on an
AXI-Stream edge) `AXI-SG 64b` do not and are prefixed (`TL TLB miss`).

Two edges may share the same `(from, to)` pair - a request bus and its response
bus are two wires. The renderer suffixes the second SVG id (`...-2`).

Set `from_side` / `to_side` when the router's choice is legal but reads
badly - typically one wire crossing another on the way out of a busy block.
It is the right tool for nudging a single wire: moving the block instead
re-routes *every* wire attached to it. Setting only one of the two leaves the
other end to geometry, which is usually what you want. A hinted edge cannot
use `route.mode: "direct"`: the single-bend route ignores blocks, and a face
pair such as `right` -> `right` along one row would run straight through them.

### edges[].net

One controller driving several stages is one fan-out, not five wires. Give
those edges a shared `net` and the router draws a trunk from one port on the
source, branching (with a junction dot) wherever each target is cheapest to
reach, counting the trunk it rides: a target in line with the source still
gets a straight wire. Each member keeps its own `to`, label and arrowhead;
its label sits on its own branch, not on the shared trunk.

Members must share `from` and `kind`, and cannot use `dir: "both"`,
`route.points` or `route.mode: "direct"`. Members that leave different faces
of the source form one tree per face, so pin the face with `from_side` - for
a controller between two pipeline rows, `"top"` for the stages above and
`"bottom"` for the stages below. `to_side` on each member picks the face it
enters.

```json
{"from": "fsm", "to": "ibuf",   "kind": "control", "net": "seq", "from_side": "top",    "to_side": "bottom", "label": "blk_start"},
{"from": "fsm", "to": "quant",  "kind": "control", "net": "seq", "from_side": "top",    "to_side": "bottom", "label": "quality"},
{"from": "fsm", "to": "packer", "kind": "control", "net": "seq", "from_side": "bottom", "to_side": "top",    "label": "flush"}
```

### edges[].route

**Do not use this.** The router searches the free channels between blocks: it
goes around obstacles, keeps parallel wires apart, and prices crossings. Hand
waypoints are worse than what it produces and go stale the moment a block
moves, a title is added, or an edge is added to either endpoint.

If a route looks wrong, the layout is the problem - move the blocks, or widen
`grid.gutter_x` / `gutter_y` to give the router more room.

| Field    | Type             | Default  | Description |
|----------|------------------|----------|-------------|
| `mode`   | string           | `"auto"` | `"auto"`/`"orthogonal"`: search for a clear channel. `"direct"`: skip the search and take the plain single-bend path, obstacles and all. Never diagonal. |
| `points` | `[[x, y], ...]`  | omitted  | Last-resort explicit waypoints in **final SVG coordinates**; when set this *is* the path. >=2 points; **consecutive points must share x or y** (diagonals rejected). A point touching a block must leave/enter perpendicular to that side. An edge with `points` claims no port, so it never shifts the other wires on its blocks. |

### edges[].label

A string `label` is text (see the table above). An **object** places the label:
it is auto-placed on the longest path segment, and setting any field below
disables the auto-clamp that keeps it centred on that segment.

| Field     | Type   | Default | Description |
|-----------|--------|---------|-------------|
| `dx`      | number | `0`     | Horizontal px offset from the auto anchor (negative = left). |
| `dy`      | number | `0`     | Vertical px offset from the auto anchor (negative = up). |
| `segment` | int    | omitted | Place on segment index *N* (0 = first, -1 = last), overriding the longest-segment heuristic. |
| `t`       | number | `0.5`   | With `segment` set, fractional position along it (0..1). |

## kind catalog

Wires take no hue - colour is the clock domain's - so kinds differ by weight,
head and dash. A `width` label is prefixed with the protocol (`AXI-MM 64b`,
`AXI-L 32b`, `TL 32b`); an explicit `label` replaces the prefix, so the head
is what tells the buses apart. TileLink shares AXI-MM's head: give its
`label` a `TL` when you set one.

| Kind          | What it is                                       | Stroke              |
|---------------|--------------------------------------------------|---------------------|
| `axi-mm`      | Full AXI4 / AXI3 memory-mapped (with bursts).    | Heavy ink, filled head. |
| `axi-lite`    | AXI4-Lite control bus. **Distinct from axi-mm.** | Heavy ink, open head. |
| `axi-stream`  | AXI4-Stream data path.                           | Heavy ink, open chevron head. |
| `tilelink`    | TileLink, including OpenTitan TL-UL fabrics.     | Heavy ink, filled head, `TL` label. |
| `cdc`         | Signal/bus crossing clock domains in flight.     | Soft ink, dashed.   |
| `control`     | Sequencing from an FSM/controller to the stages it drives (start, flush, enable). | Soft ink, dotted. |
| `generic`     | Anything else (RGMII, SPI, custom, discretes).   | Thin soft ink.      |

Full AXI and AXI4-Lite are separate kinds despite shared port names: pick
`axi-lite` only when the bus has **no** burst ports (`awlen`, `awburst`,
`arlen`, `wlast`, `rlast` all absent).

## grid (optional)

| Field      | Default | Description |
|------------|---------|-------------|
| `cell_w`   | 220     | Block width (px). Widen if block names truncate. |
| `cell_h`   | 90      | Block height (px). |
| `gutter_x` | 120     | Horizontal gutter between columns. Widen to give the router more channels, or if edge labels crowd blocks. |
| `gutter_y` | 70      | Vertical gutter between rows. |
| `margin`   | 36      | Canvas margin around the grid. |
