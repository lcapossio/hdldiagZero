"""
Self-tests for the hdldiagZero skill. Runs in CI and locally.

Test conditions: each test runs `python` (the same interpreter that invoked
this script) against `render.py` / `validate.py` / `install.py` from this
directory; no external tools or network. Designed to take well under 10s on
any modern machine.

Author: Leonardo Capossio - bard0 design - hello@bard0.com
Year:   2026
"""

import colorsys
import itertools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILL_DIR = ROOT / "skills" / "hdldiagzero"
RENDER = str(SKILL_DIR / "render.py")
VALIDATE = str(SKILL_DIR / "validate.py")
VALIDATE_SPEC = str(SKILL_DIR / "validate_spec.py")
PY = sys.executable

# (spec, light sample, dark sample or None). The tracked SVGs in the repo root are
# snapshots of these renders; test_sample_snapshots re-renders each spec and
# diffs it against the committed file, so a rendering regression that still
# passes geometry validation cannot ship silently. Refresh the tracked files
# after an intentional rendering change with:  python tests.py --update-samples
SAMPLE_SNAPSHOTS = [
    ("test_spec.json",                  "sample_output.svg",           "sample_output_dark.svg"),
    ("test_spec_depth2.json",           "sample_depth2.svg",           "sample_depth2_dark.svg"),
    ("test_spec_lanes.json",            "sample_lanes.svg",            "sample_lanes_dark.svg"),
    ("test_spec_soc.json",              "sample_soc.svg",              "sample_soc_dark.svg"),
    ("test_spec_opentitan.json",        "sample_opentitan.svg",        "sample_opentitan_dark.svg"),
    ("test_spec_opentitan_depth2.json", "sample_opentitan_depth2.svg", "sample_opentitan_depth2_dark.svg"),
    # theme "auto": one SVG carries both themes, so there is no dark twin.
    ("test_spec_mjpeg.json",            "sample_mjpeg.svg",            None),
]


@contextmanager
def _tmpdir():
    """Make a temp directory we can actually write to.

    System temp is sometimes locked down (corporate Windows, sandboxed
    runners). Honor HDLDIAG_TEST_TMP first, then try normal system temp and
    repo-local fallbacks. Each candidate is probed by creating a child temp
    dir and writing inside it before tests are allowed to use it."""
    candidates = []
    if os.environ.get("HDLDIAG_TEST_TMP"):
        candidates.append(Path(os.environ["HDLDIAG_TEST_TMP"]))
    candidates.extend(
        [
            Path(tempfile.gettempdir()),
            ROOT / "tmp",
            ROOT / ".test_tmp",
        ]
    )

    errors = []
    seen = set()
    for base in candidates:
        try:
            base = base.resolve()
        except OSError:
            base = base.absolute()
        if base in seen:
            continue
        seen.add(base)
        try:
            base.mkdir(parents=True, exist_ok=True)
            tmp = base / f"hdldiag-{uuid.uuid4().hex}"
            tmp.mkdir()
            probe = tmp / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            errors.append(f"{base}: {exc}")
            continue
        try:
            yield str(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return

    raise RuntimeError("no writable temp directory found:\n  " + "\n  ".join(errors))

# The bundled fixture deliberately exercises every validator rule. We assert a
# minimum count per violation code rather than a single magic total: that way a
# validator regression that stops emitting a category still fails CI, while a
# newly added check (which only raises the total) doesn't force a fixture edit.
# The floor total is the sum of these minimums.
EXPECTED_FIXTURE_CODES = {
    "CROSSING": 1,
    "SPACING": 1,
    "STUB": 1,
    "TEXT_ARROW": 1,
    "TEXT_BLOCK": 1,
    "TEXT_TEXT": 1,
    "PORT": 2,
    "BITWIDTH": 1,
    "DIAGONAL": 1,
    "ENDPOINT": 6,
    "PERPENDICULAR": 3,
    "LOOP": 1,
}
EXPECTED_FIXTURE_MIN_TOTAL = sum(EXPECTED_FIXTURE_CODES.values())

FAILURES: list[str] = []


def run(cmd: list[str], expect_rc: int = 0, label: str = "") -> subprocess.CompletedProcess:
    label = label or " ".join(cmd)
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, check=False)
    if proc.returncode != expect_rc:
        FAILURES.append(
            f"[{label}] expected rc={expect_rc} got {proc.returncode}\n"
            f"  stdout: {proc.stdout.strip()}\n"
            f"  stderr: {proc.stderr.strip()}"
        )
    return proc


def test_validator_fixture() -> None:
    proc = run(
        [PY, VALIDATE, "not_sample_broken_validator_fixture.svg"],
        expect_rc=1,
        label="validator-fixture",
    )
    match = re.search(r", (\d+) violations", proc.stdout)
    if not match:
        FAILURES.append("[validator-fixture] missing violation count in output")
        return
    total = int(match.group(1))
    # Per-code coverage: count each rule's reports in the structured output.
    counts: dict[str, int] = {}
    for code in re.findall(r"^\s*\d+\.\s+([A-Z_]+):", proc.stdout, flags=re.MULTILINE):
        counts[code] = counts.get(code, 0) + 1
    for code, minimum in EXPECTED_FIXTURE_CODES.items():
        if counts.get(code, 0) < minimum:
            FAILURES.append(
                f"[validator-fixture] expected >= {minimum} {code} violation(s), "
                f"got {counts.get(code, 0)}\n  stdout: {proc.stdout.strip()}"
            )
    if total < EXPECTED_FIXTURE_MIN_TOTAL:
        FAILURES.append(
            f"[validator-fixture] expected >= {EXPECTED_FIXTURE_MIN_TOTAL} "
            f"violations got {total}\n  stdout: {proc.stdout.strip()}"
        )


def test_spec_validator_passes_on_test_spec() -> None:
    run([PY, VALIDATE_SPEC, "test_spec.json"], label="spec-validator-pass")


def test_spec_validator_catches_bad_spec() -> None:
    """A spec with an unknown block id in an edge must fail validation."""
    with _tmpdir() as tmp:
        bad = Path(tmp) / "bad.json"
        bad.write_text(
            '{\n'
            '  "domains": {"d": {"freq_mhz": 100, "color": "#42A5F5"}},\n'
            '  "blocks": [{"id": "a", "domain": "d", "row": 0, "col": 0}],\n'
            '  "edges":  [{"from": "a", "to": "ghost", "kind": "generic"}]\n'
            '}\n',
            encoding="utf-8",
        )
        run([PY, VALIDATE_SPEC, str(bad)], expect_rc=1, label="spec-validator-fail")


_BASE_SPEC = {
    "domains": {"d": {"freq_mhz": 100, "color": "#42A5F5"}},
    "blocks": [{"id": "a", "domain": "d", "row": 0, "col": 0}],
    "edges": [],
}


def _spec_with(**override_block_fields):
    """Return a deep-copy of the base spec with one block field overridden."""
    import copy
    s = copy.deepcopy(_BASE_SPEC)
    s["blocks"][0].update(override_block_fields)
    return s


def _write_and_check(tmp: Path, name: str, spec_obj, expect_rc: int, label: str) -> None:
    p = tmp / name
    p.write_text(json.dumps(spec_obj), encoding="utf-8")
    run([PY, VALIDATE_SPEC, str(p)], expect_rc=expect_rc, label=label)


def _localname(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _assert_rendered_spec_content(svg_path: Path, spec_path: str, label: str) -> None:
    spec = json.loads((ROOT / spec_path).read_text(encoding="utf-8"))
    root = ET.parse(svg_path).getroot()
    rect_ids = {
        elem.get("id")
        for elem in root.iter()
        if _localname(elem.tag) == "rect"
    }
    path_ids = {
        elem.get("id")
        for elem in root.iter()
        if _localname(elem.tag) == "path"
    }
    missing_blocks = [b["id"] for b in spec["blocks"] if b["id"] not in rect_ids]
    missing_edges = [
        f'edge_{e["from"]}_to_{e["to"]}'
        for e in spec["edges"]
        if f'edge_{e["from"]}_to_{e["to"]}' not in path_ids
    ]
    if missing_blocks:
        FAILURES.append(f"[{label}] missing rendered block ids: {missing_blocks}")
    if missing_edges:
        FAILURES.append(f"[{label}] missing rendered edge ids: {missing_edges}")


def test_spec_validator_strict_types() -> None:
    """Strict-type checks: bool != int, string != bool, etc."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        # external=string must be rejected
        bad = _spec_with(external="false")
        _write_and_check(tmp, "ext_str.json", bad, 1, "spec-strict-external-str")
        # row=true must be rejected (bool subclasses int but isn't a coordinate)
        bad = _spec_with(row=True)
        _write_and_check(tmp, "row_bool.json", bad, 1, "spec-strict-row-bool")
        # row/col support quarter-step placement, but not arbitrary fractions
        good = _spec_with(row=0.25, col=1.5)
        _write_and_check(tmp, "quarter_step.json", good, 0, "spec-strict-quarter-step")
        bad = _spec_with(col=0.3)
        _write_and_check(tmp, "bad_step.json", bad, 1, "spec-strict-bad-step")
        # bad color
        bad = {
            "domains": {"d": {"color": "not-a-color"}},
            "blocks": [{"id": "a", "domain": "d", "row": 0, "col": 0}],
            "edges": [],
        }
        _write_and_check(tmp, "bad_color.json", bad, 1, "spec-strict-color")
        # unknown field in block
        bad = _spec_with(unknown_field=42)
        _write_and_check(tmp, "unknown_block.json", bad, 1, "spec-strict-unknown-block-field")
        # width as list (neither int nor string)
        bad = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "domain": "d", "row": 0, "col": 1},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "generic", "width": [1, 2]}],
        }
        _write_and_check(tmp, "bad_width.json", bad, 1, "spec-strict-width-list")
        bad = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "domain": "d", "row": 0, "col": 1},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "generic", "width": "eviltext ); //"}],
        }
        _write_and_check(tmp, "bad_width_str.json", bad, 1, "spec-strict-width-string")
        # Two edges between the same pair are legal: a request bus and its
        # response bus are two wires. The renderer suffixes the second SVG id.
        ok = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "domain": "d", "row": 0, "col": 1},
            ],
            "edges": [
                {"from": "a", "to": "b", "kind": "generic", "width": "bus"},
                {"from": "a", "to": "b", "kind": "generic", "width": "irq"},
            ],
        }
        _write_and_check(tmp, "duplicate_edge.json", ok, 0, "spec-strict-duplicate-edge")
        # 3-digit color is no longer accepted (schema documents #RRGGBB only)
        bad = {
            "domains": {"d": {"color": "#abc"}},
            "blocks": [{"id": "a", "domain": "d", "row": 0, "col": 0}],
            "edges": [],
        }
        _write_and_check(tmp, "short_color.json", bad, 1, "spec-strict-color-3digit")
        # 8-digit (RRGGBBAA) is no longer accepted
        bad = {
            "domains": {"d": {"color": "#42A5F5FF"}},
            "blocks": [{"id": "a", "domain": "d", "row": 0, "col": 0}],
            "edges": [],
        }
        _write_and_check(tmp, "long_color.json", bad, 1, "spec-strict-color-8digit")
        # grid: float values rejected
        bad = {
            "grid": {"cell_w": 220.5, "cell_h": 90, "gutter_x": 90, "gutter_y": 70, "margin": 36},
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [{"id": "a", "domain": "d", "row": 0, "col": 0}],
            "edges": [],
        }
        _write_and_check(tmp, "grid_float.json", bad, 1, "spec-strict-grid-float")
        # external blocks may retain a domain fill; domain_b remains invalid.
        good = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [{"id": "a", "external": True, "domain": "d", "row": 0, "col": 0}],
            "edges": [],
        }
        _write_and_check(tmp, "ext_domain.json", good, 0, "spec-external-domain")
        bad = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "external": True, "domain": "missing", "row": 0, "col": 0}
            ],
            "edges": [],
        }
        _write_and_check(
            tmp, "ext_unknown_domain.json", bad, 1, "spec-external-unknown-domain"
        )
        # external block with domain_b set: rejected
        bad = {
            "domains": {"d": {"color": "#42A5F5"}, "e": {"color": "#FFA726"}},
            "blocks": [{"id": "a", "external": True, "domain_b": "e", "row": 0, "col": 0}],
            "edges": [],
        }
        _write_and_check(tmp, "ext_domain_b.json", bad, 1, "spec-strict-external-domain-b")
        bad = _spec_with(side="left")
        _write_and_check(tmp, "internal_side.json", bad, 1, "spec-strict-internal-side")
        bad = _spec_with(cdc_side="top")
        _write_and_check(tmp, "cdc_side_without_cdc.json", bad, 1, "spec-cdc-side-no-domain-b")
        bad = {
            "domains": {"d": {"color": "#42A5F5"}, "e": {"color": "#FFA726"}},
            "blocks": [
                {
                    "id": "a",
                    "domain": "d",
                    "domain_b": "e",
                    "cdc_side": "diagonal",
                    "row": 0,
                    "col": 0,
                }
            ],
            "edges": [],
        }
        _write_and_check(tmp, "bad_cdc_side.json", bad, 1, "spec-cdc-side-invalid")


def test_spec_validator_authoring_hints() -> None:
    """Lint warnings are actionable but do not turn a valid spec into a failure."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        unused = {
            "domains": {
                "used": {"color": "#42A5F5"},
                "orphan": {"color": "#FFA726"},
            },
            "blocks": [{"id": "a", "domain": "used", "row": 0, "col": 0}],
            "edges": [],
        }
        path = tmp / "unused.json"
        path.write_text(json.dumps(unused), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], label="spec-hint-unused-domain")
        if 'LEGEND_UNUSED: domain "orphan"' not in proc.stdout:
            FAILURES.append(
                "[spec-hint-unused-domain] expected LEGEND_UNUSED hint, got: "
                f"{proc.stdout.strip()!r}"
            )

        # A domain-colored external block paints that domain and is not orphaned.
        external = {
            "domains": {"mii": {"color": "#FFA726"}},
            "blocks": [
                {
                    "id": "phy",
                    "external": True,
                    "domain": "mii",
                    "row": 0,
                    "col": 0,
                }
            ],
            "edges": [],
        }
        path = tmp / "external_used.json"
        path.write_text(json.dumps(external), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], label="spec-hint-external-used")
        if "LEGEND_UNUSED" in proc.stdout:
            FAILURES.append(
                "[spec-hint-external-used] external domain should count as rendered, got: "
                f"{proc.stdout.strip()!r}"
            )

        reversed_cdc = {
            "domains": {
                "ddr_ui": {"color": "#66BB6A"},
                "eth_mii": {"color": "#FFA726"},
            },
            "blocks": [
                {"id": "eth_phy", "domain": "eth_mii", "row": 0, "col": 0},
                {
                    "id": "emaczero",
                    "domain": "ddr_ui",
                    "domain_b": "eth_mii",
                    "row": 0,
                    "col": 1,
                },
                {"id": "axi_dma", "domain": "ddr_ui", "row": 0, "col": 2},
            ],
            "edges": [
                {"from": "eth_phy", "to": "emaczero"},
                {"from": "emaczero", "to": "axi_dma"},
            ],
        }
        path = tmp / "reversed_cdc.json"
        path.write_text(json.dumps(reversed_cdc), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], label="spec-hint-cdc-orientation")
        if (
            proc.stdout.count("CDC_ORIENTATION") != 1
            or "Set 'cdc_side' to \"left\"" not in proc.stdout
        ):
            FAILURES.append(
                "[spec-hint-cdc-orientation] expected a cdc_side=left hint, got: "
                f"{proc.stdout.strip()!r}"
            )

        corrected = json.loads(json.dumps(reversed_cdc))
        corrected["blocks"][1]["domain"] = "eth_mii"
        corrected["blocks"][1]["domain_b"] = "ddr_ui"
        path = tmp / "corrected_cdc.json"
        path.write_text(json.dumps(corrected), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], label="spec-hint-cdc-corrected")
        if "CDC_ORIENTATION" in proc.stdout:
            FAILURES.append(
                "[spec-hint-cdc-corrected] did not expect orientation hint, got: "
                f"{proc.stdout.strip()!r}"
            )

        vertical_cdc = {
            "domains": {
                "source": {"color": "#66BB6A"},
                "sink": {"color": "#FFA726"},
            },
            "blocks": [
                {"id": "producer", "domain": "source", "row": 0, "col": 0},
                {
                    "id": "vertical_cdc",
                    "domain": "source",
                    "domain_b": "sink",
                    "cdc_side": "top",
                    "row": 1,
                    "col": 0,
                },
                {"id": "consumer", "domain": "sink", "row": 2, "col": 0},
            ],
            "edges": [
                {"from": "producer", "to": "vertical_cdc"},
                {"from": "vertical_cdc", "to": "consumer"},
            ],
        }
        path = tmp / "vertical_cdc_wrong.json"
        path.write_text(json.dumps(vertical_cdc), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], label="spec-hint-cdc-vertical")
        if "Set 'cdc_side' to \"bottom\"" not in proc.stdout:
            FAILURES.append(
                "[spec-hint-cdc-vertical] expected a cdc_side=bottom hint, got: "
                f"{proc.stdout.strip()!r}"
            )

        vertical_cdc["blocks"][1]["cdc_side"] = "bottom"
        path = tmp / "vertical_cdc_correct.json"
        path.write_text(json.dumps(vertical_cdc), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], label="spec-hint-cdc-vertical-correct")
        if "CDC_ORIENTATION" in proc.stdout:
            FAILURES.append(
                "[spec-hint-cdc-vertical-correct] did not expect orientation hint, got: "
                f"{proc.stdout.strip()!r}"
            )

        # CDC-to-CDC comparisons use the color painted on the facing neighbor
        # half. Both blocks expose sink on their touching faces here.
        adjacent_cdcs = {
            "domains": {
                "source": {"color": "#66BB6A"},
                "sink": {"color": "#FFA726"},
            },
            "blocks": [
                {
                    "id": "first",
                    "domain": "source",
                    "domain_b": "sink",
                    "cdc_side": "right",
                    "row": 0,
                    "col": 0,
                },
                {
                    "id": "second",
                    "domain": "source",
                    "domain_b": "sink",
                    "cdc_side": "left",
                    "row": 0,
                    "col": 1,
                },
            ],
            "edges": [{"from": "first", "to": "second"}],
        }
        path = tmp / "adjacent_cdcs.json"
        path.write_text(json.dumps(adjacent_cdcs), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], label="spec-hint-adjacent-cdcs")
        if "CDC_ORIENTATION" in proc.stdout:
            FAILURES.append(
                "[spec-hint-adjacent-cdcs] matching facing halves should not warn, got: "
                f"{proc.stdout.strip()!r}"
            )


def test_spec_validator_chain_wrap_hint() -> None:
    """A row-major pipeline wrap is flagged; the U-turn layout is not."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        names = ["s0", "s1", "s2", "s3", "s4", "s5"]

        def spec_for(cells):
            return {
                "domains": {"d": {"color": "#42A5F5"}},
                "blocks": [
                    {"id": n, "domain": "d", "row": r, "col": c}
                    for n, (r, c) in zip(names, cells)
                ],
                "edges": [{"from": a, "to": b, "width": 8}
                          for a, b in itertools.pairwise(names)],
            }

        row_major = [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2)]
        u_turn = [(0, 0), (0, 1), (0, 2), (1, 2), (1, 1), (1, 0)]
        for name, cells, want in (("row-major", row_major, True),
                                  ("u-turn", u_turn, False)):
            path = tmp / f"{name}.json"
            path.write_text(json.dumps(spec_for(cells)), encoding="utf-8")
            proc = run([PY, VALIDATE_SPEC, str(path)], label=f"chain-wrap-{name}")
            got = 'CHAIN_WRAP: pipeline link "s2" -> "s3"' in proc.stdout
            if got != want:
                FAILURES.append(
                    f"[chain-wrap-{name}] expected hint={want}, got: "
                    f"{proc.stdout.strip()!r}"
                )


def test_spec_validator_rejects_extraction_metadata() -> None:
    """Extraction policy is guidance, not inert renderer schema."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        bad = {**_BASE_SPEC, "extraction": {"hide_primitives": False}}
        _write_and_check(tmp, "extraction.json", bad, 1, "spec-extraction-rejected")


def test_renderer_light() -> None:
    with _tmpdir() as tmp:
        out = Path(tmp) / "out.svg"
        run([PY, RENDER, "test_spec.json", str(out)], label="render-light")
        if out.is_file():
            _assert_rendered_spec_content(out, "test_spec.json", "render-light-content")
            svg = out.read_text(encoding="utf-8")
            if 'fill="#ffffff" stroke="#e2e8f0"' in svg:
                FAILURES.append("[render-light] edge label background should not render")
            run([PY, VALIDATE, str(out)], label="validate-light-output")


def test_lanes_render_and_skip_geometry() -> None:
    """A spec with `lanes` must render full-width tinted bands behind blocks
    with a `lane_*` id and pass geometry validation. Lane backgrounds must
    NOT be treated as blocks (otherwise arrows between blocks would all be
    flagged as crossings)."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "title": "lanes test",
            "domains": {
                "a": {"freq_mhz": 100, "color": "#42A5F5", "border": "#0D47A1"},
                "b": {"freq_mhz": 200, "color": "#66BB6A", "border": "#1B5E20"},
            },
            "lanes": {"a": {"rows": [0]}, "b": {"rows": [1]}},
            "blocks": [
                {"id": "x", "domain": "a", "row": 0, "col": 0},
                {"id": "y", "domain": "a", "row": 0, "col": 1},
                {"id": "z", "domain": "b", "row": 1, "col": 0},
                {"id": "w", "domain": "b", "row": 1, "col": 1},
            ],
            "edges": [
                {"from": "x", "to": "y", "kind": "axi-mm", "width": 64},
                {"from": "y", "to": "w", "kind": "cdc", "width": "cdc"},
                {"from": "z", "to": "w", "kind": "axi-mm", "width": 64},
            ],
        }
        spec_path = tmp / "lanes.json"
        out = tmp / "lanes.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="lanes-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="lanes-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            for needle in ('id="lane_a"', 'id="lane_b"', "a domain", "b domain"):
                if needle not in svg:
                    FAILURES.append(f"[lanes-render] missing '{needle}' in SVG")
            run([PY, VALIDATE, str(out)], label="lanes-validate")


def test_lanes_column_orientation() -> None:
    """Lanes can be vertical (`cols`) instead of horizontal (`rows`). The
    rendered SVG must still include the lane rect + header, and geometry
    must validate."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "title": "vertical lanes test",
            "domains": {
                "host": {"freq_mhz": 100, "color": "#42A5F5", "border": "#0D47A1"},
                "phy":  {"freq_mhz": 125, "color": "#FFA726", "border": "#E65100"},
            },
            "lanes": {
                "host": {"cols": [0]},
                "phy":  {"cols": [1, 1.25]},
            },
            "blocks": [
                {"id": "h0", "domain": "host", "row": 0, "col": 0},
                {"id": "h1", "domain": "host", "row": 1, "col": 0},
                {"id": "p0", "domain": "phy",  "row": 0, "col": 1},
                {"id": "p1", "domain": "phy",  "row": 1, "col": 1},
            ],
            "edges": [
                {"from": "h0", "to": "p0", "kind": "axi-mm", "width": 32},
                {"from": "h1", "to": "p1", "kind": "axi-mm", "width": 32},
            ],
        }
        spec_path = tmp / "vlanes.json"
        out = tmp / "vlanes.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="vlanes-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="vlanes-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            for needle in ('id="lane_host"', 'id="lane_phy"', "host domain", "phy domain"):
                if needle not in svg:
                    FAILURES.append(f"[vlanes-render] missing '{needle}' in SVG")
            run([PY, VALIDATE, str(out)], label="vlanes-validate")


def test_spec_validator_rejects_lane_with_both_rows_and_cols() -> None:
    """A lane entry with both rows and cols (or neither) must fail validation."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec_both = {
            "domains": {"a": {"color": "#42A5F5"}},
            "lanes": {"a": {"rows": [0], "cols": [0]}},
            "blocks": [{"id": "x", "domain": "a", "row": 0, "col": 0}],
            "edges": [],
        }
        _write_and_check(tmp, "lane_both.json", spec_both, 1, "spec-lane-both-axes")
        spec_neither = {
            "domains": {"a": {"color": "#42A5F5"}},
            "lanes": {"a": {}},
            "blocks": [{"id": "x", "domain": "a", "row": 0, "col": 0}],
            "edges": [],
        }
        _write_and_check(tmp, "lane_neither.json", spec_neither, 1, "spec-lane-neither-axis")


def test_spec_validator_rejects_unknown_lane_domain() -> None:
    """A lane keyed on a domain not declared in `domains` must fail."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"a": {"color": "#42A5F5"}},
            "lanes": {"ghost": {"rows": [0]}},
            "blocks": [{"id": "x", "domain": "a", "row": 0, "col": 0}],
            "edges": [],
        }
        _write_and_check(tmp, "bad_lane.json", spec, 1, "spec-unknown-lane-domain")


def test_legend_card_renders_top_right() -> None:
    """The new top-right legend card must appear in every output and the
    `legend_card` rect must be excluded from the validator's block list."""
    with _tmpdir() as tmp:
        out = Path(tmp) / "smoke.svg"
        run([PY, RENDER, "test_spec.json", str(out)], label="legend-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            for needle in (
                'id="legend_card"',
                "Clock domains",
                "Connection styles",
            ):
                if needle not in svg:
                    FAILURES.append(f"[legend-render] missing '{needle}' in SVG")
            run([PY, VALIDATE, str(out)], label="legend-validate")


def test_renderer_can_hide_legend() -> None:
    """Large diagrams can suppress the legend column so the canvas stays tight."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "domain": "d", "row": 0, "col": 1},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "generic", "width": "bus"}],
        }
        spec_path = tmp / "no_legend.json"
        out = tmp / "no_legend.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="no-legend-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="no-legend-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            if 'id="legend_card"' in svg:
                FAILURES.append("[no-legend-render] legend_card should be omitted")
            if 'width="632"' not in svg:
                FAILURES.append("[no-legend-render] canvas still reserved legend width")
            run([PY, VALIDATE, str(out)], label="no-legend-validate")


def test_bands_render_and_skip_geometry() -> None:
    """Functional bands are decorative backgrounds and must not count as blocks."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "bands": {
                "system": {
                    "label": "system band",
                    "rows": [0, 1],
                    "color": "#CBD5E1",
                    "border": "#475569",
                }
            },
            "blocks": [
                {"id": "a", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "domain": "d", "row": 1, "col": 1},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "generic", "width": "bus"}],
        }
        spec_path = tmp / "bands.json"
        out = tmp / "bands.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="bands-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="bands-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            if 'id="band_system"' not in svg:
                FAILURES.append("[bands-render] missing band_system rect")
            if "system band" not in svg:
                FAILURES.append("[bands-render] missing band label")
            run([PY, VALIDATE, str(out)], label="bands-validate")


def test_band_label_can_be_suppressed() -> None:
    """Empty/null band labels suppress text so bands can sit under groups."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "bands": {
                "system": {
                    "label": None,
                    "rows": [0],
                    "color": "#CBD5E1",
                    "border": "#475569",
                }
            },
            "blocks": [{"id": "a", "domain": "d", "row": 0, "col": 0}],
            "edges": [],
        }
        spec_path = tmp / "band_no_label.json"
        out = tmp / "band_no_label.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="band-no-label-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="band-no-label-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            if 'id="band_system"' not in svg:
                FAILURES.append("[band-no-label-render] missing band_system rect")
            if ">system<" in svg:
                FAILURES.append("[band-no-label-render] suppressed band label still rendered")
            run([PY, VALIDATE, str(out)], label="band-no-label-validate")


def test_renderer_escapes_attribute_quotes() -> None:
    """User-controlled ids must not break out of SVG attributes."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        evil_id = 'a"><script>alert(1)</script>'
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                # Wide enough that the label-fit check is not what this
                # test ends up exercising; the subject here is escaping.
                {"id": evil_id, "domain": "d", "row": 0, "col": 0, "w": 420},
                # col 2, because the wide block above spans into col 1.
                {"id": "b", "domain": "d", "row": 0, "col": 2},
            ],
            "edges": [{"from": evil_id, "to": "b", "kind": "generic", "width": "bus"}],
        }
        spec_path = tmp / "escaped.json"
        out = tmp / "escaped.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="escape-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="escape-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            if evil_id in svg:
                FAILURES.append("[escape-render] raw quoted id appeared in SVG")
            if 'id="a&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;"' not in svg:
                FAILURES.append("[escape-render] quoted id was not attribute-escaped")


