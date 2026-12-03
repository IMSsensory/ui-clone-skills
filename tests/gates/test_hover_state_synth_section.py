"""Modified by IMSsensory (fork): latka 61 (IMSsensory). The hover-state gate
parser accepts the writer's synth-hover-css section header. Fixture is the real
es19 hover-state-result.txt (2026-12-03): lines 1-20, the clean verdict line of
target `a` and the footer."""

from __future__ import annotations

from pathlib import Path

import pytest

from ui_clone.evidence_validation import hover_state_partial_result

ES19_EXCERPT = (
    "# hover-state-compare\n"
    "# generated: 2026-12-03T14:19:37Z\n"
    "# max targets: 5\n"
    "# exit capture: 0 (mode: hover:<sel>)\n"
    "\n"
    "# spec obligations: 10 hover target(s) from transition-spec.json exempt from MAX_HOVER_TARGETS: a | .button--primary | .button--bordered | .button--text | .button--text-white | .button--icon.button--text-white | .utility a | .footer__social a | .utility-nav .hs-menu-wrapper.hs-menu-flow-horizontal>ul li a | .footer__items a\n"
    "# cap: MAX_HOVER_TARGETS=5 kept 5 of 7 speculative candidate(s); NOT measured by this gate: .card | .project-card\n"
    "\n"
    "# viewports: 1440x900\n"
    "\n"
    "### viewport: 1440x900\n"
    "\n"
    "## .button--bordered (synth-hover-css) [1440x900] — known-skip: all selector matches hidden on BOTH ref and impl at idle; delegated to per-entry fallback probe\n"
    "## .mega-menu .second-level-links .second-level-link a:not(.button) (synth-hover-css) [1440x900] — known-skip: all selector matches hidden on BOTH ref and impl at idle; delegated to per-entry fallback probe\n"
    "## .slb-box (synth-hover-css) [1440x900] — known-skip: all selector matches hidden on BOTH ref and impl at idle; delegated to per-entry fallback probe\n"
    "## a (synth-hover-css) [1440x900]\n"
    "selector: a\n"
    "affected-selector: .utility a\n"
    "\n"
    "\x1b[1m═══ Transition Compare ═══\x1b[0m\n"
    "✅ a clean [1440x900]\n"
    "\n"
    "▸ 00-auto-hover-0 covered by measured run — skipping probe sampling\n"
    "▸ probing 01-auto-hover-1\n"
    "▸ probing 02-auto-hover-2\n"
    "▸ probing 03-auto-hover-3\n"
    "▸ probing 04-auto-hover-4\n"
    "▸ probing 05-auto-hover-5\n"
    "▸ probing 07-auto-hover-9\n"
    "▸ probing 09-auto-hover-11\n"
    "hover-fallback: status=pass verified=1 static=6 failed=0\n"
    "\n"
    "# coverage: measured=1 failed=0 unmeasurable=0 fallbackFailed=0\n"
    "✅ all 1 measured hover target-run(s) within SSIM threshold; fallback probe covered the rest\n"
)

HEADER = "## a (synth-hover-css) [1440x900]\n"


def test_es19_synth_hover_css_section_passes(tmp_path: Path) -> None:
    result = hover_state_partial_result(tmp_path, ES19_EXCERPT)
    assert result is not None
    assert result[0] is True, result
    assert "PASS 1/1" in result[1]


@pytest.mark.parametrize(
    "ttype",
    [
        "hover",
        "css-hover",
        "synth-hover-css",
        "synth-hover-candidate",
        "synth-hover-manifest",
        "scale-on-hover-target",
    ],
)
def test_every_writer_hover_type_is_a_section(tmp_path: Path, ttype: str) -> None:
    body = ES19_EXCERPT.replace(HEADER, f"## a ({ttype}) [1440x900]\n", 1)
    result = hover_state_partial_result(tmp_path, body)
    assert result is not None
    assert result[0] is True, (ttype, result)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (HEADER, "## a (click) [1440x900]\n"),
        (HEADER, "## a (synth-hover-css) [390x844]\n"),
        (HEADER, "## a (synth-hover-css)\n"),
        (HEADER, "## a (synth-hover-css) [1440x900] — known-skip: x\n"),
        ("selector: a\n", ""),
    ],
    ids=["non-hover-type", "other-viewport", "no-viewport", "known-skip", "no-selector"],
)
def test_synth_section_stays_fail_closed(tmp_path: Path, old: str, new: str) -> None:
    assert old in ES19_EXCERPT
    result = hover_state_partial_result(tmp_path, ES19_EXCERPT.replace(old, new, 1))
    assert result is not None
    assert result[0] is False, result
    assert "selector section" in result[1]
