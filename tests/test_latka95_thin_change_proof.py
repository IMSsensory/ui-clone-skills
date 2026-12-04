# Modified by IMSsensory (fork): latka 95 (IMSsensory) - thin hover change proof tests.
"""Latka 95: full-ROI image proof for a hover change too thin for change points.

Material: live probe of latka 93, `.button--text` (frames 50-125 of both sides
in tests/fixtures/latka95_button_text_frames.npz; the action onset is frame 61).
The reference shows a 199 x 1 px line at y=32, the implementation of that run
showed none (5 scattered pixels, maximum 36 of 255).
"""
from __future__ import annotations

import difflib
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"
HSC = ROOT / "skills" / "visual-debug" / "scripts" / "hover-state-compare.sh"
HELPER = ROOT / "scripts" / "verify" / "lib" / "thin_change_proof.py"
SCAN = ROOT / "scripts" / "verify" / "lib" / "hover_index_scan.py"
FIXTURE = ROOT / "tests" / "fixtures" / "latka95_button_text_frames.npz"
PREIMAGE_REV = "548f2ef"
BEGIN = "# >>> latka 95 (IMSsensory)"
END = "# <<< latka 95"
MARKER = "latka 95 (IMSsensory)"

sys.path.insert(0, str(HELPER.parent))
import thin_change_proof as tcp  # noqa: E402

H, W = 42, 224
BG = 200
INK = 34
ONSET = 61


# ── synthetic frames ────────────────────────────────────────────────────────

def _sequence(line=None, n=120, ramp=(18, 8), noise=2, seed=0, jpeg=None, ink=INK, flicker=False,
              specks=None):
    """line = (y, thickness, x0, x1) or None; ramp = (delay after ONSET, frames)."""
    rng = np.random.default_rng(seed)
    out = []
    for k in range(1, n + 1):
        frame = np.full((H, W, 3), BG, dtype=np.float64)
        frame += rng.integers(-noise, noise + 1, size=(H, W, 1))
        if line is not None:
            start = ONSET + ramp[0]
            level = 0.0 if k < start else min(1.0, (k - start + 1) / ramp[1])
            if flicker and k >= start + ramp[1] and k % 3 == 0:
                level = 0.5
            y, thick, x0, x1 = line
            frame[y:y + thick, x0:x1 + 1] = BG * (1 - level) + ink * level
        if specks is not None and k >= ONSET:
            for (y, x, value) in specks:
                frame[y, x] = value
        frame = np.clip(frame, 0, 255).astype(np.uint8)
        if jpeg is not None:
            buf = io.BytesIO()
            Image.fromarray(frame).save(buf, format="JPEG", quality=jpeg)
            frame = np.asarray(Image.open(io.BytesIO(buf.getvalue())).convert("RGB"))
        out.append(frame)
    return out


def _write(directory: Path, frames) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for index, frame in enumerate(frames, start=1):
        Image.fromarray(np.asarray(frame, dtype=np.uint8)).save(directory / f"f-{index:06d}.png")
    return directory


LINE = (32, 1, 12, 210)


def _decide(tmp_path: Path, ref, impl, onset_ref=ONSET, onset_impl=ONSET, arc=18):
    r = _write(tmp_path / "ref", ref)
    i = _write(tmp_path / "impl", impl)
    out = tmp_path / tcp.RECEIPT
    line = tcp.prove(str(r), str(onset_ref), str(i), str(onset_impl), str(arc), "0", str(out))
    return line, json.loads(out.read_text(encoding="utf-8"))


def _material(tmp_path: Path):
    data = np.load(FIXTURE)
    first = int(data["first_frame"])
    return data["ref"], data["impl"], ONSET - first + 1


# ── thresholds ──────────────────────────────────────────────────────────────

