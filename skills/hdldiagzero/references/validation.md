# Validator fix recipes

Two validators ship with the skill:

- `validate_spec.py spec.json` - structural JSON checks (run **before** rendering).
- `validate.py out.svg` - geometry checks (run **after** rendering).

Both exit 0 on pass, 1 when validation reports violations, and 2 for
usage/parse errors. For SVG validation, stdout carries the exact violation
count; one bad route can legitimately trigger multiple rules.

## validate_spec.py - JSON structural

Strict checks. The validator rejects rather than coerces; fix the JSON
before calling the renderer.

**Structural integrity**
- Top level is an object; `blocks` is a non-empty list; `edges` is a list.
- Unknown fields are rejected at every level (top, `grid`, `domains[*]`,
  `blocks[*]`, `edges[*]`).
- `theme` is `"light"`, `"dark"` or `"auto"` if present.
- `title`, `subtitle` and `top` are strings if present. `notes` is a
  non-empty list of non-empty strings.

**Domains**
- Each domain entry is an object with only `freq_mhz` / `color` / `border`.
- `freq_mhz` is numeric (int or float) when present. Omit it when unknown;
  do not use placeholders like `?` or `? MHz`.
- `color` and `border` match `^#[0-9a-fA-F]{6}$` (six hex digits, no alpha,
  no 3-digit shorthand). Renderer accepts only this format.
- `domains` is required when at least one block is non-external.

**Blocks**
- `id` is a non-empty string and unique within the spec.
- `row` and `col` are non-negative numbers in 0.25 steps. **Booleans are
  rejected** even though Python's `bool` subclasses `int`.
- One block per `(row, col)`; duplicate cells are flagged with the other
  occupant's id.
- Optional per-block `w` and `h` are positive ints in pixels. Use them for
  local block-size overrides; omit them for the diagram-wide `grid.cell_w` /
  `grid.cell_h` defaults.
- No two blocks may overlap on the canvas. This is checked against the
  *rendered* rectangles, so it catches quarter-step placement and `w` / `h`
  overrides that spill into a neighbouring cell - not just two blocks sharing
  the same `(row, col)`.
- Every block label row must fit inside the block at the size it will be
  drawn. Split long text with `lines`, shorten it, or widen the block.
- Every block label row must keep 2px from the block's own domain bars. A
  left/right bar sits 2-6px inside the edge, so a label on a clocked block
  needs the block 16px wider than the text, not the 12px the fit rule alone
  asks: within 4px of that limit, shorten the label or widen the block. A
  crossing with `cdc_side` `top` / `bottom` puts a bar above and below the
  text: a short block needs more `h`, or a left/right `cdc_side`. A label is
  measured at least 0.6em wide here and in `validate.py`, so the two agree on
  a one-letter label in a narrow crossing block.
- `label` and `sublabel` are strings if present. `lines`, when present, is a
  non-empty list of strings and becomes the complete rendered block text;
  `label` / `sublabel` are ignored.
- `external` must be a real JSON boolean if present (string `"false"` and
  int `0` both fail).
- `optional` and `mono` are JSON booleans. `optional` is not allowed on
  external blocks (their border is already dashed). A `mono` name is measured
  at monospace width when checking that it fits.
- `side`, when present, is one of `left`, `right`, `top`, `bottom`. Use it on
  edge-placed external blocks so arrows connect to the inward-facing side.
