"""Regression (latka 90b, fork IMSsensory): restore_visible_target_rect rewrites
target-rect.raw.json from a payload built by a python heredoc that carried only
selection and scrollState, so the latka 90 lazySettle receipt read null in 6 of
6 es45 sidecars."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"


def _restore_payload_block() -> str:
    text = VTC.read_text(encoding="utf-8")
    start = text.index("restore_visible_target_rect() {")
    match = re.search(
        r'print\(json\.dumps\(\{\s*"selection": value\.get\("selection"\),(.*?)\}\)\)',
        text[start:],
        re.S,
    )
    assert match, "restore payload heredoc not found"
    return match.group(0)


def test_restore_payload_carries_lazy_settle():
    block = _restore_payload_block()
    assert '"lazySettle": value.get("lazySettle")' in block
    assert '"scrollState": value.get("scrollState")' in block