def test_thresholds_are_the_consultation_numbers() -> None:
    assert (tcp.WINDOW, tcp.MATERIAL, tcp.CORE, tcp.MIN_PIXELS, tcp.MIN_SPAN) == (5, 11, 64, 8, 8)
    assert tcp.CENTER_TOLERANCE == 2.0
    assert tcp.WIDTH_RATIO == (0.90, 1.10)
    assert tcp.SHAPE_RATIO == (0.80, 1.25)
    assert tcp.ENERGY_RATIO == (0.75, 1.33)
    assert (tcp.ONSET_LEVEL, tcp.SETTLE_LEVEL, tcp.SETTLE_RUN) == (0.10, 0.95, 5)
    assert tcp.RECEIPT == "target-thin-change-proof.json"
    assert 'THIN_CHANGE_PROOF_HELPER="$VMC_SCRIPT_DIR/lib/thin_change_proof.py"' in VTC.read_text(encoding="utf-8")
    assert '"${VIDEO_COMPARE_ARC_DELTA:-18}"' in _function()


# ── material: the latka 93 live probe ───────────────────────────────────────

def test_material_impl_without_the_line_fails(tmp_path: Path) -> None:
    ref, impl, onset = _material(tmp_path)
    line, receipt = _decide(tmp_path, ref, impl, onset, onset)
    assert line == "fail implementation shows no proof component on the full ROI"
    core = receipt["reference"]["component"]["core"]
    assert (core["width"], core["height"], core["area"], core["centerY"]) == (199, 1, 199, 32.0)
    assert receipt["implementation"]["corePixels"] == 0
    assert receipt["implementation"]["proofCount"] == 0
    assert tcp.validate(str(tmp_path / tcp.RECEIPT))


def test_material_reference_against_itself_passes(tmp_path: Path) -> None:
    ref, _impl, onset = _material(tmp_path)
    line, receipt = _decide(tmp_path, ref, ref, onset, onset)
    kind, r_on, r_set, i_on, i_set = line.split()
    assert kind == "pass" and (int(r_on), int(r_set)) == (int(i_on), int(i_set))
    # frames 79 and 87 of the recording (fixture starts at frame 50)
    assert (int(r_on) + 49, int(r_set) + 49) == (79, 87)
    assert receipt["arcDelta"]["difference"] == 0
    assert tcp.validate(str(tmp_path / tcp.RECEIPT))


def test_material_reference_noise_alone_is_not_a_proof(tmp_path: Path) -> None:
    _ref, impl, onset = _material(tmp_path)
    line, receipt = _decide(tmp_path, impl, impl, onset, onset)
    assert line.startswith("unmeasurable reference shows no proof component")
    assert receipt["status"] == "unmeasurable"


# ── Codex negatives and the positive control ────────────────────────────────

def test_positive_control_same_line_recompressed_passes(tmp_path: Path) -> None:
    line, receipt = _decide(tmp_path, _sequence(LINE, seed=1), _sequence(LINE, seed=2, jpeg=90))
    assert line.split()[0] == "pass", line
    assert all(receipt["geometry"]["checks"].values())
    assert tcp.validate(str(tmp_path / tcp.RECEIPT))


def test_negative_impl_without_hover_fails(tmp_path: Path) -> None:
    line, _ = _decide(tmp_path, _sequence(LINE), _sequence(None, seed=3))
    assert line == "fail implementation shows no proof component on the full ROI"


@pytest.mark.parametrize("shift, verdict", [(3, "fail"), (-3, "fail"), (2, "pass"), (-2, "pass")])
def test_negative_impl_line_elsewhere_fails_beyond_2_px(tmp_path: Path, shift: int, verdict: str) -> None:
    moved = (LINE[0] + shift, 1, LINE[2], LINE[3])
    line, receipt = _decide(tmp_path, _sequence(LINE), _sequence(moved, seed=4))
    assert line.split()[0] == verdict, line
    if verdict == "fail":
        assert "centerDeltaY" in line


