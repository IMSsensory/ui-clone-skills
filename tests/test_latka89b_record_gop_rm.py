"""Regression (latka 89b, fork IMSsensory): the rm of stale record-gop.json
receipts used a literal backslash-n instead of a line continuation, so bash
passed an extra argument "n" to rm (removing ./n in the caller's cwd)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"
BACKSLASH = chr(92)


def _rm_statement() -> str:
    text = VTC.read_text(encoding="utf-8")
    match = re.search(
        r'^rm -f "\$OUT_DIR/ref-video/record-gop\.json".*?\|\| true$', text, re.M | re.S
    )
    assert match, "record-gop rm statement not found"
    return match.group(0)


def test_no_literal_backslash_n_in_rm_statement():
    assert BACKSLASH + "n " not in _rm_statement()


def test_rm_receives_exactly_three_receipt_paths():
    stmt = _rm_statement().replace("rm -f", "printf '%s\\n'", 1).replace(" 2>/dev/null || true", "")
    result = subprocess.run(
        ["bash", "-c", "OUT_DIR=/x\n" + stmt], capture_output=True, text=True, check=True
    )
    args = [line for line in result.stdout.split("\n") if line]
    assert args == [
        "/x/ref-video/record-gop.json",
        "/x/impl-video/record-gop.json",
        "/x/refcal-video/record-gop.json",
    ]
