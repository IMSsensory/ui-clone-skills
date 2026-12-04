"""Regression (latka 90, fork IMSsensory): symmetric lazy-image settle in
capture_target_roi.

The forced (impl) branch of capture_target_roi walked to the bottom, switched
lazy images to eager and waited for pending == 0 (4 s budget) before any
candidate rect was read; the unforced (reference) branch did not. In es43/es44
the reference picked `.utility a` at scrollY 8062 = maxScrollY of the
half-loaded page (docHeight 8962); the impl, fully loaded (docHeight 9169,
maxScrollY 8269), was forced to 8062, the target lay 207 px below the viewport
and the run ended forced-scroll-state-unavailable (4 of 4 tries).

Both branches now call one settleLazyImages() before the first candidate is
read; the unforced branch then returns to the scroll position it had before the
wait. The sidecar carries the receipt as lazySettle.

The dynamic tests run the REAL capture_target_roi shell function with a stub
agent-browser that hands the expanded eval script to node, against a fake DOM
with a virtual clock. No browser is started.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"
MARKER = "latka 90 (IMSsensory)"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const sc = JSON.parse(process.env.LATKA90_SCENARIO);
const code = fs.readFileSync(process.argv[2], 'utf8');
let now = 0;
let seq = 0;
const timers = [];
const log = { scrollTo: [], eagerSet: 0 };
const g = {};
g.window = g;
g.innerWidth = sc.viewW || 1440;
g.innerHeight = sc.viewH || 900;
let docHeight = sc.docHeight;
const rootStyle = { scrollBehavior: sc.rootScrollBehavior || '' };
const maxScroll = () => Math.max(0, docHeight - g.innerHeight);
g.scrollX = 0;
g.scrollY = Math.max(0, Math.min(maxScroll(), sc.initialScrollY || 0));
g.scrollTo = (a, b) => {
  let x; let y; let behavior = null;
  if (a && typeof a === 'object') {
    x = a.left === undefined ? g.scrollX : a.left;
    y = a.top === undefined ? g.scrollY : a.top;
    behavior = a.behavior === undefined ? null : a.behavior;
  } else { x = a; y = b; }
  y = Math.max(0, Math.min(maxScroll(), Number(y) || 0));
  g.scrollX = Number(x) || 0;
  g.scrollY = y;
  log.scrollTo.push({ y, behavior, rootScrollBehavior: rootStyle.scrollBehavior, docHeight, t: now });
};
g.performance = { now: () => now };
g.setTimeout = (fn, ms) => { seq += 1; timers.push({ t: now + (ms || 0), fn, s: seq }); return seq; };
g.requestAnimationFrame = (fn) => g.setTimeout(() => fn(now), 16);
g.Event = class { constructor(type) { this.type = type; } };
g.dispatchEvent = () => true;
const images = [];
const n = sc.images || 0;
for (let i = 0; i < n; i += 1) {
  const img = { complete: !!sc.preloaded, _loading: sc.preloaded ? 'eager' : 'lazy', _sched: false };
  Object.defineProperty(img, 'loading', {
    get() { return this._loading; },
    set(v) {
      this._loading = v;
      if (v === 'eager' && !this._sched && !this.complete) {
        this._sched = true;
        log.eagerSet += 1;
        if (!sc.neverComplete) {
          g.setTimeout(() => { img.complete = true; docHeight += sc.growth / n; }, sc.loadMs);
        }
      }
    }
  });
  images.push(img);
}
if (sc.preloaded) docHeight += sc.growth || 0;
const mk = (spec, i) => ({
  tagName: 'A', id: '', classList: ['t' + i], parentElement: null, textContent: 'link',
  _top() { return spec.fromBottom !== undefined ? docHeight - spec.fromBottom : spec.top; },
  getBoundingClientRect() {
    const y = this._top() - g.scrollY;
    return { x: spec.left, y, left: spec.left, top: y, width: spec.width, height: spec.height,
      right: spec.left + spec.width, bottom: y + spec.height };
  },
  scrollIntoView() { g.scrollTo(0, this._top() + spec.height / 2 - g.innerHeight / 2); },
  contains(o) { return o === this; },
  getAnimations() { return []; },
  matches() { return false; }
});
const targets = (sc.targets || []).map(mk);
g.document = {
  documentElement: { get scrollHeight() { return docHeight; }, style: rootStyle },
  body: { get scrollHeight() { return docHeight; } },
  get images() { return images; },
  querySelectorAll(sel) { return sel === sc.selector ? targets.slice() : []; },
  elementsFromPoint() { return []; }
};
g.getComputedStyle = () => ({
  display: 'block', visibility: 'visible', opacity: '1', pointerEvents: 'auto',
  transitionProperty: 'color', transitionDuration: '0.3s', transitionDelay: '0s',
  transitionTimingFunction: 'ease', backgroundColor: 'rgba(0, 0, 0, 0)', color: 'rgb(0, 0, 0)',
  borderTopColor: '', borderRightColor: '', borderBottomColor: '', borderLeftColor: '',
  transform: 'none', filter: 'none', boxShadow: 'none', textDecorationLine: 'none',
  textDecorationColor: '', fontWeight: '400', letterSpacing: 'normal'
});
const ctx = vm.createContext(g);
const p = vm.runInContext(code, ctx);
let done = false; let result; let err;
p.then((v) => { done = true; result = v; }, (e) => { done = true; err = e; });
(async () => {
  for (let i = 0; i < 500000 && !done; i += 1) {
    await new Promise((r) => setImmediate(r));
    if (done) break;
    if (!timers.length) { err = new Error('stalled'); break; }
    timers.sort((a, b) => (a.t - b.t) || (a.s - b.s));
    const tm = timers.shift();
    now = Math.max(now, tm.t);
    tm.fn();
  }
  fs.writeFileSync(process.env.LATKA90_LOG, JSON.stringify({
    ...log, images: images.map((i) => ({ complete: i.complete, loading: i.loading })),
    finalScrollY: g.scrollY, docHeight, now, rootScrollBehavior: rootStyle.scrollBehavior
  }));
  if (err) { console.error(String((err && err.stack) || err)); process.exit(3); }
  process.stdout.write(JSON.stringify(result));
})();
"""