def test_negative_impl_line_shifted_sideways_fails(tmp_path: Path) -> None:
    moved = (LINE[0], 1, LINE[2] + 5, LINE[3] + 5)
    line, _ = _decide(tmp_path, _sequence(LINE), _sequence(moved, seed=4))
    assert line.startswith("fail") and "centerDeltaX" in line


def test_negative_impl_line_twice_as_thick_fails(tmp_path: Path) -> None:
    line, receipt = _decide(tmp_path, _sequence(LINE), _sequence((32, 2, 12, 210), seed=5))
    assert line.startswith("fail") and "heightRatio" in line and "areaRatio" in line
    assert receipt["geometry"]["values"]["heightRatio"] == 2.0


def test_negative_codec_noise_without_style_change_is_never_a_proof(tmp_path: Path) -> None:
    rng = np.random.default_rng(7)
    specks = [(int(rng.integers(0, H)), int(rng.integers(0, W)), 120) for _ in range(40)]
    line, receipt = _decide(tmp_path, _sequence(None, noise=6, specks=specks), _sequence(None, noise=6, specks=specks))
    assert line.startswith("unmeasurable reference shows no proof component"), line
    assert receipt["reference"]["proofCount"] == 0
    # and the gate never opens without a style change on the recorded match
    scan = _scan(tmp_path, changed=False)
    assert not tcp.gate(str(scan), "0")


# ── threshold edges ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("x0, x1, verdict", [(19, 202, "pass"), (24, 197, "fail")])
def test_width_ratio_edge(tmp_path: Path, x0: int, x1: int, verdict: str) -> None:
    # centred: 184/199 = 0.925 passes (area 0.925 too); 174/199 = 0.874 < 0.90 fails
    line, _ = _decide(tmp_path, _sequence(LINE), _sequence((32, 1, x0, x1), seed=6))
    assert line.split()[0] == verdict, line
    if verdict == "fail":
        assert "widthRatio" in line and "centerDeltaX" not in line


@pytest.mark.parametrize("ink, verdict", [(60, "pass"), (110, "fail")])
def test_energy_ratio_edge(tmp_path: Path, ink: int, verdict: str) -> None:
    # delta 166 (reference) against 140 (0.84) passes, against 90 (0.54) fails
    line, _ = _decide(tmp_path, _sequence(LINE), _sequence(LINE, seed=8, ink=ink))
    assert line.split()[0] == verdict, line
    if verdict == "fail":
        assert "energyRatio" in line


@pytest.mark.parametrize("ramp, verdict", [((18, 29), "pass"), ((18, 30), "fail")])
def test_arc_difference_edge(tmp_path: Path, ramp, verdict: str) -> None:
    line, receipt = _decide(tmp_path, _sequence(LINE), _sequence(LINE, seed=9, ramp=ramp))
    assert line.split()[0] == verdict, line
    assert receipt["arcDelta"]["maximum"] == 18
    assert (receipt["arcDelta"]["difference"] <= 18) == (verdict == "pass")


# >>> latka 95c (IMSsensory)
# Modified by IMSsensory (fork): latka 95c (IMSsensory) - this later definition
# replaces the one above: ramp (18, 29) settles 20 frames after the reference
# and fails the latka 95c settle check; starting the ramp 2 frames earlier
# keeps the onsets together, so the arc edge (18 passes, 19 fails) is tested
# on its own.
@pytest.mark.parametrize("ramp, verdict", [((16, 29), "pass"), ((16, 30), "fail")])
def test_arc_difference_edge(tmp_path: Path, ramp, verdict: str) -> None:
    line, receipt = _decide(tmp_path, _sequence(LINE), _sequence(LINE, seed=9, ramp=ramp))
    assert line.split()[0] == verdict, line
    assert receipt["arcDelta"]["maximum"] == 18
    assert (receipt["arcDelta"]["difference"] <= 18) == (verdict == "pass")
    assert receipt["positionDelta"]["onsetDifference"] == 0


