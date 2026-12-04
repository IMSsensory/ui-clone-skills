"""Regression (latka 94b, fork IMSsensory): pointer-unreachable for pinned matches.

The live es46 run of latka 94 ended "no verdict (unmeasurable
reference-fixed-or-sticky)": `.header__skip` sits in a pinned header; its
viewport rect stayed (-1000, -1000)-(-999, -999) in 21 of 21 samples on both
sides while its document rect moved with the scroll. Second Codex
consultation, way B (joint decision with the operator):

* a match that is fixed/sticky (self or ancestor) in every sample is judged
  in the viewport frame from the raw getBoundingClientRect() (geometry
  schema 2: `viewportRect` per rect, innerWidth/innerHeight per sample);
* a sample in which the rect overlaps the inner viewport by >= 1 px makes it
  reachable (sticky released in 1 of N samples); otherwise every viewport
  edge and the viewport size must be stable within 1 px and the rect at least
  1 px outside [0, innerWidth] x [0, innerHeight] in every sample; the band
  proves nothing; an animated geometry or a pinned status that changes voids
  the proof; unpinned matches keep the latka 94 document rule;
* schema 1 (no viewport rect) keeps pinned = fixed-or-sticky, so an old
  receipt cannot gain the class through the validator alone.

The mandatory negatives of the consultation are marked P1..P9. No browser is
started: the geometry JS runs in node against a fake DOM, the shell runs
against stubbed browser steps.
"""

from __future__ import annotations