def _script() -> str:
    return VTC.read_text(encoding="utf-8")


def _function(script: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", script, re.S | re.M)
    assert match, name
    return match.group(0)


def _capture_js(script: str) -> str:
    capture = _function(script, "capture_target_roi")
    return capture.split('eval "(async () => {', 1)[1].split('})()" > "$out"', 1)[0]


ES43 = {
    "selector": ".utility a",
    "docHeight": 8962,
    "growth": 207,
    "images": 3,
    "loadMs": 800,
    "targets": [
        {"fromBottom": 100, "height": 20, "left": 100, "width": 80},
        {"fromBottom": 100, "height": 20, "left": 200, "width": 80},
        {"fromBottom": 100, "height": 20, "left": 300, "width": 80},
    ],
}


def _run(tmp_path: Path, scenario: dict, *forced: str, tag: str = "run") -> tuple[dict, dict]:
    harness = tmp_path / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    script = _script()
    body = "\n".join(
        [
            _function(script, "hover_state_snapshot_js"),
            _function(script, "target_center_from_rect"),
            _function(script, "capture_target_roi"),
            'sleep() { :; }',
            'agent-browser() {',
            '  if [ "$3" = eval ]; then printf "%s" "$4" > "$LATKA90_JS"; node "$LATKA90_HARNESS" "$LATKA90_JS"; return $?; fi',
            '  return 0',
            '}',
            'VIEW_W=1440; VIEW_H=900',
            'capture_target_roi "$@"',
        ]
    )
    out = tmp_path / f"{tag}.raw.json"
    log = tmp_path / f"{tag}.log.json"
    env = dict(os.environ)
    env.update(
        LATKA90_SCENARIO=json.dumps(scenario),
        LATKA90_JS=str(tmp_path / f"{tag}.js"),
        LATKA90_HARNESS=str(harness),
        LATKA90_LOG=str(log),
    )
    selector = scenario["selector"]
    proc = subprocess.run(
        ["bash", "-c", body, "capture", "sess", selector, "", str(out), *forced],
        env=env, capture_output=True, text=True, timeout=120,
    )
    raw = out.read_text(encoding="utf-8").strip()
    assert raw, proc.stderr + (out.with_name(out.name + ".stderr").read_text() if out.with_name(out.name + ".stderr").exists() else "")
    value = json.loads(raw)
    while isinstance(value, str):
        value = json.loads(value)
    return value, json.loads(log.read_text(encoding="utf-8"))


# ── static contract ─────────────────────────────────────────────────────────


def test_one_settle_function_called_once_before_the_first_selection() -> None:
    js = _capture_js(_script())
    assert js.count("const settleLazyImages = async () => {") == 1
    assert js.count("await settleLazyImages()") == 1
    call = js.index("const lazySettle = await settleLazyImages();")
    assert call < js.index("let selected = selectVisibleCandidate();")
    # the call is outside the forced branch: it precedes the forced if
    assert call < js.index("if (forcedScrollY !== null) {\n      const boundedForcedScrollY")
    assert "const lazySettleBudgetMs = 4000;" in js


def test_settle_function_carries_the_former_forced_wait() -> None:
    js = _capture_js(_script())
    fn = js.split("const settleLazyImages = async () => {", 1)[1].split("\n    };\n", 1)[0]
    assert "window.scrollTo({ left: window.scrollX, top: maxScrollY(), behavior: 'instant' });" in fn
    assert "img.loading = 'eager';" in fn
    assert "pendingImages() > 0 && performance.now() - imagesStartedAt < lazySettleBudgetMs" in fn
    for key in ("docHeightBefore", "docHeightAfter", "pendingAfter", "waitedMs", "scrollYBefore"):
        assert key in fn


def test_unforced_branch_restores_the_scroll_before_the_wait() -> None:
    js = _capture_js(_script())
    branch = js.split("    } else {\n", 1)[1].split("\n    lazySettle.scrollYAfter", 1)[0]
    assert "lazySettle.scrollYBefore" in branch
    assert "document.documentElement.style.scrollBehavior = 'auto';" in branch
    assert "window.scrollTo(window.scrollX, restoreScrollY);" in branch
    assert "await settle();" in branch


def test_receipt_in_every_sidecar_shape_and_markers() -> None:
    script = _script()
    js = _capture_js(script)
    assert js.count("        lazySettle\n      });") == 2
    assert js.count("      lazySettle,\n      selection: {") == 1
    assert script.count("// Modified by IMSsensory (fork): " + MARKER) == 6
    assert '"' not in js.split("const lazySettleBudgetMs", 1)[1].split("const colorAlpha", 1)[0]


def test_restore_rewrite_keeps_the_capture_receipt() -> None:
    # restore_visible_target_rect rewrites target-rect.raw.json during the action;
    # measured live (proba latka 90): without this carry the receipt was gone.
    restore = _function(_script(), "restore_visible_target_rect")
    assert "      lazySettle: previousTargetPayload.lazySettle || null,\n" in restore
    assert "const previousTargetPayload = $target_payload_json;" in restore


# ── dynamic, fake DOM through the real shell function ───────────────────────


@needs_node
def test_es43_reference_and_impl_meet_on_the_loaded_page(tmp_path: Path) -> None:
    ref, ref_log = _run(tmp_path, ES43, tag="ref")
    assert ref["found"] is True
    assert ref["lazySettle"]["docHeightBefore"] == 8962
    assert ref["lazySettle"]["docHeightAfter"] == 9169
    assert ref["lazySettle"]["pendingAfter"] == 0
    assert ref["lazySettle"]["eagerSwitched"] == 3
    assert ref["scrollState"]["scrollY"] == 8269
    assert ref["scrollState"]["maxScrollY"] == 8269
    assert ref_log["eagerSet"] == 3

    impl, _ = _run(
        tmp_path, ES43, str(ref["matchIndex"]), str(ref["scrollState"]["scrollY"]), tag="impl"
    )
    assert impl["found"] is True, impl
    assert impl["scrollState"]["scrollY"] == 8269
    assert impl["matchIndex"] == ref["matchIndex"]
    assert impl["lazySettle"]["pendingAfter"] == 0
    assert impl["lazySettle"]["docHeightAfter"] == 9169


@needs_node
def test_es43_forced_8062_on_the_loaded_impl_is_still_unavailable(tmp_path: Path) -> None:
    # Guard on the harness itself: the pre-patch reference scrollY reproduces the failure.
    impl, _ = _run(tmp_path, ES43, "0", "8062", tag="impl8062")
    assert impl["found"] is False
    assert impl["reason"] == "forced-scroll-state-unavailable"
    assert impl["lazySettle"]["docHeightAfter"] == 9169


@pytest.mark.parametrize("start", [0, 300])
@needs_node
def test_unforced_side_returns_to_its_starting_scroll(tmp_path: Path, start: int) -> None:
    scenario = dict(ES43, initialScrollY=start, rootScrollBehavior="smooth",
                    targets=[{"top": start + 50, "height": 20, "left": 100, "width": 80}])
    ref, log = _run(tmp_path, scenario, tag=f"top{start}")
    assert ref["found"] is True
    assert ref["lazySettle"]["scrollYBefore"] == start
    assert ref["lazySettle"]["scrollYAfter"] == start
    assert ref["selection"]["scrollY"] == start
    assert ref["fallbackReason"] is None
    # bottom first, then back to the start with the root pinned to auto, root style restored
    assert log["scrollTo"][0]["y"] == 8062
    back = log["scrollTo"][1]
    assert back["y"] == start and back["rootScrollBehavior"] == "auto"
    assert log["rootScrollBehavior"] == "smooth"


@pytest.mark.parametrize("forced", [(), ("0", "8269")])
@needs_node
def test_budget_is_four_seconds_on_both_sides(tmp_path: Path, forced: tuple) -> None:
    scenario = dict(ES43, neverComplete=True)
    value, log = _run(tmp_path, scenario, *forced, tag="budget" + str(len(forced)))
    settle = value["lazySettle"]
    assert settle["pendingAfter"] == 3
    assert 4000 <= settle["waitedMs"] <= 4100
    assert settle["budgetMs"] == 4000
    assert all(img["loading"] == "eager" for img in log["images"])


@needs_node
def test_loaded_page_does_not_wait(tmp_path: Path) -> None:
    scenario = dict(ES43, preloaded=True)
    value, log = _run(tmp_path, scenario, tag="preloaded")
    assert value["found"] is True
    assert value["lazySettle"]["waitedMs"] == 0
    assert value["lazySettle"]["eagerSwitched"] == 0
    assert value["lazySettle"]["docHeightBefore"] == value["lazySettle"]["docHeightAfter"] == 9169
    assert value["scrollState"]["scrollY"] == 8269


@needs_node
def test_receipt_on_absent_selector(tmp_path: Path) -> None:
    scenario = dict(ES43, targets=[])
    value, _ = _run(tmp_path, scenario, tag="absent")
    assert value["found"] is False
    assert value["reason"] == "selector-absent"
    assert value["lazySettle"]["pendingAfter"] == 0
    assert value["lazySettle"]["docHeightAfter"] == 9169
