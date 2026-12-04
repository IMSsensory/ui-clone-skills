"""Regression (latka 92, fork IMSsensory): single-frame step exception for the arc verdict.

es45 `.utility-nav .hs-menu-wrapper.hs-menu-flow-horizontal>ul li a`: the hover
(text-decoration-line none -> underline, not animatable) lands in ONE recorded
frame on both sides. The reference fired a second change point when VP8
re-quantized the settled frame (f-073: 127 px, max 18 of 255), the
implementation's re-quantization stayed under the 89 px threshold (f-081:
63 px). Strict arcs 2 / 0, so the author's arc_timing_verdict failed it as
"one side has no detected motion (missing transition)" while 3 of 3 re-runs
passed. Decision (Codex consultation arc0, C): a narrow state-based exception,
only for the arc verdict, measured on the latka 88 target-local amplitude.

No browser is started. Frames are synthetic: compare frames 136x40 with a
12 px black padding around a uniform 112x16 target whose level is the
amplitude, timing frames the 112x16 target alone (89 px threshold as in es45).
The shell part runs the real analyze_timing, the real helper and the real
vtc wiring block around arc_timing_verdict.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"
FRAME_ALIGN = ROOT / "scripts" / "verify" / "lib" / "frame-align.sh"
HELPER = ROOT / "scripts" / "verify" / "lib" / "single_frame_step.py"
MARKER = "latka 92 (IMSsensory)"
PREIMAGE_REV = "eea1ac6"
RECEIPT = "target-single-frame-step.json"

needs_magick = pytest.mark.skipif(
    shutil.which("magick") is None and shutil.which("convert") is None,
    reason="ImageMagick not installed",
)

ROWS = 120
ONSET = 31
W, H, PAD = 112, 16, 12


# ── synthetic frames ────────────────────────────────────────────────────────


def _series(levels, events=()):
    """levels: per-row uniform target level; events: (row, pixels, delta) applied
    from that row on to the first `pixels` target pixels (raster order)."""
    frames = []
    for row in range(1, ROWS + 1):
        target = np.full(W * H, float(levels[row - 1]))
        for start, pixels, delta in events:
            if row >= start:
                target[:pixels] += delta
        frames.append(np.clip(np.rint(target), 0, 255).astype(np.uint8).reshape(H, W))
    return frames


def _write_side(base: Path, name: str, frames) -> tuple[Path, Path]:
    compare = base / f"{name}-delta-frames"
    timing = base / f"{name}-delta-timing-frames"
    compare.mkdir(parents=True)
    timing.mkdir(parents=True)
    for index, target in enumerate(frames, start=1):
        full = np.zeros((H + 2 * PAD, W + 2 * PAD), dtype=np.uint8)
        full[PAD:PAD + H, PAD:PAD + W] = target
        Image.fromarray(np.stack([full] * 3, axis=2)).save(compare / f"f-{index:06d}.png")
        Image.fromarray(np.stack([target] * 3, axis=2)).save(timing / f"f-{index:06d}.png")
    return compare, timing


def _step(at: int, level: float, before: float = 0.0):
    return [before if row < at else level for row in range(1, ROWS + 1)]


def _ramp(start: int, rows: int, level: float):
    out = []
    for row in range(1, ROWS + 1):
        if row < start:
            out.append(0.0)
        elif row >= start + rows - 1:
            out.append(level)
        else:
            out.append(level * (row - start + 1) / rows)
    return out


# es45 shape: ref jumps at f-041 and re-quantizes 127 px by 18 at f-043
# (second change point, arc 2); impl jumps at f-037, its 63 px re-quantization
# at f-051 stays under 89 px (one change point, arc 0).
ES45_REF = (_step(41, 18), [(43, 127, 18)])
ES45_IMPL = (_step(37, 18), [(51, 63, 16)])


# ── shell harness: real analyze_timing, real helper, real wiring ───────────


def _wiring(script: str) -> str:
    start = script.index("  ARC_VERDICT_FAIL=0\n")
    end = script.index("  # fork patch 58 (IMSsensory): a residue-dominated")
    return script[start:end]


def _defs(script: str) -> str:
    parts = [re.search(r"^SINGLE_FRAME_STEP_HELPER=.*$", script, re.M).group(0)]
    for name in ("_latka92_point_count", "_latka92_single_frame_step"):
        match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", script, re.S | re.M)
        assert match, name
        parts.append(match.group(0))
    parts.extend(re.findall(r"^VIDEO_COMPARE_TARGET_SINGLE_STEP_[A-Z_]+=.*$", script, re.M))
    return "\n".join(parts)


def _run_shell(tmp_path: Path, ref, impl, *, wiring: str | None = None, defs: str | None = None,
               action: str = "hover:.x") -> dict:
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    ref_compare, ref_timing = _write_side(out_dir, "ref", _series(*ref))
    impl_compare, impl_timing = _write_side(out_dir, "impl", _series(*impl))
    script = VTC.read_text(encoding="utf-8")
    body = f"""
