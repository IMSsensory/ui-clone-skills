"""Regression (latka 87, fork IMSsensory): the selector working clip contains the onset.

video-transition-compare.sh cut raw.webm to its last RECORD_DURATION seconds.
On the es38 hover recordings (raw 11.4-11.8 s, RECORD_DURATION=5, onset
5.95-6.36 s on the raw timeline) the window began 412-481 ms after the hover
in 16 of 16 recordings, so the comparison never saw the 200 ms transition.
The window now starts SELECTOR_ONSET_LEAD_SECONDS before the onset, never
later than the old tail, and keeps its RECORD_DURATION length.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"

needs_video_tools = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed",
)

# es38 1440x900 hover recordings: (raw onset, raw duration) per side, from
# action-onset-seconds.txt and working-video.json rawDurationSeconds.
ES38 = {
    "_button--icon_button--text-white": ((5.962, 11.4), (6.3348, 11.766)),
    "_button--primary": ((6.021, 11.466), (6.3329, 11.766)),
    "_button--text-white": ((5.972, 11.433), (6.3392, 11.766)),
    "_footer__items_a": ((5.9884, 11.466), (6.354, 11.8)),
    "_footer__menu_a": ((6.0518, 11.533), (6.3492, 11.766)),
    "_footer__social_a": ((6.0198, 11.466), (6.3333, 11.766)),
    "_menu-primary__hs-menu-wrapper_hs-menu-flow-horizontal_ul_li": ((5.9524, 11.4), (6.3562, 11.8)),
    "a": ((7.0117, 12.466), (6.3545, 11.766)),
}


def _function(script: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", script, re.S | re.M)
    assert match, f"{name} not found in {VTC}"
    return match.group(0)


def _plan(duration, record, onset, lead="1.0", action="hover:.target"):
    script = VTC.read_text(encoding="utf-8")
    body = _function(script, "_latka87_selector_trim_plan")
    proc = subprocess.run(
        ["bash", "-c", body + '\n_latka87_selector_trim_plan "$@"', "plan",
         str(duration), str(record), str(onset), str(lead), action],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    start, reason, working = (proc.stdout.rstrip("\n").split("\t") + ["", ""])[:3]
    return float(start), reason, (float(working) if working else None)


def test_early_onset_is_inside_the_window_with_lead() -> None:
    # es38 .button--primary ref: onset 6.021 s, raw 11.466 s, old start 6.466 s.
    start, reason, working = _plan(11.466, 5, 6.021)
    assert reason == "onset-anchored-lead"
    assert start == pytest.approx(5.021, abs=1e-6)
    assert start < 11.466 - 5
    assert start <= 6.021 - 1.0 + 1e-6
    assert start + 5 >= 6.021 + 1.0
    assert working == pytest.approx(1.0, abs=1e-6)


def test_onset_inside_tail_keeps_the_old_tail_start() -> None:
    start, reason, working = _plan(11.466, 5, 8.0)
    assert reason == "tail-onset-inside-tail"
    assert start == pytest.approx(6.466, abs=1e-6)
    assert working == pytest.approx(8.0 - 6.466, abs=1e-6)


def test_onset_near_raw_start_clamps_to_zero() -> None:
    start, reason, working = _plan(11.0, 5, 0.4)
    assert reason == "onset-anchored-clamped-to-raw-start"
    assert start == 0.0
    assert working == pytest.approx(0.4, abs=1e-6)


@pytest.mark.parametrize("action", ["hover-and-out:.target", "splash"])
def test_actions_without_single_window_after_onset_keep_tail(action: str) -> None:
    start, reason, working = _plan(16.5, 5, 6.0, action=action)
    assert reason == "tail-action-not-onset-anchored"
    assert start == pytest.approx(11.5, abs=1e-6)
    assert working is None


@pytest.mark.parametrize("onset", ["", "abc", "0"])
def test_missing_onset_keeps_tail(onset: str) -> None:
    start, reason, working = _plan(11.466, 5, onset)
    assert reason == "tail-onset-unavailable"
    assert start == pytest.approx(6.466, abs=1e-6)
    assert working is None


@pytest.mark.parametrize("lead", ["0", "-1", "x"])
def test_invalid_lead_is_refused(lead: str) -> None:
    assert _plan(11.466, 5, 6.021, lead=lead) is None


@pytest.mark.parametrize("target", sorted(ES38))
def test_es38_every_recording_gets_the_onset_with_equal_lead(target: str) -> None:
    (ref_onset, ref_raw), (impl_onset, impl_raw) = ES38[target]
    ref = _plan(ref_raw, 5, ref_onset)
    impl = _plan(impl_raw, 5, impl_onset)
    for (start, _reason, working), onset, raw in ((ref, ref_onset, ref_raw), (impl, impl_onset, impl_raw)):
        old_start = raw - 5
        assert old_start > onset  # the defect: old tail began after the onset
        assert start <= onset - 1.0 + 1e-6
        assert start + 5 <= raw + 1e-6
    assert ref[2] == pytest.approx(impl[2], abs=1e-6) == pytest.approx(1.0, abs=1e-6)


def test_onset_reader_uses_working_clip_onset_for_both_sides() -> None:
    script = VTC.read_text(encoding="utf-8")
    reader = script.split('REF_ACTION_ONSET_RAW_SECONDS="$REF_ACTION_ONSET_SECONDS"', 1)[1]
    reader = reader.split("_normalize_selector_action_onset() {", 1)[0]
    assert 'cat "$OUT_DIR/ref-video/action-onset-working-seconds.txt"' in reader
    assert 'cat "$OUT_DIR/impl-video/action-onset-working-seconds.txt"' in reader
    assert 'REF_ACTION_ONSET_SECONDS="$_l87_ref_onset"' in reader
    assert 'IMPL_ACTION_ONSET_SECONDS="$_l87_impl_onset"' in reader
    assert "mapped onto only one working clip" in reader
    cleanup = script.split("_selector_working_video() {", 1)[0]
    assert '"$OUT_DIR/ref-video/action-onset-working-seconds.txt"' in cleanup


def _make_step_video(path: Path, before: float, after: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", f"color=c=red:s=64x48:r=30:d={before}",
         "-f", "lavfi", "-i", f"color=c=blue:s=64x48:r=30:d={after}",
         "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
         "-c:v", "libvpx", "-b:v", "200k", str(path)],
        check=True, timeout=120,
    )


def _frame_rgb(video: Path, at: float) -> tuple[int, int, int]:
    raw = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{at:.3f}", "-i", str(video),
         "-frames:v", "1", "-vf", "crop=8:8:28:20,scale=1:1", "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True, timeout=60,
    ).stdout
    return raw[0], raw[1], raw[2]


@needs_video_tools
def test_real_working_video_function_keeps_the_rest_state_before_the_hover(tmp_path: Path) -> None:
    """Runs the script's own _selector_working_video on a raw clip shaped like
    es38: 6 s rest (red), hover at 6.0 s, then 5.5 s hovered (blue)."""
    script = VTC.read_text(encoding="utf-8")
    out = tmp_path / "out"
    raw = out / "ref-video" / "raw.webm"
    _make_step_video(raw, 6.0, 5.5)
    (out / "ref-video" / "action-onset-seconds.txt").write_text("6.000000\n", encoding="utf-8")
    stale = out / "ref-video" / "action-onset-working-seconds.txt"
    stale.write_text("9.9\n", encoding="utf-8")
    prelude = "\n".join([
        "set -euo pipefail",
        "RED=''; NC=''",
        'SELECTOR_ONSET_LEAD_SECONDS="${SELECTOR_ONSET_LEAD_SECONDS:-1.0}"',
        _function(script, "_recorded_duration"),
        _function(script, "_latka87_selector_trim_plan"),
        "_selector_working_video() {"
        + script.split("\n_selector_working_video() {", 1)[1].split(
            "\nbuild_target_roi_delta_frames() {", 1)[0],
        '_selector_working_video ref',
    ])
    env = {**os.environ, "OUT_DIR": str(out), "TARGET_ROI_SELECTOR": ".target",
           "ACTION": "hover:.target", "RECORD_DURATION": "5", "FPS": "30"}
    env.pop("UI_CLONE_VMC_SKIP_RECORD", None)
    proc = subprocess.run(
        ["bash", "-c", prelude],
        env=env, capture_output=True, text=True, timeout=180, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    working = Path(proc.stdout.strip().splitlines()[-1])
    assert working == out / "ref-video" / "working.webm"
    receipt = json.loads((out / "ref-video" / "working-video.json").read_text(encoding="utf-8"))
    assert receipt["rawDurationSeconds"] == pytest.approx(11.5, abs=0.1)
    assert receipt["trimStartSeconds"] == pytest.approx(5.0, abs=1e-3)
    assert receipt["trimStartReason"] == "onset-anchored-lead"
    assert receipt["actionOnsetRawSeconds"] == pytest.approx(6.0)
    assert receipt["actionOnsetWorkingSeconds"] == pytest.approx(1.0, abs=1e-3)
    assert receipt["onsetLeadSeconds"] == pytest.approx(1.0)
    assert receipt["workingDurationSeconds"] == pytest.approx(5.0, abs=0.25)
    assert float(stale.read_text(encoding="utf-8")) == pytest.approx(1.0, abs=1e-3)
    first = _frame_rgb(working, 0.1)
    last = _frame_rgb(working, 4.8)
    assert first[0] > 150 and first[2] < 100, f"frame 1 must be the rest state, got {first}"
    assert last[2] > 150 and last[0] < 100, f"end must be the hovered state, got {last}"


@needs_video_tools
def test_real_working_video_function_drops_a_stale_working_onset(tmp_path: Path) -> None:
    """hover-and-out keeps the tail and maps no onset; a working onset left by an
    earlier run in the same OUT_DIR must not survive to map this recording."""
    script = VTC.read_text(encoding="utf-8")
    out = tmp_path / "out"
    _make_step_video(out / "ref-video" / "raw.webm", 6.0, 5.5)
    (out / "ref-video" / "action-onset-seconds.txt").write_text("6.000000\n", encoding="utf-8")
    stale = out / "ref-video" / "action-onset-working-seconds.txt"
    stale.write_text("1.000000\n", encoding="utf-8")
    prelude = "\n".join([
        "set -euo pipefail",
        "RED=''; NC=''",
        'SELECTOR_ONSET_LEAD_SECONDS="${SELECTOR_ONSET_LEAD_SECONDS:-1.0}"',
        _function(script, "_recorded_duration"),
        _function(script, "_latka87_selector_trim_plan"),
        "_selector_working_video() {"
        + script.split("\n_selector_working_video() {", 1)[1].split(
            "\nbuild_target_roi_delta_frames() {", 1)[0],
        "_selector_working_video ref",
    ])
    env = {**os.environ, "OUT_DIR": str(out), "TARGET_ROI_SELECTOR": ".target",
           "ACTION": "hover-and-out:.target", "RECORD_DURATION": "5", "FPS": "30"}
    env.pop("UI_CLONE_VMC_SKIP_RECORD", None)
    proc = subprocess.run(["bash", "-c", prelude], env=env, capture_output=True,
                          text=True, timeout=180, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    receipt = json.loads((out / "ref-video" / "working-video.json").read_text(encoding="utf-8"))
    assert receipt["trimStartReason"] == "tail-action-not-onset-anchored"
    assert receipt["actionOnsetWorkingSeconds"] is None
    assert not stale.exists()
