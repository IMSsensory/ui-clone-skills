# Modified by IMSsensory (fork): latka 95c (IMSsensory) - thin change proof bounds onset and settle positions.
"""Latka 95c: the thin change proof compares WHERE onset and settle sit, not only the arc.

Codex round 21 (TC1): an implementation delayed by 20 frames with the same ramp
passed the latka 95 proof (arc difference 0). Latka 95c anchors each side at its
own action timing floor and fails when the onset or the settle differs by more
than VIDEO_COMPARE_ARC_DELTA frames. Positive control: the real `.button--text`
reference (tests/fixtures/latka95_button_text_frames.npz) still passes.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "verify" / "lib" / "thin_change_proof.py"
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"
T95 = ROOT / "tests" / "test_latka95_thin_change_proof.py"
FIXTURE = ROOT / "tests" / "fixtures" / "latka95_button_text_frames.npz"
PREIMAGE_REV = "86b9784"
BEGIN = "# >>> latka 95c (IMSsensory)"
END = "# <<< latka 95c"

sys.path.insert(0, str(HELPER.parent))
import thin_change_proof as tcp  # noqa: E402

H, W, BG, INK, FLOOR, ARC = 42, 224, 200, 34, 61, 18
LINE = (32, 12, 210)


def _frames(delay: int, ramp: int = 8, n: int = 150, seed: int = 0, floor: int = FLOOR):
    """A 1 px line that fades in `delay` frames after the action floor over `ramp` frames."""
    rng = np.random.default_rng(seed)
    out = []
    for k in range(1, n + 1):
        frame = np.full((H, W, 3), BG, dtype=np.float64) + rng.integers(-2, 3, size=(H, W, 1))
        start = floor + delay
        level = 0.0 if k < start else min(1.0, (k - start + 1) / ramp)
        y, x0, x1 = LINE
        frame[y, x0:x1 + 1] = BG * (1 - level) + INK * level
        out.append(np.clip(frame, 0, 255).astype(np.uint8))
    return out


def _write(directory: Path, frames) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for index, frame in enumerate(frames, start=1):
        Image.fromarray(np.asarray(frame, dtype=np.uint8)).save(directory / f"f-{index:06d}.png")
    return directory


def _prove(tmp_path: Path, ref, impl, ref_floor=FLOOR, impl_floor=FLOOR):
    r = _write(tmp_path / "ref", ref)
    i = _write(tmp_path / "impl", impl)
    out = tmp_path / tcp.RECEIPT
    line = tcp.prove(str(r), str(ref_floor), str(i), str(impl_floor), str(ARC), "0", str(out))
    return line, json.loads(out.read_text(encoding="utf-8")), out


# ── TC1: a delayed implementation is not a pass ─────────────────────────────

def test_impl_delayed_20_frames_with_the_same_arc_fails(tmp_path: Path) -> None:
    line, receipt, out = _prove(tmp_path, _frames(2), _frames(22, seed=1))
    assert line == "fail component onsets differ by 20 frames from the action onset (>18)", line
    assert receipt["status"] == "fail"
    assert receipt["arcDelta"]["difference"] == 0
    assert receipt["positionDelta"]["onsetDifference"] == 20
    assert receipt["positionDelta"]["settleDifference"] == 20
    assert receipt["positionDelta"]["maximum"] == ARC
    assert tcp.validate(str(out))


def test_impl_early_by_20_frames_fails_too(tmp_path: Path) -> None:
    line, _receipt, _out = _prove(tmp_path, _frames(22), _frames(2, seed=1))
    assert line.startswith("fail component onsets differ by 20 frames"), line


@pytest.mark.parametrize("delay, verdict", [(18, "pass"), (19, "fail")])
def test_onset_edge_18_passes_19_fails(tmp_path: Path, delay: int, verdict: str) -> None:
    line, receipt, out = _prove(tmp_path, _frames(2), _frames(2 + delay, seed=2))
    assert line.split()[0] == verdict, line
    assert receipt["positionDelta"]["onsetDifference"] == delay
    assert receipt["arcDelta"]["difference"] == 0
    assert tcp.validate(str(out))
    if verdict == "pass":
        _kind, r_on, _r_set, i_on, _i_set = line.split()
        assert int(i_on) - int(r_on) == delay
    else:
        assert line == "fail component onsets differ by 19 frames from the action onset (>18)", line


@pytest.mark.parametrize("delay, onset, verdict", [(20, 18, "pass"), (21, 19, "fail")])
def test_onset_edge_alone_with_the_settle_within_limits(tmp_path: Path, delay: int, onset: int,
                                                         verdict: str) -> None:
    # A one-frame step: onset = settle = delay; ref onset +2, settle +9. The
    # settle difference stays 11-12, so only the onset position decides.
    line, receipt, out = _prove(tmp_path, _frames(2), _frames(delay, ramp=1, seed=9))
    position = receipt["positionDelta"]
    assert position["onsetDifference"] == onset
    assert position["settleDifference"] <= ARC
    assert line.split()[0] == verdict, line
    if verdict == "fail":
        assert line == "fail component onsets differ by 19 frames from the action onset (>18)", line
    assert tcp.validate(str(out))


@pytest.mark.parametrize("ramp, settle, verdict", [(19, 18, "pass"), (20, 19, "fail")])
def test_settle_edge_with_onset_and_arc_within_limits(tmp_path: Path, ramp: int, settle: int,
                                                       verdict: str) -> None:
    # ref (delay 2, ramp 8): onset +2, settle +9, arc 7. impl delay 10: onset +11
    # (difference 9); ramp 19 settles 18 frames later than the reference, ramp 20
    # 19 frames (measured: the final energy is a median, not the ramp top); the arc
    # difference stays 9-10, so only the settle position decides.
    line, receipt, out = _prove(tmp_path, _frames(2), _frames(10, ramp=ramp, seed=3))
    position = receipt["positionDelta"]
    assert position["onsetDifference"] == 9
    assert position["settleDifference"] == settle
    assert receipt["arcDelta"]["difference"] <= ARC
    assert line.split()[0] == verdict, line
    if verdict == "fail":
        assert line == "fail component settles differ by 19 frames from the action onset (>18)", line
    assert tcp.validate(str(out))


def test_positions_are_measured_from_each_sides_floor(tmp_path: Path) -> None:
    # The implementation's action floor is 30 frames later (a load lead-in);
    # relative to its floor the line appears at the same time: pass.
    line, receipt, out = _prove(tmp_path, _frames(2), _frames(2, seed=4, floor=FLOOR + 30),
                                FLOOR, FLOOR + 30)
    assert line.split()[0] == "pass", line
    assert receipt["positionDelta"]["onsetDifference"] == 0
    assert tcp.validate(str(out))


# ── positive control: the real .button--text reference ──────────────────────

def _material():
    data = np.load(FIXTURE)
    return list(data["ref"]), FLOOR - int(data["first_frame"]) + 1


def _delayed(frames, floor: int, delay: int):
    held = [frames[floor - 2]] * delay
    return frames[:floor - 1] + held + frames[floor - 1:]


def test_material_button_text_still_passes(tmp_path: Path) -> None:
    ref, floor = _material()
    line, receipt, out = _prove(tmp_path, ref, ref, floor, floor)
    kind, r_on, r_set, i_on, i_set = line.split()
    assert kind == "pass"
    assert (int(r_on) + 49, int(r_set) + 49) == (79, 87)
    assert (r_on, r_set) == (i_on, i_set)
    assert receipt["positionDelta"]["onsetDifference"] == 0
    assert receipt["positionDelta"]["settleDifference"] == 0
    assert tcp.validate(str(out))


@pytest.mark.parametrize("delay, verdict", [(18, "pass"), (19, "fail")])
def test_material_button_text_delayed(tmp_path: Path, delay: int, verdict: str) -> None:
    ref, floor = _material()
    line, receipt, _out = _prove(tmp_path, ref, _delayed(ref, floor, delay), floor, floor)
    assert line.split()[0] == verdict, line
    assert receipt["positionDelta"]["onsetDifference"] == delay


# ── receipt ─────────────────────────────────────────────────────────────────

def test_validate_rejects_a_pass_with_a_shifted_onset(tmp_path: Path) -> None:
    _line, _receipt, out = _prove(tmp_path, _frames(2), _frames(4, seed=5))
    assert tcp.validate(str(out))
    data = json.loads(out.read_text(encoding="utf-8"))
    data["implementation"]["timing"]["onset"] += 25
    data["implementation"]["timing"]["settle"] += 25
    out.write_text(json.dumps(data), encoding="utf-8")
    assert not tcp.validate(str(out))
    data["positionDelta"] = tcp._latka95c_receipt_position(data)
    out.write_text(json.dumps(data), encoding="utf-8")
    assert not tcp.validate(str(out))


def test_validate_rejects_a_pass_without_position(tmp_path: Path) -> None:
    _line, _receipt, out = _prove(tmp_path, _frames(2), _frames(2, seed=6))
    data = json.loads(out.read_text(encoding="utf-8"))
    del data["positionDelta"]
    out.write_text(json.dumps(data), encoding="utf-8")
    assert not tcp.validate(str(out))


def test_non_pass_results_are_untouched(tmp_path: Path) -> None:
    line, receipt, out = _prove(tmp_path, _frames(2), [f for f in _frames(500, seed=7)])
    assert line == "fail implementation shows no proof component on the full ROI"
    assert receipt["positionDelta"] is None
    assert tcp.validate(str(out))


def test_cli_prints_the_position_failure(tmp_path: Path) -> None:
    r = _write(tmp_path / "ref", _frames(2))
    i = _write(tmp_path / "impl", _frames(22, seed=8))
    out = tmp_path / tcp.RECEIPT
    proc = subprocess.run([sys.executable, str(HELPER), "prove", str(r), str(FLOOR), str(i), str(FLOOR),
                           str(ARC), "0", str(out)], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0
    assert proc.stdout.strip() == "fail component onsets differ by 20 frames from the action onset (>18)"
    assert json.loads(out.read_text())["patch95c"] == "latka 95c (IMSsensory)"


# ── insert-only ─────────────────────────────────────────────────────────────

def _preimage(rel: str) -> str | None:
    for repo in (ROOT, os.environ.get("LATKA95C_PREIMAGE_GIT", ""), os.environ.get("LATKA94B_PREIMAGE_GIT", "")):
        if not repo:
            continue
        proc = subprocess.run(["git", "-C", str(repo), "show", f"{PREIMAGE_REV}:{rel}"],
                              capture_output=True, text=True)
        if proc.returncode == 0:
            return proc.stdout
    return None


def _strip_later_fences(text: str, pre: str) -> str:
    """Drop fenced latka blocks absent from the preimage, 95c included (latka 95c, IMSsensory)."""
    known = set(re.findall(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)$", pre, flags=re.M))
    known.discard("95c")

    def drop(match: re.Match) -> str:
        return match.group(0) if match.group(1) in known else ""

    return re.sub(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)\n.*?^[ \t]*# <<< latka \1\n",
                  drop, text, flags=re.S | re.M)


@pytest.mark.parametrize("rel, blocks", [("scripts/verify/lib/thin_change_proof.py", 1),
                                         ("tests/test_latka95_thin_change_proof.py", 2)])
def test_patch_is_insert_only_and_fenced(rel: str, blocks: int) -> None:
    pre = _preimage(rel)
    if pre is None:
        pytest.skip("preimage revision not reachable")
    post = (ROOT / rel).read_text(encoding="utf-8")
    diff = [line for line in difflib.unified_diff(pre.splitlines(), post.splitlines(), lineterm="", n=0)
            if not line.startswith(("---", "+++", "@@"))]
    assert diff and all(line.startswith("+") for line in diff)
    assert post.count(BEGIN) == post.count(END) == blocks
    assert _strip_later_fences(post, pre) == pre
    for block in re.findall(re.escape(BEGIN) + r"\n.*?" + re.escape(END), post, flags=re.S):
        assert "Modified by IMSsensory (fork): latka 95c (IMSsensory) - " in block


@pytest.mark.parametrize("rel", ["scripts/verify/video-transition-compare.sh",
                                 "scripts/verify/lib/hover_index_scan.py"])
def test_comparator_files_are_untouched(rel: str) -> None:
    pre = _preimage(rel)
    if pre is None:
        pytest.skip("preimage revision not reachable")
    # latka 95d (IMSsensory): a later fenced insert-only hunk is not a change by latka 95c.
    assert _strip_later_fences((ROOT / rel).read_text(encoding="utf-8"), pre) == pre


# >>> latka 95e (IMSsensory)
# Modified by IMSsensory (fork): latka 95e (IMSsensory) - the insert-only test
# above removes every 95c block before it compares with 86b9784, so a change
# inside a 95c block passed (review round 22 IO1, 2 of 2: thin_change_proof.py
# and the latka 95 test). The text of every 95c block is pinned here by
# SHA-256. Later fenced blocks absent from the preimage, nested inside a 95c
# block too, are dropped first. The hash is a constant because the latka 95c
# applier lives outside git (tmp/), so a clean checkout cannot regenerate the
# block text from it.
_LATKA95E_BLOCK_SHA256 = {
    "scripts/verify/lib/thin_change_proof.py": (
        "bd5dc5d1e7d5e7aa9b2fa438cd3a4118716aed53cc44af2061bcbe147a704b81",
    ),
    "tests/test_latka95_thin_change_proof.py": (
        "84d5b56a828e854bb36a05361fef67f5f46173dda90562b44ea008ac1025a561",
        "673e4cccf1e7c56f28f4e8af4cf03d05549f307f2a31908b34e5b38909392ab9",
    ),
}


def _latka95e_own_blocks(text: str, pre: str) -> list[str]:
    known = set(re.findall(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)$", pre, flags=re.M))
    known.add("95c")
    found = set(re.findall(r"^[ \t]*# >>> latka ([0-9]+[a-z]?) \(IMSsensory\)$", text, flags=re.M))
    for ident in sorted(found - known):
        text = re.sub(rf"^[ \t]*# >>> latka {ident} \(IMSsensory\)\n.*?^[ \t]*# <<< latka {ident}\n",
                      "", text, flags=re.S | re.M)
    return re.findall(rf"^[ \t]*{re.escape(BEGIN)}\n.*?^[ \t]*{re.escape(END)}\n", text, flags=re.S | re.M)


@pytest.mark.parametrize("rel", ["scripts/verify/lib/thin_change_proof.py",
                                 "tests/test_latka95_thin_change_proof.py"])
def test_latka95e_own_block_text_is_pinned(rel: str) -> None:
    import hashlib

    pre = _preimage(rel)
    if pre is None:
        pytest.skip("preimage revision not reachable")
    blocks = _latka95e_own_blocks((ROOT / rel).read_text(encoding="utf-8"), pre)
    digests = tuple(hashlib.sha256(block.encode("utf-8")).hexdigest() for block in blocks)
    assert digests == _LATKA95E_BLOCK_SHA256[rel]
# <<< latka 95e
