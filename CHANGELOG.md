# Changelog

## 1.5.0

### Wires land on their own clock's face

- A wire on a clock-crossing block (`domain_b`) lands on the face whose bar
  is the clock it carries, the clock it shares with the block at its other
  end. A wire from the AXI fabric used to enter an AXI-to-APB bridge on
  whichever face looked toward the fabric, which could be the APB face. A
  `from_side` / `to_side` hint still wins, and a `cdc` edge, a wire to a
  block that shares both clocks, a hand-drawn wire (`route.points`) and a
  `direct` wire follow geometry as before. When the router finds no path
  from a wire's clock face (a block stands too close to it), the wire is
  tried on the face it would have had before, and that routing is kept
  only if fewer wires are left without a path. The renderer then warns
  that the wire is off its clock's face. A wire that finds no path from
  either face takes its clock face back, unless that would leave another
  wire without a path; then both warnings name it. A `net` from a crossing block
  whose members carry different clocks now leaves from two faces, one
  trunk per clock. Diagrams without a crossing block render exactly as
  before.
- `CDC_ORIENTATION` scores `cdc_side` the way the renderer now routes. A
  wire whose neighbour lies wholly beyond its clock's face goes straight in;
  one whose neighbour's middle lies past the opposite face goes around the
  block. A neighbour partly level with the block counts half, by which half
  of the block it faces. The best `cdc_side` sends the fewest wires around,
  then doubles back the fewest, then sends the most straight in. It is an
  estimate from block positions: in a crowded gap the router can still bend
  a wire further.
  Diagonal neighbours count (they used to be skipped), an off-chip partner
  counts from its inward port, and a tie names every equal side, where it
  used to say nothing.
- New `CDC_WRAP` hint: a wire goes around the block and no `cdc_side` sends
  fewer around, so move a block. New `CDC_PORT_SIDE` hint: a side hint puts
  a wire on the other clock's face.
- The SoC and both OpenTitan samples are re-laid out so no wire goes around
  a crossing block: the SoC's APB bridge and DDR controller cross
  top-to-bottom under the interconnect, and the peripheral crossbars face
  their bus on one side and their peripherals on the other. In the
  one-level OpenTitan sample the bus still comes down beside the crossbar
  and turns into its bus face. In the lanes sample the ADC stream now
  dog-legs into the left face of SDRAM_FIFO, its own clock's face, where it
  used to drop straight into the top.

## 1.4.0

### A quieter default look

Colour now carries one meaning, the clock domain. It used to carry two:
block fills meant the clock domain and wire hues meant the protocol, so a
reader had two colour keys to decode and every block was drawn equally loud.

- Blocks are neutral cards (white on white in light, slate on near-black in
  dark) with a 4px accent bar inside one edge in the domain's colour. Block
  text is always ink on the card, so the black/white text flip is gone.
- A clock-crossing block (`domain_b`) draws a bar for each domain:
  `domain_b` on its `cdc_side` face, `domain` on the face opposite. This
  replaces the split gradient fill and keeps its meaning, which is still
  what the `CDC_ORIENTATION` hint scores. Role blocks take the role's bar.
  External blocks are cards with a dashed edge, plus the domain bar when
  clocked.
- Wires are neutral ink. Buses (`axi-mm`, `axi-stream`, `tilelink`,
  `axi-lite`) are heavy and told apart by the head, since an explicit
  `label` drops the protocol prefix: AXI-Lite has an open triangle and
  AXI-Stream an open chevron. TileLink keeps AXI-MM's filled head, so a
  TileLink edge without a `label` of its own is now labelled `TL 32b` (or
  `TL` with no width) rather than `32b` (or nothing). A width that already
  names its bus keeps no extra prefix: `64b AXI-Stream`, `32b TileLink`,
  `I TL-UL`, `TL32b`, `x-TL` and `AXI-MM-64b` stay as written, while
  `TLB miss`, `8TL` and, on an AXI-Stream edge, `AXI-SG 64b` name no bus and
  get one. Sideband
  wires are soft ink: `cdc` dashed, `control` dotted (it was dashed, and only
  hue told it apart from `cdc`), `generic` thin. Wire labels are soft ink,
  lightened or darkened where a lane or band tint under them needs it.
  Stroke widths and marker sizes are unchanged, so the
  validator's stub rule reads every diagram as before.