def test_external_side_hint_controls_endpoint() -> None:
    """`side` lets an edge-placed external block expose its inward-facing port."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            # A right-edge external block sits in the rightmost column; `side`
            # forces its port onto the inward-facing (left) side rather than the
            # geometric nearest side. (Placing it in the left column would make
            # `side: right` self-contradictory and route the arrow off-canvas.)
            "blocks": [
                {"id": "core", "domain": "d", "row": 0, "col": 0},
                {"id": "pads", "external": True, "side": "right", "row": 0, "col": 1},
            ],
            "edges": [{"from": "core", "to": "pads", "kind": "generic", "width": "pins"}],
        }
        spec_path = tmp / "side.json"
        out = tmp / "side.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="side-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="side-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            d = _path_d_for(svg, "edge_core_to_pads")
            if d is None or not d.rstrip().endswith("L 376.0,81.0"):
                FAILURES.append(
                    "[side-render] expected edge to terminate on pads left "
                    f"(inward) side, got {d!r}"
                )
            run([PY, VALIDATE, str(out)], label="side-validate")


def _accent_bars(svg_path: Path) -> dict:
    """owner block id -> [(side, fill, x, y, w, h)] for each accent bar."""
    bars: dict = {}
    for elem in ET.parse(svg_path).getroot().iter():
        if _localname(elem.tag) == "rect" and elem.get("data-role") == "accent":
            bars.setdefault(elem.get("data-owner"), []).append((
                elem.get("data-side"), elem.get("fill"),
                *(float(elem.get(k)) for k in ("x", "y", "width", "height")),
            ))
    return bars


def test_external_domain_card_and_accent() -> None:
    """A clocked off-chip block is a card with a dashed edge and its domain's
    accent bar; an unclocked one has no bar."""
    render = _skill_module("render")
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"mii": {"color": "#FFA726", "border": "#E65100"}},
            "blocks": [
                {"id": "phy", "label": "DP83848", "external": True,
                 "domain": "mii", "row": 0, "col": 0},
                {"id": "pins", "label": "pins", "external": True,
                 "row": 0, "col": 1},
            ],
            "edges": [],
        }
        spec_path = tmp / "external_domain.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        for theme in ("light", "dark"):
            out = tmp / f"external_domain_{theme}.svg"
            run([PY, VALIDATE_SPEC, str(spec_path)], label="external-domain-spec")
            run([PY, RENDER, "--theme", theme, str(spec_path), str(out)],
                label="external-domain-render")
            if not out.is_file():
                continue
            t = render.THEMES[theme]
            rects = {e.get("id"): e for e in ET.parse(out).getroot().iter()
                     if _localname(e.tag) == "rect" and e.get("id")}
            for bid in ("phy", "pins"):
                rect = rects.get(bid)
                if rect is None:
                    FAILURES.append(f"[external-domain-render] missing {bid} rect")
                    continue
                if rect.get("fill") != t["card"]:
                    FAILURES.append(f"[external-domain-render] {theme} {bid}: expected "
                                    f"card fill {t['card']}, got {rect.get('fill')!r}")
                if rect.get("stroke-dasharray") != "7,4":
                    FAILURES.append(f"[external-domain-render] {theme} {bid}: expected "
                                    f"dashed off-chip edge, got "
                                    f"{rect.get('stroke-dasharray')!r}")
            # Both themes take the hue from `color`, only its lightness moved
            # to reach AA against the card.
            want = render.ensure_contrast("#FFA726", t["card"])
            bars = _accent_bars(out)
            if [(side, fill) for side, fill, *_ in bars.get("phy", [])] != [("left", want)]:
                FAILURES.append(f"[external-domain-render] {theme}: expected one left "
                                f"bar {want}, got {bars.get('phy')}")
            if bars.get("pins"):
                FAILURES.append("[external-domain-render] unclocked external block "
                                f"drew a domain bar: {bars['pins']}")
            run([PY, VALIDATE, str(out)], label="external-domain-validate")


def test_cdc_side_places_accent_bars() -> None:
    """domain_b's bar sits on the cdc_side face and domain's on the face
    opposite, for each of the four sides and both themes, inside the card,
    with a real size."""
    render = _skill_module("render")
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        sides = ("right", "left", "top", "bottom")
        opposite = {"right": "left", "left": "right", "top": "bottom", "bottom": "top"}
        spec = {
            "legend": False,
            "domains": {
                "a": {"color": "#42A5F5"},
                "b": {"color": "#FFA726"},
            },
            "blocks": [
                {"id": f"cdc_{side}", "domain": "a", "domain_b": "b",
                 "cdc_side": side, "row": 0, "col": col}
                for col, side in enumerate(sides)
            ],
            "edges": [],
        }
        spec_path = tmp / "cdc_sides.json"
        out = tmp / "cdc_sides.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="cdc-sides-spec")
        for theme in ("light", "dark"):
            out = tmp / f"cdc_sides_{theme}.svg"
            run([PY, RENDER, "--theme", theme, str(spec_path), str(out)],
                label=f"cdc-sides-render-{theme}")
            if not out.is_file():
                continue
            card = render.THEMES[theme]["card"]
            acc_a = render.ensure_contrast("#42A5F5", card)
            acc_b = render.ensure_contrast("#FFA726", card)
            bars = _accent_bars(out)
            rects = {e.get("id"): e for e in ET.parse(out).getroot().iter()
                     if _localname(e.tag) == "rect" and e.get("data-role") == "block"}
            edge_zone = 6  # inset + bar width: a bar never reaches past this
            for side in sides:
                bid = f"cdc_{side}"
                got = sorted((s_, f) for s_, f, *_ in bars.get(bid, []))
                want = sorted([(opposite[side], acc_a), (side, acc_b)])
                if got != want:
                    FAILURES.append(f"[cdc-sides-render] {theme} {bid}: bars {got}, "
                                    f"want {want}")
                r = rects.get(bid)
                if r is None:
                    FAILURES.append(f"[cdc-sides-render] missing {bid}")
                    continue
                x, y, w, h = (float(r.get(k)) for k in ("x", "y", "width", "height"))
                for s_, _f, bx, by, bw, bh in bars.get(bid, []):
                    inside = x <= bx and bx + bw <= x + w and y <= by and by + bh <= y + h
                    at_edge = (bx + bw <= x + edge_zone or bx >= x + w - edge_zone
                               if s_ in ("left", "right")
                               else by + bh <= y + edge_zone or by >= y + h - edge_zone)
                    if not (inside and at_edge and bw > 0 and bh > 0):
                        FAILURES.append(f"[cdc-sides-render] {theme} {bid} {s_} bar at "
                                        f"({bx},{by},{bw},{bh}) is not a bar on that edge")
            run([PY, VALIDATE, str(out)], label=f"cdc-sides-validate-{theme}")


OPAQUE_ROLES = {"block", "legend"}


def _auto_dark(root) -> tuple:
    """({class: {attr: value}}, canvas) of an auto SVG's dark-scheme rules."""
    style = "".join(e.text or "" for e in root.iter() if _localname(e.tag) == "style")
    dark = style[style.index("@media"):] if "@media" in style else ""
    rules = {m.group(1): dict(kv.split(": ", 1) for kv in m.group(2).split("; "))
             for m in re.finditer(r"\.(hd-dk\d+) \{ ([^}]*) \}", dark)}
    bg = re.search(r"#hd-\w+ \{ background:\s*([^;}\s]+)", dark)
    return rules, bg.group(1) if bg else None


def _text_contrast_as_drawn(root, bg: str, dark: bool = False) -> list:
    """(text, ink, worst ground, ratio, is_region_header) for every text.

    Measured as drawn, independently of the renderer's own sums: each text
    box is sampled every pixel, and at each sample the canvas is overlaid
    with every rect reaching it in document order - region tints blended,
    cards and the legend card painted over. A region drawn after a text
    tints its ink as well; a card drawn after it hides it (ratio 1).
    `dark` reads an auto SVG's dark half: its classes' dark fills."""
    geometry = _skill_module("geometry")
    render = _skill_module("render")
    rules = _auto_dark(root)[0] if dark else {}

    def fill_of(e):
        return rules.get(e.get("class"), {}).get("fill", e.get("fill"))

    items = list(root.iter())
    rects = []
    for i, e in enumerate(items):
        role = e.get("data-role")
        if _localname(e.tag) != "rect" or fill_of(e) in (None, "none"):
            continue
        if role == "region" or role in OPAQUE_ROLES:
            x, y = float(e.get("x")), float(e.get("y"))
            rects.append((i, (x, y, x + float(e.get("width")), y + float(e.get("height"))),
                          fill_of(e), float(e.get("fill-opacity", 1)), role == "region"))
    corners = {(round(r[0]) + 14, round(r[1]) + 18) for _i, r, *_ in rects if _[2]}
    out = []
    for i, e in enumerate(items):
        if _localname(e.tag) != "text" or not fill_of(e) or not (e.text or "").strip():
            continue
        text = e.text
        font = float(e.get("font-size", 14))
        bold = e.get("font-weight") in {"600", "700", "800", "900", "bold"}
        mono = "monospace" in (e.get("font-family") or "")
        w = (geometry.text_width(text, font, bold=bold, mono=mono)
             + float(e.get("letter-spacing", 0)) * len(text))
        x, y = float(e.get("x")), float(e.get("y"))
        x -= {"middle": w / 2, "end": w}.get(e.get("text-anchor"), 0)
        worst = None
        for sx in range(int(x), int(x + w) + 1):
            for sy in range(int(y - font * 0.85), int(y + font * 0.15) + 1):
                px, py = sx + 0.5, sy + 0.5
                if not (x <= px <= x + w):
                    continue
                ground, ink = bg, fill_of(e)
                for j, (x1, y1, x2, y2), fill, op, tint in rects:
                    if not (x1 <= px <= x2 and y1 <= py <= y2):
                        continue
                    if j > i:
                        if tint:
                            ink = render.mix_hex(ink, fill, op)
                            ground = render.mix_hex(ground, fill, op)
                        else:
                            ink = ground = fill
                        continue
                    ground = render.mix_hex(ground, fill, op) if tint else fill
                ratio = render.contrast_ratio(ink, ground)
                if worst is None or ratio < worst[3]:
                    worst = (text, fill_of(e), ground, ratio)
        if worst:
            out.append((*worst, (round(float(e.get("x"))), round(y)) in corners
                        and e.get("letter-spacing") is not None))
    return out


def _texts_both_halves(svg: Path, theme: str) -> list:
    """_text_contrast_as_drawn for a fixed theme, or both halves of auto."""
    render = _skill_module("render")
    root = ET.parse(svg).getroot()
    if theme != "auto":
        return _text_contrast_as_drawn(root, render.THEMES[theme]["bg"])
    rules, dark_bg = _auto_dark(root)
    if dark_bg != render.THEMES["dark"]["bg"] or not rules:
        FAILURES.append(f"[contrast] {svg.name}: auto SVG without its dark rules")
    return (_text_contrast_as_drawn(root, render.THEMES["light"]["bg"])
            + _text_contrast_as_drawn(root, dark_bg or render.THEMES["dark"]["bg"],
                                      dark=True))


def test_style_meets_contrast() -> None:
    """Every colour the renderer draws against the card or canvas clears WCAG
    AA - accents, legend swatches, region headers, every text and the wires -
    in both themes, whatever palette the spec brings: none, a colour alone
    (Material yellow is 1.2:1 on white), or a 400/900 pair. Text, accents and
    headers are read from the rendered SVG, not from the theme table."""
    render = _skill_module("render")
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": True,
            "domains": {
                "auto": {"freq_mhz": 100},
                "yellow": {"freq_mhz": 50, "color": "#FFEB3B"},
                "navy": {"freq_mhz": 25, "color": "#0D1B2A"},
                "pair": {"freq_mhz": 10, "color": "#66BB6A", "border": "#1B5E20"},
            },
            "lanes": {"auto": {"rows": [0]}, "yellow": {"rows": [1]},
                      "navy": {"rows": [2]}},
            # Regions stack under headers as deep as validate_spec allows
            # (three): a black band under the first two lanes' headers and
            # a yellow column band whose own header sits inside the first.
            "bands": {"stack": {"rows": [0, 1], "color": "#000000", "label": ""},
                      "back": {"cols": [1], "color": "#FFEB3B",
                               "border": "#FFEB3B", "label": "Back end"}},
            "blocks": [
                {"id": "a", "domain": "auto", "row": 0, "col": 0},
                {"id": "a2", "domain": "auto", "row": 0, "col": 1},
                {"id": "y", "domain": "yellow", "row": 1, "col": 0},
                {"id": "n", "domain": "navy", "domain_b": "pair", "row": 2, "col": 0},
            ],
            "edges": [
                {"from": "a", "to": "y", "kind": "axi-lite", "width": 32},
                {"from": "y", "to": "n", "kind": "control", "label": "go"},
            ],
        }
        spec_path = tmp / "contrast.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="contrast-spec")
        for theme in ("light", "dark", "auto"):
            out = tmp / f"contrast_{theme}.svg"
            run([PY, RENDER, "--theme", theme, str(spec_path), str(out)],
                label=f"contrast-render-{theme}")
            if theme == "auto":
                if out.is_file():
                    for text, ink, ground, ratio, _hdr in _texts_both_halves(out, "auto"):
                        if ratio < 4.5:
                            FAILURES.append(f"[contrast] auto text {text!r} {ink} is "
                                            f"{ratio:.2f}:1 on {ground}")
                continue
            t = render.THEMES[theme]
            if not out.is_file():
                continue
            cr = render.contrast_ratio
            for name, fg, bg, need in [
                ("card edge", t["border"], t["bg"], 3.0),
                ("bus wire", t["wire"], t["bg"], 3.0),
                ("sideband wire", t["wire_soft"], t["bg"], 3.0),
                ("dashed edge", t["ext_border"], t["bg"], 3.0),
            ]:
                if cr(fg, bg) < need:
                    FAILURES.append(f"[contrast] {theme} {name} {fg} on {bg} is "
                                    f"{cr(fg, bg):.2f}:1, needs {need}:1")
            bars = _accent_bars(out)
            fills = [f for v in bars.values() for _s, f, *_ in v]
            if len(fills) != 5:
                FAILURES.append(f"[contrast] {theme}: expected 5 accent bars, got {fills}")
            for f in fills:
                if cr(f, t["card"]) < 4.5:
                    FAILURES.append(f"[contrast] {theme} accent {f} is "
                                    f"{cr(f, t['card']):.2f}:1 on the card")
            root = ET.parse(out).getroot()
            chips = {e.get("data-owner"): e.get("fill") for e in root.iter()
                     if e.get("data-role") == "legend-accent"}
            want_chips = {
                (f"{n}  {d['freq_mhz']} MHz"): None for n, d in spec["domains"].items()}
            if set(chips) != set(want_chips):
                FAILURES.append(f"[contrast] {theme}: legend swatches {sorted(chips)}, "
                                f"want one per domain {sorted(want_chips)}")
            for owner, f in chips.items():
                if cr(f, t["legend_bg"]) < 4.5:
                    FAILURES.append(f"[contrast] {theme} legend swatch {owner} {f} is "
                                    f"{cr(f, t['legend_bg']):.2f}:1")
            # Every text, read as drawn: on the canvas, a card, the legend or
            # whatever stack of region tints is under it.
            texts = _text_contrast_as_drawn(root, t["bg"])
            headers = [h for h in texts if h[4]]
            if len(headers) != 4:
                FAILURES.append(f"[contrast] {theme}: expected 4 region headers, "
                                f"got {[h for h, *_ in headers]}")
            for text, ink, ground, ratio, _hdr in texts:
                if ratio < 4.5:
                    FAILURES.append(f"[contrast] {theme} text {text!r} "
                                    f"{ink} is {ratio:.2f}:1 on {ground}")
            run([PY, VALIDATE, str(out)], label=f"contrast-validate-{theme}")


def test_text_legible_over_stacked_regions() -> None:
    """Text stays 4.5:1 where region tints stack and where it runs off them.

    validate_spec allows three lanes/bands to overlap: a lane header crossing
    the edge of three bands of the most extreme colour, black or white, still
    reads on both sides in every theme, auto's two halves included. A fourth
    band is rejected. --skip-spec-check draws deeper stacks with the best
    ink and a warning, and an auto diagram of one still merges. Wire and
    group labels over a pale lane and band are lifted like headers."""
    longd = "ddr_controller_user_interface_clk"

    def straddle(n, color, band, cols=(1,)):
        return {"legend": False,
                "domains": {longd: {"freq_mhz": 300, "color": color}},
                "lanes": {longd: {"rows": [0]}},
                "bands": {f"d{i}": {"cols": list(cols), "color": band, "label": ""}
                          for i in range(n)},
                "blocks": [{"id": "a", "domain": longd, "row": 0, "col": 0},
                           {"id": "b", "domain": longd, "row": 0, "col": 1}],
                "edges": [{"from": "a", "to": "b", "width": 32}]}

    themes = ("light", "dark", "auto")
    # A lane plus n column bands stacks n + 1 tints; the lane header runs
    # off the bands onto the lane alone when they are on column 1.
    # Black tints only trouble the light canvas, white ones the dark.
    cases = [  # name, spec, spec check passes, themes that warn of contrast
        ("black2", straddle(2, "#90CAF9", "#000000"), True, ()),
        ("white2", straddle(2, "#0D1B2A", "#FFFFFF"), True, ()),
        ("black2in", straddle(2, "#90CAF9", "#000000", cols=(0,)), True, ()),
        ("black3", straddle(3, "#90CAF9", "#000000"), False, ()),
        # A band ending exactly where two others start only touches them:
        # the lane plus the two is 3 deep, not 4.
        ("touch", {"legend": False, "grid": {"gutter_x": 44},
                   "domains": {"core": {"freq_mhz": 250, "color": "#42A5F5"}},
                   "lanes": {"core": {"rows": [0]}},
                   "bands": {"left": {"cols": [0], "label": ""},
                             "r1": {"cols": [1], "label": ""},
                             "r2": {"cols": [1], "label": ""}},
                   "blocks": [{"id": "a", "domain": "core", "row": 0, "col": 0},
                              {"id": "b", "domain": "core", "row": 0, "col": 1}],
                   "edges": [{"from": "a", "to": "b", "width": 32}]}, True, ()),
        ("black8", straddle(8, "#000000", "#000000"), False, ("light", "auto")),
        ("white5", straddle(5, "#FFFFFF", "#FFFFFF"), False, ("dark", "auto")),
        ("tints", {"legend": False,
                   "domains": {"sys": {"freq_mhz": 100, "color": "#FFFFFF"}},
                   "lanes": {"sys": {"rows": [0]}},
                   "groups": {"g1": {"label": "datapath"}},
                   "bands": {"fe": {"cols": [0, 1], "label": "",
                                    "color": "#FFFFFF"}},
                   "blocks": [{"id": "a", "domain": "sys", "row": 0, "col": 0},
                              {"id": "b", "domain": "sys", "row": 0, "col": 1,
                               "group": "g1"}],
                   "edges": [{"from": "a", "to": "b", "kind": "axi-stream",
                              "width": 64}]}, True, ()),
    ]
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        for name, spec, ok, warns in cases:
            spec_path = tmp / f"{name}.json"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            check = subprocess.run([PY, VALIDATE_SPEC, str(spec_path)], cwd=ROOT,
                                   capture_output=True, text=True, check=False)
            if (check.returncode == 0) != ok:
                FAILURES.append(f"[stacked] {name}: validate_spec rc={check.returncode}, "
                                f"want {'pass' if ok else 'a stacking error'}: "
                                f"{check.stdout.strip()[-200:]}")
            if not ok and "lanes/bands overlap" not in check.stdout + check.stderr:
                FAILURES.append(f"[stacked] {name}: no stacking error in "
                                f"{(check.stdout + check.stderr).strip()[-200:]}")
            for theme in themes:
                out = tmp / f"{name}_{theme}.svg"
                cmd = [PY, RENDER, "--theme", theme, str(spec_path), str(out)]
                if not ok:
                    cmd.insert(2, "--skip-spec-check")
                proc = run(cmd, label=f"stacked-{name}-{theme}")
                if not out.is_file():
                    continue
                if ("reads at only" in proc.stderr) != (theme in warns):
                    FAILURES.append(f"[stacked] {name} {theme}: contrast warning "
                                    f"{'missing' if theme in warns else 'unexpected'}: "
                                    f"{proc.stderr.strip()[-200:]}")
                texts = _texts_both_halves(out, theme)
                if theme not in warns:  # deep stacks still read in their easy theme
                    for text, ink, ground, ratio, _hdr in texts:
                        if ratio < 4.5:
                            FAILURES.append(f"[stacked] {name} {theme}: {text!r} {ink} "
                                            f"is {ratio:.2f}:1 on {ground}")
                if name == "tints" and not {"DATAPATH", "AXI-S 64b"} <= {
                        tx for tx, *_ in texts}:
                    FAILURES.append(f"[stacked] tints {theme}: group or wire label "
                                    f"missing from {[tx for tx, *_ in texts]}")
                if ok:
                    run([PY, VALIDATE, str(out)], label=f"stacked-{name}-{theme}-validate")

    # The darker/lighter choice is made against all grounds at once: canvas
    # and a mid-grey stack that black clears on both (4.55:1 on the stack)
    # must not be lightened, as following the stack's ground alone did.
    render = _skill_module("render")
    grounds = ["#ffffff", "#6e748d"]
    ink = render.ensure_contrast_all("#64748b", grounds)
    worst = min(render.contrast_ratio(ink, g) for g in grounds)
    if worst < 4.5:
        FAILURES.append(f"[stacked] ensure_contrast_all gave {ink}, {worst:.2f}:1 on "
                        f"{grounds}; black reaches 4.55:1")


def test_regions_clear_title() -> None:
    """A lane on the first row reaches REGION_PAD_BEFORE above its cells for
    its header. With a grid margin smaller than that it used to cover the
    title and subtitle (its header overprinted the subtitle) or leave the
    canvas; the title area now grows by the difference, for a lane and a
    band alike, and every text still reads."""
    base = {"title": "Small margin", "subtitle": "lane on row 0",
            "grid": {"margin": 8},
            "domains": {"d": {"freq_mhz": 100, "color": "#FFFFFF"}},
            "blocks": [{"id": "a", "domain": "d", "row": 0, "col": 0}],
            "edges": []}
    cases = {"lane_d": {**base, "lanes": {"d": {"rows": [0]}}},
             "band_top": {**base, "bands": {"top": {"rows": [0], "label": "top band"}}}}
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        for region_id, spec in cases.items():
            spec_path = tmp / f"title_{region_id}.json"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            run([PY, VALIDATE_SPEC, str(spec_path)], label=f"title-room-spec-{region_id}")
            for theme in ("light", "dark"):
                out = tmp / f"title_{region_id}_{theme}.svg"
                run([PY, RENDER, "--theme", theme, str(spec_path), str(out)],
                    label=f"title-room-{region_id}-{theme}")
                if not out.is_file():
                    continue
                root = ET.parse(out).getroot()
                lane = next(e for e in root.iter() if e.get("id") == region_id)
                sub = next(e for e in root.iter()
                           if _localname(e.tag) == "text" and e.text == "lane on row 0")
                if float(lane.get("y")) < float(sub.get("y")) + 4:
                    FAILURES.append(f"[title-room] {region_id} {theme}: top {lane.get('y')} reaches "
                                    f"the subtitle at baseline {sub.get('y')}")
                for text, ink, ground, ratio, _hdr in _texts_both_halves(out, theme):
                    if ratio < 4.5:
                        FAILURES.append(f"[title-room] {region_id} {theme}: {text!r} {ink} is "
                                        f"{ratio:.2f}:1 on {ground}")
                run([PY, VALIDATE, str(out)], label=f"title-room-{region_id}-{theme}-validate")


def test_hidden_region_header_fails() -> None:
    """A region header or group label belongs to no block: one a card hides
    is TEXT_BLOCK, not excused as the card's own text. validate.py used to
    pass these."""
    core = {"freq_mhz": 250, "color": "#42A5F5"}
    cases = {
        # A lane on a half row puts its header inside the row-0 block.
        "frac": ({"domains": {"core": core, "io": {"freq_mhz": 125, "color": "#FFA726"}},
                  "lanes": {"io": {"rows": [0.5]}},
                  "blocks": [{"id": "cpu", "domain": "core", "row": 0, "col": 0},
                             {"id": "phy", "domain": "io", "row": 0.5, "col": 1}],
                  "edges": [{"from": "cpu", "to": "phy", "kind": "cdc", "width": 8}]},
                 "TEXT_BLOCK"),
        # A column band's header sits in the top margin; with none left it
        # lands in the first-row block.
        "margin": ({"legend": False, "grid": {"margin": 0},
                    "domains": {"sys": {"freq_mhz": 100}},
                    "bands": {"fe": {"cols": [1], "label": "front end pipeline stage"}},
                    "blocks": [{"id": "a", "row": 0, "col": 0, "domain": "sys"},
                               {"id": "b", "row": 0, "col": 1, "domain": "sys"}],
                    "edges": [{"from": "a", "to": "b", "width": 8}]},
                   "TEXT_BLOCK"),
        # A group on a half row puts its label inside the row-0 block.
        "group": ({"legend": False, "grid": {"gutter_y": 100},
                   "domains": {"sys": {"freq_mhz": 100}},
                   "groups": {"g": {"label": "memory"}},
                   "blocks": [{"id": "a", "domain": "sys", "row": 0, "col": 0},
                              {"id": "m", "domain": "sys", "row": 0.5, "col": 1},
                              {"id": "c", "domain": "sys", "row": 0.5, "col": 0,
                               "group": "g"}],
                   "edges": [{"from": "a", "to": "m", "width": 8}]},
                  "TEXT_BLOCK"),
    }
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        for name, (spec, rule) in cases.items():
            spec_path = tmp / f"hidden_{name}.json"
            out = tmp / f"hidden_{name}.svg"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            run([PY, RENDER, str(spec_path), str(out)], label=f"hidden-{name}-render")
            if not out.is_file():
                continue
            hidden = [t for t in _texts_both_halves(out, "light") if t[3] < 1.01]
            if not hidden:
                FAILURES.append(f"[hidden-header] {name}: no hidden text; the case "
                                f"no longer reproduces")
            proc = run([PY, VALIDATE, str(out)], expect_rc=1,
                       label=f"hidden-{name}-validate")
            if rule not in proc.stdout:
                FAILURES.append(f"[hidden-header] {name}: validate.py reported no "
                                f"{rule}: {proc.stdout.strip()[:300]}")


def test_legend_clears_region_text() -> None:
    """A long region header or group label on the last column makes the canvas
    wider, so the legend card (or, with no legend, the canvas edge) moves past
    it; the renderer used to size the canvas without them, so the card hid
    the text in every legend mode and "none" clipped it. validate.py reports
    such text under the card as TEXT_LEGEND: moving the card back onto it in
    the rendered SVG must fail."""
    core = {"freq_mhz": 250, "color": "#42A5F5"}
    blocks = [{"id": "cpu", "domain": "core", "row": 0, "col": 0},
              {"id": "trc", "domain": "core", "row": 0, "col": 1}]
    edges = [{"from": "cpu", "to": "trc", "width": 32}]
    long = "Debug and trace subsystem (always-on domain)"
    texts = {
        "region-header": {"bands": {"dbg": {"cols": [1], "label": long}}},
        "group-label": {"groups": {"g": {"label": long}}},
    }
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        for role, extra in texts.items():
            for legend in (True, "compact", "none"):
                spec = {"legend": legend, "domains": {"core": core},
                        "blocks": [dict(b) for b in blocks], "edges": edges, **extra}
                if role == "group-label":
                    spec["blocks"][1]["group"] = "g"
                name = f"{role}_{legend}"
                spec_path = tmp / f"clear_{name}.json"
                out = tmp / f"clear_{name}.svg"
                spec_path.write_text(json.dumps(spec), encoding="utf-8")
                run([PY, RENDER, str(spec_path), str(out)], label=f"clear-{name}-render")
                if not out.is_file():
                    continue
                run([PY, VALIDATE, str(out)], label=f"clear-{name}-validate")
                hidden = [t[0] for t in _texts_both_halves(out, "light") if t[3] < 1.01]
                if hidden:
                    FAILURES.append(f"[legend-clear] {name}: hidden text {hidden}")
                if legend is not True:
                    continue
                # Move the legend card onto the text: validate.py must notice.
                svg_ns = "http://www.w3.org/2000/svg"
                ET.register_namespace("", svg_ns)
                root = ET.parse(out).getroot()
                text = next(e for e in root.iter(f"{{{svg_ns}}}text")
                            if e.get("data-role") == role)
                card = next(e for e in root.iter(f"{{{svg_ns}}}rect")
                            if e.get("data-role") == "legend")
                card.set("x", text.get("x"))
                card.set("y", str(float(text.get("y")) - 20))
                moved = tmp / f"clear_{name}_moved.svg"
                ET.ElementTree(root).write(moved, encoding="unicode")
                proc = run([PY, VALIDATE, str(moved)], expect_rc=1,
                           label=f"clear-{name}-moved-validate")
                if f"TEXT_LEGEND: the legend card covers the text '{text.text}'" \
                        not in proc.stdout:
                    FAILURES.append(f"[legend-clear] {name}: a card over the {role} "
                                    f"is not TEXT_LEGEND: {proc.stdout.strip()[:300]}")


