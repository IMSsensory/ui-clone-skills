"""Regression (latka 83, fork IMSsensory): the hover target loop.

Three defects measured on es32 (HEAD f65ec8d), all exercised here against the
real scripts with stubbed browser / inner compare:

1. hover-state-compare.sh read its target list on the loop's stdin
   (`while read ...; done < "$VP_TARGETS"`) and every child inherited it.
   ffmpeg in video-transition-compare.sh (no -nostdin) reads stdin while it
   extracts frames, so the first target that reached extraction ate the rest
   of the list: es27/es29/es33 measured 1 target of 12.
2. The selector went into MEASURED_SEL_FILE before the measurement, so a
   target that ended unmeasurable (es32 `a`, status 141) was reported to the
   fallback probe as "covered by measured run" and got no verdict at all.
3. `agent-browser ... 2>&1 | head -1` under `set -euo pipefail`: when the
   client prints a second line after head has exited, it dies of SIGPIPE and
   the whole compare exits 141 (es32 `a`: one Chrome warning line, then only
   the EXIT-trap closes).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOVER = ROOT / "skills" / "visual-debug" / "scripts" / "hover-state-compare.sh"
VTC = ROOT / "scripts" / "verify" / "video-transition-compare.sh"

LIVE_CAPTURE_BRANCH = "live-capture: agent-browser CDP hover plus DOM hover events"
TARGETS = [".alpha-link", ".beta-button", ".gamma-card"]

# agent-browser stub for the hover gate: every command succeeds; the presence
# probe eval answers "rendered" for every selector it was asked about.
AB_STUB = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$LATKA83_AB_LOG"
for arg in "$@"; do
  case "$arg" in
    *"atob('"*)
      python3 - "$arg" <<'EOPY'
import base64, json, re, sys
m = re.search(r"atob\('([^']*)'\)", sys.argv[1])
sels = json.loads(base64.b64decode(m.group(1))) if m else []
print(json.dumps(json.dumps({s: "rendered" for s in sels})))
EOPY
      exit 0
      ;;
  esac
done
exit 0
"""


def _spec(targets: list[str]) -> dict:
    return {
        "schemaVersion": 2,
        "source": "scripts/extract/capture-region-artifacts.py",
        "placeholder": False,
        "provenance": {"kind": "live-capture", "url": "https://ref.example"},
        "transitions": [
            {
                "id": f"{i:02d}-auto-hover-{i}",
                "target": target,
                "trigger": "hover",
                "bundle_branch": LIVE_CAPTURE_BRANCH,
                "animation": {"type": "transition", "property": "color"},
            }
            for i, target in enumerate(targets)
        ],
    }


def _write_ref(tmp_path: Path, targets: list[str]) -> Path:
    ref = tmp_path / "ref"
    ref.mkdir()
    rules = [
        {"selector": f"{t}:hover", "activation": t, "affected": t} for t in targets
    ]
    (ref / "hover-css-rules.json").write_text(json.dumps({"rules": rules}), encoding="utf-8")
    (ref / "regions.json").write_text(json.dumps({"regions": []}), encoding="utf-8")
    (ref / "transition-spec.json").write_text(json.dumps(_spec(targets)), encoding="utf-8")
    return ref


def _run_hover_gate(tmp_path: Path, compare_body: str, targets: list[str]) -> tuple[str, str, int, list[str]]:
    """Run the real hover-state-compare.sh with a stub inner compare.

    Same mechanism as tests/gates/test_hover_state_cap.py: PLUGIN_ROOT points at
    a tree whose scripts/verify/video-transition-compare.sh is the stub."""
    plugin_root = tmp_path / "plugin"
    verify = plugin_root / "scripts" / "verify"
    verify.mkdir(parents=True)
    invocations = tmp_path / "compare-invocations.txt"
    invocations.write_text("", encoding="utf-8")
    compare = verify / "video-transition-compare.sh"
    compare.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$5" >> "$HOVER_STUB_INVOCATIONS"\n' + compare_body,
        encoding="utf-8",
    )
    compare.chmod(0o755)
    cleanup = verify / "cleanup-sessions.sh"
    cleanup.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    cleanup.chmod(0o755)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "agent-browser").write_text(AB_STUB, encoding="utf-8")
    (fake_bin / "agent-browser").chmod(0o755)
    (fake_bin / "sleep").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (fake_bin / "sleep").chmod(0o755)
    temp_area = tmp_path / "tmp"
    temp_area.mkdir()

    ref = _write_ref(tmp_path, targets)
    env = {k: v for k, v in os.environ.items() if k not in {"VIEWPORTS", "MAX_HOVER_TARGETS"}}
    env.update({
        "PLUGIN_ROOT": str(plugin_root),
        "HOVER_STUB_INVOCATIONS": str(invocations),
        "LATKA83_AB_LOG": str(tmp_path / "ab-calls.txt"),
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "TMPDIR": str(temp_area),
    })
    proc = subprocess.run(
        ["bash", str(HOVER), "https://ref.example", "https://impl.example", "l83", str(ref)],
        capture_output=True, text=True, timeout=240, env=env, stdin=subprocess.DEVNULL,
    )
    result_path = ref / "transitions" / "hover-state-result.txt"
    result = result_path.read_text(encoding="utf-8") if result_path.exists() else ""
    scheduled = [
        line.partition(":")[2]
        for line in invocations.read_text(encoding="utf-8").splitlines()
    ]
    return result, proc.stdout + proc.stderr, proc.returncode, scheduled


