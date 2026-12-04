"""Regression (latka 89, fork IMSsensory): recorder GOP wrapper.

agent-browser 0.45.0 `record start` encodes raw.webm with the ffmpeg on PATH
(libvpx, no -g): a keyframe every 4.267 s at 30 fps. In es42 the keyframe fell
inside the 5 s hover window at different phases on ref and impl and the hover
gate for `a` failed on 56 of 230 rows. video-transition-compare.sh now
generates an ffmpeg wrapper in $OUT_DIR that adds -g 9999 to the recorder
encode only, puts it on PATH for the recording sessions only, and writes
<side>-video/record-gop.json (gopWrapper used/unused/disabled, raw keyframes).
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
BLOCK_START = "# Modified by IMSsensory (fork): latka 89 (IMSsensory) - recorder GOP wrapper."
BLOCK_END = '\nTARGET_ROI_SELECTOR=""\n'

needs_video_tools = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed",
)

# Full argv agent-browser 0.45.0 passes to ffmpeg (measured proba-c2), minus the output.
RECORDER_ARGV = [
    "-y", "-hide_banner", "-loglevel", "error", "-fpsprobesize", "0", "-probesize", "32",
    "-analyzeduration", "0", "-f", "image2pipe", "-c:v", "png", "-framerate", "30",
    "-i", "pipe:0", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-fps_mode", "vfr",
    "-c:v", "libvpx", "-crf", "18", "-b:v", "8000k", "-deadline", "realtime",
    "-cpu-used", "4", "-pix_fmt", "yuv420p", "-threads", "1",
]


def _script() -> str:
    return VTC.read_text(encoding="utf-8")


def _block() -> str:
    script = _script()
    assert script.count(BLOCK_START) == 1
    return BLOCK_START + script.split(BLOCK_START, 1)[1].split(BLOCK_END, 1)[0]


def _function(script: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", script, re.S | re.M)
    assert match, name
    return match.group(0)


def _write_exe(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def _env(stub_bin: Path, **extra: str) -> dict[str, str]:
    env = {**os.environ, "PATH": f"{stub_bin}:{os.environ['PATH']}"}
    env.pop("UI_CLONE_RECORD_GOP_WRAPPER", None)
    env.update(extra)
    return env


def _out(tmp_path: Path) -> Path:
    return tmp_path / "out"


def _run_block(tmp_path: Path, tail: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    out = _out(tmp_path)
    prelude = "\n".join([
        "set -euo pipefail",
        f"OUT_DIR={out}",
        "SESSION=vt",
        'mkdir -p "$OUT_DIR"/ref-video "$OUT_DIR"/impl-video',
        _block(),
        tail,
    ])
    return subprocess.run(["bash", "-c", prelude], env=env, capture_output=True,
                          text=True, timeout=180, check=False)


@pytest.fixture()
def stub_ffmpeg(tmp_path: Path) -> Path:
    """A fake real ffmpeg that records the argv it receives, one per line."""
    stub_bin = tmp_path / "stub-bin"
    _write_exe(stub_bin / "ffmpeg",
               "#!/usr/bin/env bash\n{ echo \"$#\"; printf '%s\\n' \"$@\"; } > \"$STUB_ARGV\"\n")
    return stub_bin


def _wrapper(tmp_path: Path) -> Path:
    return _out(tmp_path) / ".gop-wrapper" / "bin" / "ffmpeg"


def _call_wrapper(tmp_path: Path, stub_bin: Path, argv: list[str]) -> list[str]:
    argv_file = tmp_path / "argv.txt"
    proc = subprocess.run([str(_wrapper(tmp_path)), *argv], capture_output=True, text=True,
                          timeout=60, check=False,
                          env={**_env(stub_bin), "STUB_ARGV": str(argv_file)})
    assert proc.returncode == 0, proc.stderr
    lines = argv_file.read_text(encoding="utf-8").splitlines()
    return lines[1:1 + int(lines[0])]


def _log_rows(tmp_path: Path) -> list[list[str]]:
    log = _out(tmp_path) / ".gop-wrapper" / "ffmpeg-argv.log"
    return [line.split("\t") for line in log.read_text(encoding="utf-8").splitlines()]


def test_recorder_encode_gets_gop_before_the_output(tmp_path: Path, stub_ffmpeg: Path) -> None:
    proc = _run_block(tmp_path, 'echo "$LATKA89_GOP_STATE|$LATKA89_REAL_FFMPEG"', _env(stub_ffmpeg))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == f"enabled|{stub_ffmpeg / 'ffmpeg'}"
    got = _call_wrapper(tmp_path, stub_ffmpeg, RECORDER_ARGV + ["/x/ref-video/raw.webm"])
    assert got == RECORDER_ARGV + ["-g", "9999", "/x/ref-video/raw.webm"]
    rows = _log_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0][1:3] == ["inject", "/x/ref-video/raw.webm"]


@pytest.mark.parametrize("argv", [
    ["-nostdin", "-i", "a.png", "-i", "b.png", "-lavfi", "ssim", "-f", "null", "-"],
    ["-nostdin", "-y", "-ss", "1", "-i", "raw.webm", "-t", "5", "-c:v", "libvpx-vp9", "working.webm"],
    RECORDER_ARGV + ["/x/raw.mp4"],
    [a for a in RECORDER_ARGV if a != "image2pipe"] + ["/x/raw.webm"],
    ["-f", "image2pipe", "-i", "frames.png", "/x/raw.webm"],
    RECORDER_ARGV + ["-g", "60", "/x/raw.webm"],
    [],
], ids=["ssim", "trim", "mp4-out", "no-image2pipe", "no-pipe-input", "has-g", "empty"])
def test_every_other_call_passes_through_unchanged(tmp_path: Path, stub_ffmpeg: Path,
                                                   argv: list[str]) -> None:
    assert _run_block(tmp_path, "true", _env(stub_ffmpeg)).returncode == 0
    assert _call_wrapper(tmp_path, stub_ffmpeg, argv) == argv
    assert _log_rows(tmp_path)[0][1] == "pass"


def test_switch_off_generates_no_wrapper(tmp_path: Path, stub_ffmpeg: Path) -> None:
    proc = _run_block(tmp_path, 'echo "$LATKA89_GOP_STATE|$LATKA89_GOP_REASON"',
                      _env(stub_ffmpeg, UI_CLONE_RECORD_GOP_WRAPPER="0"))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "disabled|UI_CLONE_RECORD_GOP_WRAPPER=0"
    assert not _wrapper(tmp_path).exists()


def test_wrapper_already_on_path_is_not_its_own_real_ffmpeg(tmp_path: Path) -> None:
    """No recursion: a run whose PATH already resolves ffmpeg to this OUT_DIR's
    wrapper must not bake the wrapper as the real ffmpeg."""
    wrapper_bin = _wrapper(tmp_path).parent
    _write_exe(wrapper_bin / "ffmpeg", "#!/usr/bin/env bash\nexit 0\n")
    proc = _run_block(tmp_path, 'echo "$LATKA89_GOP_STATE|$LATKA89_GOP_REASON"', _env(wrapper_bin))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "disabled|resolved ffmpeg is the wrapper itself"


def _ab_stub(stub_bin: Path) -> None:
    _write_exe(stub_bin / "agent-browser",
               '#!/usr/bin/env bash\necho "$2 $(command -v ffmpeg)"\n')


@pytest.mark.parametrize("session,wrapped", [
    ("vt-orig", True), ("vt-impl", True), ("vt-refcal", True),
    ("vt", False), ("vt-origx", False), ("other-orig", False),
])
def test_only_recording_sessions_see_the_wrapper(tmp_path: Path, stub_ffmpeg: Path,
                                                 session: str, wrapped: bool) -> None:
    _ab_stub(stub_ffmpeg)
    proc = _run_block(tmp_path,
                      f"agent-browser --session {session} open about:blank; command -v ffmpeg",
                      _env(stub_ffmpeg))
    assert proc.returncode == 0, proc.stderr
    first, own = proc.stdout.strip().splitlines()
    expected = _wrapper(tmp_path) if wrapped else stub_ffmpeg / "ffmpeg"
    assert first == f"{session} {expected}"
    assert own == str(stub_ffmpeg / "ffmpeg")  # the script's own ffmpeg stays real


def test_disabled_wrapper_never_reaches_a_recording_session(tmp_path: Path, stub_ffmpeg: Path) -> None:
    _ab_stub(stub_ffmpeg)
    proc = _run_block(tmp_path, "agent-browser --session vt-orig open about:blank",
                      _env(stub_ffmpeg, UI_CLONE_RECORD_GOP_WRAPPER="0"))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == f"vt-orig {stub_ffmpeg / 'ffmpeg'}"


def test_fresh_daemon_closes_the_session_only_when_enabled(tmp_path: Path, stub_ffmpeg: Path) -> None:
    calls = tmp_path / "ab-calls.txt"
    _write_exe(stub_ffmpeg / "agent-browser", f'#!/usr/bin/env bash\necho "$*" >> {calls}\n')
    assert _run_block(tmp_path, "_latka89_fresh_daemon vt-orig", _env(stub_ffmpeg)).returncode == 0
    assert calls.read_text(encoding="utf-8").splitlines() == ["--session vt-orig close"]
    calls.unlink()
    assert _run_block(tmp_path, "_latka89_fresh_daemon vt-orig",
                      _env(stub_ffmpeg, UI_CLONE_RECORD_GOP_WRAPPER="0")).returncode == 0
    assert not calls.exists()


def test_call_sites_open_fresh_daemons_and_write_receipts() -> None:
    script = _script()
    splash = script.split("\n_splash_record() {", 1)[1].split("\n}\n", 1)[0]
    loop = splash.split("for attempt in 1 2 3; do", 1)[1]
    assert loop.index('_latka89_fresh_daemon "$session"') < loop.index("open about:blank")
    assert loop.index('_latka89_record_gop_receipt "$side" "$out_video"') < loop.index("return 0")
    for sess, side, url in (("orig", "ref", "ORIG_URL"), ("impl", "impl", "IMPL_URL")):
        fresh = f'_latka89_fresh_daemon "${{SESSION}}-{sess}"\n'
        opener = f'agent-browser --session "${{SESSION}}-{sess}" open "${url}"'
        assert script.count(fresh) == 1
        assert script.index(fresh) < script.index(opener)
        stop = (f'agent-browser --session "${{SESSION}}-{sess}" record stop 2>&1 | sed -n 1p'
                f'  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail\n'
                f'  # Modified by IMSsensory (fork): latka 89 (IMSsensory) - wrapper state + raw keyframes.\n'
                f'  _latka89_record_gop_receipt {side} "$OUT_DIR/{side}-video/raw.webm"\n')
        assert script.count(stop) == 1
    # The wrapper block is defined before the first recording and never wraps ffmpeg itself.
    assert script.index(BLOCK_START) < script.index("\n_splash_record() {")
    assert not re.search(r"LATKA89_GOP_BIN[^\n]*\bff(mpeg|probe)\s+-", script)


def _record_through(launcher: str, out: Path, env: dict[str, str]) -> None:
    """Pipe 10 s of 30 fps PNG frames into an encode shaped like agent-browser's."""
    src = subprocess.Popen(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
         "-i", "testsrc=s=64x48:r=30:d=10", "-f", "image2pipe", "-c:v", "png", "-"],
        stdout=subprocess.PIPE,
    )
    proc = subprocess.run([launcher, *RECORDER_ARGV, str(out)], stdin=src.stdout, env=env,
                          capture_output=True, timeout=180, check=False)
    src.stdout.close()
    src.wait(timeout=60)
    assert proc.returncode == 0, proc.stderr