set -euo pipefail
VMC_SCRIPT_DIR="{VTC.parent}"
source "{FRAME_ALIGN}"
VIDEO_COMPARE_TARGET_TIMING_CLUSTER_GAP_FRAMES="30"
{defs if defs is not None else _defs(script)}
TARGET_ROI_SELECTOR=".x"; ACTION="{action}"; TARGET_ROI_PADDING={PAD}
OUT_DIR="{out_dir}"
COMPARE_REF_FRAMES="{ref_compare}"; COMPARE_IMPL_FRAMES="{impl_compare}"
TIMING_REF_FRAMES="{ref_timing}"; TIMING_IMPL_FRAMES="{impl_timing}"
REF_TIMING_SEARCH_START={ONSET}; IMPL_TIMING_SEARCH_START={ONSET}
FRAME_CHANGE_CLUSTER_GAP_FRAMES="$VIDEO_COMPARE_TARGET_TIMING_CLUSTER_GAP_FRAMES" \\
  analyze_timing "$TIMING_REF_FRAMES" "Original" "$REF_TIMING_SEARCH_START"
FRAME_CHANGE_CLUSTER_GAP_FRAMES="$VIDEO_COMPARE_TARGET_TIMING_CLUSTER_GAP_FRAMES" \\
  analyze_timing "$TIMING_IMPL_FRAMES" "Implementation" "$IMPL_TIMING_SEARCH_START"
