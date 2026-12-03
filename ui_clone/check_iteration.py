"""Targeted dispatch and bounded no-progress receipts; never gate evidence."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from ui_clone.check_inputs import (
    InputFingerprintUnavailable,
    _expand_braces,
    compute_check_input_hash,
    get_check_inputs,
)


def select_rows(rows: list[str], requested: set[str], changed: list[str] | None) -> list[str]:
    fields = [row.split("\t") for row in rows]
    ids = {f[1] for f in fields if len(f) > 1}
    if requested - ids:
        raise ValueError(f"Unknown iteration checks: {sorted(requested - ids)}")
    if changed is not None and any(Path(p).is_absolute() or ".." in Path(p).parts for p in changed):
        raise ValueError("Changed files must be implementation-relative paths")
    selected = set(requested)
    if changed is not None:
        for f in fields:
            spec = get_check_inputs(f[1])
            if spec is None or any(
                fnmatch.fnmatch(path, pattern)
                or Path(path).match(pattern)
                or fnmatch.fnmatch(path, pattern.replace("**/", ""))
                for path in changed
                for raw in spec.impl
                for pattern in _expand_braces(raw)
            ):
                selected.add(f[1])
    while True:
        before = set(selected)
        for f in fields:
            if f[1] in selected and len(f) > 6:
                selected.update(f[6].split())
        if before == selected:
            break
    return ["\t".join(f if f[1] in selected else ["DEFERRED", *f[1:]]) for f in fields]


# Modified by IMSsensory (fork): latka 82 (IMSsensory) - transient states.
TRANSIENT_ARTIFACT_STATES = frozenset({"initialized"})


def classify(artifact: dict | None, rc: int, fresh: bool) -> str:
    if rc in (124, 126, 127, 137, 143):
        return "infrastructure"
    if artifact is None:
        return "missing"
    if not fresh:
        return "stale"
    status = artifact.get("status")
    if status == "error":
        detail = json.dumps(artifact).lower()
        return (
            "measurement"
            if any(x in detail for x in ("measurement", "capture", "autoplay", "unmeasurable"))
            else "infrastructure"
        )
    # Modified by IMSsensory (fork): latka 82 (IMSsensory) - a producer that
    # exits 0 on a transient state (impl-scope wrote its baseline) has not
    # failed a measurement; it never counts toward NO_PROGRESS.
    if status in TRANSIENT_ARTIFACT_STATES and rc == 0:
        return "transient"
    if status in ("pass", "warn", "skip") and rc == 0:
        return "pass"
    return "implementation"


def _receipt(ref: Path, cid: str) -> Path:
    return ref / "iteration-retries" / (hashlib.sha256(cid.encode()).hexdigest() + ".json")


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


_TERMINAL_FULL_DISPATCH_STATUSES = {"completed", "failed", "setup-failed", "interrupted"}


def _finish_full_dispatch(
    ref: Path,
    status: str,
    failed_checks: list[str] | None = None,
    *,
    preserve_partial: bool = False,
    expected_dispatch_id: str | None = None,
) -> None:
    """Record a terminal full-dispatch outcome without upgrading partial evidence."""
    if status not in _TERMINAL_FULL_DISPATCH_STATUSES:
        raise ValueError(f"Invalid full dispatch status: {status}")
    path = ref / "iteration-receipt.json"
    receipt = _read(path)
    if expected_dispatch_id is not None and receipt.get("dispatchId") != expected_dispatch_id:
        raise ValueError("Active full dispatch receipt belongs to a different run")
    if preserve_partial and receipt.get("mode") == "iteration":
        if receipt.get("status") != "partial":
            raise ValueError("Invalid partial iteration receipt")
        return
    if receipt.get("mode") != "final" or receipt.get("status") != "running":
        raise ValueError("Cannot finish without an active full dispatch receipt")
    receipt["status"] = status
    if failed_checks:
        clean_checks = [item for item in failed_checks if isinstance(item, str) and item]
        if clean_checks:
            receipt["failedChecks"] = list(dict.fromkeys(clean_checks))
    path.write_text(json.dumps(receipt) + "\n")


def _read_artifact(path: Path) -> dict | None:
    """Read retry evidence, including the canonical visual comparison text formats.

    F4 (review): the dispatcher writes several other plain-text results
    into transitions/ (trajectory-result.txt, hover-state-result.txt,
    click-state-result.txt, video-motion-result.txt, temporal-result.txt,
    keyframes-diff-result.txt, ...), all sharing the same ✅/❌ line convention
    as transitions/result.txt. Matching only the exact literal filename made
    every one of those fall through to json.loads (raising ValueError on plain
    text) -> _read returns {} -> `or None` -> classify() saw "missing" instead
    of the real pass/fail evidence and progress signature. Match by directory +
    "result.txt" suffix instead of the single literal name; sections/result.txt
    keeps its own distinct summary-line format (unique to section-compare).
    """
    parts = path.parts[-2:]
    directory, name = parts if len(parts) == 2 else (None, path.name)
    if not name.endswith("result.txt") or directory not in ("sections", "transitions"):
        return _read(path) or None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # Match post_implement's visual-health semantics for a required result.
    # Retry receipts remain advisory and never replace the canonical gate.
    if directory == "sections" and name == "result.txt":
        summaries = list(re.finditer(
            r"Result:\s*(\d+)\s+PASS,\s*(\d+)\s+FAIL"
            r"(?:,\s*\d+\s+SKIP)?(?:,\s*(\d+)\s+STRUCTURAL_ONLY)?",
            text,
        ))
        failed = any(int(summary[2]) > 0 for summary in summaries)
        unmeasured = bool(re.search(r"\b[1-9]\d*\s+UNMEASURED\b|\bINCOMPLETE\b", text))
        if unmeasured and not failed:
            return {"status": "error", "reason": "capture measurement incomplete", "text": text}
        passed = bool(summaries) and all(
            int(summary[1]) > 0 and int(summary[2]) == 0 for summary in summaries
        )
    else:
        summary = re.search(r"Transition compare:\s*(\d+)\s+PASS,\s*(\d+)\s+FAIL", text)
        measurement_rows = any(
            ("✅" in line or "❌" in line) and "result:" not in line.lower()
            for line in text.splitlines()
        )
        passed = (
            "❌" not in text
            and measurement_rows
            and (summary is None or (int(summary[1]) > 0 and int(summary[2]) == 0))
        )
    # Preserve the measured rows as well as the verdict: changing failures
    # represent progress even when the aggregate FAIL count stays unchanged.
    return {"status": "pass" if passed else "fail", "text": text}


def _attempt_count(receipt: dict) -> int:
    value = receipt.get("attempts", 0)
    return value if type(value) is int and value >= 0 else 0


def should_pause(ref: Path, cid: str, fingerprint: str) -> bool:
    old = _read(_receipt(ref, cid))
    return bool(fingerprint and old.get("inputHash") == fingerprint and _attempt_count(old) >= 2)


def _stable(value: object) -> object:
    if isinstance(value, dict):
        return {
            k: _stable(v)
            for k, v in value.items()
            if not any(
                token in k.lower()
                for token in (
                    "timestamp",
                    "duration",
                    "elapsed",
                    "generatedat",
                    "capturedat",
                    "session",
                )
            )
        }
    if isinstance(value, list):
        return [_stable(v) for v in value]
    return value


def record_attempt(
    ref: Path, cid: str, fingerprint: str, artifact: dict | None, rc: int, fresh: bool
) -> None:
    category = classify(artifact, rc, fresh)
    signature = hashlib.sha256(
        json.dumps([category, rc, _stable(artifact)], sort_keys=True).encode()
    ).hexdigest()
    path = _receipt(ref, cid)
    old = _read(path)
    attempts = (
        _attempt_count(old) + 1
        if old.get("inputHash") == fingerprint and old.get("failureSignature") == signature
        else 1
    )
    # Modified by IMSsensory (fork): latka 82 (IMSsensory) - transient too.
    if category in ("pass", "transient"):
        attempts = 0
    # Modified by IMSsensory (fork): latka 85 (IMSsensory) - a spent
    # stale-by-gate rerun stays spent while the guard fingerprint is unchanged.
    spent = (
        {_LATKA85_STALE_RERUN_KEY: fingerprint}
        if fingerprint and old.get(_LATKA85_STALE_RERUN_KEY) == fingerprint
        else {}
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "checkId": cid,
                "inputHash": fingerprint,
                "failureSignature": signature,
                "category": category,
                "attempts": attempts,
                "status": "needs-diagnosis" if attempts >= 2 else category,
                "canonical": False,
                "action": "Inspect the artifact and fix the reported cause before retrying. After repairing an external browser/server condition, remove this check receipt to acknowledge a diagnostic reset.",
                **spent,
            },
            indent=2,
        )
        + "\n"
    )


# Modified by IMSsensory (fork): latka 68 (IMSsensory) - the retry fingerprint
# carries the dispatcher revision. Before, only the row producer script was
# hashed, so a fix in the dispatcher itself (run-required-checks.sh, its two
# Python helpers, or this module) could not lift a NO_PROGRESS receipt that the
# dispatcher bug had produced. Freshness cache (check_inputs) does not read
# this fingerprint and is unaffected.
_DISPATCHER_ROOT = Path(__file__).resolve().parent.parent
_DISPATCHER_REVISION_FILES = (
    "scripts/verify/run-required-checks.sh",
    "scripts/verify/run_required_helpers.py",
    "scripts/verify/build_required_dispatch.py",
    "ui_clone/check_iteration.py",
)


def _dispatcher_revision() -> str:
    parts = []
    for rel in _DISPATCHER_REVISION_FILES:
        try:
            digest = hashlib.sha256((_DISPATCHER_ROOT / rel).read_bytes()).hexdigest()
        except OSError:
            digest = "MISSING"
        parts.append([rel, digest])
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


# Modified by IMSsensory (fork): latka 82 (IMSsensory) - dispatcher helpers.
def _latka82_transient_reset(ref: Path, cid: str, artifact_path: Path) -> str | None:
    """Remove a pre-latka-82 receipt built from rc=0 transient-state runs."""
    receipt = _receipt(ref, cid)
    rec = _read(receipt)
    if not receipt.is_file() or rec.get("category") != "implementation":
        return None
    artifact = _read_artifact(artifact_path)
    status = artifact.get("status") if isinstance(artifact, dict) else None
    if status not in TRANSIENT_ARTIFACT_STATES:
        return None
    signature = hashlib.sha256(
        json.dumps(["implementation", 0, _stable(artifact)], sort_keys=True).encode()
    ).hexdigest()
    if rec.get("failureSignature") != signature:
        return None
    receipt.unlink()
    return f"retry record cleared (transient artifact state {status!r} at rc=0)"


def _latka82_stale_by_gate(ref: Path, cid: str, impl: str, artifact_path: Path) -> bool:
    """The Python gate's own staleness verdict for one registered row."""
    from ui_clone.gates.verification_plan import _registered_check_is_stale

    spec = get_check_inputs(cid)
    if spec is None or not artifact_path.is_file():
        return False
    impl_root = Path(impl) if spec.impl and impl else None
    if spec.impl and impl_root is None:
        return True
    try:
        return bool(_registered_check_is_stale(ref, impl_root, cid, artifact_path))
    except OSError:
        return True


