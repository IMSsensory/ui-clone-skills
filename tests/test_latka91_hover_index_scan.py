"""Regression (latka 91, fork IMSsensory): hover index scan and inert-both.

es43/es44: `.footer__menu a` (40 matches) and `.menu-primary
.hs-menu-wrapper.hs-menu-flow-horizontal>ul>li` (6 matches), both
synth-hover-css, ended at the author rule of video-transition-compare.sh
("reference selector interaction produced no visible target-local change")
with 0 of 14 watchedStyle keys changed on match 0 on both sides and complete
pointer receipts in 8 of 8 tries. Only match 0 was ever probed: 1 of 40 and
1 of 6. Decision (Codex consultation B, fail-closed):

* the reference probes every rendered match with the real pointer; the first
  match that changes is re-recorded with that index forced on both sides;
* reference 0 of N: the impl is probed the same way; 0 of N with complete
  pointer proof on both sides is `inert-both` (exit 4, target-hover-inert.json,
  own counter in hover-state-compare, neither PASS nor UNMEASURABLE);
* impl change while the reference is inert: FAIL; missing proof: UNMEASURABLE;
* the latka 88 receipt is removed before the author rule.

No browser is started: the JS runs in node against a fake DOM, the shell
orchestration runs against stubbed browser steps, the gate runs with a stub
comparator.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"
HSC = ROOT / "skills" / "visual-debug" / "scripts" / "hover-state-compare.sh"
HELPER = ROOT / "scripts" / "verify" / "lib" / "hover_index_scan.py"
MARKER = "latka 91 (IMSsensory)"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _script() -> str:
    return VTC.read_text(encoding="utf-8")


def _function(script: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}\(\) \{{[^\n]*\n.*?^\}}\n", script, re.S | re.M)
    assert match, name
    return match.group(0)


def _helper(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HELPER), *args], capture_output=True, text=True, timeout=60
    )


# ── helper: probe judgement ─────────────────────────────────────────────────

WATCHED = {"color": "rgb(230, 0, 0)", "opacity": "1"}
NODE_STYLE = {"color": "rgb(230, 0, 0)", "content": "none"}


def _node(before_color: str = "rgb(230, 0, 0)") -> dict:
    return {"self": dict(NODE_STYLE), "before": dict(NODE_STYLE, color=before_color), "after": dict(NODE_STYLE)}


def _probe_files(tmp_path: Path, index: int = 0, *, hover_watched: dict | None = None,
                 hover_before: str = "rgb(230, 0, 0)", **proof_overrides) -> list[str]:
    rect = {"found": True, "matchIndex": index, "state": {"watchedStyle": dict(WATCHED)}}
    proof = {"pointerObserved": True, "rafObserved": True, "done": True,
             "stableHoverRafCount": 15, "changedStyleKeys": []}
    receipt = {"found": True, "selector": ".footer__menu a", "matchIndex": index,
               "hovered": True, "pointerReachable": True,
               "state": {"watchedStyle": dict(hover_watched or WATCHED)}, "hoverProof": proof}
    for key, value in proof_overrides.items():
        if key in ("hovered", "pointerReachable", "found"):
            receipt[key] = value
        else:
            proof[key] = value
    rest = {"found": True, "hovered": False, "action": _node(), "measurement": _node()}
    hover = {"found": True, "hovered": True, "action": _node(), "measurement": _node(hover_before)}
    paths = []
    for name, value in (("rect", rect), ("rest", rest), ("hover", receipt), ("state", hover)):
        path = tmp_path / f"{index}-{name}.json"
        # agent-browser wraps eval results as a JSON string; the helper unwraps it.
        path.write_text(json.dumps(json.dumps(value)), encoding="utf-8")
        paths.append(str(path))
    return paths


def _probe(tmp_path: Path, index: int = 0, reached: str = "1", **kwargs) -> dict:
    rect, rest, receipt, state = _probe_files(tmp_path, index, **kwargs)
    proc = _helper("probe", str(index), reached, rect, rest, receipt, state)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_probe_with_complete_proof_and_no_change_is_reached_and_inert(tmp_path: Path) -> None:
    value = _probe(tmp_path)
    assert value == {"index": 0, "reached": True, "changed": False, "changedKeys": []}


def test_probe_sees_watched_style_and_pseudo_element_changes(tmp_path: Path) -> None:
    watched = _probe(tmp_path, hover_watched=dict(WATCHED, color="rgb(255, 255, 255)"))
    assert watched["changed"] is True and "watchedStyle.color" in watched["changedKeys"]
    pseudo = _probe(tmp_path, index=1, hover_before="rgb(0, 0, 0)")
    assert pseudo["changed"] is True and pseudo["changedKeys"] == ["measurement.before.color"]
    proof = _probe(tmp_path, index=2, changedStyleKeys=["opacity"])
    assert proof["changedKeys"] == ["hoverProof.opacity"]


@pytest.mark.parametrize(
    "override",
    [
        {"pointerReachable": False},
        {"hovered": False},
        {"pointerObserved": False},
        {"rafObserved": False},
        {"done": False},
        {"stableHoverRafCount": 1},
    ],
    ids=lambda o: next(iter(o)),
)
def test_probe_without_complete_pointer_proof_is_not_reached(tmp_path: Path, override: dict) -> None:
    value = _probe(tmp_path, **override)
    assert value["reached"] is False and value["changed"] is None, value


def test_probe_with_failed_shell_step_or_other_match_is_not_reached(tmp_path: Path) -> None:
    assert _probe(tmp_path, reached="0")["reached"] is False
    rect, rest, receipt, state = _probe_files(tmp_path, 3)
    proc = _helper("probe", "4", "1", rect, rest, receipt, state)
    assert json.loads(proc.stdout)["reached"] is False


# ── helper: decision ────────────────────────────────────────────────────────


def _side(tmp_path: Path, name: str, rendered: list[int], probes: list[dict]) -> str:
    rendered_p = tmp_path / f"{name}-rendered.json"
    rendered_p.write_text(json.dumps(json.dumps({"matchCount": len(rendered), "rendered": rendered})))
    probes_p = tmp_path / f"{name}-probes.jsonl"
    probes_p.write_text("".join(json.dumps(p) + "\n" for p in probes))
    proc = _helper("summarize", name, str(rendered_p), str(probes_p))
    assert proc.returncode == 0, proc.stderr
    out = tmp_path / f"{name}.json"
    out.write_text(proc.stdout)
    return str(out)


def _p(index: int, changed: bool | None = False, reached: bool = True) -> dict:
    return {"index": index, "reached": reached, "changed": changed if reached else None}


def _decide(tmp_path: Path, ref: str, impl: str = "", recorded: str = "0") -> tuple[str, Path]:
    out = tmp_path / "out"
    proc = _helper("decide", ref, impl, recorded, "author-rule", str(out))
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip(), out


def test_decide_reruns_the_first_changing_reference_match(tmp_path: Path) -> None:
    ref = _side(tmp_path, "ref", list(range(40)), [_p(0), _p(1), _p(2), _p(3, True)])
    decision, out = _decide(tmp_path, ref)
    assert decision == "rerun 3"
    receipt = json.loads((out / "target-hover-index-scan.json").read_text())
    assert receipt["decision"] == "rerun" and receipt["matchIndex"] == 3
    assert not (out / "target-hover-inert.json").exists()


def test_decide_change_on_the_recorded_match_stays_unmeasurable(tmp_path: Path) -> None:
    ref = _side(tmp_path, "ref", [0, 1], [_p(0, True)])
    assert _decide(tmp_path, ref, recorded="0")[0] == "unmeasurable"


def test_decide_unreached_reference_match_before_a_change_is_unmeasurable(tmp_path: Path) -> None:
    ref = _side(tmp_path, "ref", list(range(6)), [_p(0), _p(1, reached=False)])
    assert _decide(tmp_path, ref)[0] == "unmeasurable"


def test_decide_inert_reference_asks_for_the_impl_scan(tmp_path: Path) -> None:
    ref = _side(tmp_path, "ref", list(range(6)), [_p(i) for i in range(6)])
    assert _decide(tmp_path, ref)[0] == "scan-impl"
    partial = _side(tmp_path, "ref2", list(range(6)), [_p(i) for i in range(5)])
    assert _decide(tmp_path, partial)[0] == "unmeasurable"
    empty = _side(tmp_path, "ref3", [], [])
    assert _decide(tmp_path, empty)[0] == "unmeasurable"


def test_decide_inert_both_writes_a_valid_receipt(tmp_path: Path) -> None:
    ref = _side(tmp_path, "ref", list(range(6)), [_p(i) for i in range(6)])
    impl = _side(tmp_path, "impl", list(range(6)), [_p(i) for i in range(6)])
    decision, out = _decide(tmp_path, ref, impl)
    assert decision == "inert-both"
    inert = out / "target-hover-inert.json"
    payload = json.loads(inert.read_text())
    assert payload["classification"] == "inert-both"
    assert payload["countsAs"] == "neither transition PASS nor UNMEASURABLE"
    assert payload["reference"]["reachedCount"] == payload["implementation"]["reachedCount"] == 6
    assert _helper("validate-inert", str(inert)).returncode == 0


def test_decide_impl_hover_against_an_inert_reference_fails(tmp_path: Path) -> None:
    ref = _side(tmp_path, "ref", list(range(6)), [_p(i) for i in range(6)])
    impl = _side(tmp_path, "impl", list(range(6)), [_p(0), _p(1), _p(2), _p(3), _p(4, True), _p(5, reached=False)])
    decision, out = _decide(tmp_path, ref, impl)
    assert decision == "fail 4"
    assert not (out / "target-hover-inert.json").exists()


@pytest.mark.parametrize(
    "impl_rendered, impl_probes",
    [
        (list(range(6)), [_p(0), _p(1), _p(2, reached=False), _p(3), _p(4), _p(5)]),
        (list(range(5)), [_p(i) for i in range(5)]),
        (list(range(6)), [_p(i) for i in range(4)]),
    ],
    ids=["impl-unreached", "count-mismatch", "impl-incomplete"],
)
def test_decide_never_calls_inert_both_without_full_proof(
    tmp_path: Path, impl_rendered: list[int], impl_probes: list[dict]
) -> None:
    ref = _side(tmp_path, "ref", list(range(6)), [_p(i) for i in range(6)])
    impl = _side(tmp_path, "impl", impl_rendered, impl_probes)
    decision, out = _decide(tmp_path, ref, impl)
    assert decision == "unmeasurable"
    assert not (out / "target-hover-inert.json").exists()


def test_validate_inert_rejects_incomplete_receipts(tmp_path: Path) -> None:
    good = {
        "classification": "inert-both", "renderedCount": 6,
        "reference": {"renderedCount": 6, "reachedCount": 6, "changedIndexes": [], "unreachedIndexes": []},
        "implementation": {"renderedCount": 6, "reachedCount": 6, "changedIndexes": [], "unreachedIndexes": []},
    }
    path = tmp_path / "inert.json"
    path.write_text(json.dumps(good))
    assert _helper("validate-inert", str(path)).returncode == 0
    for mutate in (
        lambda v: v["implementation"].update(reachedCount=5),
        lambda v: v["implementation"].update(changedIndexes=[2]),
        lambda v: v["reference"].update(unreachedIndexes=[1]),
        lambda v: v.update(classification="clean"),
        lambda v: v.update(renderedCount=0),
    ):
        bad = json.loads(json.dumps(good))
        mutate(bad)
        path.write_text(json.dumps(bad))
        assert _helper("validate-inert", str(path)).returncode == 1, bad
    assert _helper("validate-inert", str(tmp_path / "missing.json")).returncode == 1


def test_style_quiet(tmp_path: Path) -> None:
    rect, _rest, receipt, _state = _probe_files(tmp_path)
    assert _helper("style-quiet", rect, receipt).returncode == 0
    rect2, _r, receipt2, _s = _probe_files(tmp_path, 1, hover_watched=dict(WATCHED, color="red"))
    assert _helper("style-quiet", rect2, receipt2).returncode == 1


# ── shell: scan orchestration and resolve, stubbed browser steps ────────────

STUB = r"""
import json, os, sys
sc = json.loads(os.environ["L91_SCENARIO"])
log = os.environ["L91_LOG"]
cmd = sys.argv[1]
def side_of(session):
    return "impl" if session.endswith("-l91impl") else "ref"