def _receipt_only(tmp_path: Path, side: str, raw: Path, state: str, reason: str = "") -> dict:
    """Runs only _latka89_record_gop_receipt, so the wrapper log is not reset."""
    out = _out(tmp_path)
    prelude = "\n".join([
        "set -euo pipefail", f"OUT_DIR={out}",
        f'LATKA89_GOP_STATE={state}; LATKA89_GOP_REASON="{reason}"',
        f"LATKA89_GOP_LOG={out}/.gop-wrapper/ffmpeg-argv.log",
        f"LATKA89_REAL_FFMPEG={shutil.which('ffmpeg')}",
        "_latka89_record_gop_receipt() {"
        + _script().split("\n_latka89_record_gop_receipt() {", 1)[1].split("\nPY\n}\n", 1)[0]
        + "\nPY\n}",
        f"_latka89_record_gop_receipt {side} {raw}",
    ])
    proc = subprocess.run(["bash", "-c", prelude], capture_output=True, text=True,
                          timeout=180, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads((out / f"{side}-video" / "record-gop.json").read_text(encoding="utf-8"))


@needs_video_tools
def test_real_encode_through_wrapper_has_one_keyframe_and_receipt_says_used(tmp_path: Path) -> None:
    env = _env(tmp_path / "none")
    assert _run_block(tmp_path, "true", env).returncode == 0
    raw = _out(tmp_path) / "ref-video" / "raw.webm"
    _record_through(str(_wrapper(tmp_path)), raw, env)
    receipt = _receipt_only(tmp_path, "ref", raw, "enabled")
    assert receipt["gopWrapper"] == "used"
    assert receipt["injectedEncodes"] == 1
    assert receipt["rawKeyframes"] == 1
    assert receipt["rawKeyframeTimes"] == [0.0]


@needs_video_tools
def test_direct_encode_keeps_the_128_frame_gop_and_receipt_says_unused(tmp_path: Path) -> None:
    env = _env(tmp_path / "none")
    assert _run_block(tmp_path, "true", env).returncode == 0
    raw = _out(tmp_path) / "impl-video" / "raw.webm"
    _record_through(shutil.which("ffmpeg"), raw, env)
    receipt = _receipt_only(tmp_path, "impl", raw, "enabled")
    assert receipt["gopWrapper"] == "unused"
    assert receipt["injectedEncodes"] == 0
    assert receipt["rawKeyframes"] == 3
    assert receipt["rawKeyframeTimes"] == pytest.approx([0.0, 4.267, 8.533], abs=0.002)
    off = _receipt_only(tmp_path, "impl", raw, "disabled", "UI_CLONE_RECORD_GOP_WRAPPER=0")
    assert off["gopWrapper"] == "disabled"
    assert off["gopWrapperReason"] == "UI_CLONE_RECORD_GOP_WRAPPER=0"
    assert off["rawKeyframes"] == 3


def test_stale_record_gop_receipt_is_removed_at_start(tmp_path: Path, stub_ffmpeg: Path) -> None:
    stale = _out(tmp_path) / "ref-video" / "record-gop.json"
    stale.parent.mkdir(parents=True)
    stale.write_text('{"gopWrapper": "used"}\n', encoding="utf-8")
    assert _run_block(tmp_path, "true", _env(stub_ffmpeg)).returncode == 0
    assert not stale.exists()


@needs_video_tools
@pytest.mark.parametrize("present", [True, False])
def test_working_video_receipt_carries_gop_state(tmp_path: Path, present: bool) -> None:
    script = _script()
    out = _out(tmp_path)
    raw = out / "ref-video" / "raw.webm"
    raw.parent.mkdir(parents=True)
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=red:s=64x48:r=30:d=8", "-c:v", "libvpx", "-b:v", "200k", str(raw)],
                   check=True, timeout=120)
    (out / "ref-video" / "action-onset-seconds.txt").write_text("4.000000\n", encoding="utf-8")
    if present:
        (out / "ref-video" / "record-gop.json").write_text(json.dumps(
            {"gopWrapper": "used", "rawKeyframes": 1, "rawKeyframeTimes": [0.0]}), encoding="utf-8")
    prelude = "\n".join([
        "set -euo pipefail", "RED=''; NC=''",
        'SELECTOR_ONSET_LEAD_SECONDS="${SELECTOR_ONSET_LEAD_SECONDS:-1.0}"',
        _function(script, "_recorded_duration"),
        _function(script, "_latka87_selector_trim_plan"),
        "_selector_working_video() {"
        + script.split("\n_selector_working_video() {", 1)[1].split(
            "\nbuild_target_roi_delta_frames() {", 1)[0],
        "_selector_working_video ref",
    ])
    env = {**os.environ, "OUT_DIR": str(out), "TARGET_ROI_SELECTOR": ".target",
           "ACTION": "hover:.target", "RECORD_DURATION": "5", "FPS": "30"}
    env.pop("UI_CLONE_VMC_SKIP_RECORD", None)
    proc = subprocess.run(["bash", "-c", prelude], env=env, capture_output=True, text=True,
                          timeout=180, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    receipt = json.loads((out / "ref-video" / "working-video.json").read_text(encoding="utf-8"))
    if present:
        assert receipt["gopWrapper"] == "used"
        assert receipt["rawKeyframes"] == 1
        assert receipt["rawKeyframeTimes"] == [0.0]
    else:
        assert receipt["gopWrapper"] is None
        assert receipt["rawKeyframes"] is None
