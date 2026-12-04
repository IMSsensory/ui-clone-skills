#!/usr/bin/env python3
# Modified by IMSsensory (fork): latka 95 (IMSsensory) - thin hover change proof helper.
"""Image proof for a hover whose only visible change is too thin for change points (latka 95).

Live probe of latka 93: `.button--text` (hover shows a `::before` underline,
`opacity 0 -> 1`, 0.2 s). The ROI frames are 224 x 42 px (padding 12). In the
reference the line is 199 x 1 px at y=32: 199 of 9408 pixels change by at
least 64 of 255 (mean 163). The timing frames drop the 12 px padding
(y=12..29), so 300 of 300 reference timing frames were black, the reference
had 0 change points and the run ended UNMEASURABLE, although the latka 91
index scan reached the recorded match with full pointer proof and saw the
style change. Decision (Codex consultation, way C, shared with the operator):

* only for hover:*, a reference with 0 change points (first = last = 1) and a
  latka 91 scan whose reference summary re-derives to "changes the recorded
  match without visible target-local motion" with a reached (full pointer
  proof) and changed probe on that index;
* on the FULL ROI frames each side compares the per-pixel median of the 5
  frames before its action onset with the median of its last 5 frames; delta
  = max RGB channel difference; material mask >= 11 of 255; a proof component
  is an 8-connected material component of >= 8 px spanning >= 8 px whose core
  (pixels >= 64 of 255) has >= 8 px;
* no reference proof component -> UNMEASURABLE (never PASS); no impl
  component, or one that does not match (core centre within 2 px per axis,
  width ratio 0.90-1.10, height and area ratio 0.80-1.25, component delta
  energy ratio 0.75-1.33) -> FAIL;
* timing from the energy of each side's own component: onset = first frame
  from the action onset with >= 10 % of the final energy, settle = first frame
  of 5 consecutive frames >= 95 %; reference without onset or settle ->
  UNMEASURABLE, impl without them or with an arc (settle - onset) differing by
  more than VIDEO_COMPARE_ARC_DELTA frames -> FAIL;
* a pass is not a verdict: the comparator takes onset/settle as first/last
  change and runs its usual arc verdict and SSIM on the full delta frames.

Commands:
  gate <target-hover-index-scan.json> <recorded index>
                                exit 0 when the scan allows the proof
  prove <ref-frames> <ref-onset> <impl-frames> <impl-onset> <arc-delta>
        <recorded index> <out.json>
                                prints 'pass <ref-onset> <ref-settle>
                                <impl-onset> <impl-settle>' | 'fail <reason>' |
                                'unmeasurable <reason>' and writes the receipt
  validate <target-thin-change-proof.json>
                                exit 0 for a receipt whose stored measures
                                re-derive its status
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hover_index_scan  # noqa: E402

RECEIPT = "target-thin-change-proof.json"
WINDOW = 5
MATERIAL = 11
CORE = 64
MIN_PIXELS = 8
MIN_SPAN = 8
CENTER_TOLERANCE = 2.0
WIDTH_RATIO = (0.90, 1.10)
SHAPE_RATIO = (0.80, 1.25)
ENERGY_RATIO = (0.75, 1.33)
ONSET_LEVEL = 0.10
SETTLE_LEVEL = 0.95
SETTLE_RUN = 5
RECORDED_REASON = "reference hover changes the recorded match without visible target-local motion"


def gate(scan_path: str, recorded_raw: str) -> bool:
    if not recorded_raw.strip().isdigit():
        return False
    recorded = int(recorded_raw)
    scan = hover_index_scan._load(scan_path)
    if not isinstance(scan, dict) or scan.get("trigger") != "author-rule":
        return False
    if scan.get("recordedMatchIndex") != recorded:
        return False
    ref = scan.get("reference")
    kind, index, reason = hover_index_scan._ref_decision(ref, recorded)
    if (kind, index, reason) != ("unmeasurable", recorded, RECORDED_REASON):
        return False
    probes = [p for p in (ref.get("probes") or []) if isinstance(p, dict) and p.get("index") == recorded]
    return (
        len(probes) == 1
        and probes[0].get("reached") is True
        and probes[0].get("changed") is True
        and bool(probes[0].get("changedKeys"))
    )


def _frames(directory: str) -> list[Path]:
    frames = sorted(Path(directory).glob("f-*.png"))
    for number, path in enumerate(frames, start=1):
        if path.name != "f-%06d.png" % number:
            raise ValueError("frame sequence is not contiguous")
    return frames


def _rgb(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGB"), dtype=np.int16)


def _median(paths: list[Path]) -> np.ndarray:
    return np.median(np.stack([_rgb(p) for p in paths]), axis=0)


def _delta(frame: np.ndarray, base: np.ndarray) -> np.ndarray:
    return np.abs(frame.astype(np.float64) - base).max(axis=2)


def _components(mask: np.ndarray) -> list[list[tuple[int, int]]]:
    height, width = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    out = []
    for y0, x0 in zip(*np.nonzero(mask)):
        if seen[y0, x0]:
            continue
        seen[y0, x0] = True
        stack, pixels = [(int(y0), int(x0))], []
        while stack:
            y, x = stack.pop()
            pixels.append((y, x))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < height and 0 <= nx < width and mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        out.append(pixels)
    return out


def _bbox(pixels: list[tuple[int, int]]) -> dict:
    ys = [p[0] for p in pixels]
    xs = [p[1] for p in pixels]
    return {"x0": min(xs), "x1": max(xs), "y0": min(ys), "y1": max(ys),
            "width": max(xs) - min(xs) + 1, "height": max(ys) - min(ys) + 1}


def _candidates(delta: np.ndarray) -> list[dict]:
    out = []
    for pixels in _components(delta >= MATERIAL):
        box = _bbox(pixels)
        core = [p for p in pixels if delta[p] >= CORE]
        item = {
            "pixels": len(pixels),
            "span": max(box["width"], box["height"]),
            "bbox": box,
            "energy": float(sum(delta[p] for p in pixels)),
            "corePixels": len(core),
        }
        if core:
            cbox = _bbox(core)
            item["core"] = {
                "bbox": cbox,
                "width": cbox["width"],
                "height": cbox["height"],
                "area": len(core),
                "centerX": float(np.mean([p[1] for p in core])),
                "centerY": float(np.mean([p[0] for p in core])),
            }
        item["proof"] = (
            item["pixels"] >= MIN_PIXELS and item["span"] >= MIN_SPAN and item["corePixels"] >= MIN_PIXELS
        )
        item["_pixels"] = pixels
        out.append(item)
    out.sort(key=lambda c: c["energy"], reverse=True)
    return out


def _timing(frames: list[Path], start: int, base: np.ndarray, pixels: list[tuple[int, int]],
            final_energy: float) -> dict:
    ys = np.asarray([p[0] for p in pixels])
    xs = np.asarray([p[1] for p in pixels])
    series = []
    for path in frames[start - 1:]:
        series.append(float(_delta(_rgb(path), base)[ys, xs].sum()))
    onset = settle = None
    for offset, value in enumerate(series):
        if value >= ONSET_LEVEL * final_energy:
            onset = start + offset
            break
    if onset is not None:
        for offset in range(onset - start, len(series) - SETTLE_RUN + 1):
            if all(v >= SETTLE_LEVEL * final_energy for v in series[offset:offset + SETTLE_RUN]):
                settle = start + offset
                break
    return {"onset": onset, "settle": settle, "arc": None if onset is None or settle is None else settle - onset,
            "series": [round(v, 1) for v in series]}


def measure(directory: str, start: int) -> dict:
    frames = _frames(directory)
    if start < WINDOW + 1 or len(frames) - start + 1 < WINDOW + SETTLE_RUN:
        raise ValueError("not enough frames around the action onset")
    base = _median(frames[start - 1 - WINDOW:start - 1])
    final = _median(frames[-WINDOW:])
    delta = np.abs(final - base).max(axis=2)
    candidates = _candidates(delta)
    proofs = [c for c in candidates if c["proof"]]
    return {
        "frames": len(frames),
        "actionOnsetFrame": start,
        "baseFrames": [start - WINDOW, start - 1],
        "finalFrames": [len(frames) - WINDOW + 1, len(frames)],
        "materialPixels": int((delta >= MATERIAL).sum()),
        "corePixels": int((delta >= CORE).sum()),
        "roiPixels": int(delta.size),
        "candidates": candidates,
        "proofs": proofs,
        "_frames": frames,
        "_base": base,
    }


def _ratio(a: float, b: float) -> float:
    return float("inf") if b == 0 else a / b


def match(ref: dict, impl: dict) -> tuple[bool, dict]:
    rc, ic = ref["core"], impl["core"]
    values = {
        "centerDeltaX": abs(ic["centerX"] - rc["centerX"]),
        "centerDeltaY": abs(ic["centerY"] - rc["centerY"]),
        "widthRatio": _ratio(ic["width"], rc["width"]),
        "heightRatio": _ratio(ic["height"], rc["height"]),
        "areaRatio": _ratio(ic["area"], rc["area"]),
        "energyRatio": _ratio(impl["energy"], ref["energy"]),
    }
    checks = {
        "centerDeltaX": values["centerDeltaX"] <= CENTER_TOLERANCE,
        "centerDeltaY": values["centerDeltaY"] <= CENTER_TOLERANCE,
        "widthRatio": WIDTH_RATIO[0] <= values["widthRatio"] <= WIDTH_RATIO[1],
        "heightRatio": SHAPE_RATIO[0] <= values["heightRatio"] <= SHAPE_RATIO[1],
        "areaRatio": SHAPE_RATIO[0] <= values["areaRatio"] <= SHAPE_RATIO[1],
        "energyRatio": ENERGY_RATIO[0] <= values["energyRatio"] <= ENERGY_RATIO[1],
    }
    return all(checks.values()), {"values": values, "checks": checks}


def _public(item: dict | None) -> dict | None:
    if item is None:
        return None
    return {k: v for k, v in item.items() if not k.startswith("_")}


def _side_public(side: dict | None) -> dict | None:
    if side is None:
        return None
    out = {k: v for k, v in side.items() if not k.startswith("_") and k not in ("candidates", "proofs")}
    out["candidates"] = [_public(c) for c in side["candidates"][:8]]
    out["candidateCount"] = len(side["candidates"])
    out["proofCount"] = len(side["proofs"])
    return out


def decide(ref_dir: str, ref_start: int, impl_dir: str, impl_start: int, arc_delta: int) -> dict:
    result: dict[str, Any] = {"status": "unmeasurable", "reason": "", "reference": None, "implementation": None}
    try:
        ref = measure(ref_dir, ref_start)
    except (OSError, ValueError):
        result["reason"] = "reference frames are not measurable"
        return result
    result["reference"] = ref
    if not ref["proofs"]:
        result["reason"] = "reference shows no proof component on the full ROI"
        return result
    ref_component = ref["proofs"][0]
    ref_timing = _timing(ref["_frames"], ref_start, ref["_base"], ref_component["_pixels"], ref_component["energy"])
    ref["component"], ref["timing"] = ref_component, ref_timing
    if ref_timing["onset"] is None or ref_timing["settle"] is None:
        result["reason"] = "reference component has no onset or settle after the action onset"
        return result
    try:
        impl = measure(impl_dir, impl_start)
    except (OSError, ValueError):
        result["reason"] = "implementation frames are not measurable"
        return result
    result["implementation"] = impl
    if not impl["proofs"]:
        result.update(status="fail", reason="implementation shows no proof component on the full ROI")
        return result
    rc = ref_component["core"]
    impl_component = min(
        impl["proofs"],
        key=lambda c: (abs(c["core"]["centerX"] - rc["centerX"]) + abs(c["core"]["centerY"] - rc["centerY"])),
    )
    ok, comparison = match(ref_component, impl_component)
    impl["component"] = impl_component
    result["geometry"] = comparison
    if not ok:
        failed = [k for k, v in comparison["checks"].items() if not v]
        result.update(status="fail", reason="implementation component does not match the reference: " + ", ".join(failed))
        return result
    impl_timing = _timing(impl["_frames"], impl_start, impl["_base"], impl_component["_pixels"], impl_component["energy"])
    impl["timing"] = impl_timing
    if impl_timing["onset"] is None or impl_timing["settle"] is None:
        result.update(status="fail", reason="implementation component has no onset or settle after the action onset")
        return result
    difference = abs(impl_timing["arc"] - ref_timing["arc"])
    result["arcDelta"] = {"reference": ref_timing["arc"], "implementation": impl_timing["arc"],
                          "difference": difference, "maximum": arc_delta}
    if difference > arc_delta:
        result.update(status="fail", reason="component arcs differ by %d frames (>%d)" % (difference, arc_delta))
        return result
    result.update(status="pass", reason="thin change proven on both sides; arc verdict and SSIM follow")
    return result


def prove(ref_dir: str, ref_start: str, impl_dir: str, impl_start: str, arc_delta: str,
          recorded: str, out_json: str) -> str:
    result = decide(ref_dir, int(ref_start), impl_dir, int(impl_start), int(arc_delta))
    payload = {
        "schemaVersion": 1,
        "patch": "latka 95 (IMSsensory)",
        "rule": "thin-change-proof",
        "recordedMatchIndex": int(recorded) if recorded.strip().isdigit() else None,
        "thresholds": {
            "window": WINDOW, "material": MATERIAL, "core": CORE, "minPixels": MIN_PIXELS,
            "minSpan": MIN_SPAN, "centerTolerance": CENTER_TOLERANCE, "widthRatio": list(WIDTH_RATIO),
            "shapeRatio": list(SHAPE_RATIO), "energyRatio": list(ENERGY_RATIO), "onsetLevel": ONSET_LEVEL,
            "settleLevel": SETTLE_LEVEL, "settleRun": SETTLE_RUN, "arcDelta": int(arc_delta),
        },
        "status": result["status"],
        "countsAs": "not a verdict; arc verdict and SSIM follow" if result["status"] == "pass" else result["status"],
        "reason": result["reason"],
        "geometry": result.get("geometry"),
        "arcDelta": result.get("arcDelta"),
        "reference": _side_public(result["reference"]),
        "implementation": _side_public(result["implementation"]),
    }
    Path(out_json).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if result["status"] == "pass":
        r, i = result["reference"]["timing"], result["implementation"]["timing"]
        return "pass %d %d %d %d" % (r["onset"], r["settle"], i["onset"], i["settle"])
    return "%s %s" % (result["status"], result["reason"])


def validate(path: str) -> bool:
    data = hover_index_scan._load(path)
    if not isinstance(data, dict) or data.get("rule") != "thin-change-proof":
        return False
    status = data.get("status")
    ref, impl = data.get("reference"), data.get("implementation")
    if status == "unmeasurable":
        return True
    if not isinstance(ref, dict) or not isinstance(ref.get("component"), dict) or not ref["component"].get("proof"):
        return False
    if status == "fail":
        return True
    if status != "pass" or not isinstance(impl, dict) or not isinstance(impl.get("component"), dict) \
            or not impl["component"].get("proof"):
        return False
    ok, again = match(ref["component"], impl["component"])
    arc = data.get("arcDelta") or {}
    return (
        ok
        and again["checks"] == (data.get("geometry") or {}).get("checks")
        and isinstance(arc.get("difference"), int)
        and arc["difference"] == abs(impl["timing"]["arc"] - ref["timing"]["arc"])
        and arc["difference"] <= data["thresholds"]["arcDelta"]
    )


# >>> latka 95c (IMSsensory)
# Modified by IMSsensory (fork): latka 95c (IMSsensory) - the thin change proof
# also bounds WHERE each side's onset and settle sit, not only the arc length.
# Codex round 21 (TC1): an implementation whose line appears 20 frames later
# than the reference, with the same ramp, passed (arc 8 against 8, difference
# 0), and the comparator's first-change alignment then removed the delay
# (first-change offset delta is informational there, a load lead-in). Here
# both sides are anchored at their own action timing floor (the action onset
# frame each side's timing search starts from), so a lead-in does not count,
# but a hover reaction that starts or settles later than the reference does.
# Consultation contract (latka 95, way C, point 4): the time difference
# ref/impl is at most VIDEO_COMPARE_ARC_DELTA frames. Rule: |impl onset -
# impl floor - (ref onset - ref floor)| <= arc delta, and the same for settle;
# more -> FAIL (never pass). The receipt gains positionDelta and validate()
# re-derives it, so a pass receipt with a shifted onset or settle is rejected.
_latka95_decide = decide
_latka95_prove = prove
_latka95_validate = validate


def _latka95c_position(ref_timing: dict, ref_start: int, impl_timing: dict, impl_start: int,
                       maximum: int) -> dict:
    ref_onset = ref_timing["onset"] - ref_start
    ref_settle = ref_timing["settle"] - ref_start
    impl_onset = impl_timing["onset"] - impl_start
    impl_settle = impl_timing["settle"] - impl_start
    return {
        "anchor": "action timing floor of each side",
        "reference": {"onset": ref_onset, "settle": ref_settle},
        "implementation": {"onset": impl_onset, "settle": impl_settle},
        "onsetDifference": abs(impl_onset - ref_onset),
        "settleDifference": abs(impl_settle - ref_settle),
        "maximum": int(maximum),
    }


def decide(ref_dir: str, ref_start: int, impl_dir: str, impl_start: int, arc_delta: int) -> dict:
    result = _latka95_decide(ref_dir, ref_start, impl_dir, impl_start, arc_delta)
    if result["status"] != "pass":
        return result
    position = _latka95c_position(result["reference"]["timing"], ref_start,
                                  result["implementation"]["timing"], impl_start, arc_delta)
    result["positionDelta"] = position
    if position["onsetDifference"] > arc_delta:
        result.update(status="fail", reason="component onsets differ by %d frames from the action onset (>%d)"
                      % (position["onsetDifference"], arc_delta))
    elif position["settleDifference"] > arc_delta:
        result.update(status="fail", reason="component settles differ by %d frames from the action onset (>%d)"
                      % (position["settleDifference"], arc_delta))
    return result


def _latka95c_receipt_position(data: dict) -> dict | None:
    ref, impl = data.get("reference"), data.get("implementation")
    try:
        return _latka95c_position(ref["timing"], int(ref["actionOnsetFrame"]), impl["timing"],
                                  int(impl["actionOnsetFrame"]), int(data["thresholds"]["arcDelta"]))
    except (KeyError, TypeError, ValueError):
        return None


def prove(ref_dir: str, ref_start: str, impl_dir: str, impl_start: str, arc_delta: str,
          recorded: str, out_json: str) -> str:
    line = _latka95_prove(ref_dir, ref_start, impl_dir, impl_start, arc_delta, recorded, out_json)
    path = Path(out_json)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["positionDelta"] = _latka95c_receipt_position(data)
    data["patch95c"] = "latka 95c (IMSsensory)"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return line


def validate(path: str) -> bool:
    if not _latka95_validate(path):
        return False
    data = hover_index_scan._load(path)
    if data.get("status") != "pass":
        return True
    position = _latka95c_receipt_position(data)
    return (
        position is not None
        and data.get("positionDelta") == position
        and position["onsetDifference"] <= position["maximum"]
        and position["settleDifference"] <= position["maximum"]
    )


# <<< latka 95c
def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    command, args = argv[0], argv[1:]
    if command == "gate" and len(args) == 2:
        return 0 if gate(*args) else 1
    if command == "prove" and len(args) == 7:
        print(prove(*args))
        return 0
    if command == "validate" and len(args) == 1:
        return 0 if validate(args[0]) else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