def test_region_past_blocks_fits() -> None:
    """A lane or band placed past the blocks (validate_spec allows it) fits
    inside the canvas. Counting only its header when sizing the canvas cut
    off most of its tint, while a region on the blocks' own rows or columns
    leaves the canvas as it was."""
    base = {"legend": "none", "domains": {"sys": {"freq_mhz": 100, "color": "#66BB6A"}},
            "blocks": [{"id": "a", "domain": "sys", "row": 0, "col": 0},
                       {"id": "b", "domain": "sys", "row": 0, "col": 1}],
            "edges": [{"from": "a", "to": "b", "width": 32}]}
    sizes = {}
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        for name, region in {"none": None, "rows3": {"rows": [3]}, "cols4": {"cols": [4]},
                             "rows0": {"rows": [0]}, "cols1": {"cols": [1]}}.items():
            spec = dict(base)
            if region:
                spec["bands"] = {"p": {"label": "Past", **region}}
            spec_path = tmp / f"past_{name}.json"
            out = tmp / f"past_{name}.svg"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            run([PY, RENDER, str(spec_path), str(out)], label=f"past-{name}-render")
            if not out.is_file():
                continue
            root = ET.parse(out).getroot()
            w, h = float(root.get("width")), float(root.get("height"))
            sizes[name] = (w, h)
            for r in root.iter("{http://www.w3.org/2000/svg}rect"):
                if r.get("data-role") != "region":
                    continue
                x2 = float(r.get("x")) + float(r.get("width"))
                y2 = float(r.get("y")) + float(r.get("height"))
                if x2 > w or y2 > h:
                    FAILURES.append(f"[region-past] {name}: region {r.get('id')} reaches "
                                    f"({x2:.0f},{y2:.0f}) past the {w:.0f}x{h:.0f} canvas")
    for name in ("rows0", "cols1"):
        if name in sizes and sizes[name] != sizes.get("none"):
            FAILURES.append(f"[region-past] {name}: a region on the blocks' own cells "
                            f"resized the canvas {sizes.get('none')} -> {sizes[name]}")


def test_validator_counts_letter_spacing() -> None:
    """validate.py measures tracked text with its letter-spacing, which adds
    its amount after every glyph; without it the tail of a region header or
    group label was never checked against blocks or the legend card."""
    validate = _skill_module("validate")
    label = "DEBUG AND TRACE"
    plain = ET.fromstring(f'<text x="10" y="40" font-size="14" font-weight="600">'
                         f'{label}</text>')
    tracked = ET.fromstring(f'<text x="10" y="40" font-size="14" font-weight="600" '
                           f'letter-spacing="1.2">{label}</text>')
    pb, tb = validate.text_bbox(plain), validate.text_bbox(tracked)
    grown = (tb.x2 - tb.x1) - (pb.x2 - pb.x1)
    if abs(grown - 1.2 * len(label)) > 1e-6:
        FAILURES.append(f"[letter-spacing] tracked text is {grown:.2f}px wider than "
                        f"plain, not {1.2 * len(label):.2f}")


def _cdc_face_spec() -> dict:
    """An AXI fabric up and to the right of an AXI-to-APB bridge whose AXI
    face is its left one, and the APB peripherals on the bridge's right: the
    layout the SoC sample had when its fabric wire landed on the APB face."""
    return {
        "domains": {"axi": {"color": "#22C55E"}, "apb": {"color": "#F59E0B"}},
        "blocks": [
            {"id": "ic", "label": "Fabric", "domain": "axi", "row": 0, "col": 3},
            {"id": "br", "label": "Bridge", "domain": "axi", "domain_b": "apb",
             "row": 2, "col": 1},
            {"id": "per", "label": "Periph", "domain": "apb", "row": 2, "col": 2},
        ],
        "edges": [{"from": "ic", "to": "br", "kind": "axi-lite"},
                  {"from": "br", "to": "per", "kind": "axi-lite"}],
    }


def test_cdc_wire_lands_on_its_clock_face() -> None:
    """A wire on a crossing block lands on the face whose bar is the clock it
    carries, wherever its other end sits; a side hint, a `cdc` edge and a
    pair of blocks sharing both clocks are left alone."""
    render = _skill_module("render")
    gridmodel = _skill_module("gridmodel")
    spec = _cdc_face_spec()
    g = gridmodel.grid_of(spec)
    by = {b["id"]: b for b in spec["blocks"]}
    cases = [
        ("fabric wire", by["ic"], by["br"], {}, ("left", "left")),
        ("peripheral wire", by["br"], by["per"], {}, ("right", "left")),
        ("to_side hint", by["ic"], by["br"], {"to_side": "top"}, ("left", "top")),
        ("cdc edge", by["ic"], by["br"], {"kind": "cdc"}, ("left", "right")),
    ]
    for what, a, b, extra, want in cases:
        got = render.determine_sides(a, b, g, {"from": a["id"], "to": b["id"], **extra})
        if got != want:
            FAILURES.append(f"[cdc-face] {what}: sides {got}, expected {want}")
    for route in ({"mode": "direct"}, {"points": [[900, 100], [900, 400]]}):
        got = render.determine_sides(by["ic"], by["br"], g, {"route": route})
        if got != ("left", "right"):
            FAILURES.append(f"[cdc-face] a {route} wire keeps geometry, got {got}")
    flipped = dict(by["br"], cdc_side="left")
    got = render.determine_sides(by["ic"], flipped, g, {})
    if got[1] != "right":
        FAILURES.append(f"[cdc-face] cdc_side left puts axi on the right, got {got}")
    twin = dict(by["br"], id="twin", col=3)
    got = render.determine_sides(by["br"], twin, g, {})
    if got != ("right", "left"):
        FAILURES.append(f"[cdc-face] blocks sharing both clocks follow geometry, got {got}")
    # An off-chip partner keeps its inward face, the crossing block its clock face.
    ddr = {"id": "ddr", "domain": "apb", "external": True, "side": "right",
           "row": 2, "col": 4}
    got = render.determine_sides(by["br"], ddr, g, {})
    if got != ("right", "left"):
        FAILURES.append(f"[cdc-face] external partner: sides {got}")
    down = dict(by["br"], cdc_side="bottom")
    got = render.determine_sides(down, ddr, g, {})
    if got != ("bottom", "left"):
        FAILURES.append(f"[cdc-face] external partner of a bottom face: sides {got}")

    # End to end: the drawn wire ends on the bridge's left edge.
    with _tmpdir() as tmp:
        svg, _proc = _render_spec(Path(tmp), "cdc_face", spec, "cdc-face-render")
        if svg is None:
            return
        x, y, _w, h = gridmodel.block_rect(g, by["br"])
        end = _edge_paths(svg).get("edge_ic_to_br", [(None, None)])[-1]
        if end[0] is None or abs(end[0] - x) > 1 or not y <= end[1] <= y + h:
            FAILURES.append(f"[cdc-face] fabric wire ends at {end}, not on the "
                            f"bridge's left edge x={x}")

        # A block abutting the b face walls it in: the router finds no path
        # there, so the wire takes its geometric side instead of being drawn
        # straight through the block, and says so. The a wire from "m" still
        # lands on its own face (left), not on its geometric one (top).
        walled = {
            "domains": {"a": {"color": "#22C55E"}, "b": {"color": "#F59E0B"},
                        "c": {"color": "#3B82F6"}},
            "blocks": [{"id": "x", "label": "X", "domain": "a", "domain_b": "b",
                        "row": 2, "col": 1, "w": 255},
                       {"id": "blk", "label": "B", "domain": "c", "row": 2, "col": 1.75},
                       {"id": "n", "label": "N", "domain": "b", "row": 0, "col": 1.75},
                       {"id": "m", "label": "M", "domain": "a", "row": 0, "col": 0.5}],
            "edges": [{"from": "x", "to": "n"}, {"from": "m", "to": "x"}],
        }
        svg, proc = _render_spec(Path(tmp), "cdc_walled", walled, "cdc-walled-render")
        if svg is None:
            return
        if "no path at all" in proc.stderr:
            FAILURES.append(f"[cdc-face] walled clock face fell back to a straight "
                            f"line: {proc.stderr.strip()}")
        if "no path from the clock face for x -> n" not in proc.stderr:
            FAILURES.append(f"[cdc-face] giving up the clock face should warn, "
                            f"stderr: {proc.stderr.strip()!r}")
        wg = gridmodel.grid_of(walled)
        x, y, w, _h = gridmodel.block_rect(wg, walled["blocks"][0])
        start = _edge_paths(svg).get("edge_x_to_n", [(None, None)])[0]
        if start[0] is None or not x + 1 < start[0] < x + w - 1:
            FAILURES.append(f"[cdc-face] walled wire should leave the top of x, "
                            f"starts at {start}")
        end = _edge_paths(svg).get("edge_m_to_x", [(None, None)])[-1]
        if end[0] is None or abs(end[0] - x) > 1:
            FAILURES.append(f"[cdc-face] the a wire from m should keep x's left "
                            f"face, ends at {end}")

        # Here the far end is walled too (n1 abuts n2's top): giving up the
        # clock face finds no path either, so the first routing is kept and
        # the wire keeps its clock face.
        stuck = {
            "domains": {"a": {"color": "#22C55E"}, "b": {"color": "#F59E0B"}},
            "grid": {"gutter_x": 20, "gutter_y": 60},
            "blocks": [{"id": "n0", "label": "N0", "row": 1, "col": 1, "domain": "a",
                        "domain_b": "b", "cdc_side": "left"},
                       {"id": "n1", "label": "N1", "row": 2, "col": 0, "h": 150, "domain": "a"},
                       {"id": "n2", "label": "N2", "row": 3, "col": 0, "domain": "b"},
                       {"id": "n3", "label": "N3", "row": 2, "col": 1, "domain": "b"}],
            "edges": [{"from": "n0", "to": "n2"}, {"from": "n0", "to": "n3"},
                      {"from": "n3", "to": "n1"}, {"from": "n1", "to": "n3", "net": "nn1"},
                      {"from": "n0", "to": "n2", "net": "nn0"}],
        }
        svg, proc = _render_spec(Path(tmp), "cdc_stuck", stuck, "cdc-stuck-render")
        sg = gridmodel.grid_of(stuck)
        n0_left = gridmodel.block_rect(sg, stuck["blocks"][0])[0]
        if svg is not None:
            if "no path from the clock face" in proc.stderr:
                FAILURES.append("[cdc-face] a second routing that is no better should "
                                "be thrown away, but a wire gave up its clock face")
            start = _edge_paths(svg).get("edge_n0_to_n2", [(None, None)])[0]
            if start[0] is None or abs(start[0] - n0_left) > 1:
                FAILURES.append(f"[cdc-face] the stuck wire should keep n0's left "
                                f"face, starts at {start}")

        # Both side by side: the walled x -> n gains a path off its face and
        # keeps it, while the stuck n0 -> n2, no better off its face, takes
        # its clock face back instead of being named in both warnings.
        both = {
            "domains": walled["domains"], "grid": stuck["grid"],
            "blocks": stuck["blocks"] + [
                dict(b, col=b["col"] + 2, w=240) if b["id"] == "x"
                else dict(b, col=b["col"] + 2.25) if b["id"] in ("blk", "n")
                else dict(b, col=b["col"] + 2) for b in walled["blocks"]],
            "edges": stuck["edges"] + walled["edges"],
        }
        svg, proc = _render_spec(Path(tmp), "cdc_both", both, "cdc-both-render")
        if svg is not None:
            gave = [ln for ln in proc.stderr.splitlines() if "no path from the clock face" in ln]
            if len(gave) != 1 or "x -> n" not in gave[0] or "n0 -> n2" in gave[0]:
                FAILURES.append(f"[cdc-face] only x -> n should give up its clock "
                                f"face, stderr: {proc.stderr.strip()!r}")
            start = _edge_paths(svg).get("edge_n0_to_n2", [(None, None)])[0]
            if start[0] is None or abs(start[0] - n0_left) > 1:
                FAILURES.append(f"[cdc-face] beside a re-routed wire, the stuck one "
                                f"should keep n0's left face, starts at {start}")

        # A walled net keeps its trunk: both members leave one face, from one
        # port, with a junction dot where they part.
        wnet = {
            "domains": walled["domains"],
            "blocks": walled["blocks"][:3] + [
                {"id": "n2", "label": "N2", "domain": "b", "row": 0, "col": 0.25}],
            "edges": [{"from": "x", "to": "n", "net": "nx", "width": 32},
                      {"from": "x", "to": "n2", "net": "nx", "width": 16}],
        }
        svg, proc = _render_spec(Path(tmp), "cdc_wnet", wnet, "cdc-wnet-render")
        if svg is not None:
            nets = re.findall(r'data-net="([^"]*)"', svg)
            dots = svg.count('data-role="junction"')
            if nets != ["x/nx/top", "x/nx/top"] or dots != 1:
                FAILURES.append(f"[cdc-face] a walled net should stay one tree on x's "
                                f"top face, nets {nets}, {dots} junctions")

        # Taking a face back can cost another wire its path. Then the wider
        # re-route stands: in "p3" n2 -> n0 stays off its face without a
        # path, but only it, where taking its face back strands n1 -> n0 too.
        # In "p5" the narrower re-route would strand n3 -> n0 as well.
        p3 = {
            "domains": walled["domains"], "grid": {"gutter_x": 20, "gutter_y": 40},
            "blocks": [{"id": "n0", "label": "N0", "row": 1, "col": 2, "h": 130, "w": 300,
                        "domain": "a", "domain_b": "b", "cdc_side": "top"},
                       {"id": "n1", "label": "N1", "row": 0, "col": 0.5, "domain": "a", "h": 70},
                       {"id": "n2", "label": "N2", "row": 2, "col": 2.5, "domain": "b"}],
            "edges": [{"from": "n2", "to": "n0"}, {"from": "n1", "to": "n0"},
                      {"from": "n2", "to": "n1", "net": "nnn2"},
                      {"from": "n1", "to": "n2", "net": "nnn1"}, {"from": "n1", "to": "n0"}],
        }
        p5 = {
            "domains": walled["domains"], "grid": {"gutter_x": 30, "gutter_y": 40},
            "blocks": [{"id": "n0", "label": "N0", "row": 0, "col": 0.25, "h": 130,
                        "domain": "b", "domain_b": "a", "cdc_side": "bottom"},
                       {"id": "n1", "label": "N1", "row": 1.25, "col": 3, "h": 100,
                        "domain": "a", "domain_b": "b", "cdc_side": "right"},
                       {"id": "n2", "label": "N2", "row": 2.25, "col": 1, "h": 130,
                        "domain": "a", "external": True, "side": "left"},
                       {"id": "n3", "label": "N3", "row": 0, "col": 2, "domain": "a"},
                       {"id": "n4", "label": "N4", "row": 3, "col": 0, "domain": "a"},
                       {"id": "n5", "label": "N5", "row": 1, "col": 0, "domain": "b"}],
            "edges": [{"from": f, "to": t, **({"net": "nnn4"} if (f, t, i) == ("n4", "n3", 7) else {})}
                      for i, (f, t) in enumerate((
                          ("n3", "n0"), ("n4", "n0"), ("n5", "n0"), ("n4", "n1"), ("n1", "n3"),
                          ("n5", "n1"), ("n5", "n4"), ("n4", "n3"), ("n3", "n5"), ("n4", "n3"),
                          ("n4", "n5"), ("n0", "n2"), ("n0", "n3")))],
        }
        for name, spec_, want in (("p3", p3, "n2 -> n0"), ("p5", p5, "n4 -> n0, n5 -> n0")):
            svg, proc = _render_spec(Path(tmp), f"cdc_{name}", spec_, f"cdc-{name}-render")
            got = re.findall(r"no path at all for (.*?) - fell back", proc.stderr)
            if svg is not None and got != [want]:
                FAILURES.append(f"[cdc-face] {name}: wires without a path should be "
                                f"[{want!r}], got {got}")


def test_cdc_face_hints() -> None:
    """validate_spec scores `cdc_side` by the wires that go around the block,
    then by those that head straight at their neighbour: it names the side
    that avoids a wrap (CDC_ORIENTATION), every side on a tie, the wire no
    side can save (CDC_WRAP), and a hint onto the other clock's face
    (CDC_PORT_SIDE). Hand-drawn and direct wires are not scored."""
    validate_spec = _skill_module("validate_spec")

    def hints(spec):
        return [w for w in validate_spec.lint(spec) if w.startswith("CDC_")]

    # Fabric above and to the right: an AXI bar on top takes it straight in.
    spec = _cdc_face_spec()
    got = hints(spec)
    if len(got) != 1 or "Set 'cdc_side' to \"bottom\"." not in got[0]:
        FAILURES.append(f"[cdc-hint] diagonal fabric should ask for bottom, got {got}")
    spec["blocks"][1]["cdc_side"] = "bottom"
    if hints(spec):
        FAILURES.append(f"[cdc-hint] following the advice still warns: {hints(spec)}")

    # Fabric straight above, peripherals to the right, APB bar on the left:
    # the APB bar on the right or the AXI bar on top each serve one wire.
    tie = _cdc_face_spec()
    tie["blocks"][0].update(row=0, col=1)
    tie["blocks"][1]["cdc_side"] = "left"
    got = hints(tie)
    if len(got) != 1 or "Set 'cdc_side' to \"right\" or \"bottom\"" not in got[0]:
        FAILURES.append(f"[cdc-hint] tie should name both sides, got {got}")

    # Avoiding a wrap beats one more straight wire: with the a bar on the
    # right, two wires go straight but "l1" goes around; on the bottom none
    # goes around.
    fewer = {
        "domains": {"a": {"color": "#22C55E"}, "b": {"color": "#F59E0B"}},
        "blocks": [{"id": "x", "label": "X", "domain": "a", "domain_b": "b",
                    "row": 1, "col": 1, "cdc_side": "left"}] + [
            {"id": n, "label": n, "domain": "a", "row": r, "col": c}
            for n, r, c in (("r1", 1, 2), ("r2", 2, 3), ("l1", 1, 0))],
        "edges": [{"from": "x", "to": n} for n in ("r1", "r2", "l1")],
    }
    got = hints(fewer)
    if len(got) != 1 or "Set 'cdc_side' to \"top\"." not in got[0]:
        FAILURES.append(f"[cdc-hint] a side with no wrap should win, got {got}")

    # One clock's neighbours on all four sides: every face sends one around.
    ring = {
        "domains": {"a": {"color": "#22C55E"}, "b": {"color": "#F59E0B"}},
        "blocks": [{"id": "x", "label": "X", "domain": "a", "domain_b": "b",
                    "row": 1, "col": 1}] + [
            {"id": n, "label": n, "domain": "a", "row": r, "col": c}
            for n, r, c in (("l", 1, 0), ("r", 1, 2), ("t", 0, 1), ("b", 2, 1))],
        "edges": [{"from": "x", "to": n} for n in ("l", "r", "t", "b")],
    }
    got = hints(ring)
    if len(got) != 1 or not got[0].startswith('CDC_WRAP: the a wire to "r" lands on '
                                              'the left face of "x"') \
            or 'sits to the right' not in got[0]:
        FAILURES.append(f"[cdc-hint] a ring of one clock should give one CDC_WRAP, got {got}")

    # A hinted end is the author's call: not scored, and a hint across the
    # face (not onto the other clock's face) draws no CDC_PORT_SIDE. Scored,
    # the diagonal fabric would ask for "bottom".
    across = _cdc_face_spec()
    across["edges"][0]["to_side"] = "top"
    if hints(across):
        FAILURES.append(f"[cdc-hint] a wire with a side hint is not scored, got {hints(across)}")

    hinted = _cdc_face_spec()
    hinted["blocks"][0].update(row=2, col=0)
    hinted["edges"][0]["to_side"] = "right"
    got = hints(hinted)
    if len(got) != 1 or not got[0].startswith('CDC_PORT_SIDE: to_side "right"'):
        FAILURES.append(f"[cdc-hint] hint onto the apb face should warn, got {got}")

    good = _cdc_face_spec()
    good["blocks"][0].update(row=2, col=0)
    if hints(good):
        FAILURES.append(f"[cdc-hint] fabric on the axi side should not warn, got {hints(good)}")

    for route in ({"mode": "direct"}, {"points": [[1000, 100], [1000, 500]]}):
        drawn = _cdc_face_spec()
        drawn["edges"][0]["route"] = route
        if hints(drawn):
            FAILURES.append(f"[cdc-hint] a {route} wire is not pinned, got {hints(drawn)}")

    # Off-chip partner on the right canvas edge, sitting straight above: its
    # port faces left, so the wire arrives from the left, not the right.
    ext = {
        "domains": {"axi": {"color": "#22C55E"}, "ddr": {"color": "#8B5CF6"}},
        "blocks": [{"id": "c", "label": "Ctrl", "domain": "axi", "domain_b": "ddr",
                    "row": 1, "col": 1},
                   {"id": "pins", "label": "DDR4", "domain": "ddr", "external": True,
                    "side": "right", "row": 0, "col": 1}],
        "edges": [{"from": "c", "to": "pins"}],
    }
    got = hints(ext)
    if len(got) != 1 or "Set 'cdc_side' to \"left\" or \"top\"" not in got[0]:
        FAILURES.append(f"[cdc-hint] external partner above: expected left or top, got {got}")

    # The off-chip port, not the card, is where the wire arrives: the card
    # sits straight above, its left-facing port above and to the left.
    gridmodel = _skill_module("gridmodel")
    eg = gridmodel.grid_of(ext)
    where = gridmodel.where_from(eg, ext["blocks"][0], ext["blocks"][1])
    if where != "above and to the left":
        FAILURES.append(f"[cdc-hint] external port should sit above and to the left, got {where!r}")

    # Partners above, each over one half of the bridge: a face counts the
    # half its partner is over, so only "right" brings both wires in on
    # their own side ("left" sends both back across the block).
    halves = {
        "domains": {"axi": {"color": "#22C55E"}, "apb": {"color": "#F59E0B"}},
        "blocks": [{"id": "br", "label": "Bridge", "domain": "axi", "domain_b": "apb",
                    "row": 2, "col": 0.5, "cdc_side": "top"},
                   {"id": "fab", "label": "Fabric", "domain": "axi", "row": 0, "col": 0},
                   {"id": "per", "label": "Periph", "domain": "apb", "row": 0, "col": 1}],
        "edges": [{"from": "fab", "to": "br"}, {"from": "br", "to": "per"}],
    }
    got = hints(halves)
    if len(got) != 1 or "Set 'cdc_side' to \"right\"." not in got[0]:
        FAILURES.append(f"[cdc-hint] partners over each half should ask for right, got {got}")
    hg = gridmodel.grid_of(halves)
    br, fab, per = halves["blocks"]
    reach = {(o["id"], f): gridmodel.face_reach(hg, br, o, f)
             for o in (fab, per) for f in ("left", "right", "top", "bottom")}
    want = {("fab", "left"): 0.5, ("fab", "right"): -1, ("fab", "top"): 1,
            ("fab", "bottom"): -1, ("per", "left"): -1, ("per", "right"): 0.5}
    for key, value in want.items():
        if reach[key] != value:
            FAILURES.append(f"[cdc-hint] face_reach{key} = {reach[key]}, want {value}")
    # Doubling back around a corner counts against a side: on "top" the b
    # wire goes straight up but the a wire leaves the bottom face and comes
    # back up to "u"; on "right" neither wire doubles back.
    corner = {
        "domains": {"a": {"color": "#22C55E"}, "b": {"color": "#F59E0B"}},
        "blocks": [{"id": "x", "label": "X", "domain": "a", "domain_b": "b",
                    "row": 1, "col": 1, "cdc_side": "left"},
                   {"id": "t", "label": "T", "domain": "b", "row": 0, "col": 1},
                   {"id": "u", "label": "U", "domain": "a", "row": 0.75, "col": 0.25}],
        "edges": [{"from": "x", "to": "t"}, {"from": "u", "to": "x"}],
    }
    got = hints(corner)
    if len(got) != 1 or "Set 'cdc_side' to \"right\"." not in got[0]:
        FAILURES.append(f"[cdc-hint] a wire doubling back should rule out top, got {got}")
    # Fewer doubling back outranks more straight in: "top" sends two wires
    # straight in but doubles one back; "right" bends all three toward
    # their partners.
    order = {
        "domains": {"a": {"color": "#22C55E"}, "b": {"color": "#F59E0B"}},
        "blocks": [{"id": "x", "label": "X", "domain": "a", "domain_b": "b",
                    "row": 1, "col": 1, "cdc_side": "left"}] + [
            {"id": n, "label": n, "domain": d, "row": r, "col": c}
            for n, d, r, c in (("p", "a", 3, 0.5), ("q", "b", 0, 1.25),
                               ("u", "a", 0.75, 0.25))],
        "edges": [{"from": "x", "to": n} for n in ("p", "q", "u")],
    }
    got = hints(order)
    if len(got) != 1 or "Set 'cdc_side' to \"right\"." not in got[0]:
        FAILURES.append(f"[cdc-hint] fewer doubling back should beat more straight, got {got}")
    # A wire that only doubles back around a corner is no CDC_WRAP.
    half = {
        "domains": {"a": {"color": "#22C55E"}, "b": {"color": "#F59E0B"}},
        "blocks": [{"id": "x", "label": "X", "domain": "a", "domain_b": "b",
                    "row": 1, "col": 1},
                   {"id": "p", "label": "P", "domain": "b", "row": 3, "col": 0.75},
                   {"id": "u", "label": "U", "domain": "a", "row": 2.5, "col": 0}],
        "edges": [{"from": "x", "to": "p"}, {"from": "u", "to": "x"}],
    }
    if hints(half):
        FAILURES.append(f"[cdc-hint] doubling back is not going around, got {hints(half)}")
    # One CDC_WRAP per neighbour and face, however many wires join them.
    twice = json.loads(json.dumps(ring))
    twice["edges"] += [{"from": n, "to": "x"} for n in ("l", "r", "t", "b")]
    if len(hints(twice)) != 1 or not hints(twice)[0].startswith("CDC_WRAP"):
        FAILURES.append(f"[cdc-hint] two wires to one neighbour should warn once, got {hints(twice)}")
    # A partner centred above is level with both side faces.
    level = dict(fab, col=0.5)
    if gridmodel.face_reach(hg, br, level, "left") != 0:
        FAILURES.append("[cdc-hint] a centred partner should score 0 on a side face")
    # Over the far half but with its middle still on the block: doubles back.
    near = dict(fab, col=0.25)
    if gridmodel.face_reach(hg, br, near, "right") != -0.5:
        FAILURES.append("[cdc-hint] a partner over the far half should score -0.5")
    # Beside the bridge and riding high: toward the top face, away from the bottom.
    high = dict(fab, row=1.75, col=2)
    got = (gridmodel.face_reach(hg, br, high, "top"), gridmodel.face_reach(hg, br, high, "bottom"))
    if got != (0.5, -0.5):
        FAILURES.append(f"[cdc-hint] a partner level and high should score (0.5, -0.5), got {got}")
    # Touching counts as beyond: a block whose right edge is the next
    # column's left edge sends a wire straight into that column.
    wide = dict(br, col=0, row=0, w=hg["cell_w"] + hg["gutter_x"])
    beside = dict(fab, col=1, row=0)
    if gridmodel.face_reach(hg, wide, beside, "right") != 1:
        FAILURES.append("[cdc-hint] an abutting neighbour should lie beyond the face")

    # lint() never raises, even on a spec validate() would reject.
    for broken in ({"grid": "x"}, {"blocks": [{"w": "big"}]},
                   {"blocks": [{}, {"domain": ["axi"]}]},
                   {"blocks": [{}, {"cdc_side": ["left"]}]},
                   {"blocks": [{"external": True, "side": ["top"]}]},
                   {"edges": [{"from": ["ic"]}]}, {"edges": [{"to": ["br"]}]}):
        bad = _cdc_face_spec()
        if "grid" in broken:
            bad["grid"] = broken["grid"]
        for key in ("blocks", "edges"):
            for item, extra in zip(bad[key], broken.get(key, []), strict=False):
                item.update(extra)
        try:
            validate_spec.lint(bad)
        except Exception as exc:  # noqa: BLE001
            FAILURES.append(f"[cdc-hint] lint raised {exc!r} on {broken}")


def _hue_sat(color: str) -> tuple:
    h = color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    hue, _light, sat = colorsys.rgb_to_hls(r, g, b)
    return hue, sat


def test_accent_keeps_hue() -> None:
    """An accent keeps the hue the spec gave it in both themes: pale role
    colours and pastel domain colours stay distinct hues instead of greying
    out, and a domain given only a border keeps that hue - for its bar and
    its lane tint - whichever theme draws it."""
    pale = {"r_blue": "#DBEAFE", "r_green": "#DCFCE7",
            "r_amber": "#FEF3C7", "r_purple": "#F3E8FF"}
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"pastel": {"color": "#BBDEFB"},
                        "red": {"border": "#B71C1C"}},
            "roles": {r: {"color": c} for r, c in pale.items()},
            "lanes": {"red": {"rows": [1]}},
            "blocks": [
                *({"id": r, "role": r, "row": 0, "col": i}
                  for i, r in enumerate(pale)),
                {"id": "p", "domain": "pastel", "row": 1, "col": 0},
                {"id": "q", "domain": "red", "row": 1, "col": 1},
            ],
            "edges": [],
        }
        spec_path = tmp / "hue.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="accent-hue-spec")
        for theme in ("light", "dark"):
            out = tmp / f"hue_{theme}.svg"
            run([PY, RENDER, "--theme", theme, str(spec_path), str(out)],
                label=f"accent-hue-render-{theme}")
            if not out.is_file():
                continue
            bars = {bid: v[0][1] for bid, v in _accent_bars(out).items()}
            sources = {**pale, "p": "#BBDEFB", "q": "#B71C1C"}
            for bid, src in sources.items():
                got = bars.get(bid)
                if got is None:
                    FAILURES.append(f"[accent-hue] {theme}: {bid} drew no bar")
                    continue
                (h0, _), (h1, s1) = _hue_sat(src), _hue_sat(got)
                drift = min(abs(h0 - h1), 1 - abs(h0 - h1))
                if drift > 0.03 or s1 < 0.4:
                    FAILURES.append(f"[accent-hue] {theme}: {bid} accent {got} lost the "
                                    f"hue of {src} (hue drift {drift:.3f}, sat {s1:.2f})")
            if len({bars.get(r) for r in pale}) != len(pale):
                FAILURES.append(f"[accent-hue] {theme}: role accents collide: "
                                f"{[bars.get(r) for r in pale]}")
            lane = next((e for e in ET.parse(out).getroot().iter()
                         if e.get("id") == "lane_red"), None)
            if lane is None or lane.get("fill", "").lower() != "#b71c1c":
                FAILURES.append(f"[accent-hue] {theme}: border-only lane tint is "
                                f"{None if lane is None else lane.get('fill')}, want #B71C1C")


