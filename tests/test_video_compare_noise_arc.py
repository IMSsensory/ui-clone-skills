"""Fork patch 58 (IMSsensory): settling-time arc for a residue-dominated hover.

The strict change-point arc of a low-amplitude hover is decided by post-settle
WebM residue (es17 `.utility a`: ref 112 vs impl 182 frames while both
amplitude curves had settled by f-059 / f-069). These tests drive the
`target_noise_arc_verdict` helper extracted from video-transition-compare.sh on
synthetic target-local delta frames and pin its wiring into the verdict flow.

Modified by IMSsensory (fork): latka 60 (IMSsensory). The settling frame is now
measured on a 5-row running median of the amplitude with a 0.20 band, and the
arc delta must pass at bands 0.17, 0.20 and 0.23. The es18 tests replay the
amplitude series measured on the live es18 recording (latka 58 declined it:
raw 10% arcs ref 50 / impl 70) and derived fixtures that must still fail.

Modified by IMSsensory (fork): latka 71 (IMSsensory). The verdict now rests on
the first passage of the filtered amplitude through 0.83 / 0.80 / 0.77 of the
hover step plus a late-change guard (0.25 of step from passage + max_delta),
written as schemaVersion 3. Every negative above still declines; the latka 71
tests replay the real series of every recording (tests/fixtures/noise-arc) and
add late-repaint and half-tempo negatives built on them.

Modified by IMSsensory (fork): latka 76 (IMSsensory). Pins the measured limits:
a doubled short hover (12 -> 24 frames) is inside the absolute 14-frame
tolerance and stays provisional, 18 -> 36 declines; the es22 ref regression
moved one 10fps sample into the late window declines (phase cliff, kept).

Modified by IMSsensory (fork): latka 79 (IMSsensory). That decline is pinned
as a cost accepted, not as a requirement. Pinned too: a 40% repaint that
starts before the window and ends inside it declines (the rejected
6-row-overlap rule passed it), and the cliff sits between f-076 and f-077.

Modified by IMSsensory (fork): latka 81 (IMSsensory). The mid-ramp passage
(0.60/0.65/0.70 of step, 7-row mean on the median, arc from the interpolated
0.25 onset) decides with tolerance floor(18 / 2) = 9; the latka 71 finish
stays as a settle cap at 36, written as schemaVersion 4. All six real
recordings (es26, es27 added) are provisional with margin >= 4; every negative
still declines; the latka 79 pins (es22 +6 cost, phase cliff) are unchanged.

Modified by IMSsensory (fork): latka 84 - (IMSsensory). The settle cap is
floor(5 * 18 / 3) = 30 (was 36): seven real recordings (es29 rebuilt from
es26 ref + es27 impl) keep margin >= 4, the es18 ref hold declines from 29
rows. 30% and 35% repaints starting at passage + 10 are pinned as declined
against the rejected mild late dip rule; the es22 +6 cost stays.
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


def _write_exact_frames(directory: Path, curve: np.ndarray) -> None:
    """Modified by IMSsensory (fork): latka 60 - frames whose inner mean
    max-channel amplitude equals the curve to 1/1792 of a level, so a measured
    amplitude series replays without the 0.14-level pixel quantization."""
    directory.mkdir(parents=True)
    for frame in range(1, FRAMES + 1):
        total = max(0.0, float(curve[frame])) * INNER_PIXELS
        lit = min(INNER_PIXELS, int(total // 255))
        inner = np.zeros(INNER_PIXELS, dtype=np.uint8)
        inner[:lit] = 255
        if lit < INNER_PIXELS:
            inner[lit] = min(255, int(round(total - lit * 255)))
        image = np.full(
            (INNER_H + 2 * PADDING, INNER_W + 2 * PADDING, 3), 255, dtype=np.uint8
        )
        image[PADDING:-PADDING, PADDING:-PADDING, 0] = inner.reshape(INNER_H, INNER_W)
        image[PADDING:-PADDING, PADDING:-PADDING, 1:] = 0
        Image.fromarray(image).save(directory / f"f-{frame:06d}.png")


def _run(
    tmp_path: Path,
    ref_curve: np.ndarray,
    impl_curve: np.ndarray,
    ref_marks: tuple[int, int],
    impl_marks: tuple[int, int],
    writer=_write_frames,
) -> tuple[subprocess.CompletedProcess[str], dict[str, object]]:
    ref_dir = tmp_path / "ref-delta-frames"
    impl_dir = tmp_path / "impl-delta-frames"
    writer(ref_dir, ref_curve)
    writer(impl_dir, impl_curve)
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
    # Modified by IMSsensory (fork): latka 60 - band 0.20 gives floor(18 * 0.8).
    assert payload["delta"] <= payload["tolerance"] == 14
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


# Modified by IMSsensory (fork): latka 60 - es18 fixtures. Amplitude series of
# the live es18 recording (`.utility a`, 112x16 inner crop of the target-local
# delta frames, padding 12), mean max-channel of 255 per extracted 60fps row,
# rounded to 0.001 and run-length encoded as value*rows. Strict change-point
# marks of that run: ref 39-213, impl 39-179.
ES18_REF = (
    "0*2 0.22*2 0.295*34 3.735*4 3.714*2 5.176*4 5.201*2 7.129*6 7.124*2 7.214*2 "
    "8.369*2 7.814*2 8.107*2 8.054*2 8.181*2 8.174*2 8.564*4 8.565*4 8.498*4 "
    "8.487*4 8.696*4 8.688*2 9.181*4 9.182*4 9.133*2 9.161*2 9.507*2 9.505*6 "
    "9.532*2 9.723*4 9.743*2 10.319*12 10.377*4 10.321*2 10.319*2 9.969*6 "
    "9.982*4 9.927*4 9.968*2 9.964*2 9.971*2 9.977*2 9.979*6 9.956*4 9.628*12 "
    "9.626*16 9.645*2 9.644*2 9.648*2 9.637*4 9.598*4 9.588*4 9.597*6 9.603*30 "
    "25.686*2 8.773*22 8.792*6 8.794*2 8.815*4 8.814*2 8.816*2 8.818*4"
)
ES18_IMPL = (
    "0*2 0.103*2 0.271*34 3.959*4 3.908*2 5.488*4 5.546*2 7.248*2 7.246*4 "
    "7.231*2 7.754*4 8.457*4 8.478*2 9.25*2 9.244*6 9.318*2 9.718*2 9.71*2 "
    "9.702*4 9.867*2 9.855*4 9.811*4 9.753*2 9.75*2 9.797*2 9.907*4 7.91*2 "
    "9.313*8 9.834*2 9.751*2 9.761*4 9.97*4 9.915*2 9.969*2 9.713*6 9.662*4 "
    "9.679*2 9.671*2 9.675*2 9.73*2 9.925*6 9.926*2 9.925*2 9.951*2 9.924*2 "
    "9.901*2 9.763*4 9.776*4 9.695*2 9.698*2 9.299*14 9.295*2 9.285*20 "
    "9.319*12 9.25*2 9.291*4 9.247*2 9.281*6 9.247*2 9.281*2 9.247*2 9.281*2 "
    "9.247*2 9.281*4 9.247*2 25.354*2 8.792*22 8.81*2 8.805*6 8.774*6 "
    "8.778*2 8.755*4"
)
ES18_REF_MARKS = (39, 213)
ES18_IMPL_MARKS = (39, 179)
ES18_SCHEMA_V1_KEYS = {
    "schemaVersion", "status", "band", "tolerance", "strictMaxDelta",
    "stepRatio", "stepRatioFloor", "delta", "sides",
}
ES18_SIDE_V1_KEYS = {
    "side", "firstChange", "strictLastChange", "settleFrame", "strictArc",
    "noiseArc", "preLevel", "settledLevel", "step", "trimmedResidueOfStep",
}


def _es18_curve(encoded: str) -> np.ndarray:
    values: list[float] = []
    for token in encoded.split():
        value, _, rows = token.partition("*")
        values.extend([float(value)] * int(rows or "1"))
    assert len(values) == FRAMES
    return np.asarray([0.0] + values)


def _sides(payload: dict[str, object]) -> dict[str, dict[str, object]]:
    return {side["side"]: side for side in payload["sides"]}  # type: ignore[index]


@needs_python_imaging
def test_latka60_es18_recording_settles_equally_and_is_provisional(tmp_path: Path) -> None:
    ref = _es18_curve(ES18_REF)
    impl = _es18_curve(ES18_IMPL)

    proc, payload = _run(
        tmp_path, ref, impl, ES18_REF_MARKS, ES18_IMPL_MARKS, writer=_write_exact_frames
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    # Modified by IMSsensory (fork): latka 71 - schemaVersion 3 keeps every
    # version 2 key; the values below are the latka 60 settling readout.
    # Modified by IMSsensory (fork): latka 81 - schemaVersion 4 keeps them too.
    assert payload["schemaVersion"] == 4
    assert payload["status"] == "provisional"
    assert ES18_SCHEMA_V1_KEYS <= set(payload)
    sides = _sides(payload)
    for side in sides.values():
        assert ES18_SIDE_V1_KEYS <= set(side)
    assert payload["method"] == "median-filtered-band-sweep"
    assert payload["bands"] == [0.17, 0.2, 0.23]
    assert payload["tolerances"] == [14, 14, 13]
    assert sides["ref"]["noiseArc"] == 22
    assert sides["impl"]["noiseArc"] == 20
    assert payload["deltas"] == [4, 2, 10]
    assert payload["worstMargin"] == 3
    assert abs(sides["ref"]["step"] - 9.308) < 0.01
    assert abs(sides["impl"]["step"] - 9.01) < 0.01
    # latka 58's raw 10% band on the same frames still reads the live decline.
    assert sides["ref"]["rawNoiseArc"] == 50
    assert sides["impl"]["rawNoiseArc"] == 70
    assert payload["rawDelta"] == 20 > payload["rawTolerance"] == 16


@needs_python_imaging
def test_latka60_es18_with_impl_ramp_stretched_twice_is_declined(tmp_path: Path) -> None:
    # Same recording, but the implementation plays its whole post-onset curve
    # at half speed: a genuinely twice-as-long hover transition.
    ref = _es18_curve(ES18_REF)
    impl = _es18_curve(ES18_IMPL)
    first = ES18_IMPL_MARKS[0]
    stretched = impl.copy()
    for frame in range(first, FRAMES + 1):
        stretched[frame] = impl[first + (frame - first) // 2]

    proc, payload = _run(
        tmp_path, ref, stretched, ES18_REF_MARKS, ES18_IMPL_MARKS, writer=_write_exact_frames
    )

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    assert payload["delta"] > payload["tolerance"]
    assert "settling arcs differ" in proc.stdout


@needs_python_imaging
def test_latka60_es18_real_late_change_ends_the_settling_arc_after_it(tmp_path: Path) -> None:
    # A real repaint of 40% of the hover step for 12 rows (two 10fps samples,
    # f-150..f-161) inside impl's strict arc, long after it settled: the
    # settling frame cannot precede the end of that repaint at any band.
    ref = _es18_curve(ES18_REF)
    impl = _es18_curve(ES18_IMPL)
    impl[150:162] -= 0.4 * 9.01

    proc, payload = _run(
        tmp_path, ref, impl, ES18_REF_MARKS, ES18_IMPL_MARKS, writer=_write_exact_frames
    )

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    impl_side = _sides(payload)["impl"]
    assert impl_side["settleFrame"] == 162
    assert impl_side["settleFrameBandLow"] == 162
    assert impl_side["settleFrameBandHigh"] == 162
    assert payload["delta"] > payload["tolerance"]


@needs_python_imaging
def test_latka60_median_keeps_a_two_source_frame_change(tmp_path: Path) -> None:
    # The median drops a one-source-frame dip (2 rows, es18 impl f-105), but a
    # 40% change that lasts two source frames (4 rows) must survive it.
    ref = _es18_curve(ES18_REF)
    impl = _es18_curve(ES18_IMPL)
    impl[150:154] -= 0.4 * 9.01

    proc, payload = _run(
        tmp_path, ref, impl, ES18_REF_MARKS, ES18_IMPL_MARKS, writer=_write_exact_frames
    )

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _sides(payload)["impl"]["settleFrame"] >= 153


@needs_python_imaging
def test_latka60_verdict_on_the_band_edge_is_declined(tmp_path: Path) -> None:
    # ref hovers at 0.19 of its step below the settled level for 40 rows: the
    # nominal 0.20 band calls it settled (delta 2), the 0.17 band does not.
    ref = _es18_curve(ES18_REF)
    impl = _es18_curve(ES18_IMPL)
    ref[61:101] = 9.603 - 0.19 * 9.308

    proc, payload = _run(
        tmp_path, ref, impl, ES18_REF_MARKS, ES18_IMPL_MARKS, writer=_write_exact_frames
    )

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    assert payload["delta"] <= payload["tolerance"]
    assert payload["worstMargin"] < 0
    assert "hinges on the band edge" in proc.stdout


def test_latka60_constants() -> None:
    script = VIDEO_COMPARE.read_text(encoding="utf-8")
    assert '\nVIDEO_COMPARE_TARGET_NOISE_ARC_BAND="0.20"\n' in script
    assert '\nVIDEO_COMPARE_TARGET_NOISE_ARC_BAND_SPREAD="0.03"\n' in script
    assert '\nVIDEO_COMPARE_TARGET_NOISE_ARC_FILTER_ROWS="5"\n' in script
    assert '\nVIDEO_COMPARE_TARGET_NOISE_ARC_RAW_BAND="0.10"\n' in script
    # Thresholds outside the settling estimate are untouched by latka 60.
    assert '\nVIDEO_COMPARE_TARGET_NOISE_ARC_MIN_STEP="2.0"\n' in script
    assert '\nVIDEO_COMPARE_TARGET_MEAN_DELTA_ENERGY_RATIO="0.75"\n' in script


# Modified by IMSsensory (fork): latka 65 - the es17 `.utility a` recording
# (strict marks ref 39-151, impl 39-221) replayed as its measured amplitude
# series, rounded to 0.001 of a level like the es18 fixtures above.
ES17_REF = (
    "0*2 0.22*2 0.295*34 3.868*4 3.845*2 5.216*4 5.241*2 7.206*6 7.205*2 9.475*8 "
    "9.523*2 9.441*2 9.434*2 9.332*2 8.935*6 9.235*2 9.241*2 9.232*2 9.122*2 "
    "9.497*4 9.546*2 9.569*2 9.651*2 9.649*2 9.67*2 9.958*2 9.918*2 9.922*2 "
    "10.239*4 10.237*4 10.257*2 10.248*2 10.278*2 10.244*2 10.232*4 10.161*12 "
    "10.156*2 10.149*2 10.118*4 10.144*2 9.544*4 9.542*10 9.541*20 9.557*4 "
    "9.558*2 9.568*8 9.499*2 9.521*4 9.499*4 9.521*4 9.499*2 9.521*2 9.499*2 "
    "9.521*4 9.499*4 9.521*2 9.499*2 9.521*2 9.499*2 9.521*4 9.524*2 9.499*2 "
    "9.521*2 9.499*2 9.521*2 9.499*2 9.521*4 9.499*2 25.671*2 8.826*22 8.814*6 "
    "8.912*4 8.898*2 8.91*2 8.914*2 9.079*2 9.055*2"
)
ES17_IMPL = (
    "0*2 0.261*2 0.27*34 3.585*4 3.583*2 3.704*2 6.199*6 6.771*4 6.762*2 6.775*2 "
    "8.271*8 8.992*2 8.982*4 8.96*2 9.518*2 9.519*4 9.746*2 9.742*6 10.06*8 "
    "10.059*2 10.028*2 9.242*2 10.021*2 10.039*2 10.044*6 10.045*2 10.044*2 "
    "10.015*2 9.974*2 10.172*6 9.42*6 9.441*2 9.418*2 9.437*2 9.432*2 9.494*2 "
    "9.444*2 9.359*16 9.361*2 9.45*2 9.43*4 9.46*2 9.448*2 9.321*6 9.324*6 "
    "9.327*4 9.345*8 9.499*22 9.475*8 9.497*6 9.502*6 9.478*2 9.486*2 9.478*2 "
    "9.486*2 9.478*6 9.486*2 25.748*2 8.694*22 8.706*2 8.708*6 8.751*8 8.725*4"
)


@needs_python_imaging
def test_latka65_es17_recording_stays_provisional(tmp_path: Path) -> None:
    proc, payload = _run(
        tmp_path,
        _es18_curve(ES17_REF),
        _es18_curve(ES17_IMPL),
        (39, 151),
        (39, 221),
        writer=_write_exact_frames,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert payload["status"] == "provisional"
    assert payload["deltas"] == [2, 2, 2]
    sides = _sides(payload)
    assert sides["ref"]["noiseArc"] == 20
    assert sides["impl"]["noiseArc"] == 22


@needs_python_imaging
def test_latka65_side_with_one_change_point_is_declined(tmp_path: Path) -> None:
    # Modified by IMSsensory (fork): latka 65 - arc_timing_verdict hard-fails a
    # side whose strict arc is 0 (one change point) against a real arc. The
    # settling frame never passes the strict last change, so such a side read
    # noise arc 0 and, against this short ref arc, provisional before latka 65.
    ref = _amplitude_curve(first=40, ramp_frames=12, step=9.2, residue=0.05, seed=3)
    impl = _amplitude_curve(first=40, ramp_frames=12, step=9.2, residue=0.05, seed=4)

    proc, payload = _run(tmp_path, ref, impl, (40, 120), (52, 52))

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "strict arc is 0" in proc.stdout
    assert payload == {}


# Modified by IMSsensory (fork): latka 71 - real amplitude series of every
# recording of `.utility a` (tests/fixtures/noise-arc/esNN_a_{ref,impl}.json:
# 300 floats, the function's own computation with padding 12, plus the strict
# change points of that run). Each one must read provisional on the first
# passage + late guard. Expected finish deltas per recording, measured
# 2026-12-03 (es23 replayed the es18 ref video: its ref series is identical);
# a recording added later (es24 and on) only has to be provisional.
FIXTURES = ROOT / "tests" / "fixtures" / "noise-arc"
LATKA71_EXPECTED_FINISH_DELTAS = {
    "es17": [2, 2, 2],
    "es18": [4, 2, 10],
    "es22": [4, 0, 0],
    "es23": [10, 8, 8],
    # Modified by IMSsensory (fork): latka 81 - es26, es27 (latka 71 finish).
    "es26": [2, 2, 10],
    "es27": [26, 14, 14],
}
SCHEMA_V2_KEYS = ES18_SCHEMA_V1_KEYS | {
    "method", "filterRows", "bandSpread", "bands", "tolerances", "deltas",
    "worstMargin", "rawBand", "rawTolerance", "rawDelta",
}
SIDE_V2_KEYS = ES18_SIDE_V1_KEYS | {
    "settleFrameBandLow", "settleFrameBandHigh", "noiseArcBandLow",
    "noiseArcBandHigh", "rawSettleFrame", "rawNoiseArc", "rawTrimmedResidueOfStep",
}
SCHEMA_V3_NEW_KEYS = {
    "decidingMethod", "bandSweepStatus", "passageLevels", "lateGuard",
    "lateWindowOffset", "finishTolerances", "finishDeltas", "finishDelta",
    "finishWorstMargin",
}
SIDE_V3_NEW_KEYS = {
    "passageFrame", "passageFrameBandLow", "passageFrameBandHigh",
    "lateWindowStart", "lateWindowPeakOfStep", "lateChangeEnd", "finishFrame",
    "finishArc", "finishArcBandLow", "finishArcBandHigh",
}


def _recordings() -> list[str]:
    return sorted(path.name[: -len("_a_ref.json")] for path in FIXTURES.glob("es*_a_ref.json"))


def _fixture(recording: str, side: str) -> tuple[np.ndarray, tuple[int, int]]:
    data = json.loads((FIXTURES / f"{recording}_a_{side}.json").read_text(encoding="utf-8"))
    series = [float(value) for value in data["series"]]
    assert len(series) == FRAMES
    return np.asarray([0.0] + series), (int(data["firstChange"]), int(data["strictLastChange"]))


def _run_fixture(tmp_path: Path, recording: str, ref=None, impl=None):
    ref_curve, ref_marks = _fixture(recording, "ref")
    impl_curve, impl_marks = _fixture(recording, "impl")
    return _run(
        tmp_path,
        ref_curve if ref is None else ref,
        impl_curve if impl is None else impl,
        ref_marks,
        impl_marks,
        writer=_write_exact_frames,
    )


def _half_tempo(curve: np.ndarray, first: int) -> np.ndarray:
    stretched = curve.copy()
    for frame in range(first, FRAMES + 1):
        stretched[frame] = curve[first + (frame - first) // 2]
    return stretched


def test_latka71_fixtures_cover_the_measured_recordings() -> None:
    assert {"es17", "es18", "es22", "es23"} <= set(_recordings())
    for recording in _recordings():
        for side in ("ref", "impl"):
            _, marks = _fixture(recording, side)
            assert 2 <= marks[0] < marks[1] <= FRAMES


@needs_python_imaging
@pytest.mark.parametrize("recording", _recordings())
def test_latka71_real_recording_is_provisional(tmp_path: Path, recording: str) -> None:
    proc, payload = _run_fixture(tmp_path, recording)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    # Modified by IMSsensory (fork): latka 81 - the mid-ramp passage decides.
    assert payload["schemaVersion"] == 4
    assert payload["status"] == "provisional"
    assert payload["decidingMethod"] == "mid-ramp-passage-settle-cap"
    assert SCHEMA_V2_KEYS | SCHEMA_V3_NEW_KEYS <= set(payload)
    for side in _sides(payload).values():
        assert SIDE_V2_KEYS | SIDE_V3_NEW_KEYS <= set(side)
        assert side["lateChangeEnd"] is None
        assert side["lateWindowPeakOfStep"] < payload["lateGuard"]
    assert payload["passageLevels"] == [0.83, 0.8, 0.77]
    assert payload["finishTolerances"] == payload["tolerances"] == [14, 14, 13]
    # Modified by IMSsensory (fork): latka 81 - the latka 71 finish margin is
    # informational (es27 reads -12); the deciding margins are pinned below.
    assert payload["verdictWorstMargin"] >= 4
    if recording in LATKA71_EXPECTED_FINISH_DELTAS:
        assert payload["finishDeltas"] == LATKA71_EXPECTED_FINISH_DELTAS[recording]
    assert "first passage 0.83/0.80/0.77 of step (latka 71, settle cap)" in proc.stdout


@needs_python_imaging
def test_latka71_es22_backward_settling_declined_it_and_first_passage_does_not(
    tmp_path: Path,
) -> None:
    # es22 live run: latka 60 declined on deltas 40/16/16. ref regressed to
    # 0.35 of its step at f-063..074 right after its first passage (f-059),
    # impl crept to 0.19 at f-103..114; neither reaches the late window.
    proc, payload = _run_fixture(tmp_path, "es22")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert payload["bandSweepStatus"] == "declined"
    assert payload["deltas"] == [40, 16, 16]
    sides = _sides(payload)
    assert sides["ref"]["settleFrame"] == 75
    assert sides["ref"]["passageFrame"] == sides["impl"]["passageFrame"] == 59
    assert sides["ref"]["lateWindowStart"] == 59 + 18
    assert 0.17 < sides["impl"]["lateWindowPeakOfStep"] < 0.20


@needs_python_imaging
def test_latka71_es22_real_late_repaint_is_declined(tmp_path: Path) -> None:
    # A real repaint of 40% of impl's step for two 10fps samples (12 rows).
    impl, _ = _fixture("es22", "impl")
    impl[150:162] -= 0.4 * 9.172

    proc, payload = _run_fixture(tmp_path, "es22", impl=impl)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    impl_side = _sides(payload)["impl"]
    assert impl_side["lateChangeEnd"] == 162
    assert impl_side["finishFrame"] == 162
    assert "impl late change above 0.25 of step until f-162" in proc.stdout
    assert "settling arcs differ" in proc.stdout


@needs_python_imaging
def test_latka71_es18_repaint_just_inside_the_late_window_is_declined(tmp_path: Path) -> None:
    # impl's first passage is f-059, so the late window opens at f-077; a 40%
    # repaint at f-080..091 is the earliest one the guard must still catch.
    impl, _ = _fixture("es18", "impl")
    impl[80:92] -= 0.4 * 9.01

    proc, payload = _run_fixture(tmp_path, "es18", impl=impl)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    impl_side = _sides(payload)["impl"]
    assert impl_side["lateWindowStart"] == 77
    assert impl_side["lateChangeEnd"] == 92
    assert payload["finishDelta"] > payload["tolerance"]


@needs_python_imaging
def test_latka71_es22_ref_regression_reaching_the_late_window_is_declined(
    tmp_path: Path,
) -> None:
    # The es22 ref regression (0.35 of step from f-063) is exempt only because
    # it ends at f-074, before passage + max_delta (f-077). Held to f-086 it
    # crosses into the late window and ends ref's arc after it.
    ref, _ = _fixture("es22", "ref")
    ref[63:87] = ref[70]

    proc, payload = _run_fixture(tmp_path, "es22", ref=ref)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    ref_side = _sides(payload)["ref"]
    assert ref_side["passageFrame"] == 59
    assert ref_side["lateChangeEnd"] == 87
    assert payload["finishDelta"] > payload["tolerance"]
    assert "ref late change" in proc.stdout


@needs_python_imaging
@pytest.mark.parametrize("recording", ["es17", "es22"])
def test_latka71_impl_at_half_tempo_is_declined(tmp_path: Path, recording: str) -> None:
    # The es18 half-tempo case is test_latka60_es18_with_impl_ramp_stretched_twice.
    impl, marks = _fixture(recording, "impl")

    proc, payload = _run_fixture(tmp_path, recording, impl=_half_tempo(impl, marks[0]))

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    assert payload["finishDelta"] > payload["tolerance"]
    assert "settling arcs differ" in proc.stdout


def test_latka71_constants() -> None:
    script = VIDEO_COMPARE.read_text(encoding="utf-8")
    assert '\nVIDEO_COMPARE_TARGET_NOISE_ARC_LATE_GUARD="0.25"\n' in script
    # The guard must sit above the widest swept band (0.20 + 0.03).
    # Modified by IMSsensory (fork): latka 81 - the guard is no longer the last
    # argument of the heredoc; it is still passed exactly once.
    assert script.count('"$VIDEO_COMPARE_TARGET_NOISE_ARC_LATE_GUARD" \\\n') == 1
    assert script.count('"$VIDEO_COMPARE_TARGET_NOISE_ARC_ONSET_LEVEL" <<\'PY\'') == 1



# Modified by IMSsensory (fork): latka 76 - measured limits of the latka 71 rule.
@needs_python_imaging
@pytest.mark.parametrize(("ramp", "status"), [(12, "provisional"), (18, "declined")])
def test_latka76_doubled_ramp_declines_only_past_the_absolute_tolerance(
    tmp_path: Path, ramp: int, status: str
) -> None:
    # The finish tolerance is floor(18 * (1 - band)) frames, absolute, as the
    # author's arc contract: doubling a 12-frame ramp adds 12 frames (inside
    # 14), doubling an 18-frame ramp adds 18 (outside).
    ref = _amplitude_curve(first=39, ramp_frames=ramp, step=9.2, residue=0.07, seed=100)
    impl = _amplitude_curve(first=39, ramp_frames=2 * ramp, step=9.2, residue=0.07, seed=200)

    proc, payload = _run(tmp_path, ref, impl, (39, 151), (39, 221))

    assert payload["status"] == status, proc.stdout + proc.stderr
    assert payload["finishDeltas"] == [ramp, ramp, ramp]
    assert payload["finishTolerances"] == [14, 14, 13]


@needs_python_imaging
def test_latka79_pinned_cost_es22_ref_regression_one_sample_later_declines(
    tmp_path: Path,
) -> None:
    """Modified by IMSsensory (fork): latka 79 - PINNED COST, not a necessity.

    The real es22 ref regression (f-063..074, 0.35 of step) moved by one 10fps
    sample ends at f-080, inside the window opened at f-077, and the pair
    declines. A rule could read it provisional (measured: window at passage +
    24, or 6-row overlap for pre-window excursions); both were rejected, so
    this decline is the accepted price of a fail-closed late guard. Change this
    pin only together with a rule that still declines every negative below.
    """
    ref, _ = _fixture("es22", "ref")
    shifted = ref.copy()
    shifted[63:69] = ref[75:81]
    shifted[69:81] = ref[63:75]

    proc, payload = _run_fixture(tmp_path, "es22", ref=shifted)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    ref_side = _sides(payload)["ref"]
    assert ref_side["passageFrame"] == 59
    assert ref_side["lateWindowStart"] == 77
    assert ref_side["lateChangeEnd"] == 81
    assert payload["finishDeltas"] == [18, 22, 22]


def test_latka76_limits_are_documented_in_the_verdict_comment() -> None:
    script = VIDEO_COMPARE.read_text(encoding="utf-8")
    start = script.index("# Modified by IMSsensory (fork): latka 76")
    comment = script[start : script.index("target_noise_arc_verdict() {", start)]
    assert "12 -> 24 stay provisional" in comment
    assert "Phase cliff" in comment
    # Modified by IMSsensory (fork): latka 79 - the cost and the rejected rules.
    assert "latka 79" in comment
    assert "cost\n# accepted, not a requirement" in comment


# Modified by IMSsensory (fork): latka 79 - pins against the rejected
# 6-row-overlap rule and the measured position of the phase cliff.
@needs_python_imaging
@pytest.mark.parametrize(
    ("start", "end", "deltas"),
    [(70, 77, [15, 17, 17]), (66, 81, [19, 21, 21]), (70, 81, [19, 21, 21])],
)
def test_latka79_es18_repaint_starting_before_the_window_and_ending_in_it_is_declined(
    tmp_path: Path, start: int, end: int, deltas: list[int]
) -> None:
    # impl's late window opens at f-077. A 40% repaint that starts before it
    # and ends 1..5 rows inside it is a real late change: declined. The
    # rejected 6-row-overlap rule read f-070..081 provisional (4/2/10).
    impl, _ = _fixture("es18", "impl")
    impl[start : end + 1] -= 0.4 * 9.01

    proc, payload = _run_fixture(tmp_path, "es18", impl=impl)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    impl_side = _sides(payload)["impl"]
    assert impl_side["lateWindowStart"] == 77
    assert impl_side["lateChangeEnd"] == end + 1
    assert payload["finishDeltas"] == deltas


@needs_python_imaging
@pytest.mark.parametrize(
    ("held_to", "status", "deltas"),
    [
        (76, "provisional", [4, 0, 0]),
        (77, "declined", [15, 19, 19]),
        (81, "declined", [19, 23, 23]),
        (82, "declined", [20, 24, 24]),
    ],
)
def test_latka79_es22_phase_cliff_sits_at_the_window_start(
    tmp_path: Path, held_to: int, status: str, deltas: list[int]
) -> None:
    # Documentation of the cliff (cost accepted): es22 ref held at its 0.35 dip
    # level from f-063 stays provisional while it ends before the window
    # (f-077) and declines from the first row inside it.
    ref, _ = _fixture("es22", "ref")
    ref[63 : held_to + 1] = ref[70]

    proc, payload = _run_fixture(tmp_path, "es22", ref=ref)

    assert payload["status"] == status, proc.stdout + proc.stderr
    assert payload["finishDeltas"] == deltas
    expected_end = None if status == "provisional" else held_to + 1
    assert _sides(payload)["ref"]["lateChangeEnd"] == expected_end


# Modified by IMSsensory (fork): latka 81 - the mid-ramp passage decides; the
# latka 71 finish is a settle cap at 2 * max_delta. es26 and es27 fixtures
# added (es27 is the live false decline of latka 71: 26/14/14).
LATKA81_SCHEMA_V4_NEW_KEYS = {
    "midLevels", "midBoxRows", "onsetLevel", "midTolerance", "midDeltas",
    "midDelta", "midWorstMargin", "settleTolerance", "settleWorstMargin",
    "latka71Status", "verdictWorstMargin",
}
LATKA81_SIDE_V4_NEW_KEYS = {
    "onsetFrame", "midPassageFrame", "midPassageFrameLevelLow",
    "midPassageFrameLevelHigh", "midArc", "midArcLevelLow", "midArcLevelHigh",
}
LATKA81_REAL_RECORDINGS = ("es17", "es18", "es22", "es23", "es26", "es27")


def test_latka81_fixtures_include_es26_and_es27() -> None:
    assert set(LATKA81_REAL_RECORDINGS) <= set(_recordings())
    # es26 change points were not kept by the run: impl takes es18's (same
    # series bit for bit), ref first change = amplitude onset, ref last change
    # = 299 (widest late window). Recorded in the fixture itself.
    for side in ("ref", "impl"):
        data = json.loads((FIXTURES / f"es26_a_{side}.json").read_text(encoding="utf-8"))
        assert "reconstructed" in data["marksSource"]
    for side, marks in (("ref", (39, 135)), ("impl", (39, 297))):
        assert _fixture("es27", side)[1] == marks


@needs_python_imaging
@pytest.mark.parametrize("recording", LATKA81_REAL_RECORDINGS)
def test_latka81_every_real_recording_is_provisional_with_margin(
    tmp_path: Path, recording: str
) -> None:
    proc, payload = _run_fixture(tmp_path, recording)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert payload["schemaVersion"] == 4
    assert payload["status"] == "provisional"
    assert payload["decidingMethod"] == "mid-ramp-passage-settle-cap"
    assert SCHEMA_V2_KEYS | SCHEMA_V3_NEW_KEYS | LATKA81_SCHEMA_V4_NEW_KEYS <= set(payload)
    for side in _sides(payload).values():
        assert SIDE_V2_KEYS | SIDE_V3_NEW_KEYS | LATKA81_SIDE_V4_NEW_KEYS <= set(side)
        assert side["onsetFrame"] <= side["firstChange"]
    assert payload["midLevels"] == [0.6, 0.65, 0.7]
    assert payload["midTolerance"] == 9
    # Modified by IMSsensory (fork): latka 84 - settle cap 30 (was 36).
    assert payload["settleTolerance"] == 30
    assert payload["midWorstMargin"] >= 4
    assert payload["settleWorstMargin"] >= 4
    assert payload["verdictWorstMargin"] >= 4
    assert "mid-ramp passage 0.60/0.65/0.70 of step (latka 81, decides)" in proc.stdout


@needs_python_imaging
def test_latka81_es27_false_decline_of_latka71_is_provisional(tmp_path: Path) -> None:
    # es27 ref plateaus at 0.74 of step, dips to 0.65 and reaches 0.82 only at
    # f-075: the 0.80 passage lags impl by 14 frames, 0.83 by 26. Its ramp
    # matches impl within 3 frames at every mid level. impl's strict last
    # change f-297 is residue: the late window peak stays near 0.1 of step.
    proc, payload = _run_fixture(tmp_path, "es27")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert payload["latka71Status"] == "declined"
    assert payload["finishDeltas"] == [26, 14, 14]
    assert payload["finishWorstMargin"] == -12
    assert payload["status"] == "provisional"
    assert max(payload["midDeltas"]) <= 3
    sides = _sides(payload)
    assert sides["ref"]["passageFrame"] == 75
    assert sides["impl"]["passageFrame"] == 61
    assert sides["impl"]["strictLastChange"] == 297
    assert sides["impl"]["lateChangeEnd"] is None
    assert sides["impl"]["lateWindowPeakOfStep"] < 0.11


@needs_python_imaging
@pytest.mark.parametrize("ramp", [18, 24, 30])
def test_latka81_doubled_ramp_from_18_frames_is_declined(tmp_path: Path, ramp: int) -> None:
    ref = _amplitude_curve(first=39, ramp_frames=ramp, step=9.2, residue=0.07, seed=100)
    impl = _amplitude_curve(first=39, ramp_frames=2 * ramp, step=9.2, residue=0.07, seed=200)

    proc, payload = _run(tmp_path, ref, impl, (39, 151), (39, 221))

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    assert max(payload["midDeltas"]) > payload["midTolerance"] == 9
    assert "settling arcs differ" in proc.stdout


@needs_python_imaging
@pytest.mark.parametrize("recording", ["es17", "es18", "es22"])
def test_latka81_impl_at_half_tempo_is_declined_on_the_mid_passage(
    tmp_path: Path, recording: str
) -> None:
    impl, marks = _fixture(recording, "impl")

    proc, payload = _run_fixture(tmp_path, recording, impl=_half_tempo(impl, marks[0]))

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    assert max(payload["midDeltas"]) > payload["midTolerance"]


@needs_python_imaging
def test_latka81_ref_held_below_settled_is_declined_by_the_settle_cap(tmp_path: Path) -> None:
    # The mid passage does not see a slow settle above 0.70 of step; the
    # settle cap (0.83 passage, 42 frames > 36) does.
    ref, _ = _fixture("es18", "ref")
    ref[61:101] = 9.603 - 0.19 * 9.308

    proc, payload = _run_fixture(tmp_path, "es18", ref=ref)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    assert payload["midWorstMargin"] >= 0
    assert payload["settleWorstMargin"] < 0
    assert "(settle cap): verdict hinges on the band edge" in proc.stdout


@needs_python_imaging
@pytest.mark.parametrize(
    ("start", "end"), [(150, 161), (150, 153), (80, 91), (70, 77), (66, 81), (70, 81)]
)
def test_latka81_es18_impl_repaints_are_declined(tmp_path: Path, start: int, end: int) -> None:
    impl, _ = _fixture("es18", "impl")
    impl[start : end + 1] -= 0.4 * 9.01

    proc, payload = _run_fixture(tmp_path, "es18", impl=impl)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    assert _sides(payload)["impl"]["lateChangeEnd"] == end + 1
    assert max(payload["midDeltas"]) > payload["midTolerance"]


@needs_python_imaging
@pytest.mark.parametrize(
    ("held_to", "status"),
    [(76, "provisional"), (77, "declined"), (81, "declined"), (82, "declined"), (86, "declined")],
)
def test_latka81_es22_ref_dip_keeps_the_latka79_cliff(
    tmp_path: Path, held_to: int, status: str
) -> None:
    # The late window (0.80 passage f-059 + 18) is unchanged, so the cliff
    # between f-076 and f-077 is too.
    ref, _ = _fixture("es22", "ref")
    ref[63 : held_to + 1] = ref[70]

    proc, payload = _run_fixture(tmp_path, "es22", ref=ref)

    assert payload["status"] == status, proc.stdout + proc.stderr
    expected_end = None if status == "provisional" else held_to + 1
    assert _sides(payload)["ref"]["lateChangeEnd"] == expected_end


@needs_python_imaging
def test_latka81_es22_ref_dip_one_sample_later_still_declines(tmp_path: Path) -> None:
    # latka 79 pinned cost, unchanged by latka 81.
    ref, _ = _fixture("es22", "ref")
    shifted = ref.copy()
    shifted[63:69] = ref[75:81]
    shifted[69:81] = ref[63:75]

    proc, payload = _run_fixture(tmp_path, "es22", ref=shifted)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    assert _sides(payload)["ref"]["lateChangeEnd"] == 81


def test_latka81_constants() -> None:
    script = VIDEO_COMPARE.read_text(encoding="utf-8")
    assert '\nVIDEO_COMPARE_TARGET_NOISE_ARC_MID_LEVEL="0.65"\n' in script
    assert '\nVIDEO_COMPARE_TARGET_NOISE_ARC_MID_SPREAD="0.05"\n' in script
    assert '\nVIDEO_COMPARE_TARGET_NOISE_ARC_MID_BOX_ROWS="7"\n' in script
    assert '\nVIDEO_COMPARE_TARGET_NOISE_ARC_ONSET_LEVEL="0.25"\n' in script
    start = script.index("# Modified by IMSsensory (fork): latka 81 - the verdict rests")
    comment = script[start : script.index("target_noise_arc_verdict() {", start)]
    assert "26/14/14" in comment
    assert "2 * max_delta = 36" in comment


# Modified by IMSsensory (fork): latka 84 (IMSsensory) tests - settle cap
# floor(5 * max_delta / 3) = 30 and pins against the rejected mild late dip
# rule (a run starting at passage + 9 .. window start, peak <= 0.37, ignored).
def _latka84_step(curve: np.ndarray, first: int) -> float:
    tail_start = first + (FRAMES - first) // 2
    return float(np.median(curve[tail_start:]) - np.median(curve[1:first]))


@needs_python_imaging
def test_latka84_es29_recording_is_provisional_with_margin(tmp_path: Path) -> None:
    # es29 replayed es26's ref video and es27's impl video bit for bit; the
    # run kept its own change points (ref 39/151, impl 39/297).
    ref, _ = _fixture("es26", "ref")
    impl, _ = _fixture("es27", "impl")

    proc, payload = _run(tmp_path, ref, impl, (39, 151), (39, 297), writer=_write_exact_frames)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert payload["status"] == "provisional"
    assert payload["finishDeltas"] == [0, 0, 0]
    assert payload["settleTolerance"] == 30
    assert payload["verdictWorstMargin"] >= 4


@needs_python_imaging
def test_latka84_es27_keeps_settle_margin_four(tmp_path: Path) -> None:
    proc, payload = _run_fixture(tmp_path, "es27")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert payload["status"] == "provisional"
    assert payload["finishDeltas"] == [26, 14, 14]
    assert payload["settleTolerance"] == 30
    assert payload["settleWorstMargin"] == 4


@needs_python_imaging
@pytest.mark.parametrize(
    ("rows", "status", "deltas"),
    [
        (28, "provisional", [30, 2, 10]),
        (29, "declined", [31, 2, 10]),
        (30, "declined", [32, 2, 10]),
        (34, "declined", [36, 2, 10]),
    ],
)
def test_latka84_es18_ref_held_below_settled_declines_from_29_rows(
    tmp_path: Path, rows: int, status: str, deltas: list[int]
) -> None:
    # Cap 36 passed this hold up to 34 rows; the mid passage never sees it.
    ref, _ = _fixture("es18", "ref")
    ref[61 : 61 + rows] = 9.603 - 0.19 * 9.308

    proc, payload = _run_fixture(tmp_path, "es18", ref=ref)

    assert payload["status"] == status, proc.stdout + proc.stderr
    assert payload["finishDeltas"] == deltas
    assert payload["midWorstMargin"] >= 0
    assert payload["settleWorstMargin"] == 30 - deltas[0]


@needs_python_imaging
@pytest.mark.parametrize(
    ("recording", "passage", "fraction"),
    [("es18", 59, 0.30), ("es18", 59, 0.35), ("es17", 61, 0.30)],
)
def test_latka84_mild_repaint_from_passage_plus_10_is_declined(
    tmp_path: Path, recording: str, passage: int, fraction: float
) -> None:
    # A 12-row repaint where the es22 +6 dip sits (passage + 10). It peaks
    # at or below 0.37 of step, so the rejected rule read it provisional.
    impl, marks = _fixture(recording, "impl")
    start = passage + 10
    impl[start : start + 12] -= fraction * _latka84_step(impl, marks[0])

    proc, payload = _run_fixture(tmp_path, recording, impl=impl)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert payload["status"] == "declined"
    impl_side = _sides(payload)["impl"]
    assert impl_side["passageFrame"] == passage
    assert impl_side["lateChangeEnd"] == start + 12
    assert 0.25 < impl_side["lateWindowPeakOfStep"] <= 0.37


def test_latka84_cap_and_rejected_rule_are_documented() -> None:
    script = VIDEO_COMPARE.read_text(encoding="utf-8")
    start = script.index("# Modified by IMSsensory (fork): latka 84")
    comment = script[start : script.index("target_noise_arc_verdict() {", start)]
    assert "floor(5 * max_delta / 3) = 30" in comment
    assert "mild\n# late dip" in comment
    assert "The latka 79 cost stays." in comment
    assert "\nsettle_tolerance = (5 * max_delta) // 3\n" in script