def save(path, value):
    open(path, "w").write(json.dumps(json.dumps(value)))
def entry(side, index):
    return sc[side]["matches"].get(str(index), {})
def load(path):
    v = json.loads(open(path).read())
    while isinstance(v, str):
        v = json.loads(v)
    return v
if cmd == "rendered":
    session, out = sys.argv[2], sys.argv[3]
    side = side_of(session)
    open(log, "a").write(f"{side} rendered\n")
    save(out, {"matchCount": sc[side]["count"], "rendered": sc[side]["rendered"]})
elif cmd == "capture":
    session, out, index = sys.argv[2], sys.argv[3], sys.argv[4]
    side = side_of(session)
    open(log, "a").write(f"{side} capture {index!r}\n")
    if index == "":
        save(out, {"found": True, "matchIndex": 0, "state": {"watchedStyle": {"color": "a"}}})
    elif entry(side, index).get("capture", True):
        save(out, {"found": True, "matchIndex": int(index), "state": {"watchedStyle": {"color": "a"}}})
    else:
        save(out, {"found": False})
        sys.exit(1)
elif cmd == "hover":
    session, rect, out = sys.argv[2], sys.argv[3], sys.argv[4]
    side = side_of(session)
    index = load(rect)["matchIndex"]
    e = entry(side, index)
    open(log, "a").write(f"{side} hover {index}\n")
    color = "b" if e.get("change") == "watched" else "a"
    save(out, {"found": True, "selector": "s", "matchIndex": index, "hovered": True,
               "pointerReachable": e.get("reach", True),
               "state": {"watchedStyle": {"color": color}},
               "hoverProof": {"pointerObserved": True, "rafObserved": True, "done": True,
                              "stableHoverRafCount": 15, "changedStyleKeys": []}})
    if not e.get("reach", True):
        sys.exit(2)