# <<< latka 95c
def test_onset_delay_alone_does_not_fail(tmp_path: Path) -> None:
    line, receipt = _decide(tmp_path, _sequence(LINE), _sequence(LINE, seed=10, ramp=(40, 8)))
    assert line.split()[0] == "pass", line
    assert receipt["arcDelta"]["difference"] == 0


# >>> latka 95c (IMSsensory)
# Modified by IMSsensory (fork): latka 95c (IMSsensory) - this later definition
# replaces the one above: an onset 22 frames later than the reference (equal
# arcs) is no longer a pass; the position check of latka 95c fails it.
def test_onset_delay_alone_does_not_fail(tmp_path: Path) -> None:
    line, receipt = _decide(tmp_path, _sequence(LINE), _sequence(LINE, seed=10, ramp=(40, 8)))
    assert line == "fail component onsets differ by 22 frames from the action onset (>18)", line
    assert receipt["arcDelta"]["difference"] == 0
    assert receipt["positionDelta"]["onsetDifference"] == 22


# <<< latka 95c
def test_impl_that_never_settles_fails(tmp_path: Path) -> None:
    line, _ = _decide(tmp_path, _sequence(LINE), _sequence(LINE, seed=11, flicker=True))
    assert line == "fail implementation component has no onset or settle after the action onset"


def test_reference_core_below_8_px_is_unmeasurable(tmp_path: Path) -> None:
    line, _ = _decide(tmp_path, _sequence((32, 1, 100, 106)), _sequence((32, 1, 100, 106), seed=12))
    assert line.startswith("unmeasurable reference shows no proof component")


def test_validate_rejects_a_tampered_pass(tmp_path: Path) -> None:
    _decide(tmp_path, _sequence(LINE), _sequence(LINE, seed=13))
    path = tmp_path / tcp.RECEIPT
    assert tcp.validate(str(path))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["implementation"]["component"]["core"]["height"] = 2
    path.write_text(json.dumps(data), encoding="utf-8")
    assert not tcp.validate(str(path))
    data = json.loads((tmp_path / tcp.RECEIPT).read_text(encoding="utf-8"))
    _decide(tmp_path / "b", _sequence(LINE), _sequence(LINE, seed=13))
    data = json.loads((tmp_path / "b" / tcp.RECEIPT).read_text(encoding="utf-8"))
    data["arcDelta"]["difference"] = 30
    (tmp_path / "b" / tcp.RECEIPT).write_text(json.dumps(data), encoding="utf-8")
    assert not tcp.validate(str(tmp_path / "b" / tcp.RECEIPT))


# ── gate: the latka 91 scan must name the recorded match ────────────────────

def _scan(tmp_path: Path, changed=True, reached=True, index=0, recorded=0, trigger="author-rule",
          keys=("action.before.opacity",)) -> Path:
    probes = [{"index": index, "reached": reached, "changed": changed if reached else None,
               "changedKeys": list(keys) if changed else []}]
    payload = {"schemaVersion": 1, "trigger": trigger, "recordedMatchIndex": recorded,
               "decision": "unmeasurable", "matchIndex": index,
               "reference": {"renderedProbeValid": True, "renderedIndexes": [0, 1], "probes": probes,
                             "complete": False}}
    path = tmp_path / "target-hover-index-scan.json"
    tmp_path.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_gate_opens_only_for_a_changed_recorded_match_with_pointer_proof(tmp_path: Path) -> None:
    assert tcp.gate(str(_scan(tmp_path / "a")), "0")
    assert not tcp.gate(str(_scan(tmp_path / "b")), "1")
    assert not tcp.gate(str(_scan(tmp_path / "c")), "")
    assert not tcp.gate(str(_scan(tmp_path / "d", changed=False)), "0")
    assert not tcp.gate(str(_scan(tmp_path / "e", reached=False)), "0")
    assert not tcp.gate(str(_scan(tmp_path / "f", trigger="latka88-both-quiet")), "0")
    assert not tcp.gate(str(_scan(tmp_path / "g", index=1, recorded=0)), "0")
    assert not tcp.gate(str(_scan(tmp_path / "h", keys=())), "0")
    assert not tcp.gate(str(tmp_path / "missing.json"), "0")