- Lanes and bands keep their tint, with a solid hairline edge in place of the
  dashed one. The header takes the domain accent, checked against the tint it
  sits on. The legend uses a miniature card and bar as each domain's swatch.
- WCAG AA in both themes: every text, domain bar, legend swatch and region
  header clears 4.5:1, and wires and block edges 3:1. Region and legend-card
  outlines are deliberately faint hairlines and are not held to 3:1. The old
  light card edge was effectively invisible; the dark canvas moves from pure
  black to #0b1120. A domain's accent takes its hue from `color` (or from
  `border` when that is all it has) in both themes, so an `auto` diagram
  keeps each domain's hue when the OS theme changes. Only the lightness moves,
  just enough to reach 4.5:1 against the card, so any palette reads: Material
  yellow (1.2:1 on white) and pale role tints come out as clear hues, not
  grey. A domain given only a `border` tints its lane in that hue too. Every
  lane and band is drawn before any header, so none covers another's header,
  and each header, wire label and group label is held to 4.5:1 against every
  blend of canvas and tints under it, stacked bands included: its ink is
  moved toward black or white, whichever clears all of them at once in
  fewer steps.
- `validate_spec.py` rejects lanes and bands stacked more than 3 deep at any
  point (a row region crosses every column region). Text crossing the edge
  of a stack has to read on both sides of it. With 3 tints of the most
  extreme colour the best ink still clears 6.1:1 in dark and 8.8:1 in
  light; 4 can leave 4.53:1, so 3 keeps a margin; 5 white lanes on dark
  leave 3.5:1. Under `--skip-spec-check` a deeper stack is drawn with the
  best ink and a warning naming the text.
- A row lane or band on the first row no longer covers the title and
  subtitle when `grid.margin` is under 30px (its header overprinted the
  subtitle): the title area grows to make room for the region's header
  padding.
- Region headers and group labels are marked in the SVG
  (`data-role="region-header"` / `"group-label"`), and `validate.py` no
  longer counts them as text of the block under them, so a header a card
  hides is a `TEXT_BLOCK` violation instead of passing: a lane on a
  fractional row, or a column region's header with `grid.margin` under 30px.
- The canvas, and the legend card to its right, make room for region
  headers and group labels. A long header on the last column used to run
  under the card in every legend mode, and off the canvas with
  `"legend": "none"`. A lane or band placed past the blocks fits inside the
  canvas; most of it used to be cut off.
- `validate.py` measures tracked text with its letter-spacing, so it checks
  a header, group label or title to its last glyph. Overlaps it used to miss
  at the tail are now reported, and a long title reaches `CANVAS_BOUNDS` a
  few characters sooner (the renderer does not yet size the canvas for the
  title). A new `TEXT_LEGEND` violation reports diagram text under the
  legend card.
- `tests.py` measures every rendered text pixel by pixel over the tints and
  cards drawn under it, in both halves of an `auto` diagram, and fails a
  text a card drawn later hides. Bars and swatches are read from rendered
  output too.
- Domain bars stay clear of labels: `validate_spec.py` rejects a label that
  would come within 2px of its block's own bar (a short block with
  `cdc_side` top/bottom is the usual case), and `validate.py` reports
  `ACCENT_TEXT` for a label touching its bar and `ACCENT_SIZE` for a bar with
  no size. On a small block the bar keeps half the edge's length instead of
  going negative. A block with a left or right bar (any clocked block,
  except a crossing with `cdc_side` top/bottom) now needs to be 16px wider
  than its label instead of 12px: a label within 4px of the old limit is
  rejected (none in the corpus below is). Both validators
  measure a label at least 0.6em wide, so they agree on one-letter labels.
- Colour maths reads `#RGB` as well as `#RRGGBB`. Under `--skip-spec-check`,
  with a warning each: any other colour form (`red`) on a domain, role or
  band is drawn and measured as neutral grey, rather than tinting a lane red
  behind a grey bar; an empty colour takes the default; a `domains`,
  `roles`, `bands` or `lanes` table that is not an object (a null `domains`
  included) is treated as empty, and an entry in one that is not an object
  is dropped. A null `roles`, `bands` or `lanes` table, which
  `validate_spec.py` accepts as no table, is treated as empty without a
  warning. Other
  malformed input (groups, rows/cols values, blocks, edges) can still crash
  the renderer; that is what the spec check is for.