# Modified by IMSsensory (fork): latka 85 (IMSsensory) - the stale-by-gate
# rerun is spent once per guard state. Latka 82 lifted NO_PROGRESS whenever
# the gate called the row stale, assuming the rerun seeds a sidecar. A
# producer that exits nonzero without a fresh status:fail artifact seeds
# nothing (no sidecar, or the DISPATCH_INFLIGHT_INVALID sentinel), the gate
# stays stale and every run reset the guard (proba-latka85: 5 reruns in 6
# runs, 0 NO_PROGRESS). The receipt records the inputHash the rerun was
# spent on; the guard pauses only when inputHash equals the current
# fingerprint, so the same fingerprint gets no second rerun. A new
# fingerprint or a removed receipt makes the rerun available again.
_LATKA85_STALE_RERUN_KEY = "staleRerunInputHash"


def _latka85_stale_rerun(ref: Path, cid: str, impl: str, artifact_path: Path) -> bool:
    """Grant the stale-by-gate rerun at most once per receipt inputHash."""
    receipt = _receipt(ref, cid)
    rec = _read(receipt)
    state = rec.get("inputHash")
    if not receipt.is_file() or not isinstance(state, str) or not state:
        return False
    if rec.get(_LATKA85_STALE_RERUN_KEY) == state:
        return False
    if not _latka82_stale_by_gate(ref, cid, impl, artifact_path):
        return False
    rec[_LATKA85_STALE_RERUN_KEY] = state
    try:
        receipt.write_text(json.dumps(rec, indent=2) + "\n")
    except OSError:
        return False
    return True


