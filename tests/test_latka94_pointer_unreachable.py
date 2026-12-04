"""Regression (latka 94, fork IMSsensory): pointer-unreachable hover targets.

es46: `.header__skip` (synth-hover-css) has 1 rendered match on each side, a
1x1 px absolute link at (-1000, -1000) of the document; a `:hover, :focus,
:active` rule moves it to (0, 0). The comparator found no visible match after
scrollIntoView, the sweep and the probe, both attempts ended UNMEASURABLE, and
the gate could never pass. Decision (Codex consultation B, joint with the
operator, fail-closed):

* after a failed selection, both pages' document geometry is measured; every
  rendered match outside D = [0, W] x [0, H] by at least 1 CSS px on both
  sides, stable within 1 px, with the same rendered count, indexes and match
  count, is `pointer-unreachable` (exit 5, target-hover-pointer-unreachable.json,
  own counter in hover-state-compare, neither PASS nor measured);
* one side outside D while the other has a match in D, or a different rendered
  count, is FAIL (exit 1); any missing or unstable proof keeps UNMEASURABLE;
* fixed/sticky, an animated geometry or a scroll-driven timeline void the proof;
* evidence_validation accepts the counter only with one valid receipt per
  terminal line.

No browser is started: the geometry JS runs in node against a fake DOM, the
shell orchestration runs against stubbed browser steps, the gate runs with a
stub comparator. The ten negatives of the consultation are marked N1..N10.
"""

from __future__ import annotations

