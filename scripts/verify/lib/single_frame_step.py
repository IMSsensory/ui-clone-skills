#!/usr/bin/env python3
# Modified by IMSsensory (fork): latka 92 (IMSsensory) - single-frame step exception
# for the arc verdict of a selector action with a target ROI.
"""Single-frame step exception for the strict arc verdict (latka 92).

The author's arc_timing_verdict (lib/frame-align.sh) hard-fails a side whose
strict arc is 0 against a side with a real arc ("one side has no detected
motion (missing transition)"), and latka 65 keeps that side out of the
noise-level arc. A side whose strict arc is 0 because the change detector saw
ONE change point did see motion: a discrete state change (es45
`.utility-nav ... li a`, text-decoration-line none -> underline) lands in one
recorded frame on both sides, and the second change point of the other side
is the VP8 encoder re-quantizing the settled frame (ref f-073: 127 px, max 18
of 255; impl f-081: 63 px, under the 89 px threshold).

The exception is evaluated on the target-local delta amplitude latka 88
measures (per row: mean over the ROI, padding removed, of the max channel),
separately for ref and impl:

1. trigger: both sides have >= 1 change point and exactly one side has strict
   arc 0 from exactly ONE change point (0 points never qualifies);
2. settled step S = |median(later half from the onset) - median(before the
   onset)| >= MIN_STEP of 255 on both sides and min(S) / max(S) >= RATIO;
3. at the first change point fc of EACH side: the amplitude at fc-1 is within
   BAND * S of the pre-onset level and the amplitude at fc within BAND * S of
   the settled level (at least 1 - 2 * BAND of the step in one frame);
4. from fc to the last row the centered ROWS-row median of the amplitude stays
   within BAND * S of the settled level on each side.

Accepted: both arcs are read as 0 for the arc verdict only (the author's 0/0
branch: no arc verdict); SSIM, the vacuous-capture guards and everything else
are unchanged. A receipt is written whenever the trigger holds, also on a
decline.

Exit codes: 0 accepted, 1 declined (receipt written), 3 trigger not met (no
receipt), 2 bad input.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

RULE = "latka92-single-frame-step"


def amplitude(directory: str, padding: int) -> np.ndarray:
    values = []
    for index, path in enumerate(sorted(Path(directory).glob("f-*.png")), start=1):
        if path.name != "f-%06d.png" % index:
            raise ValueError("frames not contiguous from f-000001: " + path.name)
        pixels = np.asarray(Image.open(path).convert("RGB"), dtype=np.float64)
        if padding > 0 and pixels.shape[0] > 2 * padding and pixels.shape[1] > 2 * padding:
            pixels = pixels[padding:-padding, padding:-padding]
        values.append(float(pixels.max(axis=2).mean()))
    return np.asarray(values, dtype=np.float64)


def centered_median(series: np.ndarray, rows: int) -> np.ndarray:
    half = rows // 2
    return np.asarray(
        [float(np.median(series[max(0, i - half): i + half + 1])) for i in range(len(series))]
    )


def side(series: np.ndarray, onset: int, first: int, last: int, band: float, rows: int) -> dict:
    result = {
        "onsetFrame": onset,
        "firstChange": first,
        "lastChange": last,
        "strictArc": last - first,
        "rows": int(len(series)),
    }
    if onset < 2 or len(series) - (onset - 1) < 2:
        result["error"] = "no pre-onset rows or fewer than 2 rows from the onset"
        return result
    if first < 2 or first > len(series):
        result["error"] = "first change outside the amplitude series"
        return result
    pre = float(np.median(series[: onset - 1]))
    post = series[onset - 1:]
    settled = float(np.median(post[len(post) // 2:]))
    step = abs(settled - pre)
    before = float(series[first - 2])
    at = float(series[first - 1])
    filtered = centered_median(series, rows)
    tail = np.abs(filtered[first - 1:] - settled)
    result.update({
        "preLevel": pre,
        "settledLevel": settled,
        "step": step,
        "levelBeforeFirstChange": before,
        "levelAtFirstChange": at,
    })
    if step > 0:
        limit = band * step
        exits = np.nonzero(tail > limit)[0]
        result.update({
            "beforeDeviationOfStep": abs(before - pre) / step,
            "atDeviationOfStep": abs(at - settled) / step,
            "bandMaxDeviationOfStep": float(np.max(tail)) / step,
            "bandFirstExitFrame": int(first + exits[0]) if len(exits) else None,
            "jumpCondition": abs(before - pre) <= limit and abs(at - settled) <= limit,
            "bandCondition": bool(len(exits) == 0),
        })
    else:
        result.update({"jumpCondition": False, "bandCondition": False})
    return result


def main(argv: list[str]) -> int:
    try:
        (ref_dir, ref_onset, ref_first, ref_last, impl_dir, impl_onset, impl_first, impl_last,
         zero_points, padding, min_step, ratio_floor, band, rows, out_json) = argv
        ref_onset, ref_first, ref_last = int(ref_onset), int(ref_first), int(ref_last)
        impl_onset, impl_first, impl_last = int(impl_onset), int(impl_first), int(impl_last)
        padding, rows = int(padding), int(rows)
        min_step, ratio_floor, band = float(min_step), float(ratio_floor), float(band)
    except ValueError:
        print("  single-frame step (latka 92): bad arguments; strict arc verdict kept")
        return 2
    if rows < 1 or rows % 2 == 0 or min_step <= 0 or not 0 < band < 0.5 or not 0 < ratio_floor <= 1:
        print("  single-frame step (latka 92): bad constants; strict arc verdict kept")
        return 2

    ref_arc = ref_last - ref_first
    impl_arc = impl_last - impl_first
    if ref_arc == 0 and impl_arc > 0:
        zero_side, zero_first = "ref", ref_first
    elif impl_arc == 0 and ref_arc > 0:
        zero_side, zero_first = "impl", impl_first
    else:
        return 3
    # Condition 1: the arc-0 side has exactly ONE change point. first == last == 1
    # is the author's "no change point" encoding, and a count other than 1 (zero,
    # several with late points pruned by the cluster gap, not counted) does not
    # qualify.
    if zero_first < 2 or zero_points != "1":
        shown = "0" if zero_first < 2 else zero_points
        print("  single-frame step (latka 92): not applicable (%s strict arc 0 from %s change point(s); "
              "exactly one is required)" % (zero_side, shown))
        return 3

    receipt = {
        "schemaVersion": 1,
        "rule": RULE,
        "trigger": {
            "zeroArcSide": zero_side,
            "zeroArcSideChangePoints": 1,
            "otherSideStrictArc": impl_arc if zero_side == "ref" else ref_arc,
        },
        "constants": {"minStep": min_step, "stepRatio": ratio_floor, "band": band,
                      "filterRows": rows, "padding": padding},
    }
    reasons = []
    try:
        ref = side(amplitude(ref_dir, padding), ref_onset, ref_first, ref_last, band, rows)
        impl = side(amplitude(impl_dir, padding), impl_onset, impl_first, impl_last, band, rows)
    except (OSError, ValueError) as error:
        ref = impl = None
        reasons.append("amplitude not measured: %s" % error)
    if ref is not None:
        receipt["ref"] = ref
        receipt["impl"] = impl
        for name, data in (("ref", ref), ("impl", impl)):
            if "error" in data:
                reasons.append("%s: %s" % (name, data["error"]))
    if not reasons:
        steps = (ref["step"], impl["step"])
        ratio = min(steps) / max(steps) if max(steps) > 0 else 0.0
        receipt["stepRatio"] = ratio
        conditions = {
            "stepFloor": bool(min(steps) >= min_step),
            "stepRatio": bool(ratio >= ratio_floor),
            "jumpRef": bool(ref["jumpCondition"]),
            "jumpImpl": bool(impl["jumpCondition"]),
            "bandRef": bool(ref["bandCondition"]),
            "bandImpl": bool(impl["bandCondition"]),
        }
        receipt["conditions"] = conditions
        if not conditions["stepFloor"]:
            reasons.append("step ref %.3f / impl %.3f of 255 under %.1f" % (steps[0], steps[1], min_step))
        if not conditions["stepRatio"]:
            reasons.append("step ratio %.3f < %.2f" % (ratio, ratio_floor))
        for name, data in (("ref", ref), ("impl", impl)):
            if not data["jumpCondition"]:
                reasons.append("%s f-%06d not a one-frame jump (before %.2f / at %.2f of step from pre / settled, max %.2f)"
                               % (name, data["firstChange"], data.get("beforeDeviationOfStep", float("nan")),
                                  data.get("atDeviationOfStep", float("nan")), band))
            if not data["bandCondition"]:
                reasons.append("%s leaves the settled band (max %.2f of step, first at f-%06d)"
                               % (name, data.get("bandMaxDeviationOfStep", float("nan")),
                                  data.get("bandFirstExitFrame") or 0))
    accepted = not reasons
    receipt["decision"] = "accepted" if accepted else "declined"
    receipt["reasons"] = reasons
    receipt["arcVerdictInput"] = (
        {"ref": 0, "impl": 0} if accepted else {"ref": ref_arc, "impl": impl_arc}
    )
    Path(out_json).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    if accepted:
        print("  ✓ single-frame step (latka 92): strict arc ref %d / impl %d frames is one discrete step on both "
              "sides (step ref %.3f / impl %.3f of 255, ratio %.3f); arc verdict runs as 0/0 (author: no arc "
              "verdict), SSIM and guards unchanged; see target-single-frame-step.json"
              % (ref_arc, impl_arc, ref["step"], impl["step"], receipt["stepRatio"]))
        return 0
    print("  single-frame step (latka 92): declined (%s); strict arc verdict kept; see target-single-frame-step.json"
          % "; ".join(reasons))
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
