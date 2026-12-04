"""Regression (latka 93, fork IMSsensory): measurement selector normalized to the host.

es46 `.button--text` (synth-hover-css): hover-state-compare derived the affected
selector `.button--text::before` from `.button--text:hover::before
{opacity: 1}`. video-transition-compare.sh queried it with
document.querySelectorAll(), which returns 0 elements for a selector with a
pseudo-element, so the reference sidecar read found:false,
reason:no-rendered-match, matchCount 3, measurementMatchCount 0 and the target
was UNMEASURABLE. The trailing pseudo-element of each comma part is now removed
once, right after TARGET_MEASURE_SELECTOR is set; pseudo-classes stay.

No browser is started. The shell part runs the real vtc block.
"""

from __future__ import annotations

import importlib.util
import json
import re
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"
HELPER = ROOT / "scripts" / "verify" / "lib" / "measure_selector.py"
MARKER = "latka 93 (IMSsensory)"
PREIMAGE_REV = "a8bfc3e"
RECEIPT = "target-measure-selector.json"
ANCHOR = 'TARGET_MEASURE_SELECTOR="${VIDEO_COMPARE_AFFECTED_SELECTOR:-$TARGET_ROI_SELECTOR}"\n'
BLOCK_END = 'TARGET_ROI_FORCED_MATCH_INDEX=""\n'


def _module():
    spec = importlib.util.spec_from_file_location("latka93_measure_selector", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MS = _module()


# ── parser ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("selector, normalized, stripped", [
    (".button--text::before", ".button--text", ["::before"]),
    (".x:hover::before", ".x:hover", ["::before"]),
    (".a::after", ".a", ["::after"]),
    ("li::marker", "li", ["::marker"]),
    ("input::placeholder", "input", ["::placeholder"]),
    ("p::selection", "p", ["::selection"]),
    ("p::first-line", "p", ["::first-line"]),
    ("p::first-letter", "p", ["::first-letter"]),
    ("dialog::backdrop", "dialog", ["::backdrop"]),
    ("a:before", "a", [":before"]),
    ("a:after", "a", [":after"]),
    ("a:first-line", "a", [":first-line"]),
    ("a:FIRST-LETTER", "a", [":FIRST-LETTER"]),
    ("A::BEFORE", "A", ["::BEFORE"]),
    (".a::part(label)", ".a", ["::part(label)"]),
    ("li:nth-child(2n+1)::before", "li:nth-child(2n+1)", ["::before"]),
    ("a:not(.b)::after", "a:not(.b)", ["::after"]),
    ('[data-x="::before"]::before', '[data-x="::before"]', ["::before"]),
    (".nav > li a::after", ".nav > li a", ["::after"]),
    (".a::before, .b:after, .c", ".a, .b, .c", ["::before", ":after"]),
    (".a::before,.a::after", ".a", ["::before", "::after"]),
    (":is(.a, .b)::before", ":is(.a, .b)", ["::before"]),
])
def test_trailing_pseudo_element_is_removed(selector, normalized, stripped):
    receipt = MS.normalize(selector)
    assert receipt["normalized"] == normalized
    assert receipt["strippedPseudo"] == stripped
    assert receipt["original"] == selector


@pytest.mark.parametrize("selector", [
    ".button--text",
    "a:hover",
    "a:not(::before)",
    '[data-x="::before"]',
    "[data-x='a:after']",
    "[data-x=::before]",  # malformed (unquoted): still never cut inside brackets
    "a:not(:first-child)",
    "li:nth-child(2)",
    "a:before-x",
    "a:afterward",
    r".a\:\:before",
    r".a\:after",
    ":is(.a::before, .b)",
    ".a, .b",
])
def test_no_pseudo_element_leaves_selector_byte_for_byte(selector):
    receipt = MS.normalize(selector)
    assert receipt["normalized"] == selector
    assert receipt["strippedPseudo"] == []


@pytest.mark.parametrize("selector", [
    "::before",
    ".x > ::after",
    ".a, ::before",
    ".a::before .b",
    ".a::part(x) > .b",
])
def test_unhosted_or_inner_pseudo_element_is_refused(selector):
    receipt = MS.normalize(selector)
    assert receipt["normalized"] is None
    assert receipt["strippedPseudo"] == []
    assert receipt["reason"]


def test_split_ignores_commas_in_parentheses_brackets_and_strings():
    assert MS.split_top_level(':is(.a, .b), [data-x="1,2"], .c') == [
        ":is(.a, .b)", ' [data-x="1,2"]', " .c"]


# ── CLI ─────────────────────────────────────────────────────────────────────


def _cli(selector, receipt):
    return subprocess.run([sys.executable, str(HELPER), selector, str(receipt)],
                          capture_output=True, text=True)


def test_cli_normalizes_and_writes_receipt(tmp_path):
    receipt = tmp_path / RECEIPT
    proc = _cli(".button--text::before", receipt)
    assert proc.returncode == 0
    assert proc.stdout.strip() == ".button--text"
    data = json.loads(receipt.read_text(encoding="utf-8"))
    assert data["original"] == ".button--text::before"
    assert data["normalized"] == ".button--text"
    assert data["strippedPseudo"] == ["::before"]
    assert data["schemaVersion"] == 1


