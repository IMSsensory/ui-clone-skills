"""latka 100 (IMSsensory): splash probe paint predicate covers what the capture-states
predicate (fork 78ed9e4 + latka 98) covers: painting pseudo-elements, outline, SVG graphics.

Before latka 100 an overlay candidate painting only through ::before/::after (a CSS
spinner or a full-screen pseudo backdrop) was dropped as paintless, so a splash drawn
that way could never be detected (fail-open)."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "skills" / "visual-debug" / "scripts" / "lib" / "splash-lifecycle-probe.js"

BASE = {"backgroundColor": "rgba(0, 0, 0, 0)", "backgroundImage": "none", "boxShadow": "none",
        "borderTopWidth": "0px", "borderBottomWidth": "0px", "borderLeftWidth": "0px",
        "borderRightWidth": "0px", "borderTopColor": "rgb(0, 0, 0)", "color": "rgb(0, 0, 0)",
        "outlineWidth": "0px", "outlineStyle": "none", "content": "normal"}


def _paints(tag: str, own: dict, before: dict | None = None) -> bool:
    src = f"""
    const probe = require({json.dumps(str(LIB))});
    const base = {json.dumps(BASE)};
    const own = Object.assign({{}}, base, {json.dumps(own)});
    const before = Object.assign({{}}, base, {json.dumps(before or {})});
    global.getComputedStyle = (el, which) => which === "::before" ? before : (which ? base : own);
    const el = {{ tagName: {json.dumps(tag)}, childNodes: [], children: [] }};
    process.stdout.write(JSON.stringify(probe.paintsSelfForTest(el, own)));
    """
    out = subprocess.run(["node", "-e", src], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_latka100_paintless_container_stays_paintless() -> None:
    assert _paints("DIV", {}) is False


def test_latka100_pseudo_element_backdrop_paints() -> None:
    assert _paints("DIV", {}, {"content": '""', "backgroundColor": "rgb(255, 255, 255)"}) is True


def test_latka100_pseudo_element_text_paints() -> None:
    assert _paints("DIV", {}, {"content": '"Loading"'}) is True


def test_latka100_empty_pseudo_without_paint_stays_paintless() -> None:
    assert _paints("DIV", {}, {"content": '""'}) is False


def test_latka100_outline_paints() -> None:
    assert _paints("DIV", {"outlineWidth": "2px", "outlineStyle": "solid"}) is True


def test_latka100_svg_graphics_paint() -> None:
    assert _paints("path", {}) is True
    assert _paints("CIRCLE", {}) is True


def test_latka100_base_rules_kept() -> None:
    assert _paints("IMG", {}) is True
    assert _paints("DIV", {"backgroundColor": "rgb(1, 2, 3)"}) is True