# ── comparator wiring ───────────────────────────────────────────────────────

def _script() -> str:
    return VTC.read_text(encoding="utf-8")


def _function() -> str:
    script = _script()
    start = script.index("_latka95_thin_change_proof() {")
    return script[start:script.index("\n}\n", start) + 3]


def _run_function(tmp_path: Path, ref, impl, scan_changed=True, eligible=0, action="hover:.button--text"):
    out = tmp_path / "out"
    _write(out / "ref-frames", ref)
    _write(out / "impl-frames", impl)
    _scan(out, changed=scan_changed)
    harness = tmp_path / "h.sh"
    harness.write_text(
        "set -euo pipefail\n"
        f'OUT_DIR="{out}"\nACTION="{action}"\nTARGET_ROI_SELECTOR=".button--text"\n'
        'TARGET_ROI_REF_RAW=/dev/null\nRED=""\nNC=""\n'
        f"REF_TIMING_SEARCH_START={ONSET}\nIMPL_TIMING_SEARCH_START={ONSET}\n"
        f'THIN_CHANGE_PROOF_HELPER="{HELPER}"\n'
        f"_latka91_index_scan_eligible() {{ return {eligible}; }}\n"
        "target_match_index_from_rect() { echo 0; }\n"
        + _function()
        + "if _latka95_thin_change_proof; then echo PROVEN; else echo FELL-THROUGH; fi\n",
        encoding="utf-8")
    proc = subprocess.run(["bash", str(harness)], capture_output=True, text=True, timeout=120)
    return proc.returncode, proc.stdout + proc.stderr, out


def test_function_proven_rewrites_first_and_last_change(tmp_path: Path) -> None:
    code, log, out = _run_function(tmp_path, _sequence(LINE), _sequence(LINE, seed=14, ramp=(25, 8)))
    assert code == 0 and "PROVEN" in log, log
    ref = (out / "ref-frames/.first-change").read_text().strip(), (out / "ref-frames/.last-change").read_text().strip()
    impl = (out / "impl-frames/.first-change").read_text().strip(), (out / "impl-frames/.last-change").read_text().strip()
    assert int(ref[0]) > ONSET and int(ref[1]) > int(ref[0])
    assert int(impl[0]) - int(ref[0]) == 7 and int(impl[1]) - int(ref[1]) == 7
    assert json.loads((out / tcp.RECEIPT).read_text())["status"] == "pass"


def test_function_fail_exits_1(tmp_path: Path) -> None:
    code, log, out = _run_function(tmp_path, _sequence(LINE), _sequence(None, seed=15))
    assert code == 1 and "FAIL: thin hover change" in log and "PROVEN" not in log, log
    assert not (out / "ref-frames/.first-change").exists()


def test_function_without_reference_proof_falls_through(tmp_path: Path) -> None:
    code, log, out = _run_function(tmp_path, _sequence(None), _sequence(LINE, seed=16))
    assert code == 0 and "FELL-THROUGH" in log, log
    assert json.loads((out / tcp.RECEIPT).read_text())["status"] == "unmeasurable"


@pytest.mark.parametrize("kwargs", [{"scan_changed": False}, {"eligible": 1}, {"action": "click:.button--text"}])
def test_function_is_a_no_op_outside_its_gate(tmp_path: Path, kwargs) -> None:
    code, log, out = _run_function(tmp_path, _sequence(LINE), _sequence(None, seed=17), **kwargs)
    assert code == 0 and "FELL-THROUGH" in log and "Latka 95" not in log, log
    assert not (out / tcp.RECEIPT).exists()


