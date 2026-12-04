"""Modified by IMSsensory (fork): latka 96b (IMSsensory) tests.

Latka 96 bound a transition-spec row to the identical-raster exception when
"hover" was a substring of its trigger, so "not-hover" passed (review round
22 FB1). Latka 96b redefines the helper after the latka 96 block: the
trigger, stripped and lower-cased, must be one of the producer's
HOVER_TRIGGERS, "hover" or "css-hover". Both CLI verbs and the module run
under python -m resolve the redefinition at call time. The insert-only proof
against 7d1b6bb strips later fenced blocks absent from the preimage and pins
the text of the 96b block by SHA-256, so a change inside the block fails.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from ui_clone.gates import hover_probe

ROOT = Path(__file__).resolve().parents[1]
PREIMAGE_REV = "7d1b6bb"
REL = "ui_clone/gates/hover_probe.py"
BEGIN = "# >>> latka 96b (IMSsensory)"
END = "# <<< latka 96b"
BLOCK_SHA256 = "50d6d8aac19004cb42312d468416a662b5c4f136c1a939e16017dddcde42fb89"
EID = "03-auto-hover-3"
SELECTOR = ".button--text"


def _ref(tmp_path: Path, trigger: str) -> Path:
    ref = tmp_path / "ref"
    (ref / "frames").mkdir(parents=True)
    image = Image.new("RGBA", (6, 4), (12, 34, 56, 255))
    image.putpixel((2, 1), (250, 10, 10, 255))
    image.save(ref / "frames" / "idle.png")
    image.save(ref / "frames" / "active.png")
    row = {"id": EID, "trigger": trigger, "target": SELECTOR,
           "animation": {"property": "width"},
           "reference_frames": ["frames/idle.png", "frames/active.png"]}
    (ref / "transition-spec.json").write_text(json.dumps({"transitions": [row]}), encoding="utf-8")
    (tmp_path / "measured.txt").write_text(SELECTOR + "\n", encoding="utf-8")
    return ref


def _module_cli(ref: Path, measured: Path) -> int:
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    return subprocess.run([sys.executable, "-m", "ui_clone.gates.hover_probe",
                           "latka96-measured-identical", str(ref), str(measured)],
                          cwd=str(ROOT), env=env, capture_output=True).returncode


@pytest.mark.parametrize("trigger", ["not-hover", "hoverable", "click-toggle"])
def test_non_hover_trigger_is_not_a_bound_row(tmp_path: Path, trigger: str) -> None:
    ref = _ref(tmp_path, trigger)
    measured = tmp_path / "measured.txt"
    assert hover_probe._latka96_identical_reference_pair(ref, EID) is False
    assert hover_probe.main(["latka96-identical-pair", str(ref), EID]) == 1
    assert hover_probe.main(["latka96-measured-identical", str(ref), str(measured)]) == 1
    assert _module_cli(ref, measured) == 1


@pytest.mark.parametrize("trigger", ["hover", "HOVER ", "css-hover"])
def test_hover_trigger_kinds_stay_bound(tmp_path: Path, trigger: str) -> None:
    ref = _ref(tmp_path, trigger)
    measured = tmp_path / "measured.txt"
    assert hover_probe._latka96_identical_reference_pair(ref, EID) is True
    assert hover_probe.main(["latka96-identical-pair", str(ref), EID]) == 0
    assert hover_probe.main(["latka96-measured-identical", str(ref), str(measured)]) == 0
    assert _module_cli(ref, measured) == 0


def test_the_module_name_resolves_to_the_96b_helper() -> None:
    assert hover_probe._latka96_identical_reference_pair is hover_probe._latka96b_identical_reference_pair
    assert hover_probe._LATKA96B_HOVER_TRIGGERS == frozenset({"hover", "css-hover"})


# Insert-only proof against 7d1b6bb.
def _preimage(rel: str) -> str | None:
    repos = [str(ROOT)] + [os.environ.get(k, "") for k in (
        "LATKA96B_PREIMAGE_GIT", "LATKA96_PREIMAGE_GIT", "LATKA94B_PREIMAGE_GIT")]
    for repo in repos:
        if not repo:
            continue
        proc = subprocess.run(["git", "-C", repo, "show", f"{PREIMAGE_REV}:{rel}"],
                              capture_output=True, text=True)
        if proc.returncode == 0:
            return proc.stdout
    return None


def _strip_later_fences(text: str, pre: str) -> str:
    """Drop fenced latka blocks absent from the preimage, except 96b, nested ones included."""
    known = set(re.findall(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)$", pre, flags=re.M))
    known.add("96b")
    found = set(re.findall(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)$", text, flags=re.M))
    for ident in sorted(found - known):
        text = re.sub(rf"^[ \t]*# >>> latka {ident} \(IMSsensory\)\n.*?^[ \t]*# <<< latka {ident}\n",
                      "", text, flags=re.S | re.M)
    return text


def test_insert_only_one_fenced_block_with_pinned_text() -> None:
    pre = _preimage(REL)
    if pre is None:
        pytest.skip("preimage revision not reachable")
    post = _strip_later_fences((ROOT / REL).read_text(encoding="utf-8"), pre)
    diff = [line for line in difflib.unified_diff(pre.splitlines(), post.splitlines(), lineterm="", n=0)
            if not line.startswith(("---", "+++", "@@"))]
    assert diff and all(line.startswith("+") for line in diff)
    blocks = re.findall(rf"^{re.escape(BEGIN)}\n.*?^{re.escape(END)}\n", post, flags=re.S | re.M)
    assert len(blocks) == 1 and post.count(BEGIN) == post.count(END) == 1
    assert "Modified by IMSsensory (fork): latka 96b (IMSsensory) - " in blocks[0]
    assert hashlib.sha256(blocks[0].encode("utf-8")).hexdigest() == BLOCK_SHA256
    assert post.index("# <<< latka 96\n") < post.index(BEGIN) < post.index("def main(")
    assert post.replace(blocks[0], "", 1) == pre