def test_accent_bar_geometry() -> None:
    """Bars keep a real size on small blocks, and both validators keep a
    block's label off its own bars: validate_spec rejects a short crossing
    whose top/bottom bars would cross the text, and validate.py flags a bar
    under a label or a bar with no size in the SVG."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        small = {
            "legend": False,
            "domains": {"a": {}, "b": {}},
            "blocks": [
                {"id": "s20", "label": "s", "domain": "a", "h": 20, "row": 0, "col": 0},
                {"id": "c20", "label": "c", "domain": "a", "domain_b": "b",
                 "h": 20, "row": 0, "col": 1},
                {"id": "w30", "label": "w", "domain": "a", "domain_b": "b",
                 "cdc_side": "top", "w": 30, "row": 0, "col": 2},
            ],
            "edges": [],
        }
        spec_path = tmp / "small.json"
        out = tmp / "small.svg"
        spec_path.write_text(json.dumps(small), encoding="utf-8")
        run([PY, RENDER, str(spec_path), str(out)], label="accent-small-render")
        if out.is_file():
            bars = _accent_bars(out)
            for bid in ("s20", "c20", "w30"):
                got = bars.get(bid, [])
                if not got or any(bw <= 0 or bh <= 0 for *_x, bw, bh in got):
                    FAILURES.append(f"[accent-small] {bid}: bars {got} have no size")
            run([PY, VALIDATE, str(out)], label="accent-small-validate")

        short = {
            "domains": {"a": {}, "b": {}},
            "blocks": [{"id": "sync", "label": "cdc_sync", "sublabel": "2-flop",
                        "domain": "a", "domain_b": "b", "cdc_side": "top",
                        "h": 44, "row": 0, "col": 0}],
            "edges": [],
        }
        short_path = tmp / "short.json"
        short_path.write_text(json.dumps(short), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(short_path)], expect_rc=1,
                   label="accent-short-spec")
        if "domain bar on its top edge" not in proc.stdout + proc.stderr:
            FAILURES.append("[accent-short-spec] no bar/label collision reported: "
                            f"{(proc.stdout + proc.stderr).strip()[:300]}")

        # A label that just fits the block (LABEL_FIT_PAD) still reaches the
        # left bar, which sits inside that padding.
        gridmodel = _skill_module("gridmodel")
        geometry = _skill_module("geometry")
        wide = {"id": "wide", "label": "M" * 13, "domain": "a", "row": 0, "col": 0}
        (_t, font, bold, mono), = gridmodel.block_label_layout(wide)
        wide["w"] = math.ceil(geometry.text_box_width(wide["label"], font, bold=bold,
                                                      mono=mono) + 12)
        wide_path = tmp / "wide.json"
        wide_path.write_text(json.dumps({"domains": {"a": {}}, "blocks": [wide],
                                         "edges": []}), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(wide_path)], expect_rc=1,
                   label="accent-wide-spec")
        said = proc.stdout + proc.stderr
        if "domain bar on its left edge" not in said or "but the block is only" in said:
            FAILURES.append("[accent-wide-spec] a label at the fit limit was not "
                            f"stopped by the left bar alone: {said.strip()[:300]}")

        plain = {"domains": {"a": {}},
                 "blocks": [{"id": "blk", "label": "block", "domain": "a",
                             "row": 0, "col": 0}],
                 "edges": []}
        plain_path = tmp / "plain.json"
        plain_svg = tmp / "plain.svg"
        plain_path.write_text(json.dumps(plain), encoding="utf-8")
        run([PY, RENDER, str(plain_path), str(plain_svg)], label="accent-plain-render")
        if not plain_svg.is_file():
            return
        svg = plain_svg.read_text(encoding="utf-8")
        bar = re.search(r'<rect x="(\d+)" y="(\d+)" width="4" height="(\d+)"[^>]*'
                        r'data-role="accent"', svg)
        if bar is None:
            FAILURES.append("[accent-validate] no accent bar in the plain render")
            return
        for code, edited in (
            ("ACCENT_TEXT", svg.replace(bar.group(0),
                                        bar.group(0).replace(f'x="{bar.group(1)}"',
                                                             f'x="{int(bar.group(1)) + 108}"'))),
            ("ACCENT_SIZE", svg.replace(bar.group(0),
                                        bar.group(0).replace(f'height="{bar.group(3)}"',
                                                             'height="-4"'))),
        ):
            bad = tmp / f"{code}.svg"
            bad.write_text(edited, encoding="utf-8")
            proc = run([PY, VALIDATE, str(bad)], expect_rc=1, label=f"accent-validate-{code}")
            if f"{code}:" not in proc.stdout:
                FAILURES.append(f"[accent-validate] {code} not reported: "
                                f"{proc.stdout.strip()[:300]}")


def test_bus_kinds_distinct() -> None:
    """With no hue on wires, the head tells the buses apart: AXI-MM solid,
    AXI-Lite an open triangle, AXI-Stream an open chevron. TileLink shares
    AXI-MM's head, so a TileLink edge given only a width is labelled TL. A
    width that already names its bus keeps no extra prefix, even with a digit
    or hyphen run on ("TL32b", "AXI-MM-64b") or after a hyphen ("x-TL"); one
    where a letter runs on ("TLB", "AXI-SG" for AXI-Stream) or a digit comes
    first ("8TL") does."""
    render = _skill_module("render")
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        kinds = ("axi-mm", "axi-lite", "axi-stream", "tilelink")
        spec = {
            "legend": False,
            "domains": {"a": {}},
            "blocks": [
                *({"id": f"s{i}", "domain": "a", "row": i, "col": 0} for i in range(5)),
                *({"id": f"d{i}", "domain": "a", "row": i, "col": 1} for i in range(5)),
            ],
            "edges": [
                *({"from": f"s{i}", "to": f"d{i}", "kind": k, "width": 32}
                  for i, k in enumerate(kinds)),
                {"from": "s4", "to": "d4", "kind": "tilelink", "width": "TL-UL 32b"},
                {"from": "d4", "to": "s4", "kind": "tilelink", "width": "I TL-UL"},
                {"from": "d3", "to": "s3", "kind": "tilelink", "width": "CTL 8b"},
                {"from": "d2", "to": "s2", "kind": "axi-stream", "width": "64b AXI-Stream"},
                {"from": "d1", "to": "s1", "kind": "axi-stream", "width": "AXI-SG 64b"},
                {"from": "s1", "to": "d0", "kind": "axi-mm", "width": "AXI-MM-64b"},
                {"from": "s0", "to": "d1", "kind": "tilelink", "width": "TL32b"},
                {"from": "s2", "to": "d3", "kind": "axi-stream", "width": "AXI-Stream-64"},
                {"from": "d0", "to": "s0", "kind": "tilelink", "width": "32b TileLink"},
                {"from": "s3", "to": "d4", "kind": "tilelink", "width": "TLB miss"},
                {"from": "s1", "to": "d2", "kind": "tilelink", "width": "8TL"},
                {"from": "d3", "to": "s4", "kind": "tilelink", "width": "x-TL"},
            ],
        }
        spec_path = tmp / "kinds.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        for theme in ("light", "dark"):
            out = tmp / f"kinds_{theme}.svg"
            run([PY, RENDER, "--theme", theme, str(spec_path), str(out)],
                label=f"kinds-render-{theme}")
            if not out.is_file():
                continue
            root = ET.parse(out).getroot()
            heads = {}
            for m in root.iter():
                if _localname(m.tag) == "marker":
                    p = next(c for c in m.iter() if _localname(c.tag) == "path")
                    heads[m.get("id")] = (p.get("d"), p.get("fill"))
            attrs = render.kind_attrs_for(render.THEMES[theme])
            drawn = {k: heads.get(attrs[k]["marker"]) for k in ("axi-mm", "axi-lite",
                                                                "axi-stream")}
            if len(set(drawn.values())) != 3:
                FAILURES.append(f"[kinds] {theme}: bus heads not distinct: {drawn}")
            if drawn["axi-stream"] and drawn["axi-stream"][1] != "none":
                FAILURES.append(f"[kinds] {theme}: AXI-Stream head is not open: "
                                f"{drawn['axi-stream']}")
            # Every head's tip, stroke included, lands on refX - the wire's
            # end on the block edge - so no head stops short and leaves a
            # stub of wire showing, and none pokes into the block. A stroked
            # head joins round, or a miter would overshoot the tip.
            for m in root.iter():
                if _localname(m.tag) != "marker":
                    continue
                p = next(c for c in m.iter() if _localname(c.tag) == "path")
                xs = [float(v) for v in re.findall(r"[ML]\s*(-?[\d.]+)\s*,", p.get("d"))]
                stroke = float(p.get("stroke-width", 0)) if p.get("stroke") else 0.0
                tip = max(xs) + stroke / 2
                if abs(tip - float(m.get("refX"))) > 0.05:
                    FAILURES.append(f"[kinds] {theme}: {m.get('id')} tip at {tip:.2f}, "
                                    f"wire ends at {m.get('refX')}")
                if stroke and p.get("stroke-linejoin") != "round":
                    FAILURES.append(f"[kinds] {theme}: {m.get('id')} stroked head "
                                    "without a round join")
            texts = [e.text for e in root.iter() if e.get("data-role") == "edge-label"]
            for want in ("TL 32b", "TL-UL 32b", "I TL-UL", "TL CTL 8b", "AXI-S 32b",
                         "64b AXI-Stream", "AXI-S AXI-SG 64b", "32b TileLink",
                         "TL TLB miss", "AXI-MM-64b", "TL32b", "AXI-Stream-64",
                         "TL 8TL", "x-TL"):
                if want not in texts:
                    FAILURES.append(f"[kinds] {theme}: no {want!r} label in {texts}")


def test_validators_agree_on_narrow_labels() -> None:
    """validate_spec and validate.py box a label at the same width, so a
    one-glyph label in a narrow crossing block that validate_spec accepts is
    not then flagged by validate.py: "i" is narrower than the minimum box both
    use. (validate.py allows 1px for rounding, so near the limit it may pass
    what validate_spec rejects; the other way round is the bug.)"""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        verdicts = {}
        for w in (22, 24, 26, 28, 30):
            spec = {"legend": False,
                    "domains": {"a": {"color": "#42A5F5"}, "b": {"color": "#66BB6A"}},
                    "blocks": [{"id": "n", "label": "i", "domain": "a",
                                "domain_b": "b", "w": w, "row": 0, "col": 0}],
                    "edges": []}
            spec_path = tmp / f"narrow{w}.json"
            out = tmp / f"narrow{w}.svg"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            spec_ok = subprocess.run([PY, VALIDATE_SPEC, str(spec_path)],
                                     capture_output=True, text=True, check=False).returncode == 0
            run([PY, RENDER, "--skip-spec-check", str(spec_path), str(out)],
                label=f"narrow-render-{w}")
            if not out.is_file():
                continue
            proc = subprocess.run([PY, VALIDATE, str(out)], capture_output=True, text=True,
                                  check=False)
            svg_ok = "ACCENT_TEXT" not in proc.stdout
            verdicts[w] = (spec_ok, svg_ok)
            if spec_ok and not svg_ok:
                FAILURES.append(f"[narrow] w={w}: validate_spec "
                                f"{'passes' if spec_ok else 'rejects'} the label, "
                                f"validate.py {'passes' if svg_ok else 'flags'} it")
        if {(True, True), (False, False)} - set(verdicts.values()):
            FAILURES.append(f"[narrow] widths 22..30 did not straddle the limit: {verdicts}")


def test_short_hex_skip_spec_check() -> None:
    """--skip-spec-check lets a #RGB colour reach the renderer; it renders,
    and the accent is that colour expanded, not a crash. A named colour
    ("red") on a domain, role or band is drawn as the same grey it is
    measured as, so a lane tint and its bar agree; an empty one takes the
    default; a table entry that is not an object is dropped with a warning."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {"domains": {"a": {"color": "#c00"}},
                "blocks": [{"id": "x", "domain": "a", "row": 0, "col": 0}],
                "edges": []}
        spec_path = tmp / "abc.json"
        out = tmp / "abc.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, RENDER, "--skip-spec-check", str(spec_path), str(out)],
            label="short-hex-render")
        if out.is_file():
            if b"\r" in out.read_bytes():
                FAILURES.append("[short-hex] render wrote CR line endings; SVGs are "
                                "LF on every OS")
            fills = [f for v in _accent_bars(out).values() for _s, f, *_ in v]
            if fills != ["#cc0000"]:
                FAILURES.append(f"[short-hex] accent {fills}, want ['#cc0000']")

        render = _skill_module("render")
        named = {"domains": {"r": {"color": "red"}},
                 "lanes": {"r": {"rows": [0]}},
                 "roles": {"cpu": {"color": "blue"}},
                 "bands": {"nb": {"rows": [0], "color": "green", "label": ""},
                           "eb": {"rows": [0], "color": "", "label": ""}},
                 "blocks": [{"id": "x", "domain": "r", "row": 0, "col": 0},
                            {"id": "y", "role": "cpu", "row": 0, "col": 1}],
                 "edges": []}
        named_path = tmp / "named.json"
        named_svg = tmp / "named.svg"
        named_path.write_text(json.dumps(named), encoding="utf-8")
        proc = run([PY, RENDER, "--skip-spec-check", str(named_path), str(named_svg)],
                   label="named-colour-render")
        if "'red' is not a #RGB or #RRGGBB colour" not in proc.stderr:
            FAILURES.append(f"[named-colour] no warning: {proc.stderr.strip()[:300]}")
        if named_svg.is_file():
            grey = render._hex(render.UNPARSED_COLOR)
            root = ET.parse(named_svg).getroot()
            fills = {e.get("id"): e.get("fill") for e in root.iter() if e.get("id")}
            bars = {k: [f for _s, f, *_ in v] for k, v in _accent_bars(named_svg).items()}
            want_bar = render.ensure_contrast(grey, render.THEMES["light"]["card"])
            if (fills.get("lane_r") != grey or fills.get("band_nb") != grey
                    or bars != {"x": [want_bar], "y": [want_bar]}):
                FAILURES.append(f"[named-colour] lane {fills.get('lane_r')}, band "
                                f"{fills.get('band_nb')}, bars {bars}: want lane, band "
                                f"and both bars drawn from {grey}")
            if fills.get("band_eb") != "#64748b":
                FAILURES.append(f"[named-colour] empty band colour drawn as "
                                f"fill={fills.get('band_eb')!r}, not the band default "
                                f"#64748b")

        odd = {"domains": {"a": "red", "b": {}}, "lanes": ["b"],
               "blocks": [{"id": "x", "domain": "b", "row": 0, "col": 0}], "edges": []}
        odd_path = tmp / "odd.json"
        odd_path.write_text(json.dumps(odd), encoding="utf-8")
        proc = run([PY, RENDER, "--skip-spec-check", str(odd_path), str(tmp / "odd.svg")],
                   label="non-object-entries-render")
        if "domain 'a' is not an object" not in proc.stderr:
            FAILURES.append(f"[non-object] no warning: {proc.stderr.strip()[:300]}")

        # Whole tables that are null or not objects, and entries that are
        # not objects in each table, are dropped with a warning in every
        # theme; auto used to crash summarising a table the copies had fixed.
        sections = ("domains", "roles", "bands", "lanes")
        junk = {
            "null": ({k: None for k in sections}, ["domains is not an object"]),
            "scalar": (dict(zip(sections, (5, "abc", True, 7))),
                       [f"{k} is not an object" for k in sections]),
            "entries": ({"domains": {"a": 1}, "roles": {"r": 1}, "bands": {"b": "x"},
                         "lanes": {"a": None}},
                        ["domain 'a' is not", "role 'r' is not", "band 'b' is not",
                         "lane 'a' is not"]),
        }
        # validate_spec reads a null roles/bands/lanes table as an absent
        # one, so only the null domains table (which it rejects) warns.
        for name, (tables, warnings) in junk.items():
            jspec = {**tables, "blocks": [{"id": "x", "row": 0, "col": 0}], "edges": []}
            jpath = tmp / f"junk_{name}.json"
            jpath.write_text(json.dumps(jspec), encoding="utf-8")
            for theme in ("light", "auto"):
                proc = run([PY, RENDER, "--skip-spec-check", "--theme", theme, str(jpath),
                            str(tmp / f"junk_{name}_{theme}.svg")],
                           label=f"junk-tables-{name}-{theme}")
                missing = [w for w in warnings if w not in proc.stderr]
                quiet = [k for k in sections[1:] if name == "null"
                         and f"{k} is not an object" in proc.stderr]
                if quiet:
                    FAILURES.append(f"[non-object] {name} {theme}: warned about null "
                                    f"{quiet}, which validate_spec accepts: "
                                    f"{proc.stderr.strip()[:300]}")
                if missing:
                    FAILURES.append(f"[non-object] {name} {theme}: no warning {missing}: "
                                    f"{proc.stderr.strip()[:300]}")


def test_multiline_block_labels_render() -> None:
    """Blocks can supply compact explicit label lines instead of label+sublabel."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {
                    "id": "x",
                    "domain": "d",
                    "row": 0,
                    "col": 0,
                    "lines": ["Main TL-UL", "Xbar", "system fabric"],
                }
            ],
            "edges": [],
        }
        spec_path = tmp / "lines.json"
        out = tmp / "lines.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="lines-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="lines-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            for needle in ("Main TL-UL", "Xbar", "system fabric"):
                if needle not in svg:
                    FAILURES.append(f"[lines-render] missing {needle!r}")
            run([PY, VALIDATE, str(out)], label="lines-validate")


def test_renderer_soc_sample() -> None:
    """The bundled full-SoC sample renders and validates clean in both themes."""
    with _tmpdir() as tmp:
        out_light = Path(tmp) / "soc.svg"
        out_dark = Path(tmp) / "soc_dark.svg"
        run([PY, VALIDATE_SPEC, "test_spec_soc.json"], label="soc-sample-spec")
        run([PY, RENDER, "test_spec_soc.json", str(out_light)],
            label="soc-sample-light")
        if out_light.is_file():
            _assert_rendered_spec_content(out_light, "test_spec_soc.json", "soc-sample-light-content")
            run([PY, VALIDATE, str(out_light)], label="soc-sample-light-validate")
        run([PY, RENDER, "--theme", "dark", "test_spec_soc.json", str(out_dark)],
            label="soc-sample-dark")
        if out_dark.is_file():
            _assert_rendered_spec_content(out_dark, "test_spec_soc.json", "soc-sample-dark-content")
            run([PY, VALIDATE, str(out_dark)], label="soc-sample-dark-validate")


def test_renderer_mjpeg_sample() -> None:
    """The mjpegZero sample: auto theme, roles, a control net with two trunks."""
    with _tmpdir() as tmp:
        out = Path(tmp) / "mjpeg.svg"
        proc = run([PY, VALIDATE_SPEC, "test_spec_mjpeg.json"], label="mjpeg-sample-spec")
        if "WARN" in proc.stdout:
            FAILURES.append(f"[mjpeg-sample-spec] unexpected hints: {proc.stdout!r}")
        run([PY, RENDER, "test_spec_mjpeg.json", str(out)], label="mjpeg-sample-render")
        if not out.is_file():
            return
        _assert_rendered_spec_content(out, "test_spec_mjpeg.json", "mjpeg-sample-content")
        proc = run([PY, VALIDATE, str(out)], label="mjpeg-sample-validate")
        if "warning" in proc.stdout:
            FAILURES.append(f"[mjpeg-sample-validate] unexpected warnings: {proc.stdout!r}")
        svg = out.read_text(encoding="utf-8")
        members = re.findall(r'<path id="(edge_fsm_to_\w+)" d="M ([\d.]+),([\d.]+)[^"]*"'
                             r'[^>]*data-net="(fsm/seq/\w+)"', svg)
        if len(members) != 5:
            FAILURES.append(f"[mjpeg-sample] expected 5 net members, got {members}")
        # One shared source port per face: two trunks, top and bottom, and
        # each tree is its own net in the SVG.
        ports = {(x, y) for _, x, y, _ in members}
        if len(ports) != 2:
            FAILURES.append(f"[mjpeg-sample] net members should share 2 ports, got {ports}")
        trees = {net: {(x, y) for _, x, y, n in members if n == net}
                 for _, _, _, net in members}
        if sorted(trees) != ["fsm/seq/bottom", "fsm/seq/top"] or any(
                len(p) != 1 for p in trees.values()):
            FAILURES.append(f"[mjpeg-sample] expected one data-net per face, got {trees}")
        # Two members branch off the 3-wide bottom trunk, one off the top one.
        if svg.count('data-role="junction"') != 3:
            FAILURES.append("[mjpeg-sample] expected 3 junction dots")


def test_net_spec_rules() -> None:
    """A net shares one source and one kind; no dir:both, no hand routes."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "roles": {"r": {}},
            "blocks": [
                {"id": "c", "role": "r", "row": 0, "col": 1},
                {"id": "a", "role": "r", "row": 1, "col": 0},
                {"id": "b", "role": "r", "row": 1, "col": 2},
            ],
            "edges": [
                {"from": "c", "to": "a", "kind": "control", "net": "n"},
                {"from": "c", "to": "b", "kind": "generic", "net": "n", "dir": "both"},
                {"from": "c", "to": "b", "kind": "control", "net": "n",
                 "route": {"points": [[0, 0], [0, 10]]}},
                {"from": "c", "to": "a", "kind": "control", "net": ""},
            ],
        }
        path = tmp / "net_bad.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], expect_rc=1, label="net-rules")
        for needle in ("mixes kind 'generic' with 'control'",
                       "'dir: both' cannot be used on a net member",
                       "a net member cannot carry 'route.points'",
                       "'net' must be a non-empty string"):
            if needle not in proc.stdout:
                FAILURES.append(f"[net-rules] missing error {needle!r}: {proc.stdout!r}")


def test_renderer_opentitan_sample() -> None:
    """The bundled OpenTitan sample renders and validates clean in both themes."""
    with _tmpdir() as tmp:
        out_light = Path(tmp) / "opentitan.svg"
        out_dark = Path(tmp) / "opentitan_dark.svg"
        run([PY, VALIDATE_SPEC, "test_spec_opentitan.json"], label="opentitan-sample-spec")
        run([PY, RENDER, "test_spec_opentitan.json", str(out_light)],
            label="opentitan-sample-light")
        if out_light.is_file():
            _assert_rendered_spec_content(out_light, "test_spec_opentitan.json", "opentitan-sample-light-content")
            run([PY, VALIDATE, str(out_light)], label="opentitan-sample-light-validate")
        run([PY, RENDER, "--theme", "dark", "test_spec_opentitan.json", str(out_dark)],
            label="opentitan-sample-dark")
        if out_dark.is_file():
            _assert_rendered_spec_content(out_dark, "test_spec_opentitan.json", "opentitan-sample-dark-content")
            run([PY, VALIDATE, str(out_dark)], label="opentitan-sample-dark-validate")


def test_renderer_opentitan_depth2_sample() -> None:
    """The bundled OpenTitan depth-2 sample validates clean in both themes."""
    with _tmpdir() as tmp:
        out_light = Path(tmp) / "opentitan_depth2.svg"
        out_dark = Path(tmp) / "opentitan_depth2_dark.svg"
        run([PY, VALIDATE_SPEC, "test_spec_opentitan_depth2.json"],
            label="opentitan-depth2-sample-spec")
        run([PY, RENDER, "test_spec_opentitan_depth2.json", str(out_light)],
            label="opentitan-depth2-sample-light")
        if out_light.is_file():
            _assert_rendered_spec_content(
                out_light,
                "test_spec_opentitan_depth2.json",
                "opentitan-depth2-sample-light-content",
            )
            run([PY, VALIDATE, str(out_light)],
                label="opentitan-depth2-sample-light-validate")
        run([PY, RENDER, "--theme", "dark", "test_spec_opentitan_depth2.json", str(out_dark)],
            label="opentitan-depth2-sample-dark")
        if out_dark.is_file():
            _assert_rendered_spec_content(
                out_dark,
                "test_spec_opentitan_depth2.json",
                "opentitan-depth2-sample-dark-content",
            )
            run([PY, VALIDATE, str(out_dark)],
                label="opentitan-depth2-sample-dark-validate")


def test_renderer_lanes_sample() -> None:
    """The bundled lanes sample renders and validates clean in both themes."""
    with _tmpdir() as tmp:
        out_light = Path(tmp) / "lanes.svg"
        out_dark = Path(tmp) / "lanes_dark.svg"
        run([PY, VALIDATE_SPEC, "test_spec_lanes.json"], label="lanes-sample-spec")
        run([PY, RENDER, "test_spec_lanes.json", str(out_light)],
            label="lanes-sample-light")
        if out_light.is_file():
            _assert_rendered_spec_content(out_light, "test_spec_lanes.json", "lanes-sample-light-content")
            run([PY, VALIDATE, str(out_light)], label="lanes-sample-light-validate")
        run([PY, RENDER, "--theme", "dark", "test_spec_lanes.json", str(out_dark)],
            label="lanes-sample-dark")
        if out_dark.is_file():
            _assert_rendered_spec_content(out_dark, "test_spec_lanes.json", "lanes-sample-dark-content")
            run([PY, VALIDATE, str(out_dark)], label="lanes-sample-dark-validate")


def test_groups_render_and_skip_geometry() -> None:
    """A spec with `groups` and `group` block fields must validate, render a
    dashed `group_*` rect with a header label, and the SVG geometry validator
    must NOT treat the dashed container as a crossing-eligible block."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "title": "groups test",
            "groups": {"core": {"label": "core pipeline"}},
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "domain": "d", "row": 0, "col": 0, "group": "core"},
                {"id": "b", "domain": "d", "row": 0, "col": 1, "group": "core"},
                {"id": "c", "domain": "d", "row": 0, "col": 2, "group": "core"},
            ],
            "edges": [
                {"from": "a", "to": "b", "kind": "axi-mm", "width": 64},
                {"from": "b", "to": "c", "kind": "axi-mm", "width": 64},
            ],
        }
        spec_path = tmp / "groups.json"
        out = tmp / "groups.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="groups-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="groups-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            if 'id="group_core"' not in svg:
                FAILURES.append("[groups-render] missing group_core rect in SVG")
            if "CORE PIPELINE" not in svg:
                FAILURES.append("[groups-render] missing CORE PIPELINE label in SVG")
            if 'stroke-dasharray="6,4"' not in svg:
                FAILURES.append("[groups-render] group rect not dashed")
            run([PY, VALIDATE, str(out)], label="groups-validate")


def test_spec_validator_rejects_unknown_group_ref() -> None:
    """A block referencing a group that isn't declared must fail spec validation."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "groups": {"a": {}},
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [{"id": "x", "domain": "d", "row": 0, "col": 0, "group": "ghost"}],
            "edges": [],
        }
        _write_and_check(tmp, "bad_group.json", spec, 1, "spec-unknown-group-ref")


def test_renderer_depth2_sample() -> None:
    """The depth-2 sample spec must validate, render, and pass geometry checks
    in both themes. It's wider/taller than the depth-1 sample and exercises
    cross-row routing under tight lane assignment."""
    with _tmpdir() as tmp:
        out_light = Path(tmp) / "depth2.svg"
        out_dark = Path(tmp) / "depth2_dark.svg"
        run([PY, VALIDATE_SPEC, "test_spec_depth2.json"], label="depth2-spec")
        run([PY, RENDER, "test_spec_depth2.json", str(out_light)], label="depth2-light")
        if out_light.is_file():
            _assert_rendered_spec_content(out_light, "test_spec_depth2.json", "depth2-light-content")
            run([PY, VALIDATE, str(out_light)], label="depth2-light-validate")
        run([PY, RENDER, "--theme", "dark", "test_spec_depth2.json", str(out_dark)],
            label="depth2-dark")
        if out_dark.is_file():
            _assert_rendered_spec_content(out_dark, "test_spec_depth2.json", "depth2-dark-content")
            run([PY, VALIDATE, str(out_dark)], label="depth2-dark-validate")


def test_renderer_dark() -> None:
    with _tmpdir() as tmp:
        out = Path(tmp) / "out_dark.svg"
        run(
            [PY, RENDER, "--theme", "dark", "test_spec.json", str(out)],
            label="render-dark",
        )
        if out.is_file():
            _assert_rendered_spec_content(out, "test_spec.json", "render-dark-content")
            svg = out.read_text(encoding="utf-8")
            if 'fill="#1f2937" stroke="#4b5563"' in svg:
                FAILURES.append("[render-dark] edge label background should not render")
            run([PY, VALIDATE, str(out)], label="validate-dark-output")