- `render.py` writes LF line endings on every OS, so a sample rendered on
  Windows matches the tracked one, and carries its own copy of Python
  3.12's HLS conversion, so Python 3.10 and 3.11 pick the same 8-bit
  colours (their `colorsys` differs in the last bit, gh-106498).

Layout and routing are untouched. On 2142 specs (the fuzz corpus included),
rendered in both themes, block rectangles, wire paths and canvas sizes are
byte-identical to 1.3.1, and so are text positions except on TileLink edges
given only a width, whose label gains `TL`. Text style changes: lane, band
and group headers go from weight 700 to 600 and lane and band headers gain
letter-spacing 0.4; sublabels are no longer italic and detail lines no longer
drawn at 0.85 opacity. Every tracked sample is re-rendered.

## 1.3.1

### Routing

- Crossings now cost the router something. It prices a wire one lattice step
  at a time, and every routed wire lies on lattice lines, so a crossing always
  fell on a node at the end of a step - where the strict crossing test, meant
  for whole wires, never counts one. `CROSS_COST` was effectively zero. The
  router now charges a crossing on the step that reaches it. In
  `sample_soc` the interconnect's two AXI-L wires nest instead of crossing
  twice (1 ARROW_CROSSING warning to 0). `sample_opentitan_depth2` keeps its
  8 warnings, with one crossing point fewer (10 to 9).
- A wire no longer runs along its own block's face. The search exempted a
  wire's endpoint blocks from their clearance halo, so it could reach the
  face line and slide along it, leaving a zero-length end segment drawn on
  the border (PERPENDICULAR). Endpoint blocks now keep the halo (less a
  hair, since the stubs sit on its edge), so wires leave and enter square.
  Where two wired blocks stand closer than two clearances, their halos
  shrink for that wire only, just enough to let its stubs out.
- Where the block at a wire's other end stands closer than two clearances
  ahead of a port - squarely in front of it, or wired on the face looking
  back - the port's stub stops halfway across the gap instead of 12px out.
  Two facing ports at different heights now bend once, down the middle,
  rather than leaving a 3px end segment (PERPENDICULAR), and both ends agree
  on the line, so the wire never has to cross its own first run to reach the
  port. Any other block ahead, in front of the port or just off its line,
  holds the stub 7px off it (halfway in a narrower gap), so unrelated wires
  leaving two facing blocks keep separate lines and a block just off the
  line no longer traps the stub. A stub is never cut to an end of 4px or
  less, too short to read as perpendicular, unless the full stub would pass
  closer than 3px to the block, where no search could leave it; the distance
  is to the whole stub, so a thin block across the port line is never
  jumped. A block 6px or less in front of a port still leaves the stub too
  close to it to be left, and the wire falls back (stderr:
  `no path at all`). A block too close to bend more than 4px from the port
  leaves an end segment too short to read as perpendicular; the render says
  so (stderr: `no room to bend`).
- A net member may leave its trunk anywhere past the first 4px, and starts
  from the stub the trunk was actually drawn from. A 12px cut-off, and a
  stub recomputed for each member's own target, made members go round and
  cross their own trunk where a block stood close to the source port.
- A wire with no channel that keeps the clearance is searched again at half
  the clearance, then at 3px (stderr: `no clear channel`) - never at zero,
  where a wire drawn in the seam between two blocks vanishes into both
  borders. The direct fallback, which ignores blocks and so could draw
  straight through one, is now only for a wire with no path around the
  blocks at all (stderr: `no path at all`). `no clear channel` names every
  routed wire drawn closer than the clearance to a block it does not end
  on, including a net member that rides a squeezed trunk; hand-routed,
  `direct` and fallback wires are left to the validator.

### Validation

- New warning `ARROW_NEAR_BLOCK`: a wire passing under 6px from a block it
  does not connect to, where it is hard to tell from the border. The blocks
  a wire connects come from the SVG's `data-from` / `data-to`.
- `validation.md`: a CROSSING can also come from a spec's own `direct` or
  `route.points` wire, not only from the fallback.