elif cmd == "snap":
    session, rect, out = sys.argv[2], sys.argv[3], sys.argv[4]
    side = side_of(session)
    index = load(rect)["matchIndex"]
    hovered = out.endswith("-hover-state.json")
    before = "x" if hovered and entry(side, index).get("change") == "before" else "n"
    node = {"self": {"color": "a"}, "before": {"color": before}, "after": {"color": "n"}}
    save(out, {"found": True, "hovered": hovered, "action": node, "measurement": node})
"""

SHELL_STUBS = r"""
agent-browser() { printf 'ab %s\n' "$*" >> "$L91_LOG"; [ -z "${L91_AB_FAIL:-}" ]; }
sleep() { :; }
freeze_videos() { :; }
mask_dynamic_selectors() { :; }
_latka89_fresh_daemon() { :; }
_latka91_rendered_indexes() { python3 "$L91_STUB" rendered "$1" "$2"; }
capture_target_roi() { python3 "$L91_STUB" capture "$1" "$4" "${5:-}"; }
restore_visible_target_rect() { return 0; }
_latka91_state_snapshot() { python3 "$L91_STUB" snap "$1" "$2" "$3"; }
hover_visible_target() { python3 "$L91_STUB" hover "$1" "$4" "$5"; }
_latka91_rerun() { echo "RERUN $1"; exit 77; }
cleanup_browsers() { :; }
"""


def _scenario(ref: dict, impl: dict | None = None) -> dict:
    def side(spec: dict) -> dict:
        return {"count": spec.get("count", len(spec["rendered"])), "rendered": spec["rendered"],
                "matches": {str(k): v for k, v in spec.get("matches", {}).items()}}
    return {"ref": side(ref), "impl": side(impl or {"rendered": []})}


def _run_resolve(tmp_path: Path, scenario: dict, *, flag: str = "1", rerun_env: str = "",
                 recorded: int = 0, trigger: str = "author-rule",
                 ab_fail: bool = False) -> tuple[int, str, list[str], Path]:
    script = _script()
    out_dir = tmp_path / "out"
    (out_dir / "ref-video").mkdir(parents=True)
    (out_dir / "ref-video" / "target-rect.raw.json").write_text(
        json.dumps(json.dumps({"found": True, "matchIndex": recorded})))
    stub = tmp_path / "stub.py"
    stub.write_text(STUB, encoding="utf-8")
    log = tmp_path / "log.txt"
    log.write_text("")
    body = "\n".join([
        "set -euo pipefail",
        _function(script, "target_match_index_from_rect"),
        _function(script, "_latka91_scan_side"),
        _function(script, "_latka91_index_scan_eligible"),
        _function(script, "_latka91_resolve"),
        SHELL_STUBS,
        f'OUT_DIR="{out_dir}"; SESSION=sess; ORIG_URL=https://ref; IMPL_URL=https://impl',
        'ACTION="hover:.footer__menu a"; TARGET_ROI_SELECTOR=".footer__menu a"',
        'TARGET_MEASURE_SELECTOR="$TARGET_ROI_SELECTOR"',
        'TARGET_ROI_REF_RAW="$OUT_DIR/ref-video/target-rect.raw.json"',
        f'HOVER_INDEX_SCAN_HELPER="{HELPER}"; LATKA91_HOVER_SETTLE=0; PRE_ACTION_WAIT=0',
        "VIEW_W=1440; VIEW_H=900; RED=''; NC=''",
        f"_latka91_resolve {trigger}",
        "echo FELL-THROUGH; exit 2",
    ])
    env = dict(os.environ)
    env.pop("VIDEO_COMPARE_LATKA91_RERUN", None)
    env.pop("UI_CLONE_VMC_SKIP_RECORD", None)
    env.update(L91_SCENARIO=json.dumps(scenario), L91_LOG=str(log), L91_STUB=str(stub),
               VIDEO_COMPARE_HOVER_INDEX_SCAN=flag)
    if rerun_env:
        env["VIDEO_COMPARE_LATKA91_RERUN"] = rerun_env
    if ab_fail:
        env["L91_AB_FAIL"] = "1"
    proc = subprocess.run(["bash", "-c", body], env=env, capture_output=True, text=True, timeout=120)
    return proc.returncode, proc.stdout + proc.stderr, log.read_text().splitlines(), out_dir


FOOTER_40 = {"rendered": list(range(40))}


def test_resolve_reruns_with_the_first_changing_reference_match(tmp_path: Path) -> None:
    ref = dict(FOOTER_40, matches={7: {"change": "watched"}, 9: {"change": "before"}})
    code, output, log, out = _run_resolve(tmp_path, _scenario(ref))
    assert code == 77 and "RERUN 7" in output, output
    # every match before the first change was probed with its own forced index, then the scan stopped
    assert [line for line in log if line.startswith("ref capture")] == [f"ref capture '{i}'" for i in range(8)]
    assert not any(line.startswith("impl") for line in log)
    receipt = json.loads((out / "target-hover-index-scan.json").read_text())
    assert receipt["decision"] == "rerun" and receipt["matchIndex"] == 7
    assert receipt["reference"]["changedIndexes"] == [7]


def test_resolve_pseudo_element_change_is_a_change(tmp_path: Path) -> None:
    ref = {"rendered": list(range(6)), "matches": {2: {"change": "before"}}}
    code, output, _log, _out = _run_resolve(tmp_path, _scenario(ref))
    assert code == 77 and "RERUN 2" in output, output


def test_resolve_inert_both_exits_4_with_receipt(tmp_path: Path) -> None:
    menu = {"rendered": list(range(6))}
    code, output, log, out = _run_resolve(tmp_path, _scenario(menu, menu))
    assert code == 4, output
    assert "INERT-BOTH" in output and "FELL-THROUGH" not in output
    assert [line for line in log if line.startswith("impl hover")] == [f"impl hover {i}" for i in range(6)]
    assert _helper("validate-inert", str(out / "target-hover-inert.json")).returncode == 0
    assert {line.split()[-1] for line in log if line.startswith("ab ")} >= {"close"}


def test_resolve_impl_hover_against_inert_reference_fails(tmp_path: Path) -> None:
    menu = {"rendered": list(range(6))}
    impl = {"rendered": list(range(6)), "matches": {5: {"change": "watched"}}}
    code, output, _log, out = _run_resolve(tmp_path, _scenario(menu, impl))
    assert code == 1, output
    assert "implementation hover changes match 5" in output
    assert not (out / "target-hover-inert.json").exists()


@pytest.mark.parametrize(
    "ref, impl",
    [
        ({"rendered": list(range(6)), "matches": {1: {"reach": False}}}, None),
        ({"rendered": list(range(6)), "matches": {1: {"capture": False}}}, None),
        ({"rendered": list(range(6))}, {"rendered": list(range(6)), "matches": {3: {"reach": False}}}),
        ({"rendered": list(range(6))}, {"rendered": list(range(5))}),
        ({"rendered": []}, None),
    ],
    ids=["ref-unreached", "ref-capture-failed", "impl-unreached", "impl-count", "ref-none-rendered"],
)
def test_resolve_without_full_proof_falls_through_to_unmeasurable(
    tmp_path: Path, ref: dict, impl: dict | None
) -> None:
    code, output, _log, out = _run_resolve(tmp_path, _scenario(ref, impl))
    assert code == 2 and "FELL-THROUGH" in output, output
    assert not (out / "target-hover-inert.json").exists()
    assert json.loads((out / "target-hover-index-scan.json").read_text())["decision"] == "unmeasurable"


def test_failing_browser_steps_do_not_abort_the_comparator(tmp_path: Path) -> None:
    # set -euo pipefail is on in the comparator: a failed open/viewport/close
    # must not turn into exit 1 (which the gate reads as a divergence).
    menu = {"rendered": list(range(6))}
    code, output, log, _out = _run_resolve(tmp_path, _scenario(menu, menu), ab_fail=True)
    assert code == 4, output
    assert any(" open " in line for line in log)


@pytest.mark.parametrize("flag, rerun", [("0", ""), ("", ""), ("1", "1")], ids=["off", "unset", "rerun-guard"])
def test_resolve_is_a_no_op_unless_enabled_and_not_a_rerun(tmp_path: Path, flag: str, rerun: str) -> None:
    menu = {"rendered": list(range(6))}
    code, output, log, out = _run_resolve(tmp_path, _scenario(menu, menu), flag=flag, rerun_env=rerun)
    assert code == 2 and "FELL-THROUGH" in output, output
    assert log == []
    assert not (out / "target-hover-index-scan.json").exists()


# ── node: the scan JS against a fake DOM ────────────────────────────────────

HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const sc = JSON.parse(process.env.L91_DOM);
const code = fs.readFileSync(process.argv[2], 'utf8');
const g = {};
g.window = g;
g.innerWidth = 1440; g.innerHeight = 900;
const els = sc.elements.map((spec, i) => ({
  spec, tagName: 'A', classList: [], parentElement: null,
  getBoundingClientRect() { return { x: 0, y: 10 * i, width: spec.width === undefined ? 80 : spec.width, height: 20 }; },
  contains(o) { return o === this; },
  matches(q) { return q === ':hover' ? Boolean(sc.hovered && spec.hoverable) : false; }
}));
const base = { display: 'block', visibility: 'visible', opacity: '1', pointerEvents: 'auto', color: 'rgb(230, 0, 0)', content: 'none' };
g.getComputedStyle = (el, pseudo) => {
  const spec = el.spec;
  const style = Object.assign({}, base, spec.style || {});
  const part = pseudo === '::before' ? 'before' : (pseudo === '::after' ? 'after' : 'self');
  const hover = sc.hovered && spec.hoverable ? ((spec.hover || {})[part] || {}) : {};
  return Object.assign(style, hover);
};
g.document = { querySelectorAll(sel) { return sel === sc.selector ? els.slice() : []; } };
const ctx = vm.createContext(g);
const out = vm.runInContext(code, ctx);
process.stdout.write(JSON.stringify(out));
"""