def test_renderer_omits_unknown_clock_frequency() -> None:
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"axi": {"color": "#42A5F5"}},
            "blocks": [{"id": "a", "domain": "axi", "row": 0, "col": 0}],
            "edges": [],
        }
        spec_path = tmp / "unknown_freq.json"
        out = tmp / "unknown_freq.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="unknown-freq-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="unknown-freq-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            if "? MHz" in svg:
                FAILURES.append("[unknown-freq-render] rendered placeholder '? MHz'")
            if ">axi<" not in svg:
                FAILURES.append("[unknown-freq-render] missing plain domain label 'axi'")


def test_renderer_routes_same_row_reverse_edges_in_gutter() -> None:
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"axi": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "dst", "label": "Dst", "domain": "axi", "row": 0, "col": 0},
                {"id": "mid", "label": "Middle", "domain": "axi", "row": 0, "col": 1},
                {"id": "src", "label": "Src", "domain": "axi", "row": 0, "col": 2},
            ],
            "edges": [{"from": "src", "to": "dst", "kind": "generic", "width": 32}],
        }
        spec_path = tmp / "same_row_reverse.json"
        out = tmp / "same_row_reverse.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="same-row-reverse-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="same-row-reverse-render")
        if out.is_file():
            run([PY, VALIDATE, str(out)], label="same-row-reverse-validate")
            svg = out.read_text(encoding="utf-8")
            # The router is free to pick any clear channel; what matters is
            # that the wire goes *around* the block between its endpoints
            # rather than through it. Asserting exact waypoints here just
            # froze one router's arithmetic into the test suite.
            d = _path_d_for(svg, "edge_src_to_dst")
            if d is None:
                FAILURES.append("[same-row-reverse-render] no edge path")
            else:
                mid_rect = (376.0, 36.0, 596.0, 126.0)
                if any(_seg_hits_rect(seg, mid_rect)
                       for seg in _segments_from_d(d)):
                    FAILURES.append(
                        "[same-row-reverse-render] wire passes through the "
                        f"middle block: {d}"
                    )


def test_spec_validator_accepts_route_and_label() -> None:
    """Well-formed route/label objects must pass spec validation."""
    with _tmpdir() as tmp:
        good = Path(tmp) / "good_route_label.json"
        good.write_text(
            json.dumps({
                "domains": {"d": {"color": "#42A5F5"}},
                "blocks": [
                    {"id": "a", "domain": "d", "row": 0, "col": 0},
                    {"id": "b", "domain": "d", "row": 0, "col": 1},
                    {"id": "c", "domain": "d", "row": 1, "col": 1},
                ],
                "edges": [
                    {"from": "a", "to": "b", "kind": "generic",
                     "route": {"mode": "direct"},
                     "label": {"dx": -20, "dy": 10, "segment": 0, "t": 0.42}},
                    {"from": "a", "to": "c", "kind": "generic",
                     "route": {"points": [[10, 20], [30, 20], [30, 40]]}},
                ],
            }),
            encoding="utf-8",
        )
        run([PY, VALIDATE_SPEC, str(good)], label="spec-route-label-pass")


def test_spec_validator_rejects_bad_route_label() -> None:
    """Malformed route/label objects must fail spec validation."""
    cases = [
        ({"route": {"mode": "diagonal"}}, "spec-route-bad-mode"),
        ({"route": {"points": [[1, 2]]}}, "spec-route-too-few-points"),
        ({"route": {"points": [[1, 2], [3, "x"]]}}, "spec-route-non-numeric"),
        ({"route": {"unknown": 1}}, "spec-route-unknown-field"),
        ({"label": {"dx": "10"}}, "spec-label-bad-dx"),
        ({"label": {"segment": 1.5}}, "spec-label-bad-segment"),
        ({"label": {"t": 1.5}}, "spec-label-t-out-of-range"),
        ({"label": {"weird": 0}}, "spec-label-unknown-field"),
    ]
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        for extra, label in cases:
            spec = {
                "domains": {"d": {"color": "#42A5F5"}},
                "blocks": [
                    {"id": "a", "domain": "d", "row": 0, "col": 0},
                    {"id": "b", "domain": "d", "row": 0, "col": 1},
                ],
                "edges": [{"from": "a", "to": "b", "kind": "generic", **extra}],
            }
            _write_and_check(tmp, f"{label}.json", spec, 1, label)


def test_spec_validator_accepts_block_size_overrides() -> None:
    """Blocks may override the diagram-wide cell size with positive w/h ints."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        good = _spec_with(w=160, h=64)
        _write_and_check(tmp, "block_size_good.json", good, 0, "spec-block-size-good")
        bad_w = _spec_with(w=0)
        _write_and_check(tmp, "block_size_bad_w.json", bad_w, 1, "spec-block-size-bad-w")
        bad_h = _spec_with(h=True)
        _write_and_check(tmp, "block_size_bad_h.json", bad_h, 1, "spec-block-size-bad-h")


def test_renderer_honors_explicit_route_points() -> None:
    """When route.points is set, the rendered <path> must use those exact coords."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        pts = [[123, 234], [123, 456], [567, 456]]
        spec = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "domain": "d", "row": 0, "col": 2},
            ],
            "edges": [
                {"from": "a", "to": "b", "kind": "generic", "width": "bus",
                 "route": {"points": pts},
                 "label": {"dx": -20, "dy": 10}},
            ],
        }
        spec_path = tmp / "explicit_route.json"
        out = tmp / "explicit_route.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="explicit-route-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="explicit-route-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            expected = "M 123.0,234.0 L 123.0,456.0 L 567.0,456.0"
            if expected not in svg:
                FAILURES.append(
                    "[explicit-route-render] rendered <path> does not contain "
                    f"the explicit waypoints: missing '{expected}'"
                )


def test_renderer_honors_block_size_overrides() -> None:
    """A block-level w/h override changes only that block's rendered rect."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "small", "label": "Small", "domain": "d",
                 "row": 0, "col": 0, "w": 140, "h": 54},
                {"id": "normal", "label": "Normal", "domain": "d",
                 "row": 0, "col": 1},
            ],
            "edges": [{"from": "small", "to": "normal", "kind": "generic", "width": "bus"}],
        }
        spec_path = tmp / "block_size.json"
        out = tmp / "block_size.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="block-size-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="block-size-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            if 'id="small" x="36" y="36" width="140" height="54"' not in svg:
                FAILURES.append("[block-size-render] small rect did not use w=140 h=54")
            if 'id="normal" x="376" y="36" width="220" height="90"' not in svg:
                FAILURES.append("[block-size-render] normal rect did not keep grid size")
            run([PY, VALIDATE, str(out)], label="block-size-validate")


def _path_d_for(svg: str, edge_id: str):
    import re
    m = re.search(rf'id="{re.escape(edge_id)}" d="([^"]+)"', svg)
    return m.group(1) if m else None


def _seg_hits_rect(seg, rect) -> bool:
    """Does an orthogonal segment cross a rectangle's interior?"""
    (x1, y1), (x2, y2) = seg
    rx1, ry1, rx2, ry2 = rect
    lo_x, hi_x = sorted((x1, x2))
    lo_y, hi_y = sorted((y1, y2))
    return hi_x > rx1 and lo_x < rx2 and hi_y > ry1 and lo_y < ry2


def _segments_from_d(d: str):
    """Parse 'M x,y L x,y L x,y ...' into a list of ((x1,y1),(x2,y2)) segments."""
    import re
    nums = [float(n) for n in re.findall(r"-?\d+\.?\d*", d)]
    pts = list(zip(nums[0::2], nums[1::2]))
    return list(itertools.pairwise(pts))


def _rendered_text_bbox(svg: str, text: str):
    root = ET.fromstring(svg)
    for elem in root.iter():
        if _localname(elem.tag) != "text" or (elem.text or "").strip() != text:
            continue
        x = float(elem.get("x", 0))
        y = float(elem.get("y", 0))
        font = float(elem.get("font-size", 12))
        width = max(len(text) * font * 0.55, font * 0.6)
        if elem.get("text-anchor") == "middle":
            x -= width / 2
        return (x, y - font * 0.85, x + width, y + font * 0.15)
    return None


def test_renderer_offsets_vertical_edge_labels_from_wire() -> None:
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "top", "domain": "d", "row": 0, "col": 0},
                {"id": "bottom", "domain": "d", "row": 1, "col": 0},
            ],
            "edges": [{"from": "top", "to": "bottom", "kind": "generic", "width": "IRQ"}],
        }
        spec_path = tmp / "vertical-label.json"
        out = tmp / "vertical-label.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="vertical-label-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="vertical-label-render")
        run([PY, VALIDATE, str(out)], label="vertical-label-validate")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            d = _path_d_for(svg, "edge_top_to_bottom")
            bbox = _rendered_text_bbox(svg, "IRQ")
            if d is None or bbox is None:
                FAILURES.append("[vertical-label] missing rendered edge or label")
                return
            if 'id="edge-label-clearance"' not in svg:
                FAILURES.append("[vertical-label] missing edge-label clearance mask")
            if 'mask="url(#edge-label-clearance)"' not in svg:
                FAILURES.append("[vertical-label] edge path does not use clearance mask")
            vertical = [
                (x1, y1, y2)
                for (x1, y1), (x2, y2) in _segments_from_d(d)
                if abs(x1 - x2) < 1e-6
            ]
            if not vertical:
                FAILURES.append("[vertical-label] expected a vertical edge segment")
                return
            vx, _, _ = max(vertical, key=lambda seg: abs(seg[2] - seg[1]))
            if bbox[0] - vx < 8:
                FAILURES.append("[vertical-label] label overlaps vertical edge wire")


def test_renderer_lane_assignment_ignores_edge_order() -> None:
    """Reordering edge entries should not move endpoints or lane offsets."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        base = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "domain": "d", "row": 1, "col": 0},
                {"id": "c", "domain": "d", "row": 0, "col": 2},
                {"id": "d", "domain": "d", "row": 1, "col": 2},
            ],
            "edges": [
                {"from": "a", "to": "d", "kind": "generic", "width": "bus"},
                {"from": "b", "to": "c", "kind": "generic", "width": "bus"},
            ],
        }
        rev = json.loads(json.dumps(base))
        rev["edges"] = list(reversed(rev["edges"]))
        paths_by_spec = []
        for name, spec in (("base", base), ("rev", rev)):
            spec_path = tmp / f"{name}.json"
            out = tmp / f"{name}.svg"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            run([PY, VALIDATE_SPEC, str(spec_path)], label=f"lane-order-{name}-spec")
            run([PY, RENDER, str(spec_path), str(out)], label=f"lane-order-{name}-render")
            svg = out.read_text(encoding="utf-8")
            paths_by_spec.append({
                f'edge_{e["from"]}_to_{e["to"]}': _path_d_for(svg, f'edge_{e["from"]}_to_{e["to"]}')
                for e in base["edges"]
            })
        if paths_by_spec[0] != paths_by_spec[1]:
            FAILURES.append(
                f"[lane-order] edge order changed routing: {paths_by_spec!r}"
            )


def test_renderer_direct_mode_is_orthogonal() -> None:
    """route.mode='direct' must never emit a diagonal segment, even between
    blocks at different rows and columns."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "domain": "d", "row": 1, "col": 1},
            ],
            "edges": [
                {"from": "a", "to": "b", "kind": "generic", "width": "x",
                 "route": {"mode": "direct"}},
            ],
        }
        spec_path = tmp / "direct.json"
        out = tmp / "direct.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="direct-route-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="direct-route-render")
        run([PY, VALIDATE, str(out)], label="direct-route-validate")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            d = _path_d_for(svg, "edge_a_to_b")
            if d is None:
                FAILURES.append("[direct-route-render] could not find edge path")
            else:
                for (x1, y1), (x2, y2) in _segments_from_d(d):
                    if abs(x1 - x2) > 0.5 and abs(y1 - y2) > 0.5:
                        FAILURES.append(
                            f"[direct-route-render] diagonal segment "
                            f"({x1},{y1})->({x2},{y2}) in path: {d!r}"
                        )
                        break


def test_spec_validator_rejects_diagonal_route_points() -> None:
    """route.points must be axis-aligned pairwise; diagonals are banned."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "domain": "d", "row": 0, "col": 1},
            ],
            "edges": [
                {"from": "a", "to": "b", "kind": "generic",
                 "route": {"points": [[10, 20], [30, 40]]}},
            ],
        }
        _write_and_check(tmp, "diag.json", spec, 1, "spec-route-diagonal")


def test_validator_flags_diagonal_segment_in_svg() -> None:
    """A hand-crafted SVG with a diagonal arrow must trigger DIAGONAL."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200" '
            'viewBox="0 0 400 200">\n'
            '  <rect id="a" x="10"  y="10"  width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <rect id="b" x="300" y="140" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <path id="diag" d="M 90,30 L 300,160" stroke="#000" '
            'stroke-width="2" fill="none"/>\n'
            '</svg>\n'
        )
        out = tmp / "diag.svg"
        out.write_text(svg, encoding="utf-8")
        # BITWIDTH also fires, and the diagonal enters/exits both blocks without
        # perpendicular stubs; total = 4.
        proc = run([PY, VALIDATE, str(out)], expect_rc=1, label="validate-diagonal")
        if "DIAGONAL" not in proc.stdout:
            FAILURES.append(
                f"[validate-diagonal] expected DIAGONAL in report, "
                f"got: {proc.stdout.strip()!r}"
            )


def test_validator_flags_tangential_block_exit() -> None:
    """A block-attached arrow must leave perpendicular to the touched side."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="160" '
            'viewBox="0 0 420 160">\n'
            '  <rect id="a" x="10"  y="10" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <rect id="b" x="300" y="70" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <path id="bad_port" d="M 90,30 L 90,90 L 300,90" stroke="#000" '
            'stroke-width="2" fill="none"/>\n'
            '  <text x="195" y="86" text-anchor="middle" font-size="12">label</text>\n'
            '</svg>\n'
        )
        out = tmp / "bad_port.svg"
        out.write_text(svg, encoding="utf-8")
        proc = run([PY, VALIDATE, str(out)], expect_rc=1, label="validate-perpendicular")
        if "PERPENDICULAR" not in proc.stdout:
            FAILURES.append(
                f"[validate-perpendicular] expected PERPENDICULAR in report, "
                f"got: {proc.stdout.strip()!r}"
            )


def test_validator_reports_perpendicular_on_named_endpoint_block() -> None:
    """Shared endpoints should diagnose the actual edge block, not a neighbor."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="160" '
            'viewBox="0 0 420 160">\n'
            '  <rect id="neighbor" x="90" y="20" width="50" height="80" fill="#66BB6A" '
            'stroke="#1B5E20"/>\n'
            '  <rect id="src" x="10" y="40" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <rect id="dst" x="300" y="80" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <path id="edge_src_to_dst" d="M 90,60 L 90,100 L 300,100" stroke="#000" '
            'stroke-width="2" fill="none"/>\n'
            '  <text x="195" y="96" text-anchor="middle" font-size="12">bus</text>\n'
            '</svg>\n'
        )
        out = tmp / "wrong_block.svg"
        out.write_text(svg, encoding="utf-8")
        proc = run([PY, VALIDATE, str(out)], expect_rc=1, label="validate-perpendicular-named-block")
        if "PERPENDICULAR" not in proc.stdout or "block 'src'" not in proc.stdout:
            FAILURES.append(
                f"[validate-perpendicular-named-block] expected src PERPENDICULAR, "
                f"got: {proc.stdout.strip()!r}"
            )
        if "block 'neighbor'" in proc.stdout:
            FAILURES.append(
                f"[validate-perpendicular-named-block] diagnosed neighbor, "
                f"got: {proc.stdout.strip()!r}"
            )


def test_validator_flags_floating_endpoint() -> None:
    """An arrow endpoint must sit exactly on a block boundary."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="120" '
            'viewBox="0 0 420 120">\n'
            '  <rect id="a" x="10" y="40" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <rect id="b" x="300" y="40" width="80" height="40" fill="#66BB6A" '
            'stroke="#1B5E20"/>\n'
            '  <path id="floating" d="M 90,60 L 250,60" stroke="#000" '
            'stroke-width="2" fill="none"/>\n'
            '  <text x="170" y="56" text-anchor="middle" font-size="12">bus</text>\n'
            '</svg>\n'
        )
        out = tmp / "floating.svg"
        out.write_text(svg, encoding="utf-8")
        proc = run([PY, VALIDATE, str(out)], expect_rc=1, label="validate-floating-endpoint")
        if "ENDPOINT" not in proc.stdout:
            FAILURES.append(
                f"[validate-floating-endpoint] expected ENDPOINT in report, "
                f"got: {proc.stdout.strip()!r}"
            )


def test_validator_flags_overlapping_arrow_segments() -> None:
    """Two arrows must not share the exact same visible route segment."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="120" '
            'viewBox="0 0 420 120">\n'
            '  <rect id="a" x="10" y="40" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <rect id="b" x="300" y="40" width="80" height="40" fill="#66BB6A" '
            'stroke="#1B5E20"/>\n'
            '  <path id="first" d="M 90,60 L 300,60" stroke="#000" '
            'stroke-width="2" fill="none"/>\n'
            '  <path id="second" d="M 90,60 L 300,60" stroke="#00796B" '
            'stroke-width="2" fill="none"/>\n'
            '  <text x="195" y="56" text-anchor="middle" font-size="12">32b</text>\n'
            '</svg>\n'
        )
        out = tmp / "arrow_overlap.svg"
        out.write_text(svg, encoding="utf-8")
        proc = run([PY, VALIDATE, str(out)], expect_rc=1, label="validate-arrow-overlap")
        if "OVERLAP" not in proc.stdout:
            FAILURES.append(
                f"[validate-arrow-overlap] expected OVERLAP in report, "
                f"got: {proc.stdout.strip()!r}"
            )


def test_validator_flags_unnecessary_loop() -> None:
    """A U-shaped route is a loop when a clear direct segment exists."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="140" '
            'viewBox="0 0 420 140">\n'
            '  <rect id="a" x="10"  y="40" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <rect id="b" x="300" y="40" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <path id="loop" d="M 90,60 L 120,60 L 120,100 L 270,100 L 270,60 L 300,60" '
            'stroke="#000" stroke-width="2" fill="none"/>\n'
            '  <text x="195" y="96" text-anchor="middle" font-size="12">bus</text>\n'
            '</svg>\n'
        )
        out = tmp / "loop.svg"
        out.write_text(svg, encoding="utf-8")
        proc = run([PY, VALIDATE, str(out)], expect_rc=1, label="validate-loop")
        if "LOOP" not in proc.stdout:
            FAILURES.append(
                f"[validate-loop] expected LOOP in report, "
                f"got: {proc.stdout.strip()!r}"
            )


def test_validator_flags_overlapping_text() -> None:
    """Two visible labels drawn on top of each other must trigger TEXT_TEXT."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="120" '
            'viewBox="0 0 320 120">\n'
            '  <text x="20" y="40" font-size="16">secure services</text>\n'
            '  <text x="22" y="42" font-size="16">SECURE SERVICES</text>\n'
            '</svg>\n'
        )
        out = tmp / "text_overlap.svg"
        out.write_text(svg, encoding="utf-8")
        proc = run([PY, VALIDATE, str(out)], expect_rc=1, label="validate-text-text")
        if "TEXT_TEXT" not in proc.stdout:
            FAILURES.append(
                f"[validate-text-text] expected TEXT_TEXT in report, "
                f"got: {proc.stdout.strip()!r}"
            )


def test_validator_allows_detour_around_block() -> None:
    """A U-shaped route is allowed when a block blocks the direct segment."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="460" height="160" '
            'viewBox="0 0 460 160">\n'
            '  <rect id="a" x="10"  y="40" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <rect id="mid" x="180" y="35" width="80" height="50" fill="#66BB6A" '
            'stroke="#1B5E20"/>\n'
            '  <rect id="b" x="340" y="40" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <path id="detour" d="M 90,60 L 120,60 L 120,120 L 310,120 L 310,60 L 340,60" '
            'stroke="#000" stroke-width="2" fill="none"/>\n'
            '  <text x="215" y="116" text-anchor="middle" font-size="12">bus</text>\n'
            '</svg>\n'
        )
        out = tmp / "detour.svg"
        out.write_text(svg, encoding="utf-8")
        proc = run([PY, VALIDATE, str(out)], expect_rc=0, label="validate-detour")
        if "LOOP" in proc.stdout:
            FAILURES.append(
                f"[validate-detour] did not expect LOOP in report, "
                f"got: {proc.stdout.strip()!r}"
            )


def test_validator_allows_detour_around_text() -> None:
    """A dogleg is allowed when the direct route would pierce a label."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="140" '
            'viewBox="0 0 420 140">\n'
            '  <rect id="a" x="10"  y="40" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <rect id="b" x="300" y="40" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <text x="195" y="64" text-anchor="middle" font-size="12">reserved label</text>\n'
            '  <path id="detour" d="M 90,60 L 120,60 L 120,100 L 270,100 L 270,60 L 300,60" '
            'stroke="#000" stroke-width="2" fill="none"/>\n'
            '  <text x="195" y="96" text-anchor="middle" font-size="12">bus</text>\n'
            '</svg>\n'
        )
        out = tmp / "detour_text.svg"
        out.write_text(svg, encoding="utf-8")
        proc = run([PY, VALIDATE, str(out)], expect_rc=0, label="validate-detour-text")
        if "LOOP" in proc.stdout:
            FAILURES.append(
                f"[validate-detour-text] did not expect LOOP in report, "
                f"got: {proc.stdout.strip()!r}"
            )


def _skill_module(name: str):
    """Import one of the skill's modules in-process, for unit-level checks."""
    import importlib
    if str(SKILL_DIR) not in sys.path:
        sys.path.insert(0, str(SKILL_DIR))
    return importlib.import_module(name)


def _edge_label_xy(svg: str, edge_id: str):
    m = re.search(
        rf'data-role="edge-label" data-owner="{re.escape(edge_id)}" '
        r'x="([-\d.]+)" y="([-\d.]+)"',
        svg,
    )
    return (float(m.group(1)), float(m.group(2))) if m else None


def _render_spec(tmp: Path, name: str, spec: dict, label: str):
    """Render a spec; returns (svg text or None, completed process)."""
    spec_path = tmp / f"{name}.json"
    out = tmp / f"{name}.svg"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    proc = run([PY, RENDER, str(spec_path), str(out)], label=label)
    return (out.read_text(encoding="utf-8") if out.is_file() else None), proc


def test_malformed_lines_is_a_spec_error() -> None:
    """A non-list `lines` is reported, not a TypeError from the geometry pass."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        for bad in (True, 5):
            spec_path = tmp / "lines.json"
            out = tmp / "lines.svg"
            spec_path.write_text(json.dumps({
                "domains": {"d": {"color": "#42A5F5"}}, "edges": [],
                "blocks": [{"id": "a", "label": "A", "domain": "d",
                            "row": 0, "col": 0, "lines": bad}],
            }), encoding="utf-8")
            for tool, label in ((VALIDATE_SPEC, "lines-spec"), (RENDER, "lines-render")):
                args = [PY, tool, str(spec_path)] + ([str(out)] if tool == RENDER else [])
                proc = run(args, label=f"{label}-{bad}", expect_rc=1)
                if proc is None:
                    continue
                text = (proc.stdout or "") + (proc.stderr or "")
                if "Traceback" in text:
                    FAILURES.append(f"[{label}-{bad}] traceback instead of a spec error")
                elif "'lines' must be a non-empty list" not in text:
                    FAILURES.append(f"[{label}-{bad}] no 'lines' error reported: {text!r}")


def test_label_not_penalised_by_own_wire() -> None:
    """The edge's own wire must not count against its label's placement.

    all_segments and own_segments are built separately, so the exemption has
    to compare segments by value; by object identity it never matched."""
    render = _skill_module("render")
    host = ((0.0, 100.0), (200.0, 100.0))
    # A bend of the edge's own path runs through the midpoint candidates.
    own_bend = ((100.0, 40.0), (100.0, 160.0))
    all_segments = [tuple(map(tuple, host)), tuple(map(tuple, own_bend))]
    own_segments = [(host[0], host[1]), (own_bend[0], own_bend[1])]
    lx, ly = render.choose_edge_label_position(
        host, "h", 20.0, 15.0, [], all_segments, own_segments, [],
    )
    want = render.edge_label_candidates(host, "h", 20.0, 15.0)[0]
    if (lx, ly) != want:
        FAILURES.append(
            f"[label-own-wire] label moved off the midpoint to {(lx, ly)} "
            f"(expected {want}): its own wire was scored as an obstacle"
        )


def test_explicit_label_offsets_apply_on_both_axes() -> None:
    """`dy` moves a horizontal wire's label and `dx` a vertical one's."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)

        def spec(row_b, col_b, cfg):
            return {
                "legend": False,
                "domains": {"d": {"color": "#42A5F5"}},
                "blocks": [
                    {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                    {"id": "b", "label": "B", "domain": "d", "row": row_b, "col": col_b},
                ],
                "edges": [{"from": "a", "to": "b", "kind": "generic",
                           "width": 8, "label": cfg}],
            }

        for name, row_b, col_b, axis in (("h", 0, 2, 1), ("v", 2, 0, 0)):
            base_svg, _ = _render_spec(tmp, f"off-{name}0", spec(row_b, col_b, {"dx": 0}),
                                       f"label-offset-{name}-base")
            delta = {"dy": -20} if axis == 1 else {"dx": 30}
            moved_svg, _ = _render_spec(tmp, f"off-{name}1", spec(row_b, col_b, delta),
                                        f"label-offset-{name}-moved")
            if base_svg is None or moved_svg is None:
                continue
            p0 = _edge_label_xy(base_svg, "edge_a_to_b")
            p1 = _edge_label_xy(moved_svg, "edge_a_to_b")
            if p0 is None or p1 is None:
                FAILURES.append(f"[label-offset-{name}] edge label not found")
                continue
            want = next(iter(delta.values()))
            got = p1[axis] - p0[axis]
            if abs(got - want) > 0.5:
                FAILURES.append(
                    f"[label-offset-{name}] {delta} moved the label by {got:+.1f}px "
                    f"along that axis, expected {want:+d}px"
                )


def test_outer_lane_stays_inside_canvas() -> None:
    """The bypass lane around the block field is routable and on the canvas.

    It sits a full lane separation beyond the port stubs (CLEARANCE off each
    face) wherever that is still on the canvas; otherwise it comes in to stay
    on the canvas, but never inside the blocks' clearance halo."""
    routing = _skill_module("routing")
    c = routing.CLEARANCE
    ring = c + routing.MIN_LANE_SEP
    for margin in (60.0, 36.0, 32.0, 16.0):
        block = (margin, margin, margin + 220.0, margin + 100.0)
        for axis, i0, i1 in (("x", 0, 2), ("y", 1, 3)):
            hi = block[i1] + margin
            lines = routing._axis_lines([block], 0.0, hi, axis)
            tag = f"[outer-lane-{axis}-m{margin:.0f}]"
            if lines[0] > block[i0] - c or lines[-1] < block[i1] + c:
                FAILURES.append(
                    f"{tag} outer lanes {lines[0]:.1f} / {lines[-1]:.1f} sit "
                    f"inside the block clearance ({block[i0]:.0f}..{block[i1]:.0f})"
                )
            if lines[0] < 0.0:
                FAILURES.append(f"{tag} low outer lane at {lines[0]:.1f} is off the canvas")
            if lines[-1] < block[i1] + ring - 1e-6:
                FAILURES.append(
                    f"{tag} high outer lane at {lines[-1]:.1f} is closer than a lane "
                    f"separation to the port stubs at {block[i1] + c:.0f}"
                )
            if margin >= ring and lines[0] > block[i0] - ring + 1e-6:
                FAILURES.append(
                    f"{tag} low outer lane at {lines[0]:.1f} is closer than a lane "
                    f"separation to the port stubs at {block[i0] - c:.0f}"
                )


def test_small_margin_wire_routes_around_row() -> None:
    """With a margin under two clearances, a wire that must go round the row
    still finds the outer lane instead of falling back through blocks."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False, "grid": {"margin": 16},
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                {"id": "m", "label": "M", "domain": "d", "row": 0, "col": 1},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 2},
            ],
            "edges": [
                {"from": "a", "to": "m", "kind": "generic", "width": 2},
                {"from": "a", "to": "b", "kind": "generic", "width": 8,
                 "from_side": "right", "to_side": "right"},
            ],
        }
        svg, proc = _render_spec(tmp, "m16", spec, "small-margin-render")
        if svg is None:
            return
        if "no path at all" in (proc.stderr or ""):
            FAILURES.append(
                f"[small-margin-render] fell back to a direct route: {proc.stderr.strip()!r}"
            )
        run([PY, VALIDATE, str(tmp / "m16.svg")], label="small-margin-validate")


def test_two_wires_share_outer_ring() -> None:
    """Two wires that both go round the row over the top must both use the
    ring cleanly; with the ring too near the stub lane the second ran along
    its own block's face (PERPENDICULAR)."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        for side in ("top", "bottom"):
            spec = {
                "legend": False,
                "domains": {"d": {"color": "#42A5F5"}},
                "blocks": [
                    {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                    {"id": "c", "label": "C", "domain": "d", "row": 0, "col": 2},
                    {"id": "d", "label": "D", "domain": "d", "row": 0, "col": 3},
                ],
                "edges": [
                    {"from": "a", "to": "d", "kind": "generic", "width": 32,
                     "from_side": side, "to_side": side},
                    {"from": "a", "to": "c", "kind": "generic", "width": 4,
                     "from_side": side, "to_side": side},
                ],
            }
            svg, _ = _render_spec(tmp, f"ring-{side}", spec, f"ring-{side}-render")
            if svg is not None:
                run([PY, VALIDATE, str(tmp / f"ring-{side}.svg")],
                    label=f"ring-{side}-validate")


def test_spec_validator_rejects_direct_with_hints_or_net() -> None:
    """`route.mode: direct` cannot honour a face hint or share a net trunk."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        blocks = [
            {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
            {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 2},
            {"id": "c", "label": "C", "domain": "d", "row": 2, "col": 2},
        ]
        cases = {
            "hint": ([{"from": "a", "to": "b", "kind": "generic", "width": 8,
                       "from_side": "right", "to_side": "right",
                       "route": {"mode": "direct"}}],
                     "cannot be combined with from_side / to_side"),
            "net": ([{"from": "a", "to": "b", "kind": "control", "net": "go",
                      "route": {"mode": "direct"}},
                     {"from": "a", "to": "c", "kind": "control", "net": "go"}],
                    "a net member cannot use 'route.mode: direct'"),
        }
        # Waypoints override the mode, so a hint beside them is not rejected.
        ok_path = tmp / "direct-points.json"
        ok_path.write_text(json.dumps({
            "domains": {"d": {"color": "#42A5F5"}}, "blocks": blocks,
            "edges": [{"from": "a", "to": "b", "kind": "generic", "width": 8,
                       "from_side": "right",
                       "route": {"mode": "direct",
                                 "points": [[256, 81], [476, 81]]}}],
        }), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(ok_path)], label="direct-points")
        for name, (edges, needle) in cases.items():
            spec_path = tmp / f"direct-{name}.json"
            spec_path.write_text(json.dumps({
                "domains": {"d": {"color": "#42A5F5"}},
                "blocks": blocks, "edges": edges,
            }), encoding="utf-8")
            proc = run([PY, VALIDATE_SPEC, str(spec_path)],
                       label=f"direct-{name}", expect_rc=1)
            if proc is not None and needle not in (proc.stdout + proc.stderr):
                FAILURES.append(
                    f"[direct-{name}] expected {needle!r}, got "
                    f"{(proc.stdout + proc.stderr).strip()!r}"
                )


def test_net_member_explicit_label_segment_uses_full_path() -> None:
    """`label.segment` indexes the whole wire, trunk included, on a net member."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 2},
                {"id": "c", "label": "C", "domain": "d", "row": 2, "col": 2},
            ],
            "edges": [
                {"from": "a", "to": "b", "kind": "control", "net": "go", "width": "x"},
                {"from": "a", "to": "c", "kind": "control", "net": "go",
                 "width": "y", "label": {"segment": 0, "t": 0.5}},
            ],
        }
        svg, _ = _render_spec(tmp, "net-seg", spec, "net-label-segment")
        if svg is None:
            return
        d = _path_d_for(svg, "edge_a_to_c")
        pos = _edge_label_xy(svg, "edge_a_to_c")
        if d is None or pos is None:
            FAILURES.append("[net-label-segment] edge a->c path or label not found")
            return
        segs = _segments_from_d(d)
        if len(segs) < 2:
            FAILURES.append(f"[net-label-segment] expected a bent path, got {d!r}")
            return
        # t=0.5 on segment 0 of the *whole* wire: the label is centred on
        # that run's midpoint (x for a horizontal run; for a vertical one the
        # baseline sits 0.35 of the 15px font below it).
        (x1, y1), (x2, y2) = segs[0]
        if abs(y1 - y2) < 0.5:
            got, want = pos[0], (x1 + x2) / 2
        else:
            got, want = pos[1] - 15 * 0.35, (y1 + y2) / 2
        if abs(got - want) > 0.5:
            FAILURES.append(
                f"[net-label-segment] segment 0 / t 0.5 label at {pos} is not "
                f"at the midpoint of the path's first segment {segs[0]}"
            )