def test_proof_sits_between_the_index_scan_and_the_author_exit() -> None:
    script = _script()
    author = script.index("reference selector interaction produced no visible target-local change")
    resolve = script.rindex("_latka91_resolve author-rule\n", 0, author)
    hook = script.index("    if _latka95_thin_change_proof; then\n      L95_PROVEN=1\n    else\n", resolve)
    assert resolve < hook < author
    exit2 = script.index("    exit 2\n", author)
    assert script[exit2:].startswith("    exit 2\n    # >>> latka 95 (IMSsensory)\n    fi\n    # <<< latka 95\n")
    assert script.count("_latka95_thin_change_proof") == 2
    assert script.index("_latka95_thin_change_proof() {") < script.index("prepare_target_roi_filters() {")


def test_latka88_quiet_rule_is_skipped_only_for_a_proven_run() -> None:
    script = _script()
    quiet = script.index("UNMEASURABLE: hover produced no target-local motion on either side")
    guard = script.rindex('if [ "$L95_PROVEN" != "1" ]; then\n', 0, quiet)
    l88 = script.index("  if L88_QUIET=$(_latka88_hover_quiet", guard)
    assert guard < l88 < quiet
    close = script.index('    echo "  Hover step (latka 88): not measured; strict comparison kept"\n  fi\nfi\n', quiet)
    tail = script[close:].split("\n", 4)[3:5]
    assert tail[0] == BEGIN and tail[1].startswith("fi")
    assert script.index("L95_PROVEN=0\n") < script.index("_latka95_thin_change_proof() {")
    assert 'rm -f "$OUT_DIR/target-thin-change-proof.json"' in script


def test_script_parses() -> None:
    assert subprocess.run(["bash", "-n", str(VTC)]).returncode == 0
    assert MARKER in HELPER.read_text(encoding="utf-8")


def _preimage(rel: str) -> str | None:
    for repo in (ROOT, os.environ.get("LATKA95_PREIMAGE_GIT", "")):
        if not repo:
            continue
        proc = subprocess.run(["git", "-C", str(repo), "show", f"{PREIMAGE_REV}:{rel}"],
                              capture_output=True, text=True)
        if proc.returncode == 0:
            return proc.stdout
    return None


def test_vtc_patch_is_insert_only_and_every_added_line_is_fenced() -> None:
    pre = _preimage("scripts/verify/video-transition-compare.sh")
    if pre is None:
        pytest.skip("preimage revision not reachable")
    post = _script()
    diff = [line for line in difflib.unified_diff(pre.splitlines(), post.splitlines(), lineterm="", n=0)
            if not line.startswith(("---", "+++", "@@"))]
    assert diff and all(line.startswith("+") for line in diff)
    stripped = re.sub(rf"^[ \t]*{re.escape(BEGIN)}\n.*?^[ \t]*{re.escape(END)}\n", "", post, flags=re.S | re.M)
    # latka 95b (IMSsensory): later insert-only hunks carry their own fences.
    stripped = _strip_later_fences(stripped, pre)
    assert stripped == pre
    assert post.count(BEGIN) == post.count(END) == 6


@pytest.mark.parametrize("rel", ["skills/visual-debug/scripts/hover-state-compare.sh",
                                 "scripts/verify/lib/hover_index_scan.py",
                                 "scripts/verify/lib/frame-align.sh"])
def test_other_comparator_files_are_untouched(rel: str) -> None:
    pre = _preimage(rel)
    if pre is None:
        pytest.skip("preimage revision not reachable")
    # latka 95b (IMSsensory): a later fenced insert-only hunk is not a change by latka 95.
    assert _strip_later_fences((ROOT / rel).read_text(encoding="utf-8"), pre) == pre


def _strip_later_fences(text: str, pre: str) -> str:
    """Drop fenced latka blocks absent from the preimage, except 95 (latka 95b, IMSsensory)."""
    known = set(re.findall(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)$", pre, flags=re.M))
    known.add("95")

    def drop(match: re.Match) -> str:
        return match.group(0) if match.group(1) in known else ""

    return re.sub(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)\n.*?^[ \t]*# <<< latka \1\n",
                  drop, text, flags=re.S | re.M)