- New violation `SELF_CROSSING`: a wire that crosses, touches or doubles
  back over its own path. No other rule compares a wire with itself, and a
  net member is exempt from the others against its own trunk, so a member
  looping across its trunk passed. A closed outline, a path that lifts the
  pen to a new point, and a curve (read as its chord) are not checked.
- CROSSING takes a wire's blocks from `data-from` / `data-to` too. Judged by
  where the wire ends, a hand-routed wire straight through a block, into a
  port within 4px of that block's face, counted the block as its own and
  went unreported. A name that matches no block, or a missing one, falls
  back to where that end lies.
- Legend swatches are recognised by an id starting with `legend`, in every
  rule. Several rules skipped any wire with `legend` anywhere in its id, so
  every wire of a block named, say, `legend_src` went unchecked.

### Known issue

- Pricing crossings moved some wires onto a block's stub line. Where a face
  carries ports closer than the router's 20px lane separation, a wire into
  one of them can share a short run with a wire leaving its neighbour
  (OVERLAP). Across 257 stress specs, OVERLAP rose from 26 to 47 against
  1.3.0, while PERPENDICULAR fell from 154 to 0 and CROSSING from 15 to 2.
  On 300 specs with blocks a few pixels apart, measured against pricing
  crossings alone, the endpoint halos and stub rules leave OVERLAP level
  (35 to 34) but draw more wires closer than 15px (SPACING 417 to 436),
  while blind fallbacks fell from 128 wires to 57 and PERPENDICULAR from 71
  to 54. A gap under about 30px between facing blocks cannot hold two
  wires 15px apart.

## 1.3.0

### Diagram language

- `optional` on blocks: a tight dotted border for blocks that exist only under
  a generate or parameter, plus an *Optional (generate)* legend row.
- `mono` on blocks: the block name in monospace, so RTL module names read as
  identifiers. The spec validator and the SVG validator measure it at
  monospace width.
- `subtitle` (a muted line under the title) and `notes` (italic footnotes
  under the drawing, legend and lanes; the canvas widens to fit, and column
  lanes stop above them).
- `lines` blocks: detail lines after the first are now weight 400 at 85%
  opacity, so the block's name reads first. Samples with `lines` blocks were
  regenerated; geometry is unchanged.

- `theme: "auto"` (and `--theme auto`): one SVG that follows the viewer's
  `prefers-color-scheme`. It is the light render plus a stylesheet that turns
  each themed colour into its dark value, built by rendering both themes and
  merging them, so it can never drift from `light` / `dark`. Viewers without
  CSS show light. The stylesheet is scoped to an id on the root `<svg>`, so
  an SVG inlined into an HTML page restyles nothing else on it. SKILL.md now
  makes `auto` the default for README output, where a fixed theme is a black
  slab in light mode or a glare in dark mode.
- `control` edge kind (amber dashed) for controller-to-stage sequencing, so a
  frame FSM's start / flush / select wires read apart from the datapath.
  SKILL.md now says to keep that fan-out instead of hiding it as control
  clutter.
- `net` on edges: a fan-out drawn as one tree. Members share a source port and
  trunk; later members branch off the tree wherever it is cheapest (a
  multi-start search over the same lattice), with a junction dot at each
  branch and each label on its own branch. A branch pays for the trunk it
  rides, so a target in line with the source still gets a straight wire, and
  LOOP still applies to net members. Each face of the source is its own tree,
  in the router and in the SVG's `data-net`.
- `roles` + block `role`: colour by function. In a single-clock design every
  block shared one domain colour, which told the reader nothing; the legend
  lists roles under *Functions* and drops a domain only role blocks use.
- SVGs carry `role="img"` and a `<title>`, the accessible name of a README
  `<img>`.

### Hints

- `CHAIN_WRAP`: a pipeline of four or more stages wrapped row-major leaves one
  link running back across the drawing; the hint suggests the U-turn layout,
  which SKILL.md now recommends.
- `SINGLE_DOMAIN`: one clock domain colours every block; suggests `roles`.

### Fixes

- `dir: "both"` referenced `ah-*-start` markers that were never defined, so
  the start arrowhead was silently missing. They are now emitted (with
  `orient="auto-start-reverse"`) for the kinds a bidirectional edge uses.
- An explicit label `dy` on a horizontal wire (and `dx` on a vertical one)
  was dropped; both offsets now move the label exactly as far as asked.