def test_duplicate_edge_ids_never_collide() -> None:
    """A repeated pair's suffixed id cannot equal another edge's own id."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 2},
                {"id": "b-2", "label": "B2", "domain": "d", "row": 2, "col": 2},
            ],
            "edges": [
                {"from": "a", "to": "b", "kind": "generic", "width": 8},
                {"from": "a", "to": "b", "kind": "generic", "width": 4},
                {"from": "a", "to": "b-2", "kind": "generic", "width": 2},
            ],
        }
        svg, _ = _render_spec(tmp, "dup-ids", spec, "dup-edge-ids")
        if svg is None:
            return
        ids = re.findall(r'<path id="(edge_[^"]+)"', svg)
        if len(ids) != 3 or len(set(ids)) != 3:
            FAILURES.append(f"[dup-edge-ids] edge path ids not unique: {ids}")


def test_router_avoids_fixed_wires() -> None:
    """Hand-routed and `direct` wires are obstacles for the search too."""
    routing = _skill_module("routing")
    geometry = _skill_module("geometry")
    a = (36.0, 36.0, 256.0, 136.0)
    b = (476.0, 36.0, 696.0, 136.0)
    lattice = routing.Lattice([a, b], (0.0, 0.0, 732.0, 400.0))
    req = {
        "from_pt": (256.0, 86.0), "to_pt": (476.0, 86.0),
        "from_side": "right", "to_side": "left",
        "from_rect": a, "to_rect": b, "from_idx": 0, "to_idx": 1, "net": None,
    }
    # A fixed wire running exactly where the free search would go.
    free, _, _ = routing.route_all_edges(lattice, [req])
    fixed = free[0]
    found, _, _ = routing.route_all_edges(lattice, [req], [fixed])
    if not found[0]:
        FAILURES.append("[router-fixed] no route found beside a fixed wire")
        return
    shared = [
        (s, f) for s in itertools.pairwise(found[0])
        for f in itertools.pairwise(fixed)
        # The shared port stub is unavoidable; any longer common run is not.
        if (geometry.collinear_overlap(s, f, min_len=routing.CLEARANCE + 1.0)
            is not None)
    ]
    if shared:
        FAILURES.append(
            f"[router-fixed] search laid wire over a fixed route: {shared[0]}"
        )


def _block_rect(svg: str, block_id: str, label: str):
    """(x1, y1, x2, y2) of a rendered block, by its spec id.

    None, with a failure recorded under *label*, when the SVG has no such
    rect: one test's broken expectation must not abort the whole suite."""
    m = re.search(
        rf'<rect id="{re.escape(block_id)}" x="([-\d.]+)" y="([-\d.]+)" '
        rf'width="([\d.]+)" height="([\d.]+)"', svg)
    if m is None:
        FAILURES.append(f"[{label}] block rect {block_id!r} not found in the SVG")
        return None
    x, y, w, h = (float(v) for v in m.groups())
    return x, y, x + w, y + h


def _wire_gap_to_block(points, rect) -> float:
    """Smallest distance from an orthogonal wire to a rectangle (0 if inside)."""
    rx1, ry1, rx2, ry2 = rect
    gaps = []
    for (x1, y1), (x2, y2) in itertools.pairwise(points):
        dx = max(rx1 - max(x1, x2), 0.0, min(x1, x2) - rx2)
        dy = max(ry1 - max(y1, y2), 0.0, min(y1, y2) - ry2)
        gaps.append(math.hypot(dx, dy))
    return min(gaps)


def test_validator_warns_wire_near_foreign_block() -> None:
    """ARROW_NEAR_BLOCK: a wire under 6px from a block it does not connect to.

    a (20..100) wires to b (480..560) round f (200..280, y=100..140), which
    stands between them. Each wire is otherwise legal, so the run passes
    and only the warning differs."""

    def svg_with(d: str, label_y: int, extra: str = "") -> str:
        rect = ('  <rect id="{0}" x="{1}" y="100" width="80" height="40" '
                'fill="#42A5F5" stroke="#0D47A1" data-role="block"/>\n')
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="240" '
            'viewBox="0 0 600 240">\n'
            + rect.format("a", 20) + rect.format("b", 480) + rect.format("f", 200)
            + extra
            + f'  <path id="edge_a_to_b" d="{d}" stroke="#000" stroke-width="1.4" '
            'fill="none" data-role="edge" data-from="a" data-to="b"/>\n'
            f'  <text x="290" y="{label_y}" font-size="12" text-anchor="middle">8b</text>\n'
            '</svg>\n'
        )

    cases = {
        # A run 2px above f's top face.
        "2px": ("M 100,120 L 150,120 L 150,98 L 400,98 L 400,120 L 480,120", 92, True),
        # Exactly the 6px threshold: allowed.
        "6px": ("M 100,120 L 150,120 L 150,94 L 400,94 L 400,120 L 480,120", 88, False),
        # A bend on f's top-left corner: 0px, but not a CROSSING.
        "corner": (("M 100,120 L 150,120 L 150,100 L 200,100 L 200,60 L 400,60 "
                    "L 400,120 L 480,120"), 54, True),
        # The last run passes 1px over g, which sits under b's port: the
        # wire's end is within the 4px attachment slack of g, but data-to
        # names b, so g still counts as foreign.
        "end-near": ("M 100,120 L 150,120 L 150,60 L 400,60 L 400,120 L 480,120", 54, True),
        # Well clear of f.
        "clear": ("M 100,120 L 150,120 L 150,60 L 400,60 L 400,120 L 480,120", 54, False),
    }
    with _tmpdir() as tmp:
        for name, (d, label_y, want) in cases.items():
            out = Path(tmp) / f"near-{name}.svg"
            extra = ('  <rect id="g" x="400" y="121" width="76" height="40" fill="#42A5F5" '
                     'stroke="#0D47A1" data-role="block"/>\n') if name == "end-near" else ""
            out.write_text(svg_with(d, label_y, extra), encoding="utf-8")
            proc = run([PY, VALIDATE, str(out)], label=f"near-block-{name}")
            got = "ARROW_NEAR_BLOCK: arrow 'edge_a_to_b'" in proc.stdout
            if got != want:
                FAILURES.append(
                    f"[near-block-{name}] expected warning={want}: {proc.stdout.strip()!r}"
                )


def test_adjacent_wired_blocks_route_straight() -> None:
    """Two wired blocks closer than two clearances still get a straight wire.

    Each stub then lies inside the other block's halo; the router shrinks
    that halo for this wire only. Without it no step could leave either
    stub, and the wire fell back to the direct route, a loop through both."""
    cases = {
        "w-override": {
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0, "w": 320},
                {"id": "m", "label": "M", "domain": "d", "row": 0, "col": 1},
            ],
            "edges": [{"from": "a", "to": "m", "kind": "generic", "width": 8}],
        },
        "narrow-gutter": {
            "grid": {"gutter_x": 20},
            "blocks": [
                {"id": bid, "label": bid.upper(), "domain": "d", "row": 0, "col": col}
                for col, bid in enumerate("amc")
            ],
            "edges": [{"from": "a", "to": "m", "kind": "generic", "width": 8},
                      {"from": "m", "to": "c", "kind": "generic", "width": 8}],
        },
    }
    for name, body in cases.items():
        with _tmpdir() as tmp:
            tmp = Path(tmp)
            spec = {"legend": False, "domains": {"d": {"color": "#42A5F5"}}, **body}
            svg, proc = _render_spec(tmp, name, spec, f"adjacent-{name}-render")
            if svg is None:
                continue
            if "warning" in (proc.stderr or ""):
                FAILURES.append(f"[adjacent-{name}] unexpected warning: {proc.stderr.strip()!r}")
            for eid, pts in _edge_paths(svg).items():
                if len(pts) != 2:
                    FAILURES.append(f"[adjacent-{name}] {eid} is not straight: {pts}")
            run([PY, VALIDATE, str(tmp / f"{name}.svg")], label=f"adjacent-{name}-validate")


def test_staggered_facing_ports_bend_mid_gap() -> None:
    """Facing ports at different heights bend halfway across a narrow gap.

    With full 12px stubs the two reach past each other, so the wire had to
    back up and left a 3px end segment (PERPENDICULAR). The stubs now stop at
    the middle of the gap, and both end segments get half of it. That needs
    a gap over 2 * MIN_END_SEGMENT (8px): at 8px or less no bend reads as
    perpendicular, and the render has to say so instead of staying quiet."""
    # A's width override sets the gap to M (A's right face is at 36 + w).
    for gap, room in ((15, True), (10, True), (8, False), (6, False)):
        label = f"stagger-{gap}"
        with _tmpdir() as tmp:
            tmp = Path(tmp)
            spec = {
                "legend": False,
                "domains": {"d": {"color": "#42A5F5"}},
                "blocks": [
                    {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0,
                     "w": 340 - gap},
                    {"id": "m", "label": "M", "domain": "d", "row": 0, "col": 1,
                     "h": 100},
                ],
                "edges": [{"from": "a", "to": "m", "kind": "generic", "width": 8}],
            }
            svg, proc = _render_spec(tmp, "stagger", spec, f"{label}-render")
            if svg is None:
                continue
            a, m = _block_rect(svg, "a", label), _block_rect(svg, "m", label)
            if a is None or m is None:
                continue
            if abs(m[0] - a[2] - gap) > 0.01:
                FAILURES.append(f"[{label}] expected a {gap}px gap: A={a} M={m}")
                continue
            pts = _edge_paths(svg).get("edge_a_to_m")
            mid = (a[2] + m[0]) / 2
            if (not pts or len(pts) != 4 or abs(pts[1][0] - mid) > 0.01
                    or abs(pts[2][0] - mid) > 0.01):
                FAILURES.append(f"[{label}] expected one bend at x={mid}: {pts}")
            warned = "no room to bend for a -> m" in (proc.stderr or "")
            if warned == room:
                FAILURES.append(
                    f"[{label}] expected the no-room warning={not room}: "
                    f"{proc.stderr.strip()!r}")
            if room and "warning" in (proc.stderr or "").replace(
                    "no room to bend", ""):
                FAILURES.append(f"[{label}] unexpected warning: {proc.stderr.strip()!r}")
            # The narrow gap cannot hold the bitwidth label (TEXT_BLOCK), and
            # at 10px the shaft is under 1.5 arrowheads (STUB), so the run
            # fails on those. Given room, the bends must still read as
            # perpendicular.
            out = run([PY, VALIDATE, str(tmp / "stagger.svg")], expect_rc=1,
                      label=f"{label}-validate")
            if ("PERPENDICULAR" in out.stdout) == room:
                FAILURES.append(f"[{label}] PERPENDICULAR expected={not room}: "
                                f"{out.stdout.strip()!r}")


def test_stub_length_rules() -> None:
    """_stub_point: which blocks in front of a port shorten its stub.

    A's right-face port at y=20; the other block's left face is `ahead` px
    away.

    * The partner gets a mid-gap stub under two clearances when it covers
      the port, or when its port faces back at this one and the half-gap
      stays over MIN_END_SEGMENT (4px).
    * Any other block, in front or just off the port line, holds the stub
      STUB_KEEP (7px) off, or halfway when the gap is narrower: a stub left
      inside its halo had no way out, and the wire fell back to the direct
      route through the block (opus_review2 tight/t277, r3/diag1).
    * Never to an end of 4px or less unless the full stub passes closer
      than 3px to the block: the 3px search can still leave the full stub, and a
      short end fails PERPENDICULAR (opus review 4). A longer cut still
      happens beside the block: it lets the wire turn in front of it
      (opus review 5, pocket2).
    * The distance is to the whole stub, not its tip: a thin block across
      the port line has the tip beyond it, and judging by the tip drew the
      stub straight through (opus review 5, thin_bar7)."""
    routing = _skill_module("routing")
    a = (0.0, 0.0, 100.0, 40.0)
    cases = [
        # (ahead, block's y span, partner side or None for a foreign block,
        #  expected stub length)
        (20.0, (0.0, 40.0), "top", 10.0),     # partner covering the port
        (24.0, (0.0, 40.0), "top", 12.0),
        (8.0, (0.0, 40.0), "top", 4.0),       # covering: nowhere else to go
        (20.0, (25.0, 60.0), "top", 12.0),    # beside the port, not facing
        (20.0, (25.0, 60.0), "left", 10.0),   # beside the port, facing
        (8.0, (25.0, 60.0), "left", 12.0),    # facing, but halves too short
        (10.0, (0.0, 40.0), None, 5.0),       # foreign: halfway
        (14.0, (0.0, 40.0), None, 7.0),
        (15.0, (0.0, 40.0), None, 8.0),       # 7px off
        (16.0, (0.0, 40.0), None, 9.0),
        (19.0, (0.0, 40.0), None, 12.0),      # full stub already 7px off
        (10.0, (21.5, 60.0), None, 5.0),      # foreign, 1.5px off the line
        (10.0, (28.0, 60.0), None, 12.0),     # foreign, 8px off the line
        (6.0, (27.0, 60.0), None, 12.0),      # 7px off: already clear
        (6.0, (26.0, 60.0), None, 12.0),      # 6px off: 3px end not needed
        (8.0, (25.0, 60.0), None, 12.0),      # 5px off: same
        (10.0, (26.0, 60.0), None, 5.0),      # 6px off: a 5px end is fine
        (10.0, (22.0, 60.0), None, 5.0),      # 2px off: cut gains 3px
        (8.0, (22.0, 60.0), None, 4.0),       # 2px off, short end allowed
        (8.0, (24.0, 60.0), None, 12.0),      # 4px off: 3px search leaves it
        (6.0, (23.0, 60.0), None, 12.0),      # exactly 3px off: same
    ]
    for ahead, (y1, y2), partner_side, want in cases:
        other = (100.0 + ahead, y1, 200.0 + ahead, y2)
        got = routing._stub_point((100.0, 20.0), "right", a, [a, other],
                                  other if partner_side else None, partner_side)
        if abs(got[0] - 100.0 - want) > 1e-6 or got[1] != 20.0:
            FAILURES.append(
                f"[stub-length] ahead={ahead} span={y1}..{y2} "
                f"partner_side={partner_side}: stub at {got}, expected length {want}")
    # A 4px-thick bar 2px ahead, across the port line: the full stub's tip
    # lies 6px beyond it.
    bar = (102.0, 0.0, 106.0, 40.0)
    got = routing._stub_point((100.0, 20.0), "right", a, [a, bar])
    if abs(got[0] - 101.0) > 1e-6:
        FAILURES.append(f"[stub-length] thin bar 2px ahead: stub at {got}, "
                        f"expected length 1")
    # The t277 layout end to end: B1's right face 15px from B2.
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "b0", "label": "B0", "domain": "d", "row": 1.5, "col": 1.5,
                 "w": 334, "h": 64},
                {"id": "b1", "label": "B1", "domain": "d", "row": 0.25, "col": 1.0, "w": 70},
                {"id": "b2", "label": "B2", "domain": "d", "row": 0.25, "col": 1.25},
                {"id": "b3", "label": "B3", "domain": "d", "row": 2.0, "col": 0.0, "w": 70},
            ],
            "edges": [
                {"from": "b3", "to": "b1", "kind": "generic", "width": 8},
                {"from": "b0", "to": "b1", "kind": "generic", "width": 8},
                {"from": "b1", "to": "b3", "kind": "generic", "width": 1},
                {"from": "b0", "to": "b3", "kind": "generic", "width": 8,
                 "from_side": "top", "to_side": "left"},
            ],
        }
        svg, proc = _render_spec(tmp, "t277", spec, "stub-length-render")
        if svg is not None and "no path at all" in (proc.stderr or ""):
            FAILURES.append(f"[stub-length] t277 fell back: {proc.stderr.strip()!r}")


def test_stub_ignores_block_beside_port() -> None:
    """A block close to a port but not in front of it leaves the stub alone.

    The wire runs from A's right face to B's right face; F stands
    diagonally off A's port and B is not in front of it at all. With A 64px
    tall, F is well clear of the full stub; at 66px the port drops and F
    sits 7px off its line, 6px ahead. Halving the stub toward a block whose
    halo held it, then cutting it toward a block beside it (which gains no
    clearance), each left a 3px end segment (PERPENDICULAR) on a wire the
    3px search could route from the full stub (opus review 4)."""
    for a_h in (64, 66):
        _stub_beside_case(a_h)


def _stub_beside_case(a_h: int) -> None:
    label = f"stub-beside-h{a_h}"
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 1, "col": 0,
                 "w": 334, "h": a_h},
                {"id": "f", "label": "F", "domain": "d", "row": 1.25, "col": 1},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 0},
            ],
            "edges": [
                {"from": "a", "to": "b", "kind": "generic", "width": 1,
                 "from_side": "right", "to_side": "right"},
                {"from": "f", "to": "b", "kind": "generic", "width": 1},
            ],
        }
        svg, _ = _render_spec(tmp, "beside", spec, f"{label}-render")
        if svg is None:
            return
        pts = _edge_paths(svg).get("edge_a_to_b")
        first = abs(pts[1][0] - pts[0][0]) + abs(pts[1][1] - pts[0][1]) if pts else 0
        if first < 12.0 - 0.01:
            FAILURES.append(f"[{label}] first segment cut to {first:.1f}px: {pts}")
        out = run([PY, VALIDATE, str(tmp / "beside.svg")], expect_rc=0,
                  label=f"{label}-validate")
        if "PERPENDICULAR" in out.stdout:
            FAILURES.append(f"[{label}] {out.stdout.strip()!r}")


def test_validator_trusts_renderer_names() -> None:
    """Wire rules go by the renderer's names, not by id substrings or by
    where a wire happens to end.

    * An edge from a block named 'legend_src' is a wire like any other: only
      ids starting with 'legend' are legend swatches.
    * A hand-routed wire straight through G into B, whose port is 3px from
      G's face, is a CROSSING: data-to names B, so G is not its endpoint
      block just because the wire ends within EDGE_TOLERANCE of it."""
    cases = {
        "legend-name": ({
            "blocks": [
                {"id": "legend_src", "label": "S", "domain": "d", "row": 0, "col": 0},
                {"id": "f", "label": "F", "domain": "d", "row": 1, "col": 1},
                {"id": "b", "label": "B", "domain": "d", "row": 1, "col": 2},
            ],
            "edges": [
                {"from": "legend_src", "to": "b", "kind": "generic", "width": 1,
                 "route": {"points": [[256, 81], [300, 81], [300, 194], [690, 194],
                                      [690, 241], [716, 241]]}},
            ],
        }, "ARROW_NEAR_BLOCK: arrow 'edge_legend_src_to_b'"),
        "end-beside-block": ({
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                {"id": "g", "label": "G", "domain": "d", "row": 0, "col": 1, "w": 337},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 2},
                {"id": "c", "label": "C", "domain": "d", "row": 1, "col": 1},
            ],
            "edges": [
                {"from": "a", "to": "b", "kind": "generic", "width": 1,
                 "route": {"points": [[256, 66], [716, 66]]}},
                {"from": "g", "to": "c", "kind": "generic", "width": 1},
            ],
        }, "CROSSING: arrow 'edge_a_to_b' passes through block 'G'"),
    }
    for name, (body, want) in cases.items():
        with _tmpdir() as tmp:
            tmp = Path(tmp)
            spec = {"legend": False, "domains": {"d": {"color": "#42A5F5"}}, **body}
            svg, _ = _render_spec(tmp, name, spec, f"names-{name}-render")
            if svg is None:
                continue
            out = subprocess.run([PY, VALIDATE, str(tmp / f"{name}.svg")],
                                 capture_output=True, text=True, cwd=ROOT, check=False)
            if want not in out.stdout:
                FAILURES.append(f"[names-{name}] expected {want!r}: {out.stdout.strip()!r}")


def test_unrelated_stubs_keep_their_own_lines() -> None:
    """Two wires leaving facing blocks do not meet on a shared mid-gap line.

    P's wire leaves its bottom face and S's wire enters Q's top face, across
    the same 16px gap between P and Q. Halving both stubs toward any block
    in front put the two on one line down the middle of it, a 46px OVERLAP.
    A 16px gap cannot hold two wires 15px apart, so SPACING stays (pinned
    below); the wires must keep separate lines and stay off the blocks."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "p", "label": "P", "domain": "d", "row": 0, "col": 0, "h": 144},
                {"id": "q", "label": "Q", "domain": "d", "row": 1, "col": 0.25},
                {"id": "r", "label": "R", "domain": "d", "row": 0, "col": 2},
                {"id": "s", "label": "S", "domain": "d", "row": 1, "col": 2},
            ],
            "edges": [
                {"from": "p", "to": "r", "kind": "generic", "width": 1,
                 "from_side": "bottom"},
                {"from": "s", "to": "q", "kind": "generic", "width": 1,
                 "to_side": "top"},
            ],
        }
        svg, _ = _render_spec(tmp, "lane", spec, "own-lines-render")
        if svg is None:
            return
        out = run([PY, VALIDATE, str(tmp / "lane.svg")], expect_rc=1,
                  label="own-lines-validate")
        found = re.findall(r"^  \d+\. ([A-Z_]+):", out.stdout, re.MULTILINE)
        if found != ["SPACING"] or "ARROW_NEAR_BLOCK" in out.stdout:
            FAILURES.append(f"[own-lines] {out.stdout.strip()!r}")


def _self_crossing_case(name: str, spec: dict, label: str):
    """Render *spec*, validate it, and record a failure on SELF_CROSSING.

    Returns the rendered SVG text, or None when the render failed."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        svg, _ = _render_spec(tmp, name, spec, f"{label}-render")
        if svg is None:
            return None
        out = subprocess.run([PY, VALIDATE, str(tmp / f"{name}.svg")],
                             capture_output=True, text=True, cwd=ROOT, check=False)
        if "SELF_CROSSING" in out.stdout:
            FAILURES.append(f"[{label}] {out.stdout.strip()!r}")
        return svg


def _fuzz_block(bid, row, col, w=None, h=None):
    block = {"id": bid, "label": bid.upper(), "domain": "d", "row": row, "col": col}
    if w is not None:
        block["w"] = w
    if h is not None:
        block["h"] = h
    return block


def test_net_member_never_crosses_its_trunk() -> None:
    """A net member leaves its trunk where it should, not round a loop.

    Each case fails (SELF_CROSSING) with only its own fix reverted:

    * cut-off: B2 stands close to B1's port, so the member to B0 can only
      leave the trunk a few px out. Branch starts within the first 12px
      were banned, so the member went round and crossed its own trunk.
    * trunk-stub: a member recomputed the trunk's source stub for its own
      target, cut its own-block halos to a stub the trunk did not use, and
      hairpinned back across the trunk.

    Validate passed both until SELF_CROSSING; the specs came from fuzzing
    (opus review 4, f7_0733 and f7_1197)."""
    def net_edge(src, dst, **sides):
        return {"from": src, "to": dst, "kind": "generic", "width": 8, "net": "n",
                **sides}
    cases = {
        "cut-off": {
            "legend": False, "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [_fuzz_block("b0", 0.75, 0.75, 150, 150),
                       _fuzz_block("b1", 0.0, 2.0, 324, 120),
                       _fuzz_block("b2", 0.5, 1.5, 150)],
            "edges": [net_edge("b1", "b2"), net_edge("b1", "b0", to_side="right")],
        },
        "trunk-stub": {
            "legend": False, "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [_fuzz_block("b0", 2.0, 0.25, 336, 90),
                       _fuzz_block("b1", 1.25, 0.5),
                       _fuzz_block("b2", 2.25, 1.25, 332, 34),
                       _fuzz_block("b3", 1.0, 0.0, 150)],
            "edges": [net_edge("b3", "b2"), net_edge("b3", "b1"),
                      net_edge("b3", "b0", to_side="left")],
        },
    }
    for name, spec in cases.items():
        _self_crossing_case(name, spec, f"net-trunk-{name}")


def test_facing_stubs_agree() -> None:
    """Facing ports meet mid-gap even when the far block misses one port.

    B2's right face and B0's left face are 20px apart. B0 covers B2's port,
    so that stub halved; B2 ends just above B0's port, so that stub stayed
    12px and landed beyond the first, and the wire into B0 crossed its own
    first run (opus_review2 tight/t128). The other wires matter: without
    them the reversal simplifies away and the bug does not show."""
    def edge(src, dst, width=1, **sides):
        return {"from": src, "to": dst, "kind": "generic", "width": width, **sides}
    spec = {
        "legend": False, "domains": {"d": {"color": "#42A5F5"}},
        "blocks": [_fuzz_block("b0", 2.0, 0.5, 330, 100),
                   _fuzz_block("b1", 1.0, 1.25, 334, 120),
                   _fuzz_block("b2", 2.0, 0.0, 150, 30)],
        "edges": [edge("b2", "b1", from_side="top"), edge("b1", "b2", 8),
                  edge("b1", "b0", from_side="right", to_side="left"),
                  edge("b1", "b0", from_side="left"), edge("b2", "b0", 8),
                  edge("b1", "b2"), edge("b1", "b0", from_side="top")],
    }
    svg = _self_crossing_case("t128", spec, "facing-stubs")
    if svg is None:
        return
    pts = _edge_paths(svg).get("edge_b2_to_b0")
    if not pts or len(pts) != 4 or abs(pts[1][0] - pts[2][0]) > 1e-6 \
            or abs(pts[1][0] - 196.0) > 1e-6:
        FAILURES.append(f"[facing-stubs] expected one bend at x=196: {pts}")