REF_FC=$(cat "$TIMING_REF_FRAMES/.first-change"); REF_LC=$(cat "$TIMING_REF_FRAMES/.last-change")
IMPL_FC=$(cat "$TIMING_IMPL_FRAMES/.first-change"); IMPL_LC=$(cat "$TIMING_IMPL_FRAMES/.last-change")
FAIL=0; SPLASH_CAL_ELIGIBLE=0; VIDEO_COMPARE_ARC_DELTA=18
{wiring if wiring is not None else _wiring(script)}
echo "RESULT FAIL=$FAIL ARC_VERDICT_FAIL=$ARC_VERDICT_FAIL REF=$REF_FC-$REF_LC IMPL=$IMPL_FC-$IMPL_LC"
"""
    proc = subprocess.run(["bash", "-c", body], capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    receipt_path = out_dir / RECEIPT
    receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else None
    result = re.search(r"RESULT FAIL=(\d+) ARC_VERDICT_FAIL=(\d+) REF=(\d+)-(\d+) IMPL=(\d+)-(\d+)", proc.stdout)
    assert result, proc.stdout
    return {
        "stdout": proc.stdout,
        "fail": int(result.group(1)),
        "arc_fail": int(result.group(2)),
        "ref": (int(result.group(3)), int(result.group(4))),
        "impl": (int(result.group(5)), int(result.group(6))),
        "receipt": receipt,
    }


@needs_magick
def test_es45_one_frame_step_reads_as_no_arc_verdict(tmp_path):
    run = _run_shell(tmp_path, ES45_REF, ES45_IMPL)
    assert run["ref"] == (41, 43) and run["impl"] == (37, 37)
    assert run["fail"] == 0 and run["arc_fail"] == 0
    # the strict last changes are restored after the arc verdict (REF/IMPL above
    # are read after the wiring block)
    assert "single-frame step (latka 92): strict arc ref 2 / impl 0 frames is one discrete step" in run["stdout"]
    assert "arc timing: ref 0 frames, impl 0 frames" in run["stdout"]
    assert "missing transition" not in run["stdout"]
    receipt = run["receipt"]
    assert receipt["decision"] == "accepted" and receipt["reasons"] == []
    assert receipt["trigger"] == {"zeroArcSide": "impl", "zeroArcSideChangePoints": 1, "otherSideStrictArc": 2}
    assert all(receipt["conditions"].values())
    assert receipt["arcVerdictInput"] == {"ref": 0, "impl": 0}
    assert receipt["ref"]["firstChange"] == 41 and receipt["impl"]["firstChange"] == 37


@needs_magick
def test_mirror_ref_single_point_impl_two(tmp_path):
    run = _run_shell(tmp_path, ES45_IMPL, ES45_REF)
    assert run["fail"] == 0
    assert run["receipt"]["trigger"]["zeroArcSide"] == "ref"


@needs_magick
def test_impl_without_hover_zero_points_still_fails(tmp_path):
    run = _run_shell(tmp_path, ES45_REF, (_step(37, 0), []))
    assert run["impl"] == (1, 1)
    assert run["fail"] == 1
    assert "one side has no detected motion (missing transition)" in run["stdout"]
    assert "not applicable (impl strict arc 0 from 0 change point(s)" in run["stdout"]
    assert run["receipt"] is None


@needs_magick
def test_impl_step_under_floor_still_fails(tmp_path):
    # 1000 of 1792 px by 3 (> 1.275 change floor): one change point, step 1.67.
    run = _run_shell(tmp_path, ES45_REF, (_step(37, 0), [(37, 1000, 3)]))
    assert run["impl"] == (37, 37)
    assert run["fail"] == 1 and "missing transition" in run["stdout"]
    assert run["receipt"]["decision"] == "declined"
    assert run["receipt"]["conditions"]["stepFloor"] is False


@needs_magick
def test_both_steps_under_floor_still_fail(tmp_path):
    ref = (_step(41, 0), [(41, 1000, 3), (43, 127, 2)])
    run = _run_shell(tmp_path, ref, (_step(37, 0), [(37, 1000, 3)]))
    assert run["ref"][1] > run["ref"][0] and run["impl"] == (37, 37)
    assert run["fail"] == 1
    receipt = run["receipt"]
    assert receipt["conditions"]["stepFloor"] is False and receipt["conditions"]["stepRatio"] is True


@needs_magick
def test_ref_step_impl_ramp_seen_as_one_point_still_fails(tmp_path):
    # 0.2 s at 60 fps = 12 rows: 11 rows rise by 1 (each under the 1.275 change
    # floor), one row jumps by 7, so the detector sees ONE change point.
    levels = [0.0] * ROWS
    level = 0.0
    for row in range(37, 49):
        level += 7.0 if row == 43 else 1.0
        levels[row - 1] = level
    for row in range(49, ROWS + 1):
        levels[row - 1] = level
    run = _run_shell(tmp_path, ES45_REF, (levels, []))
    assert run["impl"] == (43, 43)
    assert run["fail"] == 1 and "missing transition" in run["stdout"]
    receipt = run["receipt"]
    assert receipt["decision"] == "declined" and receipt["conditions"]["jumpImpl"] is False


@needs_magick
def test_ref_step_impl_visible_ramp_takes_author_path(tmp_path):
    # A 0.2 s ramp the detector sees on every row: positive arc, author's rule.
    run = _run_shell(tmp_path, ES45_REF, (_ramp(37, 12, 18), []))
    assert run["impl"][1] - run["impl"][0] == 11
    assert run["receipt"] is None and "latka 92" not in run["stdout"]


@needs_magick
def test_slow_lead_in_then_jump_fails_on_fc_minus_one(tmp_path):
    # 0.33 of the step crept in under the change floor, then one jump: the
    # level at fc-1 is not the pre-onset level.
    levels = [0.0] * ROWS
    for row in range(37, 49):
        levels[row - 1] = 0.5 * (row - 36)
    for row in range(49, ROWS + 1):
        levels[row - 1] = 18.0
    run = _run_shell(tmp_path, ES45_REF, (levels, []))
    assert run["impl"] == (49, 49)
    assert run["fail"] == 1
    receipt = run["receipt"]
    assert receipt["conditions"]["jumpImpl"] is False
    assert receipt["impl"]["beforeDeviationOfStep"] > 0.2 >= receipt["impl"]["atDeviationOfStep"]


@needs_magick
def test_late_change_over_band_keeps_strict_arc(tmp_path):
    # impl: one-frame jump, then a late excursion of 0.39 of the step that the
    # change detector never sees (at most 1 per row): it leaves the settled
    # band, the jump itself holds, strict verdict kept.
    levels = _step(37, 18)
    for row in range(50, 75):
        levels[row - 1] = 18 + 7 * (1 - abs(row - 62) / 12)
    run = _run_shell(tmp_path, ES45_REF, (levels, []))
    assert run["impl"] == (37, 37)
    assert run["fail"] == 1 and "missing transition" in run["stdout"]
    receipt = run["receipt"]
    assert receipt["conditions"]["bandImpl"] is False
    assert receipt["conditions"]["jumpImpl"] is True
    assert receipt["arcVerdictInput"] == {"ref": 2, "impl": 0}


@needs_magick
def test_late_change_on_ref_side_keeps_strict_arc(tmp_path):
    # ref: jump, then a real second change of 0.40 of the step inside the cluster.
    ref = (_step(41, 18), [(43, 127, 18), (60, 1792, 7)])
    run = _run_shell(tmp_path, ref, ES45_IMPL)
    assert run["ref"] == (41, 60)
    assert run["fail"] == 1
    receipt = run["receipt"]
    assert receipt["decision"] == "declined" and receipt["conditions"]["bandRef"] is False


@needs_magick
def test_step_ratio_under_090_still_fails(tmp_path):
    run = _run_shell(tmp_path, ES45_REF, (_step(37, 15), []))
    assert run["fail"] == 1
    receipt = run["receipt"]
    assert receipt["conditions"]["stepRatio"] is False
    assert receipt["stepRatio"] < 0.90


@needs_magick
def test_zero_arc_from_two_points_is_not_applicable(tmp_path):
    # impl: jump at f-037 and a late isolated point at f-090 (gap 53 > 30 rows,
    # pruned by the cluster gap): strict arc 0 from TWO change points.
    impl = (_step(37, 18), [(90, 300, 18)])
    run = _run_shell(tmp_path, ES45_REF, impl)
    assert run["impl"] == (37, 37)
    assert run["fail"] == 1
    assert "not applicable (impl strict arc 0 from 2 change point(s)" in run["stdout"]
    assert run["receipt"] is None


@needs_magick
def test_click_selector_action_is_covered_splash_is_not(tmp_path):
    run = _run_shell(tmp_path, ES45_REF, ES45_IMPL, action="click:.x")
    assert run["fail"] == 0
    run = _run_shell(tmp_path / "s", ES45_REF, ES45_IMPL, action="splash")
    assert run["fail"] == 1 and run["receipt"] is None


def _preimage_script() -> str | None:
    if shutil.which("git") is None:
        return None
    proc = subprocess.run(
        ["git", "-C", str(ROOT), "show", f"{PREIMAGE_REV}:scripts/verify/video-transition-compare.sh"],
        capture_output=True, text=True,
    )
    return proc.stdout if proc.returncode == 0 else None


@needs_magick
@pytest.mark.parametrize("impl", [
    (_step(37, 18), [(39, 127, 18)]),       # 2 / 2
    (_ramp(37, 12, 18), []),                  # 2 / 11
    (_step(37, 18), [(39, 127, 18), (60, 1792, 25)]),  # 2 / 23: arc delta over 18
])
def test_positive_arcs_take_the_author_path_byte_for_byte(tmp_path, impl):
    pre = _preimage_script()
    if pre is None:
        pytest.skip("preimage revision not reachable")
    post = _run_shell(tmp_path / "post", ES45_REF, impl)
    old = _run_shell(tmp_path / "pre", ES45_REF, impl, wiring=_wiring(pre))
    assert post["ref"][1] > post["ref"][0] and post["impl"][1] > post["impl"][0]
    assert post["stdout"] == old["stdout"].replace(str(tmp_path / "pre"), str(tmp_path / "post"))
    assert post["receipt"] is None and "latka 92" not in post["stdout"]


@needs_magick
def test_es45_fails_with_the_preimage_wiring(tmp_path):
    pre = _preimage_script()
    if pre is None:
        pytest.skip("preimage revision not reachable")
    run = _run_shell(tmp_path, ES45_REF, ES45_IMPL, wiring=_wiring(pre))
    assert run["fail"] == 1 and "missing transition" in run["stdout"]


# ── helper alone ────────────────────────────────────────────────────────────


def _helper(tmp_path: Path, ref, impl, ref_fc, ref_lc, impl_fc, impl_lc, points="1"):
    base = tmp_path / "h"
    ref_compare, _ = _write_side(base, "ref", _series(*ref))
    impl_compare, _ = _write_side(base, "impl", _series(*impl))
    out = base / RECEIPT
    proc = subprocess.run(
        [sys.executable, str(HELPER), str(ref_compare), str(ONSET), str(ref_fc), str(ref_lc),
         str(impl_compare), str(ONSET), str(impl_fc), str(impl_lc), points, str(PAD),
         "2.0", "0.90", "0.20", "5", str(out)],
        capture_output=True, text=True, timeout=120,
    )
    return proc, (json.loads(out.read_text()) if out.exists() else None)


def test_helper_accepts_es45_shape(tmp_path):
    proc, receipt = _helper(tmp_path, ES45_REF, ES45_IMPL, 41, 43, 37, 37)
    assert proc.returncode == 0 and receipt["decision"] == "accepted"
    assert abs(receipt["ref"]["step"] - (18 + 127 * 18 / 1792)) < 0.01
    assert receipt["impl"]["levelBeforeFirstChange"] == 0.0


def test_helper_two_positive_arcs_is_not_triggered(tmp_path):
    proc, receipt = _helper(tmp_path, ES45_REF, ES45_REF, 41, 43, 41, 43)
    assert proc.returncode == 3 and receipt is None and proc.stdout == ""


def test_helper_both_zero_is_not_triggered(tmp_path):
    proc, receipt = _helper(tmp_path, ES45_IMPL, ES45_IMPL, 37, 37, 37, 37)
    assert proc.returncode == 3 and receipt is None


@pytest.mark.parametrize("points", ["0", "2", "uncounted", ""])
def test_helper_requires_exactly_one_point(tmp_path, points):
    proc, receipt = _helper(tmp_path, ES45_REF, ES45_IMPL, 41, 43, 37, 37, points=points)
    assert proc.returncode == 3 and receipt is None
    assert "not applicable" in proc.stdout


def test_helper_first_change_one_means_zero_points(tmp_path):
    proc, receipt = _helper(tmp_path, ES45_REF, ES45_IMPL, 41, 43, 1, 1, points="1")
    assert proc.returncode == 3 and receipt is None
    assert "from 0 change point(s)" in proc.stdout


def test_helper_onset_without_pre_rows_declines_with_receipt(tmp_path):
    base = tmp_path / "h"
    ref_compare, _ = _write_side(base, "ref", _series(*ES45_REF))
    impl_compare, _ = _write_side(base, "impl", _series(*ES45_IMPL))
    out = base / RECEIPT
    proc = subprocess.run(
        [sys.executable, str(HELPER), str(ref_compare), "1", "41", "43", str(impl_compare), "1", "37", "37",
         "1", str(PAD), "2.0", "0.90", "0.20", "5", str(out)],
        capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 1
    receipt = json.loads(out.read_text())
    assert receipt["decision"] == "declined" and receipt["arcVerdictInput"] == {"ref": 2, "impl": 0}


def test_helper_bad_constants_exit_2(tmp_path):
    proc = subprocess.run([sys.executable, str(HELPER), "x"], capture_output=True, text=True)
    assert proc.returncode == 2


# ── static ──────────────────────────────────────────────────────────────────


def test_markers_and_constants():
    script = VTC.read_text(encoding="utf-8")
    assert script.count("# Modified by IMSsensory (fork): " + MARKER) == 5
    assert 'VIDEO_COMPARE_TARGET_SINGLE_STEP_RATIO="0.90"' in script
    assert 'VIDEO_COMPARE_TARGET_SINGLE_STEP_BAND="0.20"' in script
    assert 'VIDEO_COMPARE_TARGET_SINGLE_STEP_MIN_STEP="2.0"' in script
    assert 'VIDEO_COMPARE_TARGET_SINGLE_STEP_FILTER_ROWS="5"' in script
    assert MARKER in HELPER.read_text(encoding="utf-8")
    # receipt is removed per run, before any exit path
    assert script.index('rm -f "$OUT_DIR/' + RECEIPT + '"') < script.index(
        'TARGET_ROI_PADDING="${VIDEO_COMPARE_TARGET_PADDING:-12}"')


def test_frame_align_untouched():
    pre = subprocess.run(
        ["git", "-C", str(ROOT), "show", f"{PREIMAGE_REV}:scripts/verify/lib/frame-align.sh"],
        capture_output=True, text=True,
    ) if shutil.which("git") else None
    if pre is None or pre.returncode != 0:
        pytest.skip("preimage revision not reachable")
    # latka 92b (IMSsensory): a later fenced insert-only hunk is not a change by latka 92.
    assert _strip_later_fences_92b(FRAME_ALIGN.read_text(encoding="utf-8"), pre.stdout) == pre.stdout


def _strip_later_fences_92b(text: str, pre: str) -> str:
    """Drop fenced latka blocks absent from the preimage (latka 92b, IMSsensory)."""
    known = set(re.findall(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)$", pre, flags=re.M))

    def drop(match: re.Match) -> str:
        return match.group(0) if match.group(1) in known else ""

    return re.sub(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)\n.*?^[ \t]*# <<< latka \1\n",
                  drop, text, flags=re.S | re.M)


def test_no_preimage_line_is_removed():
    pre = _preimage_script()
    if pre is None:
        pytest.skip("preimage revision not reachable")
    import difflib
    removed = [line for line in difflib.ndiff(pre.splitlines(), VTC.read_text(encoding="utf-8").splitlines())
               if line.startswith("- ")]
    assert removed == []