- A label's own wire no longer counts against its placement. The exemption
  compared segments by object identity and so never matched, pushing labels
  off clear spots beside their own bends.
- An explicit label `segment` / `t` on a `net` member indexes the whole wire,
  as documented, instead of the branch left after the shared trunk.
- A repeated `(from, to)` pair's suffixed SVG id can no longer equal another
  edge's id (`a`->`b` twice next to `a`->`b-2`).
- A non-list `lines` is reported as a spec error instead of a `TypeError`:
  the geometry checks now run only on a structurally valid spec.
- The router's outer bypass lane sits a full lane separation beyond the port
  stubs, so two wires going round the row both use it cleanly. At the default
  margin it no longer runs on the canvas edge (clipping half the stroke) or
  under the title; where the margin is too small for that, it comes in to
  stay on the canvas, but never inside the blocks' clearance.
- Hand-routed (`route.points`) and `direct` wires are priced into the search,
  so an automatic route no longer lays itself on top of one.
- `route.mode: "direct"` is rejected on a `net` member (the router draws the
  shared trunk, as with `route.points`) and together with `from_side` /
  `to_side` unless `route.points` overrides it: the single-bend route ignores
  blocks, so `right` -> `right` along one row ran straight through every
  block in between.

### Routing

- Replaced the single-bend Manhattan router with an obstacle-aware search
  (`routing.py`). Routes now go *around* blocks instead of through them, keep
  parallel wires apart, and price crossings. Every hand-written `route.points`
  waypoint has been deleted from the tracked sample specs - all six render
  clean without them.
- Ports on a block side are ordered by where the connected block actually sits,
  so wires no longer cross on the way out of a fan-out. Edges with explicit
  `route.points` no longer consume a port they do not use.
- A wire can no longer cross its own endpoint block. The endpoint blocks were
  exempt from the obstacle test outright, when the exemption is only needed so
  the port stub may start on the block face; `from_side: "right"` on a
  right-to-left edge drew a straight line back across the source block. They
  are now exempt from the clearance halo only.
- Edge side selection compares real block centres instead of `col` alone, so
  `w`/`h` overrides and quarter-step placement pick sensible sides.
- Edge labels are placed one at a time against blocks, other wires and the
  labels already placed, and are clamped to the segment they label rather than
  to the straight line between the two ports.

### Schema

- `label` on an edge may now be a **string** (the text to draw). It was
  placement-only, so the natural `"label": "IRQ"` was rejected.
- Added `dir: "both"` for a bus drawn with an arrowhead at each end.
- Added `from_side` / `to_side` on an edge: name the face a wire leaves or
  enters and let the router find the path. This is the supported way to nudge
  one wire that routes legally but reads badly, in place of `route.points`.
  A hint on one end pins only that end; the other still follows geometry.
- Two edges may now share the same `(from, to)` pair - a request bus and its
  response bus are two wires. The renderer suffixes the second SVG id.
- `width` accepts bus notation: `"[31:0]"`, `"1.5 Gbps"`, `"x4"`. The old
  pattern rejected the very form `validate.py` recommends in its BITWIDTH
  message.
- The kind prefix is no longer prepended twice when the author already wrote
  it ("AXI-MM AXI-MM 64b").

### Validation

- `validate_spec.py` now rejects blocks that would **overlap** on the canvas
  and block **labels that would not fit**. Neither was checked anywhere:
  quarter-step placement and `w`/`h` overrides both produced silent overlaps.
- Added warnings, which never fail the run: `ARROW_CROSSING` (two wires cross)
  and `ISOLATED` (a block no wire attaches to).
- The renderer marks its own output (`data-role`, `data-owner`, `data-from`,
  `data-to`) and the validator reads it, instead of guessing a text label's
  owner by proximity or dropping any block whose id starts with `lane_`.

### Documentation

- `references/extraction.md` gained a step for turning the top module's own
  ports into `external` blocks grouped by physical interface. Nothing said to
  do this, so designs came out with their boundary blocks `ISOLATED`.
- Stated that the hide lists name *categories*, not literal name globs, so a
  hand-written `clk_rst_gen` is recognised as a clock primitive.