def _dom_run(tmp_path: Path, func: str, dom: dict, *args: str) -> dict:
    script = _script()
    harness = tmp_path / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    body = "\n".join([
        _function(script, "_latka91_state_js"),
        _function(script, func),
        'agent-browser() { if [ "$3" = eval ]; then printf "%s" "$4" > "$L91_JS"; node "$L91_HARNESS" "$L91_JS"; return $?; fi; return 0; }',
        f'TARGET_ROI_SELECTOR="{dom["selector"]}"; TARGET_MEASURE_SELECTOR="$TARGET_ROI_SELECTOR"',
        f'{func} "$@"',
    ])
    env = dict(os.environ, L91_DOM=json.dumps(dom), L91_JS=str(tmp_path / "eval.js"), L91_HARNESS=str(harness))
    out = tmp_path / f"{func}.json"
    proc = subprocess.run(["bash", "-c", body, "x", "sess", *args, str(out)], env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    value = json.loads(out.read_text())
    while isinstance(value, str):
        value = json.loads(value)
    return value


@needs_node
def test_rendered_indexes_skip_hidden_and_pointer_inert_matches(tmp_path: Path) -> None:
    dom = {"selector": ".footer__menu a", "elements": [
        {}, {"style": {"display": "none"}}, {"style": {"pointerEvents": "none"}}, {"width": 0}, {},
    ]}
    value = _dom_run(tmp_path, "_latka91_rendered_indexes", dom)
    assert value == {"matchCount": 5, "measurementMatchCount": 5, "rendered": [0, 4]}


@needs_node
def test_state_snapshot_reads_own_and_pseudo_styles(tmp_path: Path) -> None:
    dom = {"selector": ".footer__menu a", "hovered": True, "elements": [
        {}, {"hoverable": True, "hover": {"before": {"color": "rgb(0, 0, 0)"}}},
    ]}
    rect = tmp_path / "rect.json"
    rect.write_text(json.dumps(json.dumps({"found": True, "matchIndex": 1, "measurementMatchIndex": 1})))
    value = _dom_run(tmp_path, "_latka91_state_snapshot", dom, str(rect))
    assert value["found"] is True and value["hovered"] is True and value["matchIndex"] == 1
    assert value["measurement"]["before"]["color"] == "rgb(0, 0, 0)"
    assert value["measurement"]["self"]["color"] == "rgb(230, 0, 0)"
    assert value["action"]["after"]["content"] == "none"


# ── static wiring ───────────────────────────────────────────────────────────


def test_quiet_receipt_rm_precedes_the_author_rule_and_resolve_precedes_its_exit() -> None:
    script = _script()
    author = script.index("reference selector interaction produced no visible target-local change")
    rm_quiet = script.index('rm -f "$OUT_DIR/target-hover-quiet.json"')
    assert script.count('rm -f "$OUT_DIR/target-hover-quiet.json"') == 1
    assert rm_quiet < author
    block = script[script.rindex('if [ "$TARGET_REF_FC" -eq 1 ]', 0, author):author]
    assert "_latka91_resolve author-rule" in block
    quiet = script.index("UNMEASURABLE: hover produced no target-local motion on either side")
    quiet_block = script[script.rindex('if [ "$L88_BOTH_QUIET" = "1" ]', 0, quiet):quiet]
    assert "style-quiet" in quiet_block and "_latka91_resolve latka88-both-quiet" in quiet_block


def test_reference_capture_takes_the_rerun_index_and_impl_stays_forced() -> None:
    script = _script()
    assert ('"${SESSION}-orig" "$TARGET_ROI_SELECTOR" "$TARGET_MEASURE_SELECTOR" "$TARGET_ROI_REF_RAW" \\\n'
            '        "${VIDEO_COMPARE_REF_MATCH_INDEX:-}"; then') in script
    assert ('"$TARGET_ROI_IMPL_RAW" "$TARGET_ROI_FORCED_MATCH_INDEX" "$TARGET_ROI_FORCED_SCROLL_Y" '
            '"$TARGET_ROI_FORCED_MEASUREMENT_INDEX"') in script
    rerun = _function(script, "_latka91_rerun")
    assert 'VIDEO_COMPARE_LATKA91_RERUN=1 VIDEO_COMPARE_REF_MATCH_INDEX="$1"' in rerun
    assert 'bash "$LATKA91_SELF" "${LATKA91_ARGV[@]}"' in rerun
    assert "trap - EXIT" in rerun and rerun.index("cleanup_browsers") < rerun.index("trap - EXIT")
    scan = _function(script, "_latka91_scan_side")
    assert '"$rect" "$index" "" ""' in scan


def test_scan_js_is_safe_inside_double_quoted_eval_and_markers() -> None:
    script = _script()
    for name in ("_latka91_state_js", "_latka91_rendered_indexes", "_latka91_state_snapshot"):
        fn = _function(script, name)
        if name == "_latka91_state_js":
            js = fn
        else:
            js = fn.split('eval "(() => {', 1)[1].split('})()" >', 1)[0]
        js = re.sub(r"\$\(_latka91_state_js\)|\$(selector_json|measure_selector_json|match_index|measurement_match_index)\b", "", js)
        assert '"' not in js.replace('cat <<\'JS\'', ''), name
        assert "`" not in js and "$" not in js, name
    assert script.count("Modified by IMSsensory (fork): " + MARKER) >= 8
    hsc = HSC.read_text(encoding="utf-8")
    assert hsc.count("Modified by IMSsensory (fork): " + MARKER) >= 6


# ── regression: a target with reference motion goes exactly as before ──────


@needs_node
def test_forced_scan_index_without_scroll_selects_that_match(tmp_path: Path) -> None:
    """The scan (and the re-run reference) calls the real capture_target_roi with
    a forced index and no forced scroll; it must land on exactly that match."""
    harness_src = (ROOT / "tests" / "test_latka90_symmetric_lazy_settle.py").read_text(encoding="utf-8")
    harness = harness_src.split('HARNESS = r"""', 1)[1].split('"""', 1)[0]
    (tmp_path / "h.js").write_text(harness, encoding="utf-8")
    script = _script()
    body = "\n".join([
        _function(script, "hover_state_snapshot_js"),
        _function(script, "target_center_from_rect"),
        _function(script, "capture_target_roi"),
        "sleep() { :; }",
        'agent-browser() { if [ "$3" = eval ]; then printf "%s" "$4" > "$LATKA90_JS"; node "$LATKA90_HARNESS" "$LATKA90_JS"; return $?; fi; return 0; }',
        "VIEW_W=1440; VIEW_H=900",
        'capture_target_roi "$@"',
    ])
    targets = [{"top": 3000 + 40 * i, "height": 20, "left": 100, "width": 80} for i in range(40)]
    scenario = {"selector": ".footer__menu a", "docHeight": 9169, "growth": 0, "images": 0,
                "loadMs": 0, "targets": targets}
    results = {}
    for forced in ("", "0", "23", "39"):
        out = tmp_path / f"r{forced or 'none'}.json"
        env = dict(os.environ, LATKA90_SCENARIO=json.dumps(scenario), LATKA90_JS=str(tmp_path / "e.js"),
                   LATKA90_HARNESS=str(tmp_path / "h.js"), LATKA90_LOG=str(tmp_path / "l.json"))
        proc = subprocess.run(["bash", "-c", body, "c", "sess", scenario["selector"], "", str(out), forced],
                              env=env, capture_output=True, text=True, timeout=120)
        value = json.loads(out.read_text())
        while isinstance(value, str):
            value = json.loads(value)
        results[forced] = value
        assert value["found"] is True, (forced, value, proc.stderr)
    assert results["23"]["matchIndex"] == 23 and results["39"]["matchIndex"] == 39
    assert results["0"]["matchIndex"] == 0
    # unforced (every run without the scan) keeps the old complexity/index choice
    assert results[""]["matchIndex"] == 0 and results[""]["fallbackReason"] is None


def _preimage_vtc() -> str | None:
    # 01d69eb = the fork HEAD this patch was written against (latka 89b).
    proc = subprocess.run(["git", "-C", str(ROOT), "show", "01d69eb:scripts/verify/video-transition-compare.sh"],
                          capture_output=True, text=True)
    return proc.stdout if proc.returncode == 0 else None


def test_patch_touches_no_line_outside_the_marked_hunks() -> None:
    """Every removed preimage line is one of the two moved/changed lines; the
    motion path (recording, extraction, verdict) is otherwise byte-identical."""
    pre = _preimage_vtc()
    if pre is None:
        pytest.skip("preimage not reachable through git in this tree")
    import difflib
    removed = [line[1:] for line in difflib.unified_diff(pre.splitlines(), _script().splitlines(), lineterm="", n=0)
               if line.startswith("-") and not line.startswith("---")]
    assert sorted(removed) == sorted([
        'rm -f "$OUT_DIR/target-hover-quiet.json" 2>/dev/null || true',
        '        "${SESSION}-orig" "$TARGET_ROI_SELECTOR" "$TARGET_MEASURE_SELECTOR" "$TARGET_ROI_REF_RAW"; then',
    ]), removed


# ── hover-state-compare: inert-both counter ─────────────────────────────────

AB_STUB = r"""#!/usr/bin/env bash
for arg in "$@"; do
  case "$arg" in
    *"atob('"*)
      python3 - "$arg" <<'EOPY'
import base64, json, re, sys
m = re.search(r"atob\('([^']*)'\)", sys.argv[1])
sels = json.loads(base64.b64decode(m.group(1))) if m else []
print(json.dumps(json.dumps({s: "rendered" for s in sels})))
EOPY
      exit 0
      ;;
  esac
done
exit 0
"""

INERT_JSON = json.dumps({
    "classification": "inert-both", "renderedCount": 6,
    "reference": {"renderedCount": 6, "reachedCount": 6, "changedIndexes": [], "unreachedIndexes": []},
    "implementation": {"renderedCount": 6, "reachedCount": 6, "changedIndexes": [], "unreachedIndexes": []},
})


def _run_gate(tmp_path: Path, compare_body: str, targets: list[str]) -> tuple[str, int, list[str]]:
    plugin_root = tmp_path / "plugin"
    verify = plugin_root / "scripts" / "verify"
    (verify / "lib").mkdir(parents=True)
    shutil.copy(HELPER, verify / "lib" / "hover_index_scan.py")
    invocations = tmp_path / "inv.txt"
    invocations.write_text("")
    compare = verify / "video-transition-compare.sh"
    compare.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s|%s\\n" "${VIDEO_COMPARE_HOVER_INDEX_SCAN-unset}" "$5" >> "$INV"\n' + compare_body,
        encoding="utf-8")
    compare.chmod(0o755)
    cleanup = verify / "cleanup-sessions.sh"
    cleanup.write_text("#!/usr/bin/env bash\nexit 0\n")
    cleanup.chmod(0o755)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "agent-browser").write_text(AB_STUB)
    (fake_bin / "agent-browser").chmod(0o755)
    (fake_bin / "sleep").write_text("#!/usr/bin/env bash\nexit 0\n")
    (fake_bin / "sleep").chmod(0o755)
    (tmp_path / "tmp").mkdir()
    ref = tmp_path / "ref"
    ref.mkdir()
    rules = [{"selector": f"{t}:hover", "activation": t, "affected": t} for t in targets]
    (ref / "hover-css-rules.json").write_text(json.dumps({"rules": rules}))
    (ref / "regions.json").write_text(json.dumps({"regions": []}))
    env = {k: v for k, v in os.environ.items()
           if k not in {"VIEWPORTS", "MAX_HOVER_TARGETS", "VIDEO_COMPARE_HOVER_INDEX_SCAN"}}
    env.update(PLUGIN_ROOT=str(plugin_root), INV=str(invocations),
               PATH=f"{fake_bin}{os.pathsep}{os.environ['PATH']}", TMPDIR=str(tmp_path / "tmp"),
               L91_INERT=INERT_JSON)
    proc = subprocess.run(["bash", str(HSC), "https://ref.example", "https://impl.example", "l91", str(ref)],
                          capture_output=True, text=True, timeout=240, env=env, stdin=subprocess.DEVNULL)
    result_path = ref / "transitions" / "hover-state-result.txt"
    result = result_path.read_text(encoding="utf-8") if result_path.exists() else proc.stdout + proc.stderr
    return result, proc.returncode, invocations.read_text().splitlines()