def test_validator_self_crossing() -> None:
    """SELF_CROSSING: a wire that crosses, touches or doubles back over itself,
    diagonal segments included.

    A repeated waypoint and a sub-pixel jog are not collisions; a closed
    outline, a path that lifts the pen to a new point, and a curve (which
    the parser reduces to its chord) are not judged."""
    def svg_with(d: str) -> str:
        rect = ('  <rect id="{0}" x="{1}" y="100" width="80" height="40" '
                'fill="#42A5F5" stroke="#0D47A1" data-role="block"/>\n')
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="300" '
            'viewBox="0 0 600 300">\n'
            + rect.format("a", 20) + rect.format("b", 480)
            + f'  <path id="edge_a_to_b" d="{d}" stroke="#000" stroke-width="1.4" '
            'fill="none" data-role="edge" data-from="a" data-to="b"/>\n'
            '  <text x="300" y="260" font-size="12" text-anchor="middle">8b</text>\n'
            '</svg>\n'
        )
    cases = {
        "crosses": (("M 100,120 L 200,120 L 200,200 L 150,200 L 150,110 L 300,110 "
                     "L 300,120 L 480,120"), True),
        "doubles-back": (("M 100,120 L 300,120 L 250,120 L 250,200 L 400,200 "
                          "L 400,120 L 480,120"), True),
        "touches": ("M 100,120 L 200,120 L 200,200 L 150,200 L 150,120", True),
        "repeated-point": (("M 100,120 L 200,120 L 200,120 L 200,200 L 400,200 "
                            "L 400,120 L 480,120"), False),
        "jog": (("M 100,120 L 200,120 L 200,200 L 200.3,200 L 200.3,240 "
                 "L 400,240 L 400,120 L 480,120"), False),
        "diagonal-x": ("M 100,120 L 300,220 L 300,140 L 200,240 L 480,120", True),
        "diagonal-reversal": ("M 200,170 L 300,220 L 100,120 L 480,120", True),
        "pen-down-again": (("M 100,120 L 300,120 M 300,120 L 300,200 L 200,200 "
                            "L 200,60"), True),
        "closed": ("M 100,120 L 200,120 L 200,200 L 100,200 Z", False),
        "closed-no-z": ("M 100,120 L 200,120 L 200,200 L 100,200 L 100,120", False),
        "two-subpaths": (("M 100,120 L 300,120 M 200,60 L 200,200 L 480,200 "
                          "L 480,120"), False),
        "curve": ("M 100,120 L 300,120 L 300,200 C 400,200 400,40 200,60", False),
    }
    with _tmpdir() as tmp:
        for name, (d, want) in cases.items():
            out_path = Path(tmp) / f"self-{name}.svg"
            out_path.write_text(svg_with(d), encoding="utf-8")
            proc = subprocess.run([PY, VALIDATE, str(out_path)],
                                  capture_output=True, text=True, cwd=ROOT, check=False)
            got = "SELF_CROSSING: arrow 'edge_a_to_b'" in proc.stdout
            if got != want:
                FAILURES.append(f"[self-crossing-{name}] expected {want}: "
                                f"{proc.stdout.strip()!r}")


def test_validator_partial_names_fall_back_to_geometry() -> None:
    """An end with no data-from / data-to, or a name matching no block, is
    attached by geometry, not dropped.

    The arrow tip sits 2px inside b. Trusting a lone data-from, or names in
    the wrong case, left b foreign, and the tip read as a CROSSING."""
    def svg_with(attrs: str) -> str:
        rect = ('  <rect id="{0}" x="{1}" y="100" width="80" height="40" '
                'fill="#42A5F5" stroke="#0D47A1" data-role="block"/>\n')
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="240" '
            'viewBox="0 0 600 240">\n'
            + rect.format("a", 20) + rect.format("b", 480)
            + f'  <path id="e1" d="M 100,120 L 482,120" stroke="#000" '
            f'stroke-width="1.4" fill="none" data-role="edge"{attrs}/>\n'
            '  <text x="290" y="112" font-size="12" text-anchor="middle">8b</text>\n'
            '</svg>\n'
        )
    cases = {
        "only-from": ' data-from="a"',
        "wrong-case": ' data-from="A" data-to="B"',
    }
    with _tmpdir() as tmp:
        for name, attrs in cases.items():
            out_path = Path(tmp) / f"partial-{name}.svg"
            out_path.write_text(svg_with(attrs), encoding="utf-8")
            proc = subprocess.run([PY, VALIDATE, str(out_path)],
                                  capture_output=True, text=True, cwd=ROOT, check=False)
            if "CROSSING: arrow 'e1'" in proc.stdout:
                FAILURES.append(f"[partial-names-{name}] {proc.stdout.strip()!r}")


def test_squeeze_warning_names_every_wire_drawn_close() -> None:
    """The render names each wire it draws close to a block, net members too.

    P's two wires form one net. The first is squeezed past Q; the second
    branches off its trunk, so it is drawn past Q as well, though its own
    search kept the full clearance. Only the first used to be named, while
    validate.py's ARROW_NEAR_BLOCK reported both."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "p", "label": "P", "domain": "d", "row": 0, "col": 0, "h": 150},
                {"id": "q", "label": "Q", "domain": "d", "row": 1, "col": 0.25},
                {"id": "r", "label": "R", "domain": "d", "row": 0, "col": 2},
                {"id": "s", "label": "S", "domain": "d", "row": 2, "col": 2},
            ],
            "edges": [
                {"from": "p", "to": "r", "kind": "generic", "width": 1,
                 "from_side": "bottom", "net": "n"},
                {"from": "p", "to": "s", "kind": "generic", "width": 1,
                 "from_side": "bottom", "net": "n"},
            ],
        }
        svg, proc = _render_spec(tmp, "netnear", spec, "squeeze-net-render")
        if svg is None:
            return
        out = subprocess.run([PY, VALIDATE, str(tmp / "netnear.svg")],
                             capture_output=True, text=True, cwd=ROOT, check=False)
        near = re.findall(r"ARROW_NEAR_BLOCK: arrow 'edge_(\w+)_to_(\w+)'", out.stdout)
        if len(near) != 2:
            FAILURES.append(f"[squeeze-net] expected two near-block warnings: {out.stdout!r}")
        for src, dst in near:
            if f"{src} -> {dst}" not in (proc.stderr or ""):
                FAILURES.append(
                    f"[squeeze-net] {src} -> {dst} is drawn near a block but the "
                    f"render did not name it: {proc.stderr.strip()!r}")


def test_squeezed_wire_keeps_off_foreign_blocks() -> None:
    """The cramped retry gives up clearance a step at a time, never all of it.

    Here the wire is walled in at A's stub and has two ways on: a 2px seam
    between M and N, or around the top. With every halo dropped at once it
    took the seam, where it vanished into both borders."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0, "w": 320},
                {"id": "m", "label": "M", "domain": "d", "row": 0, "col": 1, "h": 158},
                {"id": "n", "label": "N", "domain": "d", "row": 1, "col": 1},
                {"id": "b", "label": "B", "domain": "d", "row": 1, "col": 2},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "generic", "width": 8,
                       "from_side": "right"}],
        }
        svg, _ = _render_spec(tmp, "slot", spec, "slot-render")
        if svg is None:
            return
        pts = _edge_paths(svg).get("edge_a_to_b")
        for bid in ("m", "n"):
            rect = _block_rect(svg, bid, "slot")
            if rect is None or not pts:
                continue
            gap = _wire_gap_to_block(pts, rect)
            if gap < 6.0:
                FAILURES.append(f"[slot] wire runs {gap:.0f}px from block {bid}: {pts}")
        run([PY, VALIDATE, str(tmp / "slot.svg")], label="slot-validate")


def test_stub_line_overlaps_do_not_grow() -> None:
    """Ratchet on open bug #33 (no_commit/BUGS.md): wires on a stub line.

    B2's right face carries four ports 18px apart, under the router's 20px
    lane separation. Since crossings are priced, the wire into a middle port
    shares 18-30px of B2's stub line with a wire leaving the port above it:
    the cheapest path the lattice offers. Both diagrams were clean before.
    Each may keep that one OVERLAP and nothing else, until #33 is fixed -
    then tighten this to zero."""
    blocks = [
        {"id": "b0", "label": "B0", "domain": "d", "row": 0, "col": 3},
        {"id": "b1", "label": "B1", "domain": "d", "row": 2, "col": 2},
        {"id": "b2", "label": "B2", "domain": "d", "row": 0, "col": 0},
        {"id": "b3", "label": "B3", "domain": "d", "row": 0, "col": 2},
    ]
    cases = {
        "m1": [
            {"from": "b1", "to": "b2", "kind": "generic", "width": 8},
            {"from": "b1", "to": "b2", "kind": "generic", "width": 8},
            {"from": "b0", "to": "b2", "kind": "generic", "width": 1, "to_side": "bottom"},
            {"from": "b2", "to": "b0", "kind": "generic", "width": 32},
            {"from": "b1", "to": "b2", "kind": "generic", "width": 32},
            {"from": "b0", "to": "b2", "kind": "generic", "width": 1, "to_side": "bottom"},
        ],
        "r112": [
            {"from": "b1", "to": "b2", "kind": "generic", "width": 8},
            {"from": "b1", "to": "b2", "kind": "generic", "width": 8},
            {"from": "b0", "to": "b3", "kind": "generic", "width": 1},
            {"from": "b0", "to": "b2", "kind": "generic", "width": 1, "from_side": "right", "to_side": "bottom"},
            {"from": "b2", "to": "b3", "kind": "generic", "width": 8},
            {"from": "b3", "to": "b0", "kind": "generic", "width": 32},
            {"from": "b2", "to": "b0", "kind": "generic", "width": 32},
            {"from": "b1", "to": "b2", "kind": "generic", "width": 32, "from_side": "left"},
            {"from": "b0", "to": "b2", "kind": "generic", "width": 1, "to_side": "bottom", "net": "n"},
            {"from": "b1", "to": "b3", "kind": "generic", "width": 1, "from_side": "left"},
        ],
    }
    for name, edges in cases.items():
        with _tmpdir() as tmp:
            tmp = Path(tmp)
            spec = {"legend": False, "domains": {"d": {"color": "#42A5F5"}},
                    "blocks": blocks, "edges": edges}
            svg, _ = _render_spec(tmp, name, spec, f"stub-line-{name}-render")
            if svg is None:
                continue
            out = subprocess.run([PY, VALIDATE, str(tmp / f"{name}.svg")],
                                 capture_output=True, text=True, cwd=ROOT, check=False)
            # rc 1 with a summary is a clean FAIL; anything else (a crash,
            # a usage error) would otherwise read as "no violations".
            if (out.returncode not in (0, 1)
                    or not re.search(r"^(PASS|FAIL): ", out.stdout, re.MULTILINE)):
                FAILURES.append(
                    f"[stub-line-{name}] validator did not run cleanly "
                    f"(rc={out.returncode}): {out.stdout.strip()!r} {out.stderr.strip()!r}")
                continue
            found = re.findall(r"^  \d+\. ([A-Z_]+):", out.stdout, re.MULTILINE)
            if found not in ([], ["OVERLAP"]):
                FAILURES.append(f"[stub-line-{name}] got worse (bug #33): {out.stdout.strip()!r}")


def test_router_charges_crossings_at_lattice_nodes() -> None:
    """A step that ends on another wire crosses it.

    Every routed wire lies on lattice lines, so a crossing always falls on a
    node, at the end of one step and the start of the next. The strict
    segments_cross() test never counted one there, so crossings were free."""
    routing = _skill_module("routing")
    other = ((50.0, 0.0), (50.0, 20.0))
    cases = {
        "ends on it": (((30.0, 10.0), (50.0, 10.0)), True),
        "starts on it": (((50.0, 10.0), (70.0, 10.0)), False),
        "reverse, ends on it": (((70.0, 10.0), (50.0, 10.0)), True),
        "through it": (((30.0, 10.0), (70.0, 10.0)), True),
        "meets its end (T)": (((30.0, 20.0), (50.0, 20.0)), False),
        "misses": (((60.0, 10.0), (70.0, 10.0)), False),
    }
    for name, (seg, want) in cases.items():
        if routing._step_crosses(seg, other) != want:
            FAILURES.append(f"[router-cross-step] {name}: expected {want}")
    # Two steps that share the crossing node: counted exactly once.
    steps = [((30.0, 10.0), (50.0, 10.0)), ((50.0, 10.0), (70.0, 10.0))]
    total = sum(routing._penalty(s, [other]) for s in steps)
    if total != routing.CROSS_COST:
        FAILURES.append(
            f"[router-cross-step] a crossing on a shared node cost {total}, "
            f"expected one CROSS_COST ({routing.CROSS_COST})"
        )


def test_soc_sample_has_no_crossings() -> None:
    """The interconnect's two AXI-L wires nest instead of crossing twice."""
    with _tmpdir() as tmp:
        out = Path(tmp) / "soc.svg"
        run([PY, RENDER, "test_spec_soc.json", str(out)], label="soc-crossings-render")
        proc = run([PY, VALIDATE, str(out)], label="soc-crossings-validate")
        if proc is not None and "ARROW_CROSSING" in proc.stdout:
            FAILURES.append(
                f"[soc-crossings] crossing reported: {proc.stdout.strip()!r}"
            )


def test_wire_never_runs_along_own_block_face() -> None:
    """Endpoint blocks keep their clearance halo during the search.

    With it shrunk to the bare block, wires sharing a single column's left
    side ran down their own blocks' faces (zero-length stub, PERPENDICULAR)."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        blocks = [
            {"id": bid, "label": bid.upper(), "domain": "d", "row": row, "col": 0}
            for row, bid in enumerate("abcd")
        ] + [{"id": "x", "label": "X", "domain": "d", "row": 1, "col": 1}]
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": blocks,
            "edges": [
                {"from": "a", "to": "d", "kind": "generic", "width": 32,
                 "from_side": "left", "to_side": "left"},
                {"from": "b", "to": "d", "kind": "generic", "width": 8,
                 "from_side": "left", "to_side": "left"},
                {"from": "a", "to": "c", "kind": "generic", "width": 4,
                 "from_side": "left", "to_side": "left"},
                {"from": "x", "to": "b", "kind": "generic", "width": 2},
            ],
        }
        svg, _ = _render_spec(tmp, "own-face", spec, "own-face-render")
        if svg is not None:
            run([PY, VALIDATE, str(tmp / "own-face.svg")], label="own-face-validate")


def test_no_clear_channel_squeezes_past_blocks() -> None:
    """A wire with no channel that keeps the clearance is routed closer to the
    blocks, never through one: the direct fallback ignores blocks."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                # A's width override leaves a 20px gap to M, so A's right-face
                # stub lands inside M's clearance.
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0, "w": 320},
                {"id": "m", "label": "M", "domain": "d", "row": 0, "col": 1},
                {"id": "b", "label": "B", "domain": "d", "row": 1, "col": 2},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "generic", "width": 8,
                       "from_side": "right"}],
        }
        svg, proc = _render_spec(tmp, "narrow", spec, "narrow-render")
        if svg is None:
            return
        err = proc.stderr or ""
        if "no path at all" in err or "no clear channel" not in err:
            FAILURES.append(f"[narrow-render] expected the cramped retry, got {err!r}")
        pts = _edge_paths(svg).get("edge_a_to_b")
        rect = _block_rect(svg, "m", "narrow-render")
        if rect is None or not pts:
            return
        gap = _wire_gap_to_block(pts, rect)
        if gap < 6.0:
            FAILURES.append(f"[narrow-render] wire runs {gap:.0f}px from M: {pts}")
        run([PY, VALIDATE, str(tmp / "narrow.svg")], label="narrow-validate")


def test_install() -> None:
    with _tmpdir() as tmp:
        dst = Path(tmp) / "skill-install"
        run([PY, "install.py", "--dst", str(dst)], label="install")
        runtime_paths = (
            "SKILL.md",
            "LICENSE",
            "agents/openai.yaml",
            "assets/hdldiagzero-small.svg",
            "render.py",
            "routing.py",
            "gridmodel.py",
            "geometry.py",
            "validate.py",
            "validate_spec.py",
            "references/schema.md",
            "references/extraction.md",
            "references/validation.md",
        )
        for f in runtime_paths:
            if not (dst / f).is_file():
                FAILURES.append(f"[install] missing {f} in {dst}")

        # Listing filenames is not enough: the scripts import each other, so a
        # module left out of SKILL_PATHS installs a skill that lists correctly
        # and then dies on first use. Drive the installed copy end to end.
        spec = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 1},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "axi-mm", "width": 64}],
        }
        spec_path = Path(tmp) / "installed_smoke.json"
        out = Path(tmp) / "installed_smoke.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, str(dst / "validate_spec.py"), str(spec_path)],
            label="install-smoke-spec")
        run([PY, str(dst / "render.py"), str(spec_path), str(out)],
            label="install-smoke-render")
        run([PY, str(dst / "validate.py"), str(out)],
            label="install-smoke-validate")
        # README / tests / fixtures should NOT have been installed.
        for f in (
            "README.md",
            "tests.py",
            "not_sample_broken_validator_fixture.svg",
            "test_spec.json",
        ):
            if (dst / f).exists():
                FAILURES.append(f"[install] unexpectedly copied {f} into runtime dir")


def _render_sample(spec: str, out_path: Path, dark: bool, label: str) -> bool:
    cmd = [PY, RENDER]
    if dark:
        cmd += ["--theme", "dark"]
    cmd += [spec, str(out_path)]
    proc = run(cmd, label=label)
    return proc.returncode == 0 and out_path.is_file()


def test_sample_snapshots() -> None:
    """Each tracked sample SVG must equal a fresh render of its spec.

    Comparison is via read_text() (universal-newline), so CRLF vs LF never
    matters and the check stays OS-agnostic. This catches silent visual
    regressions - layout/label/color drift that still passes geometry
    validation - which the per-sample validate tests cannot see."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        for spec, light_name, dark_name in SAMPLE_SNAPSHOTS:
            for dark, name in ((False, light_name), (True, dark_name)):
                if name is None:
                    continue
                out = tmp / name
                label = f"snapshot-{name}"
                if not _render_sample(spec, out, dark, label):
                    continue
                tracked = ROOT / name
                if not tracked.is_file():
                    FAILURES.append(f"[{label}] tracked sample {name} is missing")
                    continue
                if out.read_text(encoding="utf-8") != tracked.read_text(encoding="utf-8"):
                    FAILURES.append(
                        f"[{label}] {name} differs from a fresh render of {spec}. "
                        "If the change is intentional, refresh the tracked samples "
                        "with `python tests.py --update-samples`."
                    )


def test_router_goes_around_obstacles() -> None:
    """A wire spanning an occupied cell must route around the block in it.

    This is the property the whole skill rests on: the renderer owns geometry
    so the spec never carries coordinates. The old single-bend router drove
    straight through anything between its endpoints."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "src", "label": "Src", "domain": "d", "row": 0, "col": 0},
                {"id": "mid", "label": "Mid", "domain": "d", "row": 0, "col": 1},
                {"id": "dst", "label": "Dst", "domain": "d", "row": 0, "col": 2},
            ],
            "edges": [{"from": "src", "to": "dst", "kind": "axi-mm", "width": 64}],
        }
        spec_path = tmp / "obstacle.json"
        out = tmp / "obstacle.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, RENDER, str(spec_path), str(out)], label="obstacle-render")
        run([PY, VALIDATE, str(out)], label="obstacle-validate")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            d = _path_d_for(svg, "edge_src_to_dst")
            if d is None:
                FAILURES.append("[obstacle] no edge path")
                return
            mid_rect = (376.0, 36.0, 596.0, 126.0)
            if any(_seg_hits_rect(seg, mid_rect) for seg in _segments_from_d(d)):
                FAILURES.append(f"[obstacle] wire crosses the middle block: {d}")


def test_hub_fanout_renders_clean() -> None:
    """A plain hub-and-spoke SoC must validate on the first render.

    Eight blocks around one interconnect, laid out the way an engineer would
    and with no routing hints at all. This used to produce ten violations."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"sys": {"freq_mhz": 100, "color": "#42A5F5"}},
            "blocks": [
                {"id": "cpu", "label": "CPU", "domain": "sys", "row": 0, "col": 0},
                {"id": "dma", "label": "DMA", "domain": "sys", "row": 1, "col": 0},
                {"id": "eth", "label": "ETH", "domain": "sys", "row": 2, "col": 0},
                {"id": "ic", "label": "Interconnect", "domain": "sys", "row": 1, "col": 1},
                {"id": "uart", "label": "UART", "domain": "sys", "row": 0, "col": 2},
                {"id": "spi", "label": "SPI", "domain": "sys", "row": 1, "col": 2},
                {"id": "gpio", "label": "GPIO", "domain": "sys", "row": 2, "col": 2},
                {"id": "ddr", "label": "DDR Ctrl", "domain": "sys", "row": 3, "col": 1},
            ],
            "edges": [
                {"from": "cpu", "to": "ic", "kind": "axi-mm", "width": 64},
                {"from": "dma", "to": "ic", "kind": "axi-mm", "width": 64},
                {"from": "eth", "to": "ic", "kind": "axi-stream", "width": 32},
                {"from": "ic", "to": "uart", "kind": "axi-lite", "width": 32},
                {"from": "ic", "to": "spi", "kind": "axi-lite", "width": 32},
                {"from": "ic", "to": "gpio", "kind": "axi-lite", "width": 32},
                {"from": "ic", "to": "ddr", "kind": "axi-mm", "width": 128},
            ],
        }
        spec_path = tmp / "hub.json"
        out = tmp / "hub.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="hub-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="hub-render")
        run([PY, VALIDATE, str(out)], label="hub-validate")


def test_spec_validator_rejects_overlapping_blocks() -> None:
    """Overlap from a `w`/`h` override or quarter-step placement is an error."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        a = {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0}
        b = {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 1}
        edge = [{"from": "a", "to": "b", "kind": "generic", "width": "bus"}]
        wide = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [dict(a, w=460), b],
            "edges": edge,
        }
        _write_and_check(tmp, "overlap_w.json", wide, 1, "overlap-w")
        quarter = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [a, dict(b, col=0.25)],
            "edges": edge,
        }
        _write_and_check(tmp, "overlap_quarter.json", quarter, 1, "overlap-quarter")


def test_spec_validator_rejects_oversized_label() -> None:
    """A block label that cannot fit inside its block is an error."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        bad = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "domain": "d", "row": 0, "col": 0,
                 "label": "An extremely long block label that cannot possibly fit"},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 1},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "generic", "width": "bus"}],
        }
        _write_and_check(tmp, "long_label.json", bad, 1, "long-label")


def test_edge_label_ergonomics() -> None:
    """String labels, bus-notation widths, and no doubled kind prefix."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 1},
                {"id": "c", "label": "C", "domain": "d", "row": 1, "col": 0},
                {"id": "e", "label": "E", "domain": "d", "row": 1, "col": 1},
            ],
            "edges": [
                {"from": "a", "to": "b", "kind": "axi-mm", "label": "IRQ"},
                {"from": "a", "to": "c", "kind": "axi-mm", "width": "AXI-MM 64b"},
                {"from": "c", "to": "e", "kind": "generic", "width": "[31:0]"},
            ],
        }
        spec_path = tmp / "labels.json"
        out = tmp / "labels.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="labels-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="labels-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            if ">IRQ<" not in svg:
                FAILURES.append("[labels] string label 'IRQ' was not drawn")
            if "AXI-MM AXI-MM" in svg:
                FAILURES.append("[labels] kind prefix was doubled")
            if "[31:0]" not in svg:
                FAILURES.append("[labels] bus-notation width was not drawn")


def test_bidirectional_and_repeated_edges() -> None:
    """`dir: both` draws two heads; a repeated pair gets a suffixed id."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "cpu", "label": "CPU", "domain": "d", "row": 0, "col": 0},
                {"id": "mem", "label": "MEM", "domain": "d", "row": 0, "col": 1},
            ],
            "edges": [
                {"from": "cpu", "to": "mem", "kind": "axi-mm", "width": 64,
                 "dir": "both"},
                {"from": "cpu", "to": "mem", "kind": "axi-lite", "label": "cfg"},
            ],
        }
        spec_path = tmp / "bidir.json"
        out = tmp / "bidir.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="bidir-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="bidir-render")
        run([PY, VALIDATE, str(out)], label="bidir-validate")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            if 'marker-start="url(#ah-solid-start)"' not in svg:
                FAILURES.append("[bidir] dir:both did not draw a start arrowhead")
            if 'id="ah-solid-start"' not in svg:
                FAILURES.append("[bidir] dir:both references an undefined start marker")
            if 'id="ah-axil-start"' in svg:
                FAILURES.append("[bidir] start marker emitted for a one-way kind")
            if 'id="edge_cpu_to_mem-2"' not in svg:
                FAILURES.append("[bidir] repeated pair did not get a suffixed id")
            ids = re.findall(r'\sid="([^"]+)"', svg)
            if len(ids) != len(set(ids)):
                FAILURES.append("[bidir] duplicate SVG ids emitted")


def test_control_edge_kind() -> None:
    """`control` is a dashed sequencing wire with its own head and legend row."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "fsm", "label": "FSM", "domain": "d", "row": 0, "col": 0},
                {"id": "dp", "label": "datapath", "domain": "d", "row": 0, "col": 1},
            ],
            "edges": [
                {"from": "fsm", "to": "dp", "kind": "control", "label": "start"},
            ],
        }
        spec_path = tmp / "control.json"
        out = tmp / "control.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="control-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="control-render")
        run([PY, VALIDATE, str(out)], label="control-validate")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            edge = re.search(r'<path id="edge_fsm_to_dp"[^>]*>', svg)
            if not edge:
                FAILURES.append("[control] edge path missing")
            else:
                if 'marker-end="url(#ah-ctl)"' not in edge.group(0):
                    FAILURES.append("[control] edge does not use the control head")
                if "stroke-dasharray" not in edge.group(0):
                    FAILURES.append("[control] control edge is not dashed")
            if 'id="ah-ctl"' not in svg:
                FAILURES.append("[control] ah-ctl marker not defined")
            if "Control / sequencing" not in svg:
                FAILURES.append("[control] legend row missing")


def test_roles_colour_by_function() -> None:
    """Role blocks take the role's accent bar; a domain only roles use leaves
    the legend."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"core": {"freq_mhz": 150}},
            "roles": {
                "dp": {"label": "Datapath"},
                "ctl": {"label": "Control", "color": "#FEF3C7", "border": "#D97706"},
            },
            "blocks": [
                {"id": "src", "label": "src", "external": True, "row": 0, "col": 0},
                {"id": "dct", "label": "dct", "role": "dp", "domain": "core",
                 "row": 0, "col": 1},
                {"id": "fsm", "label": "fsm", "role": "ctl", "row": 1, "col": 1},
            ],
            "edges": [
                {"from": "src", "to": "dct", "kind": "axi-stream", "width": 16},
                {"from": "fsm", "to": "dct", "kind": "control", "label": "start"},
            ],
        }
        spec_path = tmp / "roles.json"
        out = tmp / "roles.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="roles-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="roles-render")
        run([PY, VALIDATE, str(out)], label="roles-validate")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            render = _skill_module("render")
            card = render.THEMES["light"]["card"]
            bars = _accent_bars(out)
            # The role's border is its accent (pushed to AA on the card); the
            # role, not the block's clock domain, colours the bar.
            want_fsm = render.ensure_contrast("#D97706", card)
            if [f for _s, f, *_ in bars.get("fsm", [])] != [want_fsm]:
                FAILURES.append("[roles] explicit role border not used for the accent: "
                                f"{bars.get('fsm')}")
            if [f for _s, f, *_ in bars.get("dct", [])] != ["#2563eb"]:
                FAILURES.append("[roles] auto role palette not used for the accent: "
                                f"{bars.get('dct')}")
            if ">Functions<" not in svg or ">Datapath<" not in svg:
                FAILURES.append("[roles] legend has no Functions section")
            if "Clock domains" in svg or "150 MHz" in svg:
                FAILURES.append("[roles] domain used only by role blocks still in legend")

        bad = {
            "domains": {"a": {}, "b": {}},
            "roles": {"dp": {}},
            "blocks": [
                {"id": "x", "role": "nope", "row": 0, "col": 0},
                {"id": "y", "role": "dp", "external": True, "row": 0, "col": 1},
                {"id": "z", "role": "dp", "domain": "a", "domain_b": "b",
                 "row": 0, "col": 2},
            ],
            "edges": [],
        }
        path = tmp / "roles_bad.json"
        path.write_text(json.dumps(bad), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], expect_rc=1, label="roles-bad")
        for needle in ("role 'nope' is not declared",
                       "'role' does not apply to external blocks",
                       "'role' and 'domain_b' both set the accent"):
            if needle not in proc.stdout:
                FAILURES.append(f"[roles-bad] missing error {needle!r}: {proc.stdout!r}")

        single = {
            "domains": {"core": {}},
            "blocks": [{"id": f"b{i}", "domain": "core", "row": 0, "col": i}
                       for i in range(4)],
            "edges": [],
        }
        path = tmp / "single.json"
        path.write_text(json.dumps(single), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], label="single-domain-hint")
        if 'SINGLE_DOMAIN: every block is on clock domain "core"' not in proc.stdout:
            FAILURES.append(f"[single-domain-hint] hint missing: {proc.stdout!r}")


def test_auto_theme_round_trips() -> None:
    """`auto` is the light render plus CSS that turns it into the dark render.

    Stripping the stylesheet and classes must give back the light SVG, and
    applying the dark rules to the attributes must give back the dark one, so
    neither theme drifts from what `--theme light|dark` draws."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = ROOT / "test_spec_soc.json"
        outs = {}
        for theme in ("light", "dark", "auto"):
            out = tmp / f"soc_{theme}.svg"
            run([PY, RENDER, "--theme", theme, str(spec), str(out)],
                label=f"auto-render-{theme}")
            if not out.is_file():
                return
            outs[theme] = out.read_text(encoding="utf-8")
        run([PY, VALIDATE, str(tmp / "soc_auto.svg")], label="auto-validate")
        auto = outs["auto"]
        style = re.search(r"\n  <style>\n(.*?)\n  </style>", auto, re.DOTALL)
        if not style or "@media (prefers-color-scheme: dark)" not in style.group(1):
            FAILURES.append("[auto] no prefers-color-scheme stylesheet")
            return
        # Every rule is scoped to the root element's id, so an inlined SVG
        # cannot restyle the rest of the page.
        root = re.search(r'<svg id="(hd-[0-9a-f]+)"', auto)
        if not root:
            FAILURES.append("[auto] root <svg> carries no hd- id")
            return
        selectors = re.findall(r"^\s*([^{}@\n]+?) \{", style.group(1), re.MULTILINE)
        unscoped = [sel for sel in selectors if not sel.startswith(f"#{root.group(1)}")]
        if unscoped:
            FAILURES.append(f"[auto] stylesheet rules not scoped to the root: {unscoped}")
        rules = dict(re.findall(r"\.(hd-dk\d+) \{ ([^}]*) \}", style.group(1)))
        bg = re.findall(rf"#{root.group(1)} \{{ (background:#[0-9a-fA-F]+) \}}",
                        style.group(1))
        body = auto.replace(style.group(0), "").replace(f' id="{root.group(1)}"', "", 1)
        used = set(re.findall(r' class="(hd-dk\d+)"', body))
        if used != set(rules):
            FAILURES.append(f"[auto] classes without rules or rules without use: "
                            f"{sorted(used ^ set(rules))}")
        if len(bg) != 2:
            FAILURES.append(f"[auto] expected light+dark canvas background, got {bg}")
            return

        def unstyled(svg):
            return svg.replace(f' style="{bg[0]}"', "").replace(f' style="{bg[1]}"', "")

        light_back = re.sub(r' class="hd-dk\d+"', "", body)
        if light_back != unstyled(outs["light"]):
            FAILURES.append("[auto] auto minus stylesheet is not the light render")

        def apply_dark(m):
            tag, cls = m.group(1), m.group(2)
            for decl in rules.get(cls, "").split("; "):
                k, v = decl.split(": ")
                tag = re.sub(rf'(\s){re.escape(k)}="[^"]*"', rf'\g<1>{k}="{v}"', tag)
            return tag

        dark_back = re.sub(r'(<[^<>]*?) class="(hd-dk\d+)"', apply_dark, body)
        if dark_back != unstyled(outs["dark"]):
            FAILURES.append("[auto] auto with dark rules applied is not the dark render")
        if '<title>' not in auto or 'role="img"' not in auto:
            FAILURES.append("[auto] missing accessible title / role")


