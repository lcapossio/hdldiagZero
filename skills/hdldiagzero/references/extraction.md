# HDL extraction patterns

Concrete patterns for finding the top module, walking hierarchy, mapping
blocks to clock domains, and classifying interfaces. Use these with `rg` (or
your search tool of choice) on a real codebase.

## 1. Finding the top module

Try, in order:

1. **Explicit naming** - pick the obvious candidate when present:
   - Verilog: `top.v`, `*_top.v`
   - SystemVerilog: `top.sv`, `*_top.sv`
   - VHDL: `top.vhd`, `*_top.vhd`
   - Vivado block design: a single `*.bd` (or one with `top` in the name)
   - LiteX: `litex_soc.py`, or a `BaseSoC`-derived class in the project.

2. **Build-script anchors**: `Makefile`, `scripts/synth.tcl`, `*.xpr`,
   `vivado_proj/*.tcl`, `targets/*.cfg`. Search for `set top`, `top_module=`,
   `top_entity_name`, `set_property top`.

3. **No-instantiation heuristic**: list all module/entity declarations, then
   eliminate any that appear as instantiations elsewhere. Whatever remains is
   a top candidate.

   ```sh
   rg -n "^\s*module\s+(\w+)" --type=verilog
   rg -n "^\s*entity\s+(\w+)\s+is" --type=vhdl
   ```

If after these checks there are still multiple plausible candidates, ask the
user. If there's an obvious one, just use it without asking.

## 2. Walking hierarchy to depth N

Default depth = 1: the top + its direct children only. Apply the extraction
policy in section 5 at every depth.

