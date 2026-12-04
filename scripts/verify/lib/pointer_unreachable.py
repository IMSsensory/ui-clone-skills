#!/usr/bin/env python3
# Modified by IMSsensory (fork): latka 94 (IMSsensory) - pointer-unreachable helper.
"""Document-geometry proof that no pointer can reach a hover target (latka 94).

es46: `.header__skip` (synth-hover-css) has 1 rendered match on each side, a
1x1 px absolute link at (-1000, -1000) of the document. A `:hover, :focus,
:active` rule moves it to (0, 0), so only keyboard focus ever changes it; the
comparator ended twice with "selector has no visible in-viewport match" and
the gate stayed UNMEASURABLE. Decision (Codex consultation B, fail-closed):

* after the comparator's own selection failed, both pages are measured: every
  match passing the `rendered` predicate, its getBoundingClientRect() plus the
  scroll offset (document AABB), and D = [0, W] x [0, H] with
  W = max(documentElement.scrollWidth, body.scrollWidth, clientWidth), H alike;
* a rect is proven outside D only when right <= -1, bottom <= -1,
  left >= W + 1 or top >= H + 1 (1 CSS px guard band); a rect that overlaps
  D by at least 1 px (right >= 1, bottom >= 1, left <= W - 1, top <= H - 1)
  is "in D"; anything else sits in the band and proves nothing;
* every sample must be settled, the requested scroll position reached within
  1 px, W/H and every document AABB stable within 1 px, the match list the
  same; fixed/sticky (self or ancestor) and a running animation or transition
  that moves geometry, or a scroll-driven animation timeline, void the proof;
* both sides all outside D with the same rendered count, indexes and match
  count = `pointer-unreachable` (exit 5 in the comparator, neither PASS nor
  measured); one side all outside D while the other has a match in D, or both
  outside with a different rendered count = FAIL; anything else = no verdict.

Commands:
  reason <target-rect.raw.json>                 prints the capture reason
  classify <geometry.json>                      prints the side classification
  decide <ref.json> <impl.json> <failed-side ref|impl> <receipt>
                                                prints: pointer-unreachable |
                                                fail | unmeasurable <reason>
  validate <target-hover-pointer-unreachable.json>
                                                exit 0 for a complete receipt
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
CLASSIFICATION = "pointer-unreachable"
BAND = 1.0
STABLE = 1.0
EDGES = ("left", "top", "right", "bottom")


def _unwrap(value: Any) -> Any:
    depth = 0
    while isinstance(value, str) and depth < 4:
        try:
            value = json.loads(value)
        except ValueError:
            return None
        depth += 1
    return value


def _load(path: str) -> Any:
    try:
        return _unwrap(json.loads(Path(path).read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        return None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _index(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _spread(values: list[float]) -> float:
    return max(values) - min(values)


def _incomplete(reason: str) -> dict:
    return {"status": "incomplete", "reason": reason}


def classify(geometry: Any) -> dict:
    """Classify one side: all-unreachable, reachable or incomplete."""
    if not isinstance(geometry, dict):
        return _incomplete("geometry-missing")
    if geometry.get("schemaVersion") != SCHEMA_VERSION:
        return _incomplete("geometry-schema")
    if geometry.get("error"):
        return _incomplete("geometry-error")
    match_count = geometry.get("matchCount")
    indexes = geometry.get("renderedIndexes")
    if not _index(match_count) or match_count <= 0:
        return _incomplete("no-match")
    if not isinstance(indexes, list) or not indexes or not all(_index(i) for i in indexes):
        return _incomplete("no-rendered-match")
    if len(set(indexes)) != len(indexes) or max(indexes) >= match_count:
        return _incomplete("rendered-indexes-malformed")
    samples = geometry.get("samples")
    if not isinstance(samples, list) or len(samples) < 2:
        return _incomplete("too-few-samples")
    widths: list[float] = []
    heights: list[float] = []
    edges: dict[int, dict[str, list[float]]] = {i: {e: [] for e in EDGES} for i in indexes}
    for number, sample in enumerate(samples):
        if not isinstance(sample, dict):
            return _incomplete(f"sample-{number}-malformed")
        if sample.get("settled") is not True:
            return _incomplete(f"sample-{number}-scroll-not-settled")
        if sample.get("matchCount") != match_count:
            return _incomplete(f"sample-{number}-match-count-changed")
        w, h = _num(sample.get("W")), _num(sample.get("H"))
        if w is None or h is None or w <= 0 or h <= 0:
            return _incomplete(f"sample-{number}-document-size")
        widths.append(w)
        heights.append(h)
        for axis in ("X", "Y"):
            actual, target = _num(sample.get("scroll" + axis)), sample.get("target" + axis)
            if actual is None:
                return _incomplete(f"sample-{number}-scroll-position")
            if target is not None:
                target = _num(target)
                if target is None or abs(actual - target) > STABLE:
                    return _incomplete(f"sample-{number}-scroll-target-missed")
        rects = sample.get("rects")
        if not isinstance(rects, list) or [r.get("index") if isinstance(r, dict) else None
                                           for r in rects] != indexes:
            return _incomplete(f"sample-{number}-rendered-set-changed")
        for rect in rects:
            if rect.get("rendered") is not True:
                return _incomplete(f"sample-{number}-match-not-rendered")
            if rect.get("pinned") is not False:
                return _incomplete("fixed-or-sticky")
            if rect.get("animated") is not False:
                return _incomplete("animated-geometry")
            values = {e: _num(rect.get(e)) for e in EDGES}
            width, height = _num(rect.get("width")), _num(rect.get("height"))
            if any(v is None for v in values.values()) or width is None or height is None:
                return _incomplete(f"sample-{number}-non-finite-rect")
            if width <= 0 or height <= 0:
                return _incomplete(f"sample-{number}-zero-size-rect")
            for edge, value in values.items():
                edges[rect["index"]][edge].append(value)
    if _spread(widths) > STABLE or _spread(heights) > STABLE:
        return _incomplete("document-size-unstable")
    w_min, w_max, h_min, h_max = min(widths), max(widths), min(heights), max(heights)
    elements = []
    for index in indexes:
        e = edges[index]
        if any(_spread(e[edge]) > STABLE for edge in EDGES):
            return _incomplete("rect-unstable")
        outside = (max(e["right"]) <= -BAND or max(e["bottom"]) <= -BAND
                   or min(e["left"]) >= w_max + BAND or min(e["top"]) >= h_max + BAND)
        inside = (min(e["right"]) >= BAND and min(e["bottom"]) >= BAND
                  and max(e["left"]) <= w_min - BAND and max(e["top"]) <= h_min - BAND)
        elements.append({
            "index": index,
            "rect": {edge: e[edge][0] for edge in EDGES},
            "position": "outside" if outside else ("in-document" if inside else "band"),
        })
    base = {"renderedCount": len(indexes), "renderedIndexes": indexes, "matchCount": match_count,
            "document": {"width": w_max, "height": h_max}, "sampleCount": len(samples),
            "elements": elements}
    if any(el["position"] == "in-document" for el in elements):
        return dict(base, status="reachable")
    if all(el["position"] == "outside" for el in elements):
        return dict(base, status="all-unreachable")
    return dict(base, status="incomplete", reason="boundary-band")


def _verdict(ref: dict, impl: dict, failed: str) -> tuple[str, str]:
    rs, is_ = ref["status"], impl["status"]
    if "incomplete" in (rs, is_):
        side = "reference" if rs == "incomplete" else "implementation"
        data = ref if rs == "incomplete" else impl
        return "unmeasurable", f"{side}-{data.get('reason', 'incomplete')}"
    if failed == "ref" and rs != "all-unreachable":
        return "unmeasurable", "reference-has-a-match-in-the-document"
    if failed == "impl" and is_ != "all-unreachable":
        return "unmeasurable", "implementation-has-a-match-in-the-document"
    if rs == "all-unreachable" and is_ == "all-unreachable":
        if failed == "impl":
            return "unmeasurable", "reference-was-selected-but-measures-unreachable"
        if ref["renderedCount"] != impl["renderedCount"]:
            return "fail", "rendered-count-differs"
        if (ref["renderedIndexes"] != impl["renderedIndexes"]
                or ref["matchCount"] != impl["matchCount"]):
            return "unmeasurable", "match-identity-differs"
        return CLASSIFICATION, "both-sides-all-outside-the-document"
    return "fail", ("reference-unreachable-implementation-reachable" if rs == "all-unreachable"
                    else "implementation-unreachable-reference-reachable")


def decide(ref_p: str, impl_p: str, failed: str, receipt_p: str) -> str:
    ref_raw, impl_raw = _load(ref_p), _load(impl_p)
    ref, impl = classify(ref_raw), classify(impl_raw)
    kind, reason = _verdict(ref, impl, failed) if failed in ("ref", "impl") else ("unmeasurable", "failed-side")
    receipt = {
        "schemaVersion": SCHEMA_VERSION,
        "classification": CLASSIFICATION if kind == CLASSIFICATION else (
            "asymmetric" if kind == "fail" else "no-proof"),
        "reason": reason,
        "failedSide": failed,
        "bandPx": BAND,
        "stablePx": STABLE,
        "renderedCount": ref.get("renderedCount") if kind == CLASSIFICATION else None,
        "reference": dict(ref, raw=ref_raw),
        "implementation": dict(impl, raw=impl_raw),
    }
    Path(receipt_p).write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return kind if kind != "unmeasurable" else f"unmeasurable {reason}"


def validate(path: str) -> bool:
    """A receipt is valid only when both raw geometries re-classify as proven."""
    value = _load(path)
    if not isinstance(value, dict) or value.get("schemaVersion") != SCHEMA_VERSION:
        return False
    if value.get("classification") != CLASSIFICATION:
        return False
    sides = []
    for key in ("reference", "implementation"):
        data = value.get(key)
        if not isinstance(data, dict):
            return False
        again = classify(data.get("raw"))
        if again.get("status") != "all-unreachable":
            return False
        sides.append(again)
    ref, impl = sides
    count = value.get("renderedCount")
    return (_index(count) and count > 0 and ref["renderedCount"] == impl["renderedCount"] == count
            and ref["renderedIndexes"] == impl["renderedIndexes"]
            and ref["matchCount"] == impl["matchCount"])


def capture_reason(path: str) -> str:
    value = _load(path)
    if not isinstance(value, dict) or value.get("found") is not False:
        return ""
    reason = value.get("reason")
    return reason if isinstance(reason, str) else ""


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    command, args = argv[0], argv[1:]
    if command == "reason" and len(args) == 1:
        print(capture_reason(args[0]))
        return 0
    if command == "classify" and len(args) == 1:
        print(json.dumps(classify(_load(args[0]))))
        return 0
    if command == "decide" and len(args) == 4:
        print(decide(*args))
        return 0
    if command == "validate" and len(args) == 1:
        return 0 if validate(args[0]) else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