GATE_TARGETS = [".alpha-link", ".footer__menu a", ".gamma-card"]
INERT_BODY = (
    'case "$5" in *".footer__menu a") printf "%s" "$L91_INERT" > "$4/target-hover-inert.json"; exit 4 ;; esac\n'
    "exit 0\n"
)


def test_gate_counts_inert_both_apart_from_measured_and_unmeasurable(tmp_path: Path) -> None:
    result, code, inv = _run_gate(tmp_path, INERT_BODY, GATE_TARGETS)
    assert sorted(inv) == sorted(f"1|hover:{t}" for t in GATE_TARGETS), inv
    assert re.search(r"^◌ \.footer__menu a inert-both \[", result, re.M), result
    assert "# coverage: measured=2 failed=0 unmeasurable=0 " in result, result
    assert "# hover-inert-both: count=1 (not measured transitions, not unmeasurable)" in result
    assert "✅ all 2 measured hover target-run(s) within SSIM threshold" in result
    assert "footer__menu a clean" not in result
    assert code == 0, result


def test_gate_rejects_exit_4_without_a_valid_receipt(tmp_path: Path) -> None:
    body = 'case "$5" in *".footer__menu a") exit 4 ;; esac\nexit 0\n'
    result, code, _inv = _run_gate(tmp_path, body, GATE_TARGETS)
    assert "comparator reported inert-both without a valid target-hover-inert.json" in result, result
    assert "# coverage: measured=3 failed=0 unmeasurable=1 " in result, result
    assert "# hover-inert-both" not in result
    assert code == 2


