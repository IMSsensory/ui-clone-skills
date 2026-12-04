"""Regression (latka 88, fork IMSsensory): a hover with no motion on either side is UNMEASURABLE.

es39/es41 at 1440x900: `.footer__menu a` and `.menu-primary ... ul>li` change no
computed style on hover, on ref or impl. Encoder residue still fired change
points, so the gate compared delta-frame noise with noise and reported FAIL
("missing transition", 185-225 failing frames). Measured hover step per side:
0.45-1.57 of 255 on those 4 runs, 9.29-98.80 on 8 runs with real hover motion.
Both sides below the 2.0 floor (and without a transient excursion) is now
UNMEASURABLE (exit 2, never a pass); one side with motion keeps the strict path.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"
QUIET_MSG = "UNMEASURABLE: hover produced no target-local motion on either side"

needs_video_tools = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed",
)


def _extract_bash_function(script: str, name: str) -> str:
    start = script.index(f"\n{name}() {{") + 1
    end = script.index("\nPY\n}\n", start)
    return script[start : end + len("\nPY\n}\n")]


def _write_series(directory: Path, levels: list[float], size: int = 40) -> None:
    """Delta frames whose ROI mean of the max channel equals each level: a
    uniform gray frame of that value (rounded per pixel by mixing two values)."""
    directory.mkdir(parents=True, exist_ok=True)
    for index, level in enumerate(levels, start=1):
        low = int(np.floor(level))
        frac = level - low
        flat = np.full(size * size, low, dtype=np.uint8)
        flat[: int(round(frac * size * size))] = min(255, low + 1)
        pixels = np.repeat(flat.reshape(size, size, 1), 3, axis=2)
        Image.fromarray(pixels, "RGB").save(directory / f"f-{index:06d}.png")


def _quiet(tmp_path: Path, ref_levels: list[float], impl_levels: list[float],
           start: int = 11) -> tuple[float, float, int, dict]:
    script = VTC.read_text(encoding="utf-8")
    _write_series(tmp_path / "ref", ref_levels)
    _write_series(tmp_path / "impl", impl_levels)
    out = tmp_path / "quiet.json"
    proc = subprocess.run(
        ["bash", "-c", _extract_bash_function(script, "_latka88_hover_quiet")
         + '\n_latka88_hover_quiet "$@"', "q",
         str(tmp_path / "ref"), str(start), str(tmp_path / "impl"), str(start),
         "0", "2.0", "5", str(out)],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ref_step, impl_step, both = proc.stdout.split()
    return float(ref_step), float(impl_step), int(both), json.loads(out.read_text(encoding="utf-8"))


def _noise(n: int, base: float, amp: float, seed: int) -> list[float]:
    rng = np.random.default_rng(seed)
    return [float(v) for v in base + rng.uniform(-amp, amp, n)]


def test_both_sides_at_measured_noise_level_are_quiet(tmp_path: Path) -> None:
    # es39 .footer__menu a: pre ~6.4, settled ~5.0, codec wobble of about 1.
    ref = _noise(10, 6.0, 0.8, 1) + _noise(40, 5.0, 0.8, 2)
    impl = _noise(10, 5.8, 0.8, 3) + _noise(40, 5.1, 0.8, 4)
    ref_step, impl_step, both, payload = _quiet(tmp_path, ref, impl)
    assert ref_step < 2.0 and impl_step < 2.0
    assert both == 1 and payload["bothQuiet"] is True


@pytest.mark.parametrize("step,expected", [(1.9, 1), (2.1, 0)])
def test_floor_is_the_per_side_min_step(tmp_path: Path, step: float, expected: int) -> None:
    ref = [3.0] * 10 + [3.0 + step] * 40
    impl = [3.0] * 50
    *_, both, payload = _quiet(tmp_path, ref, impl)
    assert payload["ref"]["step"] == pytest.approx(step, abs=0.05)
    assert both == expected


def test_real_hover_on_one_side_keeps_the_strict_path(tmp_path: Path) -> None:
    # Ref hovers (step 9.3, the smallest measured real hover), impl stays at rest.
    ref = [1.0] * 10 + [10.3] * 40
    impl = [1.0] * 50
    *_, both, payload = _quiet(tmp_path, ref, impl)
    assert payload["ref"]["quiet"] is False and payload["impl"]["quiet"] is True
    assert both == 0


def test_transient_hover_that_returns_to_rest_is_not_quiet(tmp_path: Path) -> None:
    # Animates for 8 rows and returns: settled step 0, but it is real motion.
    pulse = [1.0] * 10 + [1.0] * 5 + [30.0] * 8 + [1.0] * 27
    *_, both, payload = _quiet(tmp_path, pulse, pulse)
    assert payload["ref"]["step"] < 2.0
    assert payload["ref"]["excursion"] > payload["ref"]["preBand"] + 2.0
    assert both == 0


def test_single_row_spike_is_filtered_like_a_keyframe(tmp_path: Path) -> None:
    # One-row spikes (the old VP8 keyframe rows) do not count as motion.
    ref = [2.0] * 10 + [2.0] * 20 + [25.0] + [2.0] * 19
    *_, both, payload = _quiet(tmp_path, ref, ref)
    assert payload["ref"]["excursion"] < 2.0
    assert both == 1


def test_rule_sits_after_the_reference_no_change_check_and_only_for_hover() -> None:
    script = VTC.read_text(encoding="utf-8")
    no_change = script.index("reference selector interaction produced no visible target-local change")
    rule = script.index(QUIET_MSG)
    # Modified by IMSsensory (fork): latka 91 (IMSsensory) - the receipt rm now
    # stands BEFORE the author rule (its exit 2 used to skip the rm and leave a
    # stale receipt); the quiet rule itself still follows the author rule.
    rm_quiet = script.index("rm -f \"$OUT_DIR/target-hover-quiet.json\"")
    assert script.count("rm -f \"$OUT_DIR/target-hover-quiet.json\"") == 1
    assert rm_quiet < no_change
    block_start = script.rindex("if [ -n \"$TARGET_ROI_SELECTOR\" ] && [[ \"$ACTION\" == hover:* ]]", 0, rule)
    block = script[block_start:rule]
    assert no_change < block_start
    assert '[[ "$ACTION" == hover:* ]]' in block
    assert "$VIDEO_COMPARE_TARGET_NOISE_ARC_MIN_STEP" in block
    tail = script[rule : rule + 400]
    assert "exit 2" in tail


# ---- full gate runs (skip-record), shaped like tests/test_video_compare_roi.py ----

def _make_video(path: Path, drawboxes: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    filters = ",".join(["drawbox=x=80:y=60:w=160:h=120:color=black:t=fill", *drawboxes])
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "color=c=red:s=320x240:r=30:d=1", "-vf", filters,
         "-c:v", "libvpx", "-b:v", "300k", str(path)],
        check=True, timeout=120,
    )


def _seed_target_rect(out: Path) -> None:
    payload = {"found": True, "rect": {"x": 80, "y": 60, "width": 160, "height": 120}}
    for side in ("ref", "impl"):
        (out / f"{side}-video" / "target-rect.raw.json").write_text(json.dumps(payload), encoding="utf-8")


def _run_gate(out: Path, action: str = "hover:.target") -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "UI_CLONE_VMC_SKIP_RECORD": "1",
        "VIDEO_COMPARE_ACTION_ONSET_SECONDS": "0.2",
        "RECORD_DURATION": "1",
        "FPS": "30",
        "VIEW_W": "320",
        "VIEW_H": "240",
        "VIDEO_COMPARE_TARGET_PADDING": "0",
    }
    return subprocess.run(
        ["bash", str(VTC), "latka88-quiet-test", "http://ref.invalid", "http://impl.invalid",
         str(out), action],
        env=env, capture_output=True, text=True, timeout=300, check=False,
    )


# A faint 60x60 patch (+18 of 255) that flickers after the onset: enough changed
# pixels for change points, ROI amplitude about 18 * 3600 / 19200 = 3.4 while on,
# settled back to rest. Rows on: 0.40-0.43 s and 0.70-0.73 s (one source frame each).
FLICKER = [
    "drawbox=x=100:y=80:w=60:h=60:color=0x121212:t=fill:enable='between(t,0.40,0.43)'",
    "drawbox=x=100:y=80:w=60:h=60:color=0x121212:t=fill:enable='between(t,0.70,0.73)'",
]
PERSISTENT = ["drawbox=x=80:y=60:w=160:h=120:color=white:t=fill:enable='gte(t,0.5)'"]


@needs_video_tools
def test_gate_reports_quiet_hover_as_unmeasurable(tmp_path: Path) -> None:
    out = tmp_path / "quiet"
    _make_video(out / "ref-video" / "raw.webm", FLICKER)
    _make_video(out / "impl-video" / "raw.webm", FLICKER)
    _seed_target_rect(out)
    proc = _run_gate(out)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert QUIET_MSG in proc.stdout, proc.stdout
    payload = json.loads((out / "target-hover-quiet.json").read_text(encoding="utf-8"))
    assert payload["bothQuiet"] is True
    assert payload["floor"] == pytest.approx(2.0)
    assert "ALL PASS" not in proc.stdout


@needs_video_tools
def test_gate_keeps_failing_a_missing_hover(tmp_path: Path) -> None:
    out = tmp_path / "missing"
    _make_video(out / "ref-video" / "raw.webm", PERSISTENT)
    _make_video(out / "impl-video" / "raw.webm", FLICKER)
    _seed_target_rect(out)
    proc = _run_gate(out)
    assert QUIET_MSG not in proc.stdout, proc.stdout
    assert proc.returncode == 1, proc.stdout + proc.stderr
    payload = json.loads((out / "target-hover-quiet.json").read_text(encoding="utf-8"))
    assert payload["ref"]["quiet"] is False and payload["bothQuiet"] is False


@needs_video_tools
def test_gate_still_passes_a_matching_real_hover(tmp_path: Path) -> None:
    out = tmp_path / "real"
    _make_video(out / "ref-video" / "raw.webm", PERSISTENT)
    _make_video(out / "impl-video" / "raw.webm", PERSISTENT)
    _seed_target_rect(out)
    proc = _run_gate(out)
    assert QUIET_MSG not in proc.stdout
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ALL PASS" in proc.stdout


@needs_video_tools
def test_hover_and_out_is_not_subject_to_the_rule(tmp_path: Path) -> None:
    out = tmp_path / "hover-and-out"
    _make_video(out / "ref-video" / "raw.webm", FLICKER)
    _make_video(out / "impl-video" / "raw.webm", FLICKER)
    _seed_target_rect(out)
    proc = _run_gate(out, "hover-and-out:.target")
    assert QUIET_MSG not in proc.stdout
    assert not (out / "target-hover-quiet.json").exists()