def test_cli_nothing_to_strip_exit_3_no_receipt(tmp_path):
    receipt = tmp_path / RECEIPT
    proc = _cli("a:not(::before)", receipt)
    assert proc.returncode == 3
    assert proc.stdout.strip() == "a:not(::before)"
    assert not receipt.exists()


def test_cli_refusal_exit_1_receipt_without_normalized(tmp_path):
    receipt = tmp_path / RECEIPT
    proc = _cli("::before", receipt)
    assert proc.returncode == 1
    assert proc.stdout.strip() == "::before"
    data = json.loads(receipt.read_text(encoding="utf-8"))
    assert data["normalized"] is None and data["reason"]


def test_cli_bad_input_exit_2(tmp_path):
    assert _cli("", tmp_path / RECEIPT).returncode == 2


# ── the real vtc block ──────────────────────────────────────────────────────


def _vtc_block():
    script = VTC.read_text(encoding="utf-8")
    start = script.index(ANCHOR)
    end = script.index(BLOCK_END, start)
    return script[start:end]


def _run_block(tmp_path, roi, affected, stale=False):
    out = tmp_path / "out"
    out.mkdir()
    if stale:
        (out / RECEIPT).write_text("{}", encoding="utf-8")
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -euo pipefail\n"
        f'VMC_SCRIPT_DIR="{VTC.parent}"\nOUT_DIR="{out}"\n'
        'TARGET_ROI_SELECTOR="$1"\n'
        + _vtc_block()
        + 'printf "MEASURE=%s\\n" "$TARGET_MEASURE_SELECTOR"\n',
        encoding="utf-8")
    env = dict(os.environ)
    env.pop("VIDEO_COMPARE_AFFECTED_SELECTOR", None)
    if affected is not None:
        env["VIDEO_COMPARE_AFFECTED_SELECTOR"] = affected
    proc = subprocess.run(["bash", str(driver), roi], capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr
    measure = [line[8:] for line in proc.stdout.splitlines() if line.startswith("MEASURE=")]
    return measure[0], out / RECEIPT, proc.stdout


def test_es46_affected_pseudo_element_measures_the_host(tmp_path):
    measure, receipt, stdout = _run_block(tmp_path, ".button--text", ".button--text::before")
    assert measure == ".button--text"
    data = json.loads(receipt.read_text(encoding="utf-8"))
    assert data["original"] == ".button--text::before"
    assert data["strippedPseudo"] == ["::before"]
    assert "Measurement selector: .button--text::before -> .button--text" in stdout


def test_plain_affected_selector_is_untouched_and_stale_receipt_removed(tmp_path):
    measure, receipt, _ = _run_block(tmp_path, ".card", ".card .title", stale=True)
    assert measure == ".card .title"
    assert not receipt.exists()


def test_no_affected_selector_uses_the_action_selector(tmp_path):
    measure, receipt, _ = _run_block(tmp_path, ".card:hover", None)
    assert measure == ".card:hover"
    assert not receipt.exists()


def test_refused_selector_kept_with_receipt(tmp_path):
    measure, receipt, stdout = _run_block(tmp_path, ".x", ".x > ::after")
    assert measure == ".x > ::after"
    assert json.loads(receipt.read_text(encoding="utf-8"))["normalized"] is None
    assert "kept as is" in stdout


def test_empty_selectors_write_nothing(tmp_path):
    measure, receipt, _ = _run_block(tmp_path, "", None, stale=True)
    assert measure == ""
    assert not receipt.exists()


# ── wiring ──────────────────────────────────────────────────────────────────


def test_markers_and_single_assignment():
    script = VTC.read_text(encoding="utf-8")
    assert script.count("# Modified by IMSsensory (fork): " + MARKER) == 1
    assert MARKER in HELPER.read_text(encoding="utf-8")
    assert script.count(ANCHOR) == 1
    assigns = [line.strip() for line in script.splitlines()
               if line.strip().startswith("TARGET_MEASURE_SELECTOR=")]
    assert assigns == [ANCHOR.strip(), 'TARGET_MEASURE_SELECTOR="$L93_NORMALIZED"']
    block = _vtc_block()
    assert 'rm -f "$OUT_DIR/target-measure-selector.json"' in block
    assert script.index(ANCHOR) < script.index("capture_target_roi() {")


def _preimage_script():
    for repo in (ROOT, os.environ.get("LATKA93_PREIMAGE_GIT", "")):
        if not repo:
            continue
        proc = subprocess.run(
            ["git", "-C", str(repo), "show", f"{PREIMAGE_REV}:scripts/verify/video-transition-compare.sh"],
            capture_output=True, text=True)
        if proc.returncode == 0:
            return proc.stdout
    return None


def test_only_the_block_is_added_to_the_preimage():
    pre = _preimage_script()
    if pre is None:
        pytest.skip("preimage revision not reachable")
    script = VTC.read_text(encoding="utf-8")
    # Modified by IMSsensory (fork): latka 94 (IMSsensory) - later insert-only
    # hunks are fenced by markers and removed before the byte comparison.
    # latka 87d (IMSsensory): any later fenced latka hunk, not only 94.
    script = re.sub(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)\n.*?^[ \t]*# <<< latka \1\n", "",
                    script, flags=re.S | re.M)
    block = _vtc_block()[len(ANCHOR):]
    assert script.replace(block, "", 1) == pre
