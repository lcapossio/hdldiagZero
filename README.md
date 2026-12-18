# hdldiagZero

An agent skill that turns an HDL / RTL / SoC architecture description into a clean SVG block diagram. Marks each block's clock domain with a colour bar, distinguishes AXI and TileLink variants, gives a clock-crossing block a bar for each of its two domains, omits clock / reset / JTAG / debug clutter by default, and validates the output geometry so lines never pass through blocks.

The skill is packaged as a Claude Code plugin: the runtime files live under [skills/hdldiagzero/](skills/hdldiagzero/) and are described by [.claude-plugin/plugin.json](.claude-plugin/plugin.json) and [.claude-plugin/marketplace.json](.claude-plugin/marketplace.json). Claude Code users install via the marketplace flow; other agent runtimes (Codex, custom) can use [install.py](install.py) for a direct copy.

## Index

- [Usage](#usage)
- [Sample Output](#sample-output)
- [Features](#features)
- [Files](#files)
- [Install](#install)
- [Testing](#testing)
- [Author](#author)
- [License](#license)

## Usage

Once installed, ask the agent something like *"draw the top-level RTL"* in any HDL project and the skill activates. By default it uses the `auto` theme (follows the viewer's light/dark setting) and depth 1 (top + direct children); ask for "dark mode" or "two levels deep" to override. The agent extracts the architecture, writes a JSON spec next to the SVG, validates the spec, runs the renderer, and validates the SVG geometry.

You can also drive the toolchain manually:

```
python validate_spec.py spec.json
python render.py --theme dark spec.json out.svg
python validate.py out.svg
```

Each validator exits 0 on PASS, 1 when validation reports violations, and 2 for usage / parse errors. The spec validator may print non-fatal authoring hints (such as unused legend domains or a CDC block whose two domain bars face the wrong neighbours) while still exiting 0. The SVG validator prints the exact violation count in stdout; one bad route may trigger multiple reports. Each violation prints with coordinates so the agent (or a human) can adjust the JSON.

## Sample Output

### Hierarchy depth 1 - top + direct children

Generated from [test_spec.json](test_spec.json):

Light mode:

<a href="sample_output.svg">
  <img src="sample_output.svg" alt="Sample hdldiagZero SVG output">
</a>

Dark mode:

<a href="sample_output_dark.svg">
  <img src="sample_output_dark.svg" alt="Sample hdldiagZero dark-mode SVG output">
</a>

### Full SoC top-level

Generated from [test_spec_soc.json](test_spec_soc.json) - application SoC with a CPU complex, CPU-local L2 cache, CPU-to-AXI bridge, AXI interconnect, on-chip SRAM, DMA, DDR controller, off-chip DDR4, APB bridge, and an APB peripherals subsystem across four clock domains (cpu / axi / ddr / apb):

Light mode:

<a href="sample_soc.svg">
  <img src="sample_soc.svg" alt="Full SoC top-level diagram">
</a>

Dark mode:

<a href="sample_soc_dark.svg">
  <img src="sample_soc_dark.svg" alt="Full SoC top-level dark-mode diagram">
</a>

### OpenTitan Earl Grey sample

Generated from [test_spec_opentitan.json](test_spec_opentitan.json) - an overview-style sample of the OpenTitan Earl Grey SoC with Ibex, TL-UL fabric, memory controllers, secure services, peripheral fabric, interrupts, and always-on control paths:

Light mode:

<a href="sample_opentitan.svg">
  <img src="sample_opentitan.svg" alt="OpenTitan Earl Grey sample diagram">
</a>

Dark mode:

<a href="sample_opentitan_dark.svg">
  <img src="sample_opentitan_dark.svg" alt="OpenTitan Earl Grey sample dark-mode diagram">
</a>

### OpenTitan Earl Grey depth 2

Generated from [test_spec_opentitan_depth2.json](test_spec_opentitan_depth2.json) - the same SoC expanded into grouped Ibex core internals, secure-services, and peripheral-subsystem blocks:

Light mode:

<a href="sample_opentitan_depth2.svg">
  <img src="sample_opentitan_depth2.svg" alt="OpenTitan Earl Grey depth-2 sample diagram">
</a>

Dark mode:

<a href="sample_opentitan_depth2_dark.svg">
  <img src="sample_opentitan_depth2_dark.svg" alt="OpenTitan Earl Grey depth-2 dark-mode diagram">
</a>

### Clock-domain lanes

Generated from [test_spec_lanes.json](test_spec_lanes.json) - an RHS-style acquisition pipeline where each clock domain gets its own tinted lane spanning the canvas:

Light mode:

<a href="sample_lanes.svg">
  <img src="sample_lanes.svg" alt="Sample hdldiagZero lane-style SVG output">
</a>

Dark mode:

<a href="sample_lanes_dark.svg">
  <img src="sample_lanes_dark.svg" alt="Sample hdldiagZero lane-style dark-mode SVG output">
</a>

### Hierarchy depth 2 - children + grandchildren

Generated from [test_spec_depth2.json](test_spec_depth2.json) - a GbE MAC where the TX/RX paths are expanded into their internal descriptor -> FIFO/CDC -> MAC pipelines:

Light mode:

<a href="sample_depth2.svg">
  <img src="sample_depth2.svg" alt="Sample hdldiagZero depth-2 SVG output">
</a>

Dark mode:

<a href="sample_depth2_dark.svg">
  <img src="sample_depth2_dark.svg" alt="Sample hdldiagZero depth-2 dark-mode SVG output">
</a>

## Features

- **JSON-spec-driven render**: the agent extracts a small architecture spec; the renderer (`render.py`) produces the SVG. The renderer owns geometry - the agent doesn't pick coordinates.
- **Clock domains in one colour channel**. Blocks are neutral cards with a colour bar inside one edge for their clock domain; colour means nothing else, so the domains stand out. The bar takes the domain's `color` in both themes, with only its lightness moved just far enough to reach 4.5:1 contrast against the card, so any palette reads, Material yellow and pale tints included. CDC blocks (`domain_b: ...`) get a bar per domain: `domain_b` on the `cdc_side` face (`left`, `right`, `top` or `bottom`) you set, `domain` on the face opposite; `validate_spec.py` suggests the side that faces each clock's neighbours. Each wire lands on the face of the clock it carries, so a wire from the AXI fabric enters an AXI-to-APB bridge on its AXI face. An explicit `from_side` / `to_side` overrides that; `cdc` edges, hand-drawn (`route.points`) and `direct` wires, and a wire that finds no path from its clock face but does from its old side (the renderer warns) follow geometry instead.
- **External / off-chip blocks** (`external: true`) are cards with a dashed edge; a clocked one keeps its domain bar.
- **Edge-side external blocks** with optional `side` hints (`left`, `right`, `top`, `bottom`) so I/O blocks can sit on canvas edges and expose inward-facing ports.
- **Per-block sizing** with optional `w` / `h` overrides for compact leaves or larger hub blocks, while `grid.cell_w` / `grid.cell_h` remain the diagram-wide defaults.
- **Quarter-step placement** with `row` / `col` values like `1.25` or `2.5` for pulling related blocks closer together without compressing the whole diagram.
- **Compact multi-line block labels** with `lines: [...]` for dense SoC diagrams where `label` + `sublabel` is too rigid.
- **Functional background bands** (`bands`) and clock-domain lanes (`lanes`) for broad visual grouping, plus `legend: false` / `legend: compact` when large diagrams should spend the canvas on architecture instead of keys.
- **Explicit extraction guidance** so clean architecture defaults can be overridden for implementation-detail diagrams without adding inert renderer metadata.
- **Function colouring** (`roles` + per-block `role`) for single-clock designs, where colouring by the one clock domain would carry no information; the legend lists them under *Functions*.
- **Edge styles per kind**, in neutral ink so they never compete with the domain colours: buses are heavy and told apart by the head: `axi-mm` and `tilelink` filled (TileLink labelled `TL`), `axi-lite` an open triangle, `axi-stream` an open chevron; `cdc` is dashed, `control` (controller-to-stage sequencing) dotted, and `generic` thin. A connection-styles legend sits below the clock-domain legend.
- **Obstacle-aware orthogonal routing**: an A* search over the free channels between blocks. Wires go *around* blocks rather than through them, keep clear of each other, and pay for corners and crossings, so specs never need hand-written waypoints - none of the sample specs in this repo has one.
- **Geometry-ordered ports**: connections leave a block side in the order the connected blocks sit, so a fan-out doesn't cross itself on the way out.
- **Port-side hints** (`from_side` / `to_side` on an edge) name the face a wire leaves or enters when the router's choice is legal but reads badly. They name a face, never a coordinate - the router still finds the path, and a hint on one end leaves the other to geometry.
- **WCAG AA contrast**: in both themes every text, domain bar, legend swatch and region header clears 4.5:1, and wires and block edges 3:1. Region headers, wire labels and group labels are held to 4.5:1 against every blend of lane and band tints under them; `validate_spec.py` allows at most 3 tints to stack, which keeps that always possible. This holds for diagrams `validate.py` passes; it reports text that overlaps other text, runs off the canvas, or sits under a block or the legend card. A wire running across a region header or group label is not reported yet. A domain colour keeps its hue; only its lightness moves until it passes. Region and legend-card outlines are deliberately faint and are not held to 3:1. `tests.py` measures text, bars, swatches and headers on rendered output.
- **Light, dark and auto themes** (`theme` in the JSON or `--theme` on the CLI). Dark mode uses a near-black canvas with slightly lighter cards and light ink. `auto` is one SVG that follows the viewer's `prefers-color-scheme` - the right choice for a README, which GitHub shows in both themes.
- **Edge bitwidth labels** at the bend midpoint, with a subtle pill mask so the line doesn't pierce the text.
- **Optional blocks and module names**: `optional: true` draws a dotted border for generate/parameter-gated blocks (with a legend row); `mono: true` sets the module name in monospace. In a multi-line block the first line is the name and the rest are set lighter.
- **Subtitle and notes**: a `subtitle` line under the title and `notes` footnotes under the drawing, for design-wide context and caveats.
- **Fan-out nets** (`net` on edges): one controller driving several stages draws as a shared trunk from a single port with junction dots at each branch, not as parallel wires; the router finds the branch points.
- **Bidirectional edges** (`dir: "both"`) and repeated connections between the same pair of blocks, for request/response bus pairs.
- **Spec validator** (`validate_spec.py`, also run automatically by `render.py`) predicts the rendered geometry from the JSON: it rejects blocks that would overlap on the canvas, labels that would not fit inside their block, and labels that would run into the block's own domain bars, on top of the structural checks.
- **Geometry validator** (`validate.py`) catches line-through-block crossings, exact arrow-route overlaps, parallel-arrow collisions, unnecessary route loops, floating endpoints, stub arrows (shaft shorter than arrowhead), tangential block entry/exit, wires that cross or double back over themselves, labels overlapping foreign blocks, arrows piercing other arrows' labels, multiple endpoints meeting at the same block port, missing edge labels, and clipped content. It also reports non-fatal warnings for wires that cross each other, wires passing within 6px of a block they do not connect to, and blocks nothing connects to.

## Files

### Plugin runtime (installed into the agent's skill directory)

All runtime files live under [`skills/hdldiagzero/`](skills/hdldiagzero/) - the plugin shape Claude Code expects. `install.py` mirrors this directory into the destination, so a manual install ends up with the same files in the same relative layout.

| File | Purpose |
| --- | --- |
| [skills/hdldiagzero/SKILL.md](skills/hdldiagzero/SKILL.md) | Skill definition consumed by the agent runtime (description, workflow). |
| [skills/hdldiagzero/LICENSE](skills/hdldiagzero/LICENSE) | MIT license bundled with the runtime. |
| [skills/hdldiagzero/agents/openai.yaml](skills/hdldiagzero/agents/openai.yaml) | Marketplace/UI metadata for skill lists and default prompts. |
| [skills/hdldiagzero/assets/hdldiagzero-small.svg](skills/hdldiagzero/assets/hdldiagzero-small.svg) | Small icon used by marketplace/UI metadata. |
| [skills/hdldiagzero/render.py](skills/hdldiagzero/render.py) | JSON -> SVG renderer. Validates the spec before rendering. |
| [skills/hdldiagzero/routing.py](skills/hdldiagzero/routing.py) | Obstacle-aware orthogonal wire router (A* over the free channels between blocks). |
| [skills/hdldiagzero/gridmodel.py](skills/hdldiagzero/gridmodel.py) | Cell arithmetic and block label rows, shared by the renderer and the spec validator. |
| [skills/hdldiagzero/geometry.py](skills/hdldiagzero/geometry.py) | Text metrics and orthogonal-geometry predicates, shared by all three scripts. |
| [skills/hdldiagzero/validate.py](skills/hdldiagzero/validate.py) | SVG geometry validator (exit code 0/1/2; stdout carries the violation count). |
| [skills/hdldiagzero/validate_spec.py](skills/hdldiagzero/validate_spec.py) | JSON spec validator - run before the renderer to catch structural errors. |
| [skills/hdldiagzero/references/schema.md](skills/hdldiagzero/references/schema.md) | Full JSON schema, loaded on demand. |
| [skills/hdldiagzero/references/extraction.md](skills/hdldiagzero/references/extraction.md) | HDL extraction patterns: top discovery, hierarchy walking, exclusions, AXI classification. |
| [skills/hdldiagzero/references/validation.md](skills/hdldiagzero/references/validation.md) | Fix recipes for each validator violation. |

### Plugin / marketplace metadata

| File | Purpose |
| --- | --- |
| [.claude-plugin/plugin.json](.claude-plugin/plugin.json) | Plugin manifest (name, version, author, license, repository). Claude Code reads this when installing. |
| [.claude-plugin/marketplace.json](.claude-plugin/marketplace.json) | Marketplace manifest. Lets the same repo also serve as a one-plugin marketplace; users add it with `/plugin marketplace add lcapossio/hdldiagZero`. |

### Repo-only (not in the plugin runtime)

| File | Purpose |
| --- | --- |
| [install.py](install.py) | Direct (non-marketplace) install path: copies `skills/hdldiagzero/` into a destination dir. Claude defaults; override with `--dst` for Codex / custom runtimes. |
| [tests.py](tests.py) | Self-tests: validators, renderer light + dark, install dry-run. |
| [CHANGELOG.md](CHANGELOG.md) | Release notes for published plugin versions. |
| [test_spec.json](test_spec.json) | Clean renderer smoke-test spec (hierarchy depth 1 - top + direct children). |
| [test_spec_depth2.json](test_spec_depth2.json) | Depth-2 sample spec (GbE MAC with TX/RX pipelines expanded). |
| [test_spec_lanes.json](test_spec_lanes.json) | Clock-domain lanes sample (RHS-style acquisition pipeline). |
| [test_spec_soc.json](test_spec_soc.json) | Full SoC top-level sample (CPU + IC + DMA + DDR + APB peripherals). |
| [test_spec_opentitan.json](test_spec_opentitan.json) | OpenTitan Earl Grey overview sample. |
| [test_spec_opentitan_depth2.json](test_spec_opentitan_depth2.json) | OpenTitan Earl Grey depth-2 grouped sample with Ibex internals. |
| [sample_output.svg](sample_output.svg) / [sample_output_dark.svg](sample_output_dark.svg) | Tracked light/dark renderer output from `test_spec.json`. |
| [sample_depth2.svg](sample_depth2.svg) / [sample_depth2_dark.svg](sample_depth2_dark.svg) | Tracked light/dark renderer output from `test_spec_depth2.json`. |
| [sample_lanes.svg](sample_lanes.svg) / [sample_lanes_dark.svg](sample_lanes_dark.svg) | Tracked light/dark renderer output from `test_spec_lanes.json`. |
| [sample_soc.svg](sample_soc.svg) / [sample_soc_dark.svg](sample_soc_dark.svg) | Tracked light/dark renderer output from `test_spec_soc.json`. |
| [sample_opentitan.svg](sample_opentitan.svg) / [sample_opentitan_dark.svg](sample_opentitan_dark.svg) | Tracked light/dark renderer output from `test_spec_opentitan.json`. |
| [sample_opentitan_depth2.svg](sample_opentitan_depth2.svg) / [sample_opentitan_depth2_dark.svg](sample_opentitan_depth2_dark.svg) | Tracked light/dark renderer output from `test_spec_opentitan_depth2.json`. |
| [not_sample_broken_validator_fixture.svg](not_sample_broken_validator_fixture.svg) | Intentionally broken validator regression fixture. It is supposed to fail with exactly 20 violation reports; it is not sample output. |
| [pyproject.toml](pyproject.toml) | Ruff lint config. |
| [.github/workflows/ci.yml](.github/workflows/ci.yml) | GitHub Actions: ruff + `python tests.py` on Linux / macOS / Windows x Python 3.10, 3.12. |
| [LICENSE](LICENSE), [README.md](README.md) | Repo-root license and docs (the plugin runtime carries its own copy of LICENSE under `skills/hdldiagzero/`). |

## Install

### Claude Code (recommended)

```
/plugin marketplace add lcapossio/hdldiagZero
/plugin install hdldiagzero@hdldiag-marketplace
```

Claude Code clones the repo, reads [.claude-plugin/marketplace.json](.claude-plugin/marketplace.json), and mounts [skills/hdldiagzero/](skills/hdldiagzero/) as the active skill. Restart Claude Code afterward.

The marketplace entry is pinned to the published tag in [.claude-plugin/marketplace.json](.claude-plugin/marketplace.json). To pick up a newer published tag after upgrading the marketplace entry, run:

```
/plugin marketplace update hdldiag-marketplace
/plugin install hdldiagzero@hdldiag-marketplace
```

### Other runtimes (Codex, custom)

Requires Python 3.10+. From the repo root:

```
python install.py                                # Claude Code direct copy: ~/.claude/skills/hdldiagzero
python install.py --runtime codex                # Codex default: ~/.codex/skills/hdldiagzero
python install.py --dst /opt/agent-skills/hdldiagzero
```

Copies the contents of [skills/hdldiagzero/](skills/hdldiagzero/) into the destination directory. Restart your runtime.

## Testing

```
python tests.py
```

Runs the same checks as CI:

1. **Validator regression** - runs `validate.py` on the intentionally broken `not_sample_broken_validator_fixture.svg` and asserts exactly 20 violation reports.
2. **Spec validator** - confirms `validate_spec.py` accepts a known-good spec and rejects one with an unknown block id in an edge.
3. **Renderer light + dark** - renders `test_spec.json` in both themes; each output passes geometry validation.
4. **Sample snapshots** - re-renders every tracked `sample_*.svg` from its spec (light + dark) and diffs it against the committed file, so a rendering change that still passes geometry validation cannot land silently. The compare is newline-normalized, so it is OS-agnostic. After an intentional rendering change, refresh the tracked samples with `python tests.py --update-samples` and commit the result.
5. **Install dry-run** - copies the runtime files into a throwaway dir, asserts every runtime file is present, and asserts repo-only files (README, tests, fixtures) were *not* copied.

Test conditions: pure Python stdlib, no external tools, runs in roughly 15 s on any modern machine. Verified on the OS / Python matrix in [.github/workflows/ci.yml](.github/workflows/ci.yml) (Linux / macOS / Windows x Python 3.10 / 3.12).

If your system temp dir isn't writable (locked-down corporate Windows, sandboxed runner, etc.), tests fall back to `<repo>/tmp/` (gitignored). Override the location with the env var `HDLDIAG_TEST_TMP=/path/of/your/choice`.

## Author

Leonardo Capossio - [bard0 design](https://www.bard0.com) - hello@bard0.com

## License

[MIT](LICENSE).