import difflib
import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"
HSC = ROOT / "skills" / "visual-debug" / "scripts" / "hover-state-compare.sh"
HELPER = ROOT / "scripts" / "verify" / "lib" / "pointer_unreachable.py"
PREIMAGE_REV = "0a674b8"
BEGIN = "# >>> latka 94b (IMSsensory)"
END = "# <<< latka 94b"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _module():
    spec = importlib.util.spec_from_file_location("_t94b_pointer_unreachable", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pu = _module()


def _fence(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    assert text.count(BEGIN) == 1 and text.count(END + "\n") == 1, path
    return text[text.index(BEGIN):text.index(END + "\n") + len(END) + 1]


def _function(script: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}\(\) \{{[^\n]*\n.*?^\}}\n", script, re.S | re.M)
    assert match, name
    return match.group(0)


# ── schema 2 fixtures ───────────────────────────────────────────────────────

SKIP_VP = (-1000.0, -1000.0, 0.998, 0.998)


def _el(rect=SKIP_VP, *, pinned: bool = True, animated: bool = False, per_sample=None) -> dict:
    """rect is the viewport rect for a pinned match, the document rect otherwise."""
    return {"rect": rect, "pinned": pinned, "animated": animated, "per_sample": per_sample}


def _g2(elements: list[dict], *, samples: int = 5, W: float = 1440.0, H: float = 6000.0,
        iw: float = 1440.0, ih: float = 900.0, match_count: int | None = None, mutate=None) -> dict:
    count = len(elements) if match_count is None else match_count
    out = []
    for k in range(samples):
        sx, sy = 0.0, 300.0 * k
        rects = []
        for i, el in enumerate(elements):
            l, t, w, h = el["per_sample"](k) if el["per_sample"] else el["rect"]
            pinned = el["pinned"](k) if callable(el["pinned"]) else el["pinned"]
            if pinned:
                vl, vt = l, t
            else:
                vl, vt = l - sx, t - sy
            rects.append({"index": i, "rendered": True, "pinned": pinned, "animated": el["animated"],
                          "left": vl + sx, "top": vt + sy, "right": vl + w + sx, "bottom": vt + h + sy,
                          "width": w, "height": h,
                          "viewportRect": {"left": vl, "top": vt, "right": vl + w, "bottom": vt + h}})
        sample = {"label": f"s{k}", "requestedX": 0, "requestedY": sy, "targetX": 0, "targetY": sy,
                  "scrollX": sx, "scrollY": sy, "settled": True, "W": W, "H": H,
                  "innerWidth": iw, "innerHeight": ih, "matchCount": count, "rects": rects}
        if mutate:
            mutate(k, sample)
        out.append(sample)
    return {"schemaVersion": 2, "selector": ".header__skip", "matchCount": count,
            "viewport": {"width": iw, "height": ih},
            "renderedIndexes": list(range(len(elements))), "samples": out, "error": None}


def _write(path: Path, value) -> str:
    path.write_text(json.dumps(json.dumps(value)), encoding="utf-8")
    return str(path)


def _decide(tmp_path: Path, ref, impl, failed: str = "ref") -> tuple[str, dict]:
    receipt = tmp_path / "receipt.json"
    kind = pu.decide(_write(tmp_path / "ref.json", ref), _write(tmp_path / "impl.json", impl),
                     failed, str(receipt))
    return kind, json.loads(receipt.read_text())


PINNED_SKIP = _el()


# ── helper: the es46 case and the frame ─────────────────────────────────────

def test_pinned_header_skip_is_unreachable_in_the_viewport_frame(tmp_path: Path) -> None:
    geometry = _g2([PINNED_SKIP])
    tops = [s["rects"][0]["top"] for s in geometry["samples"]]
    assert tops[0] == -1000 and tops[-1] > tops[0]          # document rect moves with the scroll
    side = pu.classify(geometry)
    assert side["status"] == "all-unreachable", side
    element = side["elements"][0]
    assert element["frame"] == "viewport" and element["position"] == "outside"
    assert element["extrema"]["maxRight"] == pytest.approx(-999.002)
    assert element["bounds"] == {"width": 1440.0, "height": 900.0}
    kind, receipt = _decide(tmp_path, geometry, _g2([PINNED_SKIP]))
    assert kind == "pointer-unreachable", receipt
    assert receipt["schemaVersion"] == 2 and receipt["frames"] == ["viewport"]
    assert receipt["reason"] == "both-sides-all-outside-the-document-or-pinned-viewport"
    assert pu.validate(str(tmp_path / "receipt.json"))


def test_schema_1_pinned_stays_fixed_or_sticky(tmp_path: Path) -> None:
    geometry = _g2([PINNED_SKIP])
    geometry["schemaVersion"] = 1
    for sample in geometry["samples"]:
        for rect in sample["rects"]:
            rect.pop("viewportRect")
    assert pu.classify(geometry) == {"status": "incomplete", "reason": "fixed-or-sticky"}


def test_old_receipt_with_schema_1_pinned_raw_cannot_validate(tmp_path: Path) -> None:
    _decide(tmp_path, _g2([PINNED_SKIP]), _g2([PINNED_SKIP]))
    path = tmp_path / "receipt.json"
    receipt = json.loads(path.read_text())
    for key in ("reference", "implementation"):
        receipt[key]["raw"]["schemaVersion"] = 1
    receipt["schemaVersion"] = 1
    path.write_text(json.dumps(receipt))
    assert not pu.validate(str(path))


def test_unpinned_schema_2_keeps_the_document_rule(tmp_path: Path) -> None:
    doc_skip = _el((-1000.0, -1000.0, 0.998, 0.998), pinned=False)
    side = pu.classify(_g2([doc_skip]))
    assert side["status"] == "all-unreachable" and side["elements"][0]["frame"] == "document"
    kind, receipt = _decide(tmp_path, _g2([doc_skip]), _g2([doc_skip]))
    assert kind == "pointer-unreachable" and receipt["reason"] == "both-sides-all-outside-the-document"
    in_doc = _el((40.0, 2400.0, 120.0, 30.0), pinned=False)
    assert pu.classify(_g2([in_doc]))["status"] == "reachable"
    # unpinned: a document rect that moves with the scroll (viewport rect constant)
    # is never judged in the viewport frame; the latka 94 rule says rect-unstable
    moving = _el(pinned=False, per_sample=lambda k: (-1000.0, -1000.0 + 300.0 * k, 0.998, 0.998))
    assert pu.classify(_g2([moving])) == {"status": "incomplete", "reason": "rect-unstable"}


# ── P1 sticky in the viewport in 1 of N samples ─────────────────────────────

def _sticky_once(k: int):
    return (10.0, 20.0, 60.0, 20.0) if k == 0 else SKIP_VP


def test_p1_sticky_in_the_viewport_in_one_sample_is_reachable(tmp_path: Path) -> None:
    sticky = _el(per_sample=_sticky_once)
    side = pu.classify(_g2([sticky]))
    assert side["status"] == "reachable", side
    assert side["elements"][0]["position"] == "in-viewport"
    kind, receipt = _decide(tmp_path, _g2([PINNED_SKIP]), _g2([sticky]))
    assert kind == "fail" and receipt["reason"] == "reference-unreachable-implementation-reachable"
    assert not pu.validate(str(tmp_path / "receipt.json"))


def test_p1_sticky_in_the_viewport_in_the_last_sample_only(tmp_path: Path) -> None:
    sticky = _el(per_sample=lambda k: (10.0, 20.0, 60.0, 20.0) if k == 4 else SKIP_VP)
    assert pu.classify(_g2([sticky]))["status"] == "reachable"


def test_p1_reachable_sticky_on_the_failed_reference_is_no_verdict(tmp_path: Path) -> None:
    kind, _receipt = _decide(tmp_path, _g2([_el(per_sample=_sticky_once)]), _g2([PINNED_SKIP]))
    assert kind == "unmeasurable reference-has-a-match-in-the-document"


# ── P2 fixed with an animated transform ─────────────────────────────────────

def test_p2_fixed_with_animated_transform_is_no_proof(tmp_path: Path) -> None:
    animated = _el(animated=True)
    assert pu.classify(_g2([animated])) == {"status": "incomplete", "reason": "animated-geometry"}
    kind, receipt = _decide(tmp_path, _g2([PINNED_SKIP]), _g2([animated]))
    assert kind == "unmeasurable implementation-animated-geometry"
    assert receipt["classification"] == "no-proof"


def test_p2_animation_wins_over_a_sample_in_the_viewport() -> None:
    animated = _el(animated=True, per_sample=_sticky_once)
    assert pu.classify(_g2([animated]))["reason"] == "animated-geometry"


# ── P3 fixed partly in the viewport / only in the band ─────────────────────

@pytest.mark.parametrize("rect", [
    (-50.0, 10.0, 51.0, 20.0),          # right = 1
    (10.0, -30.0, 40.0, 31.0),          # bottom = 1
    (1439.0, 10.0, 80.0, 20.0),         # left = innerWidth - 1
    (10.0, 899.0, 80.0, 20.0),          # top = innerHeight - 1
])
def test_p3_fixed_partly_in_the_viewport_by_one_pixel_is_reachable(rect) -> None:
    side = pu.classify(_g2([_el(rect)]))
    assert side["status"] == "reachable", side


@pytest.mark.parametrize("rect", [
    (-50.0, 10.0, 50.5, 20.0),          # right = 0.5
    (10.0, -30.0, 40.0, 29.5),          # bottom = -0.5
    (1440.5, 10.0, 80.0, 20.0),         # left = innerWidth + 0.5
    (10.0, 900.0, 80.0, 20.0),          # top = innerHeight
])
def test_p3_fixed_touching_only_the_band_proves_nothing(rect) -> None:
    side = pu.classify(_g2([_el(rect)]))
    assert side["status"] == "incomplete" and side["reason"] == "boundary-band", side
    assert side["elements"][0]["position"] == "band"


@pytest.mark.parametrize("rect", [
    (-50.0, 10.0, 49.0, 20.0),          # right = -1
    (10.0, -30.0, 40.0, 29.0),          # bottom = -1
    (1441.0, 10.0, 80.0, 20.0),         # left = innerWidth + 1
    (10.0, 901.0, 80.0, 20.0),          # top = innerHeight + 1
])
def test_p3_fixed_one_pixel_outside_is_unreachable(rect) -> None:
    assert pu.classify(_g2([_el(rect)]))["status"] == "all-unreachable"


# ── P4 asymmetry ────────────────────────────────────────────────────────────

def test_p4_reference_fixed_outside_implementation_one_sample_inside_fails(tmp_path: Path) -> None:
    impl = _el(per_sample=lambda k: (0.0, 0.0, 120.0, 30.0) if k == 2 else SKIP_VP)
    kind, receipt = _decide(tmp_path, _g2([PINNED_SKIP]), _g2([impl]))
    assert kind == "fail" and receipt["classification"] == "asymmetric"


def test_p4_implementation_fixed_outside_against_a_selected_reference_fails(tmp_path: Path) -> None:
    kind, receipt = _decide(tmp_path, _g2([_el((0.0, 0.0, 120.0, 30.0))]), _g2([PINNED_SKIP]), failed="impl")
    assert kind == "fail" and receipt["reason"] == "implementation-unreachable-reference-reachable"


def test_p4_impl_branch_never_classifies_both_pinned_sides_unreachable(tmp_path: Path) -> None:
    kind, _receipt = _decide(tmp_path, _g2([PINNED_SKIP]), _g2([PINNED_SKIP]), failed="impl")
    assert kind == "unmeasurable reference-was-selected-but-measures-unreachable"


# ── P5..P9 additional negatives ─────────────────────────────────────────────

def test_p5_pinned_status_changing_between_samples_is_no_proof() -> None:
    flip = _el(pinned=lambda k: k != 3)
    assert pu.classify(_g2([flip])) == {"status": "incomplete", "reason": "pinned-changed"}


@pytest.mark.parametrize("delta,status", [(1.01, "incomplete"), (1.0, "all-unreachable")])
def test_p6_viewport_edge_spread_limit_is_one_pixel(delta: float, status: str) -> None:
    drift = _el(per_sample=lambda k: (-1000.0 + (delta if k == 2 else 0.0), -1000.0, 0.998, 0.998))
    side = pu.classify(_g2([drift]))
    assert side["status"] == status, side
    if status == "incomplete":
        assert side["reason"] == "viewport-rect-unstable"


@pytest.mark.parametrize("field,delta,status", [
    ("innerHeight", 1.5, "incomplete"), ("innerWidth", 16.0, "incomplete"), ("innerHeight", 1.0, "all-unreachable")])
def test_p7_viewport_size_change_over_one_pixel_is_no_proof(field: str, delta: float, status: str) -> None:
    def grow(k, sample):
        if k == 1:
            sample[field] += delta
    side = pu.classify(_g2([PINNED_SKIP], mutate=grow))
    assert side["status"] == status, side
    if status == "incomplete":
        assert side["reason"] == "viewport-size-unstable"


def test_p8_different_indexes_are_no_verdict_and_different_count_fails(tmp_path: Path) -> None:
    kind, _receipt = _decide(tmp_path, _g2([PINNED_SKIP], match_count=2), _g2([PINNED_SKIP]))
    assert kind == "unmeasurable match-identity-differs"
    kind, receipt = _decide(tmp_path, _g2([PINNED_SKIP]),
                            _g2([PINNED_SKIP, _el((-500.0, -500.0, 1.0, 1.0))]))
    assert kind == "fail" and receipt["reason"] == "rendered-count-differs"


@pytest.mark.parametrize("change,reason", [
    (lambda g: [r.pop("viewportRect") for s in g["samples"] for r in s["rects"]], "geometry-schema"),
    (lambda g: g["samples"][1].pop("innerWidth"), "geometry-schema"),
    (lambda g: g["samples"][1]["rects"][0]["viewportRect"].update(left=float("nan")),
     "sample-1-non-finite-viewport-rect"),
    (lambda g: g["samples"][2].update(innerHeight=0), "sample-2-viewport-size"),
    (lambda g: g["samples"][2]["rects"][0]["viewportRect"].update(top=50.0), "sample-2-viewport-rect-mismatch"),
    (lambda g: g["samples"][0]["rects"][0].update(pinned="yes"), "sample-0-pinned-malformed"),
    (lambda g: g.update(schemaVersion=3), "geometry-schema"),
])
def test_p9_malformed_viewport_geometry_is_no_proof(change, reason: str) -> None:
    geometry = _g2([PINNED_SKIP])
    change(geometry)
    assert pu.classify(geometry) == {"status": "incomplete", "reason": reason}


@pytest.mark.parametrize("tamper", [
    lambda r: r.update(schemaVersion=1),
    lambda r: r.update(schemaVersion=True),
    lambda r: r["implementation"]["raw"]["samples"][0]["rects"][0]["viewportRect"].update(
        left=10, right=11, top=10, bottom=11),
    lambda r: r["implementation"]["raw"]["samples"][0]["rects"][0].update(pinned=False),
    lambda r: r["reference"]["raw"]["samples"][0].update(innerWidth=2000),
])
def test_validate_reclassifies_the_viewport_geometry(tmp_path: Path, tamper) -> None:
    _decide(tmp_path, _g2([PINNED_SKIP]), _g2([PINNED_SKIP]))
    path = tmp_path / "receipt.json"
    assert pu.validate(str(path))
    receipt = json.loads(path.read_text())
    tamper(receipt)
    path.write_text(json.dumps(receipt))
    assert not pu.validate(str(path))


def test_mixed_geometry_schemas_are_no_verdict(tmp_path: Path) -> None:
    doc_skip_v2 = _g2([_el(pinned=False)])
    v1 = json.loads(json.dumps(doc_skip_v2))
    v1["schemaVersion"] = 1
    kind, _receipt = _decide(tmp_path, doc_skip_v2, v1)
    assert kind == "unmeasurable geometry-schema-differs"


# ── geometry JS (schema 2) in node against a fake DOM ──────────────────────

HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const sc = JSON.parse(process.env.L94_DOM);
const code = fs.readFileSync(process.argv[2], 'utf8');
const g = {};
g.window = g;
g.innerWidth = 1440; g.innerHeight = 900;
g.scrollX = 0; g.scrollY = 0;
const root = { get scrollWidth() { return sc.W; }, get scrollHeight() { return sc.H; },
  clientWidth: 1440, clientHeight: 900 };
g.document = { documentElement: root, body: { get scrollWidth() { return sc.W; }, get scrollHeight() { return sc.H; } } };
g.scrollTo = (x, y) => {
  g.scrollX = Math.max(0, Math.min(x, sc.W - 1440));
  g.scrollY = Math.max(0, Math.min(y, sc.H - 900));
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
    let x = r.x - (n.spec.viewportFixed ? 0 : g.scrollX);
    let y = r.y - (n.spec.viewportFixed ? 0 : g.scrollY);
    if (n.spec.stickTop !== undefined) y = Math.max(y, n.spec.stickTop);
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
g.document.querySelectorAll = (sel) => nodes.filter((n) => n.spec.match);
const ctx = vm.createContext(g);
Promise.resolve(vm.runInContext(code, ctx)).then((out) => process.stdout.write(JSON.stringify(out)));
"""


def _dom_geometry(tmp_path: Path, nodes: list[dict]) -> dict:
    harness = tmp_path / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    body = "\n".join([
        _function(_fence(VTC), "_latka94_geometry"),
        'agent-browser() { if [ "$3" = eval ]; then printf "%s" "$4" > "$L94_JS"; node "$L94_HARNESS" "$L94_JS"; return $?; fi; return 0; }',
        "TARGET_ROI_SELECTOR='.header__skip'",
        '_latka94_geometry sess "$1"',
    ])
    out = tmp_path / "geometry.json"
    dom = {"W": 1440, "H": 6000, "nodes": nodes}
    env = dict(os.environ, L94_DOM=json.dumps(dom), L94_JS=str(tmp_path / "eval.js"), L94_HARNESS=str(harness))
    proc = subprocess.run(["bash", "-c", body, "x", str(out)], env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return pu._load(str(out))


HEADER = {"style": {"position": "fixed"}}
FIXED_SKIP = {"match": True, "parent": 0, "viewportFixed": True,
              "rect": {"x": -1000, "y": -1000, "w": 0.998, "h": 0.998}, "style": {"position": "absolute"}}


@needs_node
def test_js_pinned_header_skip_is_measured_in_the_viewport_frame(tmp_path: Path) -> None:
    geometry = _dom_geometry(tmp_path, [HEADER, FIXED_SKIP])
    assert geometry["schemaVersion"] == 2 and geometry["error"] is None
    first, last = geometry["samples"][0], geometry["samples"][-2]
    assert first["innerWidth"] == 1440 and first["innerHeight"] == 900
    assert first["rects"][0]["viewportRect"] == {"left": -1000, "top": -1000, "right": -999.002, "bottom": -999.002}
    assert last["rects"][0]["viewportRect"]["top"] == -1000 and last["rects"][0]["top"] > 0
    side = pu.classify(geometry)
    assert side["status"] == "all-unreachable", side
    assert side["elements"][0]["frame"] == "viewport"


@needs_node
def test_js_p1_sticky_released_at_the_top_is_reachable(tmp_path: Path) -> None:
    sticky = {"match": True, "rect": {"x": 10, "y": 100, "w": 60, "h": 20}, "stickTop": -1000,
              "style": {"position": "sticky"}}
    geometry = _dom_geometry(tmp_path, [sticky])
    tops = [s["rects"][0]["viewportRect"]["top"] for s in geometry["samples"]]
    assert tops[0] == 100 and min(tops) < 0
    side = pu.classify(geometry)
    assert side["status"] == "reachable", side


@needs_node
def test_js_p2_fixed_with_animated_transform_is_no_proof(tmp_path: Path) -> None:
    header = dict(HEADER, animations=[{"keys": ["transform"]}])
    geometry = _dom_geometry(tmp_path, [header, FIXED_SKIP])
    assert pu.classify(geometry) == {"status": "incomplete", "reason": "animated-geometry"}


@needs_node
def test_js_p3_fixed_partly_in_the_viewport_is_reachable(tmp_path: Path) -> None:
    part = dict(FIXED_SKIP, rect={"x": -50, "y": 10, "w": 51, "h": 20})
    assert pu.classify(_dom_geometry(tmp_path, [HEADER, part]))["status"] == "reachable"


def test_geometry_js_is_safe_inside_double_quoted_eval() -> None:
    body = _function(_fence(VTC), "_latka94_geometry")
    js = body.split('eval "', 1)[1].rsplit('" > "$out"', 1)[0]
    assert '"' not in js and "`" not in js and "\\" not in js
    assert re.findall(r"\$\w+", js) == ["$selector_json"]
    assert "schemaVersion: 2" in js and "viewportRect: { left: rect.left" in js


# ── vtc wiring: redefinitions win, call sites unchanged ─────────────────────

def test_redefinitions_are_the_last_ones_and_precede_the_call_sites() -> None:
    script = VTC.read_text(encoding="utf-8")
    fence_at = script.index(BEGIN)
    for name in ("_latka94_geometry", "_latka94_resolve"):
        assert script.count(f"\n{name}() {{") == 2
        assert script.rindex(f"\n{name}() {{") > fence_at
    assert script.index("# <<< latka 94\n") < fence_at
    assert script.index(END) < script.index("# ── Phase 1: Record original ──")
    assert script.index(END) < script.index("      _latka94_resolve ref\n")
    assert script.count("_latka94_resolve ref\n") == 1 and script.count("_latka94_resolve impl\n") == 1


STUB = r"""
import json, os, sys
sc = json.loads(os.environ["L94_SCENARIO"])
session, out = sys.argv[1], sys.argv[2]
side = "impl" if session.endswith("-impl") else "ref"
open(out, "w").write(json.dumps(json.dumps(sc[side])))
"""

SHELL_STUBS = r"""
agent-browser() { return 0; }
sleep() { :; }
freeze_videos() { :; }
mask_dynamic_selectors() { :; }
_latka89_fresh_daemon() { :; }
_latka94_geometry() { python3 "$L94_STUB" "$1" "$2"; }
"""


def _run_resolve(tmp_path: Path, ref: dict, impl: dict, failed: str = "ref") -> tuple[int, str, Path]:
    out_dir = tmp_path / "out"
    (out_dir / "ref-video").mkdir(parents=True)
    _write(out_dir / "ref-video" / "target-rect.raw.json",
           {"found": False, "reason": "no-rendered-match", "matchCount": 1})
    stub = tmp_path / "stub.py"
    stub.write_text(STUB, encoding="utf-8")
    script = VTC.read_text(encoding="utf-8")
    body = "\n".join([
        "set -euo pipefail",
        _function(script, "_latka94_open_measure"),
        _function(_fence(VTC), "_latka94_resolve"),
        SHELL_STUBS,
        f'OUT_DIR="{out_dir}"; SESSION=sess; ORIG_URL=https://ref; IMPL_URL=https://impl',
        'ACTION="hover:.header__skip"; TARGET_ROI_SELECTOR=".header__skip"',
        'TARGET_ROI_REF_RAW="$OUT_DIR/ref-video/target-rect.raw.json"',
        f'POINTER_UNREACHABLE_HELPER="{HELPER}"; PRE_ACTION_WAIT=0',
        "VIEW_W=1440; VIEW_H=900; RED=''; NC=''",
        f"_latka94_resolve {failed}",
        "echo FELL-THROUGH; exit 2",
    ])
    env = dict(os.environ, L94_SCENARIO=json.dumps({"ref": ref, "impl": impl}), L94_STUB=str(stub),
               VIDEO_COMPARE_HOVER_INDEX_SCAN="1")
    proc = subprocess.run(["bash", "-c", body], env=env, capture_output=True, text=True, timeout=120)
    return proc.returncode, proc.stdout + proc.stderr, out_dir


def test_resolve_pinned_symmetric_exits_5_with_a_frame_neutral_message(tmp_path: Path) -> None:
    code, out, out_dir = _run_resolve(tmp_path, _g2([PINNED_SKIP]), _g2([PINNED_SKIP]))
    assert code == 5, out
    assert "POINTER-UNREACHABLE: every rendered match is out of pointer reach on both sides" in out
    assert "lies outside the document on both sides" not in out
    assert "measuring document and viewport geometry" in out
    assert pu.validate(str(out_dir / "target-hover-pointer-unreachable.json"))


def test_resolve_pinned_sticky_reachable_on_impl_exits_1(tmp_path: Path) -> None:
    code, out, _out_dir = _run_resolve(tmp_path, _g2([PINNED_SKIP]), _g2([_el(per_sample=_sticky_once)]))
    assert code == 1 and "FAIL: hover target is pointer-unreachable on one side only" in out, out


def test_resolve_pinned_animated_falls_through_to_unmeasurable(tmp_path: Path) -> None:
    code, out, _out_dir = _run_resolve(tmp_path, _g2([PINNED_SKIP]), _g2([_el(animated=True)]))
    assert code == 2 and "FELL-THROUGH" in out, out
    assert "no verdict (unmeasurable implementation-animated-geometry)" in out


# ── hsc: frame-neutral terminal line, same counters, evidence accepts it ────

def test_hsc_terminal_line_is_frame_neutral_and_accepted_by_evidence(tmp_path: Path) -> None:
    script = HSC.read_text(encoding="utf-8")
    fence_at = script.index(BEGIN)
    assert script.count("\nlatka94_record_pointer_unreachable() {") == 2
    assert script.rindex("\nlatka94_record_pointer_unreachable() {") > fence_at
    attempt = tmp_path / "attempt"
    attempt.mkdir()
    pu.decide(_write(tmp_path / "ref.json", _g2([PINNED_SKIP])), _write(tmp_path / "impl.json", _g2([PINNED_SKIP])),
              "ref", str(attempt / "target-hover-pointer-unreachable.json"))
    result = tmp_path / "result.txt"
    body = "\n".join([
        _function(_fence(HSC), "latka94_record_pointer_unreachable"),
        f'LATKA94_HELPER="{HELPER}"; RESULT="{result}"; VP_LABEL=1440x900',
        "POINTER_UNREACHABLE_COUNT=0; UNMEASURABLE_COUNT=0",
        f'latka94_record_pointer_unreachable .header__skip "{attempt}" pointer-unreachable',
        'echo "$POINTER_UNREACHABLE_COUNT $UNMEASURABLE_COUNT"',
    ])
    proc = subprocess.run(["bash", "-c", body], capture_output=True, text=True, timeout=60)
    assert proc.stdout.strip() == "1 0", proc.stdout + proc.stderr
    line = result.read_text(encoding="utf-8").strip()
    assert "out of pointer reach on both sides (document or pinned viewport frame)" in line
    text = line + "\n# hover-pointer-unreachable: count=1 (not measured transitions, not unmeasurable)\n"
    from ui_clone import evidence_validation as ev
    error, targets = ev._pointer_unreachable_targets(tmp_path, text)
    assert error is None and targets == {(".header__skip", "1440x900")}, error


# ── insert-only against the 0a674b8 preimage ───────────────────────────────

def _preimage(rel: str) -> str | None:
    for repo in (ROOT, os.environ.get("LATKA94B_PREIMAGE_GIT", ""), os.environ.get("LATKA94_PREIMAGE_GIT", "")):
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
    # latka 94c (IMSsensory): later insert-only hunks carry their own fences.
    stripped = _strip_later_fences_94c(stripped, pre)
    assert stripped == pre


def _strip_later_fences_94c(text: str, pre: str) -> str:
    """Drop fenced latka blocks absent from the preimage, except 94b (latka 94c, IMSsensory)."""
    known = set(re.findall(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)$", pre, flags=re.M))
    known.add("94b")

    def drop(match: re.Match) -> str:
        return match.group(0) if match.group(1) in known else ""

    return re.sub(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)\n.*?^[ \t]*# <<< latka \1\n",
                  drop, text, flags=re.S | re.M)


# >>> latka 94d (IMSsensory)
# Modified by IMSsensory (fork): latka 94d (IMSsensory) - the insert-only test
# above removes the whole 94b block before it compares with 0a674b8, so a change
# inside the 94b block passed (review round 22 IO1, 2 of 2 in VTC and HSC). The
# text of every 94b block is pinned here by SHA-256. Later fenced blocks absent
# from the preimage, nested inside the 94b block too, are dropped first. The
# hash is a constant because the latka 94b applier lives outside git (tmp/), so
# a clean checkout cannot regenerate the block text from it.
_LATKA94D_BLOCK_SHA256 = {
    "scripts/verify/video-transition-compare.sh": (
        "df925dc9708244823474334b3ca881a3e9b18aef738394187320c9482de3e22b",
    ),
    "skills/visual-debug/scripts/hover-state-compare.sh": (
        "5b71ad195177b8fdd060e0a50324f0e123044551d5ecde36a70270c72605b36c",
    ),
}


def _latka94d_own_blocks(text: str, pre: str) -> list[str]:
    known = set(re.findall(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)$", pre, flags=re.M))
    known.add("94b")
    found = set(re.findall(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)$", text, flags=re.M))
    for ident in sorted(found - known):
        text = re.sub(rf"^[ \t]*# >>> latka {ident} \(IMSsensory\)\n.*?^[ \t]*# <<< latka {ident}\n",
                      "", text, flags=re.S | re.M)
    return re.findall(rf"^[ \t]*{re.escape(BEGIN)}\n.*?^[ \t]*{re.escape(END)}\n", text, flags=re.S | re.M)


@pytest.mark.parametrize("path", [VTC, HSC])
def test_latka94d_own_block_text_is_pinned(path: Path) -> None:
    import hashlib

    rel = str(path.relative_to(ROOT))
    pre = _preimage(rel)
    if pre is None:
        pytest.skip("preimage revision not reachable")
    blocks = _latka94d_own_blocks(path.read_text(encoding="utf-8"), pre)
    digests = tuple(hashlib.sha256(block.encode("utf-8")).hexdigest() for block in blocks)
    assert digests == _LATKA94D_BLOCK_SHA256[rel]
# <<< latka 94d