def main(args: list[str]) -> int:
    command, ref_arg, *rest = args
    ref = Path(ref_arg)
    dispatch_id = None
    if rest[:1] == ["--dispatch-id"]:
        if len(rest) < 2 or not rest[1]:
            raise ValueError("--dispatch-id requires a value")
        dispatch_id, rest = rest[1], rest[2:]
    if command == "finish":
        _finish_full_dispatch(ref, "completed", expected_dispatch_id=dispatch_id)
        return 0
    if command == "fail":
        failed_checks = rest[0].split() if len(rest) == 1 else rest
        _finish_full_dispatch(
            ref,
            "failed",
            failed_checks,
            preserve_partial=True,
            expected_dispatch_id=dispatch_id,
        )
        return 0
    if command == "setup-fail":
        _finish_full_dispatch(
            ref,
            "setup-failed",
            preserve_partial=True,
            expected_dispatch_id=dispatch_id,
        )
        return 0
    if command == "interrupt":
        _finish_full_dispatch(
            ref,
            "interrupted",
            preserve_partial=True,
            expected_dispatch_id=dispatch_id,
        )
        return 0
    if command == "select":
        dispatch = Path(rest[0])
        requested = {s for s in os.environ.get("UI_CLONE_ITERATION_CHECKS", "").split(",") if s}
        changed_file = os.environ.get("UI_CLONE_CHANGED_FILES")
        changed = Path(changed_file).read_text().splitlines() if changed_file else None
        active = bool(requested or changed_file)
        if active:
            rows = select_rows(dispatch.read_text().splitlines(), requested, changed)
            dispatch.write_text("\n".join(rows) + "\n")
        receipt = {
            "schemaVersion": 1,
            "mode": "iteration" if active else "final",
            "canonical": False,
            "status": "partial" if active else "running",
        }
        if dispatch_id is not None:
            receipt["dispatchId"] = dispatch_id
        (ref / "iteration-receipt.json").write_text(json.dumps(receipt) + "\n")
        return 0
    # Modified by IMSsensory (fork): latka 82 (IMSsensory) - dispatcher helpers.
    if command == "transient-reset" and len(rest) == 2:
        note = _latka82_transient_reset(ref, rest[0], Path(rest[1]))
        if note is None:
            return 1
        print(note)
        return 0
    if command == "stale-by-gate" and len(rest) == 3:
        # Modified by IMSsensory (fork): latka 85 (IMSsensory) - once per state.
        return 0 if _latka85_stale_rerun(ref, rest[0], rest[1], Path(rest[2])) else 1
    cid, impl, script, ref_url, impl_url, *extra = rest
    try:
        inputs = compute_check_input_hash(impl, ref, cid)
    except InputFingerprintUnavailable:
        # Follow-up review (LOW): a declared input side being
        # literally unreadable (traversal error, unavailable root) used to
        # collapse to the SAME `inputs = None` -> fingerprint "" as an
        # UNREGISTERED check_id. should_pause's `bool(fingerprint and ...)`
        # then never fires for a check whose evidence is permanently
        # unavailable — it would be redispatched forever with no path to a
        # diagnostic pause. Give it a distinct, stable, truthy sentinel so a
        # real (non-empty) fingerprint is still computed and repeated
        # unavailable-input failures can still pause for diagnosis.
        inputs = "UNAVAILABLE"
    except (OSError, ValueError):
        inputs = None
    fingerprint = (
        hashlib.sha256(
            json.dumps(
                [
                    inputs,
                    hashlib.sha256(Path(script).read_bytes()).hexdigest(),
                    ref_url,
                    impl_url,
                    {
                        # Follow-up review (MEDIUM): a fixed
                        # two-key tuple missed the per-check timeout overrides
                        # (RUN_REQUIRED_HOVER_TIMEOUT_SEC,
                        # RUN_REQUIRED_MASKED_STATIC_TIMEOUT_SEC,
                        # RUN_REQUIRED_TRANSITION_FIRES_TIMEOUT_SEC,
                        # RUN_REQUIRED_BREAKPOINT_COLLISION_TIMEOUT_SEC,
                        # SECTION_FROZEN_TIMEOUT_SEC, ...) run-required-checks.sh
                        # and build_required_dispatch.py resolve — raising the
                        # right one after two timeouts left the fingerprint
                        # unchanged and the pause guard stuck. Hash every
                        # *_TIMEOUT_SEC env var generically instead of a fixed
                        # allowlist, so a new timeout knob is covered automatically.
                        **{
                            key: value
                            for key, value in sorted(os.environ.items())
                            if key.endswith("_TIMEOUT_SEC")
                        },
                        "VIEWPORTS": os.environ.get("VIEWPORTS"),
                        "AGENT_BROWSER_ARGS": os.environ.get("AGENT_BROWSER_ARGS"),
                        "AGENT_BROWSER_COLOR_SCHEME": os.environ.get("AGENT_BROWSER_COLOR_SCHEME"),
                    },
                    _stable(_read(ref / "verification-plan.json")),
                    # Modified by IMSsensory (fork): latka 68 (IMSsensory).
                    {"dispatcherRevision": _dispatcher_revision()},
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        if inputs
        else ""
    )
    if command == "guard":
        return 3 if should_pause(ref, cid, fingerprint) else 0
    artifact_path, rc, fresh = extra
    record_attempt(
        ref, cid, fingerprint, _read_artifact(Path(artifact_path)), int(rc), fresh == "1"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