@pytest.mark.parametrize(
    "compare_body",
    [
        # first attempt reads stdin to EOF (what ffmpeg did) and is clean
        "cat > /dev/null\nexit 0\n",
        # retryable first attempt and its retry both read stdin to EOF
        "cat > /dev/null\nexit 2\n",
    ],
    ids=["first-attempt", "retry"],
)
def test_stdin_reading_compare_does_not_truncate_the_target_loop(
    tmp_path: Path, compare_body: str
) -> None:
    result, output, _code, scheduled = _run_hover_gate(tmp_path, compare_body, TARGETS)
    assert sorted(set(scheduled)) == sorted(TARGETS), (scheduled, output)
    assert "# coverage: measured=3 " in result, result


def test_unmeasurable_target_is_not_reported_as_covered(tmp_path: Path) -> None:
    """A target whose compare ends unmeasurable (status 141) must still get a
    fallback-probe verdict; only clean/divergent targets count as covered."""
    body = (
        'case "$5" in *.beta-button) exit 141 ;; esac\n'
        "exit 0\n"
    )
    result, output, _code, scheduled = _run_hover_gate(tmp_path, body, TARGETS)
    assert sorted(set(scheduled)) == sorted(TARGETS), (scheduled, output)
    assert re.search(r"\.beta-button unmeasurable .*hard comparator status 141", result), result
    assert "all planned hover entries covered by measured runs" not in result, result
    assert "▸ per-entry fallback probe (measured runs: 3)" in output, output
    # The probe samples the unmeasurable entry and skips only the measured ones.
    assert "▸ probing 01-auto-hover-1" in result, result
    assert "01-auto-hover-1 covered by measured run" not in result, result
    assert "▸ 00-auto-hover-0 covered by measured run" in result, result
    assert "▸ 02-auto-hover-2 covered by measured run" in result, result


VTC_AB_TWO_LINES = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$LATKA83_AB_LOG"
echo "Chrome 158.0.8127.88 is behind the current stable release (stub)"
/bin/sleep 0.3
echo "Done (stub)"
exit 0
"""


def test_two_line_agent_browser_output_does_not_kill_compare_with_sigpipe(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "agent-browser").write_text(VTC_AB_TWO_LINES, encoding="utf-8")
    (fake_bin / "agent-browser").chmod(0o755)
    (fake_bin / "sleep").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (fake_bin / "sleep").chmod(0o755)
    calls = tmp_path / "ab-calls.txt"
    env = dict(os.environ)
    env.update({
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "LATKA83_AB_LOG": str(calls),
        "TMPDIR": str(tmp_path),
    })
    proc = subprocess.run(
        ["bash", str(VTC), "l83vtc", "https://ref.example", "https://impl.example",
         str(tmp_path / "out"), "hover:.alpha-link"],
        capture_output=True, text=True, timeout=240, env=env, stdin=subprocess.DEVNULL,
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode != 141, output
    logged = calls.read_text(encoding="utf-8")
    # The script got past the first `open | ...` of the reference side.
    assert "--session l83vtc-orig set viewport" in logged, logged


def _logical_lines(code: str) -> list[tuple[int, str]]:
    """Shell lines with backslash continuations joined, numbered by first line.

    A comment line never continues (bash ignores a trailing backslash there),
    so `ffmpeg \\` followed by its options on the next line is one command.
    """
    # Modified by IMSsensory (fork): latka 83b (IMSsensory) - join continuations
    # before the -nostdin check (Codex HL5: `ffmpeg \` + options below slipped by).
    joined: list[tuple[int, str]] = []
    start, buf = 0, ""
    for n, line in enumerate(code.splitlines(), 1):
        if not buf:
            start = n
        stripped = line.rstrip()
        if stripped.endswith("\\") and not (not buf and line.lstrip().startswith("#")):
            buf += stripped[:-1] + " "
            continue
        joined.append((start, buf + line))
        buf = ""
    if buf:
        joined.append((start, buf))
    return joined


def test_every_ffmpeg_in_video_transition_compare_ignores_stdin() -> None:
    code = VTC.read_text(encoding="utf-8")
    calls = [
        (n, line)
        for n, line in _logical_lines(code)
        if re.search(r"\bffmpeg\s+-", line) and not line.lstrip().startswith("#")
    ]
    assert len(calls) >= 5, calls
    missing = [(n, " ".join(line.split())) for n, line in calls if "-nostdin" not in line]
    assert not missing, missing
