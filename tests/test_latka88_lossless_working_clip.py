"""Regression (latka 88, fork IMSsensory): the selector working clip adds no codec noise.

video-transition-compare.sh re-encoded the trimmed window with libvpx 1000k and
libvpx's default 128-frame keyframe interval. On the es39 hover recordings every
5 s working clip carried a VP8 keyframe at 4.267-4.300 s that blurred the whole
ROI on both sides (rows 257/259 at 60 fps, mean step 8.8-22.0 of 255), and the
lossy re-encode kept firing change points after the hover settled. The working
clip is now lossless VP9 with one keyframe: it decodes pixel-identical to the
same window of raw.webm.
"""

from __future__ import annotations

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

W, H, RATE = 160, 120, 30


def _function(script: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", script, re.S | re.M)
    assert match, f"{name} not found in {VTC}"
    return match.group(0)


def _working_video_body(script: str) -> str:
    return "_selector_working_video() {" + script.split(
        "\n_selector_working_video() {", 1)[1].split("\nbuild_target_roi_delta_frames() {", 1)[0]


def test_trim_encode_is_lossless_vp9_with_one_keyframe_gop() -> None:
    body = _working_video_body(VTC.read_text(encoding="utf-8"))
    encode = [line for line in body.splitlines() if "-an -c:v " in line]
    assert len(encode) == 1, encode
    line = encode[0]
    assert "-c:v libvpx-vp9 " in line
    assert "-lossless 1" in line
    assert re.search(r"-g 9999\b", line)
    assert "-b:v" not in line
    assert "latka 88 (IMSsensory)" in body


def _make_raw(path: Path, seconds: float) -> None:
    """A lossy VP8 raw clip with motion in every frame and default keyframes,
    shaped like a browser recording (30 fps)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", f"testsrc2=s={W}x{H}:r={RATE}:d={seconds}",
         "-c:v", "libvpx", "-b:v", "300k", str(path)],
        check=True, timeout=120,
    )


def _frames(video: Path, *pre: str) -> list[bytes]:
    raw = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", *pre, "-i", str(video),
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True, timeout=120,
    ).stdout
    size = W * H * 3
    return [raw[i:i + size] for i in range(0, len(raw) - size + 1, size)]


def _keyframes(video: Path) -> list[float]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v",
         "-show_entries", "frame=pts_time,key_frame", "-of", "csv=p=0", str(video)],
        capture_output=True, text=True, check=True, timeout=60,
    ).stdout
    keys = []
    for row in out.splitlines():
        parts = row.split(",")
        if len(parts) >= 2 and parts[0] == "1":
            keys.append(float(parts[1]))
    return keys


def _run_working_video(out: Path) -> Path:
    script = VTC.read_text(encoding="utf-8")
    prelude = "\n".join([
        "set -euo pipefail",
        "RED=''; NC=''",
        'SELECTOR_ONSET_LEAD_SECONDS="${SELECTOR_ONSET_LEAD_SECONDS:-1.0}"',
        _function(script, "_recorded_duration"),
        _function(script, "_latka87_selector_trim_plan"),
        _working_video_body(script),
        "_selector_working_video ref",
    ])
    env = {**os.environ, "OUT_DIR": str(out), "TARGET_ROI_SELECTOR": ".target",
           "ACTION": "hover:.target", "RECORD_DURATION": "5", "FPS": "60"}
    env.pop("UI_CLONE_VMC_SKIP_RECORD", None)
    proc = subprocess.run(["bash", "-c", prelude], env=env, capture_output=True,
                          text=True, timeout=300, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return Path(proc.stdout.strip().splitlines()[-1])


@needs_video_tools
def test_working_clip_is_pixel_identical_to_the_raw_window(tmp_path: Path) -> None:
    """es39 shape: 11.5 s raw, onset 6.0 s, window 5.0-10.0 s. The raw VP8 has
    its own keyframes (128 frames: 4.267 s, 8.533 s); the working clip must
    reproduce the raw window exactly and add no keyframe of its own."""
    out = tmp_path / "out"
    raw = out / "ref-video" / "raw.webm"
    _make_raw(raw, 11.5)
    (out / "ref-video" / "action-onset-seconds.txt").write_text("6.000000\n", encoding="utf-8")
    working = _run_working_video(out)
    assert working == out / "ref-video" / "working.webm"

    keys = _keyframes(working)
    assert len(keys) == 1, f"working clip keyframes {keys}"

    got = _frames(working)
    want = _frames(raw, "-ss", "5.000000", "-t", "5")
    assert len(got) >= 140 and abs(len(got) - len(want)) <= 1, (len(got), len(want))
    worst = 0
    for a, b in zip(got, want):
        if a != b:
            worst = max(worst, max(abs(x - y) for x, y in zip(a, b)))
    assert worst == 0, f"working clip differs from raw window by up to {worst} of 255"


@needs_video_tools
def test_old_lossy_encode_is_what_this_test_rejects(tmp_path: Path) -> None:
    """Calibration: the pre-latka-88 encode of the same window has a keyframe at
    128 frames and differs from the raw window, so the identity test above has
    power against it."""
    raw = tmp_path / "raw.webm"
    _make_raw(raw, 11.5)
    old = tmp_path / "old.webm"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-ss", "5.000000", "-i", str(raw),
         "-t", "5", "-an", "-c:v", "libvpx", "-b:v", "1000k", "-deadline", "realtime",
         "-cpu-used", "8", str(old)],
        check=True, timeout=120,
    )
    assert len(_keyframes(old)) >= 2
    got = _frames(old)
    want = _frames(raw, "-ss", "5.000000", "-t", "5")
    assert any(a != b for a, b in zip(got, want))