def test_validator_reports_isolated_warning() -> None:
    """Warnings are reported but never change the exit code."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 1},
                {"id": "lonely", "label": "Lonely", "domain": "d", "row": 1, "col": 1},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "generic", "width": "bus"}],
        }
        spec_path = tmp / "warn.json"
        out = tmp / "warn.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, RENDER, str(spec_path), str(out)], label="warn-render")
        proc = run([PY, VALIDATE, str(out)], label="warn-validate")
        if proc is not None and "ISOLATED" not in (proc.stdout or ""):
            FAILURES.append("[warn] unconnected block did not raise ISOLATED")


def test_renderer_sanitizes_svg_ids() -> None:
    """Spec ids with spaces or slashes must not break url(#...) references."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"fast": {"color": "#42A5F5"}, "slow": {"color": "#66BB6A"}},
            "blocks": [
                {"id": "DMA / SG", "label": "DMA", "domain": "fast",
                 "domain_b": "slow", "row": 0, "col": 0},
                {"id": "b", "label": "B", "domain": "fast", "row": 0, "col": 1},
            ],
            "edges": [{"from": "DMA / SG", "to": "b", "kind": "axi-mm", "width": 32}],
        }
        spec_path = tmp / "ids.json"
        out = tmp / "ids.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, RENDER, str(spec_path), str(out)], label="ids-render")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            refs = set(re.findall(r"url\(#([^)]+)\)", svg))
            declared = set(re.findall(r'\sid="([^"]+)"', svg))
            missing = {r for r in refs if r not in declared}
            if missing:
                FAILURES.append(f"[ids] dangling url() references: {sorted(missing)}")


def test_render_rejects_broken_spec_without_traceback() -> None:
    """A malformed spec is a numbered message, not a KeyError traceback."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec_path = tmp / "broken.json"
        out = tmp / "broken.svg"
        spec_path.write_text(json.dumps({
            "domains": {}, "edges": [],
            "blocks": [{"id": "a", "label": "A", "row": 0}],
        }), encoding="utf-8")
        proc = run([PY, RENDER, str(spec_path), str(out)],
                   label="broken-render", expect_rc=1)
        if proc is not None:
            if "Traceback" in (proc.stderr or ""):
                FAILURES.append("[broken-render] spec error surfaced as a traceback")
            if out.exists():
                FAILURES.append("[broken-render] wrote an SVG for a rejected spec")


def test_edge_port_side_hints() -> None:
    """`from_side` / `to_side` steer which face a wire uses, without coordinates."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 2},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "axi-mm", "width": 64,
                       "from_side": "bottom", "to_side": "bottom"}],
        }
        spec_path = tmp / "sides.json"
        out = tmp / "sides.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="sides-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="sides-render")
        run([PY, VALIDATE, str(out)], label="sides-validate")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            d = _path_d_for(svg, "edge_a_to_b")
            if d is None:
                FAILURES.append("[sides] no edge path")
                return
            pts = [seg[0] for seg in _segments_from_d(d)]
            pts.append(_segments_from_d(d)[-1][1])
            # Both blocks are row 0 (y 36..126); leaving and entering via the
            # bottom face means both endpoints sit on y == 126.
            if abs(pts[0][1] - 126.0) > 0.5 or abs(pts[-1][1] - 126.0) > 0.5:
                FAILURES.append(f"[sides] hints ignored, path is {d}")

        # A hint on one end only must leave the other end to geometry. Forcing
        # the opposite face there drove the wire into the far side of its
        # target and entered it tangentially (PERPENDICULAR).
        one = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                {"id": "mid", "label": "Mid", "domain": "d", "row": 1, "col": 0},
                {"id": "b", "label": "B", "domain": "d", "row": 2, "col": 0},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "axi-mm", "width": 64,
                       "from_side": "right"}],
        }
        one_path = tmp / "one_side.json"
        one_out = tmp / "one_side.svg"
        one_path.write_text(json.dumps(one), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(one_path)], label="one-side-spec")
        run([PY, RENDER, str(one_path), str(one_out)], label="one-side-render")
        run([PY, VALIDATE, str(one_out)], label="one-side-validate")


def test_spec_validator_rejects_bad_port_side() -> None:
    """A `from_side` that is not a real face is a spec error."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        bad = {
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 0},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 1},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "generic", "width": "bus",
                       "from_side": "north"}],
        }
        _write_and_check(tmp, "bad_side.json", bad, 1, "bad-port-side")


def test_port_side_hint_does_not_route_through_own_block() -> None:
    """A hint may not send the wire back through the block it just left.

    The endpoint blocks are exempt from the router's clearance halo so the
    port stub can start on the face. Exempting them from the block itself as
    well let `from_side: "right"` on a right-to-left edge draw a straight line
    back across the source block.
    """
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "legend": False,
            "domains": {"d": {"color": "#42A5F5"}},
            "blocks": [
                {"id": "a", "label": "A", "domain": "d", "row": 0, "col": 1},
                {"id": "b", "label": "B", "domain": "d", "row": 0, "col": 0},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "axi-mm", "width": 64,
                       "from_side": "right"}],
        }
        spec_path = tmp / "thru.json"
        out = tmp / "thru.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="hint-thru-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="hint-thru-render")
        run([PY, VALIDATE, str(out)], label="hint-thru-validate")
        if out.is_file():
            d = _path_d_for(out.read_text(encoding="utf-8"), "edge_a_to_b")
            if d is None:
                FAILURES.append("[hint-thru] no edge path")
                return
            # Block 'a' occupies col 1 of the default grid.
            own_rect = (376.0, 36.0, 596.0, 126.0)
            if any(_seg_hits_rect(seg, own_rect) for seg in _segments_from_d(d)):
                FAILURES.append(
                    f"[hint-thru] wire crosses its own source block: {d}"
                )


def update_samples() -> int:
    """Regenerate every tracked sample SVG in place (--update-samples)."""
    for spec, light_name, dark_name in SAMPLE_SNAPSHOTS:
        for dark, name in ((False, light_name), (True, dark_name)):
            if name is None:
                continue
            if _render_sample(spec, ROOT / name, dark, f"update-{name}"):
                print(f"  wrote {name}")
    if FAILURES:
        print("FAIL (errors while regenerating samples)")
        for f in FAILURES:
            print(f"  {f}")
        return 1
    print("samples updated")
    return 0


def test_optional_mono_subtitle_notes() -> None:
    """Optional blocks dash and get a legend row; mono names; header and footnote."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "title": "Encoder",
            "subtitle": "one clock domain",
            "notes": ["Output has no backpressure: the sink must accept every byte."],
            "domains": {"core": {}},
            "blocks": [
                {"id": "src", "label": "Video in", "external": True, "row": 0, "col": 0},
                {"id": "csc", "label": "rgb_to_ycbcr", "mono": True, "optional": True,
                 "domain": "core", "row": 0, "col": 1},
                {"id": "dct", "lines": ["dct_2d", "row/column", "+ transpose"],
                 "mono": True, "domain": "core", "row": 0, "col": 2},
            ],
            "edges": [
                {"from": "src", "to": "csc", "kind": "axi-stream", "width": 24},
                {"from": "csc", "to": "dct", "kind": "generic", "width": 16},
            ],
        }
        spec_path = tmp / "opt.json"
        out = tmp / "opt.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, VALIDATE_SPEC, str(spec_path)], label="opt-spec")
        run([PY, RENDER, str(spec_path), str(out)], label="opt-render")
        run([PY, VALIDATE, str(out)], label="opt-validate")
        if out.is_file():
            svg = out.read_text(encoding="utf-8")
            csc = re.search(r'<rect id="csc"[^>]*>', svg)
            if not csc or 'stroke-dasharray="3,3"' not in csc.group(0):
                FAILURES.append("[optional] optional block border is not dashed")
            if ">Optional (generate)<" not in svg:
                FAILURES.append("[optional] legend has no optional-block row")
            for name in ("rgb_to_ycbcr", "dct_2d"):
                m = re.search(rf'<text[^>]*>{name}</text>', svg)
                if not m or "monospace" not in m.group(0):
                    FAILURES.append(f"[mono] {name} is not set in monospace")
            detail = re.search(r'<text[^>]*>row/column</text>', svg)
            if not detail or 'font-weight="400"' not in detail.group(0):
                FAILURES.append("[lines] detail line is not set lighter than the name")
            if ">one clock domain</text>" not in svg:
                FAILURES.append("[subtitle] subtitle not drawn")
            note = re.search(r'<text[^>]*data-role="note"[^>]*>Output has', svg)
            height = re.search(r'<svg[^>]* height="(\d+)"', svg)
            ny = re.search(r'y="(\d+)"', note.group(0)) if note else None
            if not note or not height or not ny or int(ny.group(1)) >= int(height.group(1)):
                FAILURES.append("[notes] footnote missing or outside the canvas")

        bad = {
            "subtitle": 3,
            "notes": ["ok", ""],
            "domains": {"core": {}},
            "blocks": [
                {"id": "a", "label": "a", "external": True, "optional": True,
                 "row": 0, "col": 0},
                {"id": "b", "label": "b", "domain": "core", "mono": "yes",
                 "row": 0, "col": 1},
            ],
            "edges": [],
        }
        path = tmp / "opt_bad.json"
        path.write_text(json.dumps(bad), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], expect_rc=1, label="opt-bad")
        for needle in ("subtitle: must be a string",
                       "notes: must be a non-empty list",
                       "'optional' does not apply to external blocks",
                       "'mono' must be a JSON boolean"):
            if needle not in proc.stdout:
                FAILURES.append(f"[opt-bad] missing error {needle!r}: {proc.stdout!r}")


def _edge_paths(svg):
    """{edge id: [(x, y), ...]} for every routed edge in a rendered SVG."""
    out = {}
    for eid, d in re.findall(r'<path id="(edge_[^"]+)" d="([^"]+)"', svg):
        nums = [float(v) for v in re.findall(r"-?[\d.]+", d)]
        out[eid] = list(zip(nums[::2], nums[1::2], strict=True))
    return out


def test_net_branches_price_the_trunk() -> None:
    """A net member pays for the trunk it rides, so it never detours along it.

    With every tree node a free start, a target on the source's own row was
    routed down the whole trunk and back up. The member must get its straight
    wire, each junction dot must sit where its member leaves the tree, and a
    straight first member must still be branchable."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        fan = {
            "domains": {"clk": {}},
            "blocks": [
                {"id": "A", "domain": "clk", "row": 0, "col": 0},
                {"id": "c", "domain": "clk", "row": 0, "col": 2},
                {"id": "d", "domain": "clk", "row": 1, "col": 2},
                {"id": "e", "domain": "clk", "row": 2, "col": 2},
            ],
            "edges": [{"from": "A", "to": t, "kind": "control", "net": "n", "width": 1}
                      for t in ("c", "d", "e")],
        }
        straight = {
            "domains": {"clk": {}},
            "blocks": [
                {"id": "A", "domain": "clk", "row": 0, "col": 0},
                {"id": "e", "domain": "clk", "row": 0, "col": 3},
                {"id": "d", "domain": "clk", "row": 1, "col": 1},
            ],
            "edges": [
                {"from": "A", "to": "e", "kind": "control", "net": "n", "width": 1},
                {"from": "A", "to": "d", "kind": "control", "net": "n", "width": 1,
                 "to_side": "top"},
            ],
        }
        # Leaving the tree is a corner like any other: with the first turn off
        # it free, A->C tied a 3-corner route with its clear 1-corner one.
        turn = {
            "grid": {"cell_w": 40, "cell_h": 40, "gutter_x": 0, "gutter_y": 100},
            "domains": {"clk": {}},
            "blocks": [
                {"id": "A", "domain": "clk", "row": 0, "col": 0},
                {"id": "B", "domain": "clk", "row": 0.75, "col": 4.75, "h": 30},
                {"id": "C", "domain": "clk", "row": 0.5, "col": 5.5, "h": 30},
            ],
            "edges": [
                {"from": "A", "to": "B", "kind": "control", "net": "n", "width": 1},
                {"from": "A", "to": "C", "kind": "control", "net": "n", "width": 1,
                 "to_side": "top"},
            ],
        }
        # A tree too short to keep 24px clear of its target everywhere: the
        # member must still join it with a dot, not fall back to its own wire.
        short = {
            "grid": {"cell_h": 30, "gutter_x": 24},
            "domains": {"clk": {}},
            "blocks": [
                {"id": "a", "domain": "clk", "row": 0, "col": 0},
                {"id": "b", "domain": "clk", "row": 0, "col": 1},
            ],
            "edges": [{"from": "a", "to": "b", "kind": "control", "net": "n", "width": w}
                      for w in (1, 2)],
        }
        for name, spec in (("fan", fan), ("straight", straight), ("turn", turn),
                           ("short", short)):
            spec_path = tmp / f"{name}.json"
            out = tmp / f"{name}.svg"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            run([PY, RENDER, str(spec_path), str(out)], label=f"net-{name}-render")
            if not out.is_file():
                continue
            run([PY, VALIDATE, str(out)], label=f"net-{name}-validate")
            svg = out.read_text(encoding="utf-8")
            paths = _edge_paths(svg)
            dots = [(float(x), float(y)) for x, y in re.findall(
                r'<circle cx="([\d.]+)" cy="([\d.]+)"[^>]*data-role="junction"', svg)]
            if len(dots) != len(spec["edges"]) - 1:
                FAILURES.append(f"[net-{name}] expected a junction per branch, got {dots}")
            # Two dots on one point: a branch rode the trunk past its real
            # junction instead of starting there.
            if len(set(dots)) != len(dots):
                FAILURES.append(f"[net-{name}] junction dots coincide: {dots}")
            for x, y in dots:
                # The point just past a junction belongs to one member only:
                # a dot drawn earlier on the trunk would have two.
                leaving = [eid for eid, pts in paths.items()
                           if (x, y) in pts and pts.index((x, y)) + 1 < len(pts)
                           and not any(pts[pts.index((x, y)) + 1] in other
                                       for oid, other in paths.items() if oid != eid)]
                if not leaving:
                    FAILURES.append(f"[net-{name}] junction {(x, y)} is not where "
                                    f"any member leaves the tree: {paths}")
        if (tmp / "fan.svg").is_file():
            c = _edge_paths((tmp / "fan.svg").read_text(encoding="utf-8")).get("edge_A_to_c")
            if not c or len(c) != 2:
                FAILURES.append(f"[net-fan] A->c should be one straight segment, got {c}")
        if (tmp / "turn.svg").is_file():
            c = _edge_paths((tmp / "turn.svg").read_text(encoding="utf-8")).get("edge_A_to_C")
            if not c or len(c) != 3:
                FAILURES.append(f"[net-turn] A->C should take its 1-corner route, got {c}")


def test_auto_theme_scope_tracks_dark() -> None:
    """Two auto SVGs that differ only in dark mode get different scope ids.

    An explicit role colour keeps its fill in dark mode while the palette one
    darkens, so the light renders match. Scoping on the light render alone
    gave both the same id, and inlined together one repainted the other."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        base = {"legend": "none", "domains": {"clk": {}}, "edges": [],
                "blocks": [{"id": "x", "domain": "clk", "role": "r", "row": 0, "col": 0}]}
        ids = []
        for name, role in (("palette", {}), ("explicit", {"color": "#DBEAFE"})):
            spec_path = tmp / f"{name}.json"
            out = tmp / f"{name}.svg"
            spec_path.write_text(json.dumps(dict(base, roles={"r": role})), encoding="utf-8")
            run([PY, RENDER, "--theme", "auto", str(spec_path), str(out)],
                label=f"auto-scope-{name}")
            if not out.is_file():
                return
            m = re.search(r'<svg id="(hd-[0-9a-f]+)"', out.read_text(encoding="utf-8"))
            ids.append(m.group(1) if m else None)
        if None in ids or ids[0] == ids[1]:
            FAILURES.append(f"[auto-scope] dark-only difference shares a scope id: {ids}")


def test_validator_flags_loop_on_net_member() -> None:
    """A net member that detours is a LOOP like any other wire.

    Its sibling's trunk runs along the straight path; that is the net's own
    wire, not a lane conflict, so it must not excuse the detour."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="200" '
            'viewBox="0 0 420 200">\n'
            '  <rect id="a" x="10"  y="40" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <rect id="b" x="300" y="40" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <rect id="c" x="300" y="120" width="80" height="40" fill="#42A5F5" '
            'stroke="#0D47A1"/>\n'
            '  <path id="loop" d="M 90,60 L 120,60 L 120,100 L 270,100 L 270,60 L 300,60" '
            'stroke="#000" stroke-width="2" fill="none" data-net="a/n/right"/>\n'
            '  <path id="trunk" d="M 90,60 L 200,60 L 200,140 L 300,140" '
            'stroke="#000" stroke-width="2" fill="none" data-net="a/n/right"/>\n'
            '</svg>\n'
        )
        out = tmp / "netloop.svg"
        out.write_text(svg, encoding="utf-8")
        proc = run([PY, VALIDATE, str(out)], expect_rc=1, label="validate-net-loop")
        if "LOOP: arrow 'loop'" not in proc.stdout:
            FAILURES.append(f"[validate-net-loop] expected LOOP on the net member, "
                            f"got: {proc.stdout.strip()!r}")


def test_net_identity_includes_face_and_escapes() -> None:
    """`data-net` names one tree: the source face is part of it, and ids
    containing `/` cannot make two different nets look like one."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"clk": {}},
            "blocks": [
                {"id": "a/b", "domain": "clk", "row": 0, "col": 0},
                {"id": "a", "domain": "clk", "row": 1, "col": 0},
                {"id": "x", "domain": "clk", "row": 0, "col": 1},
                {"id": "y", "domain": "clk", "row": 1, "col": 1},
            ],
            "edges": [
                {"from": "a/b", "to": "x", "net": "c", "width": 1},
                {"from": "a", "to": "y", "net": "b/c", "width": 1},
            ],
        }
        spec_path = tmp / "ids.json"
        out = tmp / "ids.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, RENDER, str(spec_path), str(out)], label="net-ids-render")
        if out.is_file():
            nets = re.findall(r'data-net="([^"]*)"', out.read_text(encoding="utf-8"))
            if len(nets) != 2 or len(set(nets)) != 2:
                FAILURES.append(f"[net-ids] two different nets share a data-net: {nets}")


def test_spec_validator_reports_non_object_route_on_net() -> None:
    """A malformed `route` on a net member is a spec error, not a traceback."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "domains": {"clk": {}},
            "blocks": [
                {"id": "a", "domain": "clk", "row": 0, "col": 0},
                {"id": "b", "domain": "clk", "row": 0, "col": 1},
            ],
            "edges": [{"from": "a", "to": "b", "net": "n", "width": 1,
                       "route": "direct"}],
        }
        path = tmp / "route_str.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        proc = run([PY, VALIDATE_SPEC, str(path)], expect_rc=1, label="net-route-str")
        if "'route' must be an object" not in proc.stdout or "Traceback" in proc.stderr:
            FAILURES.append(f"[net-route-str] expected a spec error, got "
                            f"stdout={proc.stdout!r} stderr={proc.stderr!r}")


def test_column_lanes_stop_above_notes() -> None:
    """Notes are a footnote under the drawing, not inside a clock domain."""
    with _tmpdir() as tmp:
        tmp = Path(tmp)
        spec = {
            "notes": ["First footnote.", "Second footnote."],
            "domains": {"clk": {}, "io": {}},
            "lanes": {"clk": {"cols": [0]}, "io": {"cols": [1]}},
            "blocks": [
                {"id": "a", "domain": "clk", "row": 0, "col": 0},
                {"id": "b", "domain": "io", "row": 0, "col": 1},
            ],
            "edges": [{"from": "a", "to": "b", "width": 8}],
        }
        spec_path = tmp / "lanes_notes.json"
        out = tmp / "lanes_notes.svg"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([PY, RENDER, str(spec_path), str(out)], label="lanes-notes-render")
        if not out.is_file():
            return
        run([PY, VALIDATE, str(out)], label="lanes-notes-validate")
        svg = out.read_text(encoding="utf-8")
        note_ys = [float(y) for y in re.findall(
            r'<text[^>]* y="([\d.]+)"[^>]*data-role="note"', svg)]
        lanes = re.findall(r'<rect id="lane_\w+" x="[\d.]+" y="([\d.]+)" '
                           r'width="[\d.]+" height="([\d.]+)"', svg)
        if len(note_ys) != 2 or len(lanes) != 2:
            FAILURES.append(f"[lanes-notes] expected 2 notes and 2 lanes, got "
                            f"{note_ys} / {lanes}")
            return
        # A note's glyphs reach about one font size (13px) above its baseline.
        top_of_notes = min(note_ys) - 13
        for y, h in lanes:
            if float(y) + float(h) > top_of_notes:
                FAILURES.append(f"[lanes-notes] lane bottom {float(y) + float(h)} runs "
                                f"into the notes (top {top_of_notes})")


def main() -> int:
    test_validator_fixture()
    test_spec_validator_passes_on_test_spec()
    test_spec_validator_catches_bad_spec()
    test_spec_validator_strict_types()
    test_spec_validator_authoring_hints()
    test_spec_validator_chain_wrap_hint()
    test_spec_validator_rejects_extraction_metadata()
    test_renderer_light()
    test_renderer_dark()
    test_groups_render_and_skip_geometry()
    test_spec_validator_rejects_unknown_group_ref()
    test_lanes_render_and_skip_geometry()
    test_lanes_column_orientation()
    test_spec_validator_rejects_lane_with_both_rows_and_cols()
    test_spec_validator_rejects_unknown_lane_domain()
    test_legend_card_renders_top_right()
    test_renderer_can_hide_legend()
    test_bands_render_and_skip_geometry()
    test_band_label_can_be_suppressed()
    test_renderer_escapes_attribute_quotes()
    test_external_side_hint_controls_endpoint()
    test_external_domain_card_and_accent()
    test_cdc_side_places_accent_bars()
    test_style_meets_contrast()
    test_accent_keeps_hue()
    test_accent_bar_geometry()
    test_bus_kinds_distinct()
    test_short_hex_skip_spec_check()
    test_validators_agree_on_narrow_labels()
    test_text_legible_over_stacked_regions()
    test_regions_clear_title()
    test_hidden_region_header_fails()
    test_legend_clears_region_text()
    test_region_past_blocks_fits()
    test_validator_counts_letter_spacing()
    test_cdc_wire_lands_on_its_clock_face()
    test_cdc_face_hints()
    test_multiline_block_labels_render()
    test_renderer_lanes_sample()
    test_renderer_soc_sample()
    test_renderer_mjpeg_sample()
    test_net_spec_rules()
    test_net_branches_price_the_trunk()
    test_validator_flags_loop_on_net_member()
    test_auto_theme_scope_tracks_dark()
    test_net_identity_includes_face_and_escapes()
    test_spec_validator_reports_non_object_route_on_net()
    test_column_lanes_stop_above_notes()
    test_renderer_opentitan_sample()
    test_renderer_opentitan_depth2_sample()
    test_renderer_depth2_sample()
    test_sample_snapshots()
    test_renderer_omits_unknown_clock_frequency()
    test_renderer_routes_same_row_reverse_edges_in_gutter()
    test_spec_validator_accepts_route_and_label()
    test_spec_validator_rejects_bad_route_label()
    test_renderer_honors_explicit_route_points()
    test_spec_validator_accepts_block_size_overrides()
    test_renderer_honors_block_size_overrides()
    test_renderer_lane_assignment_ignores_edge_order()
    test_renderer_offsets_vertical_edge_labels_from_wire()
    test_renderer_direct_mode_is_orthogonal()
    test_spec_validator_rejects_diagonal_route_points()
    test_validator_flags_diagonal_segment_in_svg()
    test_validator_flags_tangential_block_exit()
    test_validator_reports_perpendicular_on_named_endpoint_block()
    test_validator_flags_floating_endpoint()
    test_validator_flags_overlapping_arrow_segments()
    test_validator_flags_unnecessary_loop()
    test_validator_flags_overlapping_text()
    test_validator_allows_detour_around_block()
    test_validator_allows_detour_around_text()
    test_router_goes_around_obstacles()
    test_hub_fanout_renders_clean()
    test_spec_validator_rejects_overlapping_blocks()
    test_spec_validator_rejects_oversized_label()
    test_edge_label_ergonomics()
    test_bidirectional_and_repeated_edges()
    test_control_edge_kind()
    test_roles_colour_by_function()
    test_optional_mono_subtitle_notes()
    test_auto_theme_round_trips()
    test_validator_reports_isolated_warning()
    test_renderer_sanitizes_svg_ids()
    test_render_rejects_broken_spec_without_traceback()
    test_edge_port_side_hints()
    test_spec_validator_rejects_bad_port_side()
    test_port_side_hint_does_not_route_through_own_block()
    test_malformed_lines_is_a_spec_error()
    test_label_not_penalised_by_own_wire()
    test_explicit_label_offsets_apply_on_both_axes()
    test_outer_lane_stays_inside_canvas()
    test_small_margin_wire_routes_around_row()
    test_two_wires_share_outer_ring()
    test_spec_validator_rejects_direct_with_hints_or_net()
    test_net_member_explicit_label_segment_uses_full_path()
    test_duplicate_edge_ids_never_collide()
    test_router_avoids_fixed_wires()
    test_validator_warns_wire_near_foreign_block()
    test_adjacent_wired_blocks_route_straight()
    test_staggered_facing_ports_bend_mid_gap()
    test_stub_length_rules()
    test_stub_ignores_block_beside_port()
    test_validator_trusts_renderer_names()
    test_unrelated_stubs_keep_their_own_lines()
    test_squeeze_warning_names_every_wire_drawn_close()
    test_net_member_never_crosses_its_trunk()
    test_facing_stubs_agree()
    test_validator_self_crossing()
    test_validator_partial_names_fall_back_to_geometry()
    test_squeezed_wire_keeps_off_foreign_blocks()
    test_stub_line_overlaps_do_not_grow()
    test_router_charges_crossings_at_lattice_nodes()
    test_soc_sample_has_no_crossings()
    test_wire_never_runs_along_own_block_face()
    test_no_clear_channel_squeezes_past_blocks()
    test_install()

    if FAILURES:
        print("FAIL")
        for f in FAILURES:
            print(f"  {f}")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    if "--update-samples" in sys.argv[1:]:
        raise SystemExit(update_samples())
    raise SystemExit(main())
