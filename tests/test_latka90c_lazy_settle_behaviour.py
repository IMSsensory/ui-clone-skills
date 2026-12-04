"""Behavioural regression (latka 90c, fork IMSsensory): the lazySettle receipt
must flow through restore_visible_target_rect. Latka 90 / 90b only grep the
source text; here both rewrite stages are EXECUTED.

(a) The python heredoc that builds $target_payload_json is extracted from the
    vtc script and run as `python3 - <target_rect_file>` (that is exactly how
    bash feeds it: argv[1] is the raw target-rect file, stdout is captured).
(b) The JS property run inside the eval (selection / lazySettle / scrollState
    of the returned JSON.stringify literal) is extracted from the vtc script and
    evaluated in node with a stub previousTargetPayload, window and maxScrollY.
    The rest of the eval needs a live browser DOM, so only this contiguous
    property run is executed.

LATKA90C_VTC may point at a mutated copy of the script (mutation proof)."""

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
VTC = Path(os.environ.get("LATKA90C_VTC") or ROOT / "scripts" / "verify" / "video-transition-compare.sh")

RECEIPT = {"settled": True, "samples": 7, "reason": "stable", "heightDelta": 0}
SELECTION = {"text": "abc", "anchor": 3}
SCROLL = {"scrollX": 0, "scrollY": 412, "maxScrollY": 2000, "progressY": 0.206}


def _function_text() -> str:
    text = VTC.read_text(encoding="utf-8")
    start = text.index("restore_visible_target_rect() {")
    nxt = re.search(r"^\}\n", text[start:], re.M)
    assert nxt, "end of restore_visible_target_rect not found"
    return text[start : start + nxt.end()]


def _payload_heredoc() -> str:
    fn = _function_text()
    m = re.search(
        r"target_payload_json=\$\(python3 - \"\$target_rect\" <<'PY'\n(.*?)\nPY\n",
        fn,
        re.S,
    )
    assert m, "target_payload_json heredoc not found"
    return m.group(1) + "\n"


def _js_fragment() -> str:
    fn = _function_text()
    m = re.search(
        r"(\n\s*selection: previousTargetPayload\.selection.*?\n\s*scrollState: \{.*?\n\s*\},)\n",
        fn,
        re.S,
    )
    assert m, "restore JS payload properties not found"
    return m.group(1)


def _run_heredoc(tmp_path: Path, payload, *, as_string: bool = False) -> dict:
    script = tmp_path / "heredoc.py"
    script.write_text(_payload_heredoc(), encoding="utf-8")
    raw = tmp_path / "target-rect.raw.json"
    text = json.dumps(payload)
    raw.write_text(json.dumps(text) if as_string else text, encoding="utf-8")
    out = subprocess.run(
        [sys.executable, "-I", str(script), str(raw)],
        capture_output=True, text=True, check=True,
    ).stdout
    return json.loads(out)


def _run_js(previous: dict | None) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    program = (
        "const previousTargetPayload = JSON.parse(process.argv[1]);\n"
        "const window = {scrollX: 0, scrollY: 412};\n"
        "const maxScrollY = () => 2000;\n"
        "const out = {" + _js_fragment() + "};\n"
        "console.log(JSON.stringify(out));\n"
    )
    res = subprocess.run(
        [node, "-e", program, json.dumps(previous)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(res.stdout)


def _rect(**extra) -> dict:
    base = {"matchIndex": 0, "selection": SELECTION, "scrollState": SCROLL, "lazySettle": RECEIPT}
    base.update(extra)
    return base


def test_python_heredoc_carries_receipt_selection_and_scroll(tmp_path):
    out = _run_heredoc(tmp_path, _rect())
    assert out["lazySettle"] == RECEIPT
    assert out["selection"] == SELECTION
    assert out["scrollState"] == SCROLL
    assert set(out) == {"selection", "scrollState", "lazySettle"}


def test_python_heredoc_unwraps_double_encoded_input(tmp_path):
    out = _run_heredoc(tmp_path, _rect(), as_string=True)
    assert out["lazySettle"] == RECEIPT
    assert out["selection"] == SELECTION


def test_python_heredoc_missing_receipt_gives_null_not_crash(tmp_path):
    payload = _rect()
    del payload["lazySettle"]
    out = _run_heredoc(tmp_path, payload)
    assert out["lazySettle"] is None
    assert out["scrollState"] == SCROLL


def test_js_fragment_passes_receipt_through(tmp_path):
    out = _run_js({"selection": SELECTION, "lazySettle": RECEIPT})
    assert out["lazySettle"] == RECEIPT
    assert out["selection"] == SELECTION
    assert out["scrollState"]["scrollY"] == 412
    assert out["scrollState"]["maxScrollY"] == 2000


def test_js_fragment_missing_receipt_is_null(tmp_path):
    out = _run_js({"selection": SELECTION})
    assert out["lazySettle"] is None


def test_python_output_feeds_js_end_to_end(tmp_path):
    payload = _run_heredoc(tmp_path, _rect())
    out = _run_js(payload)
    assert out["lazySettle"] == RECEIPT
    assert out["selection"] == SELECTION