def test_gate_with_only_inert_targets_measured_nothing(tmp_path: Path) -> None:
    body = 'printf "%s" "$L91_INERT" > "$4/target-hover-inert.json"; exit 4\n'
    result, code, _inv = _run_gate(tmp_path, body, [".footer__menu a"])
    assert "# coverage: measured=0 failed=0 unmeasurable=0 " in result, result
    assert "⚠️ 0 measured hover target-runs; all 1 target(s) inert-both" in result
    assert code == 2


def test_gate_without_inert_targets_prints_exactly_as_before(tmp_path: Path) -> None:
    result, code, inv = _run_gate(tmp_path, "exit 0\n", GATE_TARGETS)
    assert "# coverage: measured=3 failed=0 unmeasurable=0 " in result, result
    assert "hover-inert-both" not in result and "◌" not in result
    assert "✅ all 3 measured hover target-run(s) within SSIM threshold" in result
    assert code == 0


def test_gate_sets_the_scan_switch_for_synth_hover_css_only() -> None:
    hsc = HSC.read_text(encoding="utf-8")
    block = hsc.split('    [ -z "$SELECTOR" ] && continue\n', 1)[1].split("AFFECTED_SELECTOR=", 1)[0]
    assert 'if [ "$TTYPE" = "synth-hover-css" ]; then\n      export VIDEO_COMPARE_HOVER_INDEX_SCAN=1' in block
    assert "export VIDEO_COMPARE_HOVER_INDEX_SCAN=0" in block
    after = hsc.split('  done 3< "$VP_TARGETS"\ndone\n', 1)[1]
    assert after.index("unset VIDEO_COMPARE_HOVER_INDEX_SCAN") < after.index("hover_fallback_has_unmeasured_entries()")
