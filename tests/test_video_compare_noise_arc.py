"""Fork patch 58 (IMSsensory): settling-time arc for a residue-dominated hover.

The strict change-point arc of a low-amplitude hover is decided by post-settle
WebM residue (es17 `.utility a`: ref 112 vs impl 182 frames while both
amplitude curves had settled by f-059 / f-069). These tests drive the
`target_noise_arc_verdict` helper extracted from video-transition-compare.sh on
synthetic target-local delta frames and pin its wiring into the verdict flow.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
VIDEO_COMPARE = ROOT / "scripts" / "verify" / "video-transition-compare.sh"

PADDING = 12
INNER_W = 112
INNER_H = 16
INNER_PIXELS = INNER_W * INNER_H
FRAMES = 300
SOURCE_ROWS = 6  # 10fps WebM expanded to 60fps rows


def _extract_bash_function(script: str, name: str) -> str:
    start = script.index(f"{name}() {{")
    depth = 0
    for index in range(start, len(script)):
        char = script[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return script[start : index + 1]
    raise AssertionError(f"function {name} did not terminate")


def _harness(tmp_path: Path) -> Path:
    script = VIDEO_COMPARE.read_text(encoding="utf-8")
    constants = [
        line
        for line in script.splitlines()
        if re.match(r"VIDEO_COMPARE_TARGET_(NOISE_ARC_[A-Z_]+|MEAN_DELTA_[A-Z_]+)=", line)
    ]
    assert any(line.startswith("VIDEO_COMPARE_TARGET_NOISE_ARC_BAND=") for line in constants)
    harness = tmp_path / "noise-arc.sh"
    harness.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        + "\n".join(constants)
        + "\n"
        + _extract_bash_function(script, "target_noise_arc_verdict")
        + '\ntarget_noise_arc_verdict "$@"\n',
        encoding="utf-8",
    )
    return harness


def _amplitude_curve(
    *,
    first: int,
    ramp_frames: int,
    step: float,
    residue: float,
    seed: int,
    late_excursion: tuple[int, int, float] | None = None,
) -> np.ndarray:
    """Mean max-channel amplitude per 1-based frame, sample-and-hold at 10fps."""
    rng = np.random.default_rng(seed)
    curve = np.zeros(FRAMES + 1)
    pre = 0.3
    for frame in range(1, FRAMES + 1):
        sample = (frame - 1) // SOURCE_ROWS * SOURCE_ROWS + 1
        if frame < first:
            value = pre if frame > 1 else 0.0
        else:
            progress = min(1.0, (sample - first + SOURCE_ROWS) / ramp_frames)
            value = pre + step * max(0.0, progress)
            if progress >= 1.0:
                # Post-settle encoder residue: bounded, non-monotone, per source sample.
                value += residue * step * float(rng.uniform(-1.0, 1.0))
        curve[frame] = value
    if late_excursion is not None:
        start, length, fraction = late_excursion
        curve[start : start + length] -= fraction * step
    return curve


def _write_frames(directory: Path, curve: np.ndarray) -> None:
    directory.mkdir(parents=True)
    for frame in range(1, FRAMES + 1):
        lit = int(round(curve[frame] * INNER_PIXELS / 255.0))
        lit = max(0, min(INNER_PIXELS, lit))
        inner = np.zeros(INNER_PIXELS, dtype=np.uint8)
        inner[:lit] = 255
        image = np.full(
            (INNER_H + 2 * PADDING, INNER_W + 2 * PADDING, 3), 255, dtype=np.uint8
        )
        # The padding ring stays saturated: the verdict must ignore it.
        image[PADDING:-PADDING, PADDING:-PADDING, 0] = inner.reshape(INNER_H, INNER_W)
        image[PADDING:-PADDING, PADDING:-PADDING, 1:] = 0
        Image.fromarray(image).save(directory / f"f-{frame:06d}.png")


def _run(
    tmp_path: Path,
    ref_curve: np.ndarray,
    impl_curve: np.ndarray,
    ref_marks: tuple[int, int],
    impl_marks: tuple[int, int],
) -> tuple[subprocess.CompletedProcess[str], dict[str, object]]:
    ref_dir = tmp_path / "ref-delta-frames"
    impl_dir = tmp_path / "impl-delta-frames"
    _write_frames(ref_dir, ref_curve)
    _write_frames(impl_dir, impl_curve)
    out_json = tmp_path / "target-noise-arc.json"
    proc = subprocess.run(
        [
            "bash",
            str(_harness(tmp_path)),
            str(ref_dir),
            str(ref_marks[0]),
            str(ref_marks[1]),
            str(impl_dir),
            str(impl_marks[0]),
            str(impl_marks[1]),
            "18",
            str(PADDING),
            str(out_json),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    payload = json.loads(out_json.read_text(encoding="utf-8")) if out_json.exists() else {}
    return proc, payload


needs_python_imaging = pytest.mark.skipif(
    shutil.which("python3") is None, reason="python3 not installed"
)


@needs_python_imaging
def test_noise_arc_accepts_es17_shaped_residue_extended_arcs(tmp_path: Path) -> None:
    # es17 shape: both hovers settle within ~30 frames of f-039, but residue
    # change points stretch the strict arcs to 112 vs 182 frames (delta 70).
    ref = _amplitude_curve(first=39, ramp_frames=24, step=9.2, residue=0.07, seed=1)
    impl = _amplitude_curve(first=39, ramp_frames=30, step=9.1, residue=0.07, seed=2)

    proc, payload = _run(tmp_path, ref, impl, (39, 151), (39, 221))

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert payload["status"] == "provisional"
    sides = {side["side"]: side for side in payload["sides"]}  # type: ignore[index]
    assert sides["ref"]["strictArc"] == 112
    assert sides["impl"]["strictArc"] == 182
    assert sides["ref"]["noiseArc"] <= 30
    assert sides["impl"]["noiseArc"] <= 30
    assert payload["delta"] <= payload["tolerance"] == 16
    assert "noise-level arc: ref" in proc.stdout


@needs_python_imaging
def test_noise_arc_rejects_real_transition_twice_as_long(tmp_path: Path) -> None:
    # A genuinely different timeline: the implementation ramps for 60 frames
    # instead of 30 with the same real amplitude. The residue tails are the
    # same as in the es17 shape, so only the real ramp can decide the verdict.
    ref = _amplitude_curve(first=39, ramp_frames=30, step=9.2, residue=0.07, seed=3)
    impl = _amplitude_curve(first=39, ramp_frames=60, step=9.2, residue=0.07, seed=4)

    proc, payload = _run(tmp_path, ref, impl, (39, 151), (39, 221))

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    assert payload["delta"] > payload["tolerance"]
    assert "settling arcs differ" in proc.stdout


@needs_python_imaging
def test_noise_arc_keeps_strict_last_change_for_material_late_excursion(
    tmp_path: Path,
) -> None:
    # The implementation settles on time but repaints 40% of its hover step
    # for 12 frames at f-200: a real late change, far above the residue band.
    ref = _amplitude_curve(first=39, ramp_frames=24, step=9.2, residue=0.05, seed=5)
    impl = _amplitude_curve(
        first=39,
        ramp_frames=24,
        step=9.2,
        residue=0.05,
        seed=6,
        late_excursion=(200, 12, 0.4),
    )

    proc, payload = _run(tmp_path, ref, impl, (39, 151), (39, 221))

    assert proc.returncode == 1, proc.stdout + proc.stderr
    sides = {side["side"]: side for side in payload["sides"]}  # type: ignore[index]
    assert sides["impl"]["settleFrame"] >= 212


@needs_python_imaging
def test_noise_arc_rejects_missing_or_weak_implementation_hover(tmp_path: Path) -> None:
    ref = _amplitude_curve(first=39, ramp_frames=24, step=9.2, residue=0.05, seed=7)
    impl = _amplitude_curve(first=39, ramp_frames=24, step=1.0, residue=0.05, seed=8)

    proc, _ = _run(tmp_path, ref, impl, (39, 151), (39, 221))

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "hover step" in proc.stdout


@needs_python_imaging
def test_noise_arc_rejects_side_without_detected_motion(tmp_path: Path) -> None:
    ref = _amplitude_curve(first=39, ramp_frames=24, step=9.2, residue=0.05, seed=9)
    impl = _amplitude_curve(first=39, ramp_frames=24, step=9.2, residue=0.05, seed=10)

    proc, _ = _run(tmp_path, ref, impl, (39, 151), (1, 1))

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "no detected motion" in proc.stdout


def test_noise_arc_is_provisional_and_only_opens_mean_delta_parity() -> None:
    script = VIDEO_COMPARE.read_text(encoding="utf-8")

    wiring = script.index("ARC_NOISE_PROVISIONAL=0")
    block = script[wiring : script.index("\n  fi\n", script.index("target_noise_arc_verdict \\", wiring)) + 6]
    assert '"$ARC_VERDICT_FAIL" -eq 1 && "$SPLASH_CAL_ELIGIBLE" -eq 0' in block
    assert '-n "$TARGET_ROI_SELECTOR"' in block
    assert "FAIL=" not in block, "the provisional arc must not withdraw the FAIL itself"
    assert "ARC_VERDICT_FAIL=0" not in block

    # The AA tier and the per-frame material tier stay gated on the strict arc.
    assert script.count('if [[ "$ARC_VERDICT_FAIL" -eq 0 \\\n          && "$TARGET_DIMENSIONS_CLOSE" -eq 1') == 1
    assert script.count('if [[ "$ARC_VERDICT_FAIL" -eq 0 \\\n              && "$TARGET_MATERIAL_ROWS"') == 1

    # Only the temporal-mean parity tier accepts the provisional arc ...
    assert script.count('|| "${ARC_NOISE_PROVISIONAL:-0}" -eq 1 )') == 1
    parity_gate = script.index('|| "${ARC_NOISE_PROVISIONAL:-0}" -eq 1 )')
    assert script.index("TARGET_MEAN_REF_IMAGE=", parity_gate) > parity_gate

    # ... and the arc FAIL is withdrawn only inside its pass branch.
    withdrawal = script.index('if [[ "$ARC_VERDICT_FAIL" -eq 1 && "${ARC_NOISE_PROVISIONAL:-0}" -eq 1 ]]; then')
    pass_status = script.index("pass-by-target-mean-delta-parity (raw min")
    declined = script.index("note: temporal-mean delta parity declined")
    assert withdrawal < pass_status < declined