import difflib
import importlib.util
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
HELPER = ROOT / "scripts" / "verify" / "lib" / "pointer_unreachable.py"
INDEX_HELPER = ROOT / "scripts" / "verify" / "lib" / "hover_index_scan.py"
PREIMAGE_REV = "b86d0d6"
BEGIN = "# >>> latka 94 (IMSsensory)"
END = "# <<< latka 94"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _module():
    spec = importlib.util.spec_from_file_location("_t94_pointer_unreachable", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pu = _module()


def _script() -> str:
    return VTC.read_text(encoding="utf-8")


def _function(script: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}\(\) \{{[^\n]*\n.*?^\}}\n", script, re.S | re.M)
    assert match, name
    return match.group(0)


# ── geometry fixtures ───────────────────────────────────────────────────────

def _rect(left: float, top: float, width: float = 0.998, height: float = 0.998, **extra) -> dict:
    rect = {"left": left, "top": top, "right": left + width, "bottom": top + height,
            "width": width, "height": height, "rendered": True, "pinned": False, "animated": False}
    rect.update(extra)
    return rect


SKIP = _rect(-1000, -1000)


def _geometry(rects: list[dict], *, W: float = 1440.0, H: float = 6000.0, samples: int = 4,
              match_count: int | None = None, mutate=None) -> dict:
    count = len(rects) if match_count is None else match_count
    out = []
    for k in range(samples):
        sample = {"label": f"s{k}", "requestedX": 0, "requestedY": 300 * k, "targetX": 0,
                  "targetY": 300 * k, "scrollX": 0, "scrollY": 300 * k, "settled": True,
                  "W": W, "H": H, "matchCount": count,
                  "rects": [dict(r, index=i) for i, r in enumerate(rects)]}
        if mutate:
            mutate(k, sample)
        out.append(sample)
    return {"schemaVersion": 1, "selector": ".header__skip", "matchCount": count,
            "renderedIndexes": list(range(len(rects))), "samples": out, "error": None}


def _write(path: Path, value) -> str:
    path.write_text(json.dumps(json.dumps(value)), encoding="utf-8")
    return str(path)


def _decide(tmp_path: Path, ref, impl, failed: str = "ref") -> tuple[str, dict]:
    receipt = tmp_path / "receipt.json"
    kind = pu.decide(_write(tmp_path / "ref.json", ref), _write(tmp_path / "impl.json", impl),
                     failed, str(receipt))
    return kind, json.loads(receipt.read_text())


# ── helper: classification and decision ─────────────────────────────────────

def test_header_skip_is_all_unreachable_on_both_sides(tmp_path: Path) -> None:
    side = pu.classify(_geometry([SKIP]))
    assert side["status"] == "all-unreachable", side
    assert side["elements"][0]["position"] == "outside"
    kind, receipt = _decide(tmp_path, _geometry([SKIP]), _geometry([SKIP]))
    assert kind == "pointer-unreachable"
    assert receipt["classification"] == "pointer-unreachable" and receipt["renderedCount"] == 1
    assert pu.validate(str(tmp_path / "receipt.json"))


def test_far_right_and_below_the_document_count_as_outside() -> None:
    assert pu.classify(_geometry([_rect(1441.5, 10, 5, 5)]))["status"] == "all-unreachable"
    assert pu.classify(_geometry([_rect(10, 6001.0, 5, 5)]))["status"] == "all-unreachable"


def test_n1_one_pixel_at_the_origin_is_in_the_document(tmp_path: Path) -> None:
    side = pu.classify(_geometry([_rect(0, 0, 1, 1)]))
    assert side["status"] == "reachable", side
    kind, receipt = _decide(tmp_path, _geometry([_rect(0, 0, 1, 1)]), _geometry([_rect(0, 0, 1, 1)]))
    assert kind.startswith("unmeasurable"), kind
    assert receipt["classification"] == "no-proof"
    assert not pu.validate(str(tmp_path / "receipt.json"))


@pytest.mark.parametrize("rect", [
    _rect(-1.5, 10, 1.0, 1.0),        # right = -0.5
    _rect(10, -1.2, 1.0, 1.0),        # bottom = -0.2
    _rect(1440.5, 10, 4, 4),          # left = W + 0.5
    _rect(10, 6000.9, 4, 4),          # top = H + 0.9
    _rect(-1.0, 10, 1.5, 1.0),        # right = +0.5: touches D by less than 1 px
])
def test_n2_edge_inside_the_one_pixel_band_proves_nothing(tmp_path: Path, rect: dict) -> None:
    side = pu.classify(_geometry([rect]))
    assert side["status"] == "incomplete" and side["reason"] == "boundary-band", side
    kind, _receipt = _decide(tmp_path, _geometry([rect]), _geometry([rect]))
    assert kind == "unmeasurable reference-boundary-band"


def test_n3_clipped_match_inside_the_document_is_not_pointer_unreachable(tmp_path: Path) -> None:
    # overflow:hidden / clip-path only shrink the hit region; the AABB the
    # browser reports stays inside D, so the class never applies.
    clipped = _rect(200, 300, 120, 40)
    assert pu.classify(_geometry([clipped]))["status"] == "reachable"
    kind, _receipt = _decide(tmp_path, _geometry([clipped]), _geometry([clipped]))
    assert kind == "unmeasurable reference-has-a-match-in-the-document"


def test_n4_static_transform_into_the_viewport_is_judged_on_the_transformed_rect(tmp_path: Path) -> None:
    moved = _rect(-1000 + 1100, -1000 + 1080, 0.998, 0.998)   # translate(1100px, 1080px)
    assert pu.classify(_geometry([moved]))["status"] == "reachable"
    kind, _receipt = _decide(tmp_path, _geometry([moved]), _geometry([SKIP]))
    assert kind.startswith("unmeasurable")


@pytest.mark.parametrize("flag,reason", [("pinned", "fixed-or-sticky"), ("animated", "animated-geometry")])
def test_n5_n6_fixed_sticky_or_animated_matches_void_the_proof(tmp_path: Path, flag: str, reason: str) -> None:
    rect = _rect(-1000, -1000, **{flag: True})
    side = pu.classify(_geometry([rect]))
    assert side == {"status": "incomplete", "reason": reason}
    kind, _receipt = _decide(tmp_path, _geometry([rect]), _geometry([SKIP]))
    assert kind == f"unmeasurable reference-{reason}"


def test_n6_scroll_dependent_rect_is_unstable(tmp_path: Path) -> None:
    def drift(k, sample):
        for rect in sample["rects"]:
            rect["left"] -= 2 * k
            rect["right"] -= 2 * k
    side = pu.classify(_geometry([SKIP], mutate=drift))
    assert side == {"status": "incomplete", "reason": "rect-unstable"}


def test_n7_one_reference_match_against_two_implementation_matches_fails(tmp_path: Path) -> None:
    kind, receipt = _decide(tmp_path, _geometry([SKIP]), _geometry([SKIP, _rect(-500, -500)]))
    assert kind == "fail"
    assert receipt["classification"] == "asymmetric" and receipt["reason"] == "rendered-count-differs"
    assert not pu.validate(str(tmp_path / "receipt.json"))


def test_n8_reference_outside_against_implementation_inside_fails(tmp_path: Path) -> None:
    kind, receipt = _decide(tmp_path, _geometry([SKIP]), _geometry([_rect(0, 0, 120, 30)]))
    assert kind == "fail"
    assert receipt["reason"] == "reference-unreachable-implementation-reachable"


def test_n8_implementation_outside_against_a_selected_reference_fails(tmp_path: Path) -> None:
    kind, receipt = _decide(tmp_path, _geometry([_rect(0, 0, 120, 30)]), _geometry([SKIP]), failed="impl")
    assert kind == "fail"
    assert receipt["reason"] == "implementation-unreachable-reference-reachable"


def test_impl_branch_never_classifies_both_sides_unreachable(tmp_path: Path) -> None:
    # The reference was selected in the viewport, so a reference geometry
    # outside D contradicts it: no verdict.
    kind, _receipt = _decide(tmp_path, _geometry([SKIP]), _geometry([SKIP]), failed="impl")
    assert kind == "unmeasurable reference-was-selected-but-measures-unreachable"


def test_match_identity_must_agree(tmp_path: Path) -> None:
    kind, _receipt = _decide(tmp_path, _geometry([SKIP], match_count=2), _geometry([SKIP]))
    assert kind == "unmeasurable match-identity-differs"


@pytest.mark.parametrize("change,reason", [
    (lambda g: g.update(error="SyntaxError: bad selector"), "geometry-error"),
    (lambda g: g.update(matchCount=0), "no-match"),
    (lambda g: g.update(renderedIndexes=[]), "no-rendered-match"),
    (lambda g: g["samples"][1]["rects"][0].update(left=float("nan")), "sample-1-non-finite-rect"),
    (lambda g: g["samples"][0]["rects"][0].update(width=0), "sample-0-zero-size-rect"),
    (lambda g: g["samples"][2]["rects"][0].update(rendered=False), "sample-2-match-not-rendered"),
    (lambda g: g.update(samples=g["samples"][:1]), "too-few-samples"),
    (lambda g: g.update(schemaVersion=2), "geometry-schema"),
])
def test_n9_selector_error_nan_or_zero_size_is_no_proof(change, reason: str) -> None:
    geometry = _geometry([SKIP])
    change(geometry)
    side = pu.classify(json.loads(json.dumps(geometry).replace("NaN", "NaN")))
    assert side == {"status": "incomplete", "reason": reason}


def test_n9_missing_or_unparsable_geometry_is_no_proof(tmp_path: Path) -> None:
    (tmp_path / "bad.json").write_text("not json")
    assert pu.classify(pu._load(str(tmp_path / "bad.json")))["status"] == "incomplete"
    assert pu.classify(pu._load(str(tmp_path / "missing.json")))["status"] == "incomplete"


@pytest.mark.parametrize("field,delta", [("H", 50.0), ("W", 3.0)])
def test_n10_document_size_change_during_settle_is_no_proof(field: str, delta: float) -> None:
    def grow(k, sample):
        sample[field] += delta * k
    side = pu.classify(_geometry([SKIP], mutate=grow))
    assert side == {"status": "incomplete", "reason": "document-size-unstable"}


@pytest.mark.parametrize("change,reason", [
    (lambda s: s.update(settled=False), "scroll-not-settled"),
    (lambda s: s.update(scrollY=s["targetY"] + 40), "scroll-target-missed"),
    (lambda s: s.update(matchCount=2), "match-count-changed"),
    (lambda s: s.update(rects=[]), "rendered-set-changed"),
])
def test_unsettled_or_changing_samples_are_no_proof(change, reason: str) -> None:
    def mutate(k, sample):
        if k == 2:
            change(sample)
    side = pu.classify(_geometry([SKIP], mutate=mutate))
    assert side["status"] == "incomplete" and side["reason"] == f"sample-2-{reason}", side


def test_into_view_samples_have_no_scroll_target() -> None:
    def mutate(k, sample):
        if k == 1:
            sample.update(targetX=None, targetY=None, requestedX=None, requestedY=None, scrollY=777)
    assert pu.classify(_geometry([SKIP], mutate=mutate))["status"] == "all-unreachable"


@pytest.mark.parametrize("tamper", [
    lambda r: r.update(classification="asymmetric"),
    lambda r: r.update(renderedCount=2),
    lambda r: r.update(schemaVersion=2),
    lambda r: r["implementation"]["raw"]["samples"][0]["rects"][0].update(left=10, right=11, top=10, bottom=11),
    lambda r: r["reference"].pop("raw"),
    lambda r: r["implementation"].update(status="all-unreachable", raw=None),
])
def test_validate_reclassifies_the_raw_geometry(tmp_path: Path, tamper) -> None:
    _decide(tmp_path, _geometry([SKIP]), _geometry([SKIP]))
    path = tmp_path / "receipt.json"
    receipt = json.loads(path.read_text())
    tamper(receipt)
    path.write_text(json.dumps(receipt))
    assert not pu.validate(str(path))
    assert not pu.validate(str(tmp_path / "absent.json"))


def test_cli_reason_and_validate(tmp_path: Path) -> None:
    raw = _write(tmp_path / "raw.json", {"found": False, "reason": "no-rendered-match", "matchCount": 1})
    out = subprocess.run([sys.executable, str(HELPER), "reason", raw], capture_output=True, text=True)
    assert out.stdout.strip() == "no-rendered-match"
    found = _write(tmp_path / "found.json", {"found": True, "matchIndex": 0})
    out = subprocess.run([sys.executable, str(HELPER), "reason", found], capture_output=True, text=True)
    assert out.stdout.strip() == ""
    _decide(tmp_path, _geometry([SKIP]), _geometry([SKIP]))
    rc = subprocess.run([sys.executable, str(HELPER), "validate", str(tmp_path / "receipt.json")]).returncode
    assert rc == 0
    rc = subprocess.run([sys.executable, str(HELPER), "validate", str(tmp_path / "ref.json")]).returncode
    assert rc == 1


# ── geometry JS in node against a fake DOM ──────────────────────────────────

HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const sc = JSON.parse(process.env.L94_DOM);
const code = fs.readFileSync(process.argv[2], 'utf8');
const g = {};
g.window = g;
g.innerWidth = 1440; g.innerHeight = 900;
g.scrollX = 0; g.scrollY = 0;
let scrolls = 0;
const docH = () => sc.H + (sc.grow || 0) * scrolls;
const root = { get scrollWidth() { return sc.W; }, get scrollHeight() { return docH(); },
  clientWidth: 1440, clientHeight: 900 };
g.document = { documentElement: root, body: { get scrollWidth() { return sc.W; }, get scrollHeight() { return docH(); } } };
g.scrollTo = (x, y) => {
  scrolls += 1;
  g.scrollX = Math.max(0, Math.min(x, sc.W - 1440));
  g.scrollY = Math.max(0, Math.min(y, docH() - 900));
};
g.dispatchEvent = () => true;
g.Event = class { constructor(type) { this.type = type; } };
g.setTimeout = (fn) => setImmediate(fn);
let clock = 0;
g.performance = { now: () => (clock += 10) };
const nodes = sc.nodes.map((spec) => ({ spec, nodeType: 1, parentElement: null }));
nodes.forEach((n) => {
  n.parentElement = n.spec.parent === undefined ? null : nodes[n.spec.parent];
  n.getBoundingClientRect = () => {
    const r = n.spec.rect || { x: 0, y: 0, w: 10, h: 10 };
    const x = r.x - (n.spec.viewportFixed ? 0 : g.scrollX);
    const y = r.y - (n.spec.viewportFixed ? 0 : g.scrollY);
    return { x, y, left: x, top: y, right: x + r.w, bottom: y + r.h, width: r.w, height: r.h };
  };
  n.scrollIntoView = () => {
    const r = n.spec.rect || { x: 0, y: 0 };
    g.scrollTo(r.x - 720, r.y - 450);
  };
  n.getAnimations = () => (n.spec.animations || []).map((a) => ({
    playState: a.playState || 'running',
    transitionProperty: a.transitionProperty,
    effect: a.keys ? { getKeyframes: () => [Object.assign({ offset: 0, easing: 'linear' },
      Object.fromEntries(a.keys.map((k) => [k, '1'])))] } : null
  }));
});
g.getComputedStyle = (el) => Object.assign({ display: 'block', visibility: 'visible', opacity: '1',
  pointerEvents: 'auto', position: 'static', animationTimeline: 'auto' }, el.spec.style || {});
g.document.querySelectorAll = (sel) => {
  if (sc.throwSelector) throw new Error('not a valid selector');
  return nodes.filter((n) => n.spec.match);
};
const ctx = vm.createContext(g);
Promise.resolve(vm.runInContext(code, ctx)).then((out) => process.stdout.write(JSON.stringify(out)));
"""


def _dom_geometry(tmp_path: Path, dom: dict) -> dict:
    harness = tmp_path / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    body = "\n".join([
        _function(_script(), "_latka94_geometry"),
        'agent-browser() { if [ "$3" = eval ]; then printf "%s" "$4" > "$L94_JS"; node "$L94_HARNESS" "$L94_JS"; return $?; fi; return 0; }',
        "TARGET_ROI_SELECTOR='.header__skip'",
        '_latka94_geometry sess "$1"',
    ])
    out = tmp_path / "geometry.json"
    env = dict(os.environ, L94_DOM=json.dumps(dom), L94_JS=str(tmp_path / "eval.js"), L94_HARNESS=str(harness))
    proc = subprocess.run(["bash", "-c", body, "x", str(out)], env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return pu._load(str(out))


def _dom(nodes: list[dict], **extra) -> dict:
    return dict({"W": 1440, "H": 6000, "nodes": nodes}, **extra)


SKIP_NODE = {"match": True, "rect": {"x": -1000, "y": -1000, "w": 0.998, "h": 0.998},
             "style": {"position": "absolute"}}


@needs_node
def test_js_header_skip_geometry_classifies_pointer_unreachable(tmp_path: Path) -> None:
    geometry = _dom_geometry(tmp_path, _dom([SKIP_NODE]))
    assert geometry["error"] is None and geometry["matchCount"] == 1
    labels = [s["label"] for s in geometry["samples"]]
    assert labels[0] == "top" and "into-view-0" in labels and "end-xy" in labels and labels[-1] == "top-again"
    assert "sweep" in labels and "probe" in labels
    side = pu.classify(geometry)
    assert side["status"] == "all-unreachable", side
    assert side["elements"][0]["rect"]["right"] == pytest.approx(-999.002)


@needs_node
def test_js_hidden_and_pointer_inert_matches_are_not_rendered(tmp_path: Path) -> None:
    hidden = dict(SKIP_NODE, style={"display": "none"})
    inert = dict(SKIP_NODE, style={"pointerEvents": "none"})
    geometry = _dom_geometry(tmp_path, _dom([hidden, SKIP_NODE, inert]))
    assert geometry["matchCount"] == 3 and geometry["renderedIndexes"] == [1]


@needs_node
def test_js_n5_fixed_ancestor_marks_the_match_pinned(tmp_path: Path) -> None:
    nodes = [{"style": {"position": "fixed"}}, dict(SKIP_NODE, parent=0, viewportFixed=True)]
    geometry = _dom_geometry(tmp_path, _dom(nodes))
    assert geometry["samples"][0]["rects"][0]["pinned"] is True
    assert pu.classify(geometry)["reason"] == "fixed-or-sticky"


@needs_node
@pytest.mark.parametrize("anim,expected", [
    ({"keys": ["transform"]}, True),
    ({"keys": ["opacity"]}, False),
    ({"keys": ["transform"], "playState": "finished"}, False),
    ({"transitionProperty": "left"}, True),
    ({}, True),                                   # keyframes unreadable: conservative
])
def test_js_n6_running_geometry_animation_marks_the_match(tmp_path: Path, anim: dict, expected: bool) -> None:
    nodes = [{"animations": [anim]}, dict(SKIP_NODE, parent=0)]
    geometry = _dom_geometry(tmp_path, _dom(nodes))
    assert geometry["samples"][0]["rects"][0]["animated"] is expected


@needs_node
def test_js_n6_scroll_driven_timeline_marks_the_match(tmp_path: Path) -> None:
    nodes = [dict(SKIP_NODE, style={"position": "absolute", "animationTimeline": "auto, scroll()"})]
    geometry = _dom_geometry(tmp_path, _dom(nodes))
    assert geometry["samples"][0]["rects"][0]["animated"] is True


@needs_node
def test_js_n9_selector_error_is_reported_not_thrown(tmp_path: Path) -> None:
    geometry = _dom_geometry(tmp_path, _dom([SKIP_NODE], throwSelector=True))
    assert "not a valid selector" in geometry["error"]
    assert pu.classify(geometry)["reason"] == "geometry-error"


@needs_node
def test_js_n10_document_growing_while_scrolling_is_unstable(tmp_path: Path) -> None:
    geometry = _dom_geometry(tmp_path, _dom([SKIP_NODE], grow=30))
    assert pu.classify(geometry) == {"status": "incomplete", "reason": "document-size-unstable"}


@needs_node
def test_js_match_in_the_document_is_reachable(tmp_path: Path) -> None:
    node = {"match": True, "rect": {"x": 40, "y": 2400, "w": 120, "h": 30}}
    assert pu.classify(_dom_geometry(tmp_path, _dom([node])))["status"] == "reachable"


# ── shell orchestration: _latka94_resolve with stubbed browser steps ────────

STUB = r"""
import json, os, sys
sc = json.loads(os.environ["L94_SCENARIO"])
session, out = sys.argv[1], sys.argv[2]
side = "impl" if session.endswith("-impl") else "ref"
open(os.environ["L94_LOG"], "a").write(f"geometry {side} {session}\n")
open(out, "w").write(json.dumps(json.dumps(sc[side])))
"""

SHELL_STUBS = r"""
agent-browser() { printf 'ab %s\n' "$*" >> "$L94_LOG"; return 0; }
sleep() { :; }
freeze_videos() { printf 'freeze %s %s\n' "$1" "$2" >> "$L94_LOG"; }
mask_dynamic_selectors() { printf 'mask %s %s\n' "$1" "$2" >> "$L94_LOG"; }
_latka89_fresh_daemon() { :; }
_latka94_geometry() { python3 "$L94_STUB" "$1" "$2"; }
"""


def _run_resolve(tmp_path: Path, ref: dict, impl: dict, *, failed: str = "ref", flag: str = "1",
                 reason: str = "no-rendered-match", action: str = "hover:.header__skip") -> tuple[int, str, str, Path]:
    out_dir = tmp_path / "out"
    (out_dir / "ref-video").mkdir(parents=True)
    _write(out_dir / "ref-video" / "target-rect.raw.json",
           {"found": False, "reason": reason, "matchCount": 1, "measurementMatchCount": 1})
    stub = tmp_path / "stub.py"
    stub.write_text(STUB, encoding="utf-8")
    log = tmp_path / "log.txt"
    log.write_text("")
    script = _script()
    body = "\n".join([
        "set -euo pipefail",
        _function(script, "_latka94_open_measure"),
        _function(script, "_latka94_resolve"),
        SHELL_STUBS,
        f'OUT_DIR="{out_dir}"; SESSION=sess; ORIG_URL=https://ref; IMPL_URL=https://impl',
        f'ACTION="{action}"; TARGET_ROI_SELECTOR=".header__skip"',
        'TARGET_ROI_REF_RAW="$OUT_DIR/ref-video/target-rect.raw.json"',
        f'POINTER_UNREACHABLE_HELPER="{HELPER}"; PRE_ACTION_WAIT=0',
        "VIEW_W=1440; VIEW_H=900; RED=''; NC=''",
        f"_latka94_resolve {failed}",
        "echo FELL-THROUGH; exit 2",
    ])
    env = {k: v for k, v in os.environ.items() if k != "VIDEO_COMPARE_HOVER_INDEX_SCAN"}
    env.update(L94_SCENARIO=json.dumps({"ref": ref, "impl": impl}), L94_LOG=str(log), L94_STUB=str(stub),
               VIDEO_COMPARE_HOVER_INDEX_SCAN=flag)
    proc = subprocess.run(["bash", "-c", body], env=env, capture_output=True, text=True, timeout=120)
    return proc.returncode, proc.stdout + proc.stderr, log.read_text(), out_dir


def test_resolve_ref_branch_symmetric_exits_5_with_receipt(tmp_path: Path) -> None:
    code, out, log, out_dir = _run_resolve(tmp_path, _geometry([SKIP]), _geometry([SKIP]))
    assert code == 5, out
    assert "POINTER-UNREACHABLE" in out and "FELL-THROUGH" not in out
    receipt = out_dir / "target-hover-pointer-unreachable.json"
    assert pu.validate(str(receipt))
    # reference measured in its open session, implementation in a fresh one
    assert "geometry ref sess-orig" in log and "geometry impl sess-impl" in log
    assert "ab --session sess-impl open https://impl" in log
    assert "ab --session sess-impl set viewport 1440 900" in log
    assert "freeze sess-impl impl" in log and "mask sess-impl impl" in log
    assert "ab --session sess-orig open" not in log


def test_resolve_ref_unreachable_impl_reachable_exits_1(tmp_path: Path) -> None:
    code, out, _log, out_dir = _run_resolve(tmp_path, _geometry([SKIP]), _geometry([_rect(0, 0, 100, 20)]))
    assert code == 1, out
    assert "FAIL: hover target is pointer-unreachable on one side only" in out
    assert json.loads((out_dir / "target-hover-pointer-unreachable.json").read_text())["classification"] == "asymmetric"


def test_resolve_without_proof_falls_through_to_unmeasurable(tmp_path: Path) -> None:
    code, out, _log, out_dir = _run_resolve(tmp_path, _geometry([SKIP]), _geometry([_rect(-1000, -1000, pinned=True)]))
    assert code == 2 and "FELL-THROUGH" in out, out
    assert "no verdict (unmeasurable implementation-fixed-or-sticky)" in out
    assert not pu.validate(str(out_dir / "target-hover-pointer-unreachable.json"))


@pytest.mark.parametrize("kwargs", [
    {"flag": "0"}, {"flag": ""}, {"reason": "forced-match-unavailable"},
    {"reason": "no-visible-in-viewport-match"}, {"action": "click:.header__skip"},
])
def test_resolve_is_a_no_op_outside_its_case(tmp_path: Path, kwargs: dict) -> None:
    code, out, log, out_dir = _run_resolve(tmp_path, _geometry([SKIP]), _geometry([SKIP]), **kwargs)
    assert code == 2 and "FELL-THROUGH" in out, out
    assert log == "" and not (out_dir / "pointer-geometry").exists()


def test_resolve_impl_branch_fails_when_only_impl_is_unreachable(tmp_path: Path) -> None:
    code, out, log, _out_dir = _run_resolve(
        tmp_path, _geometry([_rect(10, 10, 100, 20)]), _geometry([SKIP]), failed="impl",
        reason="ignored-for-impl")
    assert code == 1, out
    assert "ab --session sess-orig open https://ref" in log and "geometry impl sess-impl" in log
    assert "ab --session sess-impl open" not in log


def test_resolve_impl_branch_never_exits_5(tmp_path: Path) -> None:
    code, out, _log, _out_dir = _run_resolve(tmp_path, _geometry([SKIP]), _geometry([SKIP]), failed="impl")
    assert code == 2 and "FELL-THROUGH" in out, out


# ── comparator wiring ───────────────────────────────────────────────────────

def _preimage(rel: str) -> str | None:
    for repo in (ROOT, os.environ.get("LATKA94_PREIMAGE_GIT", "")):
        if not repo:
            continue
        proc = subprocess.run(["git", "-C", str(repo), "show", f"{PREIMAGE_REV}:{rel}"],
                              capture_output=True, text=True)
        if proc.returncode == 0:
            return proc.stdout
    return None


@pytest.mark.parametrize("path", [VTC, HSC])
def test_patch_is_insert_only_and_every_added_line_is_fenced(path: Path) -> None:
    pre = _preimage(str(path.relative_to(ROOT)))
    if pre is None:
        pytest.skip("preimage revision not reachable")
    post = path.read_text(encoding="utf-8")
    diff = [line for line in difflib.unified_diff(pre.splitlines(), post.splitlines(), lineterm="", n=0)
            if not line.startswith(("---", "+++", "@@"))]
    assert diff and all(line.startswith("+") for line in diff), [l for l in diff if l.startswith("-")]
    stripped = re.sub(rf"^[ \t]*{re.escape(BEGIN)}\n.*?^[ \t]*{re.escape(END)}\n", "", post, flags=re.S | re.M)
    # latka 87d (IMSsensory): later insert-only hunks carry their own fences.
    stripped = re.sub(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)\n.*?^[ \t]*# <<< latka \1\n", "", stripped, flags=re.S | re.M)
    assert stripped == pre


def test_both_selection_failures_resolve_before_their_unmeasurable_exit() -> None:
    script = _script()
    for side, message in (("ref", "UNMEASURABLE: reference hover target ROI capture failed"),
                          ("impl", "UNMEASURABLE: implementation hover target ROI capture failed")):
        hook = script.index(f"      _latka94_resolve {side}\n")
        assert script.rindex("capture_target_roi \\\n", 0, hook) < hook < script.index(message, hook)
        assert script.index(message, hook) - hook < 300
    assert script.count("_latka94_resolve ref\n") == 1 and script.count("_latka94_resolve impl\n") == 1
    assert script.index("_latka94_resolve() {") < script.index("# ── Phase 1: Record original ──")


def test_receipt_is_cleared_per_run() -> None:
    script = _script()
    rm = script.index('rm -f "$OUT_DIR/target-hover-pointer-unreachable.json"')
    assert rm < script.index("TARGET_ROI_PADDING=")
    assert 'rm -rf "$OUT_DIR/pointer-geometry"' in script


def test_geometry_js_is_safe_inside_double_quoted_eval() -> None:
    body = _function(_script(), "_latka94_geometry")
    js = body.split('eval "', 1)[1].rsplit('" > "$out"', 1)[0]
    assert '"' not in js and "`" not in js and "\\" not in js
    assert re.findall(r"\$\w+", js) == ["$selector_json"]


# ── hover-state-compare: pointer-unreachable counter ────────────────────────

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


def _receipt_json(tmp_path: Path) -> str:
    _decide(tmp_path, _geometry([SKIP]), _geometry([SKIP]))
    return (tmp_path / "receipt.json").read_text()


def _run_gate(tmp_path: Path, compare_body: str, targets: list[str]) -> tuple[str, int]:
    plugin_root = tmp_path / "plugin"
    verify = plugin_root / "scripts" / "verify"
    (verify / "lib").mkdir(parents=True)
    shutil.copy(HELPER, verify / "lib" / "pointer_unreachable.py")
    shutil.copy(INDEX_HELPER, verify / "lib" / "hover_index_scan.py")
    compare = verify / "video-transition-compare.sh"
    compare.write_text("#!/usr/bin/env bash\n" + compare_body, encoding="utf-8")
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
    env.update(PLUGIN_ROOT=str(plugin_root), PATH=f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
               TMPDIR=str(tmp_path / "tmp"), L94_RECEIPT=_receipt_json(tmp_path))
    proc = subprocess.run(["bash", str(HSC), "https://ref.example", "https://impl.example", "l94", str(ref)],
                          capture_output=True, text=True, timeout=240, env=env, stdin=subprocess.DEVNULL)
    result_path = ref / "transitions" / "hover-state-result.txt"
    result = result_path.read_text(encoding="utf-8") if result_path.exists() else proc.stdout + proc.stderr
    return result, proc.returncode


GATE_TARGETS = [".alpha-link", ".header__skip", ".gamma-card"]
POINTER_BODY = (
    'case "$5" in *".header__skip") printf "%s" "$L94_RECEIPT" > "$4/target-hover-pointer-unreachable.json"; exit 5 ;; esac\n'
    "exit 0\n"
)


def test_gate_counts_pointer_unreachable_apart_from_measured(tmp_path: Path) -> None:
    result, code = _run_gate(tmp_path, POINTER_BODY, GATE_TARGETS)
    line = re.search(r"^◌ \.header__skip pointer-unreachable \[[^\]]+\] — .*; inspect (\S+)$", result, re.M)
    assert line and pu.validate(line.group(1)), result
    assert "# coverage: measured=2 failed=0 unmeasurable=0 " in result, result
    assert "# hover-pointer-unreachable: count=1 (not measured transitions, not unmeasurable)" in result
    assert "✅ all 2 measured hover target-run(s) within SSIM threshold" in result
    assert ".header__skip clean" not in result and "retryable-unmeasurable" not in result
    assert code == 0, result


def test_gate_rejects_exit_5_without_a_valid_receipt(tmp_path: Path) -> None:
    body = ('case "$5" in *".header__skip") printf "{}" > "$4/target-hover-pointer-unreachable.json"; '
            "exit 5 ;; esac\nexit 0\n")
    result, code = _run_gate(tmp_path, body, GATE_TARGETS)
    assert "comparator reported pointer-unreachable without a valid target-hover-pointer-unreachable.json" in result
    assert "# coverage: measured=3 failed=0 unmeasurable=1 " in result, result
    assert "# hover-pointer-unreachable" not in result
    assert code == 2


def test_gate_with_only_pointer_unreachable_targets_measured_nothing(tmp_path: Path) -> None:
    body = 'printf "%s" "$L94_RECEIPT" > "$4/target-hover-pointer-unreachable.json"; exit 5\n'
    result, code = _run_gate(tmp_path, body, [".header__skip"])
    assert "# coverage: measured=0 failed=0 unmeasurable=0 " in result, result
    assert "⚠️ 0 measured hover target-runs; 1 target(s) pointer-unreachable, 0 inert-both" in result
    assert code == 2


def test_gate_counts_pointer_unreachable_after_retry(tmp_path: Path) -> None:
    body = ('case "$4" in *-retry-1) printf "%s" "$L94_RECEIPT" > "$4/target-hover-pointer-unreachable.json"; '
            'exit 5 ;; esac\ncase "$5" in *".header__skip") exit 2 ;; esac\nexit 0\n')
    result, code = _run_gate(tmp_path, body, GATE_TARGETS)
    assert re.search(r"^◌ \.header__skip pointer-unreachable-after-retry \[", result, re.M), result
    assert "# coverage: measured=2 failed=0 unmeasurable=0 " in result, result
    assert "# hover-pointer-unreachable: count=1" in result
    assert code == 0, result


def test_gate_without_pointer_targets_prints_exactly_as_before(tmp_path: Path) -> None:
    result, code = _run_gate(tmp_path, "exit 0\n", GATE_TARGETS)
    assert "# coverage: measured=3 failed=0 unmeasurable=0 " in result, result
    assert "pointer-unreachable" not in result and "◌" not in result
    assert code == 0


# ── evidence_validation: the counter needs one valid receipt per line ───────

BASE = (
    "# hover-state-compare\n"
    "\n"
    "### viewport: 1440x900\n"
    "\n"
    "## a (synth-hover-css) [1440x900]\n"
    "selector: a\n"
    "\n"
    "✅ a clean [1440x900]\n"
    "\n"
    "## .header__skip (synth-hover-css) [1440x900]\n"
    "selector: .header__skip\n"
    "\n"
    "{terminal}"
    "\n"
    "hover-fallback: status=pass verified=1 static=6 failed=0\n"
    "\n"
    "# coverage: measured={measured} failed=0 unmeasurable=0 fallbackFailed=0\n"
    "{count}"
    "✅ all 1 measured hover target-run(s) within SSIM threshold; fallback probe covered the rest\n"
)
COUNT = "# hover-pointer-unreachable: count={n} (not measured transitions, not unmeasurable)\n"
TERMINAL = ("◌ .header__skip {label} [1440x900] — every rendered match lies outside the document on "
            "both sides, no pointer can hover it; inspect {path}\n")


def _validate_text(tmp_path: Path, *, terminal: str | None = None, count: str | None = None,
                   measured: int = 1, receipt: bool = True, relative: bool = False):
    from ui_clone.evidence_validation import hover_state_partial_result
    attempt = tmp_path / "transitions" / "hover-state" / "_header__skip"
    attempt.mkdir(parents=True)
    path = attempt / "target-hover-pointer-unreachable.json"
    if receipt:
        _decide(tmp_path, _geometry([SKIP]), _geometry([SKIP]))
        shutil.copy(tmp_path / "receipt.json", path)
    shown = path.relative_to(tmp_path) if relative else path
    if terminal is None:
        terminal = TERMINAL.format(label="pointer-unreachable", path=shown)
    if count is None:
        count = COUNT.format(n=1)
    text = BASE.replace("{terminal}", terminal).replace("{count}", count).replace("{measured}", str(measured))
    return hover_state_partial_result(tmp_path, text)


def test_evidence_accepts_a_pointer_unreachable_target_with_a_valid_receipt(tmp_path: Path) -> None:
    ok, message = _validate_text(tmp_path)
    assert ok is True and "PASS 1/1" in message, message


def test_evidence_resolves_a_relative_receipt_against_the_ref_dir(tmp_path: Path) -> None:
    ok, message = _validate_text(tmp_path, relative=True)
    assert ok is True, message


def test_evidence_accepts_the_retry_label(tmp_path: Path) -> None:
    attempt_path = "{path}"
    terminal = TERMINAL.format(label="pointer-unreachable-after-retry", path=attempt_path)
    ok, message = _validate_text(tmp_path, terminal=terminal.replace(
        "{path}", str(tmp_path / "transitions" / "hover-state" / "_header__skip" / "target-hover-pointer-unreachable.json")))
    assert ok is True, message


def test_evidence_rejects_a_missing_receipt(tmp_path: Path) -> None:
    ok, message = _validate_text(tmp_path, receipt=False)
    assert ok is False and "lacks a valid receipt" in message, message


def test_evidence_rejects_a_receipt_without_proof(tmp_path: Path) -> None:
    attempt = tmp_path / "transitions" / "hover-state" / "_header__skip"
    attempt.mkdir(parents=True)
    pu.decide(_write(tmp_path / "r.json", _geometry([SKIP])), _write(tmp_path / "i.json", _geometry([_rect(0, 0, 50, 20)])),
              "ref", str(attempt / "target-hover-pointer-unreachable.json"))
    from ui_clone.evidence_validation import hover_state_partial_result
    terminal = TERMINAL.format(label="pointer-unreachable", path=attempt / "target-hover-pointer-unreachable.json")
    text = BASE.replace("{terminal}", terminal).replace("{count}", COUNT.format(n=1)).replace("{measured}", "1")
    ok, message = hover_state_partial_result(tmp_path, text)
    assert ok is False and "lacks a valid receipt" in message


@pytest.mark.parametrize("count,terminal_kind", [
    (COUNT.format(n=2), "one"),
    ("", "one"),
    (COUNT.format(n=1), "none"),
    (COUNT.format(n=1) + COUNT.format(n=1), "one"),
    ("# hover-pointer-unreachable: count=1\n", "one"),
    (COUNT.format(n=1), "twice"),
])
def test_evidence_rejects_a_count_that_disagrees_with_the_terminal_lines(
        tmp_path: Path, count: str, terminal_kind: str) -> None:
    path = tmp_path / "transitions" / "hover-state" / "_header__skip" / "target-hover-pointer-unreachable.json"
    one = TERMINAL.format(label="pointer-unreachable", path=path)
    terminal = {"one": one, "none": "", "twice": one + one}[terminal_kind]
    ok, message = _validate_text(tmp_path, terminal=terminal, count=count)
    assert ok is False, message


def test_evidence_rejects_a_target_that_is_also_measured(tmp_path: Path) -> None:
    path = tmp_path / "transitions" / "hover-state" / "_header__skip" / "target-hover-pointer-unreachable.json"
    terminal = TERMINAL.format(label="pointer-unreachable", path=path) + "✅ .header__skip clean [1440x900]\n"
    ok, message = _validate_text(tmp_path, terminal=terminal)
    assert ok is False and "conflicting pointer-unreachable" in message, message


def test_evidence_rejects_pointer_unreachable_without_any_measured_target(tmp_path: Path) -> None:
    ok, message = _validate_text(tmp_path, measured=0)
    assert ok is False and "0 measured" in message, message


def test_evidence_without_pointer_lines_is_unchanged(tmp_path: Path) -> None:
    from ui_clone.evidence_validation import hover_state_partial_result
    text = (BASE.replace("{terminal}", "").replace("{count}", "").replace("{measured}", "1")
            .replace("## .header__skip (synth-hover-css) [1440x900]\nselector: .header__skip\n\n", ""))
    ok, message = hover_state_partial_result(tmp_path, text)
    assert ok is True and "PASS 1/1" in message, message
