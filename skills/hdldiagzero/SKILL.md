---
name: hdldiagzero
description: Generate validated SVG block diagrams for HDL/RTL/FPGA/SoC designs. Use when asked to draw, diagram, sketch, render, or visualize Verilog, SystemVerilog, VHDL, Vivado BD, or LiteX architecture. Produces JSON specs plus SVGs, color-codes clock domains, distinguishes AXI/MM/Lite/Stream and TileLink, and hides clock/reset/JTAG/debug detail by default.
---

# hdldiagZero

Create a small JSON architecture spec from HDL, then use this skill's scripts to render and validate the SVG. Edit JSON only; never hand-edit SVG.

Pipeline: HDL -> `spec.json` -> `render.py` -> `diagram.svg` -> `validate.py`.

## Locate Scripts

Use the directory containing this `SKILL.md`. If unavailable, search `~/.codex/skills/hdldiagzero/`, `~/.claude/skills/hdldiagzero/`, then any user-named skill root. Ask once if still not found.

- `render.py spec.json out.svg`: render JSON to SVG; set `theme` per *Defaults*, or override with `--theme light|dark|auto`. It validates the spec first and renders nothing if the spec is broken.
- `validate_spec.py spec.json`: optional pre-check; `render.py` runs the same checks.
- `validate.py out.svg`: run after rendering.

Read references only when needed:
- `references/schema.md`: JSON fields, examples, layout options.
- `references/extraction.md`: top detection, hierarchy walking, interface classification, clock domains, exclusions.
- `references/validation.md`: validator errors and fix recipes.

## Defaults

- Theme: `auto` (follows the viewer's light/dark setting; light where CSS is unavailable) for anything embedded in a README, docs site or web page - a fixed theme is a black slab in light mode or a glaring card in dark mode. Use fixed `light` / `dark` only when the user asks for one or the SVG goes into a slide or print.
- Depth: top plus direct children.
- Outputs: `docs/architecture.json` and `docs/architecture.svg` unless the user names paths.
- Hide clock/reset nets, JTAG/debug/ILA/VIO, vendor primitives, FIFO/BRAM leaves, per-register AXI-Lite wiring, and soft-processor internals unless explicitly requested.
- Keep the control plane. When a controller or frame FSM sequences the datapath, draw its fan-out to the stages it drives as `control` edges; a register block floating beside a pipeline with no wires into it hides what it does.
- Ask only when multiple plausible tops exist and no project hint resolves them.

## Workflow

1. Find the top: prefer `top.v`, `*_top.{sv,vhd}`, `system.bd`, `litex_soc.py`, project files, or build scripts. Use `references/extraction.md` if uncertain.

2. Extract hierarchy to requested depth. For depth > 1, declare expanded parents in top-level `groups` and assign child blocks with `group`.

3. Turn the top module's own ports into `external: true` blocks, one per
   physical interface (DDR pads, camera lanes, board I/O), placed at the
   canvas edge they leave from with a matching `side`. Clock/reset/JTAG ports
   are excluded by the hide policy. See `references/extraction.md`.

4. Assign clock domains from ports, constraints, PLL/MMCM outputs, transceivers, or CDC primitives. Omit unknown frequencies; do not invent `? MHz`. Use `domain_b` only for blocks whose architectural purpose is CDC; otherwise use a `cdc` edge. Each wire on a CDC block lands on the face of its own clock, so place each clock's blocks on that face's side and set `cdc_side` to match (`CDC_ORIENTATION` / `CDC_WRAP` hints). When the whole design runs on one clock, colour by function instead: declare `roles` (e.g. datapath / control) and set `role` on each block (`SINGLE_DOMAIN` hint).

5. Classify connections from actual ports: `axi-mm`, `axi-lite`, `axi-stream`, `tilelink`, `cdc`, `control`, or `generic`. Read widths from declarations; for parametric widths, use the parameter name string. Use `control` for sequencing from a controller/FSM to the stages it drives (start, flush, enable, table select), so it reads apart from the data path. Give a controller's fan-out one `net` id so it draws as a shared trunk with branches instead of parallel wires, and pin the trunk's face with `from_side`.

6. Write JSON. Place blocks; the renderer routes the wires. Never write `route.points` - the router searches the free channels between blocks and goes around obstacles on its own, so hand-picked coordinates only make the drawing worse and go stale on the next edit.

   Placement guidance:
   - Integer rows/cols by default; quarter steps are okay for tighter placement.
   - Put connected blocks near each other. Distance costs wire, not correctness.
   - Wrap a long pipeline as a U-turn: row 0 left to right, row 1 right to left directly below, so every stage sits beside its successor. A row-major wrap leaves one wire running back across the whole drawing (`CHAIN_WRAP` hint). A controller row can sit between the two pipeline rows, with `control` edges up and down.
   - A hub (interconnect, crossbar) reads best with its neighbours spread
     over several sides rather than stacked on one. A real crossbar has more
     than four neighbours; that is fine - masters on one side, slaves on the
     opposite side, and the rest above and below. What to avoid is six wires
     entering one face.
   - Prefer `grid.cell_w/cell_h` for diagram-wide sizing and block `w/h` only for local exceptions. Oversized blocks spill into neighbouring cells; `validate_spec.py` rejects the overlap, so leave a cell free.
   - Long block text goes in `lines`, not a wider block. `validate_spec.py` rejects a label that will not fit, or one that would run into the block's domain bars (a short CDC block with `cdc_side` top/bottom: give it more `h` or a left/right side).
   - Name a block after its RTL module and set `mono: true`; mark generate/parameter-gated blocks `optional: true`. Put design-wide context (block order, clocking, languages) in `subtitle` and caveats that belong to no block (no backpressure, reset polarity) in `notes`, not in a block label.
   - For larger SoCs, consider compact legends, functional `bands`, edge `external` I/O blocks, and explicit `lines`.

7. Validate and iterate:

```bash
python <skill>/validate_spec.py docs/architecture.json
python <skill>/render.py docs/architecture.json docs/architecture.svg
python <skill>/validate.py docs/architecture.svg
```

Fix JSON issues and rerun. To nudge a single wire that routes legally but reads badly, set `from_side` / `to_side` on that edge rather than moving a block (which re-routes every wire on it). Violations fail the run; warnings (`ARROW_CROSSING`, `ARROW_NEAR_BLOCK`, `ISOLATED`) do not - read them, act if the fix is a better layout, and move on if the topology genuinely needs a crossing. Cap geometry fixes at 3 attempts (the first render plus up to three retries); every fix is a change to block placement or to the grid, never to coordinates. Use `references/validation.md` for recipes.

8. Final response: one or two sentences with top module, block count, clock-domain count, validator status, and links to both files.