- An `external: true` block may set `domain` (it keeps its dashed off-chip
  edge and takes the domain's accent bar). It may not set `domain_b`.
- A non-external block must set `domain` or `role` (or both), and each must
  be declared in `domains` / `roles`. `role` is not allowed on external
  blocks or together with `domain_b`.
- `domain_b` (if set on a non-external block) must reference a declared
  domain that is **different** from `domain`.
- `group` (if set on a block) must reference a key in the top-level `groups`
  map. Each declared group must be an object whose only allowed field is
  `label` (string).
- `lanes` (if present) is an object keyed on declared domain ids. Each entry
  must specify **exactly one** of `rows` or `cols`, with a non-empty list of
  non-negative numbers in 0.25 steps. `rows` -> horizontal band, `cols` ->
  vertical band.
- `bands` (if present) is an object keyed on functional region ids. Each entry
  must specify **exactly one** of `rows` or `cols`, using non-negative numbers
  in 0.25 steps; optional `color` / `border` values are `#RRGGBB`. `label`
  may be an empty string or null to suppress the band header.
- At most 3 lanes and bands may overlap at any point, counting a row region
  as crossing every column region (an upper bound: a region drawn past the
  blocks is counted as crossing too). Each tint shifts the ground a header
  or wire label sits on, and text crossing the edge of a stack has to read
  on both sides of it. Three tints of the most extreme colour still leave
  6.1:1; four can leave 4.53:1, so three keeps a margin; five white lanes on
  the dark canvas leave 3.5:1. Merge bands that mark the same thing.
- `legend`, if present, is a boolean or one of `"right"`, `"compact"`,
  `"none"`.

**Edges**
- `from` and `to` must reference existing block ids.
- Self-edges (`from == to`) are rejected.
- Duplicate ordered `(from, to)` pairs are rejected because they would render
  duplicate SVG `id` attributes.
- `kind` must be one of `axi-mm`, `axi-lite`, `axi-stream`, `tilelink`,
  `cdc`, `control`, `generic`.
- `width` must be an int or a short safe string when present. String labels
  must match `^\d+b?$|^[\w/+\- ]{1,24}$` so they stay readable and cannot be
  abused as arbitrary diagram text.
- `route.mode` (if set) is `"auto"`, `"direct"`, or `"orthogonal"`.
  `"direct"` cannot be combined with `from_side` / `to_side`: the single-bend
  route ignores blocks, so it cannot honour a face hint safely.
- `route.points` (if set) is a list of at least two `[x, y]` pairs with numeric
  coords. **Consecutive points must share x or y** - diagonal segments are
  rejected; insert an orthogonal waypoint instead.
- `label.dx` and `label.dy` are numeric; `label.segment` is int; `label.t` is
  in `[0, 1]`.
- `net` is a non-empty string. Members of one `(from, net)` share a `kind`
  and use none of `dir: "both"`, `route.points` or `route.mode: "direct"`.

**Grid**
- All keys are known (`cell_w`, `cell_h`, `gutter_x`, `gutter_y`, `margin`).
- All values are non-negative ints. Floats and bools rejected.

## validate.py - SVG geometry

| Code         | Means                                                       |
|--------------|-------------------------------------------------------------|
| `CROSSING`   | Arrow path passes through a block it doesn't connect to.    |
| `SPACING`    | Two parallel arrows < 15px apart (look like one line).      |
| `OVERLAP`    | Two arrows share the exact same route segment.              |
| `STUB`       | Arrow shaft shorter than ~1.5x the arrowhead.               |
| `TEXT_BLOCK` | A block overlaps text that isn't its own label (region headers and group labels belong to no block). |
| `TEXT_LEGEND` | The legend card covers diagram text: a block or edge label, region header or group label. |
| `TEXT_ARROW` | An arrow passes through text that isn't its own edge label. |
| `TEXT_TEXT`  | Two separate text labels significantly overlap.             |
| `PORT`       | Two arrow endpoints on the same block within 12px.          |
| `BITWIDTH`   | A long arrow has no nearby text label.                      |
| `DIAGONAL`   | An arrow segment is neither horizontal nor vertical.        |
| `ENDPOINT`   | An arrow start/end point is not attached to a block edge.   |
| `PERPENDICULAR` | An arrow endpoint leaves/enters along the block edge.    |
| `LOOP`       | A route detours even though a clear direct connection exists. |
| `CANVAS_BOUNDS` | A block, label, or arrow extends past the canvas edge and is clipped. |
| `SELF_CROSSING` | A wire crosses, touches or doubles back over its own path. |
| `ACCENT_TEXT` | A block's label touches its own domain bar.               |
| `ACCENT_SIZE` | A domain bar has no width or height, so it draws nothing.   |

## Fix recipes

### CROSSING
The router goes around blocks. When no channel keeps the clearance, it routes
again closer to the blocks, at half the clearance and then at a few pixels
(stderr: `warning: no clear channel for ...`). That can cost SPACING, OVERLAP
or an `ARROW_NEAR_BLOCK` warning, but never a CROSSING. A CROSSING has one of
two causes:

- The spec drew the wire itself: `route.mode: "direct"` or `route.points` run
  straight where they are told, blocks or not. Drop the override and let the
  router place the wire.
- There was no path around the blocks at all, and the renderer fell back to
  a direct route (stderr: `warning: no path at all for ...`). Give it room:
  widen `gutter_x` / `gutter_y`, or move the crowded blocks apart.

Do **not** answer either with more `route.points`.

### TEXT_BLOCK on edge labels
The label is too long for its gutter. In order of cheapness:
1. Shorten the text with a **string `label`** on the edge - e.g.
   `"label": "64b"`. Editing `width` cannot do this: the kind prefix is
   prepended to `width`, so `"width": "64b"` on an `axi-mm` edge still draws
   "AXI-MM 64b". A string `label` replaces the prefix and the width outright,
   and on its own satisfies the BITWIDTH check, so you do not need to keep a
   `width` alongside it.
2. Increase `gutter_x` / `gutter_y` in the spec's `grid`.
3. Move the source / target blocks to non-adjacent grid cells.

### TEXT_BLOCK on block labels
A block's `label` overflows its cell. Shorten the label, add a `sublabel`
to split content vertically, or increase `cell_w` in `grid`.

### TEXT_BLOCK on region headers and group labels
A header is drawn 18px below the top edge of its lane, band or group, so a
block reaches it when the region starts inside or just above that block:
- a lane, band or group on a fractional row (`rows: [0.5]`, or a group whose
  blocks sit at `row: 0.5` beside a block at `row: 0`): put the region and
  its blocks on whole rows;
- a column lane or band with `grid.margin` under 30: its header sits in the
  top margin, so raise `margin` to 30 or more.

### TEXT_LEGEND
The renderer widens the canvas past region headers, group labels and wire
labels, and `validate_spec.py` keeps block labels inside their blocks, so in
a checked diagram the legend card covers none of them. A block label that
overflows its block (rendered with `--skip-spec-check`) can reach under the
card: shorten it, or add a `sublabel`. Otherwise the SVG was edited after
rendering; render the spec again.

### PORT
Too many edges share one side of a block. Either split the block into
sub-blocks at different `(row, col)`s, or restructure topology so some
edges enter via different sides. Rare with the default renderer.

### OVERLAP
Two edges occupy the same visible horizontal or vertical run. Move one edge
into a different gutter, or reroute it around the shared corridor. If the two
edges represent the same bus, merge them into one higher-level bus edge.
Members of one `net` that leave the same face of the source share their
trunk by design (`data-net` in the SVG names that tree), so OVERLAP, SPACING,
PORT and ARROW_CROSSING are not reported between them. LOOP still is: a
member pays for the trunk it rides, so one that detours when a straight wire
was clear is a real defect.

### BITWIDTH
The edge has no `width` in the JSON. Add it. For protocols, a string is
fine: `"width": "RGMII"` / `"width": "SPI"`. For parametric widths use the
parameter name: `"width": "DATA_W"`.

### TEXT_ARROW
The gutter is too crowded for the label to find clear space. Widen
`gutter_x` / `gutter_y`, shorten the label, or move the blocks apart.

Not yet checked: a wire through a region header or group label. Text with
no owner of its own is excused next to the nearest wire, and the router does
not yet route around headers, so look at headers that a wire runs across.

### STUB / SPACING
Almost never with the renderer - it prices both. If they fire, it's a
renderer bug: capture the JSON and the SVG and report.

### DIAGONAL
Either a hand-edited SVG or explicit `route.points` whose consecutive entries
don't share an x or y coordinate. The renderer itself never emits diagonals.
Re-render from the JSON, or insert an intermediate orthogonal waypoint
(`[x1, y1] -> [x2, y1] -> [x2, y2]` instead of `[x1, y1] -> [x2, y2]`).

### ENDPOINT
Almost always explicit `route.points`. The first point must sit exactly on the
source block boundary and the last point must sit exactly on the target block
boundary. Do not start inside the block or in the gutter. Use the rendered
block `x/y/width/height` values, or prefer `route.mode` when a standard route
is enough.

### PERPENDICULAR
Usually explicit `route.points`: the router leaves and enters perpendicular,
with end segments over 4px, wherever the blocks leave room. A straight
wire between two blocks 4px apart or less fails too (with STUB): move them
apart. Two other sources print a warning on stderr, so check there before
hunting the JSON:

- `warning: no room to bend for ...`: a block stands so close to a port, in
  front of it or just off its line, that the wire has to bend within 4px of
  it. Usually two facing blocks whose ports do not line up. Move the blocks apart, or line them up
  so the ports meet straight on.
- `warning: no path at all for ...`: the fallback the renderer draws for an
  edge the search could not place at all. Give it room, as for CROSSING.

A route point on a block's left/right side
must connect to a horizontal segment; a point on a top/bottom side must connect
to a vertical segment. The segment must point outward from the block before it
turns. Add a short stub:

- right side: `[block_right, y] -> [block_right + 40, y] -> ...`
- left side: `[block_left, y] -> [block_left - 40, y] -> ...`
- top side: `[x, block_top] -> [x, block_top - 40] -> ...`
- bottom side: `[x, block_bottom] -> [x, block_bottom + 40] -> ...`

### LOOP
The connected ports are collinear, face each other, and have no intervening
block, but the route still leaves the direct segment and comes back. Remove
the extra waypoints or set `route.mode: "direct"` (on a hinted edge, drop
the `from_side` / `to_side` hint instead; on a `net` member, neither applies -
the router owns the trunk). If the detour exists to
avoid a text label, prefer moving the label with `label.dx` / `label.dy`;
block-to-block geometry should stay direct.

### SELF_CROSSING
With `route.points`, a waypoint turns the wire back across or along its
own path: drop it. On a routed wire it is a router bug - report it with the
spec; as a stopgap, move the blocks so the wire has a plainer path.

### ACCENT_TEXT / ACCENT_SIZE
`validate_spec.py` already keeps labels clear of the bars, so from a spec
that passed it these mean the SVG was edited by hand, or the renderer and
the spec validator disagree on the geometry - report it with the spec. Make
the block taller or wider, or shorten the label.

### CANVAS_BOUNDS
Something is drawn outside the canvas and gets clipped. The renderer already
grows the canvas to enclose blocks, edge labels, and group boxes that spill
below or to the right of the grid, so this usually means a route was forced
off the left/top edge. The common cause is a self-contradictory external
block: `side` names a canvas edge that disagrees with the block's `(row, col)`
(e.g. `side: "right"` on a block in column 0), so its port faces away from its
neighbours and the arrow loops out of frame. Place the external block in the
row/column that matches its `side` (a `side: "right"` block belongs in the
rightmost column), or drop the `side` hint and let the renderer pick the
nearest side.

## Warnings

Warnings never fail the run. They describe legal output that is probably not
what was meant.

### ARROW_CROSSING
Two wires cross. The router prices crossings heavily, so this means the layout
left no channel - or the topology is genuinely non-planar, in which case the
crossing is correct and should stay. Try reordering the blocks so the two
wires run in different channels.

### ARROW_NEAR_BLOCK
A wire passes within 6px of a block it does not connect to, where it is hard
to tell from the block's border. The router keeps 12px and only comes closer
for a wire with no channel that wide; stderr's `no clear channel` names every
routed wire drawn closer than 12px to a foreign block, net members included.
Hand-routed, `direct` and fallback wires are only reported here. Widen
`gutter_x` / `gutter_y`, or move the blocks so the wire has a channel. With
hand-written `route.points`, move the waypoints off the block.

### ISOLATED
A block no wire touches. Usually an edge was dropped; a diagram that draws a
crypto block with nothing attached is claiming the design does not connect it.
Connect it, or drop the block. Legitimately standalone blocks (a PLL, a pad
ring) can keep the warning.

### CDC_ORIENTATION / CDC_WRAP / CDC_PORT_SIDE (spec hints)
`validate_spec.py` hints, not SVG checks. A wire on a crossing block
(`domain_b`) lands on the face of the clock it carries: `domain_b` on
`cdc_side`, `domain` on the face opposite. A wire whose neighbour lies wholly
beyond that face goes straight in; one whose neighbour's middle lies past the
opposite face has to go around the block. A neighbour partly level with the
block counts by which half of the block its middle faces: the face's half
bends the wire toward it, the far half doubles it back around a corner.
Hand-drawn (`route.points`) and `direct` wires are not pinned to a face and
not scored, and an end with a `from_side` / `to_side` hint is the author's
call: it is not scored either, so after changing `cdc_side` check the hints
(`CDC_PORT_SIDE`). The scores come from block positions only; in a crowded gap the
router can still bend a wire further, so render and check after following a
hint.

- `CDC_ORIENTATION`: another `cdc_side` sends fewer of the block's wires
  around it, then fewer doubling back, then more straight in. Set it to the
  side named; on a tie every equal side is named.
- `CDC_WRAP`: the `cdc_side` set is already among the best, but this wire still
  goes around the block. Move the named neighbour toward its clock's face, or move the
  crossing block. Two clocks on opposite faces cannot both face neighbours
  on the same side, so put a chain's input and output on opposite sides of
  the crossing.
- `CDC_PORT_SIDE`: a `from_side` / `to_side` hint puts a wire on the other
  clock's face. Drop the hint.
- render stderr `warning: no path from the clock face for ...`: the router
  found no path from the wire's clock face, usually a block standing too
  close to it, but found one from the face it would have had without the
  clock rule, so it was drawn there. A wire with no path from either face
  takes its clock face back (`no path at all`), unless that would leave
  another wire without a path; then both warnings name it. Move the
  blocks apart.

### CHAIN_WRAP (spec hint)
`validate_spec.py` hint, not an SVG check. A pipeline of at least four
internal stages wraps onto another row and one link jumps back across the
drawing - the row-major wrap, where every row runs left to right. Run the
next row in the opposite direction so the link is a short U-turn: stage N on
the right end of row 0 feeds stage N+1 directly below it on row 1, and row 1
flows right to left. External ports can then sit together on one edge.

## When iteration doesn't converge

Cap at 3 *fix* attempts - the first render plus up to three retries, so at most 4 renders. If the validator still reports after that:

- Print the remaining violations verbatim (so the user sees what failed).
- Tell the user the layout isn't converging.
- Suggest a topology change. Examples that usually unstick things:
  - "Place the interconnect in the center of the grid, not on the edge."
  - "Split row 2 into two rows so labels have more horizontal room."
  - "Promote the CDC block to its own column instead of sharing one with the producer."