### Verilog / SystemVerilog
- Within each module, find instantiations: `<module_name> <inst_name> (...)`.
  Match positional or named-port forms.
  ```sh
  rg -n "^\s*(\w+)\s+(\w+)\s*\(" --type-add 'sv:*.{v,sv,svh}' --type=sv
  ```
  Filter the first capture against the set of declared module names.

  **Caveat - this regex over-matches.** It will also flag `task <name> (`,
  `function <type> <name> (`, gate primitives (`and g1 (`, `nand`, `xor`, ...),
  `for`/`if`/`generate` constructs, and macro calls (`` `<name> (... ``).
  The "filter against declared modules" step kills most false positives,
  but be alert in two cases:
  - macros that *expand* to instantiations (your filter never sees the
    real module) - search `\`define` and the macro body separately;
  - `bind`-statements (`bind <target> <module> <inst> (...)`) - they're
    real instantiations but not at the top of a line.
  If a module's declared-name list looks suspiciously short, double-check
  by reading the build-script file lists.

### VHDL
- Within each `architecture ... of <entity> is ... begin ... end`, find:
  ```vhdl
  inst : entity work.<entity> ...
  inst : <entity> ...
  inst : component <entity> ...
  ```

### Vivado block design (`*.bd`)
- Open the `.bd` file (it's Tcl-flavored JSON-like). Each `bd:cell` element
  is an instantiation. Hierarchy is explicit; no inference needed.

### LiteX (`litex_soc.py`)
- Top is usually a `BaseSoC` subclass. Cores are added with
  `self.submodules.<name> = <ClassName>(...)`. Walk from the top class.

## 3. Mapping blocks to clock domains

For each block, determine its primary clock domain:

1. Look at the block's port list for `clk_*`, `*_clk`, `*_aclk`, `*clock`.
2. Trace each clock signal back to its source - MMCM, PLL, external pin, or
   transceiver-derived (`tx_par_clk`, `rx_par_clk`).
3. Group blocks by their primary clock source.

Only include `freq_mhz` for a domain when the frequency is explicit in the
source, constraints, or build metadata. If it is not found, omit `freq_mhz`
from that domain entry. Do not guess and do not write placeholders like
`? MHz`.

### When to use `domain_b` (CDC block) vs a `cdc` edge

A block becomes a CDC block (`domain` + `domain_b`, rendered with an accent
bar for each domain) **only when CDC is its architectural purpose** - it exists in
the design specifically to bridge two clock domains. Examples:

- Async FIFO instantiated as the boundary between two pipelines.
- A pixel packer that runs partially on a video clock and partially on the
  TX bus clock.
- A clock-crossing arbiter or handshake bridge.

A block that is *primarily* in one domain but happens to contain a single
two-flop status synchronizer is **not** a CDC block. Examples that should
keep their primary domain:

- A control register block in `axi_clk` that re-synchronizes one status bit
  out of a peripheral.
- A DMA on `axi_clk` that has a small `xpm_cdc_single` for a debug signal
  going elsewhere.

For those cases, keep the block on its primary `domain` and draw the
crossing as an explicit `cdc` edge into / out of the block. The diagram
stays honest: large boxes only get two domain bars when the CDC is structural.

**The two rules never both apply to the same crossing.** When the block
carries both domain bars, it *is* the crossing, so its edges revert to whatever
protocol they actually carry - an async stream FIFO drawn as a CDC block has
`axi-stream` edges on both sides, not `cdc` edges. Use a `cdc` edge only for a
crossing that no block on the diagram represents.

**Which domain goes in `domain` vs `domain_b`:** put the upstream / primary
side in `domain` and the side the block crosses *into* in `domain_b`. For an
APB bridge fed from an AXI fabric, `domain` is the AXI clock and `domain_b` is
the APB clock. The choice matters because `cdc_side` names the face occupied
by `domain_b`.

Every wire lands on the face of the clock it carries, so place the blocks on
each clock on that face's side. In the APB example, with `cdc_side` right
(APB bar on the right), the AXI fabric sits to the left of the bridge and the
APB peripherals to its right. If the fabric sits above the
bridge, use `cdc_side` `bottom`: the AXI bar goes on top, toward the fabric,
and the peripherals go below. `validate_spec.py` prints `CDC_ORIENTATION`
when another `cdc_side` should send fewer wires around the block, and
`CDC_WRAP` when even the best `cdc_side` sends a wire around, so a block
has to move. Both are estimates from block positions, so render and run
`validate.py` after following one.

Common domain names you'll see:

| Pattern                          | Typical meaning                          |
|----------------------------------|------------------------------------------|
| `axi_clk`, `s_axi_aclk`          | AXI bus clock (often 100-250 MHz)        |
| `tx_par_clk`, `rx_par_clk`       | GT transceiver parallel clocks           |
| `video_clk`, `pixel_clk`         | Pixel domain                             |
| `ddr_clk`, `mem_clk`             | Memory controller domain                 |
| `freerun_clk`, `ref_clk`         | Reference / startup clock                |

CDC primitive search:
```sh
rg -n "xpm_cdc_|async_fifo|handshake_cdc|xpm_fifo_async" --type=verilog --type=vhdl
```

## 4. Top-level ports become external blocks

The top module's own ports are the chip boundary, and they are part of the
architecture. Group them by physical interface and add one `external: true`
block per group, then connect it to the internal block that drives or
consumes it. Skip this and the blocks at the edge of the design terminate in
nothing - the validator reports each of them as `ISOLATED`, correctly.

Group by connector, not by signal. A DDR4 interface is one block, not
`ddr4_a` + `ddr4_ba` + `ddr4_dq` + `ddr4_dqs_p`:

| Ports on the top module                          | One external block  |
|--------------------------------------------------|---------------------|
| `ddr4_a`, `ddr4_ba`, `ddr4_dq`, `ddr4_ck_p`, ...  | "DDR4 SDRAM"        |
| `mipi_data_p[3:0]`, `mipi_clk_p`                  | "MIPI CSI-2 camera" |
| `uart_tx`, `uart_rx`, `spi_*`, `gpio_io`          | "Board I/O"         |
| `eth_rxd`, `eth_txd`, `eth_mdio`                  | "PHY / RJ45"        |

Rules:

- Give the block a human name ("DDR4 SDRAM"), not the port prefix.
- Put it in the row or column that matches where it physically leaves the
  chip, and set `side` to that canvas edge - `side` must agree with the
  block's `(row, col)` or its port faces off-canvas.
- Use `width` / `label` for what the interface carries ("DDR4 64b",
  "MIPI x4"), not for the port count.
- Clock, reset, and JTAG ports are **not** external blocks by default; they
  follow the hide policy below.

## 5. Extraction policy

The clean architecture default is to hide low-level implementation detail.
These are extraction-time choices, not JSON metadata. If the user asks to show
primitives, processor internals, debug, clocks/resets, or implementation
detail, include that structure at the requested hierarchy depth.

Default hidden categories. The patterns name the *category*, not an
exhaustive glob - hand-written RTL rarely matches a vendor primitive
name, so a `clk_rst_gen` wrapper is a clock primitive here and a RISC-V
`jtag_dm` / `dm_top` is debug. Judge what the module is for, not what it
is called.

- **Vendor / generated trees**: anything under `*.cache/`, `*.gen/`,
  `*.runs/`, `vivado_proj/`, `quartus/db/`, `*.IP_user_files/`, `ip/`,
  `_xil_defaultlib/`. Treat as opaque unless implementation detail was
  explicitly requested.
- **Soft processors**: `microblaze`, `picorv32`, `vexriscv`, `cv32e40p`,
  `ibex`, `neorv32`. Single block, no expansion. No BRAM, no MDM, no debug
  bus unless the user asks for processor hierarchy.
- **Memory primitives**: `RAMB18`, `RAMB36`, `BRAM_*`, `xpm_memory_*`,
  `xilinx_simple_dual_port_*`, `*_fifo_*`, `xpm_fifo_*`. Don't expand;
  mention only if the surrounding logic is incoherent without them, or if the
  user asks for primitive-level structure.
- **JTAG**: `BSCANE2`, `JTAG_*`, `MDM`, `DAP_*`. Drop unless the user asks for
  debug-oriented diagrams.
- **Debug-only IP**: `ila_*`, `vio_*`, `system_ila`, `*_debug_*`. Drop
  unless the user asks for debug-oriented diagrams.
- **Clock primitives**: `MMCME*`, `PLLE*`, `BUFG*`, `clk_wiz*`, and any
  user-written PLL / clock-and-reset generator wrapper. Drop -
  the diagram encodes domain by color, not topology. Include only when
  the user asks for clock/reset topology.
- **Reset primitives**: `proc_sys_reset`, `xpm_cdc_async_rst`. Drop unless
  the user asks for clock/reset topology.

## 6. Classifying each connection

Inspect the port declarations connecting two blocks:

| Signature (typical port subset)                                              | `kind`        |
|------------------------------------------------------------------------------|---------------|
| `awvalid awready awaddr awlen awsize awburst wvalid wready wdata wstrb wlast bvalid bready bresp arvalid arready araddr arlen arsize arburst rvalid rready rdata rresp rlast` | `axi-mm`      |
| Same as `axi-mm` but **without** `awlen / awburst / awsize / arlen / arburst / arsize / wlast / rlast` | `axi-lite`    |
| `tdata tvalid tready` (often `tlast tkeep tstrb tuser tdest tid`)            | `axi-stream`  |
| TileLink or OpenTitan TL-UL channels (`a_valid/a_ready/a_opcode/a_address/a_data`, `d_valid/d_ready/d_opcode/d_data`) | `tilelink`    |
| Anything resynchronized at destination via xpm_cdc / async FIFO / handshake  | `cdc`         |
| Start / flush / enable / select pulses from a controller or FSM to a stage   | `control`     |
| RGMII, SPI, I2C, UART, custom buses, discretes                                | `generic`     |

`axi-mm` is for **full AXI** only. AXI4-Lite is `axi-lite`. Don't conflate.
OpenTitan `TL` / `TL-UL` connections are TileLink and should use `tilelink`,
not `generic`.

## 7. Width extraction

Always read the actual port declaration; don't guess.

- Verilog/SV: `[N:0] portname` -> width = N + 1.
- VHDL: `std_logic_vector(N downto 0)` -> width = N + 1.
- Parametric: if the width is a parameter (`DATA_W`, `AXI_DATA_WIDTH`),
  use the parameter name as a string in the JSON
  (`"width": "DATA_W"`) instead of guessing the value.

For non-numeric buses (RGMII, SPI), set `"width"` to the protocol name as a
string: `"width": "RGMII"`. The validator's BITWIDTH check treats any
non-empty label as satisfied.