- Stated that a CDC **block** and a `cdc` **edge** never describe the same
  crossing, and which clock belongs in `domain` vs `domain_b`.
- The TEXT_BLOCK recipe now names the field that actually shortens a label
  (a string `label`, not `width`).
- Fixed the retry cap, which read as 3 renders in `SKILL.md` and 4 in
  `references/validation.md`.
- Documented that a block's `side` must agree with its `(row, col)` in the
  schema table, not only in a validation recipe.
- `validate_spec.py` echoes the path as it was given rather than rewritten
  with the host's separators.

### Clock domains and CDC

- Added non-fatal `LEGEND_UNUSED` hints for declared clock domains that paint no
  block or lane, and `CDC_ORIENTATION` hints when connected left/right neighbors
  suggest a CDC split is reversed.
- Documented the default CDC split convention: `domain` is the left half and
  `domain_b` is the right half.
- Added `cdc_side` so the `domain_b` half of a CDC block can face left, right,
  top, or bottom. Orientation hints now consider connected neighbors on all four
  sides and recommend the best unambiguous setting.
- Allowed `external: true` blocks to declare `domain`; these now keep the domain
  fill and use a dashed off-chip border. External CDC blocks remain invalid.

### Code

- New `geometry.py` (text metrics and orthogonal predicates), `gridmodel.py`
  (cell arithmetic and block label rows) and `routing.py`. The glyph-advance
  table, `rect_overlap_area` and two divergent `seg_rect_clip` implementations
  were duplicated across `render.py` and `validate.py`; they now live once.
- `render.py` validates the spec before rendering, so a missing field is a
  numbered message instead of a `KeyError` traceback, and takes proper
  `argparse` arguments with `--help`.
- SVG ids built from spec ids are sanitised, so a block called "DMA / SG" no
  longer emits a dangling `url(#grad-DMA / SG)` reference.

## 1.2.10

- Fixed a canvas-sizing bug where edge labels and arrows routed in the bottom
  gutter (below the last block row) were clipped past the canvas edge - visible
  on the `AXI-L 32b` label in the SoC sample. `render.py` now measures all drawn
  geometry (blocks, edge paths, edge labels, group boxes) before emitting the
  `<svg>` and grows the canvas to enclose it; dimensions stay integer.
- Added a `CANVAS_BOUNDS` geometry rule to `validate.py` that flags any block,
  label, or arrow clipped by the canvas edge - the backstop that would have
  caught the above. A self-contradictory external `side` hint (e.g. `side:
  "right"` in the leftmost column) is reported here rather than silently
  auto-grown; see `references/validation.md`.
- Regenerated the tracked sample SVGs under the corrected canvas bounds.

## 1.2.9

- Fixed text-width estimation in both `render.py` and `validate.py`: replaced
  the `len(text) * font_size * 0.55` monospace approximation with a per-glyph
  proportional advance-width table (Adobe AFM, Helvetica/Arial-class). Edge
  labels and clearance masks are now sized to their real width, and the text
  geometry checks no longer report phantom overlaps or miss real ones.
- Added an SVG snapshot regression test: every tracked `sample_*.svg` is diffed
  against a fresh render of its spec, so a rendering change that still passes
  geometry validation can no longer ship silently. Refresh the tracked samples
  after an intentional change with `python tests.py --update-samples`.
- Hardened the validator regression fixture test to assert a minimum count per
  violation code instead of one magic total, so it fails on a dropped rule but
  tolerates newly added checks.
- Regenerated the tracked sample SVGs under the corrected text metrics.
- Condensed `references/schema.md` (~15% smaller) by cutting prose that merely
  restated the field tables; every field, constraint, and example is retained.
  This reference loads on nearly every skill invocation.

## 1.2.0

- Added geometry validators for overlapping text, diagonal segments, floating
  endpoints, perpendicular block entry/exit, and unnecessary route loops.
- Added TileLink / TL-UL as a first-class edge kind.
- Added compact legends, functional bands, quarter-step placement, compact
  multi-line block labels, and local block size overrides for dense SoC
  diagrams.
- Tightened sample coverage so tracked sample specs render and validate in
  both light and dark themes.
- Removed inert extraction metadata from the JSON schema; extraction policy is
  now documented as guidance rather than renderer input.
- Tightened SVG output safety by escaping quotes in attribute values.
