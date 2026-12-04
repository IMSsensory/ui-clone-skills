#!/usr/bin/env python3
# Modified by IMSsensory (fork): latka 91 (IMSsensory) - hover index scan helper.
"""Per-match hover probe bookkeeping for video-transition-compare.sh (latka 91).

A selector hover target whose recorded match shows no reference change used to
end UNMEASURABLE at the author rule ("reference selector interaction produced
no visible target-local change"), although only match 0 of N had been probed.
The shell side probes every rendered match with the real pointer; this helper
judges each probe, summarises a side and decides what the run does next.

Commands:
  indexes <rendered.json>                       rendered match indexes, one per line
  probe <index> <reached 0|1> <rect> <rest> <receipt> <hover-state>
                                                one JSON line for probes.jsonl
  last-stop <probes.jsonl>                      exit 0 when the last probe changed
                                                or lacks pointer proof
  summarize <side> <rendered.json> <probes.jsonl>
  style-quiet <ref target-rect> <ref hover-action receipt>
                                                exit 0 when no watched key changed
  decide <ref.json> <impl.json|''> <recorded index|''> <trigger> <out-dir>
                                                prints: rerun <k> | scan-impl |
                                                inert-both | fail <k> | unmeasurable
  validate-inert <target-hover-inert.json>      exit 0 for a complete inert-both receipt
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

INERT_RECEIPT = "target-hover-inert.json"
SCAN_RECEIPT = "target-hover-index-scan.json"
MIN_STABLE_HOVER_RAFS = 2


def _unwrap(value: Any) -> Any:
    for _ in range(4):
        if isinstance(value, dict):
            data = value.get("data")
            if isinstance(data, dict) and "result" in data:
                value = data["result"]
                continue
            return value
        if not isinstance(value, str):
            return value
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return None
    return value


def _load(path: str) -> Any:
    if not path:
        return None
    try:
        return _unwrap(json.loads(Path(path).read_text(encoding="utf-8").strip()))
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def _is_index(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def rendered_indexes(rendered: Any) -> list[int]:
    if not isinstance(rendered, dict):
        return []
    values = rendered.get("rendered")
    if not isinstance(values, list):
        return []
    return [value for value in values if _is_index(value)]


def _pointer_proof_error(index: int, rect: Any, receipt: Any, rest: Any, hover: Any) -> str | None:
    if not isinstance(rect, dict) or rect.get("found") is not True:
        return "target rect not captured"
    if rect.get("matchIndex") != index:
        return "target rect names another match"
    if not isinstance(receipt, dict):
        return "hover receipt missing"
    if receipt.get("found") is not True:
        return "hover receipt target not found"
    if receipt.get("matchIndex") != index:
        return "hover receipt names another match"
    if receipt.get("hovered") is not True:
        return "target did not match :hover"
    if receipt.get("pointerReachable") is not True:
        return "target did not win elementFromPoint"
    proof = receipt.get("hoverProof")
    if not isinstance(proof, dict):
        return "hover proof missing"
    for key in ("pointerObserved", "rafObserved", "done"):
        if proof.get(key) is not True:
            return f"hover proof {key} is not true"
    stable = proof.get("stableHoverRafCount")
    if not isinstance(stable, int) or stable < MIN_STABLE_HOVER_RAFS:
        return "hover state not stable over RAF"
    if not isinstance(rest, dict) or rest.get("found") is not True:
        return "rest state snapshot missing"
    if not isinstance(hover, dict) or hover.get("found") is not True:
        return "hover state snapshot missing"
    if hover.get("hovered") is not True:
        return "hover state snapshot taken without :hover"
    return None


def _diff(prefix: str, before: Any, after: Any) -> list[str]:
    if isinstance(before, dict) and isinstance(after, dict):
        keys = sorted(set(before) | set(after))
        out: list[str] = []
        for key in keys:
            out.extend(_diff(f"{prefix}.{key}" if prefix else str(key), before.get(key), after.get(key)))
        return out
    return [] if before == after else [prefix]


def changed_keys(rect: dict, receipt: dict, rest: dict, hover: dict) -> list[str]:
    keys: set[str] = set()
    proof = receipt.get("hoverProof") or {}
    for key in proof.get("changedStyleKeys") or []:
        keys.add(f"hoverProof.{key}")
    idle = (rect.get("state") or {}).get("watchedStyle") or {}
    hovered = (receipt.get("state") or {}).get("watchedStyle") or {}
    keys.update(_diff("watchedStyle", idle, hovered))
    for node in ("action", "measurement"):
        keys.update(_diff(node, rest.get(node), hover.get(node)))
    return sorted(keys)


def probe(index: int, reached_flag: str, rect_p: str, rest_p: str, receipt_p: str, hover_p: str) -> dict:
    rect, rest, receipt, hover = _load(rect_p), _load(rest_p), _load(receipt_p), _load(hover_p)
    result: dict[str, Any] = {"index": index, "reached": False, "changed": None, "changedKeys": []}
    if reached_flag != "1":
        result["reason"] = "shell step failed before pointer proof"
        return result
    error = _pointer_proof_error(index, rect, receipt, rest, hover)
    if error is not None:
        result["reason"] = error
        return result
    keys = changed_keys(rect, receipt, rest, hover)
    result.update(reached=True, changed=bool(keys), changedKeys=keys)
    return result


def _probes(path: str) -> list[dict]:
    out: list[dict] = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            out.append({"index": None, "reached": False, "changed": None, "reason": "unreadable probe line"})
            continue
        out.append(value if isinstance(value, dict) else {"index": None, "reached": False, "changed": None})
    return out


def summarize(side: str, rendered_p: str, probes_p: str) -> dict:
    rendered = _load(rendered_p)
    indexes = rendered_indexes(rendered)
    probes = _probes(probes_p)
    reached = [p for p in probes if p.get("reached") is True]
    changed = [p["index"] for p in reached if p.get("changed") is True]
    return {
        "schemaVersion": 1,
        "side": side,
        "renderedProbeValid": isinstance(rendered, dict) and isinstance(rendered.get("rendered"), list),
        "matchCount": rendered.get("matchCount") if isinstance(rendered, dict) else None,
        "renderedIndexes": indexes,
        "renderedCount": len(indexes),
        "probes": probes,
        "probedCount": len(probes),
        "reachedCount": len(reached),
        "unreachedIndexes": [p.get("index") for p in probes if p.get("reached") is not True],
        "changedIndexes": changed,
        "firstChangedIndex": changed[0] if changed else None,
        "complete": [p.get("index") for p in probes] == indexes,
    }


def _ref_decision(ref: Any, recorded: int | None) -> tuple[str, int | None, str]:
    if not isinstance(ref, dict) or ref.get("renderedProbeValid") is not True:
        return "unmeasurable", None, "reference rendered-match probe failed"
    if not ref.get("renderedIndexes"):
        return "unmeasurable", None, "reference has no rendered match"
    for item in ref.get("probes") or []:
        if item.get("reached") is not True:
            return "unmeasurable", None, f"reference match {item.get('index')} lacks pointer proof: {item.get('reason')}"
        if item.get("changed") is True:
            index = item.get("index")
            if index == recorded:
                return "unmeasurable", index, "reference hover changes the recorded match without visible target-local motion"
            return "rerun", index, "first reference match whose hover changes a watched property"
    if ref.get("complete") is not True:
        return "unmeasurable", None, "reference scan did not probe every rendered match"
    return "scan-impl", None, "reference hover changes 0 of N rendered matches"


def decide(ref_p: str, impl_p: str, recorded_raw: str, trigger: str, out_dir: str) -> str:
    ref = _load(ref_p)
    impl = _load(impl_p) if impl_p else None
    recorded = int(recorded_raw) if recorded_raw.strip().isdigit() else None
    kind, index, reason = _ref_decision(ref, recorded)
    if kind == "scan-impl" and impl_p:
        if not isinstance(impl, dict) or impl.get("renderedProbeValid") is not True:
            kind, reason = "unmeasurable", "implementation rendered-match probe failed"
        elif impl.get("changedIndexes"):
            kind, index = "fail", impl["changedIndexes"][0]
            reason = "reference hover is inert on every rendered match, implementation hover changes a match"
        elif impl.get("unreachedIndexes") or impl.get("complete") is not True:
            kind, reason = "unmeasurable", "implementation scan lacks pointer proof on a rendered match"
        elif impl.get("renderedCount") != ref.get("renderedCount"):
            kind, reason = "unmeasurable", "rendered match counts differ between reference and implementation"
        else:
            kind, reason = "inert-both", "reference and implementation hover change 0 of N rendered matches"
    payload = {
        "schemaVersion": 1,
        "patch": "latka 91 (IMSsensory)",
        "trigger": trigger,
        "recordedMatchIndex": recorded,
        "decision": kind,
        "matchIndex": index,
        "reason": reason,
        "reference": ref,
        "implementation": impl,
    }
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / SCAN_RECEIPT).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if kind == "inert-both":
        inert = {
            "schemaVersion": 1,
            "classification": "inert-both",
            "countsAs": "neither transition PASS nor UNMEASURABLE",
            "trigger": trigger,
            "renderedCount": ref["renderedCount"],
            "reference": {k: ref[k] for k in ("renderedCount", "reachedCount", "changedIndexes", "unreachedIndexes")},
            "implementation": {k: impl[k] for k in ("renderedCount", "reachedCount", "changedIndexes", "unreachedIndexes")},
        }
        (out / INERT_RECEIPT).write_text(json.dumps(inert, indent=2) + "\n", encoding="utf-8")
    if kind in ("rerun", "fail"):
        return f"{kind} {index}"
    return kind


def validate_inert(path: str) -> bool:
    value = _load(path)
    if not isinstance(value, dict) or value.get("classification") != "inert-both":
        return False
    count = value.get("renderedCount")
    if not _is_index(count) or count <= 0:
        return False
    for side in ("reference", "implementation"):
        data = value.get(side)
        if not isinstance(data, dict):
            return False
        if data.get("renderedCount") != count or data.get("reachedCount") != count:
            return False
        if data.get("changedIndexes") or data.get("unreachedIndexes"):
            return False
    return True


def style_quiet(rect_p: str, receipt_p: str) -> bool:
    rect, receipt = _load(rect_p), _load(receipt_p)
    if not isinstance(rect, dict) or not isinstance(receipt, dict):
        return False
    idle = (rect.get("state") or {}).get("watchedStyle")
    hovered = (receipt.get("state") or {}).get("watchedStyle")
    if not isinstance(idle, dict) or not isinstance(hovered, dict) or not idle:
        return False
    proof = receipt.get("hoverProof") or {}
    return idle == hovered and not proof.get("changedStyleKeys")


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    command, args = argv[0], argv[1:]
    if command == "indexes" and len(args) == 1:
        for index in rendered_indexes(_load(args[0])):
            print(index)
        return 0
    if command == "probe" and len(args) == 6:
        print(json.dumps(probe(int(args[0]), *args[1:])))
        return 0
    if command == "last-stop" and len(args) == 1:
        probes = _probes(args[0])
        if not probes:
            return 1
        last = probes[-1]
        return 0 if (last.get("reached") is not True or last.get("changed") is True) else 1
    if command == "summarize" and len(args) == 3:
        print(json.dumps(summarize(*args), indent=2))
        return 0
    if command == "style-quiet" and len(args) == 2:
        return 0 if style_quiet(*args) else 1
    if command == "decide" and len(args) == 5:
        print(decide(*args))
        return 0
    if command == "validate-inert" and len(args) == 1:
        return 0 if validate_inert(args[0]) else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
