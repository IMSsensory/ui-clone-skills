"""Modified by IMSsensory (fork): latka 96 (IMSsensory) tests.

The fallback probe skipped every entry covered by a measured
hover-state-compare run and wrote only status "measured". The raster
inventory accepts an identical idle/active pair only on a live fallback
verdict that lists "size" in measuredChannels, so the measured run of
.button--text (es48) removed the evidence auto-hover-3 stood on. Latka 96
samples such an entry only when its transition-spec reference_frames are two
distinct paths to existing, non-empty rasters with an equal pixel digest; the
probe verdict is the status and coveredByMeasuredRun: true records the run.

The cases follow the Codex consultation (way C, six tests) plus the
insert-only proof against 8f495fb. The shell path runs the real
hover-fallback-probe.sh against a stub agent-browser that answers the probe
and forced-hover evals from a per-selector table and logs every call.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from ui_clone.gates import hover_probe

ROOT = Path(__file__).resolve().parents[1]
PREIMAGE_REV = "8f495fb"
BEGIN = "# >>> latka 96 (IMSsensory)"
END = "# <<< latka 96"
PROBE_SH = ROOT / "skills" / "visual-debug" / "scripts" / "hover-fallback-probe.sh"
HSC_SH = ROOT / "skills" / "visual-debug" / "scripts" / "hover-state-compare.sh"
INVENTORY_SH = ROOT / "skills" / "visual-debug" / "scripts" / "capture-artifact-inventory-check.sh"

# es48 transition-spec (tmp/ref/home, 2026-12-04): the eight planned hover
# entries, their targets and property strings. 02 is the only unmeasured one.
LIVE = [
    ("00-auto-hover-0", "a", "backgroundColor", "00"),
    ("01-auto-hover-1", ".button--primary", "backgroundColor", "01"),
    ("02-auto-hover-2", ".button--bordered",
     "::after:borderColor, ::after:color, backgroundColor, borderColor, color", "02"),
    ("03-auto-hover-3", ".button--text", "::before:opacity, borderColor, height", "03"),
    ("04-auto-hover-4", ".button--text-white", "renderedPixels, stroke", "04"),
    ("05-auto-hover-5", ".button--icon.button--text-white", "renderedPixels, stroke", "05"),
    ("07-auto-hover-9", ".footer__social a", "borderColor, color", "08"),
    ("09-auto-hover-11", ".footer__items a", "transform", "10"),
]
MEASURED_LIVE = [t for i, t, _p, _n in LIVE if i != "02-auto-hover-2"]

BOX = {"width": 199.406, "height": 18.75, "transform": "none", "animationName": "none",
       "opacity": 1.0, "bg": "rgba(0, 0, 0, 0)", "color": "rgb(0, 0, 0)"}
CSS_03 = ["color: var(--black)", "border-bottom-color: var(--base-color)", "opacity: 1"]


def _png(path: Path, seed: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    base = (seed * 37 % 256, seed * 67 % 256, seed * 97 % 256)
    image = Image.new("RGB", (8, 8), base)
    accent = tuple((c + 89) % 256 for c in base)
    for y in range(4):
        for x in range(4):
            image.putpixel((x, y), accent)
    image.save(path)


def _frames(num: str) -> list[str]:
    return [f"clip/ref/{num}-auto-hover-{int(num)}-idle.png",
            f"clip/ref/{num}-auto-hover-{int(num)}-active.png"]


def _entry_03(frames: list[str]) -> dict[str, Any]:
    return {
        "id": "03-auto-hover-3",
        "trigger": "hover",
        "target": ".button--text",
        "animation": {
            "type": "css-hover",
            "property": "::before:opacity, borderColor, height",
            "changedProperties": ["::before:opacity", "borderColor", "height"],
            "from": {"::before:opacity": "0", "borderColor": "rgb(0, 0, 0)", "height": "18.75px"},
            "to": {"::before:opacity": "1",
                   "borderColor": "rgb(0, 0, 0) rgb(0, 0, 0) rgb(34, 34, 34)",
                   "height": "19.75px"},
            "duration": "0.2s",
            "pixelCorroborated": False,
            "outsideBoxChange": ["::before:opacity"],
        },
        "reference_frames": frames,
    }


def _live_ref(tmp_path: Path, *, identical_03: bool = True) -> Path:
    """es48-shaped ref: eight hover entries, only 03 with an identical pair."""
    ref = tmp_path / "ref"
    rows = []
    for idx, (eid, target, prop, num) in enumerate(LIVE):
        frames = _frames(num)
        _png(ref / frames[0], 10 + 2 * idx)
        same = eid == "03-auto-hover-3" and identical_03
        _png(ref / frames[1], 10 + 2 * idx if same else 11 + 2 * idx)
        if eid == "03-auto-hover-3":
            rows.append(_entry_03(frames))
        else:
            rows.append({"id": eid, "trigger": "hover", "target": target,
                         "animation": {"type": "css-hover", "property": prop},
                         "reference_frames": frames})
    (ref / "transition-spec.json").write_text(json.dumps({"transitions": rows}))
    (ref / "regions.json").write_text(json.dumps({"hover": [{
        "name": "auto-hover-3", "triggerType": "hover", "selector": ".button--text",
        "artifacts": {"idle": _frames("03")[0], "active": _frames("03")[1]},
    }]}))
    return ref


def _only_03_ref(tmp_path: Path, *, identical: bool = True) -> Path:
    ref = tmp_path / "ref"
    frames = _frames("03")
    _png(ref / frames[0], 11)
    _png(ref / frames[1], 11 if identical else 12)
    (ref / "transition-spec.json").write_text(json.dumps({"transitions": [_entry_03(frames)]}))
    (ref / "regions.json").write_text(json.dumps({"hover": [{
        "name": "auto-hover-3", "triggerType": "hover", "selector": ".button--text",
        "artifacts": {"idle": frames[0], "active": frames[1]},
    }]}))
    return ref


STUB = r'''#!/usr/bin/env python3
import json, os, re, sys
args = sys.argv[1:]
if args[:1] == ["--session"]:
    args = args[2:]
log = os.environ["L96_STUB_LOG"]
table = json.load(open(os.environ["L96_STUB_TABLE"]))
rec = {"cmd": args[0] if args else ""}
out = None
if rec["cmd"] == "eval":
    js = args[1] if len(args) > 1 else ""
    m = re.search(r"const sels = (\[.*?\]);", js)
    sels = json.loads(m.group(1)) if m else None
    rec["sels"] = sels
    key = sels[0] if sels else None
    if "pointerover" in js:
        rec["kind"] = "probe"
        out = (table.get(key) or {}).get("probe")
    elif m:
        rec["kind"] = "forced"
        out = (table.get(key) or {}).get("forced", {})
    else:
        rec["kind"] = "other"
        rec["js"] = js
elif rec["cmd"] in ("hover", "mouse", "wait", "open"):
    rec["args"] = args[1:]
with open(log, "a") as fh:
    fh.write(json.dumps(rec) + "\n")
if out is not None:
    print(json.dumps(json.dumps(out)))
'''


def _run_probe(tmp_path: Path, ref: Path, table: dict[str, Any], measured: list[str] | None,
               extra_env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess, list[dict], dict]:
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir(exist_ok=True)
    stub = stub_dir / "agent-browser"
    stub.write_text(STUB)
    stub.chmod(0o755)
    (tmp_path / "table.json").write_text(json.dumps(table))
    log = tmp_path / "calls.jsonl"
    log.write_text("")
    impl = tmp_path / "impl"
    impl.mkdir(exist_ok=True)
    env = dict(os.environ)
    env.pop("UI_CLONE_HOVER_PROBE_SAMPLES_FILE", None)
    env.pop("UI_CLONE_HOVER_MEASURED_FILE", None)
    env.update({
        "PATH": f"{stub_dir}:{os.path.dirname(sys.executable)}:{env.get('PATH', '')}",
        "L96_STUB_LOG": str(log),
        "L96_STUB_TABLE": str(tmp_path / "table.json"),
        "UI_CLONE_IMPL_ROOT": str(impl),
        "UI_CLONE_INTRO_SETTLE_MS": "1",
    })
    if measured is not None:
        mfile = tmp_path / "measured.txt"
        mfile.write_text("".join(s + "\n" for s in measured))
        env["UI_CLONE_HOVER_MEASURED_FILE"] = str(mfile)
    env.update(extra_env or {})
    proc = subprocess.run(["bash", str(PROBE_SH), "s96", "http://impl.invalid/", str(ref)],
                          capture_output=True, text=True, timeout=180, env=env)
    calls = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    art = json.loads((ref / "hover-fallback.json").read_text())
    return proc, calls, art


def _run_inventory(ref: Path) -> tuple[subprocess.CompletedProcess, dict]:
    proc = subprocess.run(["bash", str(INVENTORY_SH), str(ref)], capture_output=True,
                          text=True, timeout=120)
    return proc, json.loads((ref / "capture-artifact-inventory.json").read_text())


def _table_03(forced_height: float | None = 19.75, css: list[str] | None = None) -> dict:
    probe = {"found": True, "cssHoverProps": list(css if css is not None else CSS_03),
             "before": dict(BOX), "after": dict(BOX), "offScreen": False}
    forced = dict(BOX, height=forced_height) if forced_height is not None else {}
    return {".button--text": {"probe": probe, "forced": forced}}


def _probes_for(calls: list[dict], selector: str) -> int:
    return sum(1 for c in calls if c.get("kind") == "probe" and (c.get("sels") or [None])[0] == selector)


def _by_id(art: dict) -> dict[str, dict]:
    ids = [e["id"] for e in art["entries"]]
    assert len(ids) == len(set(ids)), ids
    return {e["id"]: e for e in art["entries"]}


# 1. Positive: identical pair + exact measured selector + forced 18.75 -> 19.75 px.
def test_c1_identical_measured_entry_is_probed_and_inventory_passes(tmp_path: Path) -> None:
    ref = _only_03_ref(tmp_path)
    proc, calls, art = _run_probe(tmp_path, ref, _table_03(), [".button--text"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "▸ 03-auto-hover-3 covered by measured run, reference rasters identical" in proc.stdout
    assert "▸ probing 03-auto-hover-3" in proc.stdout
    assert "skipping probe sampling" not in proc.stdout
    assert _probes_for(calls, ".button--text") == 1
    entry = _by_id(art)["03-auto-hover-3"]
    assert entry["status"] in ("verified", "static-verified")
    assert "size" in entry["measuredChannels"]
    assert entry["coveredByMeasuredRun"] is True
    assert art["runtimeScanned"] is True and art["status"] == "pass"
    assert art["coverage"]["measured"] == 0
    inv, payload = _run_inventory(ref)
    assert inv.returncode == 0, inv.stdout + inv.stderr
    assert payload["status"] == "pass" and payload["missingArtifacts"] == []
    assert [a["specId"] for a in payload["acceptedIdenticalRasters"]] == ["03-auto-hover-3"]


def test_c1_preimage_behaviour_is_the_es48_skip(tmp_path: Path) -> None:
    """Control: a non-identical pair keeps the 8f495fb path (skip, status measured)."""
    ref = _only_03_ref(tmp_path, identical=False)
    proc, calls, art = _run_probe(tmp_path, ref, _table_03(), [".button--text"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "▸ 03-auto-hover-3 covered by measured run — skipping probe sampling" in proc.stdout
    assert _probes_for(calls, ".button--text") == 0
    entry = _by_id(art)["03-auto-hover-3"]
    assert entry == {"id": "03-auto-hover-3", "status": "measured",
                     "reason": "covered by a measured hover-state-compare run"}


# 2. Negative: identical pair + measured, but no runtime size change.
def test_c2_no_runtime_size_change_gives_no_size_and_inventory_fails(tmp_path: Path) -> None:
    ref = _only_03_ref(tmp_path)
    proc, _calls, art = _run_probe(tmp_path, ref, _table_03(forced_height=18.75), [".button--text"])
    assert proc.returncode == 1, proc.stdout + proc.stderr
    entry = _by_id(art)["03-auto-hover-3"]
    assert entry["status"] == "fail"
    assert "size" not in (entry.get("measuredChannels") or [])
    assert entry["coveredByMeasuredRun"] is True
    assert art["status"] == "fail" and art["coverage"]["failed"] == 1
    inv, payload = _run_inventory(ref)
    assert inv.returncode == 1
    assert any(i["reason"] == "required state rasters are identical" for i in payload["missingArtifacts"])


# 3a. Negative: a covering CSS rule without a live delta cannot produce "size".
def test_c3_rule_presence_without_live_delta_is_not_size(tmp_path: Path) -> None:
    ref = _only_03_ref(tmp_path)
    table = _table_03(forced_height=None, css=CSS_03 + ["height: 19.75px"])
    proc, _calls, art = _run_probe(tmp_path, ref, table, [".button--text"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    entry = _by_id(art)["03-auto-hover-3"]
    assert entry["status"] == "static-verified"
    assert entry["measuredChannels"] == []
    inv, payload = _run_inventory(ref)
    assert inv.returncode == 1
    assert "acceptedIdenticalRasters" not in payload


# 3b. Negative: env-injected samples keep runtimeScanned false; pair not accepted.
def test_c3_injected_samples_are_not_runtime_scanned(tmp_path: Path) -> None:
    ref = _only_03_ref(tmp_path)
    sample = dict(_table_03()[".button--text"]["probe"], forcedHover=dict(BOX, height=19.75))
    samples = tmp_path / "samples.json"
    samples.write_text(json.dumps({"03-auto-hover-3": sample}))
    proc, calls, art = _run_probe(tmp_path, ref, {}, [".button--text"],
                                  {"UI_CLONE_HOVER_PROBE_SAMPLES_FILE": str(samples)})
    assert calls == []
    assert art["runtimeScanned"] is False and art["status"] == "fail"
    assert "coveredByMeasuredRun" not in _by_id(art)["03-auto-hover-3"]
    inv, payload = _run_inventory(ref)
    assert inv.returncode == 1
    assert "acceptedIdenticalRasters" not in payload


def test_c3_verdict_without_receipt_does_not_honour_the_exception(tmp_path: Path, monkeypatch: Any) -> None:
    ref = _only_03_ref(tmp_path)
    measured = tmp_path / "m.txt"
    measured.write_text(".button--text\n")
    samples = tmp_path / "s.json"
    samples.write_text("{}")
    monkeypatch.setenv("UI_CLONE_HOVER_RUNTIME_SCANNED", "1")
    monkeypatch.setenv("UI_CLONE_HOVER_SCAN_RECEIPT", str(tmp_path / "absent.json"))
    monkeypatch.setenv("UI_CLONE_HOVER_MEASURED_FILE", str(measured))
    hover_probe.main(["verdict", str(ref), str(samples)])
    art = json.loads((ref / "hover-fallback.json").read_text())
    assert art["runtimeScanned"] is False
    assert "coveredByMeasuredRun" not in art["entries"][0]


# 4a. Isolation: non-identical pair + measured is still skipped (see control above),
# 4b. an unmeasured identical entry is probed exactly once, without the flag.
def test_c4_unmeasured_identical_entry_is_probed_once_without_flag(tmp_path: Path) -> None:
    ref = _only_03_ref(tmp_path)
    proc, calls, art = _run_probe(tmp_path, ref, _table_03(), [])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "latka 96" not in proc.stdout
    assert _probes_for(calls, ".button--text") == 1
    assert sum(1 for c in calls if c["cmd"] == "hover") == 1
    assert not any(c["cmd"] == "mouse" for c in calls)
    entry = _by_id(art)["03-auto-hover-3"]
    assert "coveredByMeasuredRun" not in entry
    assert "size" in entry["measuredChannels"]


@pytest.mark.parametrize("damage", ["missing", "zero-bytes", "corrupt-equal-bytes", "blank-equal"])
def test_c4_damaged_raster_is_never_an_equal_pair(tmp_path: Path, damage: str) -> None:
    ref = _only_03_ref(tmp_path)
    idle, active = (ref / f for f in _frames("03"))
    if damage == "missing":
        active.unlink()
    elif damage == "zero-bytes":
        idle.write_bytes(b"")
        active.write_bytes(b"")
    elif damage == "corrupt-equal-bytes":
        idle.write_bytes(b"\x89PNG not an image")
        active.write_bytes(b"\x89PNG not an image")
    elif damage == "blank-equal":
        Image.new("RGB", (8, 8), (7, 7, 7)).save(idle)
        Image.new("RGB", (8, 8), (7, 7, 7)).save(active)
    assert hover_probe._latka96_identical_reference_pair(ref, "03-auto-hover-3") is False
    if damage == "corrupt-equal-bytes":
        proc, calls, art = _run_probe(tmp_path, ref, _table_03(), [".button--text"])
        assert _probes_for(calls, ".button--text") == 0
        assert _by_id(art)["03-auto-hover-3"]["status"] == "measured"


def test_c4_identical_pair_helper_positive_control(tmp_path: Path) -> None:
    ref = _only_03_ref(tmp_path)
    assert hover_probe._latka96_identical_reference_pair(ref, "03-auto-hover-3") is True
    ref2 = _only_03_ref(tmp_path / "b", identical=False)
    assert hover_probe._latka96_identical_reference_pair(ref2, "03-auto-hover-3") is False


# 5. Binding: a similar or substring selector, a second id, a reused or other pair.
@pytest.mark.parametrize("measured", [[".button--text-white"], [".button--tex"], [".button--text "],
                                      ["a .button--text"]])
def test_c5_similar_selector_does_not_inherit_the_exception(tmp_path: Path, measured: list[str]) -> None:
    ref = _only_03_ref(tmp_path)
    proc, calls, art = _run_probe(tmp_path, ref, _table_03(), measured)
    entry = _by_id(art)["03-auto-hover-3"]
    if measured == [".button--text "]:
        # the measured file is read stripped on both sides (8f495fb): exact match
        assert entry.get("coveredByMeasuredRun") is True
        return
    assert "latka 96" not in proc.stdout
    assert "coveredByMeasuredRun" not in entry
    assert _probes_for(calls, ".button--text") == 1


@pytest.mark.parametrize("variant", ["duplicate-id", "same-path-twice", "three-frames",
                                     "absolute-path", "parent-path", "other-id",
                                     "non-hover-trigger", "frames-not-list"])
def test_c5_binding_variants_get_no_exception(tmp_path: Path, variant: str) -> None:
    ref = _only_03_ref(tmp_path)
    spec_path = ref / "transition-spec.json"
    spec = json.loads(spec_path.read_text())
    row = spec["transitions"][0]
    frames = list(row["reference_frames"])
    query = "03-auto-hover-3"
    if variant == "duplicate-id":
        spec["transitions"].append(json.loads(json.dumps(row)))
    elif variant == "same-path-twice":
        row["reference_frames"] = [frames[0], frames[0]]
    elif variant == "three-frames":
        row["reference_frames"] = frames + [frames[0]]
    elif variant == "absolute-path":
        row["reference_frames"] = [str(ref / frames[0]), str(ref / frames[1])]
    elif variant == "parent-path":
        outside = tmp_path / "outside"
        _png(outside / "a.png", 11)
        _png(outside / "b.png", 11)
        row["reference_frames"] = ["../outside/a.png", "../outside/b.png"]
    elif variant == "other-id":
        query = "04-auto-hover-4"
    elif variant == "non-hover-trigger":
        row["trigger"] = "click-toggle"
    elif variant == "frames-not-list":
        row["reference_frames"] = frames[0]
    spec_path.write_text(json.dumps(spec))
    assert hover_probe._latka96_identical_reference_pair(ref, query) is False


# 6. No contamination: the es48 shape, eight entries, one extra sample.
def test_c6_extra_probe_leaves_the_other_seven_entries_unchanged(tmp_path: Path) -> None:
    ref = _live_ref(tmp_path)
    table = _table_03()
    table[".button--bordered"] = {"probe": {"found": False, "cssHoverProps": ["color: rgb(0, 0, 0)"]},
                                  "forced": {}}
    proc, calls, art = _run_probe(tmp_path, ref, table, MEASURED_LIVE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    by_id = _by_id(art)
    assert len(by_id) == 8
    for eid, _t, _p, _n in LIVE:
        if eid in ("02-auto-hover-2", "03-auto-hover-3"):
            continue
        assert by_id[eid] == {"id": eid, "status": "measured",
                              "reason": "covered by a measured hover-state-compare run"}
    assert by_id["02-auto-hover-2"]["status"] == "static-verified"
    assert "coveredByMeasuredRun" not in by_id["02-auto-hover-2"]
    assert by_id["03-auto-hover-3"]["coveredByMeasuredRun"] is True
    assert "size" in by_id["03-auto-hover-3"]["measuredChannels"]
    cov = art["coverage"]
    assert sum(cov.values()) == 8
    assert cov["measured"] == 6 and cov["failed"] == 0
    assert cov["verified"] + cov["staticVerified"] == 2
    probed = [c["sels"][0] for c in calls if c.get("kind") == "probe"]
    assert probed == [".button--bordered", ".button--text"]
    # the reset follows the extra sample of 03 and only that sample
    hover_at = max(i for i, c in enumerate(calls) if c["cmd"] == "hover")
    tail = calls[hover_at + 1:]
    assert any(c["cmd"] == "mouse" and c["args"] == ["move", "0", "0"] for c in tail)
    assert any(c.get("kind") == "other" and "scrollTo({top:0" in c.get("js", "") for c in tail)
    assert sum(1 for c in calls if c["cmd"] == "mouse") == 1
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("hover-fallback:")]
    assert len(lines) == 1 and lines[0].startswith("hover-fallback: status=pass")


def test_c6_reset_runs_before_a_later_entry(tmp_path: Path) -> None:
    """03 measured and identical, then 04 unmeasured: 04 starts after the reset."""
    ref = _live_ref(tmp_path)
    table = _table_03()
    table[".button--bordered"] = {"probe": {"found": False, "cssHoverProps": ["color: red"]}}
    table[".button--text-white"] = {"probe": {"found": False, "cssHoverProps": ["stroke: red"]}}
    measured = [s for s in MEASURED_LIVE if s != ".button--text-white"]
    proc, calls, art = _run_probe(tmp_path, ref, table, measured)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    order = [(c["cmd"], (c.get("sels") or [None])[0] if c.get("kind") == "probe" else None)
             for c in calls]
    i03 = order.index(("eval", ".button--text"))
    i04 = order.index(("eval", ".button--text-white"))
    imouse = order.index(("mouse", None))
    assert i03 < imouse < i04
    assert _by_id(art)["04-auto-hover-4"]["status"] == "static-verified"


# hover-state-compare: the probe is invoked when every entry is measured but one
# has an identical pair (else hover-fallback.json would never be written).
def _hsc_predicate(tmp_path: Path, ref: Path, measured: list[str]) -> int:
    text = HSC_SH.read_text(encoding="utf-8")
    m = re.search(r"^hover_fallback_has_unmeasured_entries\(\) \{\n.*?^\}\n", text, re.S | re.M)
    assert m
    mfile = tmp_path / "hsc-measured.txt"
    mfile.write_text("".join(s + "\n" for s in measured))
    script = (
        "track_temp_file() { :; }\n" + m.group(0)
        + 'hover_fallback_has_unmeasured_entries; echo "rc=$?"\n'
    )
    env = dict(os.environ, MEASURED_SEL_FILE=str(mfile), REF_DIR=str(ref),
               SCRIPT_PROJECT_ROOT=str(ROOT),
               PATH=f"{os.path.dirname(sys.executable)}:{os.environ.get('PATH', '')}")
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=60)
    return int(proc.stdout.strip().rsplit("rc=", 1)[1])


def test_hsc_runs_probe_when_all_measured_but_pair_identical(tmp_path: Path) -> None:
    ref = _live_ref(tmp_path)
    all_targets = [t for _i, t, _p, _n in LIVE]
    assert _hsc_predicate(tmp_path, ref, all_targets) == 0
    ref2 = _live_ref(tmp_path / "b", identical_03=False)
    assert _hsc_predicate(tmp_path, ref2, all_targets) == 1
    assert _hsc_predicate(tmp_path, ref2, MEASURED_LIVE) == 0


def test_cli_measured_identical(tmp_path: Path) -> None:
    ref = _live_ref(tmp_path)
    m = tmp_path / "m.txt"
    m.write_text(".button--primary\n")
    assert hover_probe.main(["latka96-measured-identical", str(ref), str(m)]) == 1
    m.write_text(".button--text\n")
    assert hover_probe.main(["latka96-measured-identical", str(ref), str(m)]) == 0
    assert hover_probe.main(["latka96-measured-identical", str(ref), str(tmp_path / "x")]) == 1
    assert hover_probe.main(["latka96-identical-pair", str(ref), "03-auto-hover-3"]) == 0
    assert hover_probe.main(["latka96-identical-pair", str(ref), "01-auto-hover-1"]) == 1


# Insert-only proof against 8f495fb.
def _preimage(rel: str) -> str | None:
    repos = [str(ROOT)] + [os.environ.get(k, "") for k in (
        "LATKA96_PREIMAGE_GIT", "LATKA94B_PREIMAGE_GIT", "LATKA94_PREIMAGE_GIT", "LATKA93_PREIMAGE_GIT")]
    for repo in repos:
        if not repo:
            continue
        proc = subprocess.run(["git", "-C", repo, "show", f"{PREIMAGE_REV}:{rel}"],
                              capture_output=True, text=True)
        if proc.returncode == 0:
            return proc.stdout
    return None


def _strip_later_fences(text: str, pre: str) -> str:
    """Drop fenced latka blocks absent from the preimage, except 96."""
    known = set(re.findall(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)$", pre, flags=re.M))
    known.add("96")

    def drop(match: re.Match) -> str:
        return match.group(0) if match.group(1) in known else ""

    return re.sub(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)\n.*?^[ \t]*# <<< latka \1\n",
                  drop, text, flags=re.S | re.M)


@pytest.mark.parametrize("rel,blocks", [
    ("skills/visual-debug/scripts/hover-fallback-probe.sh", 3),
    ("ui_clone/gates/hover_probe.py", 3),
    ("skills/visual-debug/scripts/hover-state-compare.sh", 1),
])
def test_insert_only_and_every_added_line_is_fenced(rel: str, blocks: int) -> None:
    pre = _preimage(rel)
    if pre is None:
        pytest.skip("preimage revision not reachable")
    post = _strip_later_fences((ROOT / rel).read_text(encoding="utf-8"), pre)
    diff = [line for line in difflib.unified_diff(pre.splitlines(), post.splitlines(), lineterm="", n=0)
            if not line.startswith(("---", "+++", "@@"))]
    assert diff and all(line.startswith("+") for line in diff)
    found = re.findall(rf"^[ \t]*{re.escape(BEGIN)}\n(.*?)^[ \t]*{re.escape(END)}\n", post, flags=re.S | re.M)
    assert len(found) == blocks
    assert post.count(BEGIN) == post.count(END) == blocks
    assert all("Modified by IMSsensory (fork): latka 96 (IMSsensory)" in body for body in found)
    stripped = re.sub(rf"^[ \t]*{re.escape(BEGIN)}\n.*?^[ \t]*{re.escape(END)}\n", "", post, flags=re.S | re.M)
    assert stripped == pre


def test_inventory_gate_is_unchanged() -> None:
    rel = "skills/visual-debug/scripts/capture-artifact-inventory-check.sh"
    pre = _preimage(rel)
    if pre is None:
        pytest.skip("preimage revision not reachable")
    assert _strip_later_fences((ROOT / rel).read_text(encoding="utf-8"), pre) == pre


@pytest.mark.parametrize("script", [PROBE_SH, HSC_SH])
def test_bash_syntax(script: Path) -> None:
    assert subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode == 0
