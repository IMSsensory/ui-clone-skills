#!/usr/bin/env bash
# video-transition-compare.sh — Video-based transition comparison
# Records the same interaction on original + implementation, extracts frames at 60fps,
# runs SSIM batch comparison, outputs pass/fail table.
#
# FPS policy: all video frame extraction in this repo uses 60fps. FPS=60 is the
# canonical default below; override only if a target site renders at a lower rate.
#
# Usage:
#   bash video-transition-compare.sh <session> <orig-url> <impl-url> <output-dir> <action-script>
#
# Arguments:
#   session      — agent-browser session name
#   orig-url     — original site URL
#   impl-url     — implementation URL
#   output-dir   — where to save frames and results (e.g., tmp/ref/same-energy/transitions)
#   action-script — path to a shell script that performs the interaction (click, etc.)
#                   OR one of the built-in actions:
#                     "splash"             — record page load (no interaction)
#                     "scroll"             — scroll-POSITION-aligned still compare
#                                            (SCROLL_SAMPLES fractions, SCROLL_SETTLE
#                                            wait, no video — see scroll branch below)
#                     "click:<selector>"   — click element and record transition
#                     "hover:<selector>"   — real-mouse hover and record entry arc
#                     "hover-and-out:<selector>"
#                                          — hover, record entry arc, move mouse
#                                            away, record exit arc. Total
#                                            recording = 2 * RECORD_DURATION.
#
# Example:
#   bash video-transition-compare.sh same-energy https://same.energy/ http://localhost:4001/same-energy \
#     tmp/ref/same-energy/transitions "click:[class*=image_container]"
#
# Output:
#   <output-dir>/ref-frames/   — 60fps frames from original
#   <output-dir>/impl-frames/  — 60fps frames from implementation
#   <output-dir>/diff-frames/  — diff images for failing frames
#   <output-dir>/result.txt    — SSIM comparison results
#
# Requirements: agent-browser, ffmpeg, imagemagick (compare)

set -euo pipefail

SESSION="${1:?Usage: video-transition-compare.sh <session> <orig> <impl> <outdir> <action>}"
ORIG_URL="${2:?}"
IMPL_URL="${3:?}"
OUT_DIR="${4:?}"
ACTION="${5:?}"
# Modified by IMSsensory (fork): latka 91 (IMSsensory) - the hover index scan
# re-runs this script with the reference match forced; it needs the original argv.
LATKA91_ARGV=("$@")
VMC_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Modified by IMSsensory (fork): latka 91 (IMSsensory) - path of this script for the re-run.
LATKA91_SELF="$VMC_SCRIPT_DIR/$(basename "${BASH_SOURCE[0]}")"
ROI_HELPER="$VMC_SCRIPT_DIR/lib/video_compare_roi.py"
CAPTURE_RETRY_HELPER="$VMC_SCRIPT_DIR/lib/selector_capture_retry.py"
HOVER_ACTION_RECEIPT_HELPER="$VMC_SCRIPT_DIR/lib/hover_action_receipt.py"
LOCK_HELPER="$VMC_SCRIPT_DIR/../lib/exclusive-lock.sh"
if [ ! -f "$LOCK_HELPER" ]; then
  echo "video-transition-compare: exclusive lock helper missing: $LOCK_HELPER" >&2
  exit 2
fi
# shellcheck source=../lib/exclusive-lock.sh
source "$LOCK_HELPER"
TRANSITION_LOCK_DIR="$OUT_DIR/.transition-compare.lock"
TRANSITION_LOCK_TOKEN="$$-$(date +%s%N | tail -c 8)"
TRANSITION_LOCK_HELD=0

RECORD_DURATION="${RECORD_DURATION:-5}"
SSIM_THRESHOLD="${SSIM_THRESHOLD:-0.90}"
FPS="${FPS:-60}"
PRE_ACTION_WAIT="${PRE_ACTION_WAIT:-3}"
VIEW_W="${VIEW_W:-1440}"
VIEW_H="${VIEW_H:-900}"
# Target-local delta frames can retain WebM compression and subpixel text raster
# noise after the last pre-action frame is subtracted. The raw SSIM verdict
# stays authoritative; a narrowly bounded, explicitly reported AA rescue may
# retry borderline selector deltas with a 0.3px low-pass only after arc timing
# passes.
VIDEO_COMPARE_TARGET_DELTA_BLUR="0.3"
VIDEO_COMPARE_TARGET_AA_RESCUE_BAND="0.02"
# Fixed material-motion floor for selector-local delta frames. This is not an
# environment knob: low-amplitude static foreground codec residue may be removed,
# but real one-sided target motion must stay visible to the comparator.
VIDEO_COMPARE_TARGET_STATIC_NOISE_THRESHOLD="6%"
# Timing support uses a slightly lower, still fixed floor. A low-contrast state
# layer can move by about 5% while WebM edge residue affects too few pixels to
# cross the ROI's 5%-area change threshold.
VIDEO_COMPARE_TARGET_TIMING_NOISE_THRESHOLD="4%"
# Modified by IMSsensory (fork): temporal-mean material-delta parity floors.
# A low-amplitude hover channel paints less than the per-frame WebM residue it
# is measured against. Measured on the es15 reference target `.utility a`
# (136x41 crop, 262 aligned rows): the hover brightens the glyph ink by 1.33 of
# 255 on the reference and 1.41 of 255 on the implementation, while the
# per-frame material delta already carries 0.92 of 255 (ref) and 0.85 of 255
# (impl). Per-frame SSIM therefore scores the residue: raw delta 0.679-0.821 and
# material delta 0.874-0.946 on 262 of 262 rows, while both arcs are 174 frames
# with delta 0 and the hover response curves correlate at 0.996. Residue is
# independent between two recordings and the hover paint is not, so averaging
# the ALIGNED material-delta series over time suppresses the residue by about
# 1/sqrt(rows) and leaves the hover paint standing. The comparator then applies
# the UNCHANGED $SSIM_THRESHOLD to the two averaged images (measured 0.969 for
# the matching hover, 0.599 against an implementation that paints no hover).
# These are fixed constants, deliberately not environment knobs.
# Minimum averaged rows: below this the 1/sqrt(rows) suppression is not real.
VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_FRAMES="30"
# Minimum averaged peak amplitude per side, of 255. An implementation that
# paints no hover averages to black and is rejected by this floor, so the tier
# can never launder a missing hover (measured peaks: ref 26.7, impl 22.8).
VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_PEAK="2.0"
# Minimum min/max ratio of the two averaged energies. A materially weaker or
# stronger hover is rejected (measured 0.928 on the matching pair).
VIDEO_COMPARE_TARGET_MEAN_DELTA_ENERGY_RATIO="0.75"
# fork patch 58 (IMSsensory): settling-time arc for a residue-dominated hover.
# Measured on es17 `.utility a` (112x16 timing crop): after the hover settles,
# about 640 underline/glyph pixels are re-quantized on every 10fps source sample,
# so the 89-px change detector keeps firing and the 30-frame settled-gap pruning
# ends each arc at a random lull (ref 112 vs impl 182 frames). The target-local
# delta amplitude is flat meanwhile (residue moves it at most 8.6% of the
# 9.2-of-255 hover step). A side's settling time is the first frame after which
# the amplitude stays within this fraction of its own hover step.
# Modified by IMSsensory (fork): latka 60 - the band now applies to the
# median-filtered amplitude (FILTER_ROWS below) and is 0.20 of the hover step.
# Measured on two recordings of the same page (es17, es18 `.utility a`): a
# one-source-frame dip (2 extracted rows at impl es18 f-105, 15% of step) alone
# moved impl's raw 10% settle frame to f-109, and a slow creep after the ramp
# (ref es18 f-063..f-106, up to 16.6% of step after filtering; absent in es17
# ref) moved ref's to f-089. Between the two recordings the raw 10% settle
# frame of the same side moved 30 (ref) and 40 (impl) frames; filtered at 0.20
# it moved 2 frames on each side. 0.20 clears the measured creep and stays at
# half of a real 40% late change, which still keeps the strict last change.
VIDEO_COMPARE_TARGET_NOISE_ARC_BAND="0.20"
# Modified by IMSsensory (fork): latka 60 - the arc delta must also hold at
# BAND - SPREAD and BAND + SPREAD, so a verdict never rests on a residue that
# sits on the band edge (es18 deltas 4 / 2 / 10 frames at 0.17 / 0.20 / 0.23).
VIDEO_COMPARE_TARGET_NOISE_ARC_BAND_SPREAD="0.03"
# Modified by IMSsensory (fork): latka 60 - centered median width, in extracted
# rows. The raw WebMs are 30fps CFR extracted at 60fps (one source frame = 2
# rows), so 5 rows drop any single-source-frame excursion and keep any change
# that lasts two source frames or longer (a 10fps capture sample is 6 rows).
VIDEO_COMPARE_TARGET_NOISE_ARC_FILTER_ROWS="5"
# Modified by IMSsensory (fork): latka 60 - latka 58's raw 10% band. It is
# still measured and written as raw* fields of target-noise-arc.json, for
# comparison only; it decides nothing.
VIDEO_COMPARE_TARGET_NOISE_ARC_RAW_BAND="0.10"
# Minimum settled hover step per side, of 255 (es17: ref 9.21, impl 9.12).
VIDEO_COMPARE_TARGET_NOISE_ARC_MIN_STEP="2.0"
# Modified by IMSsensory (fork): latka 71 - late-change guard, of the hover
# step, on the median-filtered deviation from the settled level, applied from
# the first passage through 0.80 + max_delta up to the strict last change.
# Measured post-passage peaks in that window: es22 impl 0.195 (creep at
# f-103..114), es22 ref 0.145, es18 ref 0.120, es17 impl 0.086, es23 impl
# 0.072. A real 40% repaint reads 0.33..0.42 of step, because it starts from a
# residue level up to 0.09 of step above the settled median. 0.25 sits
# between the two.
VIDEO_COMPARE_TARGET_NOISE_ARC_LATE_GUARD="0.25"
# Modified by IMSsensory (fork): latka 81 - mid-ramp passage. Level 0.65 of
# the hover step, swept -/+ 0.05, on the median-filtered progress smoothed by a
# centered 7-row mean (one 10fps sample is 6 rows); the arc starts at the
# interpolated passage through 0.25 of step. Measured on six recordings of one
# unchanged pair: ref - impl within 3.2 frames at 0.60, 0.65 and 0.70.
VIDEO_COMPARE_TARGET_NOISE_ARC_MID_LEVEL="0.65"
VIDEO_COMPARE_TARGET_NOISE_ARC_MID_SPREAD="0.05"
VIDEO_COMPARE_TARGET_NOISE_ARC_MID_BOX_ROWS="7"
VIDEO_COMPARE_TARGET_NOISE_ARC_ONSET_LEVEL="0.25"
# Independent 10fps WebM encodes can emit an isolated keyframe-residue change
# long after a CSS hover arc has settled. Keep the first continuous action-era
# cluster; a real long transition keeps producing adjacent 10fps source
# samples, while a change after a 0.5-second settled gap is encoder residue.
VIDEO_COMPARE_TARGET_TIMING_CLUSTER_GAP_FRAMES="30"
# Modified by IMSsensory (fork): latka 92 (IMSsensory) - single-frame step exception
# for the arc verdict (lib/single_frame_step.py). Fixed constants, not knobs:
# per-side settled step floor (of 255, the latka 58 MIN_STEP), min/max step
# ratio, band of the step around the pre-onset / settled level, and the
# centered median width (rows). es45 `.utility-nav ... li a`: steps ref 18.27 /
# impl 17.84 (ratio 0.977), one-frame jump on both sides (Codex P1).
VIDEO_COMPARE_TARGET_SINGLE_STEP_MIN_STEP="2.0"
VIDEO_COMPARE_TARGET_SINGLE_STEP_RATIO="0.90"
VIDEO_COMPARE_TARGET_SINGLE_STEP_BAND="0.20"
VIDEO_COMPARE_TARGET_SINGLE_STEP_FILTER_ROWS="5"
# Independent hover recordings can disagree for up to three source samples at
# action onset. Classify by elapsed time, not extracted row count: a 10fps WebM
# expanded to 60fps produces six duplicate rows for each 100ms source sample.
# This only permits a bounded retry/unmeasurable verdict; it never turns a
# divergent comparison into a pass.
VIDEO_COMPARE_CAPTURE_EARLY_WINDOW_SECONDS="${VIDEO_COMPARE_CAPTURE_EARLY_WINDOW_SECONDS:-0.3}"
if ! awk -v value="$VIDEO_COMPARE_CAPTURE_EARLY_WINDOW_SECONDS" '
  BEGIN {
    valid = value ~ /^[0-9]+([.][0-9]+)?$/ && value > 0 && value <= 0.3
    exit(valid ? 0 : 1)
  }
'; then
  echo "video-transition-compare: invalid VIDEO_COMPARE_CAPTURE_EARLY_WINDOW_SECONDS='$VIDEO_COMPARE_CAPTURE_EARLY_WINDOW_SECONDS'; using bounded default 0.3" >&2
  VIDEO_COMPARE_CAPTURE_EARLY_WINDOW_SECONDS="0.3"
fi

# Modified by IMSsensory (fork): latka 64 - one source for the capture-onset
# window (Codex VA4). The body below is the author's computation from the
# selector capture-phase block, moved verbatim (indent only) so the patch-59
# temporal-mean guard classifies the raw series at the SAME window that block
# applies. It sets the same globals it set inline: REF_ARC_DURATION,
# IMPL_ARC_DURATION, ARC_DURATION_DELTA, ARC_EXTENSION_MAX_DELTA,
# REF_ARC_FRAMES, IMPL_ARC_FRAMES and CAPTURE_RETRY_WINDOW_SECONDS.
capture_retry_window_seconds() {
  REF_ARC_DURATION=$((REF_LC_RAW - REF_FC))
  IMPL_ARC_DURATION=$((IMPL_LC_RAW - IMPL_FC))
  ARC_DURATION_DELTA=$((REF_ARC_DURATION - IMPL_ARC_DURATION))
  [ "$ARC_DURATION_DELTA" -ge 0 ] || ARC_DURATION_DELTA=$((-ARC_DURATION_DELTA))
  ARC_EXTENSION_MAX_DELTA="$(awk -v fps="$FPS" 'BEGIN {
    value = fps * 0.1
    whole = int(value)
    print(value > whole ? whole + 1 : whole)
  }')"
  if [ "$ARC_EXTENSION_MAX_DELTA" -gt "$VIDEO_COMPARE_ARC_DELTA" ]; then
    ARC_EXTENSION_MAX_DELTA="$VIDEO_COMPARE_ARC_DELTA"
  fi
  CAPTURE_RETRY_WINDOW_SECONDS="$VIDEO_COMPARE_CAPTURE_EARLY_WINDOW_SECONDS"
  # Only extend when BOTH sides contain a real, duration-compatible arc.
  # One-side-static and materially different timelines remain hard evidence;
  # they must not borrow the longer side's duration to widen the noise window.
  if [ "$REF_ARC_DURATION" -gt 0 ] \
    && [ "$IMPL_ARC_DURATION" -gt 0 ] \
    && [ "$ARC_DURATION_DELTA" -le "$ARC_EXTENSION_MAX_DELTA" ]; then
    REF_ARC_FRAMES=$((REF_ARC_DURATION + 1))
    IMPL_ARC_FRAMES=$((IMPL_ARC_DURATION + 1))
    CAPTURE_RETRY_WINDOW_SECONDS="$(awk \
      -v base="$VIDEO_COMPARE_CAPTURE_EARLY_WINDOW_SECONDS" \
      -v ref_frames="$REF_ARC_FRAMES" \
      -v impl_frames="$IMPL_ARC_FRAMES" \
      -v fps="$FPS" '
      BEGIN {
        observed = (ref_frames > impl_frames ? ref_frames : impl_frames) / fps
        if (observed > 0.5) observed = 0.5
        effective = observed > base ? observed : base
        printf "%.6f", effective
      }
    ')"
  fi
}

# Modified by IMSsensory (fork): latka 64 - SSIM of each temporal window of the
# patch-55 mean-delta tier (Codex VA1), same ffmpeg estimator as every other
# row of this comparison. $1 is the windows.tsv the tier writes (window, first
# row, last row, rows, ref carrier, impl carrier). Prints "<windows>\t<min>";
# a window without an SSIM reading scores 0, so it can only decline the tier.
target_mean_delta_window_min_ssim() {
  local tsv="$1" count=0 min="" window first last rows ref_png impl_png ssim
  if [[ ! -s "$tsv" ]]; then
    printf '0\t0\n'
    return 0
  fi
  while IFS=$'\t' read -r window first last rows ref_png impl_png; do
    [[ -n "$ref_png" && -n "$impl_png" ]] || continue
    # Modified by IMSsensory (fork): latka 83 (IMSsensory) - ffmpeg must not read the caller's stdin.
    ssim=$(ffmpeg -nostdin -i "$ref_png" -i "$impl_png" -lavfi "ssim" -f null - \
      < /dev/null 2>&1 | grep -oE 'All:[0-9.]+' | cut -d: -f2 || echo "0")
    [[ -n "$ssim" ]] || ssim="0"
    count=$((count + 1))
    if [[ -z "$min" ]] || awk -v a="$ssim" -v b="$min" 'BEGIN { exit !(a + 0 < b + 0) }'; then
      min="$ssim"
    fi
  done < "$tsv"
  printf '%s\t%s\n' "$count" "${min:-0}"
}

# Cleanup browser sessions on exit (including errors/signals)
cleanup_browsers() {
  if [ "$TRANSITION_LOCK_HELD" = "1" ]; then
    ui_clone_exclusive_lock_release "$TRANSITION_LOCK_DIR" "$TRANSITION_LOCK_TOKEN"
    TRANSITION_LOCK_HELD=0
  fi
  agent-browser --session "${SESSION}-orig" close 2>/dev/null || true
  agent-browser --session "${SESSION}-impl" close 2>/dev/null || true
  agent-browser --session "${SESSION}-refcal" close 2>/dev/null || true
}
trap cleanup_browsers EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p "$OUT_DIR"
if ! ui_clone_exclusive_lock_acquire \
  "$TRANSITION_LOCK_DIR" "$TRANSITION_LOCK_TOKEN" \
  "transition artifact dir $OUT_DIR" "$SESSION"; then
  exit 2
fi
TRANSITION_LOCK_HELD=1

# Optional: skip SSIM comparison, just extract frames for manual review
SKIP_SSIM="${SKIP_SSIM:-false}"
# Optional: only compare timing (detect when frames start changing)
TIMING_ONLY="${TIMING_ONLY:-false}"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
BOLD='\033[1m'
NC='\033[0m'

echo -e "${BOLD}═══ Transition Compare ═══${NC}"
echo "Original: $ORIG_URL"
echo "Implementation: $IMPL_URL"
echo "Action: $ACTION"
echo "Duration: ${RECORD_DURATION}s, FPS: $FPS, SSIM threshold: $SSIM_THRESHOLD"
echo ""

mkdir -p "$OUT_DIR"/{ref-video,impl-video,ref-frames,impl-frames,diff-frames}

# Modified by IMSsensory (fork): latka 89 (IMSsensory) - recorder GOP wrapper.
# agent-browser 0.45.0 `record start` encodes raw.webm with the ffmpeg found on
# PATH (libvpx, no -g), so libvpx's default 128-frame interval puts a keyframe
# every 4.267 s at 30 fps. In a 5 s hover window that keyframe lands at a
# different phase on ref and impl (es42 `a`: 56 of 230 rows < 0.90). A wrapper
# generated here, first on PATH only for the recording sessions, adds -g 9999
# to the recorder's encode alone (measured proba-c2: 1 keyframe in 12.133 s,
# 364 of 364 frames kept). Every other ffmpeg call passes through untouched to
# the ffmpeg resolved BEFORE the wrapper exists, so the wrapper cannot recurse.
# The wrapper is generated per run (not a repo file) so the real ffmpeg path
# and the argv log path are baked for this OUT_DIR. Off: UI_CLONE_RECORD_GOP_WRAPPER=0.
LATKA89_GOP_DIR="$OUT_DIR/.gop-wrapper"
LATKA89_GOP_BIN="$LATKA89_GOP_DIR/bin"
LATKA89_GOP_LOG="$LATKA89_GOP_DIR/ffmpeg-argv.log"
LATKA89_REAL_FFMPEG="$(command -v ffmpeg 2>/dev/null || true)"
LATKA89_GOP_STATE="enabled"
LATKA89_GOP_REASON=""
# A record-gop.json left by an earlier run in this OUT_DIR must not describe this one.
# Modified by IMSsensory (fork): latka 89b (IMSsensory) - real line continuation; a literal backslash-n passed an extra argument "n" to rm.
rm -f "$OUT_DIR/ref-video/record-gop.json" "$OUT_DIR/impl-video/record-gop.json" \
  "$OUT_DIR/refcal-video/record-gop.json" 2>/dev/null || true
if [ "${UI_CLONE_RECORD_GOP_WRAPPER:-1}" = "0" ]; then
  LATKA89_GOP_STATE="disabled"; LATKA89_GOP_REASON="UI_CLONE_RECORD_GOP_WRAPPER=0"
elif [ -z "$LATKA89_REAL_FFMPEG" ]; then
  LATKA89_GOP_STATE="disabled"; LATKA89_GOP_REASON="ffmpeg not on PATH"
elif [ "$LATKA89_REAL_FFMPEG" = "$LATKA89_GOP_BIN/ffmpeg" ]; then
  LATKA89_GOP_STATE="disabled"; LATKA89_GOP_REASON="resolved ffmpeg is the wrapper itself"
fi
if [ "$LATKA89_GOP_STATE" = "enabled" ]; then
  mkdir -p "$LATKA89_GOP_BIN"
  : > "$LATKA89_GOP_LOG"
  {
    printf '#!/usr/bin/env bash\n'
    printf '# Generated by video-transition-compare.sh, latka 89 (IMSsensory).\n'
    printf 'REAL=%q\nLOG=%q\n' "$LATKA89_REAL_FFMPEG" "$LATKA89_GOP_LOG"
    cat <<'WRAP'
args=("$@"); n=$#
fmt=0; pin=0; has_g=0; out=""
[ "$n" -gt 0 ] && out="${args[$((n-1))]}"
for ((i = 0; i < n; i++)); do
  a="${args[$i]}"; b="${args[$((i+1))]:-}"
  [ "$a" = "-f" ] && [ "$b" = "image2pipe" ] && fmt=1
  [ "$a" = "-i" ] && [ "$b" = "pipe:0" ] && pin=1
  case "$a" in -g|-g:v) has_g=1 ;; esac
done
mode=pass
if [ "$fmt" = 1 ] && [ "$pin" = 1 ] && [ "$has_g" = 0 ] && [[ "$out" == *.webm ]]; then
  mode=inject
fi
{ printf '%s\t%s\t%s' "$(date +%s.%N)" "$mode" "$out"; printf '\t%q' "$@"; printf '\n'; } >> "$LOG" 2>/dev/null || true
if [ "$mode" = inject ]; then
  unset 'args[$((n-1))]'
  exec "$REAL" "${args[@]}" -g 9999 "$out"
fi
exec "$REAL" "$@"
WRAP
  } > "$LATKA89_GOP_BIN/ffmpeg"
  chmod 755 "$LATKA89_GOP_BIN/ffmpeg"
fi

# Only the recording sessions see the wrapper on PATH; the script's own ffmpeg
# and ffprobe calls keep the caller's PATH.
_latka89_recording_session() {
  case "${1:-}" in
    "${SESSION}-orig"|"${SESSION}-impl"|"${SESSION}-refcal") return 0 ;;
  esac
  return 1
}
agent-browser() {
  if [ "$LATKA89_GOP_STATE" = "enabled" ] && [ "${1:-}" = "--session" ] \
      && _latka89_recording_session "${2:-}"; then
    PATH="$LATKA89_GOP_BIN:$PATH" command agent-browser "$@"
  else
    command agent-browser "$@"
  fi
}

# The session daemon inherits PATH only when it starts. A daemon left over
# under the same name (crashed run, no cleanup) would keep the old PATH, so the
# recording sessions are closed before their first command; the receipt below
# still proves per recording whether the wrapper encoded raw.webm.
_latka89_fresh_daemon() {
  [ "$LATKA89_GOP_STATE" = "enabled" ] || return 0
  agent-browser --session "$1" close >/dev/null 2>&1 || true
}

# Receipt <side>-video/record-gop.json: gopWrapper used|unused|disabled and
# the raw.webm keyframe count from ffprobe packet flags.
_latka89_record_gop_receipt() {
  local side="$1" raw="$2"
  python3 - "$side" "$raw" "$OUT_DIR/${side}-video/record-gop.json" \
    "$LATKA89_GOP_STATE" "$LATKA89_GOP_REASON" "$LATKA89_GOP_LOG" "$LATKA89_REAL_FFMPEG" <<'PY' || true
import json
import subprocess
import sys
from pathlib import Path

side, raw, out, state, reason, log, real = sys.argv[1:]
injected = 0
passed = 0
if state == "enabled":
    try:
        lines = Path(log).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        cols = line.split("\t")
        if len(cols) < 3:
            continue
        if cols[1] == "inject" and cols[2] == raw:
            injected += 1
        elif cols[1] == "pass":
            passed += 1
    status = "used" if injected else "unused"
else:
    status = "disabled"
times = None
try:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", raw],
        capture_output=True, text=True, timeout=120, check=False, stdin=subprocess.DEVNULL,
    )
    if proc.returncode == 0:
        times = []
        for row in proc.stdout.splitlines():
            parts = row.split(",")
            if len(parts) >= 2 and "K" in parts[1]:
                try:
                    times.append(round(float(parts[0]), 6))
                except ValueError:
                    times.append(None)
except (OSError, subprocess.SubprocessError):
    times = None
payload = {
    "schemaVersion": 1,
    "side": side,
    "rawWebm": raw,
    "gopWrapper": status,
    "gopWrapperReason": reason or None,
    "injectedEncodes": injected,
    "passthroughCalls": passed,
    "argvLog": log if state == "enabled" else None,
    "realFfmpeg": real or None,
    "rawKeyframes": None if times is None else len(times),
    "rawKeyframeTimes": times,
}
Path(out).parent.mkdir(parents=True, exist_ok=True)
Path(out).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
print(f"  GOP wrapper {side}: {status}, raw keyframes {payload['rawKeyframes']}")
if status == "unused":
    print(f"  WARNING: {side} raw.webm was not encoded through the GOP wrapper (reused daemon?)")
PY
}

TARGET_ROI_SELECTOR=""
case "$ACTION" in
  click:*) TARGET_ROI_SELECTOR="${ACTION#click:}" ;;
  hover:*) TARGET_ROI_SELECTOR="${ACTION#hover:}" ;;
  hover-and-out:*) TARGET_ROI_SELECTOR="${ACTION#hover-and-out:}" ;;
esac
TARGET_MEASURE_SELECTOR="${VIDEO_COMPARE_AFFECTED_SELECTOR:-$TARGET_ROI_SELECTOR}"
# Modified by IMSsensory (fork): latka 93 (IMSsensory) - the measurement selector
# is queried with document.querySelectorAll(), which matches 0 elements for a
# selector ending in a pseudo-element. es46 `.button--text`: affected selector
# `.button--text::before` (from `.button--text:hover::before`), reference
# matchCount 3, measurementMatchCount 0, UNMEASURABLE. The trailing
# pseudo-element of each comma part is removed here, once, so every DOM query
# below measures the host (the ROI padding and the latka 91 ::before/::after
# style probe stay as they are). The original selector stays in the
# hover-state-compare report; target-measure-selector.json keeps
# {original, normalized, strippedPseudo}. Pseudo-classes are kept.
MEASURE_SELECTOR_HELPER="$VMC_SCRIPT_DIR/lib/measure_selector.py"
rm -f "$OUT_DIR/target-measure-selector.json" 2>/dev/null || true
if [ -n "$TARGET_MEASURE_SELECTOR" ] && [ -f "$MEASURE_SELECTOR_HELPER" ]; then
  L93_STATUS=0
  L93_NORMALIZED=$(python3 "$MEASURE_SELECTOR_HELPER" "$TARGET_MEASURE_SELECTOR" \
    "$OUT_DIR/target-measure-selector.json") || L93_STATUS=$?
  if [ "$L93_STATUS" -eq 0 ] && [ -n "$L93_NORMALIZED" ]; then
    echo "  Measurement selector: $TARGET_MEASURE_SELECTOR -> $L93_NORMALIZED (pseudo-element host)"
    TARGET_MEASURE_SELECTOR="$L93_NORMALIZED"
  elif [ "$L93_STATUS" -eq 1 ]; then
    echo "  Measurement selector kept as is (see $OUT_DIR/target-measure-selector.json)"
  fi
fi
TARGET_ROI_FORCED_MATCH_INDEX=""
TARGET_ROI_FORCED_SCROLL_Y=""
TARGET_ROI_FORCED_MEASUREMENT_INDEX=""
# Comparison output directories may be reused by bounded retry callers. Remove
# only generated per-run sidecars and target-delta directories before the new
# verdict so a prior AA rescue cannot leak into this comparison.
rm -f \
  "$OUT_DIR/diff-frames/"*.txt \
  "$OUT_DIR/target-aa-filter.json" \
  "$OUT_DIR/target-static-foreground-filter.json" \
  "$OUT_DIR/capture-retry.json" \
  "$OUT_DIR/reference-self-calibration.json" \
  "$OUT_DIR/ref-video/hover-action.raw.json" \
  "$OUT_DIR/impl-video/hover-action.raw.json" \
  "$OUT_DIR/ref-video/action-onset-seconds.txt" \
  "$OUT_DIR/impl-video/action-onset-seconds.txt" 2>/dev/null || true
# Modified by IMSsensory (fork): latka 87 (IMSsensory) - the working-clip onset is per run;
# a stale one must never map a fresh recording.
rm -f "$OUT_DIR/ref-video/action-onset-working-seconds.txt" \
  "$OUT_DIR/impl-video/action-onset-working-seconds.txt" 2>/dev/null || true
rm -rf \
  "$OUT_DIR/ref-delta-frames" \
  "$OUT_DIR/impl-delta-frames" \
  "$OUT_DIR/ref-delta-aa-frames" \
  "$OUT_DIR/impl-delta-aa-frames" \
  "$OUT_DIR/ref-delta-material-frames" \
  "$OUT_DIR/impl-delta-material-frames" \
  "$OUT_DIR/ref-delta-timing-frames" \
  "$OUT_DIR/impl-delta-timing-frames"
# Modified by IMSsensory (fork): the temporal-mean parity sidecar and the two
# averaged delta carriers are per-run artifacts too. Without this a rescued
# earlier run would leave a pass receipt next to a later failing verdict.
rm -f \
  "$OUT_DIR/target-mean-delta-parity.json" \
  "$OUT_DIR/ref-delta-mean.png" \
  "$OUT_DIR/impl-delta-mean.png" \
  "$OUT_DIR/diff-frames/target-mean-delta-stats.tsv" 2>/dev/null || true
# Modified by IMSsensory (fork): latka 64 - the per-window carriers as well.
rm -rf "$OUT_DIR/diff-frames/target-mean-delta-windows" 2>/dev/null || true
# Modified by IMSsensory (fork): latka 91 (IMSsensory) - index-scan receipts are per
# attempt. The re-run started by the scan keeps the receipt its parent just wrote.
if [ -z "${VIDEO_COMPARE_LATKA91_RERUN:-}" ]; then
  rm -f "$OUT_DIR/target-hover-index-scan.json" "$OUT_DIR/target-hover-inert.json" 2>/dev/null || true
  rm -rf "$OUT_DIR/hover-index-scan" 2>/dev/null || true
fi
# Modified by IMSsensory (fork): latka 92 (IMSsensory) - the single-frame step
# receipt is per run as well.
rm -f "$OUT_DIR/target-single-frame-step.json" 2>/dev/null || true
# >>> latka 94 (IMSsensory)
# Modified by IMSsensory (fork): latka 94 (IMSsensory) - the pointer-unreachable
# receipt and its geometry samples are per run as well.
rm -f "$OUT_DIR/target-hover-pointer-unreachable.json" 2>/dev/null || true
rm -rf "$OUT_DIR/pointer-geometry" 2>/dev/null || true
# <<< latka 94
# >>> latka 95 (IMSsensory)
# Modified by IMSsensory (fork): latka 95 (IMSsensory) - the thin change proof
# receipt is per run as well.
rm -f "$OUT_DIR/target-thin-change-proof.json" 2>/dev/null || true
# <<< latka 95

TARGET_ROI_PADDING="${VIDEO_COMPARE_TARGET_PADDING:-12}"
TARGET_ROI_REF_RAW="$OUT_DIR/ref-video/target-rect.raw.json"
TARGET_ROI_IMPL_RAW="$OUT_DIR/impl-video/target-rect.raw.json"
TARGET_ROI_PLAN="$OUT_DIR/target-roi.json"
TARGET_ROI_REF_FILTER=""
TARGET_ROI_IMPL_FILTER=""

hover_state_snapshot_js() {
  cat <<'JS'
    const watchedStyle = (el) => {
      const style = getComputedStyle(el);
      return {
        color: style.color,
        backgroundColor: style.backgroundColor,
        borderTopColor: style.borderTopColor,
        borderRightColor: style.borderRightColor,
        borderBottomColor: style.borderBottomColor,
        borderLeftColor: style.borderLeftColor,
        opacity: style.opacity,
        transform: style.transform,
        filter: style.filter,
        boxShadow: style.boxShadow,
        textDecorationLine: style.textDecorationLine,
        textDecorationColor: style.textDecorationColor,
        fontWeight: style.fontWeight,
        letterSpacing: style.letterSpacing
      };
    };
    const classPath = (el) => {
      const path = [];
      let current = el;
      for (let depth = 0; current && depth < 6; depth += 1, current = current.parentElement) {
        const id = current.id ? `#${current.id}` : '';
        const classes = Array.from(current.classList || []).slice(0, 16).sort().join('.');
        path.push(`${current.tagName.toLowerCase()}${id}${classes ? `.${classes}` : ''}`);
      }
      return path;
    };
    const transitionContract = (el) => {
      const style = getComputedStyle(el);
      const split = (value) => value.split(',').map((part) => part.trim()).filter(Boolean);
      const normalizeTime = (value) => {
        const raw = value.trim();
        if (raw.endsWith('ms')) return String(Number.parseFloat(raw) / 1000);
        if (raw.endsWith('s')) return String(Number.parseFloat(raw));
        return raw;
      };
      return {
        property: split(style.transitionProperty).join(','),
        duration: split(style.transitionDuration).map(normalizeTime).join(','),
        delay: split(style.transitionDelay).map(normalizeTime).join(','),
        timingFunction: style.transitionTimingFunction.replace(/\s+/g, ' ').trim()
      };
    };
JS
}

hover_timing_probe_js() {
  cat <<'JS'
    const hoverProofKey = (selector, matchIndex) => `${selector}::${matchIndex}`;
    const activeAnimationCount = (el) => {
      const related = [el, ...classPathElements(el).slice(1)];
      const seen = new Set();
      let count = 0;
      for (const node of related) {
        const animations = typeof node.getAnimations === 'function'
          ? node.getAnimations({ subtree: node === el })
          : [];
        for (const animation of animations) {
          if (seen.has(animation)) continue;
          seen.add(animation);
          if (animation.playState !== 'idle' && animation.playState !== 'finished') count += 1;
        }
      }
      return count;
    };
    const classPathElements = (el) => {
      const elements = [];
      let current = el;
      for (let depth = 0; current && depth < 6; depth += 1, current = current.parentElement) {
        elements.push(current);
      }
      return elements;
    };
    const hoverSnapshot = (actionEl, measurementEl = actionEl) => ({
      watchedStyle: watchedStyle(measurementEl),
      ancestorClassPath: classPath(measurementEl),
      hovered: actionEl.matches(':hover'),
      activeAnimationCount: activeAnimationCount(measurementEl)
    });
    const changedKeys = (initial, final) =>
      Object.keys(initial.watchedStyle || {})
        .filter((key) => initial.watchedStyle[key] !== final.watchedStyle[key])
        .sort();
    window.__uiCloneHoverTimingProofs = window.__uiCloneHoverTimingProofs || {};
JS
}

capture_target_roi() {
  local session="$1"
  local selector="$2"
  local measure_selector out
  # Callers that never separate the action selector from the measured element
  # use the three-argument form (session, selector, out).
  if [ "$#" -ge 4 ]; then
    measure_selector="$3"
    out="$4"
  else
    measure_selector="$selector"
    out="${3:-}"
  fi
  local forced_match_index="${5:-}"
  local forced_scroll_y="${6:-}"
  # Modified by IMSsensory (fork): the reference's measurement match index, so
  # the forced selection can be anchored on the measured element instead of on
  # the action-selector index, which shifts when the two pages hold a
  # different number of action matches.
  local forced_measurement_index="${7:-}"
  local selector_json measure_selector_json forced_match_index_json forced_scroll_y_json
  local forced_measurement_index_json
  selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$selector")
  measure_selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$measure_selector")
  forced_match_index_json=$(python3 -c 'import json,sys; value=sys.argv[1]; print("null" if value == "" else json.dumps(int(value)))' "$forced_match_index")
  forced_scroll_y_json=$(python3 -c 'import json,sys; value=sys.argv[1]; print("null" if value == "" else json.dumps(float(value)))' "$forced_scroll_y")
  forced_measurement_index_json=$(python3 -c 'import json,sys; value=sys.argv[1]; print("null" if value == "" else json.dumps(int(value)))' "$forced_measurement_index")
  agent-browser --session "$session" mouse move -100 -100 >/dev/null 2>&1 || true
  sleep 0.25
  agent-browser --session "$session" eval "(async () => {
$(hover_state_snapshot_js)
    const actionSelector = $selector_json;
    const measureSelector = $measure_selector_json || actionSelector;
    const forcedMatchIndex = $forced_match_index_json;
    const forcedScrollY = $forced_scroll_y_json;
    const forcedMeasurementMatchIndex = $forced_measurement_index_json;
    const matches = Array.from(document.querySelectorAll(actionSelector));
    const measurementMatches = Array.from(document.querySelectorAll(measureSelector));
    const maxScrollY = () => Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
    const rendered = (el) => {
      const style = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      if (typeof el.checkVisibility === 'function' &&
          !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) {
        return false;
      }
      return style.display !== 'none' &&
        style.visibility !== 'hidden' &&
        Number.parseFloat(style.opacity || '1') > 0 &&
        style.pointerEvents !== 'none' &&
        rect.width > 0 && rect.height > 0;
    };
    const renderedForMeasurement = (el) => {
      const style = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      if (typeof el.checkVisibility === 'function' &&
          !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) {
        return false;
      }
      return style.display !== 'none' &&
        style.visibility !== 'hidden' &&
        Number.parseFloat(style.opacity || '1') > 0 &&
        rect.width > 0 && rect.height > 0;
    };
    const inViewport = (rect) =>
      rect.bottom > 0 && rect.right > 0 &&
      rect.top < window.innerHeight && rect.left < window.innerWidth;
    // Smooth-scroll runtimes (Lenis, Locomotive) keep animating for hundreds of
    // ms after scrollTo returns. Sample scrollY until it stops moving so the
    // candidate rects below are read against a settled page.
    const settle = async () => {
      const settleStartedAt = performance.now();
      let lastScrollY = window.scrollY;
      let stableScrollSamples = 0;
      while (stableScrollSamples < 4 &&
          performance.now() - settleStartedAt < 3000) {
        await new Promise((resolve) => setTimeout(resolve, 50));
        if (Math.abs(window.scrollY - lastScrollY) < 0.5) {
          stableScrollSamples += 1;
        } else {
          stableScrollSamples = 0;
        }
        lastScrollY = window.scrollY;
      }
      await new Promise((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)));
    };
    // Modified by IMSsensory (fork): the forced scroll reproduces the reference's
    // measured scroll STATE, so it jumps there instantly and waits for the page
    // to settle. A plain scrollTo + 350 ms honoured the page's own
    // html{scroll-behavior:smooth}: an 8000 px glide was still mid-flight, the
    // candidates were read in motion and the run reported
    // forced-scroll-state-unavailable although the target renders at rest.
    // Walk to the bottom first so lazy images lay out the same way they did on
    // the reference sweep that produced the forced scrollY.
    // Modified by IMSsensory (fork): latka 90 (IMSsensory) - one lazy-image settle
    // for BOTH sides. It used to run on the forced (impl) side only, so the
    // reference chose its target on a half-loaded page. Measured es43/es44,
    // .utility a: reference selection at scrollY 8062 = maxScrollY at docHeight
    // 8962; the impl, fully loaded (docHeight 9169, maxScrollY 8269), was forced
    // to 8062, the target lay 207 px below the viewport and the run ended
    // forced-scroll-state-unavailable on 4 of 4 tries. Fully loaded, both pages
    // have the same height. The receipt lands in the sidecar as lazySettle.
    // Note: no double quote may appear in this blob (double-quoted shell string).
    const lazySettleBudgetMs = 4000;
    const settleLazyImages = async () => {
      const scrollYBefore = window.scrollY;
      const docHeightBefore = document.documentElement.scrollHeight;
      window.scrollTo({ left: window.scrollX, top: maxScrollY(), behavior: 'instant' });
      await settle();
      // Modified by IMSsensory (fork): wait for every image to finish, the same
      // wait settle_lazy_layout performs, before any candidate rect is read. A
      // footer whose images are still loading moves under the candidate list.
      const pendingImages = () => Array.from(document.images).filter((img) => !img.complete).length;
      let eagerSwitched = 0;
      for (const img of Array.from(document.images)) {
        if (img.loading === 'lazy') {
          img.loading = 'eager';
          eagerSwitched += 1;
        }
      }
      const imagesStartedAt = performance.now();
      while (pendingImages() > 0 && performance.now() - imagesStartedAt < lazySettleBudgetMs) {
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      return {
        scrollYBefore,
        docHeightBefore,
        docHeightAfter: document.documentElement.scrollHeight,
        pendingAfter: pendingImages(),
        waitedMs: Math.round(performance.now() - imagesStartedAt),
        eagerSwitched,
        budgetMs: lazySettleBudgetMs,
        scrollYAfter: null
      };
    };
    const lazySettle = await settleLazyImages();
    if (forcedScrollY !== null) {
      const boundedForcedScrollY = Math.max(0, Math.min(maxScrollY(), forcedScrollY));
      // Modified by IMSsensory (fork): keep the author's two-argument scrollTo (the
      // repository test asserts that exact call) and make it instant by pinning
      // scroll-behavior:auto on the root for the duration of the jump.
      const forcedRootScrollBehavior = document.documentElement.style.scrollBehavior;
      document.documentElement.style.scrollBehavior = 'auto';
      window.scrollTo(window.scrollX, boundedForcedScrollY);
      document.documentElement.style.scrollBehavior = forcedRootScrollBehavior;
      await settle();
    } else {
      // Modified by IMSsensory (fork): latka 90 (IMSsensory) - the unforced side
      // returns to where it stood before the wait, so the selection below
      // (current position, scrollIntoView, sweep, probes) starts as it did
      // before this patch, only on a fully loaded page.
      const restoreScrollY = Math.max(0, Math.min(maxScrollY(), lazySettle.scrollYBefore));
      const restoreRootScrollBehavior = document.documentElement.style.scrollBehavior;
      document.documentElement.style.scrollBehavior = 'auto';
      window.scrollTo(window.scrollX, restoreScrollY);
      document.documentElement.style.scrollBehavior = restoreRootScrollBehavior;
      await settle();
    }
    lazySettle.scrollYAfter = window.scrollY;
    const colorAlpha = (color) => {
      const match = String(color || '').match(/rgba?\\(([^)]+)\\)/i);
      if (!match) return 0;
      const parts = match[1].split(',').map((part) => Number.parseFloat(part.trim()));
      if (parts.length < 3 || parts.slice(0, 3).some((part) => Number.isNaN(part))) return 0;
      return parts.length >= 4 && !Number.isNaN(parts[3]) ? parts[3] : 1;
    };
    const sampleBackdropLayers = (rect) => {
      const points = [
        [rect.left + rect.width / 2, rect.top + rect.height / 2],
        [rect.left + 1, rect.top + 1],
        [rect.right - 1, rect.top + 1],
        [rect.left + 1, rect.bottom - 1],
        [rect.right - 1, rect.bottom - 1]
      ];
      const layers = [];
      const seen = new Set();
      for (const [rawX, rawY] of points) {
        const x = Math.min(window.innerWidth - 1, Math.max(0, rawX));
        const y = Math.min(window.innerHeight - 1, Math.max(0, rawY));
        for (const layer of document.elementsFromPoint(x, y)) {
          if (seen.has(layer)) continue;
          seen.add(layer);
          layers.push(layer);
        }
      }
      return layers;
    };
    const backdropComplexity = (candidate, measurementEl) => {
      const rect = measurementEl.getBoundingClientRect();
      let complexity = 0;
      for (const layer of sampleBackdropLayers(rect)) {
        if (layer === candidate || candidate.contains(layer) || layer.contains(candidate)) {
          continue;
        }
        const style = getComputedStyle(layer);
        const layerRect = layer.getBoundingClientRect();
        if (
          style.display === 'none' ||
          style.visibility === 'hidden' ||
          Number.parseFloat(style.opacity || '1') <= 0.01 ||
          layerRect.width <= 0 ||
          layerRect.height <= 0
        ) {
          continue;
        }
        const layerText = (layer.textContent || '').trim();
        complexity += 1;
        if (layerText) complexity += 2;
        if (layer.getAnimations({ subtree: true }).length > 0) complexity += 2;
        const transitionDuration = style.transitionDuration || '';
        if (transitionDuration && transitionDuration !== '0s') complexity += 1;
        if (Number.parseFloat(style.opacity || '1') * colorAlpha(style.backgroundColor) >= 0.95) {
          break;
        }
      }
      return complexity;
    };
    const resolveMeasurementEl = (actionEl) => {
      if (measureSelector === actionSelector) return actionEl;
      return measurementMatches.find((candidate) =>
        renderedForMeasurement(candidate) &&
        (candidate === actionEl || actionEl.contains(candidate))
      ) || null;
    };
    const visibleCandidatesAtCurrentPosition = () => matches
      .map((candidate, matchIndex) => {
        const rect = candidate.getBoundingClientRect();
        const measurementEl = resolveMeasurementEl(candidate);
        const measurementRect = measurementEl ? measurementEl.getBoundingClientRect() : null;
        if (
          !rendered(candidate) ||
          !inViewport(rect) ||
          !measurementEl ||
          !renderedForMeasurement(measurementEl) ||
          !inViewport(measurementRect)
        ) {
          return null;
        }
        return {
          el: candidate,
          matchIndex,
          complexity: backdropComplexity(candidate, measurementEl),
          scrollX: window.scrollX,
          scrollY: window.scrollY
        };
      })
      .filter(Boolean);
    const selectVisibleCandidate = () => {
      const visibleCandidates = visibleCandidatesAtCurrentPosition();
      if (forcedMatchIndex !== null) {
        // Modified by IMSsensory (fork): when the measured element is not the
        // action element, the reference's measurement index is the stable identity
        // and the action index is not. Measured on es14: 157 anchors on the
        // reference against 156 on the impl (Mapbox injects a.mapboxgl-ctrl-logo),
        // so the forced action index 154 was visible on both sides and still named
        // two different footer links - measurement index 0 (Terms and Conditions)
        // on the reference, 1 (Legal) on the impl - with no fallbackReason
        // recorded. Note: no double quote may appear in this blob, the whole eval
        // argument is a double-quoted shell string.
        // Both .utility a lists hold 3 entries in the same order, so the candidate
        // whose measured element carries the reference's measurement index wins,
        // and the action-index shift is recorded rather than trusted.
        const measurementIndexOf = (candidate) => {
          const measurementEl = resolveMeasurementEl(candidate.el);
          return measurementEl ? measurementMatches.indexOf(measurementEl) : -1;
        };
        const nearerToForced = (left, right) =>
          (Math.abs(left.matchIndex - forcedMatchIndex) - Math.abs(right.matchIndex - forcedMatchIndex)) ||
          (left.complexity - right.complexity);
        if (forcedMeasurementMatchIndex !== null && measureSelector !== actionSelector) {
          const byMeasurement = visibleCandidates
            .filter((candidate) => measurementIndexOf(candidate) === forcedMeasurementMatchIndex)
            .sort(nearerToForced);
          if (byMeasurement.length) {
            const picked = byMeasurement[0];
            if (picked.matchIndex !== forcedMatchIndex) {
              picked.measurementIndexShift = picked.matchIndex - forcedMatchIndex;
            }
            return picked;
          }
          // The reference's measured element has no counterpart here. The forced
          // action index is still preferred over the nearest-index guess, but the
          // sidecar records that the measurement identity was not reproduced.
          const unmatched = visibleCandidates.find((candidate) => candidate.matchIndex === forcedMatchIndex);
          if (unmatched) {
            unmatched.measurementUnmatched = true;
            return unmatched;
          }
        } else {
          const forced = visibleCandidates.find((candidate) => candidate.matchIndex === forcedMatchIndex);
          if (forced) return forced;
        }
        // Modified by IMSsensory (fork): the forced index comes from the other
        // side's match list. One JS-injected anchor missing on this side
        // (observed: Mapbox's <a class="mapboxgl-ctrl-logo">, 157 vs 156 <a>)
        // shifts every later index by one, so the forced index names a
        // neighbour and the run is reported unmeasurable although the target
        // renders. Fall back to the nearest-index visible candidate at the
        // forced scroll position and record the shift instead of giving up.
        // Modified by IMSsensory (fork): last resort only. Index distance and
        // backdrop complexity do not establish identity, so this path exists to
        // keep a run measurable and always writes forced-index-shifted:<n>.
        if (forcedScrollY !== null && visibleCandidates.length) {
          const sorted = visibleCandidates.slice().sort(nearerToForced);
          sorted[0].indexShift = sorted[0].matchIndex - forcedMatchIndex;
          if (forcedMeasurementMatchIndex !== null && measureSelector !== actionSelector) {
            sorted[0].measurementUnmatched = true;
          }
          return sorted[0];
        }
        return null;
      }
      visibleCandidates.sort((left, right) =>
        (left.complexity - right.complexity) || (left.matchIndex - right.matchIndex));
      return visibleCandidates[0] || null;
    };
    let fallbackReason = null;
    let probeIndex = null;
    let selected = selectVisibleCandidate();
    let el = selected ? selected.el : null;
    if (selected && selected.indexShift) fallbackReason = 'forced-index-shifted:' + selected.indexShift;
    // Modified by IMSsensory (fork): every weaker forced path is named in the sidecar.
    if (selected && selected.measurementIndexShift) {
      fallbackReason = 'forced-measurement-match-shifted:' + selected.measurementIndexShift;
    }
    if (selected && selected.measurementUnmatched) {
      fallbackReason = fallbackReason
        ? 'forced-measurement-index-unmatched+' + fallbackReason
        : 'forced-measurement-index-unmatched';
    }
    if (!el && forcedScrollY === null) {
      for (const candidate of matches) {
        if (!rendered(candidate)) continue;
        candidate.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
        await new Promise((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(resolve)));
        selected = selectVisibleCandidate();
        el = selected ? selected.el : null;
        if (el) break;
      }
    }
    if (!el && matches.length && forcedScrollY === null) {
      // scrollIntoView cannot reveal fixed/state-gated targets: their own
      // document position never moves, while page scroll changes the state
      // that brings them onscreen. Sweep bounded page positions and allow the
      // scroll spring to settle before declaring the selector unmeasurable.
      const maxScroll = Math.max(0, document.documentElement.scrollHeight - innerHeight);
      const scrollStep = Math.max(400, Math.floor(innerHeight * 0.75));
      for (let y = 0; y <= maxScroll; y += scrollStep) {
        window.scrollTo(0, y);
        await new Promise((resolve) => setTimeout(resolve, 350));
        selected = selectVisibleCandidate();
        el = selected ? selected.el : null;
        if (el) break;
      }
    }
    if (!el && matches.length && forcedScrollY === null) {
      // The fixed-step sweep above misses targets that only mount at curated
      // page positions (nav re-show bands, pinned sections, footer reveals).
      // Probe those positions explicitly and let the scroll runtime settle
      // before declaring the selector unmeasurable.
      const maxScroll = Math.max(
        0,
        document.documentElement.scrollHeight - window.innerHeight,
        document.body ? document.body.scrollHeight - window.innerHeight : 0
      );
      const rawProbePositions = [
        window.scrollY,
        0,
        window.innerHeight * 0.4,
        window.innerHeight * 0.8,
        window.innerHeight * 1.2,
        maxScroll * 0.25,
        maxScroll * 0.5,
        maxScroll * 0.75,
        maxScroll
      ];
      const __uiCloneProbeScrollPositions = [];
      for (const raw of rawProbePositions) {
        const y = Math.max(0, Math.min(maxScroll, Math.round(Number(raw) || 0)));
        if (!__uiCloneProbeScrollPositions.includes(y)) {
          __uiCloneProbeScrollPositions.push(y);
        }
      }
      for (let index = 0; index < __uiCloneProbeScrollPositions.length; index += 1) {
        const y = __uiCloneProbeScrollPositions[index];
        window.scrollTo(0, y);
        window.dispatchEvent(new Event('scroll'));
        await settle();
        selected = selectVisibleCandidate();
        el = selected ? selected.el : null;
        if (el) {
          fallbackReason = 'scroll-probe-visible-match';
          probeIndex = index;
          break;
        }
      }
    }
    if (!el) {
      const unavailableReason = forcedMatchIndex !== null
        ? 'forced-match-unavailable'
        : (matches.length ? 'no-rendered-match' : 'selector-absent');
      return JSON.stringify({
        found: false,
        reason: forcedScrollY !== null ? 'forced-scroll-state-unavailable' : unavailableReason,
        matchIndex: forcedMatchIndex,
        matchCount: matches.length,
        measurementMatchCount: measurementMatches.length,
        // Modified by IMSsensory (fork): latka 90 (IMSsensory) - lazy-settle receipt.
        lazySettle
      });
    }
    const measurementEl = resolveMeasurementEl(el);
    const actionRect = el.getBoundingClientRect();
    const rect = measurementEl ? measurementEl.getBoundingClientRect() : null;
    if (!measurementEl || !rendered(el) || !inViewport(actionRect) || !renderedForMeasurement(measurementEl) || !inViewport(rect)) {
      return JSON.stringify({
        found: false,
        reason: measurementEl ? 'no-visible-in-viewport-match' : 'no-affected-match',
        matchCount: matches.length,
        measurementMatchCount: measurementMatches.length,
        // Modified by IMSsensory (fork): latka 90 (IMSsensory) - lazy-settle receipt.
        lazySettle
      });
    }
    return JSON.stringify({
      found: true,
      selector: actionSelector,
      matchIndex: matches.indexOf(el),
      matchCount: matches.length,
      measurementSelector: measureSelector,
      measurementMatchIndex: measurementMatches.indexOf(measurementEl),
      measurementMatchCount: measurementMatches.length,
      forcedMeasurementMatchIndex,
      // Modified by IMSsensory (fork): latka 90 (IMSsensory) - lazy-settle receipt.
      lazySettle,
      selection: {
        backdropComplexity: selected.complexity,
        scrollX: selected.scrollX,
        scrollY: selected.scrollY
      },
      scrollState: {
        scrollX: window.scrollX,
        scrollY: window.scrollY,
        maxScrollY: maxScrollY(),
        progressY: maxScrollY() > 0 ? window.scrollY / maxScrollY() : 0
      },
      fallbackReason,
      scrollProbeIndex: probeIndex,
      transition: transitionContract(measurementEl),
      state: {
        phase: 'idle',
        watchedStyle: watchedStyle(measurementEl),
        ancestorClassPath: classPath(measurementEl)
      },
      actionRect: {
        x: actionRect.x,
        y: actionRect.y,
        width: actionRect.width,
        height: actionRect.height
      },
      rect: {
        x: rect.x,
        y: rect.y,
        width: rect.width,
        height: rect.height
      }
    });
  })()" > "$out" 2> "$out.stderr"
  if ! target_center_from_rect "$out" "$VIEW_W" "$VIEW_H" >/dev/null; then
    echo "  selector has no visible in-viewport match: $selector" >&2
    return 1
  fi
}

target_center_from_rect() {
  python3 - "$1" "$2" "$3" <<'PY'
import json
import sys

try:
    value = json.loads(open(sys.argv[1], encoding="utf-8").read().strip())
    while isinstance(value, str):
        value = json.loads(value)
    rect = value.get("actionRect") or value["rect"]
    if value.get("found") is not True:
        raise ValueError
    viewport_width = float(sys.argv[2])
    viewport_height = float(sys.argv[3])
    left = max(0.0, float(rect["x"]))
    top = max(0.0, float(rect["y"]))
    right = min(viewport_width, float(rect["x"]) + float(rect["width"]))
    bottom = min(viewport_height, float(rect["y"]) + float(rect["height"]))
    if right <= left or bottom <= top:
        raise ValueError
    x = (left + right) / 2
    y = (top + bottom) / 2
except Exception:
    raise SystemExit(1)
print(f"{round(x)}\t{round(y)}")
PY
}

target_match_index_from_rect() {
  python3 - "$1" <<'PY'
import json
import sys

value = json.loads(open(sys.argv[1], encoding="utf-8").read().strip())
while isinstance(value, str):
    value = json.loads(value)
match_index = value.get("matchIndex")
if not isinstance(match_index, int) or isinstance(match_index, bool) or match_index < 0:
    raise SystemExit(1)
print(match_index)
PY
}

# Modified by IMSsensory (fork): the reference's measurement match index, the
# identity the impl side has to reproduce when the measured element is not the
# action element.
target_measurement_match_index_from_rect() {
  python3 - "$1" <<'PY'
import json
import sys

value = json.loads(open(sys.argv[1], encoding="utf-8").read().strip())
while isinstance(value, str):
    value = json.loads(value)
match_index = value.get("measurementMatchIndex")
if not isinstance(match_index, int) or isinstance(match_index, bool) or match_index < 0:
    raise SystemExit(1)
print(match_index)
PY
}

target_scroll_y_from_rect() {
  python3 - "$1" <<'PY'
import json
import sys

value = json.loads(open(sys.argv[1], encoding="utf-8").read().strip())
while isinstance(value, str):
    value = json.loads(value)
scroll_state = value.get("scrollState") or {}
scroll_y = scroll_state.get("scrollY")
if not isinstance(scroll_y, (int, float)) or isinstance(scroll_y, bool):
    raise SystemExit(1)
print(scroll_y)
PY
}

restore_visible_target_rect() {
  local session="$1"
  local selector="$2"
  local measure_selector target_rect
  # Callers that never separate the action selector from the measured element
  # use the three-argument form (session, selector, target_rect).
  if [ "$#" -ge 4 ]; then
    measure_selector="$3"
    target_rect="$4"
  else
    measure_selector="$selector"
    target_rect="${3:-}"
  fi
  local selector_json measure_selector_json target_payload_json match_index measurement_match_index
  local target_scroll_y
  [ -n "$target_rect" ] || return 0
  selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$selector")
  measure_selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$measure_selector")
  target_payload_json=$(python3 - "$target_rect" <<'PY'
import json
import sys

value = json.loads(open(sys.argv[1], encoding="utf-8").read().strip())
while isinstance(value, str):
    value = json.loads(value)
print(json.dumps({
    "selection": value.get("selection"),
    "scrollState": value.get("scrollState"),
    "lazySettle": value.get("lazySettle"),  # Modified by IMSsensory (fork): latka 90b (IMSsensory) - carry the latka 90 receipt through the restore rewrite
}))
PY
  )
  if ! read -r match_index measurement_match_index < <(python3 - "$target_rect" <<'PY'
import json
import sys

value = json.loads(open(sys.argv[1], encoding="utf-8").read().strip())
while isinstance(value, str):
    value = json.loads(value)
match_index = value.get("matchIndex")
if not isinstance(match_index, int) or isinstance(match_index, bool) or match_index < 0:
    raise SystemExit(1)
measurement_match_index = value.get("measurementMatchIndex")
if not isinstance(measurement_match_index, int) or isinstance(measurement_match_index, bool):
    measurement_match_index = -1
print(match_index, measurement_match_index)
PY
  ); then
    echo "UNMEASURABLE: hover target match index is unavailable"
    return 2
  fi
  target_scroll_y=$(python3 - "$target_rect" <<'PY'
import json
import sys

try:
    value = json.loads(open(sys.argv[1], encoding="utf-8").read().strip())
    while isinstance(value, str):
        value = json.loads(value)
    y = None
    if isinstance(value, dict):
        scroll_state = value.get("scrollState")
        if isinstance(scroll_state, dict):
            y = scroll_state.get("scrollY")
        if y is None:
            scroll = value.get("scroll")
            if isinstance(scroll, dict):
                y = scroll.get("y")
    if isinstance(y, bool) or not isinstance(y, (int, float)):
        raise ValueError
    print(max(0, round(float(y))))
except Exception:
    print("null")
PY
  )
  agent-browser --session "$session" eval "(async () => {
$(hover_state_snapshot_js)
    const actionSelector = $selector_json;
    const measureSelector = $measure_selector_json || actionSelector;
    const previousTargetPayload = $target_payload_json;
    const savedScrollY = $target_scroll_y;
    if (Number.isFinite(savedScrollY) && savedScrollY >= 0) {
      window.scrollTo(0, savedScrollY);
      window.dispatchEvent(new Event('scroll'));
      await new Promise((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }
    const matches = Array.from(document.querySelectorAll(actionSelector));
    const measurementMatches = Array.from(document.querySelectorAll(measureSelector));
    const maxScrollY = () => Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
    const matchIndex = $match_index;
    const measurementMatchIndex = $measurement_match_index;
    let el = matches[matchIndex];
    if (!el) {
      return JSON.stringify({
        found: false,
        selector: actionSelector,
        matchIndex,
        matchCount: matches.length
      });
    }
    const renderedForAction = (candidate) => {
      const candidateStyle = getComputedStyle(candidate);
      const candidateRect = candidate.getBoundingClientRect();
      if (typeof candidate.checkVisibility === 'function' &&
          !candidate.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) {
        return false;
      }
      return candidateStyle.display !== 'none' &&
        candidateStyle.visibility !== 'hidden' &&
        Number.parseFloat(candidateStyle.opacity || '1') > 0 &&
        candidateStyle.pointerEvents !== 'none' &&
        candidateRect.width > 0 && candidateRect.height > 0;
    };
    const rectInViewport = (candidateRect) => candidateRect.bottom > 0 && candidateRect.right > 0 &&
      candidateRect.top < innerHeight && candidateRect.left < innerWidth;
    // Smooth-scroll runtimes keep animating after scrollTo returns; sample
    // scrollY until it stops so the restored rect is read on a settled page.
    const settle = async () => {
      const settleStartedAt = performance.now();
      let lastScrollY = window.scrollY;
      let stableScrollSamples = 0;
      while (stableScrollSamples < 4 &&
          performance.now() - settleStartedAt < 3000) {
        await new Promise((resolve) => setTimeout(resolve, 50));
        if (Math.abs(window.scrollY - lastScrollY) < 0.5) {
          stableScrollSamples += 1;
        } else {
          stableScrollSamples = 0;
        }
        lastScrollY = window.scrollY;
      }
      await new Promise((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)));
    };
    const findVisibleMatch = async (allowScrollIntoView) => {
      let found = matches.find((candidate) => {
        const candidateRect = candidate.getBoundingClientRect();
        return renderedForAction(candidate) && rectInViewport(candidateRect);
      });
      if (found || !allowScrollIntoView) return found || null;
      for (const candidate of matches) {
        if (!renderedForAction(candidate)) continue;
        candidate.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
        await settle();
        const candidateRect = candidate.getBoundingClientRect();
        if (renderedForAction(candidate) && rectInViewport(candidateRect)) {
          found = candidate;
          break;
        }
      }
      return found || null;
    };
    let resolvedMatchIndex = matchIndex;
    let fallbackReason = null;
    let probeIndex = null;
    el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
    await settle();
    let rect = el.getBoundingClientRect();
    let visible = renderedForAction(el) && rectInViewport(rect);
    if (!visible) {
      // The saved match can be a duplicate that this run's DOM order or
      // dynamic mount left offscreen. Re-select a visible sibling match
      // rather than reporting the recorded index as unmeasurable.
      fallbackReason = 'saved-match-not-visible';
      for (const candidate of matches) {
        if (!renderedForAction(candidate)) continue;
        candidate.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
        await settle();
        const candidateRect = candidate.getBoundingClientRect();
        if (renderedForAction(candidate) && rectInViewport(candidateRect)) {
          el = candidate;
          rect = candidateRect;
          resolvedMatchIndex = matches.indexOf(candidate);
          visible = true;
          break;
        }
      }
    }
    if (!visible) {
      // Dynamic nav re-hide can make the recorded scroll position no longer
      // reveal the target at all. Re-probe bounded page positions.
      const maxScroll = Math.max(
        0,
        document.documentElement.scrollHeight - innerHeight,
        document.body ? document.body.scrollHeight - innerHeight : 0
      );
      const rawProbePositions = [
        savedScrollY,
        window.scrollY,
        0,
        innerHeight * 0.4,
        innerHeight * 0.8,
        innerHeight * 1.2,
        maxScroll * 0.25,
        maxScroll * 0.5,
        maxScroll * 0.75,
        maxScroll
      ];
      const __uiCloneRestoreProbeScrollPositions = [];
      const restoreProbeMarker = 'restore-scroll-probe-visible-match';
      for (const raw of rawProbePositions) {
        const y = Math.max(0, Math.min(maxScroll, Math.round(Number(raw) || 0)));
        if (!__uiCloneRestoreProbeScrollPositions.includes(y)) {
          __uiCloneRestoreProbeScrollPositions.push(y);
        }
      }
      for (let index = 0; index < __uiCloneRestoreProbeScrollPositions.length; index += 1) {
        const y = __uiCloneRestoreProbeScrollPositions[index];
        window.scrollTo(0, y);
        window.dispatchEvent(new Event('scroll'));
        await settle();
        const found = await findVisibleMatch(false);
        if (found) {
          el = found;
          rect = found.getBoundingClientRect();
          resolvedMatchIndex = matches.indexOf(found);
          fallbackReason = restoreProbeMarker;
          probeIndex = index;
          visible = true;
          break;
        }
      }
    }
    const renderedForMeasurement = (candidate) => {
      if (!candidate) return false;
      const measurementStyle = getComputedStyle(candidate);
      const measurementRect = candidate.getBoundingClientRect();
      return measurementStyle.display !== 'none' &&
        measurementStyle.visibility !== 'hidden' &&
        Number.parseFloat(measurementStyle.opacity || '1') > 0 &&
        measurementRect.width > 0 && measurementRect.height > 0 &&
        measurementRect.bottom > 0 && measurementRect.right > 0 &&
        measurementRect.top < innerHeight && measurementRect.left < innerWidth;
    };
    let measurementEl = measureSelector === actionSelector
      ? el
      : measurementMatches[measurementMatchIndex];
    if (
      measureSelector !== actionSelector &&
      (!measurementEl || !(measurementEl === el || el.contains(measurementEl)) || !renderedForMeasurement(measurementEl))
    ) {
      measurementEl = measurementMatches.find((candidate) =>
        (candidate === el || el.contains(candidate)) && renderedForMeasurement(candidate)
      ) || null;
    }
    const measurementRect = measurementEl ? measurementEl.getBoundingClientRect() : null;
    return JSON.stringify({
      found: visible && Boolean(measurementEl) && renderedForMeasurement(measurementEl),
      selector: actionSelector,
      matchIndex: resolvedMatchIndex,
      matchCount: matches.length,
      fallbackReason,
      scrollProbeIndex: probeIndex,
      measurementSelector: measureSelector,
      measurementMatchIndex: measurementEl ? measurementMatches.indexOf(measurementEl) : -1,
      measurementMatchCount: measurementMatches.length,
      selection: previousTargetPayload.selection || null,
      // Modified by IMSsensory (fork): latka 90 (IMSsensory) - keep the capture lazy-settle receipt.
      lazySettle: previousTargetPayload.lazySettle || null,
      scrollState: {
        scrollX: window.scrollX,
        scrollY: window.scrollY,
        maxScrollY: maxScrollY(),
        progressY: maxScrollY() > 0 ? window.scrollY / maxScrollY() : 0
      },
      transition: measurementEl ? transitionContract(measurementEl) : null,
      state: {
        phase: 'idle',
        watchedStyle: measurementEl ? watchedStyle(measurementEl) : {},
        ancestorClassPath: measurementEl ? classPath(measurementEl) : []
      },
      actionRect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
      rect: measurementRect
        ? { x: measurementRect.x, y: measurementRect.y, width: measurementRect.width, height: measurementRect.height }
        : null
    });
  })()" > "$target_rect" 2> "$target_rect.stderr"
  if ! target_center_from_rect "$target_rect" "$VIEW_W" "$VIEW_H" >/dev/null; then
    echo "UNMEASURABLE: captured hover target is no longer resolvable"
    return 2
  fi
}

hover_visible_target() {
  local session="$1"
  local selector="$2"
  local measure_selector="$3"
  local target_rect="${4:-}"
  local receipt="${5:-}"
  local center target_x target_y selector_json measure_selector_json match_index measurement_match_index
  if [ -z "$target_rect" ]; then
    agent-browser --session "$session" hover "$selector" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
    return
  fi
  if ! center=$(target_center_from_rect "$target_rect" "$VIEW_W" "$VIEW_H"); then
    echo "UNMEASURABLE: captured hover target is no longer resolvable"
    return 2
  fi
  IFS=$'\t' read -r target_x target_y <<< "$center"
  selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$selector")
  measure_selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$measure_selector")
  if ! read -r match_index measurement_match_index < <(python3 - "$target_rect" <<'PY'
import json
import sys

value = json.loads(open(sys.argv[1], encoding="utf-8").read().strip())
while isinstance(value, str):
    value = json.loads(value)
match_index = value.get("matchIndex")
if not isinstance(match_index, int) or isinstance(match_index, bool) or match_index < 0:
    raise SystemExit(1)
measurement_match_index = value.get("measurementMatchIndex")
if not isinstance(measurement_match_index, int) or isinstance(measurement_match_index, bool):
    measurement_match_index = -1
print(match_index, measurement_match_index)
PY
  ); then
    echo "UNMEASURABLE: hover target match index is unavailable"
    return 2
  fi
  if [ -n "$receipt" ]; then
    agent-browser --session "$session" eval "(() => {
$(hover_state_snapshot_js)
$(hover_timing_probe_js)
      const selector = $selector_json;
      const measureSelector = $measure_selector_json || selector;
      const matchIndex = $match_index;
      const measurementMatchIndex = $measurement_match_index;
      const matches = Array.from(document.querySelectorAll(selector));
      const measurementMatches = Array.from(document.querySelectorAll(measureSelector));
      const el = matches[matchIndex];
      if (!el) return 'missing-target';
      const renderedMeasurement = (candidate) => {
        if (!candidate) return false;
        const style = getComputedStyle(candidate);
        const rect = candidate.getBoundingClientRect();
        return style.display !== 'none' &&
          style.visibility !== 'hidden' &&
          Number.parseFloat(style.opacity || '1') > 0 &&
          rect.width > 0 && rect.height > 0;
      };
      const resolveMeasurementEl = (actionEl) => {
        if (measureSelector === selector) return actionEl;
        const indexed = measurementMatches[measurementMatchIndex];
        if (indexed && (indexed === actionEl || actionEl.contains(indexed)) && renderedMeasurement(indexed)) {
          return indexed;
        }
        return measurementMatches.find((candidate) =>
          (candidate === actionEl || actionEl.contains(candidate)) && renderedMeasurement(candidate)
        ) || null;
      };
      const measurementEl = resolveMeasurementEl(el);
      if (!measurementEl) return 'missing-measurement-target';
      const key = hoverProofKey(selector, matchIndex);
      const proof = {
        schemaVersion: 1,
        selector,
        matchIndex,
        matchCount: matches.length,
        measurementSelector: measureSelector,
        measurementMatchIndex: measurementMatches.indexOf(measurementEl),
        measurementMatchCount: measurementMatches.length,
        armedAt: performance.now(),
        moveAt: null,
        firstPointerEvent: null,
        firstMutation: null,
        firstCommitRaf: null,
        firstHoverRaf: null,
        stableAt: null,
        stableHoverRafCount: 0,
        initial: hoverSnapshot(el, measurementEl),
        commit: null,
        mutation: null,
        final: null,
        changedStyleKeys: [],
        pointerObserved: false,
        mutationObserved: false,
        rafObserved: false,
        maxActiveAnimationCount: activeAnimationCount(measurementEl),
        classMutations: [],
        done: false
      };
      const markPointer = () => {
        if (proof.firstPointerEvent === null) {
          proof.firstPointerEvent = performance.now();
          proof.pointerObserved = true;
        }
      };
      el.addEventListener('pointerover', markPointer, { once: true, capture: true });
      el.addEventListener('pointerenter', markPointer, { once: true, capture: true });
      el.addEventListener('mouseenter', markPointer, { once: true, capture: true });
      const observer = new MutationObserver((records) => {
        if (proof.firstPointerEvent === null) return;
        if (records.some((record) => record.type === 'attributes' && record.attributeName === 'class')) {
          proof.classMutations.push({
            time: performance.now(),
            ancestorClassPath: classPath(measurementEl)
          });
        }
      });
      const observedNodes = new Set([
        ...classPathElements(el),
        ...classPathElements(measurementEl)
      ]);
      for (const node of observedNodes) {
        observer.observe(node, { attributes: true, attributeFilter: ['class'] });
      }
      proof.observer = observer;
      window.__uiCloneHoverTimingProofs[key] = proof;
      const stableSignature = (snapshot) => JSON.stringify({
        watchedStyle: snapshot.watchedStyle,
        ancestorClassPath: snapshot.ancestorClassPath,
        hovered: snapshot.hovered
      });
      const sampleSnapshot = (snapshot) => ({
        watchedStyle: snapshot.watchedStyle,
        ancestorClassPath: snapshot.ancestorClassPath,
        hovered: snapshot.hovered
      });
      const finalize = (samples) => {
        if (!samples.length) {
          samples.push({ time: performance.now(), snapshot: hoverSnapshot(el, measurementEl) });
        }
        const finalSample = samples[samples.length - 1];
        proof.final = sampleSnapshot(finalSample.snapshot);
        const finalSignature = stableSignature(finalSample.snapshot);
        let suffixStart = samples.length - 1;
        while (
          suffixStart > 0 &&
          stableSignature(samples[suffixStart - 1].snapshot) === finalSignature
        ) {
          suffixStart -= 1;
        }
        proof.stableHoverRafCount = samples.length - suffixStart;
        const commitSample = samples[suffixStart];
        proof.firstCommitRaf = commitSample.time;
        proof.commit = sampleSnapshot(commitSample.snapshot);
        if (proof.stableHoverRafCount >= 2) proof.stableAt = samples[suffixStart + 1].time;
        const relevantMutation = (proof.classMutations || []).find((mutation) =>
          mutation.time >= (proof.firstPointerEvent || 0) &&
          mutation.time <= proof.firstCommitRaf &&
          JSON.stringify(mutation.ancestorClassPath) === JSON.stringify(proof.final.ancestorClassPath)
        );
        if (relevantMutation) {
          proof.firstMutation = relevantMutation.time;
          proof.mutation = relevantMutation;
          proof.mutationObserved = true;
        }
        proof.changedStyleKeys = changedKeys(proof.initial, proof.final);
        proof.observer.disconnect();
        delete proof.observer;
        delete proof.classMutations;
        proof.done = true;
      };
      (async () => {
        const samples = [];
        while (proof.moveAt === null && performance.now() - proof.armedAt < 1000) {
          await new Promise((resolve) => requestAnimationFrame(resolve));
        }
        const pointerWaitStart = proof.moveAt || performance.now();
        while (proof.firstPointerEvent === null && performance.now() - pointerWaitStart < 1000) {
          await new Promise((resolve) => requestAnimationFrame(resolve));
        }
        const startAt = proof.firstPointerEvent || proof.moveAt || performance.now();
        const timeoutAt = startAt + 250;
        while (performance.now() <= timeoutAt) {
          await new Promise((resolve) => requestAnimationFrame(resolve));
          const sampledAt = performance.now();
          const snapshot = hoverSnapshot(el, measurementEl);
          proof.rafObserved = true;
          proof.maxActiveAnimationCount = Math.max(
            proof.maxActiveAnimationCount || 0,
            snapshot.activeAnimationCount
          );
          if (snapshot.hovered && proof.firstHoverRaf === null) proof.firstHoverRaf = sampledAt;
          samples.push({ time: sampledAt, snapshot });
        }
        finalize(samples);
      })();
      return 'armed';
    })()" >/dev/null 2>&1 || true
    agent-browser --session "$session" eval "(() => {
$(hover_timing_probe_js)
      const proof = window.__uiCloneHoverTimingProofs[hoverProofKey($selector_json, $match_index)];
      if (proof) proof.moveAt = performance.now();
      return 'move-marked';
    })()" >/dev/null 2>&1 || true
  fi
  agent-browser --session "$session" mouse move "$target_x" "$target_y" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
  [ -n "$receipt" ] || return 0
  agent-browser --session "$session" eval "(async () => {
$(hover_state_snapshot_js)
$(hover_timing_probe_js)
    await new Promise((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const selector = $selector_json;
    const measureSelector = $measure_selector_json || selector;
    const matches = Array.from(document.querySelectorAll(selector));
    const measurementMatches = Array.from(document.querySelectorAll(measureSelector));
    const matchIndex = $match_index;
    const measurementMatchIndex = $measurement_match_index;
    const el = matches[matchIndex];
    if (!el) {
      return JSON.stringify({
        found: false,
        selector,
        matchIndex,
        matchCount: matches.length
      });
    }
    const renderedMeasurement = (candidate) => {
      if (!candidate) return false;
      const style = getComputedStyle(candidate);
      const rect = candidate.getBoundingClientRect();
      return style.display !== 'none' &&
        style.visibility !== 'hidden' &&
        Number.parseFloat(style.opacity || '1') > 0 &&
        rect.width > 0 && rect.height > 0;
    };
    const resolveMeasurementEl = (actionEl) => {
      if (measureSelector === selector) return actionEl;
      const indexed = measurementMatches[measurementMatchIndex];
      if (indexed && (indexed === actionEl || actionEl.contains(indexed)) && renderedMeasurement(indexed)) {
        return indexed;
      }
      return measurementMatches.find((candidate) =>
        (candidate === actionEl || actionEl.contains(candidate)) && renderedMeasurement(candidate)
      ) || null;
    };
    const measurementEl = resolveMeasurementEl(el);
    const actionRect = el.getBoundingClientRect();
    const rect = measurementEl ? measurementEl.getBoundingClientRect() : null;
    const x = Math.min(Math.max(actionRect.left + actionRect.width / 2, 0), innerWidth - 1);
    const y = Math.min(Math.max(actionRect.top + actionRect.height / 2, 0), innerHeight - 1);
    const hit = document.elementFromPoint(x, y);
    const proofKey = hoverProofKey(selector, matchIndex);
    const proof = window.__uiCloneHoverTimingProofs
      ? window.__uiCloneHoverTimingProofs[proofKey]
      : null;
    if (proof) {
      const deadline = performance.now() + 2000;
      while (!proof.done && performance.now() <= deadline) {
        await new Promise((resolve) => requestAnimationFrame(resolve));
      }
    }
    return JSON.stringify({
      found: Boolean(measurementEl),
      selector,
      matchIndex,
      matchCount: matches.length,
      measurementSelector: measureSelector,
      measurementMatchIndex: measurementEl ? measurementMatches.indexOf(measurementEl) : -1,
      measurementMatchCount: measurementMatches.length,
      hovered: el.matches(':hover'),
      pointerReachable: Boolean(hit && (hit === el || el.contains(hit))),
      state: {
        phase: 'hover',
        watchedStyle: measurementEl ? watchedStyle(measurementEl) : {},
        ancestorClassPath: measurementEl ? classPath(measurementEl) : []
      },
      transition: measurementEl ? transitionContract(measurementEl) : null,
      hoverProof: proof || null,
      actionRect: { x: actionRect.x, y: actionRect.y, width: actionRect.width, height: actionRect.height },
      rect: rect ? { x: rect.x, y: rect.y, width: rect.width, height: rect.height } : null
    });
  })()" > "$receipt" 2> "$receipt.stderr"
  if [ ! -f "$HOVER_ACTION_RECEIPT_HELPER" ] \
    || ! python3 "$HOVER_ACTION_RECEIPT_HELPER" "$receipt"; then
    echo "UNMEASURABLE: real pointer did not verify the intended hover target"
    return 2
  fi
  return 0
}

# Modified by IMSsensory (fork): latka 91 (IMSsensory) - hover index scan.
# es43/es44: .footer__menu a (40 matches) and .menu-primary ...>ul>li (6 matches)
# ended at the author rule (reference selector interaction produced no visible
# target-local change) with 0 of 14 watchedStyle keys changed on match 0 on both
# sides and complete pointer receipts in 8 of 8 tries. Only match 0 was ever
# probed, so the rule spoke for 1 of 40 and 1 of 6 matches. When the caller sets
# VIDEO_COMPARE_HOVER_INDEX_SCAN=1 (hover-state-compare does so for
# synth-hover-css targets) such a run probes every rendered reference match with
# the real pointer (hovered, elementFromPoint, pointer event, stable RAF) and
# compares watchedStyle plus own, ::before and ::after styles of the action and
# the measured element. The first reference match that changes is re-recorded
# with that index forced on both sides (exit status of the re-run). A reference
# that changes on 0 of N sends the impl through the same probe: 0 of N on both
# sides with complete proof is inert-both (exit 4, target-hover-inert.json,
# neither a transition PASS nor UNMEASURABLE); an impl change is FAIL (exit 1);
# any missing proof keeps UNMEASURABLE (exit 2). A run whose recorded reference
# match moves never reaches this code.
HOVER_INDEX_SCAN_HELPER="$VMC_SCRIPT_DIR/lib/hover_index_scan.py"
LATKA91_HOVER_SETTLE="${VIDEO_COMPARE_HOVER_SCAN_SETTLE:-0.6}"

_latka91_state_js() {
  cat <<'JS'
    const latka91Keys = ['color', 'backgroundColor', 'backgroundImage', 'borderTopColor',
      'borderRightColor', 'borderBottomColor', 'borderLeftColor', 'outlineColor',
      'outlineStyle', 'opacity', 'transform', 'filter', 'boxShadow', 'textDecorationLine',
      'textDecorationColor', 'fontWeight', 'letterSpacing', 'width', 'height',
      'visibility', 'content'];
    const latka91Style = (el, pseudo) => {
      const style = getComputedStyle(el, pseudo || null);
      const out = {};
      for (const key of latka91Keys) {
        out[key] = style[key] === undefined || style[key] === null ? null : String(style[key]);
      }
      return out;
    };
    const latka91Node = (el) => el ? {
      self: latka91Style(el, null),
      before: latka91Style(el, '::before'),
      after: latka91Style(el, '::after')
    } : null;
JS
}

_latka91_rendered_indexes() {  # <session> <out>
  local session="$1" out="$2"
  local selector_json measure_selector_json
  selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$TARGET_ROI_SELECTOR")
  measure_selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$TARGET_MEASURE_SELECTOR")
  agent-browser --session "$session" eval "(() => {
    const actionSelector = $selector_json;
    const measureSelector = $measure_selector_json || actionSelector;
    const matches = Array.from(document.querySelectorAll(actionSelector));
    const measurementMatches = Array.from(document.querySelectorAll(measureSelector));
    const visible = (el, pointer) => {
      const style = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      if (typeof el.checkVisibility === 'function' &&
          !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) {
        return false;
      }
      return style.display !== 'none' &&
        style.visibility !== 'hidden' &&
        Number.parseFloat(style.opacity || '1') > 0 &&
        (!pointer || style.pointerEvents !== 'none') &&
        rect.width > 0 && rect.height > 0;
    };
    const rendered = [];
    matches.forEach((el, index) => {
      if (!visible(el, true)) return;
      const measured = measureSelector === actionSelector
        ? el
        : measurementMatches.find((candidate) =>
          (candidate === el || el.contains(candidate)) && visible(candidate, false));
      if (measured) rendered.push(index);
    });
    return JSON.stringify({
      matchCount: matches.length,
      measurementMatchCount: measurementMatches.length,
      rendered
    });
  })()" > "$out" 2> "$out.stderr"
}

_latka91_state_snapshot() {  # <session> <target-rect> <out>
  local session="$1" rect="$2" out="$3"
  local selector_json measure_selector_json match_index measurement_match_index
  selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$TARGET_ROI_SELECTOR")
  measure_selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$TARGET_MEASURE_SELECTOR")
  if ! read -r match_index measurement_match_index < <(python3 - "$rect" <<'PY'
import json
import sys

value = json.loads(open(sys.argv[1], encoding="utf-8").read().strip())
while isinstance(value, str):
    value = json.loads(value)
match_index = value.get("matchIndex")
if not isinstance(match_index, int) or isinstance(match_index, bool) or match_index < 0:
    raise SystemExit(1)
measurement_match_index = value.get("measurementMatchIndex")
if not isinstance(measurement_match_index, int) or isinstance(measurement_match_index, bool):
    measurement_match_index = -1
print(match_index, measurement_match_index)
PY
  ); then
    return 2
  fi
  agent-browser --session "$session" eval "(() => {
$(_latka91_state_js)
    const selector = $selector_json;
    const measureSelector = $measure_selector_json || selector;
    const matches = Array.from(document.querySelectorAll(selector));
    const measurementMatches = Array.from(document.querySelectorAll(measureSelector));
    const el = matches[$match_index];
    if (!el) return JSON.stringify({ found: false, matchIndex: $match_index });
    let measured = el;
    if (measureSelector !== selector) {
      const indexed = measurementMatches[$measurement_match_index];
      measured = indexed && (indexed === el || el.contains(indexed))
        ? indexed
        : (measurementMatches.find((candidate) => candidate === el || el.contains(candidate)) || null);
    }
    return JSON.stringify({
      found: Boolean(measured),
      matchIndex: $match_index,
      hovered: el.matches(':hover'),
      action: latka91Node(el),
      measurement: latka91Node(measured)
    });
  })()" > "$out" 2> "$out.stderr"
}

_latka91_scan_side() {  # <side> <session> <url> <dir> <stop-at-first 0|1>
  local side="$1" session="$2" url="$3" dir="$4" stop_first="$5"
  local index reached rect rest receipt hover probes
  rm -rf "$dir"
  mkdir -p "$dir"
  probes="$dir/probes.jsonl"
  : > "$probes"
  # A failed browser step must not end the comparator (set -e): it leaves the
  # probe files incomplete and the decision falls back to UNMEASURABLE.
  _latka89_fresh_daemon "$session" || true
  agent-browser --session "$session" open "$url" 2>&1 | sed -n 1p || true
  sleep "$PRE_ACTION_WAIT"
  agent-browser --session "$session" set viewport "$VIEW_W" "$VIEW_H" 2>&1 | sed -n 1p || true
  freeze_videos "$session" "latka91-$side" || true
  mask_dynamic_selectors "$session" "latka91-$side" || true
  if _latka91_rendered_indexes "$session" "$dir/rendered.json"; then
    for index in $(python3 "$HOVER_INDEX_SCAN_HELPER" indexes "$dir/rendered.json" 2>/dev/null || true); do
      rect="$dir/$index-rect.json"
      rest="$dir/$index-rest.json"
      receipt="$dir/$index-hover.json"
      hover="$dir/$index-hover-state.json"
      reached=1
      if ! capture_target_roi "$session" "$TARGET_ROI_SELECTOR" "$TARGET_MEASURE_SELECTOR" \
          "$rect" "$index" "" "" >/dev/null 2>&1; then
        reached=0
      fi
      if [ "$reached" = "1" ] && ! restore_visible_target_rect \
          "$session" "$TARGET_ROI_SELECTOR" "$TARGET_MEASURE_SELECTOR" "$rect" >/dev/null 2>&1; then
        reached=0
      fi
      if [ "$reached" = "1" ] && ! _latka91_state_snapshot "$session" "$rect" "$rest"; then
        reached=0
      fi
      if [ "$reached" = "1" ] && ! hover_visible_target \
          "$session" "$TARGET_ROI_SELECTOR" "$TARGET_MEASURE_SELECTOR" "$rect" "$receipt" >/dev/null 2>&1; then
        reached=0
      fi
      if [ "$reached" = "1" ]; then
        sleep "$LATKA91_HOVER_SETTLE"
        _latka91_state_snapshot "$session" "$rect" "$hover" || reached=0
      fi
      if ! python3 "$HOVER_INDEX_SCAN_HELPER" probe "$index" "$reached" \
          "$rect" "$rest" "$receipt" "$hover" >> "$probes"; then
        printf '{"index": %s, "reached": false, "changed": null, "reason": "probe helper failed"}\n' \
          "$index" >> "$probes"
      fi
      if [ "$stop_first" = "1" ] && python3 "$HOVER_INDEX_SCAN_HELPER" last-stop "$probes"; then
        break
      fi
    done
  fi
  agent-browser --session "$session" close >/dev/null 2>&1 || true
  python3 "$HOVER_INDEX_SCAN_HELPER" summarize "$side" "$dir/rendered.json" "$probes" > "$dir.json" \
    || printf '{}\n' > "$dir.json"
}

_latka91_index_scan_eligible() {
  [ "${VIDEO_COMPARE_HOVER_INDEX_SCAN:-0}" = "1" ] || return 1
  [ -z "${VIDEO_COMPARE_LATKA91_RERUN:-}" ] || return 1
  [ -n "$TARGET_ROI_SELECTOR" ] || return 1
  [[ "$ACTION" == hover:* ]] || return 1
  [ "${UI_CLONE_VMC_SKIP_RECORD:-0}" != "1" ] || return 1
  [ -f "$HOVER_INDEX_SCAN_HELPER" ] || return 1
  return 0
}

_latka91_rerun() {  # <reference match index>
  local status=0
  cleanup_browsers
  trap - EXIT
  VIDEO_COMPARE_LATKA91_RERUN=1 VIDEO_COMPARE_REF_MATCH_INDEX="$1" \
    bash "$LATKA91_SELF" "${LATKA91_ARGV[@]}" || status=$?
  exit "$status"
}

# Returns 0 when the caller keeps its UNMEASURABLE exit; otherwise exits.
_latka91_resolve() {  # <trigger>
  local trigger="$1" recorded decision kind index scan_dir
  _latka91_index_scan_eligible || return 0
  scan_dir="$OUT_DIR/hover-index-scan"
  recorded="$(target_match_index_from_rect "$TARGET_ROI_REF_RAW" 2>/dev/null || true)"
  echo "▸ Latka 91 hover index scan ($trigger): probing rendered reference matches"
  rm -rf "$scan_dir"
  mkdir -p "$scan_dir"
  _latka91_scan_side ref "${SESSION}-l91ref" "$ORIG_URL" "$scan_dir/ref" 1 || true
  decision=$(python3 "$HOVER_INDEX_SCAN_HELPER" decide \
    "$scan_dir/ref.json" "" "$recorded" "$trigger" "$OUT_DIR") || decision="unmeasurable"
  if [ "$decision" = "scan-impl" ]; then
    echo "  reference hover changes 0 of N rendered matches; probing the implementation"
    _latka91_scan_side impl "${SESSION}-l91impl" "$IMPL_URL" "$scan_dir/impl" 0 || true
    decision=$(python3 "$HOVER_INDEX_SCAN_HELPER" decide \
      "$scan_dir/ref.json" "$scan_dir/impl.json" "$recorded" "$trigger" "$OUT_DIR") || decision="unmeasurable"
  fi
  read -r kind index <<< "$decision"
  case "$kind" in
    rerun)
      echo "  reference hover first changes match $index; re-recording with match $index forced on both sides"
      _latka91_rerun "$index"
      ;;
    inert-both)
      echo "INERT-BOTH: reference and implementation hover change 0 of N rendered matches with complete pointer proof"
      echo "  Selector: $TARGET_ROI_SELECTOR; see $OUT_DIR/target-hover-inert.json"
      exit 4
      ;;
    fail)
      echo -e "${RED}FAIL: reference hover is inert on every rendered match, implementation hover changes match $index${NC}"
      echo "  See $OUT_DIR/target-hover-index-scan.json"
      exit 1
      ;;
    *)
      echo "  hover index scan: no verdict ($decision); see $OUT_DIR/target-hover-index-scan.json"
      return 0
      ;;
  esac
}

# >>> latka 95 (IMSsensory)
# Modified by IMSsensory (fork): latka 95 (IMSsensory) - thin hover change proof.
# Live probe of latka 93 (.button--text): the hover shows a ::before line of
# 199 x 1 px at y=32 of the 224 x 42 ROI. The timing frames drop the 12 px
# padding (y=12..29), so 300 of 300 reference timing frames were black, the
# reference had 0 change points and the run stopped at the author rule,
# although the latka 91 scan saw the recorded match change with full pointer
# proof. Codex consultation, way C: an image proof on the FULL ROI on both
# sides, judged by lib/thin_change_proof.py (component >= 8 px, core >= 64 of
# 255; geometry and energy must match; timing from the component energy,
# 10 % onset, 5 frames >= 95 % settle, arcs within VIDEO_COMPARE_ARC_DELTA).
# Runs only after the author rule's index scan returned without a verdict and
# only when the scan re-derives "changes the recorded match". Returns 0 when
# proven (first/last change rewritten from the component energy; the run
# continues to the usual arc verdict and SSIM), 1 when the caller keeps its
# UNMEASURABLE exit; exits 1 on FAIL (receipt target-thin-change-proof.json).
THIN_CHANGE_PROOF_HELPER="$VMC_SCRIPT_DIR/lib/thin_change_proof.py"
L95_PROVEN=0
_latka95_thin_change_proof() {
  local recorded result kind ref_onset ref_settle impl_onset impl_settle receipt
  receipt="$OUT_DIR/target-thin-change-proof.json"
  rm -f "$receipt" 2>/dev/null || true
  _latka91_index_scan_eligible || return 1
  [[ "$ACTION" == hover:* ]] || return 1
  [ -f "$THIN_CHANGE_PROOF_HELPER" ] || return 1
  [ "${REF_TIMING_SEARCH_START:-1}" -gt 1 ] || return 1
  [ "${IMPL_TIMING_SEARCH_START:-1}" -gt 1 ] || return 1
  recorded="$(target_match_index_from_rect "$TARGET_ROI_REF_RAW" 2>/dev/null || true)"
  python3 "$THIN_CHANGE_PROOF_HELPER" gate "$OUT_DIR/target-hover-index-scan.json" "$recorded" || return 1
  echo "▸ Latka 95 thin change proof: full-ROI image proof on both sides"
  result=$(python3 "$THIN_CHANGE_PROOF_HELPER" prove \
      "$OUT_DIR/ref-frames" "$REF_TIMING_SEARCH_START" \
      "$OUT_DIR/impl-frames" "$IMPL_TIMING_SEARCH_START" \
      "${VIDEO_COMPARE_ARC_DELTA:-18}" "$recorded" "$receipt") \
    || result="unmeasurable thin change helper failed"
  read -r kind ref_onset ref_settle impl_onset impl_settle <<< "$result"
  case "$kind" in
    pass)
      if ! python3 "$THIN_CHANGE_PROOF_HELPER" validate "$receipt"; then
        echo "  thin change proof: receipt does not validate; see $receipt"
        return 1
      fi
      printf '%s\n' "$ref_onset" > "$OUT_DIR/ref-frames/.first-change"
      printf '%s\n' "$ref_settle" > "$OUT_DIR/ref-frames/.last-change"
      printf '%s\n' "$impl_onset" > "$OUT_DIR/impl-frames/.first-change"
      printf '%s\n' "$impl_settle" > "$OUT_DIR/impl-frames/.last-change"
      echo "  thin change proven: ref f-${ref_onset}..f-${ref_settle}, impl f-${impl_onset}..f-${impl_settle} (component energy); arc verdict and SSIM follow"
      return 0
      ;;
    fail)
      echo -e "${RED}FAIL: thin hover change: ${result#fail }${NC}"
      echo "  Selector: $TARGET_ROI_SELECTOR; see $receipt"
      exit 1
      ;;
    *)
      echo "  thin change proof: no proof (${result#unmeasurable }); see $receipt"
      return 1
      ;;
  esac
}

# <<< latka 95
prepare_target_roi_filters() {
  [ -n "$TARGET_ROI_SELECTOR" ] || return 0
  if [ ! -f "$ROI_HELPER" ]; then
    echo -e "${RED}UNMEASURABLE: target ROI helper missing at $ROI_HELPER${NC}"
    return 1
  fi
  local filters
  if ! filters=$(python3 "$ROI_HELPER" plan \
      "$TARGET_ROI_REF_RAW" "$TARGET_ROI_IMPL_RAW" \
      "$VIEW_W" "$VIEW_H" "$TARGET_ROI_PADDING" \
      "$TARGET_ROI_SELECTOR" "$TARGET_ROI_PLAN"); then
    echo -e "${RED}UNMEASURABLE: selector target ROI could not be resolved on both sides${NC}"
    return 1
  fi
  IFS=$'\t' read -r TARGET_ROI_REF_FILTER TARGET_ROI_IMPL_FILTER <<< "$filters"
  if [ -z "$TARGET_ROI_REF_FILTER" ] || [ -z "$TARGET_ROI_IMPL_FILTER" ]; then
    echo -e "${RED}UNMEASURABLE: selector target ROI filters are incomplete${NC}"
    return 1
  fi
  echo "  Target ROI: $TARGET_ROI_SELECTOR"
  echo "    ref:  $TARGET_ROI_REF_FILTER"
  echo "    impl: $TARGET_ROI_IMPL_FILTER"
  return 0
}

# ── Helper: perform action ──
perform_action() {
  local session="$1"
  local action="$2"
  local target_rect="${3:-}"
  local action_receipt="${4:-}"
  local action_onset_file="${5:-}"

  if [[ "$action" == "splash" ]]; then
    # Splash: just wait — the recording captures page load
    sleep "$RECORD_DURATION"
  elif [[ "$action" == click:* ]]; then
    local selector="${action#click:}"
    restore_visible_target_rect "$session" "$selector" "$target_rect" || return 2
    sleep "$PRE_ACTION_WAIT"
    capture_action_onset "$session" "$action_onset_file" || return 2
    agent-browser --session "$session" eval "(() => {
      var el = document.querySelector('$selector');
      if (el) { el.click(); return 'clicked'; }
      return 'not found';
    })()" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
    sleep "$RECORD_DURATION"
  elif [[ "$action" == hover:* ]]; then
    # Hover motion arc. Moves agent-browser's real pointer to the same visible
    # match used for ROI capture so `:hover` fires on the measured element.
    # PRE_ACTION_WAIT lets the page settle before hover so the baseline frames
    # are clean; RECORD_DURATION after hover captures the full entry transition.
    # We don't un-hover — entry-arc coverage is the primary value here; exit is
    # symmetric in most designs and adding move-away would double the per-target
    # time budget without proportional bug coverage.
    local selector="${action#hover:}"
    restore_visible_target_rect "$session" "$selector" "$TARGET_MEASURE_SELECTOR" "$target_rect" || return 2
    sleep "$PRE_ACTION_WAIT"
    capture_action_onset "$session" "$action_onset_file" || return 2
    hover_visible_target \
      "$session" "$selector" "$TARGET_MEASURE_SELECTOR" "$target_rect" "$action_receipt" || return 2
    sleep "$RECORD_DURATION"
  elif [[ "$action" == hover-and-out:* ]]; then
    # Hover entry + exit arc. Captures the case where the exit transition is
    # NOT symmetric with entry (different easing on close, hover-delay,
    # group-hover chain unwind, scaleY-then-translate panel collapses).
    # Symmetric designs are the common case — entry-only `hover:` is cheaper
    # and the default for hover-state-compare.sh; this mode is opt-in for
    # asymmetric designs (Webflow IX2 "On Mouse Leave" handlers, custom
    # cubic-bezier on exit, etc.) where the entry-only sweep would miss real
    # divergence. Total recording length is 2 × RECORD_DURATION.
    #
    # Mouse-move target (0,0) is chosen because (a) it is always inside the
    # viewport (so the cursor doesn't land outside the captured frame and
    # leave :hover stuck on the previous target via Chrome's "last hover
    # under cursor" behavior), and (b) it is at the top-left corner of the
    # page where the typical hover target is unlikely to overlap a
    # second-level element. Pages with full-bleed top-left elements (sticky
    # header, hero menu) can override via the MOUSE_AWAY_X / MOUSE_AWAY_Y
    # env vars.
    local selector="${action#hover-and-out:}"
    local away_x="${MOUSE_AWAY_X:-0}"
    local away_y="${MOUSE_AWAY_Y:-0}"
    restore_visible_target_rect "$session" "$selector" "$TARGET_MEASURE_SELECTOR" "$target_rect" || return 2
    sleep "$PRE_ACTION_WAIT"
    capture_action_onset "$session" "$action_onset_file" || return 2
    hover_visible_target \
      "$session" "$selector" "$TARGET_MEASURE_SELECTOR" "$target_rect" "$action_receipt" || return 2
    sleep "$RECORD_DURATION"
    agent-browser --session "$session" mouse move "$away_x" "$away_y" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
    sleep "$RECORD_DURATION"
  elif [[ -f "$action" ]]; then
    # Custom script
    bash "$action" "$session"
  else
    echo "Unknown action: $action"
    exit 1
  fi
}

start_record_epoch() {
  local session="$1"
  agent-browser --session "$session" eval \
    '(() => {
      window.__uiCloneVmcRecordEpoch = performance.now();
      window.__uiCloneVmcRecordEpochWallMs = Date.now();
      return "ok";
    })()' \
    >/dev/null 2>&1
}

capture_action_onset() {
  local session="$1"
  local out="${2:-}"
  local raw
  [ -n "$out" ] || return 0
  raw=$(agent-browser --session "$session" eval \
    '(() => {
      const epoch = Number(window.__uiCloneVmcRecordEpoch);
      const wallEpoch = Number(window.__uiCloneVmcRecordEpochWallMs);
      const perfRelative = Number.isFinite(epoch)
        ? (performance.now() - epoch) / 1000
        : NaN;
      const wallRelative = Number.isFinite(wallEpoch)
        ? (Date.now() - wallEpoch) / 1000
        : NaN;
      if (Number.isFinite(perfRelative) && perfRelative > 0) {
        if (
          Number.isFinite(wallRelative) && wallRelative > 0 &&
          perfRelative > wallRelative + 1
        ) {
          return wallRelative.toFixed(6);
        }
        return perfRelative.toFixed(6);
      }
      if (Number.isFinite(wallRelative) && wallRelative > 0) {
        return wallRelative.toFixed(6);
      }
      return "";
    })()' \
    2>/dev/null | tail -1 | tr -d '"')
  if [[ ! "$raw" =~ ^[0-9]+([.][0-9]+)?$ ]] \
    || ! awk -v seconds="$raw" 'BEGIN { exit !(seconds + 0 > 0) }'; then
    echo "UNMEASURABLE: recorded action onset timestamp is unavailable"
    return 2
  fi
  printf '%s\n' "$raw" > "$out"
}

# ── Time-coupled media freeze ──
# Autoplaying <video> frames dominate frame-aligned SSIM: a hover target
# overlaying the hero video read flat 0.84 across all 534 frames (backdrop
# frame PHASE, not the hover arc) and scroll/splash modes compared different
# playback phases between the live-network ref and localhost impl. Freeze
# every video identically on BOTH sessions before recording: stub play() at
# the prototype (the ref bundle AND impl controllers re-kick play() on
# scroll — a one-shot pause un-freezes mid-recording), then pause at frame 0.
# Presence/playback/loop fidelity stays enforced elsewhere (video-play-proof,
# runtime-frame-proof, required-media-coverage, transition-fires video kind);
# this removes only frame phase from the VISUAL comparison — a missing or
# wrong video still diffs at its first frame.
# Codex review: do NOT mutate autoplay/loop attributes (loop semantics have
# no other verifying gate — flipping them here could hide a one-sided loop
# defect); only pause at frame 0. Captured attributes go to a sidecar so
# attribute fidelity stays auditable, and the frozen visual verdict remains
# composed with the LIVE media proofs at the post-implement gate (the same
# required-check set always contains video-play-proof / runtime-frame-proof /
# required-media-coverage / transition-fires video kind).
# Two freeze variants:
# - steady-state (hover/scroll): KICK playback first and wait for each video
#   to actually start (or 3s timeout) so play-coupled UI — poster/thumbnail
#   crossfades — reaches the SAME steady state on both sides (localhost
#   videos have played by freeze time, live-network ones may not have:
#   freezing immediately left the poster visible on one side only and made
#   the diff WORSE than the phase noise it removed). Then stub play() at the
#   prototype (site JS re-kicks play() on scroll) and pin every video at
#   frame 0.
# - immediate (splash): recording is already running and the splash overlay
#   owns the early frames; pin without kicking (a kick mid-splash would
#   record a play->pause flash at side-dependent times). The repeated
#   re-pause sweeps catch videos that start during the splash.
FREEZE_STEADY_JS="(async () => { const vids = Array.from(document.querySelectorAll('video')); await Promise.all(vids.map((v) => new Promise((res) => { if (v.currentTime > 0 || v.ended) return res(1); const t = setTimeout(res, 3000); v.addEventListener('playing', () => { clearTimeout(t); res(1); }, { once: true }); try { const p = v.play(); if (p && p.catch) p.catch(() => {}); } catch (_) {} }))); try { HTMLMediaElement.prototype.play = function () { return Promise.resolve(); }; } catch (_) {} const attrs = vids.map((v) => ({ src: (v.currentSrc || v.src || '').split('/').pop(), autoplay: v.autoplay, loop: v.loop, muted: v.muted, playsInline: v.playsInline })); const fr = () => { document.querySelectorAll('video').forEach((v) => { try { v.pause(); v.currentTime = 0; } catch (_) {} }); }; fr(); setTimeout(fr, 300); setTimeout(fr, 1200); return JSON.stringify(attrs); })()"
FREEZE_IMMEDIATE_JS="(() => { try { HTMLMediaElement.prototype.play = function () { return Promise.resolve(); }; } catch (_) {} const attrs = []; document.querySelectorAll('video').forEach((v) => { attrs.push({ src: (v.currentSrc || v.src || '').split('/').pop(), autoplay: v.autoplay, loop: v.loop, muted: v.muted, playsInline: v.playsInline }); }); const fr = () => { document.querySelectorAll('video').forEach((v) => { try { v.pause(); v.currentTime = 0; } catch (_) {} }); }; fr(); setTimeout(fr, 300); setTimeout(fr, 1200); return JSON.stringify(attrs); })()"

freeze_videos() {
  # $1 = session, $2 = sidecar label (ref|impl), $3 = variant (steady|immediate)
  local _js="$FREEZE_STEADY_JS"
  [[ "${3:-steady}" == "immediate" ]] && _js="$FREEZE_IMMEDIATE_JS"
  local _out
  _out=$(agent-browser --session "$1" eval "$_js" 2>/dev/null || true)
  printf '%s\n' "$_out" > "$OUT_DIR/media-freeze-${2}.json" 2>/dev/null || true
}

# ── Splash media mask (distribution redesign fix a) ──
# freeze_videos pins <video> at frame 0, but on some sites the hero <video>
# re-kicks play() after the splash dismisses (autoplay remount defeats the
# one-shot pause), so the post-splash tail is a playing video compared at
# offset timestamps — SSIM noise + bogus change points to the recording end.
# Hide continuously-animating media OUTRIGHT during the splash recording with a
# single injected stylesheet rule: a CSS selector rule applies to every current
# AND future-mounted match, so a late-hydrating hero <video> is covered without
# re-polling. visibility:hidden preserves layout, so the DOM food-arc — the
# intro the gate actually measures — is unaffected. Applied identically on
# ref/impl/refcal via _splash_record, so the comparison stays fair. The
# selector list is env-tunable (UI_CLONE_VMC_SPLASH_MASK_SELECTORS); empty
# disables masking. This neutralizes only frame PHASE of the masked media — a
# missing/wrong video still fails the live media proofs (video-play-proof,
# runtime-frame-proof, required-media-coverage, transition-fires video kind).
SPLASH_MASK_SELECTORS="${UI_CLONE_VMC_SPLASH_MASK_SELECTORS:-video, canvas}"
_splash_mask_media() {
  local session="$1"
  [[ -z "$SPLASH_MASK_SELECTORS" ]] && return 0
  local js
  js="(() => { try { var id='__vmc_media_mask'; var s=document.getElementById(id); if(!s){ s=document.createElement('style'); s.id=id; (document.head||document.documentElement).appendChild(s); } s.textContent=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1] + " { visibility: hidden !important; }"))' "$SPLASH_MASK_SELECTORS"); return 'masked'; } catch (e) { return 'err:'+e; } })()"
  agent-browser --session "$session" eval "$js" 2>/dev/null | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
}

# ── Scroll mode: position-aligned still comparison (no video) ──
# Time-indexed scroll video SSIM is non-discriminative: the sweep quantizes
# into instant scroll steps scheduled per-side with in-page setTimeout, and
# main-thread contention slides step execution by ±1 step independently per
# side — the live reference compared against ITSELF failed 210/324 frames
# (65%). Evidence: e2e closeout tool-gap brief (video-motion-scroll-tool-gap.md).
# Instead both sides screenshot at the same proportional scroll fractions
# after a settle wait and same-named position frames are SSIM-compared —
# identical pages compare identical pixels by construction (ref-vs-ref
# self-test passes structurally; regression-locked by
# tests/test_scroll_position_compare.py).
#
# Spec-declared dynamic masking is shared by scroll-position captures and
# selector-driven hover/click recordings. The latter commonly targets a
# control drawn over a cross-origin video/iframe: pausing local <video> nodes
# cannot freeze the reference iframe, so the changing backdrop would dominate
# the small control ROI even when the control arc itself is exact.
MASK_AREA_CAP_PCT="${VIDEO_COMPARE_MASK_AREA_CAP_PCT:-25}"
mask_dynamic_selectors() {
  # $1 = session, $2 = sidecar label (ref|impl)
  local session="$1" label="$2"
  local sels="${VIDEO_COMPARE_DYNAMIC_SELECTORS:-}"
  [[ -z "$sels" ]] && { printf '[]' > "$OUT_DIR/dynamic-mask-${label}.json"; return 0; }
  local js
  js="(() => {
    const cap = ${MASK_AREA_CAP_PCT};
    let protectedTargets = [];
    try {
      const targetSelector = $(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "${TARGET_ROI_SELECTOR:-}");
      if (targetSelector) protectedTargets = Array.from(document.querySelectorAll(targetSelector));
    } catch (_) {}
    const rendered = (el) => {
      const style = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      return style.display !== 'none'
        && style.visibility !== 'hidden'
        && Number.parseFloat(style.opacity || '1') > 0
        && rect.width > 0 && rect.height > 0;
    };
    const inViewport = (el) => {
      const rect = el.getBoundingClientRect();
      return rect.bottom > 0 && rect.right > 0
        && rect.top < innerHeight && rect.left < innerWidth;
    };
    // Match capture_target_roi: preserve only the visible target this run will
    // actually drive. Protecting every same-selector control let a distant
    // slideshow keep an unrelated dynamic backdrop alive.
    const intendedTarget = protectedTargets.find((el) => rendered(el) && inViewport(el))
      || protectedTargets.find(rendered)
      || null;
    const pageArea = Math.max(document.documentElement.scrollWidth, window.innerWidth)
      * Math.max(document.documentElement.scrollHeight, window.innerHeight);
    const out = [];
    let maskedPct = 0;
    for (const sel of $(python3 -c 'import json,sys; print(json.dumps(sys.argv[1].split("||")))' "$sels")) {
      let els = [];
      try { els = Array.from(document.querySelectorAll(sel)); } catch (e) { out.push({sel, error: String(e), count: 0, masked: false}); continue; }
      const protectedByTarget = Boolean(
        intendedTarget && els.some((el) => el === intendedTarget || el.contains(intendedTarget))
      );
      let area = 0;
      for (const el of els) { const r = el.getBoundingClientRect(); area += Math.max(0, r.width) * Math.max(0, r.height); }
      const areaPct = pageArea ? (area / pageArea) * 100 : 0;
      // Selector recordings compare a small target-local ROI. When the target
      // is independently preserved, exact spec-declared dynamic regions can
      // all be masked without erasing it, even if unrelated earlier masks
      // consumed the page-wide area budget. Full-page scroll captures keep the
      // strict cumulative cap.
      const withinCap = els.length > 0 && (
        Boolean(intendedTarget) || (maskedPct + areaPct) <= cap
      );
      let hiddenCount = 0;
      let persistentRule = false;
      if (withinCap) {
        if (!protectedByTarget) maskedPct += areaPct;
        if (!protectedByTarget) {
          const style = document.createElement('style');
          style.setAttribute('data-ui-clone-dynamic-mask', sel);
          style.textContent = sel + '{visibility:hidden!important}';
          document.head.appendChild(style);
          persistentRule = true;
          hiddenCount = els.length;
        }
        for (const el of els) {
          if (persistentRule) continue;
          if (!(intendedTarget && (el === intendedTarget || el.contains(intendedTarget)))) {
            el.style.visibility = 'hidden';
            hiddenCount++;
            continue;
          }
          // The dynamic region contains the hover control. Keep the control's
          // ancestor path visible, but hide every sibling branch around it.
          // This freezes a canvas/video backdrop without erasing the target.
          let cursor = intendedTarget;
          while (cursor && cursor !== el) {
            const parent = cursor.parentElement;
            if (!parent) break;
            for (const sibling of parent.children) {
              if (sibling !== cursor && !sibling.contains(intendedTarget)) {
                sibling.style.visibility = 'hidden';
                hiddenCount++;
              }
            }
            cursor = parent;
          }
        }
      }
      const masked = hiddenCount > 0;
      out.push({
        sel,
        count: els.length,
        areaPct: Math.round(areaPct * 10) / 10,
        masked,
        protectedByTarget,
        hiddenCount,
        persistentRule
      });
    }
    return JSON.stringify(out);
  })()"
  local raw
  raw=$(agent-browser --session "$session" eval "$js" 2>/dev/null | tail -1)
  python3 -c '
import json, sys
raw = sys.argv[1]
try:
    value = json.loads(raw)
    if isinstance(value, str):
        value = json.loads(value)
except Exception:
    value = []
print(json.dumps(value))
' "$raw" > "$OUT_DIR/dynamic-mask-${label}.json" 2>/dev/null || printf '[]' > "$OUT_DIR/dynamic-mask-${label}.json"
}

if [[ "$ACTION" == "scroll" ]]; then
  # shellcheck source=lib/position-compare.sh
  _VMC_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  source "$_VMC_SCRIPT_DIR/lib/position-compare.sh"
  SCROLL_SAMPLES="${SCROLL_SAMPLES:-24}"
  SCROLL_SETTLE="${SCROLL_SETTLE:-0.45}"

  # Stall-exposure reduction: the position sweep is captured in
  # idempotent, manifest-checkpointed chunks. The manifest is persisted after
  # every position, so a lost background-shell completion wake-up (2 confirmed
  # incidents) re-runs and RESUMES from disk instead of restarting the whole
  # sweep. UI_CLONE_VMC_SCROLL_CHUNK bounds positions captured per invocation
  # (default: the full sweep — behaviour identical to the monolithic run). The
  # comparison below reads every persisted frame, so the verdict is unchanged.
  _VMC_REPO_ROOT="$(cd "$_VMC_SCRIPT_DIR/../.." && pwd)"
  SCROLL_CHUNK_MANIFEST="$OUT_DIR/scroll-chunk-manifest.json"
  SCROLL_CHUNK_SIZE="${UI_CLONE_VMC_SCROLL_CHUNK:-$((SCROLL_SAMPLES + 1))}"
  vmc_manifest_py() {
    PYTHONPATH="$_VMC_REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}" python3 -m ui_clone.scroll_chunk_manifest "$@"
  }

  # Resume run-identity (batch-4 review MAJOR 1): the manifest keyed resume on
  # SCROLL_SAMPLES alone, so fully-captured pos-*.png frames from a PRIOR
  # url/viewport/action/mask run with the same sample count were reused — a
  # replay attack minting a verdict from another page's frames. Bind resume to a
  # run identity (orig/impl URL, viewport, action, dynamic-mask selectors,
  # script version); a mismatch is NOT resumable, so the stale frames + manifest
  # are wiped and recaptured below.
  SCROLL_RUN_IDENTITY="$(printf '%s' "${ORIG_URL}|${IMPL_URL}|${VIEW_W}x${VIEW_H}|${ACTION}|${VIDEO_COMPARE_DYNAMIC_SELECTORS:-}|scrollv2-settle" | python3 -c 'import sys,hashlib; print(hashlib.md5(sys.stdin.buffer.read()).hexdigest())' 2>/dev/null || echo "noid")"

  # Anti-contamination, resume-aware: the out-dir may hold
  # 60fps f-*.png frames from a prior time-indexed run. Always clear those and
  # stale diffs. The pos-*.png are this sweep's PERSISTED chunk artifacts — keep
  # them when resuming the SAME sample grid (so a re-invocation continues from
  # disk); wipe them and the manifest only for a FRESH sweep (no manifest, or a
  # different SCROLL_SAMPLES, whose position fractions would not line up).
  # Resumable iff the on-disk manifest matches BOTH the sample grid AND the run
  # identity (replay-attack guard). A mismatch (different page/viewport/action/
  # mask, or no manifest) is not resumable -> fresh sweep, stale frames wiped.
  # Live page-region digest (batch-7 ITEM 6 / EVASION 3): resume must bind to
  # the ACTUAL target page, not just a self-asserted identity string. Capture a
  # digest of stable rendered text/geometry AND the loaded resource identities.
  # Text + scrollHeight alone reused stale frames after a CSS/JS-only rebuild
  # whose copy and page height stayed unchanged (eBay dogfood); Vite/Next asset
  # URLs make that implementation revision visible without hashing pixels.
  # A prior run's frames whose manifest stored a DIFFERENT page region/resource
  # digest are not resumable. The same eval reports whether the page has a
  # scroll range (drives the distinctness verdict: a non-scrolling page
  # legitimately yields identical frames).
  LIVE_REGION_RAW="$(agent-browser --session "$SESSION" open "$IMPL_URL" >/dev/null 2>&1; agent-browser --session "$SESSION" eval '(() => { var b = document.body ? (document.body.innerText || "") : ""; var resources = performance.getEntriesByType("resource").map((entry) => { try { var url = new URL(entry.name, location.href); return url.pathname + url.search; } catch (_) { return String(entry.name || ""); } }).filter(Boolean).sort(); var styles = Array.from(document.styleSheets || []).map((sheet) => sheet.href || "inline").sort(); return JSON.stringify({ t: b.slice(0, 4000), sh: document.documentElement.scrollHeight, iw: window.innerWidth, ih: window.innerHeight, resources: resources, styles: styles, range: (document.documentElement.scrollHeight - window.innerHeight) > 0 }); })()' 2>/dev/null || echo '{}')"
  LIVE_REGION_DIGEST="$(printf '%s' "$LIVE_REGION_RAW" | python3 -c 'import sys,hashlib; print(hashlib.md5(sys.stdin.buffer.read()).hexdigest())' 2>/dev/null || echo nodigest)"
  LIVE_HAS_RANGE="$(printf '%s' "$LIVE_REGION_RAW" | python3 -c 'import sys, json
v = sys.stdin.read().strip()
for _ in range(3):
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except (ValueError, TypeError):
            break
    else:
        break
print("1" if isinstance(v, dict) and v.get("range") else "0")' 2>/dev/null || echo 1)"

  _VMC_RESUMING=0
  if [ -f "$SCROLL_CHUNK_MANIFEST" ] \
     && vmc_manifest_py resumable "$SCROLL_CHUNK_MANIFEST" "$SCROLL_SAMPLES" "$SCROLL_RUN_IDENTITY" "$LIVE_REGION_DIGEST" >/dev/null 2>&1; then
    _VMC_RESUMING=1
  fi
  rm -f "$OUT_DIR/ref-frames/"f-*.png "$OUT_DIR/impl-frames/"f-*.png "$OUT_DIR/diff-frames/"*.png 2>/dev/null || true
  if [ "$_VMC_RESUMING" = 0 ]; then
    rm -f "$OUT_DIR/ref-frames/"*.png "$OUT_DIR/impl-frames/"*.png 2>/dev/null || true
    rm -f "$SCROLL_CHUNK_MANIFEST" 2>/dev/null || true
  else
    echo "  ↻ resuming scroll sweep from manifest ($SCROLL_CHUNK_MANIFEST)"
  fi

  # Spec-declared dynamic-region masking (observed poster-crossfade class): transition-spec
  # entries with dynamic:true name regions whose presentation state is
  # nondeterministic on the live ref (video/poster crossfades). section-compare
  # already masks them (EXCLUDE_DYNAMIC); the position compare gets the same
  # treatment with the codex-reviewed anti-cheat bounds: exact spec selectors
  # only, identical visibility:hidden on BOTH sides, per-side match counts
  # recorded to a sidecar (a ref-present selector missing from the impl is a
  # FAIL row, so masking can never hide a deleted element), and a total
  # masked-area cap (default 25% of the full scrolled PAGE area — the surface
  # the position sweep compares) above which the selector is NOT masked — an
  # overbroad selector must not blank the comparison. The denominator is the
  # page, not one viewport: observed sidecars recorded areaPct 201/135/63 PERCENT
  # of a single viewport on a 22-viewport page, so every full-bleed
  # spec-declared dynamic section (the eatReal timer carousel at 41.8%) was
  # silently unmaskable and pos-024 failed at every fan-out viewport.
  # Modified by IMSsensory (fork): settle lazy layout before the position sweep.
  # Position fractions are computed against the LIVE scrollHeight at each
  # sample. A reference whose below-the-fold images carry loading="lazy"
  # grows while the sweep scrolls (electrosonic.com: 8062px at load, 9169px
  # after one pass), so early samples use a shorter ruler than late ones and
  # every frame after the first lazy band is phase-shifted against an impl
  # that was already fully laid out.
  # This reveals the lazy layout WITHOUT scrolling: every lazy image is
  # switched to loading="eager" and awaited in place. The earlier pre-scroll
  # walked the page and dispatched scroll events before the first compared
  # frame, which permanently fires one-shot reveals (measured on a fixture:
  # 24 of 26 sampled positions matched the author trajectory, the remaining 2
  # were pre-triggered, and the state variance fell from 2 values to 1). The
  # eager pass reaches the same settled height on the live reference
  # (8962 -> 9169, 0 images still pending) without emitting a scroll. A page
  # whose lazy loading is JS-gated keeps the old walk as a last resort, which
  # the sidecar records as scrollWalk. Applied identically to both sides.
  settle_lazy_layout() {
    local session="$1" label="$2"
    local settle_json
    settle_json="$(agent-browser --session "$session" eval "(async () => {
      const range = () => Math.max(document.documentElement.scrollHeight - window.innerHeight, 0);
      const before = document.documentElement.scrollHeight;
      const started = performance.now();
      const pending = () => Array.from(document.images).filter((img) => !img.complete).length;
      const awaitImages = async (budgetMs) => {
        while (pending() > 0 && performance.now() - started < budgetMs) {
          await new Promise((r) => setTimeout(r, 100));
        }
        return pending();
      };
      let forcedEager = 0;
      for (const img of Array.from(document.images)) {
        if (img.loading === 'lazy') { img.loading = 'eager'; forcedEager += 1; }
        if (typeof img.fetchPriority === 'string') img.fetchPriority = 'high';
      }
      let passes = 0;
      let last = -1;
      while (passes < 4 && last !== document.documentElement.scrollHeight) {
        last = document.documentElement.scrollHeight;
        await awaitImages(8000);
        await new Promise((r) => setTimeout(r, 200));
        passes += 1;
      }
      const jsLazyLeft = document.querySelectorAll('img[data-src]:not([src]), img[data-lazy-src]:not([src]), img[data-original]:not([src])').length;
      let scrollWalk = false;
      if (pending() > 0 || jsLazyLeft > 0) {
        scrollWalk = true;
        const step = Math.max(400, Math.floor(window.innerHeight * 0.75));
        let walkLast = -1;
        let walkPasses = 0;
        while (walkPasses < 4 && walkLast !== document.documentElement.scrollHeight) {
          walkLast = document.documentElement.scrollHeight;
          for (let y = 0; y <= range(); y += step) {
            window.scrollTo({top: y, behavior: 'instant'});
            window.dispatchEvent(new Event('scroll'));
            await new Promise((r) => setTimeout(r, 120));
          }
          window.scrollTo({top: range(), behavior: 'instant'});
          await new Promise((r) => setTimeout(r, 200));
          walkPasses += 1;
        }
        passes += walkPasses;
        await awaitImages(12000);
        window.scrollTo({top: 0, behavior: 'instant'});
        await new Promise((r) => setTimeout(r, 250));
      }
      return JSON.stringify({before, after: document.documentElement.scrollHeight, passes, forcedEager, jsLazyLeft, scrollWalk, pendingImages: pending()});
    })()" 2>/dev/null | tr -d '\n\r')"
    echo "  ▸ ${label} lazy-layout settle: ${settle_json:-unavailable}"
    # Modified by IMSsensory (fork): the sidecar used to end with a stray brace,
    # because bash closes a brace-defaulted expansion at the first brace and
    # emits the second one literally; both settle-*.json files were therefore
    # invalid JSON and no reader could use them. The agent-browser payload is
    # also a double-encoded JSON string, so it is unwrapped to a real object;
    # anything that does not normalise to an object is recorded as empty.
    settle_json="$(printf '%s' "${settle_json:-}" | python3 -c 'import json,sys;v=json.loads(sys.stdin.read().strip());v=json.loads(v) if isinstance(v,str) else v;print(json.dumps(v if isinstance(v,dict) else {}))' 2>/dev/null || true)"
    case "$settle_json" in '{'*) : ;; *) settle_json='{}' ;; esac
    printf '%s\n' "$settle_json" > "$OUT_DIR/settle-${label}.json" 2>/dev/null || true
  }

  capture_scroll_positions() {
    # $1 = session, $2 = url, $3 = frames-dir, $4 = freeze sidecar label
    local session="$1" url="$2" frames_dir="$3" label="$4"
    mkdir -p "$frames_dir"
    # Resume: the manifest lists positions not yet captured for this side, capped
    # at one chunk. Empty => this side is already fully captured (re-invocation
    # after a lost wake-up), so do not re-open the browser.
    local pending
    pending="$(vmc_manifest_py next "$SCROLL_CHUNK_MANIFEST" "$label" "$SCROLL_SAMPLES" "$SCROLL_CHUNK_SIZE" "$frames_dir")"
    if [ -z "$pending" ]; then
      echo "  ↻ $label positions already captured — resuming from manifest"
      return 0
    fi
    agent-browser --session "$session" open "$url" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
    sleep "$PRE_ACTION_WAIT"
    agent-browser --session "$session" set viewport "$VIEW_W" "$VIEW_H" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
    freeze_videos "$session" "$label"
    mask_dynamic_selectors "$session" "$label"
    settle_lazy_layout "$session" "$label"
    local i
    local achieved_y
    for i in $pending; do
      # Return the ACHIEVED window.scrollY (after the clamp), not the target, so
      # the manifest can tell a sticky/static region (identical frames at the
      # same offset) from genuine partial-run padding (batch-8 minor).
      achieved_y="$(agent-browser --session "$session" eval "(() => {
        const max = Math.max(document.documentElement.scrollHeight - window.innerHeight, 0);
        window.scrollTo({top: ($i/$SCROLL_SAMPLES)*max, behavior: 'instant'});
        return String(Math.round(window.scrollY));
      })()" 2>/dev/null | tr -dc '0-9')"
      sleep "$SCROLL_SETTLE"
      agent-browser --session "$session" screenshot "$frames_dir/pos-$(printf '%03d' "$i").png" >/dev/null 2>&1
      # Checkpoint after every position so an interrupted sweep resumes
      # losslessly. frames_dir is passed so the per-frame content fingerprint is
      # recorded at capture (a later content-swap is then re-pending, batch-6
      # ITEM 6). The run identity is persisted so a later invocation for a
      # DIFFERENT page/viewport/action is not resumable (replay-attack guard).
      # The achieved scroll offset is recorded for the sticky-static distinction.
      vmc_manifest_py record "$SCROLL_CHUNK_MANIFEST" "$label" "$SCROLL_SAMPLES" "$i" "$frames_dir" "$SCROLL_RUN_IDENTITY" "${achieved_y:-0}" || true
    done
  }

  echo -e "${BOLD}▸ Capturing position-aligned scroll samples (N=$((SCROLL_SAMPLES + 1)), settle=${SCROLL_SETTLE}s)...${NC}"
  capture_scroll_positions "${SESSION}-orig" "$ORIG_URL" "$OUT_DIR/ref-frames" ref
  agent-browser --session "${SESSION}-orig" close 2>/dev/null
  echo "  ✓ Original positions captured"
  capture_scroll_positions "${SESSION}-impl" "$IMPL_URL" "$OUT_DIR/impl-frames" impl
  agent-browser --session "${SESSION}-impl" close 2>/dev/null
  echo "  ✓ Implementation positions captured"

  # Chunked-resume gate: when UI_CLONE_VMC_SCROLL_CHUNK bounds the sweep, a
  # single invocation may capture only part of it. Comparing a partial sweep
  # would mint a false verdict, so stop here without a verdict and signal that a
  # resume invocation is needed. The default (chunk = full sweep) always
  # completes both sides in one pass, so this branch never fires there and the
  # verdict is identical to the monolithic run.
  if ! vmc_manifest_py complete "$SCROLL_CHUNK_MANIFEST" ref "$SCROLL_SAMPLES" "$OUT_DIR/ref-frames" \
     || ! vmc_manifest_py complete "$SCROLL_CHUNK_MANIFEST" impl "$SCROLL_SAMPLES" "$OUT_DIR/impl-frames"; then
    REF_LEFT="$(vmc_manifest_py next "$SCROLL_CHUNK_MANIFEST" ref "$SCROLL_SAMPLES" "$((SCROLL_SAMPLES + 1))" "$OUT_DIR/ref-frames" | wc -w | tr -d ' ')"
    IMPL_LEFT="$(vmc_manifest_py next "$SCROLL_CHUNK_MANIFEST" impl "$SCROLL_SAMPLES" "$((SCROLL_SAMPLES + 1))" "$OUT_DIR/impl-frames" | wc -w | tr -d ' ')"
    echo -e "${BOLD}↻ scroll sweep chunk captured; ref ${REF_LEFT} / impl ${IMPL_LEFT} positions pending — re-run to resume (manifest: $SCROLL_CHUNK_MANIFEST)${NC}"
    printf '{"status":"resume","reason":"scroll sweep incomplete","refPending":%s,"implPending":%s,"manifest":"%s"}\n' \
      "${REF_LEFT:-0}" "${IMPL_LEFT:-0}" "$SCROLL_CHUNK_MANIFEST" > "$OUT_DIR/scroll-resume.json"
    exit 0
  fi
  rm -f "$OUT_DIR/scroll-resume.json" 2>/dev/null || true

  # Persist the live page-region digest + scroll-range flag into the COMPLETE
  # manifest (it now carries samples/identity, so load_manifest will not reset
  # it): a LATER invocation's resume is checked against THIS page's digest
  # (EVASION 3), and the verify gate reads hasScrollRange to know whether
  # identical frames are legitimate.
  python3 - "$SCROLL_CHUNK_MANIFEST" "$LIVE_REGION_DIGEST" "$LIVE_HAS_RANGE" <<'PY' 2>/dev/null || true
import json
import os
import sys

path, digest, has_range = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
data = {}
if os.path.exists(path):
    try:
        data = json.loads(open(path, encoding="utf-8").read())
    except (OSError, ValueError):
        data = {}
if not isinstance(data, dict):
    data = {}
data["regionDigest"] = digest
data["hasScrollRange"] = has_range
with open(path, "w", encoding="utf-8") as fh:
    json.dump(data, fh, indent=2)
PY

  # Verdict-integrity gate (batch-7 ITEM 6): independently re-derive frame
  # count + distinctness FROM DISK (manifest hashes are advisory) before the
  # SSIM verdict. Duplicate frame content across distinct scroll positions is
  # partial-run padding (EVASION 2) — ref==impl on padded frames would pass
  # SSIM, so the verdict must reject it here. Non-scrolling pages are exempt via
  # the manifest's hasScrollRange flag.
  POSITION_EXIT=0
  if ! vmc_manifest_py verify "$SCROLL_CHUNK_MANIFEST" ref "$SCROLL_SAMPLES" "$OUT_DIR/ref-frames" \
     || ! vmc_manifest_py verify "$SCROLL_CHUNK_MANIFEST" impl "$SCROLL_SAMPLES" "$OUT_DIR/impl-frames"; then
    echo -e "${BOLD}❌ scroll verdict-integrity: frame count mismatch or duplicate-frame padding across distinct positions — not a real sweep${NC}"
    POSITION_EXIT=1
  fi

  echo -e "${BOLD}▸ Comparing position-aligned frames (threshold=$SSIM_THRESHOLD)...${NC}"
  compare_position_frames "$OUT_DIR/ref-frames" "$OUT_DIR/impl-frames" "$OUT_DIR/diff-frames" "$SSIM_THRESHOLD" || POSITION_EXIT=1

  # Anti-cheat companion to dynamic masking: a selector that matched on the
  # ref but not on the impl means the impl is MISSING the dynamic element —
  # masking hid its pixels, so re-surface it as an explicit FAIL row.
  MASK_MISSING=$(python3 - "$OUT_DIR/dynamic-mask-ref.json" "$OUT_DIR/dynamic-mask-impl.json" <<'PY' 2>/dev/null || true
import json, sys
def load(p):
    try:
        return {e["sel"]: e for e in json.load(open(p)) if isinstance(e, dict)}
    except Exception:
        return {}
ref, impl = load(sys.argv[1]), load(sys.argv[2])
for sel, e in ref.items():
    if e.get("count", 0) > 0 and impl.get(sel, {}).get("count", 0) == 0:
        print(sel)
PY
)
  if [[ -n "$MASK_MISSING" ]]; then
    while IFS= read -r _sel; do
      [[ -z "$_sel" ]] && continue
      POSITION_FAIL=$((POSITION_FAIL + 1))
      POSITION_RESULTS="${POSITION_RESULTS}| dynamic-selector ${_sel} | missing-in-impl | ❌ |\n"
      POSITION_EXIT=1
    done <<< "$MASK_MISSING"
  fi

  # Ref-vs-ref noise-floor calibration (borderline-position class): when EVERY
  # failing position is borderline (within 0.02 below threshold), capture the
  # ref a second time at the same fractions and re-verdict each borderline
  # row against the ref's own noise (impl >= refref - 0.015, absolute floor
  # 0.87 — bounds from the codex design review). A genuinely wrong impl
  # scores far below the band and never reaches this pass; missing frames
  # and sub-band scores keep their FAIL.
  # Calibration now runs on ANY failing sweep, not only borderline ones. The
  # borderline gate was backwards: it skipped calibration precisely when the
  # reference was most unstable, and a large deviation was assumed to be a
  # genuine defect. Measured on one observed site, capturing the
  # REFERENCE twice at the same scroll fractions gives ref-vs-ref SSIM 0.640 at
  # pos-010 while impl-vs-impl at the same position is 1.000000 — the impl
  # matched the ref (0.797) BETTER than the ref matched itself, and the failing
  # position set moved between runs ({010,014} then {014,018,019}). Calling
  # that an implementation defect sends the agent editing component source that
  # is not wrong.
  #
  # A position whose ref-vs-ref score is itself below the threshold carries no
  # information about the impl. It still FAILS — a silent pass here is the
  # vacuous-pass pattern this suite exists to prevent — but it is labelled
  # `ref-unstable` so the reason is the harness, not the clone.
  if [[ "$POSITION_EXIT" -eq 1 && -z "$MASK_MISSING" ]]; then
    # A missing impl frame is not a noisy score — the implementation rendered
    # NOTHING at that position, and no ref-vs-ref measurement can speak to it.
    # The old BORDERLINE_ONLY awk disqualified the whole calibration on such a
    # row; dropping that gate to always calibrate would have let a sweep whose
    # only other failures are within the noise floor reach RECAL_FAIL == 0 and
    # zero out POSITION_FAIL, turning a missing frame into a PASS. Calibration
    # still runs (its per-row notes are useful), but it may never release.
    RECAL_MISSING_FRAME=$(awk -F'\t' '
      $3 == "missing-impl-frame" { found = 1 }
      END { print found ? "yes" : "no" }' "$OUT_DIR/diff-frames/position-ssim.tsv")
    if true; then
      echo -e "${BOLD}▸ Failing positions — calibrating ref-vs-ref noise floor...${NC}"
      capture_scroll_positions "${SESSION}-refcal" "$ORIG_URL" "$OUT_DIR/refcal-frames" refcal
      agent-browser --session "${SESSION}-refcal" close 2>/dev/null
      RECAL_FAIL=0
      RECAL_UNSTABLE=0
      RECAL_NOTES=""
      while IFS=$'\t' read -r name ssim verdict; do
        [[ "$verdict" != "fail" ]] && continue
        REFCAL_F="$OUT_DIR/refcal-frames/$name"
        REF_F="$OUT_DIR/ref-frames/$name"
        if [[ ! -f "$REFCAL_F" ]]; then RECAL_FAIL=$((RECAL_FAIL + 1)); continue; fi
        # Modified by IMSsensory (fork): latka 83 (IMSsensory) - ffmpeg must not read the caller's stdin.
        REFREF=$(ffmpeg -nostdin -i "$REF_F" -i "$REFCAL_F" -lavfi "ssim" -f null - 2>&1 | grep -oE 'All:[0-9.]+' | cut -d: -f2 || echo "1")
        [[ -z "$REFREF" ]] && REFREF="1"
        if noise_floor_allows "$ssim" "$REFREF" "$SSIM_THRESHOLD"; then
          RECAL_NOTES="${RECAL_NOTES}| ${name} | ${ssim} | ✅ pass-by-noise-floor (refref=${REFREF}) |\n"
        elif awk -v r="$REFREF" -v t="$SSIM_THRESHOLD" 'BEGIN { exit !(r + 0 < t + 0) }'; then
          # The reference does not reproduce itself here, so this position
          # measures the capture environment, not the implementation. Still a
          # FAIL (never whitelist on an unstable baseline), but named.
          RECAL_FAIL=$((RECAL_FAIL + 1))
          RECAL_UNSTABLE=$((RECAL_UNSTABLE + 1))
          RECAL_NOTES="${RECAL_NOTES}| ${name} | ${ssim} | ❌ ref-unstable — the REFERENCE scores ${REFREF} against a second capture of itself (below the ${SSIM_THRESHOLD} threshold), so this position cannot judge the impl; fix capture stability, not component source |\n"
        else
          RECAL_FAIL=$((RECAL_FAIL + 1))
          RECAL_NOTES="${RECAL_NOTES}| ${name} | ${ssim} | ❌ below noise floor (refref=${REFREF}) |\n"
        fi
      done < "$OUT_DIR/diff-frames/position-ssim.tsv"
      echo -e "$RECAL_NOTES"
      if [[ "$RECAL_UNSTABLE" -gt 0 ]]; then
        echo "  ⚠️  ${RECAL_UNSTABLE} position(s) have an unstable reference (ref-vs-ref below threshold) — those FAILs are harness noise, not clone defects"
      fi
      if [[ "$RECAL_MISSING_FRAME" == "yes" ]]; then
        echo "  ⚠️  a position has no impl frame at all — calibration cannot release this sweep"
        POSITION_RESULTS="${POSITION_RESULTS}${RECAL_NOTES}"
      elif [[ "$RECAL_FAIL" -eq 0 ]]; then
        echo "  ✓ all failing positions within the measured ref-vs-ref noise floor"
        POSITION_PASS=$((POSITION_PASS + POSITION_FAIL))
        POSITION_FAIL=0
        POSITION_RESULTS="${POSITION_RESULTS}${RECAL_NOTES}"
        POSITION_EXIT=0
      else
        POSITION_RESULTS="${POSITION_RESULTS}${RECAL_NOTES}"
      fi
    fi
  fi

  {
    printf '%s\n' \
      "Transition Compare Results (scroll: position-aligned)" \
      "==========================" \
      "Original: $ORIG_URL" \
      "Implementation: $IMPL_URL" \
      "Action: $ACTION" \
      "Total frames: $POSITION_TOTAL" \
      "Pass: $POSITION_PASS" \
      "Fail: $POSITION_FAIL" \
      "Threshold: $SSIM_THRESHOLD" \
      ""
    printf '%b' "$POSITION_RESULTS"
  } > "$OUT_DIR/result.txt"

  if [[ "$POSITION_EXIT" -eq 0 ]]; then
    echo -e "${GREEN}ALL PASS${NC} — scroll-position states match original"
    exit 0
  else
    echo "Diff images saved to: $OUT_DIR/diff-frames/"
    echo -e "${RED}${POSITION_FAIL} FAIL${NC} — scroll-position states differ from original"
    exit 1
  fi
fi

# ── Splash navigation anchor (specific regression fix b) ───────────────────────────
# The splash window used to be pure wall-clock: record, open, sleep N. The
# live ref's hydration latency shifts the splash inside that window by
# seconds run-to-run — late starts clip the arc (vacuous all-PASS on a
# settled tail) and early starts compare different phases. Anchor the
# window END on a deterministic page event instead: after navigation, poll
# until the document is complete and the body has painted, THEN run the
# fixed-duration tail. Both sides get the same logical window regardless of
# load latency.
ANCHOR_TIMEOUT_S="${UI_CLONE_VMC_ANCHOR_TIMEOUT_S:-12}"
_wait_nav_anchor() {
  local session="$1"
  local waited=0
  while [ "$waited" -lt "$ANCHOR_TIMEOUT_S" ]; do
    local ready
    ready=$(agent-browser --session "$session" eval '(() => document.readyState === "complete" && !!document.body && document.body.getBoundingClientRect().height > 0)()' 2>/dev/null | tail -1)
    case "$ready" in *true*) return 0 ;; esac
    sleep 0.5
    waited=$((waited + 1))
  done
  # Review-2 finding 5: a side that never reaches the anchor records a
  # SHIFTED window — exactly the nondeterminism this anchor exists to close.
  # Timeout is an attempt FAILURE (the caller retries, then goes
  # unmeasurable), never a silent shifted-window run.
  echo "  ⚠ navigation anchor timed out after ${ANCHOR_TIMEOUT_S}s — attempt failed"
  return 1
}

# Splash recording with validated retry (specific regression fix b): the recorder
# itself flakes — recordings truncate to <1s under load (the run-5 class:
# ref 60 / impl 36 frames). A truncated capture used to flow straight into
# a vacuous verdict; now the recorded duration is validated immediately and
# the side re-records up to 3 attempts before the run is declared
# unmeasurable.
_recorded_duration() {
  ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 "$1" 2>/dev/null || echo 0
}

write_video_source_metadata() {
  local video="$1"
  local out="$2"
  python3 - "$video" "$out" "$FPS" <<'PY'
import json
import math
import subprocess
import sys
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

video = Path(sys.argv[1])
out = Path(sys.argv[2])
extracted_fps = int(sys.argv[3])
if extracted_fps <= 0:
    raise SystemExit("invalid extracted fps")
digest = sha256(video.read_bytes()).hexdigest()
probe = subprocess.run(
    [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=r_frame_rate,avg_frame_rate",
        "-of",
        "json",
        str(video),
    ],
    check=False,
    capture_output=True,
    text=True,
)
if probe.returncode != 0:
    raise SystemExit("ffprobe failed")
payload = json.loads(probe.stdout or "{}")
streams = payload.get("streams")
if not isinstance(streams, list) or not streams:
    raise SystemExit("missing video stream")
stream = streams[0]
r_raw = stream.get("r_frame_rate")
avg_raw = stream.get("avg_frame_rate")
if not isinstance(r_raw, str) or not isinstance(avg_raw, str):
    raise SystemExit("missing frame rate")
try:
    r_rate = Fraction(r_raw)
    avg_rate = Fraction(avg_raw)
except Exception as exc:
    raise SystemExit("invalid frame rate") from exc
if r_rate <= 0 or avg_rate <= 0 or r_rate != avg_rate:
    raise SystemExit("missing/unknown/VFR source cadence")
ratio = Fraction(extracted_fps, 1) / r_rate
if ratio.denominator != 1 or ratio.numerator <= 0:
    raise SystemExit("noninteger source/extracted cadence")
source_fps = float(r_rate)
if not math.isfinite(source_fps):
    raise SystemExit("invalid source fps")
receipt = {
    "schemaVersion": 1,
    "rawWebmSha256": digest,
    "rFrameRate": r_raw,
    "avgFrameRate": avg_raw,
    "sourceFps": source_fps,
    "cfr": True,
    "extractedFps": extracted_fps,
    "sourceToExtractedRatio": ratio.numerator,
}
out.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
PY
}

bind_capture_retry_source_metadata() {
  local receipt="$1"
  [ -f "$receipt" ] || return 0
  python3 - "$receipt" "$OUT_DIR/ref-video/source-metadata.json" "$OUT_DIR/impl-video/source-metadata.json" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

receipt_path, ref_path, impl_path = [Path(value) for value in sys.argv[1:]]

def load_bound(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "payload": payload,
    }

receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
receipt["sourceMetadata"] = {
    "ref": load_bound(ref_path),
    "impl": load_bound(impl_path),
}
receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
PY
}

_splash_record() {
  local session="$1" url="$2" out_video="$3" side="$4"
  local attempt dur
  for attempt in 1 2 3; do
    # Modified by IMSsensory (fork): latka 89 (IMSsensory) - fresh daemon inherits the wrapper PATH.
    _latka89_fresh_daemon "$session"
    agent-browser --session "$session" open about:blank 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
    agent-browser --session "$session" set viewport "$VIEW_W" "$VIEW_H" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
    agent-browser --session "$session" record start "$out_video" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
    sleep 0.2
    agent-browser --session "$session" open "$url" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
    freeze_videos "$session" "$side" immediate
    _splash_mask_media "$session"
    if ! _wait_nav_anchor "$session"; then
      echo "  ⚠ $side never reached the navigation anchor — re-recording (attempt $attempt/3)"
      agent-browser --session "$session" record stop 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
      agent-browser --session "$session" close 2>/dev/null
      continue
    fi
    sleep "$RECORD_DURATION"
    agent-browser --session "$session" record stop 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
    dur=$(_recorded_duration "$out_video")
    if awk -v d="$dur" -v m="$RECORD_DURATION" 'BEGIN{exit !(d+0 >= m * 0.6)}'; then
      # Modified by IMSsensory (fork): latka 89 (IMSsensory) - wrapper state + raw keyframes.
      _latka89_record_gop_receipt "$side" "$out_video"
      return 0
    fi
    echo "  ⚠ $side splash recording truncated (${dur}s < ${RECORD_DURATION}s window) — re-recording (attempt $attempt/3)"
    agent-browser --session "$session" close 2>/dev/null
  done
  echo -e "${RED}ERROR: $side splash recording kept truncating after 3 attempts — unmeasurable${NC}"
  return 1
}

# >>> latka 94 (IMSsensory)
# Modified by IMSsensory (fork): latka 94 (IMSsensory) - pointer-unreachable targets.
# es46 `.header__skip` (synth-hover-css): 1 rendered match per side, a 1x1 px
# absolute link at (-1000, -1000) of the document that a `:hover, :focus` rule
# moves to (0, 0). Selection found no visible match after scrollIntoView, the
# sweep and the probe, and the run ended UNMEASURABLE twice. When the hover
# index scan is enabled and one side's selection fails, both pages' document
# geometry is measured; every rendered match outside the document on both
# sides with the same count is pointer-unreachable (exit 5,
# target-hover-pointer-unreachable.json, neither PASS nor measured); one side
# only, or a different rendered count, is FAIL (exit 1); missing proof keeps the
# caller's UNMEASURABLE exit. Geometry judged by lib/pointer_unreachable.py.
POINTER_UNREACHABLE_HELPER="$VMC_SCRIPT_DIR/lib/pointer_unreachable.py"

_latka94_geometry() {  # <session> <out>
  local session="$1" out="$2" selector_json
  selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$TARGET_ROI_SELECTOR")
  agent-browser --session "$session" eval "(async () => {
    const selector = $selector_json;
    const out = { schemaVersion: 1, selector: selector,
      viewport: { width: window.innerWidth, height: window.innerHeight },
      matchCount: null, renderedIndexes: [], samples: [], error: null };
    try {
      const all = () => Array.from(document.querySelectorAll(selector));
      const rendered = (el) => {
        const style = getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        if (typeof el.checkVisibility === 'function' &&
            !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) {
          return false;
        }
        return style.display !== 'none' &&
          style.visibility !== 'hidden' &&
          Number.parseFloat(style.opacity || '1') > 0 &&
          style.pointerEvents !== 'none' &&
          rect.width > 0 && rect.height > 0;
      };
      const pinned = (el) => {
        for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
          const position = getComputedStyle(node).position;
          if (position === 'fixed' || position === 'sticky') return true;
        }
        return false;
      };
      const meta = ['offset', 'computedOffset', 'easing', 'composite'];
      const moving = /transform|translate|rotate|scale|left|top|right|bottom|inset|margin|offset|position|width|height|zoom/i;
      const animated = (el) => {
        for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
          const timeline = String(getComputedStyle(node).animationTimeline || 'auto');
          if (timeline.split(',').some((part) => !['auto', 'none', ''].includes(part.trim()))) return true;
          const running = typeof node.getAnimations === 'function' ? node.getAnimations() : [];
          for (const anim of running) {
            if (anim.playState === 'finished' || anim.playState === 'idle') continue;
            let keys = null;
            try {
              keys = anim.effect && typeof anim.effect.getKeyframes === 'function'
                ? anim.effect.getKeyframes().flatMap((frame) => Object.keys(frame)).filter((key) => !meta.includes(key))
                : null;
            } catch (error) {
              keys = null;
            }
            if (anim.transitionProperty) keys = (keys || []).concat([anim.transitionProperty]);
            if (!keys || keys.some((key) => moving.test(key))) return true;
          }
        }
        return false;
      };
      const docSize = () => {
        const root = document.documentElement;
        const body = document.body;
        return {
          W: Math.max(root.scrollWidth, body ? body.scrollWidth : 0, root.clientWidth),
          H: Math.max(root.scrollHeight, body ? body.scrollHeight : 0, root.clientHeight),
          maxX: Math.max(0, root.scrollWidth - root.clientWidth),
          maxY: Math.max(0, root.scrollHeight - root.clientHeight)
        };
      };
      const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
      const settle = async () => {
        const started = performance.now();
        let lastX = window.scrollX;
        let lastY = window.scrollY;
        let stable = 0;
        while (stable < 4 && performance.now() - started < 3000) {
          await wait(50);
          if (Math.abs(window.scrollX - lastX) < 0.5 && Math.abs(window.scrollY - lastY) < 0.5) {
            stable += 1;
          } else {
            stable = 0;
            lastX = window.scrollX;
            lastY = window.scrollY;
          }
        }
        return stable >= 4;
      };
      const go = async (x, y) => {
        window.scrollTo(x, y);
        window.dispatchEvent(new Event('scroll'));
        return settle();
      };
      const sample = async (label, x, y) => {
        const settled = x === null ? await settle() : await go(x, y);
        const size = docSize();
        const current = all();
        out.samples.push({
          label: label,
          requestedX: x,
          requestedY: y,
          targetX: x === null ? null : Math.min(Math.max(0, x), size.maxX),
          targetY: y === null ? null : Math.min(Math.max(0, y), size.maxY),
          scrollX: window.scrollX,
          scrollY: window.scrollY,
          settled: settled,
          W: size.W,
          H: size.H,
          matchCount: current.length,
          rects: out.renderedIndexes.map((index) => {
            const el = current[index];
            if (!el) return { index: index, rendered: false };
            const rect = el.getBoundingClientRect();
            return {
              index: index,
              rendered: rendered(el),
              left: rect.left + window.scrollX,
              top: rect.top + window.scrollY,
              right: rect.right + window.scrollX,
              bottom: rect.bottom + window.scrollY,
              width: rect.width,
              height: rect.height,
              pinned: pinned(el),
              animated: animated(el)
            };
          })
        });
      };
      const matches = all();
      out.matchCount = matches.length;
      matches.forEach((el, index) => {
        if (rendered(el)) out.renderedIndexes.push(index);
      });
      if (out.renderedIndexes.length) {
        await go(0, 1e9);
        await go(0, 0);
        await sample('top', 0, 0);
        for (const index of out.renderedIndexes) {
          const el = all()[index];
          if (el) el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
          await sample('into-view-' + index, null, null);
        }
        const maxY = docSize().maxY;
        const step = Math.max(400, Math.floor(window.innerHeight * 0.75));
        for (let y = step, count = 0; y < maxY && count < 40; y += step, count += 1) {
          await sample('sweep', 0, y);
        }
        for (const fraction of [0.25, 0.5, 0.75]) {
          await sample('probe', 0, Math.round(maxY * fraction));
        }
        await sample('end-y', 0, 1e9);
        await sample('end-x', 1e9, 0);
        await sample('end-xy', 1e9, 1e9);
        await sample('top-again', 0, 0);
      }
    } catch (error) {
      out.error = String((error && error.message) || error);
    }
    return JSON.stringify(out);
  })()" > "$out" 2> "$out.stderr"
}

_latka94_open_measure() {  # <session> <url> <side> <out>
  _latka89_fresh_daemon "$1"
  agent-browser --session "$1" open "$2" 2>&1 | sed -n 1p || true
  sleep "$PRE_ACTION_WAIT"
  agent-browser --session "$1" set viewport "$VIEW_W" "$VIEW_H" 2>&1 | sed -n 1p || true
  freeze_videos "$1" "$3" || true
  mask_dynamic_selectors "$1" "$3" || true
  _latka94_geometry "$1" "$4" || true
  agent-browser --session "$1" close >/dev/null 2>&1 || true
}

# Returns 0 when the caller keeps its UNMEASURABLE exit; otherwise exits 5 or 1.
_latka94_resolve() {  # <failed side: ref|impl>
  local failed="$1" dir receipt decision
  [ "${VIDEO_COMPARE_HOVER_INDEX_SCAN:-0}" = "1" ] || return 0
  case "$ACTION" in hover:*) ;; *) return 0 ;; esac
  [ -n "${TARGET_ROI_SELECTOR:-}" ] && [ -f "$POINTER_UNREACHABLE_HELPER" ] || return 0
  if [ "$failed" = ref ] && [ "$(python3 "$POINTER_UNREACHABLE_HELPER" reason "$TARGET_ROI_REF_RAW" 2>/dev/null || true)" != "no-rendered-match" ]; then
    return 0
  fi
  dir="$OUT_DIR/pointer-geometry"
  receipt="$OUT_DIR/target-hover-pointer-unreachable.json"
  rm -rf "$dir"
  mkdir -p "$dir"
  echo "▸ Latka 94 pointer reachability ($failed selection failed): measuring document geometry on both sides"
  if [ "$failed" = ref ]; then
    _latka94_geometry "${SESSION}-orig" "$dir/ref.json" || true
    _latka94_open_measure "${SESSION}-impl" "$IMPL_URL" impl "$dir/impl.json"
  else
    _latka94_open_measure "${SESSION}-orig" "$ORIG_URL" ref "$dir/ref.json"
    _latka94_geometry "${SESSION}-impl" "$dir/impl.json" || true
  fi
  decision=$(python3 "$POINTER_UNREACHABLE_HELPER" decide \
    "$dir/ref.json" "$dir/impl.json" "$failed" "$receipt" 2>/dev/null) || decision="unmeasurable helper-error"
  case "$decision" in
    pointer-unreachable)
      agent-browser --session "${SESSION}-orig" close >/dev/null 2>&1 || true
      agent-browser --session "${SESSION}-impl" close >/dev/null 2>&1 || true
      echo "POINTER-UNREACHABLE: every rendered match lies outside the document on both sides; no pointer can hover it"
      echo "  Selector: $TARGET_ROI_SELECTOR; see $receipt"
      exit 5
      ;;
    fail)
      agent-browser --session "${SESSION}-orig" close >/dev/null 2>&1 || true
      agent-browser --session "${SESSION}-impl" close >/dev/null 2>&1 || true
      echo -e "${RED}FAIL: hover target is pointer-unreachable on one side only, or the rendered counts differ${NC}"
      echo "  See $receipt"
      exit 1
      ;;
    *)
      echo "  pointer reachability: no verdict ($decision); see $receipt"
      return 0
      ;;
  esac
}

# <<< latka 94
# >>> latka 94b (IMSsensory)
# Modified by IMSsensory (fork): latka 94b (IMSsensory) - viewport frame for pinned matches.
# The live es46 run of latka 94 ended "no verdict (reference-fixed-or-sticky)":
# `.header__skip` sits in a pinned header, its viewport rect stayed
# (-1000,-1000)-(-999,-999) in 21 of 21 samples while the document rect moved
# with the scroll. Second Codex consultation, way B (joint with the operator):
# a match that is fixed/sticky (self or ancestor) is judged in the viewport
# frame. These redefinitions replace the latka 94 functions above (bash keeps
# the last definition; the call sites are unchanged): geometry schema 2 adds
# the raw getBoundingClientRect() as `viewportRect` per rect and
# innerWidth/innerHeight per sample next to the document fields, and the
# verdict messages no longer say "outside the document" only.
_latka94_geometry() {  # <session> <out>
  local session="$1" out="$2" selector_json
  selector_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$TARGET_ROI_SELECTOR")
  agent-browser --session "$session" eval "(async () => {
    const selector = $selector_json;
    const out = { schemaVersion: 2, selector: selector,
      viewport: { width: window.innerWidth, height: window.innerHeight },
      matchCount: null, renderedIndexes: [], samples: [], error: null };
    try {
      const all = () => Array.from(document.querySelectorAll(selector));
      const rendered = (el) => {
        const style = getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        if (typeof el.checkVisibility === 'function' &&
            !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) {
          return false;
        }
        return style.display !== 'none' &&
          style.visibility !== 'hidden' &&
          Number.parseFloat(style.opacity || '1') > 0 &&
          style.pointerEvents !== 'none' &&
          rect.width > 0 && rect.height > 0;
      };
      const pinned = (el) => {
        for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
          const position = getComputedStyle(node).position;
          if (position === 'fixed' || position === 'sticky') return true;
        }
        return false;
      };
      const meta = ['offset', 'computedOffset', 'easing', 'composite'];
      const moving = /transform|translate|rotate|scale|left|top|right|bottom|inset|margin|offset|position|width|height|zoom/i;
      const animated = (el) => {
        for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
          const timeline = String(getComputedStyle(node).animationTimeline || 'auto');
          if (timeline.split(',').some((part) => !['auto', 'none', ''].includes(part.trim()))) return true;
          const running = typeof node.getAnimations === 'function' ? node.getAnimations() : [];
          for (const anim of running) {
            if (anim.playState === 'finished' || anim.playState === 'idle') continue;
            let keys = null;
            try {
              keys = anim.effect && typeof anim.effect.getKeyframes === 'function'
                ? anim.effect.getKeyframes().flatMap((frame) => Object.keys(frame)).filter((key) => !meta.includes(key))
                : null;
            } catch (error) {
              keys = null;
            }
            if (anim.transitionProperty) keys = (keys || []).concat([anim.transitionProperty]);
            if (!keys || keys.some((key) => moving.test(key))) return true;
          }
        }
        return false;
      };
      const docSize = () => {
        const root = document.documentElement;
        const body = document.body;
        return {
          W: Math.max(root.scrollWidth, body ? body.scrollWidth : 0, root.clientWidth),
          H: Math.max(root.scrollHeight, body ? body.scrollHeight : 0, root.clientHeight),
          maxX: Math.max(0, root.scrollWidth - root.clientWidth),
          maxY: Math.max(0, root.scrollHeight - root.clientHeight)
        };
      };
      const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
      const settle = async () => {
        const started = performance.now();
        let lastX = window.scrollX;
        let lastY = window.scrollY;
        let stable = 0;
        while (stable < 4 && performance.now() - started < 3000) {
          await wait(50);
          if (Math.abs(window.scrollX - lastX) < 0.5 && Math.abs(window.scrollY - lastY) < 0.5) {
            stable += 1;
          } else {
            stable = 0;
            lastX = window.scrollX;
            lastY = window.scrollY;
          }
        }
        return stable >= 4;
      };
      const go = async (x, y) => {
        window.scrollTo(x, y);
        window.dispatchEvent(new Event('scroll'));
        return settle();
      };
      const sample = async (label, x, y) => {
        const settled = x === null ? await settle() : await go(x, y);
        const size = docSize();
        const current = all();
        const sx = window.scrollX;
        const sy = window.scrollY;
        out.samples.push({
          label: label,
          requestedX: x,
          requestedY: y,
          targetX: x === null ? null : Math.min(Math.max(0, x), size.maxX),
          targetY: y === null ? null : Math.min(Math.max(0, y), size.maxY),
          scrollX: sx,
          scrollY: sy,
          settled: settled,
          W: size.W,
          H: size.H,
          innerWidth: window.innerWidth,
          innerHeight: window.innerHeight,
          matchCount: current.length,
          rects: out.renderedIndexes.map((index) => {
            const el = current[index];
            if (!el) return { index: index, rendered: false };
            const rect = el.getBoundingClientRect();
            return {
              index: index,
              rendered: rendered(el),
              left: rect.left + sx,
              top: rect.top + sy,
              right: rect.right + sx,
              bottom: rect.bottom + sy,
              width: rect.width,
              height: rect.height,
              viewportRect: { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom },
              pinned: pinned(el),
              animated: animated(el)
            };
          })
        });
      };
      const matches = all();
      out.matchCount = matches.length;
      matches.forEach((el, index) => {
        if (rendered(el)) out.renderedIndexes.push(index);
      });
      if (out.renderedIndexes.length) {
        await go(0, 1e9);
        await go(0, 0);
        await sample('top', 0, 0);
        for (const index of out.renderedIndexes) {
          const el = all()[index];
          if (el) el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
          await sample('into-view-' + index, null, null);
        }
        const maxY = docSize().maxY;
        const step = Math.max(400, Math.floor(window.innerHeight * 0.75));
        for (let y = step, count = 0; y < maxY && count < 40; y += step, count += 1) {
          await sample('sweep', 0, y);
        }
        for (const fraction of [0.25, 0.5, 0.75]) {
          await sample('probe', 0, Math.round(maxY * fraction));
        }
        await sample('end-y', 0, 1e9);
        await sample('end-x', 1e9, 0);
        await sample('end-xy', 1e9, 1e9);
        await sample('top-again', 0, 0);
      }
    } catch (error) {
      out.error = String((error && error.message) || error);
    }
    return JSON.stringify(out);
  })()" > "$out" 2> "$out.stderr"
}

# Returns 0 when the caller keeps its UNMEASURABLE exit; otherwise exits 5 or 1.
_latka94_resolve() {  # <failed side: ref|impl>
  local failed="$1" dir receipt decision
  [ "${VIDEO_COMPARE_HOVER_INDEX_SCAN:-0}" = "1" ] || return 0
  case "$ACTION" in hover:*) ;; *) return 0 ;; esac
  [ -n "${TARGET_ROI_SELECTOR:-}" ] && [ -f "$POINTER_UNREACHABLE_HELPER" ] || return 0
  if [ "$failed" = ref ] && [ "$(python3 "$POINTER_UNREACHABLE_HELPER" reason "$TARGET_ROI_REF_RAW" 2>/dev/null || true)" != "no-rendered-match" ]; then
    return 0
  fi
  dir="$OUT_DIR/pointer-geometry"
  receipt="$OUT_DIR/target-hover-pointer-unreachable.json"
  rm -rf "$dir"
  mkdir -p "$dir"
  echo "▸ Latka 94b pointer reachability ($failed selection failed): measuring document and viewport geometry on both sides"
  if [ "$failed" = ref ]; then
    _latka94_geometry "${SESSION}-orig" "$dir/ref.json" || true
    _latka94_open_measure "${SESSION}-impl" "$IMPL_URL" impl "$dir/impl.json"
  else
    _latka94_open_measure "${SESSION}-orig" "$ORIG_URL" ref "$dir/ref.json"
    _latka94_geometry "${SESSION}-impl" "$dir/impl.json" || true
  fi
  decision=$(python3 "$POINTER_UNREACHABLE_HELPER" decide \
    "$dir/ref.json" "$dir/impl.json" "$failed" "$receipt" 2>/dev/null) || decision="unmeasurable helper-error"
  case "$decision" in
    pointer-unreachable)
      agent-browser --session "${SESSION}-orig" close >/dev/null 2>&1 || true
      agent-browser --session "${SESSION}-impl" close >/dev/null 2>&1 || true
      echo "POINTER-UNREACHABLE: every rendered match is out of pointer reach on both sides (outside the document, or fixed/sticky outside the viewport at every scroll position); no pointer can hover it"
      echo "  Selector: $TARGET_ROI_SELECTOR; see $receipt"
      exit 5
      ;;
    fail)
      agent-browser --session "${SESSION}-orig" close >/dev/null 2>&1 || true
      agent-browser --session "${SESSION}-impl" close >/dev/null 2>&1 || true
      echo -e "${RED}FAIL: hover target is pointer-unreachable on one side only, or the rendered counts differ${NC}"
      echo "  See $receipt"
      exit 1
      ;;
    *)
      echo "  pointer reachability: no verdict ($decision); see $receipt"
      return 0
      ;;
  esac
}
# <<< latka 94b
# Test hook (specific regression corrupted-frame fixture): skip the browser phases and
# run extraction/compare against pre-seeded $OUT_DIR/{ref,impl}-video/raw.webm.
if [[ "${UI_CLONE_VMC_SKIP_RECORD:-0}" == "1" ]]; then
  echo -e "${YELLOW}▸ UI_CLONE_VMC_SKIP_RECORD=1 — using pre-seeded recordings${NC}"
else

# ── Phase 1: Record original ──
echo -e "${BOLD}▸ Recording original...${NC}"

if [[ "$ACTION" == "splash" ]]; then
  # Splash symmetry: this side used to record seconds 3..8
  # after navigation while the impl recorded 0..5 — frame-aligned SSIM then
  # compared a settled page against a mid-splash one by construction. Record
  # from navigation start on BOTH sides (blank page, viewport, record, open),
  # with duration-validated retry (_splash_record handles record start/stop).
  _splash_record "${SESSION}-orig" "$ORIG_URL" "$OUT_DIR/ref-video/raw.webm" ref || exit 2
else
  # Modified by IMSsensory (fork): latka 89 (IMSsensory) - fresh daemon inherits the wrapper PATH.
  _latka89_fresh_daemon "${SESSION}-orig"
  agent-browser --session "${SESSION}-orig" open "$ORIG_URL" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
  sleep "$PRE_ACTION_WAIT"
  agent-browser --session "${SESSION}-orig" set viewport "$VIEW_W" "$VIEW_H" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
  agent-browser --session "${SESSION}-orig" record start "$OUT_DIR/ref-video/raw.webm" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
  start_record_epoch "${SESSION}-orig"
  # >>> latka 87e (IMSsensory)
  # Modified by IMSsensory (fork): latka 87e (IMSsensory) - review round 21 SR1:
  # two statements of the latka 87c comment below are WITHDRAWN and kept only
  # as history; they are not current claims: "within one 30 fps frame of
  # raw.webm PTS 0 (5 of 5 runs)" and "an epoch set before it would lead
  # PTS 0 by about two frames". The only authoritative measurement is the
  # latka 87d block: 0-28 ms after return, 27-65 ms before it, after closer
  # in 3 of 5 runs, the ranges overlap in 2 of 5.
  # <<< latka 87e
  # Modified by IMSsensory (fork): latka 87c (IMSsensory) - agent-browser 0.45.0
  # `record start` keeps the page context (measured: window state, DOM and
  # performance.timeOrigin survive). The epoch is still set AFTER it returns,
  # because that lands within one 30 fps frame of raw.webm PTS 0 (5 of 5 runs),
  # while an epoch set before it would lead PTS 0 by about two frames.
  # >>> latka 87d (IMSsensory)
  # Modified by IMSsensory (fork): latka 87d (IMSsensory) - correction of the two
  # lines above after review round 20: measured epoch error against raw.webm
  # PTS 0 (5 runs) is 0-28 ms after return and 27-65 ms before it; after is
  # closer in 3 of 5 runs, the ranges overlap in 2 of 5.
  # <<< latka 87d
  # Freeze and masks run after recording starts so the video shows them applied.
  freeze_videos "${SESSION}-orig" ref
  mask_dynamic_selectors "${SESSION}-orig" ref
  if [ -n "$TARGET_ROI_SELECTOR" ]; then
    # Modified by IMSsensory (fork): latka 91 (IMSsensory) - the index-scan re-run
    # forces the reference match (5th argument); empty, as on every other run,
    # keeps the unforced reference selection exactly as before.
    if ! capture_target_roi \
        "${SESSION}-orig" "$TARGET_ROI_SELECTOR" "$TARGET_MEASURE_SELECTOR" "$TARGET_ROI_REF_RAW" \
        "${VIDEO_COMPARE_REF_MATCH_INDEX:-}"; then
      # >>> latka 94 (IMSsensory)
      # Modified by IMSsensory (fork): latka 94 (IMSsensory) - may exit 5 or 1.
      _latka94_resolve ref
      # <<< latka 94
      echo -e "${RED}UNMEASURABLE: reference hover target ROI capture failed${NC}"
      agent-browser --session "${SESSION}-orig" close 2>/dev/null
      exit 2
    fi
    if ! TARGET_ROI_FORCED_MATCH_INDEX=$(target_match_index_from_rect "$TARGET_ROI_REF_RAW"); then
      echo -e "${RED}UNMEASURABLE: reference hover target match index is unavailable${NC}"
      agent-browser --session "${SESSION}-orig" close 2>/dev/null
      exit 2
    fi
    # Modified by IMSsensory (fork): missing measurement index is not fatal - a run
    # whose measured element IS the action element has nothing extra to reproduce.
    TARGET_ROI_FORCED_MEASUREMENT_INDEX="$(target_measurement_match_index_from_rect "$TARGET_ROI_REF_RAW" || true)"
    if ! TARGET_ROI_FORCED_SCROLL_Y=$(target_scroll_y_from_rect "$TARGET_ROI_REF_RAW"); then
      echo -e "${RED}UNMEASURABLE: reference hover target scroll state is unavailable${NC}"
      agent-browser --session "${SESSION}-orig" close 2>/dev/null
      exit 2
    fi
  fi
  sleep 2
  if ! perform_action \
      "${SESSION}-orig" "$ACTION" "$TARGET_ROI_REF_RAW" \
      "$OUT_DIR/ref-video/hover-action.raw.json" \
      "$OUT_DIR/ref-video/action-onset-seconds.txt"; then
    agent-browser --session "${SESSION}-orig" record stop >/dev/null 2>&1 || true
    agent-browser --session "${SESSION}-orig" close 2>/dev/null || true
    echo -e "${RED}UNMEASURABLE: reference selector action was not verified${NC}"
    exit 2
  fi
  agent-browser --session "${SESSION}-orig" record stop 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
  # Modified by IMSsensory (fork): latka 89 (IMSsensory) - wrapper state + raw keyframes.
  _latka89_record_gop_receipt ref "$OUT_DIR/ref-video/raw.webm"
fi

agent-browser --session "${SESSION}-orig" close 2>/dev/null

echo "  ✓ Original recorded"

# ── Phase 2: Record implementation ──
echo -e "${BOLD}▸ Recording implementation...${NC}"

if [[ "$ACTION" == "splash" ]]; then
  # Viewport parity: record BEFORE opening the URL to catch the
  # splash from t=0, with the viewport pinned on a blank page first (the
  # impl side once recorded at the session default and every frame pair
  # size-mismatched). Duration-validated retry via _splash_record.
  _splash_record "${SESSION}-impl" "$IMPL_URL" "$OUT_DIR/impl-video/raw.webm" impl || exit 2
else
  # Modified by IMSsensory (fork): latka 89 (IMSsensory) - fresh daemon inherits the wrapper PATH.
  _latka89_fresh_daemon "${SESSION}-impl"
  agent-browser --session "${SESSION}-impl" open "$IMPL_URL" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
  sleep "$PRE_ACTION_WAIT"
  agent-browser --session "${SESSION}-impl" set viewport "$VIEW_W" "$VIEW_H" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
  agent-browser --session "${SESSION}-impl" record start "$OUT_DIR/impl-video/raw.webm" 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
  start_record_epoch "${SESSION}-impl"
  freeze_videos "${SESSION}-impl" impl
  mask_dynamic_selectors "${SESSION}-impl" impl
  if [ -n "$TARGET_ROI_SELECTOR" ]; then
    if ! capture_target_roi \
        "${SESSION}-impl" "$TARGET_ROI_SELECTOR" "$TARGET_MEASURE_SELECTOR" "$TARGET_ROI_IMPL_RAW" "$TARGET_ROI_FORCED_MATCH_INDEX" "$TARGET_ROI_FORCED_SCROLL_Y" "$TARGET_ROI_FORCED_MEASUREMENT_INDEX"; then
      # >>> latka 94 (IMSsensory)
      # Modified by IMSsensory (fork): latka 94 (IMSsensory) - may exit 5 or 1.
      _latka94_resolve impl
      # <<< latka 94
      echo -e "${RED}UNMEASURABLE: implementation hover target ROI capture failed${NC}"
      agent-browser --session "${SESSION}-impl" close 2>/dev/null
      exit 2
    fi
  fi
  sleep 2
  if ! perform_action \
      "${SESSION}-impl" "$ACTION" "$TARGET_ROI_IMPL_RAW" \
      "$OUT_DIR/impl-video/hover-action.raw.json" \
      "$OUT_DIR/impl-video/action-onset-seconds.txt"; then
    agent-browser --session "${SESSION}-impl" record stop >/dev/null 2>&1 || true
    agent-browser --session "${SESSION}-impl" close 2>/dev/null || true
    echo -e "${RED}UNMEASURABLE: implementation selector action was not verified${NC}"
    exit 2
  fi
  agent-browser --session "${SESSION}-impl" record stop 2>&1 | sed -n 1p  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - no SIGPIPE 141 under pipefail
  # Modified by IMSsensory (fork): latka 89 (IMSsensory) - wrapper state + raw keyframes.
  _latka89_record_gop_receipt impl "$OUT_DIR/impl-video/raw.webm"
fi

agent-browser --session "${SESSION}-impl" close 2>/dev/null

echo "  ✓ Implementation recorded"

fi  # UI_CLONE_VMC_SKIP_RECORD

if ! prepare_target_roi_filters; then
  exit 2
fi

# ── Phase 3: Extract frames at 60fps ──
echo -e "${BOLD}▸ Extracting frames at ${FPS}fps...${NC}"

# Loop-10 fix (a): the old `ffmpeg ... 2>/dev/null` swallowed extraction
# failures, so the PREVIOUS run's frames stayed in the frame dirs and the
# verdict silently compared stale frames against a fresh recording (run-3
# reported a byte-identical verdict to run-2 after an impl retime). Frame
# dirs are wiped BEFORE extraction, ffmpeg stderr is surfaced, a failed or
# empty extraction is a HARD error, and each frame dir is fingerprinted to
# its source recording so cross-run reuse is structurally impossible.
rm -f "$OUT_DIR/ref-frames/"*.png "$OUT_DIR/impl-frames/"*.png "$OUT_DIR/diff-frames/"*.png \
      "$OUT_DIR/ref-frames/.fingerprint" "$OUT_DIR/impl-frames/.fingerprint" \
      "$OUT_DIR/ref-frames/.first-change" "$OUT_DIR/impl-frames/.first-change" \
      "$OUT_DIR/ref-frames/.last-change" "$OUT_DIR/impl-frames/.last-change" 2>/dev/null || true

_video_md5() {
  python3 -c 'import hashlib,sys;print(hashlib.md5(open(sys.argv[1],"rb").read()).hexdigest())' "$1" 2>/dev/null || echo "unreadable"
}

# Modified by IMSsensory (fork): latka 87 (IMSsensory) - selector working clip anchored on the
# action onset. The onset (action-onset-seconds.txt) is seconds since the record
# epoch taken right after `record start`, i.e. the raw.webm timeline, and it is
# written during recording, before this trim. The old tail-only window
# (raw_duration - RECORD_DURATION) began 412-481 ms AFTER the hover onset in 16
# of 16 es38 recordings, so frame 1 was already the hovered state. hover: and
# click: sleep exactly RECORD_DURATION after the onset, so the window is
# [onset - lead, onset - lead + RECORD_DURATION], never later than the old tail.
# Lead 1.0 s: under the 3 s PRE_ACTION_WAIT settle before the onset, 6x the
# measured 167 ms onset-to-visible-change offset, 4.0 s left after the onset.
# Output: trim_start<TAB>reason<TAB>onset on the working clip (empty = unmapped).
SELECTOR_ONSET_LEAD_SECONDS="${SELECTOR_ONSET_LEAD_SECONDS:-1.0}"
_latka87_selector_trim_plan() {
  awk -v duration="$1" -v record="$2" -v onset="$3" -v lead="$4" -v action="$5" '
    BEGIN {
      num = "^[0-9]+([.][0-9]+)?$"
      if (duration !~ num || record !~ num || lead !~ num || lead + 0 <= 0) exit 2
      tail = duration - record
      if (tail < 0) tail = 0
      if (action !~ /^(hover|click):/) {
        printf "%.6f\ttail-action-not-onset-anchored\t\n", tail
        exit 0
      }
      if (onset !~ num || onset + 0 <= 0) {
        printf "%.6f\ttail-onset-unavailable\t\n", tail
        exit 0
      }
      start = onset - lead
      reason = "onset-anchored-lead"
      if (start <= 0) { start = 0; reason = "onset-anchored-clamped-to-raw-start" }
      if (start >= tail) { start = tail; reason = "tail-onset-inside-tail" }
      printf "%.6f\t%s\t%.6f\n", start, reason, onset - start
    }
  '
}

_selector_working_video() {
  local side="$1"
  local raw="$OUT_DIR/${side}-video/raw.webm"
  local working="$OUT_DIR/${side}-video/working.webm"
  local receipt="$OUT_DIR/${side}-video/working-video.json"
  local fflog="$OUT_DIR/ffmpeg-trim-${side}.log"
  local raw_duration trim_start working_duration
  # Modified by IMSsensory (fork): latka 87 (IMSsensory) - onset-anchored window state.
  local onset_raw trim_plan trim_reason onset_working
  local onset_working_file="$OUT_DIR/${side}-video/action-onset-working-seconds.txt"

  [ -n "$TARGET_ROI_SELECTOR" ] || { printf '%s\n' "$raw"; return 0; }
  if [[ "${UI_CLONE_VMC_SKIP_RECORD:-0}" == "1" ]]; then
    printf '%s\n' "$raw"
    return 0
  fi

  raw_duration=$(_recorded_duration "$raw")
  if ! awk -v value="$raw_duration" 'BEGIN { exit !(value + 0 > 0) }'; then
    echo -e "${RED}UNMEASURABLE: selector ${side} raw WebM duration is unavailable${NC}"
    return 2
  fi

  # Browser-side record stop/save may keep seconds of orchestration tail before
  # the intended selector window. Preserve raw.webm for audit, but compare a
  # bounded working clip so ffmpeg extraction cannot spend minutes on orphaned
  # frames before retained-tail onset normalization.
  # Modified by IMSsensory (fork): latka 87 (IMSsensory) - the window must contain the action
  # onset with SELECTOR_ONSET_LEAD_SECONDS of rest before it (was: last
  # RECORD_DURATION seconds only, which started after the hover in es38).
  rm -f "$onset_working_file" 2>/dev/null || true
  onset_raw=$(cat "$OUT_DIR/${side}-video/action-onset-seconds.txt" 2>/dev/null || true)
  if ! trim_plan=$(_latka87_selector_trim_plan "$raw_duration" "$RECORD_DURATION" \
      "$onset_raw" "$SELECTOR_ONSET_LEAD_SECONDS" "$ACTION") || [ -z "$trim_plan" ]; then
    echo -e "${RED}UNMEASURABLE: selector ${side} working window cannot be planned (lead ${SELECTOR_ONSET_LEAD_SECONDS})${NC}"
    return 2
  fi
  IFS=$'\t' read -r trim_start trim_reason onset_working <<< "$trim_plan"
  if [ -n "$onset_working" ]; then
    printf '%s\n' "$onset_working" > "$onset_working_file"
  fi
  echo "  Selector ${side} working window: start ${trim_start}s of ${raw_duration}s (${trim_reason})" >&2
  # Keep the browser recording's native frame rate while trimming. The final
  # extraction below is the single place that resamples to $FPS; doing it here
  # as well inflated a 10fps selector recording to 60fps and encoded the same
  # duplicate frames twice.
  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - ffmpeg must not read the caller's stdin.
  # Modified by IMSsensory (fork): latka 88 (IMSsensory) - the working clip is lossless VP9
  # with one keyframe. The old `libvpx -b:v 1000k` encode had libvpx's default
  # 128-frame keyframe interval: a VP8 keyframe at 4.267-4.300 s in 6 of 6 es39
  # clips, rows 257/259 at 60 fps, where the whole ROI jumped by a mean 8.8-22.0
  # of 255 on both sides, and the lossy re-encode kept firing change points after
  # the hover settled (.button--primary strict arc ref 188 / impl 104 offline).
  # Lossless decodes pixel-identical to raw.webm (max difference 0, 6 of 6 clips),
  # arc 28 / 32 as on raw.webm itself; 0.6-0.8 s and 1.8-2.9 MB per 5 s clip.
  # -g 9999 is 333 s at 30 fps, above any RECORD_DURATION: one keyframe per window.
  if ! ffmpeg -nostdin -y -ss "$trim_start" -i "$raw" -t "$RECORD_DURATION" \
      -an -c:v libvpx-vp9 -lossless 1 -deadline realtime -cpu-used 8 -row-mt 1 -g 9999 \
      "$working" 2> "$fflog"; then
    echo -e "${RED}UNMEASURABLE: selector ${side} working WebM trim failed${NC}"
    echo "  ffmpeg stderr (tail):"
    tail -5 "$fflog" | sed 's/^/    /'
    return 2
  fi
  working_duration=$(_recorded_duration "$working")
  if ! awk -v value="$working_duration" -v record="$RECORD_DURATION" '
    BEGIN { exit !(value + 0 > 0 && value <= record + 0.25) }
  '; then
    echo -e "${RED}UNMEASURABLE: selector ${side} working WebM duration is outside the bounded tail (${working_duration}s)${NC}"
    return 2
  fi
  # Modified by IMSsensory (fork): latka 87 (IMSsensory) - receipt records why trim_start was chosen.
  python3 - "$receipt" "$raw" "$working" "$raw_duration" "$trim_start" "$working_duration" "$RECORD_DURATION" "$FPS" \
    "$trim_reason" "$onset_raw" "$onset_working" "$SELECTOR_ONSET_LEAD_SECONDS"     "$OUT_DIR/${side}-video/record-gop.json" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

# Modified by IMSsensory (fork): latka 87 (IMSsensory) - trim reason and onset fields.
(receipt, raw, working, raw_duration, trim_start, working_duration, record_duration, fps,
 trim_reason, onset_raw, onset_working, onset_lead) = sys.argv[1:13]
# Modified by IMSsensory (fork): latka 89 (IMSsensory) - recorder GOP wrapper state.
record_gop_path = Path(sys.argv[13]) if len(sys.argv) > 13 else None

def opt_float(value: str):
    try:
        return float(value) if value.strip() else None
    except ValueError:
        return None

def md5(path: str) -> str:
    return hashlib.md5(Path(path).read_bytes()).hexdigest()

payload = {
    "schemaVersion": 1,
    "mode": "selector-tail-working-video",
    "rawWebm": raw,
    "workingWebm": working,
    "rawMd5": md5(raw),
    "workingMd5": md5(working),
    "rawDurationSeconds": float(raw_duration),
    "trimStartSeconds": float(trim_start),
    # Modified by IMSsensory (fork): latka 87 (IMSsensory) - why this trim_start.
    "trimStartReason": trim_reason,
    "actionOnsetRawSeconds": opt_float(onset_raw),
    "actionOnsetWorkingSeconds": opt_float(onset_working),
    "onsetLeadSeconds": opt_float(onset_lead),
    "workingDurationSeconds": float(working_duration),
    "recordDurationSeconds": float(record_duration),
    "extractedFps": int(float(fps)),
}
# Modified by IMSsensory (fork): latka 89 (IMSsensory) - gopWrapper used/unused/disabled
# and raw.webm keyframes, copied from <side>-video/record-gop.json when recorded.
record_gop = None
if record_gop_path is not None and record_gop_path.is_file():
    try:
        record_gop = json.loads(record_gop_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record_gop = None
payload["gopWrapper"] = record_gop.get("gopWrapper") if record_gop else None
payload["rawKeyframes"] = record_gop.get("rawKeyframes") if record_gop else None
payload["rawKeyframeTimes"] = record_gop.get("rawKeyframeTimes") if record_gop else None
Path(receipt).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
PY
  printf '%s\n' "$working"
}

build_target_roi_delta_frames() {
  local source_dir="$1"
  local delta_dir="$2"
  local blur="${3:-0}"
  [ "$#" -ge 4 ] || return 1
  local baseline_index="$4"
  local base frame out
  mkdir -p "$delta_dir"
  rm -f "$delta_dir"/f-*.png 2>/dev/null || true
  if [[ ! "$baseline_index" =~ ^[0-9]+$ ]] || [ "$baseline_index" -lt 1 ]; then
    return 1
  fi
  base=$(printf "%s/f-%06d.png" "$source_dir" "$baseline_index")
  [ -f "$base" ] || return 1
  for frame in "$source_dir"/f-*.png; do
    [ -f "$frame" ] || continue
    out="$delta_dir/$(basename "$frame")"
    if awk -v value="$blur" 'BEGIN { exit !(value + 0 > 0) }'; then
      if ! magick "$base" "$frame" \
          -compose difference -composite \
          -blur "0x${blur}" "$out"; then
        return 1
      fi
    elif ! magick "$base" "$frame" -compose difference -composite "$out"; then
      return 1
    fi
  done
  [ "$(find "$delta_dir" -maxdepth 1 -type f -name 'f-*.png' | wc -l | tr -d ' ')" -gt 0 ]
}

# Modified by IMSsensory (fork): latka 88 (IMSsensory) - per-side hover motion on the
# target-local delta frames, for the quiet-hover rule below. Per row: mean over
# the ROI (padding removed) of the max channel, the amplitude latka 58 measures.
# pre = median of the rows before the onset; step = |median(second half of the
# rows from the onset) - pre|; band / excursion = max |FILTER_ROWS median - pre|
# before / from the onset. A side is quiet when step < floor and excursion <
# band + floor (a hover that animates and returns to rest is not quiet).
# Measured on 12 distinct hover runs at 1440x900 (es27, es39, es41): 8 runs with
# real hover motion read step 9.29-98.80 of 255 per side; the 4 runs of the two
# targets whose hover changes no computed style (.footer__menu a, .menu-primary
# ul>li, es39 and es41) read step 0.45-1.57 and excursion - band <= 0.00.
# Output: '<ref step> <impl step> <1 when both sides are quiet, else 0>'.
_latka88_hover_quiet() {
  python3 - "$@" <<'PY'
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

(ref_dir, ref_start, impl_dir, impl_start, padding, floor, rows, out_json) = sys.argv[1:]
padding = int(padding)
floor = float(floor)
rows = int(rows)
if floor <= 0 or rows < 1 or rows % 2 == 0:
    raise SystemExit(1)


def amplitude(directory):
    values = []
    for index, path in enumerate(sorted(Path(directory).glob("f-*.png")), start=1):
        if path.name != "f-%06d.png" % index:
            raise SystemExit(1)
        pixels = np.asarray(Image.open(path).convert("RGB"), dtype=np.float64)
        if padding > 0 and pixels.shape[0] > 2 * padding and pixels.shape[1] > 2 * padding:
            pixels = pixels[padding:-padding, padding:-padding]
        values.append(float(pixels.max(axis=2).mean()))
    return np.asarray(values, dtype=np.float64)


def side(directory, start):
    series = amplitude(directory)
    start = int(start)
    if start < 2 or len(series) - (start - 1) < 2:
        raise SystemExit(1)
    half = rows // 2
    filtered = np.asarray(
        [float(np.median(series[max(0, i - half) : i + half + 1])) for i in range(len(series))]
    )
    pre = float(np.median(series[: start - 1]))
    post = series[start - 1 :]
    step = abs(float(np.median(post[len(post) // 2 :])) - pre)
    band = float(np.max(np.abs(filtered[: start - 1] - pre)))
    excursion = float(np.max(np.abs(filtered[start - 1 :] - pre)))
    quiet = step < floor and excursion < band + floor
    return {"step": step, "preLevel": pre, "preBand": band, "excursion": excursion,
            "onsetFrame": start, "rows": int(len(series)), "quiet": bool(quiet)}


ref = side(ref_dir, ref_start)
impl = side(impl_dir, impl_start)
both = ref["quiet"] and impl["quiet"]
Path(out_json).write_text(json.dumps({
    "schemaVersion": 1,
    "rule": "latka88-quiet-hover",
    "floor": floor,
    "filterRows": rows,
    "padding": padding,
    "ref": ref,
    "impl": impl,
    "bothQuiet": bool(both),
}, indent=2) + "\n", encoding="utf-8")
print("%.3f %.3f %d" % (ref["step"], impl["step"], 1 if both else 0))
PY
}

_extract_frames() {
  local video="$1" frames_dir="$2" side="$3"
  local fflog="$OUT_DIR/ffmpeg-extract-${side}.log"
  local filter="fps=$FPS"
  if [ "$side" = "ref" ] && [ -n "$TARGET_ROI_REF_FILTER" ]; then
    filter="$filter,$TARGET_ROI_REF_FILTER"
  elif [ "$side" = "impl" ] && [ -n "$TARGET_ROI_IMPL_FILTER" ]; then
    filter="$filter,$TARGET_ROI_IMPL_FILTER"
  fi
  # Modified by IMSsensory (fork): latka 83 (IMSsensory) - ffmpeg must not read the caller's stdin.
  if ! ffmpeg -nostdin -y -i "$video" -vf "$filter" "$frames_dir/f-%06d.png" 2> "$fflog"; then
    echo -e "${RED}ERROR: ffmpeg frame extraction FAILED for $side recording${NC}"
    echo "  ffmpeg stderr (tail):"
    tail -5 "$fflog" | sed 's/^/    /'
    echo "  Hard error — a failed extraction must never fall through to a verdict on stale frames."
    exit 2
  fi
  local count
  count=$(ls "$frames_dir/"*.png 2>/dev/null | wc -l | tr -d ' ')
  if [ "$count" -eq 0 ]; then
    echo -e "${RED}ERROR: ffmpeg produced 0 frames for $side recording${NC}"
    tail -5 "$fflog" | sed 's/^/    /'
    exit 2
  fi
  _video_md5 "$video" > "$frames_dir/.fingerprint"
}

build_target_roi_material_delta_frames() {
  local ref_delta_dir="$1"
  local impl_delta_dir="$2"
  local ref_out="$3"
  local impl_out="$4"
  local threshold="$5"
  local ref_offset="${6:-0}"
  local impl_offset="${7:-0}"
  local aligned_count="${8:-0}"
  local ref_frame impl_frame ref_base impl_base mask k

  mkdir -p "$ref_out" "$impl_out"
  rm -f "$ref_out"/f-*.png "$impl_out"/f-*.png "$ref_out"/.material-mask-*.png 2>/dev/null || true

  if [[ ! "$aligned_count" =~ ^[0-9]+$ ]] || [ "$aligned_count" -lt 1 ]; then
    return 1
  fi
  for k in $(seq 1 "$aligned_count"); do
    ref_base=$(printf "f-%06d.png" $((k + ref_offset)))
    impl_base=$(printf "f-%06d.png" $((k + impl_offset)))
    ref_frame="$ref_delta_dir/$ref_base"
    impl_frame="$impl_delta_dir/$impl_base"
    [ -f "$ref_frame" ] || continue
    [ -f "$impl_frame" ] || continue
    mask="$ref_out/.material-mask-$(printf '%06d' "$k").png"

    # Union mask: keep a pixel when either ALIGNED side has material target-local delta.
    # This removes shared/static low-amplitude WebM residue without hiding
    # reference-only motion; one-sided material pixels remain in the mask.
    if ! magick "$ref_frame" "$impl_frame" \
        -alpha off -compose Lighten -composite \
        -separate -evaluate-sequence max \
        -threshold "$threshold" "$mask"; then
      return 1
    fi
    if ! magick "$ref_frame" "$mask" -alpha off -compose Multiply -composite "$ref_out/$ref_base"; then
      return 1
    fi
    if ! magick "$impl_frame" "$mask" -alpha off -compose Multiply -composite "$impl_out/$impl_base"; then
      return 1
    fi
    rm -f "$mask"
  done

  [ "$(find "$ref_out" -maxdepth 1 -type f -name 'f-*.png' | wc -l | tr -d ' ')" -gt 0 ] \
    && [ "$(find "$impl_out" -maxdepth 1 -type f -name 'f-*.png' | wc -l | tr -d ' ')" -gt 0 ]
}

target_dimensions_close() {
  python3 -c '
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
ref = data["ref"]["target"]
impl = data["impl"]["target"]
delta = max(
    abs(float(ref["width"]) - float(impl["width"])),
    abs(float(ref["height"]) - float(impl["height"])),
)
print(1 if delta <= 1.0 else 0)
' "$OUT_DIR/target-roi.json" 2>/dev/null || echo 0
}

target_material_rescue_eligible() {
  local selector="$1"
  local threshold="$2"
  local actual_rows="$3"
  local raw_rows="$4"
  local material_rows="$5"
  local material_fail="$6"
  local ref_first="$7"
  local ref_last="$8"
  local impl_first="$9"
  local impl_last="${10}"

  if [[ ! "$actual_rows" =~ ^[0-9]+$ || ! "$raw_rows" =~ ^[0-9]+$ \
        || ! "$material_rows" =~ ^[0-9]+$ || ! "$material_fail" =~ ^[0-9]+$ \
        || ! "$ref_first" =~ ^[0-9]+$ || ! "$ref_last" =~ ^[0-9]+$ \
        || ! "$impl_first" =~ ^[0-9]+$ || ! "$impl_last" =~ ^[0-9]+$ ]]; then
    return 1
  fi
  if [ "$actual_rows" -lt 1 ] \
    || [ "$raw_rows" -ne "$actual_rows" ] \
    || [ "$material_rows" -ne "$actual_rows" ] \
    || [ "$material_fail" -ne 0 ]; then
    return 1
  fi
  if { [ "$ref_first" -eq 1 ] && [ "$ref_last" -eq 1 ]; } \
    || { [ "$impl_first" -eq 1 ] && [ "$impl_last" -eq 1 ]; }; then
    return 1
  fi
  if [ "$(target_dimensions_close)" -ne 1 ]; then
    return 1
  fi
  python3 - \
    "$selector" \
    "$threshold" \
    "$OUT_DIR/ref-video/hover-action.raw.json" \
    "$OUT_DIR/impl-video/hover-action.raw.json" <<'PY'
import json
import sys
from pathlib import Path
from typing import Any, Optional

selector, threshold_text, ref_path, impl_path = sys.argv[1:]
try:
    float(threshold_text)
except ValueError:
    raise SystemExit(1)


def unwrap(value: Any) -> Any:
    for _ in range(4):
        if isinstance(value, dict):
            data = value.get("data")
            if isinstance(data, dict) and "result" in data:
                value = data["result"]
                continue
            return value
        if not isinstance(value, str):
            return value
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return None
    return value


def load(path: str) -> dict[str, Any]:
    try:
        value = unwrap(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, ValueError):
        raise SystemExit(1)
    if not isinstance(value, dict):
        raise SystemExit(1)
    return value


def receipt_ok(receipt: dict[str, Any]) -> bool:
    if receipt.get("found") is not True:
        return False
    if receipt.get("hovered") is not True:
        return False
    if receipt.get("pointerReachable") is not True:
        return False
    if receipt.get("selector") != selector:
        return False
    match_index = receipt.get("matchIndex")
    if not isinstance(match_index, int) or isinstance(match_index, bool) or match_index < 0:
        return False
    proof = receipt.get("hoverProof")
    if not isinstance(proof, dict):
        return False
    if proof.get("done") is not True:
        return False
    if proof.get("pointerObserved") is not True:
        return False
    if proof.get("rafObserved") is not True:
        return False
    if proof.get("selector") != selector:
        return False
    if proof.get("matchIndex") != match_index:
        return False
    changed = proof.get("changedStyleKeys")
    if not isinstance(changed, list):
        return False
    if proof.get("done") is not True:
        return False
    if not isinstance(proof.get("maxActiveAnimationCount"), int) or isinstance(proof.get("maxActiveAnimationCount"), bool):
        return False
    if proof["maxActiveAnimationCount"] < 1:
        return False
    for key in ("firstPointerEvent", "firstCommitRaf", "firstHoverRaf"):
        if not isinstance(proof.get(key), (int, float)) or isinstance(proof.get(key), bool):
            return False
    if proof["firstCommitRaf"] < proof["firstPointerEvent"]:
        return False
    if proof["firstHoverRaf"] < proof["firstPointerEvent"]:
        return False
    return any(key in {"backgroundColor", "color", "borderTopColor", "borderRightColor", "borderBottomColor", "borderLeftColor"} for key in changed)


def duration_seconds(value: Any) -> float:
    if not isinstance(value, str):
        return 0.0
    raw = value.strip()
    try:
        if raw.endswith("ms"):
            return float(raw[:-2]) / 1000
        if raw.endswith("s"):
            return float(raw[:-1])
        return float(raw)
    except ValueError:
        return 0.0


def material_keys(receipt: dict[str, Any]) -> list[str]:
    proof = receipt["hoverProof"]
    return sorted(
        key
        for key in proof["changedStyleKeys"]
        if key in {"backgroundColor", "color", "borderTopColor", "borderRightColor", "borderBottomColor", "borderLeftColor"}
    )


def watched_endpoint(receipt: dict[str, Any], phase: str, keys: list[str]) -> Optional[dict[str, Any]]:
    proof = receipt["hoverProof"]
    payload = proof.get(phase)
    if not isinstance(payload, dict):
        return None
    watched = payload.get("watchedStyle")
    if not isinstance(watched, dict):
        return None
    return {key: watched.get(key) for key in keys}


def transition_contract(receipt: dict[str, Any]) -> Optional[dict[str, Any]]:
    transition = receipt.get("transition")
    if not isinstance(transition, dict):
        return None
    contract = {
        "property": transition.get("property"),
        "duration": transition.get("duration"),
        "delay": transition.get("delay"),
        "timingFunction": transition.get("timingFunction"),
    }
    if not all(isinstance(value, str) for value in contract.values()):
        return None
    return contract


def split_css_list(value: str) -> list[str]:
    return [part.strip().lower() for part in value.split(",") if part.strip()]


def repeated_item(values: list[str], index: int) -> str:
    if not values:
        return ""
    return values[index % len(values)]


def transitioned_names_for_key(key: str) -> set[str]:
    mapping = {
        "backgroundColor": {"background-color", "background"},
        "color": {"color"},
        "borderTopColor": {"border-top-color", "border-color"},
        "borderRightColor": {"border-right-color", "border-color"},
        "borderBottomColor": {"border-bottom-color", "border-color"},
        "borderLeftColor": {"border-left-color", "border-color"},
    }
    return mapping.get(key, set())


def material_key_has_positive_transition(receipt: dict[str, Any], key: str) -> bool:
    contract = transition_contract(receipt)
    if contract is None:
        return False
    properties = split_css_list(contract["property"])
    durations = split_css_list(contract["duration"])
    if not properties or not durations:
        return False
    targets = transitioned_names_for_key(key)
    for index, prop in enumerate(properties):
        duration = repeated_item(durations, index)
        if duration_seconds(duration) <= 0:
            continue
        if prop == "all" or prop in targets:
            return True
    return False


ref = load(ref_path)
impl = load(impl_path)
if not receipt_ok(ref) or not receipt_ok(impl):
    raise SystemExit(1)
if ref.get("matchIndex") != impl.get("matchIndex"):
    raise SystemExit(1)
if ref.get("matchCount") != impl.get("matchCount"):
    raise SystemExit(1)
ref_keys = material_keys(ref)
impl_keys = material_keys(impl)
if not ref_keys or ref_keys != impl_keys:
    raise SystemExit(1)
ref_endpoints: dict[str, dict[str, Any]] = {}
for phase in ("initial", "final"):
    ref_endpoint = watched_endpoint(ref, phase, ref_keys)
    impl_endpoint = watched_endpoint(impl, phase, ref_keys)
    if ref_endpoint is None or impl_endpoint is None or ref_endpoint != impl_endpoint:
        raise SystemExit(1)
    ref_endpoints[phase] = ref_endpoint
if ref_endpoints["initial"] == ref_endpoints["final"]:
    raise SystemExit(1)
if transition_contract(ref) != transition_contract(impl):
    raise SystemExit(1)
if not any(
    material_key_has_positive_transition(ref, key)
    and material_key_has_positive_transition(impl, key)
    for key in ref_keys
):
    raise SystemExit(1)
PY
}

# Modified by IMSsensory (fork): latka 92 (IMSsensory) - single-frame step exception
# for the author's arc rule (lib/frame-align.sh arc_timing_verdict: "one side has
# no detected motion (missing transition)"; latka 65 keeps such a side out of the
# noise-level arc). es45 `.utility-nav .hs-menu-wrapper.hs-menu-flow-horizontal>ul
# li a`: text-decoration-line none -> underline lands in ONE recorded frame on
# both sides; ref also fired a second change point when VP8 re-quantized the
# settled frame (f-073: 127 px, max 18 of 255), impl's did not cross 89 px
# (f-081: 63 px). Strict arcs 2 / 0 -> FAIL, while 3 of 3 re-runs passed.
# Decision (Codex consultation arc0, C): only when exactly one side has strict
# arc 0 from exactly ONE change point, both settled steps clear 2.0 of 255 with
# ratio >= 0.90, both first change points are a one-frame jump (within 0.20 of
# the step from the pre-onset level before and from the settled level at it)
# and both 5-row medians stay within 0.20 of the step around the settled level
# from there on, the arc verdict runs as 0/0 (the author's no-verdict branch).
# Nothing else changes; a ramp, a missing hover (0 points or step < 2) or a
# late change over 0.20 of the step keeps the strict verdict.
SINGLE_FRAME_STEP_HELPER="$VMC_SCRIPT_DIR/lib/single_frame_step.py"

# _latka92_point_count <frames-dir> <search-start>: the number of change points
# the author's analyze_timing reports, counted by analyze_timing itself on a
# symlink copy (the frames dir keeps its .first-change / .last-change).
_latka92_point_count() {
  local dir="$1" start="$2" tmp out
  tmp=$(mktemp -d) || return 1
  if ! ln -s "$dir"/f-*.png "$tmp"/ 2>/dev/null; then
    rm -rf "$tmp"
    return 1
  fi
  if ! out=$(FRAME_CHANGE_CLUSTER_GAP_FRAMES="$VIDEO_COMPARE_TARGET_TIMING_CLUSTER_GAP_FRAMES" \
      analyze_timing "$tmp" "latka92" "$start"); then
    rm -rf "$tmp"
    return 1
  fi
  rm -rf "$tmp"
  sed -n 's/^  latka92: \([0-9][0-9]*\) change points detected.*/\1/p' <<< "$out"
}

# _latka92_single_frame_step: exit 0 when the exception holds (the caller then
# passes arc 0/0 to arc_timing_verdict). Reads REF_FC/REF_LC/IMPL_FC/IMPL_LC,
# the timing and delta frame dirs and the timing search starts.
_latka92_single_frame_step() {
  local ref_arc=$((REF_LC - REF_FC)) impl_arc=$((IMPL_LC - IMPL_FC))
  local zero_dir zero_start zero_fc points
  [ -n "$TARGET_ROI_SELECTOR" ] || return 1
  [[ "$ACTION" != "splash" ]] || return 1
  if [ "$ref_arc" -eq 0 ] && [ "$impl_arc" -gt 0 ]; then
    zero_dir="$TIMING_REF_FRAMES"; zero_start="$REF_TIMING_SEARCH_START"; zero_fc="$REF_FC"
  elif [ "$impl_arc" -eq 0 ] && [ "$ref_arc" -gt 0 ]; then
    zero_dir="$TIMING_IMPL_FRAMES"; zero_start="$IMPL_TIMING_SEARCH_START"; zero_fc="$IMPL_FC"
  else
    return 1
  fi
  points="0"
  if [ "$zero_fc" -gt 1 ]; then
    points=$(_latka92_point_count "$zero_dir" "$zero_start") || points=""
    [ -n "$points" ] || points="uncounted"
  fi
  python3 "$SINGLE_FRAME_STEP_HELPER" \
    "$COMPARE_REF_FRAMES" "$REF_TIMING_SEARCH_START" "$REF_FC" "$REF_LC" \
    "$COMPARE_IMPL_FRAMES" "$IMPL_TIMING_SEARCH_START" "$IMPL_FC" "$IMPL_LC" \
    "$points" "$TARGET_ROI_PADDING" \
    "$VIDEO_COMPARE_TARGET_SINGLE_STEP_MIN_STEP" "$VIDEO_COMPARE_TARGET_SINGLE_STEP_RATIO" \
    "$VIDEO_COMPARE_TARGET_SINGLE_STEP_BAND" "$VIDEO_COMPARE_TARGET_SINGLE_STEP_FILTER_ROWS" \
    "$OUT_DIR/target-single-frame-step.json"
}

# fork patch 58 (IMSsensory): settling-time arc verdict for a selector hover
# whose strict change-point arc is decided by post-settle WebM residue.
# Args: ref_dir ref_first ref_last impl_dir impl_first impl_last max_delta
#       padding [out_json]. Frames are target-local delta frames (f-%06d.png,
# contiguous from 1). Per side: pre-action level = median amplitude before the
# first change, settled level = median over the later half of the post-onset
# window (at least VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_FRAMES rows), step =
# |settled - pre|. Settling frame = first frame in [first, last] after which
# every frame up to the strict last change stays within BAND * step of the
# settled level; any larger excursion keeps the strict last change. Exit 0 only
# when both steps clear MIN_STEP, their ratio clears the patch-55 energy floor
# and the settling arcs differ by at most floor(max_delta * (1 - BAND)). Never
# a pass on its own: the caller keeps the arc FAIL until fork patch 55 passes.
# Modified by IMSsensory (fork): latka 60 - the settling frame is measured on
# the amplitude after a centered FILTER_ROWS median (single-source-frame codec
# excursions removed), with BAND 0.20, and the arc delta must stay within
# floor(max_delta * (1 - band)) at BAND - SPREAD, BAND and BAND + SPREAD alike.
# latka 58's raw 10% settling is still measured and written as raw* fields of
# target-noise-arc.json (schemaVersion 2), for comparison only.
# Modified by IMSsensory (fork): latka 65 - a side whose strict arc is 0 (one
# change point, first == last) declines before any measurement, as the author's
# arc_timing_verdict hard-fails a side with no detected motion arc. The settling
# frame never passes the strict last change, so such a side read noise arc 0
# and could read provisional against a short real ref arc.
# Modified by IMSsensory (fork): latka 71 - the verdict now rests on the FIRST
# PASSAGE of the filtered amplitude through 1 - band of the hover step
# (0.83 / 0.80 / 0.77) plus a late-change guard, not on the backward settling
# scan. Measured on four recordings of the same page (es17, es18, es22, es23
# `.utility a`; es23 replayed the es18 ref video, so 3 ref and 4 impl
# samples): the backward scan reads every post-ramp wobble as late settling,
# so es22 declined (ref regressed to 0.35 of step for 12 rows right after
# reaching 0.84 at f-059; impl crept to 0.19 at f-103..114), while the first
# passage through 0.80 gave ref - impl deltas -2 / 2 / 0 / 8 frames. A
# filtered deviation above LATE_GUARD of the step (0.25) from passage +
# max_delta up to the strict last change is a late change: the side's arc then
# ends after it, so a real 40% repaint (reads 0.33..0.42 of step) still keeps
# the arc long. A change that ends within max_delta of the passage moves the
# arc by less than the author's own arc tolerance and is left to the passage.
# The latka 60 settling fields stay in target-noise-arc.json (schemaVersion 3)
# with their meaning; bandSweepStatus is what latka 60 alone would decide.
# Modified by IMSsensory (fork): latka 76 - limits of the latka 71 rule.
# Power: the finish tolerance is absolute, floor(max_delta * (1 - band)) =
# 14/14/13 frames (the author's arc_timing_verdict allows 18), so a 2x ramp
# declines only when the doubling adds more than that: synthetic 10fps ramps
# 6 -> 12 and 12 -> 24 stay provisional (deltas 0 and 12), 18 -> 36 and longer
# decline. Phase cliff: a guard hit puts the finish at passage + max_delta + 1
# or later, so one excursion above LATE_GUARD that crosses the window start
# flips the verdict. es22 ref's 0.35 regression ends 3 rows before the window
# and declines when moved one 10fps sample later. A continuous overhang
# penalty would also pass the 40% repaint at f-080..091 (same peak and
# duration), so the cliff is kept; the decline is fail-closed.
# Modified by IMSsensory (fork): latka 79 - the es22 +6 decline is a cost
# accepted, not a requirement. Two rules that read it provisional were
# measured and rejected: window at passage + 24 (constant tuned toward one
# recording) and a pre-window excursion counted only with >= 6 rows inside
# the window. The latter passes a 40% es18 impl repaint f-070..081
# (deltas 4/2/10) that this rule declines (19/21/21), and it only moves the
# cliff by 5 rows. Measured cliff here: es22 ref held at its dip level to
# f-076 is provisional, to f-077 declined.
# Modified by IMSsensory (fork): latka 81 - the verdict rests on the
# MID-RAMP PASSAGE instead of the first passage through 0.80. Measured on six
# recordings of the same `.utility a` pair with an unchanged impl (es17, es18,
# es22, es23, es26, es27; es23 ref = es18 ref and es26 impl = es18 impl bit for
# bit, so 5 independent ref and 5 impl series): the 0.80 passage sits on the
# 10fps plateau edge of the settling tail. Latka 71 read es27 declined (finish
# deltas 26/14/14): es27 ref plateaus at 0.74 of step f-051..060, dips to 0.65
# f-061..068, reaches 0.82 only at f-075 and 0.92 at f-087, while its ramp
# matched impl (ref - impl +1.3 frames at 0.65). Per side: the 5-row median
# progress is smoothed by a centered MID_BOX_ROWS mean (the staircase becomes a
# ramp), the arc starts at the interpolated passage through ONSET_LEVEL,
# capped at the strict first change (es23 impl: first change f-047, amplitude
# rose at f-039), and ends at the interpolated passage through MID_LEVEL -/+
# MID_SPREAD (0.60/0.65/0.70) or at the late-change end. Mid tolerance is
# floor(max_delta / 2) = 9 frames: real deltas measured within 3.2 frames at
# every level, a doubled 18-frame ramp reads 11.2..12.8, es18 impl at half
# tempo 11.3..11.8; a doubled 12-frame ramp (8.0) stays provisional as in
# latka 76. The latka 71 finish (first passage 0.83/0.80/0.77 plus the late
# guard, unchanged) stays as a settle cap with tolerance 2 * max_delta = 36:
# it alone declines a ref held 0.19 of step below its settled level for 40
# rows (42 frames at 0.83), which the mid passage does not see; es27 reads 26
# there. The late window, its 0.80 anchor and its phase cliff are unchanged,
# so the es22 +6 decline (latka 79 pinned cost) stays.
# Modified by IMSsensory (fork): latka 84 - the settle cap is now
# floor(5 * max_delta / 3) = 30 instead of 2 * max_delta = 36. Measured on
# seven recordings of the same pair (es17, es18, es22, es23, es26, es27,
# es29; es29 replayed es26's ref and es27's impl bit for bit, with its own
# change points): worst settle delta 26 (es27 at 0.83), every other 10 or
# less, so 30 keeps the latka 81 verdict margin >= 4 on all seven. The es18
# ref held 0.19 of step below its settled level from f-061 passed cap 36 up
# to 34 rows (36/2/10); at 30 it declines from 29 rows (30 rows: 32/2/10).
# The hole is smaller, not closed: the same hold placed at passage + 2 on
# each of the 14 real sides stays provisional up to 14..54 rows (cap 36:
# 20..60 and more). es27's 26 sits on a 10fps plateau edge; one more sample
# there (32) would decline. Measured and rejected (Codex runda 11): a mild
# late dip rule that ignores a run starting at passage + 9 .. window start
# with peak <= 0.37 of step. It reads the es22 +6 cost provisional and
# declines every test negative, but it separates only the es22 dip (peak
# 0.350) from the es18 40% repaint (0.404); a 35% repaint at passage + 10
# reads 0.354..0.411 across the seven impl sides, and the rule passes 30%
# repaints there on 8 of 14 sides and 35% on 2 of 14, all above LATE_GUARD,
# which this rule declines (42 of 42). The latka 79 cost stays.
target_noise_arc_verdict() {
  local ref_dir="$1" ref_first="$2" ref_last="$3"
  local impl_dir="$4" impl_first="$5" impl_last="$6"
  local max_delta="${7:-18}" padding="${8:-0}" out_json="${9:-}"
  # Modified by IMSsensory (fork): latka 60 - three more constants: band
  # spread, median filter rows and the raw (latka 58) comparison band.
  # Modified by IMSsensory (fork): latka 71 - plus the late-change guard.
  python3 - "$ref_dir" "$ref_first" "$ref_last" \
    "$impl_dir" "$impl_first" "$impl_last" \
    "$max_delta" "$padding" "$out_json" \
    "$VIDEO_COMPARE_TARGET_NOISE_ARC_BAND" \
    "$VIDEO_COMPARE_TARGET_NOISE_ARC_MIN_STEP" \
    "$VIDEO_COMPARE_TARGET_MEAN_DELTA_ENERGY_RATIO" \
    "$VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_FRAMES" \
    "$VIDEO_COMPARE_TARGET_NOISE_ARC_BAND_SPREAD" \
    "$VIDEO_COMPARE_TARGET_NOISE_ARC_FILTER_ROWS" \
    "$VIDEO_COMPARE_TARGET_NOISE_ARC_RAW_BAND" \
    "$VIDEO_COMPARE_TARGET_NOISE_ARC_LATE_GUARD" \
    "$VIDEO_COMPARE_TARGET_NOISE_ARC_MID_LEVEL" \
    "$VIDEO_COMPARE_TARGET_NOISE_ARC_MID_SPREAD" \
    "$VIDEO_COMPARE_TARGET_NOISE_ARC_MID_BOX_ROWS" \
    "$VIDEO_COMPARE_TARGET_NOISE_ARC_ONSET_LEVEL" <<'PY'
import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image

(
    ref_dir,
    ref_first,
    ref_last,
    impl_dir,
    impl_first,
    impl_last,
    max_delta_text,
    padding_text,
    out_json,
    band_text,
    min_step_text,
    ratio_text,
    min_tail_text,
    band_spread_text,
    filter_rows_text,
    raw_band_text,
    late_guard_text,
    mid_level_text,
    mid_spread_text,
    mid_box_rows_text,
    onset_level_text,
) = sys.argv[1:]


def decline(reason):
    print("  noise-level arc: declined (" + reason + ")")
    raise SystemExit(1)


try:
    band_fraction = float(band_text)
    min_step = float(min_step_text)
    ratio_floor = float(ratio_text)
    min_tail = int(min_tail_text)
    max_delta = int(max_delta_text)
    padding = int(padding_text)
    # Modified by IMSsensory (fork): latka 60 - spread, filter width, raw band.
    band_spread = float(band_spread_text)
    filter_rows = int(filter_rows_text)
    raw_band = float(raw_band_text)
    # Modified by IMSsensory (fork): latka 71 - late-change guard, of step.
    late_guard = float(late_guard_text)
    # Modified by IMSsensory (fork): latka 81 - mid-ramp passage constants.
    mid_level = float(mid_level_text)
    mid_spread = float(mid_spread_text)
    mid_box_rows = int(mid_box_rows_text)
    onset_level = float(onset_level_text)
    sides = (
        ("ref", Path(ref_dir), int(ref_first), int(ref_last)),
        ("impl", Path(impl_dir), int(impl_first), int(impl_last)),
    )
except ValueError:
    decline("non-numeric input")
if not (0.0 < band_fraction < 0.5) or min_step <= 0 or min_tail < 1 or max_delta < 0:
    decline("invalid constants")
# Modified by IMSsensory (fork): latka 60 - the swept bands must stay inside
# (0, 0.5) and the median window must be odd so it stays centered.
if (
    not (0.0 <= band_spread < band_fraction)
    or band_fraction + band_spread >= 0.5
    or filter_rows < 1
    or filter_rows % 2 == 0
    or not (0.0 < raw_band < 0.5)
):
    decline("invalid constants")
# Modified by IMSsensory (fork): latka 71 - the guard must sit above the widest
# swept band, or it would call a settled side's in-band residue a late change.
if not (band_fraction + band_spread < late_guard < 1.0):
    decline("invalid constants")
bands = (band_fraction - band_spread, band_fraction, band_fraction + band_spread)
# Modified by IMSsensory (fork): latka 81 - the mid band sits above the onset
# level and below the lowest settle-cap passage level; the box is odd so it
# stays centered.
if (
    mid_spread < 0.0
    or not (0.0 < onset_level < mid_level - mid_spread)
    or not (mid_level + mid_spread < 1.0 - band_fraction - band_spread)
    or mid_box_rows < 1
    or mid_box_rows % 2 == 0
):
    decline("invalid constants")
mid_levels = (mid_level - mid_spread, mid_level, mid_level + mid_spread)


def amplitude_series(directory):
    frames = sorted(directory.glob("f-*.png"))
    values = []
    for index, path in enumerate(frames, start=1):
        if path.name != "f-%06d.png" % index:
            decline("non-contiguous delta frames in " + directory.name)
        pixels = np.asarray(Image.open(path).convert("RGB"), dtype=np.float64)
        if padding > 0 and pixels.shape[0] > 2 * padding and pixels.shape[1] > 2 * padding:
            pixels = pixels[padding:-padding, padding:-padding]
        values.append(float(pixels.max(axis=2).mean()))
    return np.asarray(values, dtype=np.float64)


# Modified by IMSsensory (fork): latka 60 - centered running median. One raw
# 30fps source frame spans 2 extracted rows, so a 5-row window drops a
# one-source-frame codec dip or keyframe spike and keeps anything longer.
def median_filtered(series, rows):
    half = rows // 2
    return np.asarray(
        [float(np.median(series[max(0, i - half) : i + half + 1])) for i in range(len(series))],
        dtype=np.float64,
    )


# Modified by IMSsensory (fork): latka 60 - the latka 58 backward scan, on a
# deviation series already expressed as a fraction of the hover step.
def settling_frame(deviation, first, last, band):
    settle = last
    for frame in range(last, first - 1, -1):
        if deviation[frame - 1] <= band:
            settle = frame
        else:
            break
    return settle


# Modified by IMSsensory (fork): latka 71 - forward scan: the first frame in
# [first, last] at which the filtered progress (0 = pre level, 1 = settled
# level) reaches the level; the strict last change when it never does. Later
# wobbles cannot move it; the late-change guard below covers real repaints.
def passage_frame(progress, first, last, level):
    for frame in range(first, last + 1):
        if progress[frame - 1] >= level:
            return frame
    return last


# Modified by IMSsensory (fork): latka 81 - centered running mean (edges
# truncated) and an interpolated forward passage. The amplitude is a 10fps
# staircase expanded to 60fps rows; the mean over one sample turns each step
# into a short ramp, so the passage moves with the level instead of jumping a
# whole sample at a plateau edge.
def box_mean(series, rows):
    half = rows // 2
    return np.asarray(
        [float(np.mean(series[max(0, i - half) : i + half + 1])) for i in range(len(series))],
        dtype=np.float64,
    )


def interpolated_passage(progress, first, last, level):
    for frame in range(first, last + 1):
        value = progress[frame - 1]
        if value >= level:
            if frame == first:
                return float(frame)
            previous = progress[frame - 2]
            return frame - 1 + (level - previous) / (value - previous)
    return float(last)


measured = []
for name, directory, first, last in sides:
    series = amplitude_series(directory)
    total = len(series)
    if first <= 1 and last <= 1:
        decline(name + " has no detected motion")
    if first < 2 or last < first or last > total:
        decline(name + " change points outside the delta frames")
    # Modified by IMSsensory (fork): latka 65 - one change point is the author's
    # missing-transition case (arc 0 against a real arc); never re-verdict it.
    if last == first:
        decline(name + " strict arc is 0 (one change point; missing transition)")
    tail_start = first + (total - first) // 2
    tail = series[tail_start - 1 :]
    if len(tail) < min_tail:
        decline(name + " settled window shorter than %d rows" % min_tail)
    pre_level = float(np.median(series[: first - 1]))
    settled_level = float(np.median(tail))
    step = abs(settled_level - pre_level)
    if step < min_step:
        decline(name + " hover step %.3f below %.1f of 255" % (step, min_step))
    # Modified by IMSsensory (fork): latka 60 - settle on the filtered
    # deviation at three bands; keep latka 58's raw 10% settle for comparison.
    # Modified by IMSsensory (fork): latka 71 - the filtered series is kept
    # for the first-passage progress below; the deviation is unchanged.
    filtered = median_filtered(series, filter_rows)
    deviation = np.abs(filtered - settled_level) / step
    raw_deviation = np.abs(series - settled_level) / step
    settle_low, settle, settle_high = (
        settling_frame(deviation, first, last, band) for band in bands
    )
    raw_settle = settling_frame(raw_deviation, first, last, raw_band)
    residue = float(np.max(deviation[settle - 1 : last]))
    raw_residue = float(np.max(raw_deviation[raw_settle - 1 : last]))
    # Modified by IMSsensory (fork): latka 71 - first passage through
    # 1 - band at the three swept bands, then the late-change guard over
    # [nominal passage + max_delta, strict last change]. A filtered deviation
    # above late_guard there ends the side's arc after the last such frame.
    progress = (filtered - pre_level) / (settled_level - pre_level)
    passage_low, passage, passage_high = (
        passage_frame(progress, first, last, 1.0 - band) for band in bands
    )
    late_start = passage + max_delta
    late_window = deviation[late_start - 1 : last] if late_start <= last else deviation[:0]
    late_peak = float(np.max(late_window)) if len(late_window) else 0.0
    late_frames = [late_start + index for index in np.flatnonzero(late_window > late_guard)]
    late_end = min(last, int(late_frames[-1]) + 1) if late_frames else 0
    finish_low, finish, finish_high = (
        max(frame, late_end) for frame in (passage_low, passage, passage_high)
    )
    # Modified by IMSsensory (fork): latka 81 - mid-ramp passage. The arc starts
    # at the interpolated onset (never after the strict first change) and ends
    # at the mid-band passage, or at the late-change end when the guard fired.
    smooth = box_mean(progress, mid_box_rows)
    onset = min(float(first), interpolated_passage(smooth, 2, last, onset_level))
    mid_start = max(2, int(math.floor(onset)))
    mid_low, mid_nominal, mid_high = (
        interpolated_passage(smooth, mid_start, last, level) for level in mid_levels
    )
    mid_finish_low, mid_finish, mid_finish_high = (
        max(frame, float(late_end)) for frame in (mid_low, mid_nominal, mid_high)
    )
    measured.append(
        {
            "side": name,
            "firstChange": first,
            "strictLastChange": last,
            "settleFrame": settle,
            "strictArc": last - first,
            "noiseArc": settle - first,
            "preLevel": round(pre_level, 4),
            "settledLevel": round(settled_level, 4),
            "step": round(step, 4),
            "trimmedResidueOfStep": round(residue, 4),
            "settleFrameBandLow": settle_low,
            "settleFrameBandHigh": settle_high,
            "noiseArcBandLow": settle_low - first,
            "noiseArcBandHigh": settle_high - first,
            "rawSettleFrame": raw_settle,
            "rawNoiseArc": raw_settle - first,
            "rawTrimmedResidueOfStep": round(raw_residue, 4),
            # Modified by IMSsensory (fork): latka 71 - first passage, late
            # guard and the resulting finish frames (these decide).
            "passageFrame": passage,
            "passageFrameBandLow": passage_low,
            "passageFrameBandHigh": passage_high,
            "lateWindowStart": late_start,
            "lateWindowPeakOfStep": round(late_peak, 4),
            "lateChangeEnd": late_end if late_frames else None,
            "finishFrame": finish,
            "finishArc": finish - first,
            "finishArcBandLow": finish_low - first,
            "finishArcBandHigh": finish_high - first,
            # Modified by IMSsensory (fork): latka 81 - mid-ramp passage (decides).
            "onsetFrame": round(onset, 2),
            "midPassageFrame": round(mid_nominal, 2),
            "midPassageFrameLevelLow": round(mid_low, 2),
            "midPassageFrameLevelHigh": round(mid_high, 2),
            "midArc": round(mid_finish - onset, 2),
            "midArcLevelLow": round(mid_finish_low - onset, 2),
            "midArcLevelHigh": round(mid_finish_high - onset, 2),
        }
    )

ref, impl = measured
ratio = min(ref["step"], impl["step"]) / max(ref["step"], impl["step"])
# Modified by IMSsensory (fork): latka 60 - one tolerance per swept band, each
# with latka 58's floor(max_delta * (1 - band)) shortening of a linear ramp.
tolerances = [int(math.floor(max_delta * (1.0 - band))) for band in bands]
deltas = [
    abs(ref[key] - impl[key]) for key in ("noiseArcBandLow", "noiseArc", "noiseArcBandHigh")
]
tolerance = tolerances[1]
delta = deltas[1]
worst_margin = min(limit - value for limit, value in zip(tolerances, deltas))
raw_tolerance = int(math.floor(max_delta * (1.0 - raw_band)))
raw_delta = abs(ref["rawNoiseArc"] - impl["rawNoiseArc"])
# Modified by IMSsensory (fork): latka 71 - the latka 60 settling sweep is kept
# as bandSweepStatus; the verdict is the finish (first passage + late guard)
# delta, held at every swept band with the same floor(max_delta * (1 - band)).
band_sweep_accepted = ratio >= ratio_floor and worst_margin >= 0
finish_deltas = [
    abs(ref[key] - impl[key]) for key in ("finishArcBandLow", "finishArc", "finishArcBandHigh")
]
finish_delta = finish_deltas[1]
finish_worst_margin = min(limit - value for limit, value in zip(tolerances, finish_deltas))
accepted = ratio >= ratio_floor and finish_worst_margin >= 0
# Modified by IMSsensory (fork): latka 81 - the mid-ramp passage decides; the
# latka 71 finish stays as a settle cap at 2 * max_delta, and what latka 71
# alone would decide is written as latka71Status.
latka71_accepted = accepted
mid_tolerance = max_delta // 2
# Modified by IMSsensory (fork): latka 84 - settle cap 5/3 of max_delta
# (30 at 18, was 36); see the verdict comment for the measurement.
settle_tolerance = (5 * max_delta) // 3
mid_deltas = [
    round(abs(ref[key] - impl[key]), 2) for key in ("midArcLevelLow", "midArc", "midArcLevelHigh")
]
mid_delta = mid_deltas[1]
mid_worst_margin = round(min(mid_tolerance - value for value in mid_deltas), 2)
settle_worst_margin = min(settle_tolerance - value for value in finish_deltas)
accepted = ratio >= ratio_floor and mid_worst_margin >= 0 and settle_worst_margin >= 0
print(
    "  noise-level arc: ref %d frames (strict %d), impl %d frames (strict %d), "
    "delta %d (max %d); hover step ref %.2f / impl %.2f of 255, ratio %.3f; "
    "trimmed residue ref %.3f / impl %.3f of step"
    % (
        ref["noiseArc"],
        ref["strictArc"],
        impl["noiseArc"],
        impl["strictArc"],
        delta,
        tolerance,
        ref["step"],
        impl["step"],
        ratio,
        ref["trimmedResidueOfStep"],
        impl["trimmedResidueOfStep"],
    )
)
print(
    "  noise-level arc bands %.2f/%.2f/%.2f (median %d rows): delta %d/%d/%d "
    "(max %d/%d/%d), worst margin %d; raw %.2f band (latka 58): ref %d / impl %d, "
    "delta %d (max %d)"
    % (
        bands[0],
        bands[1],
        bands[2],
        filter_rows,
        deltas[0],
        deltas[1],
        deltas[2],
        tolerances[0],
        tolerances[1],
        tolerances[2],
        worst_margin,
        raw_band,
        ref["rawNoiseArc"],
        impl["rawNoiseArc"],
        raw_delta,
        raw_tolerance,
    )
)
# Modified by IMSsensory (fork): latka 71 - the two lines above keep the
# latka 60 readout; this one carries the measurement that decides.
print(
    "  noise-level arc first passage %.2f/%.2f/%.2f of step (latka 71, settle cap): "
    "ref %d/%d/%d, impl %d/%d/%d frames, delta %d/%d/%d (max %d/%d/%d), worst margin %d; "
    "late guard %.2f from passage + %d: peak ref %.3f / impl %.3f"
    % (
        1.0 - bands[0],
        1.0 - bands[1],
        1.0 - bands[2],
        ref["finishArcBandLow"],
        ref["finishArc"],
        ref["finishArcBandHigh"],
        impl["finishArcBandLow"],
        impl["finishArc"],
        impl["finishArcBandHigh"],
        finish_deltas[0],
        finish_deltas[1],
        finish_deltas[2],
        tolerances[0],
        tolerances[1],
        tolerances[2],
        finish_worst_margin,
        late_guard,
        max_delta,
        ref["lateWindowPeakOfStep"],
        impl["lateWindowPeakOfStep"],
    )
)
# Modified by IMSsensory (fork): latka 81 - the measurement that decides.
print(
    "  noise-level arc mid-ramp passage %.2f/%.2f/%.2f of step (latka 81, decides): "
    "ref %.1f/%.1f/%.1f, impl %.1f/%.1f/%.1f frames from onset, delta %.1f/%.1f/%.1f "
    "(max %d), worst margin %.1f; settle cap delta %d/%d/%d (max %d), worst margin %d; "
    "latka 71 alone: %s"
    % (
        mid_levels[0],
        mid_levels[1],
        mid_levels[2],
        ref["midArcLevelLow"],
        ref["midArc"],
        ref["midArcLevelHigh"],
        impl["midArcLevelLow"],
        impl["midArc"],
        impl["midArcLevelHigh"],
        mid_deltas[0],
        mid_deltas[1],
        mid_deltas[2],
        mid_tolerance,
        mid_worst_margin,
        finish_deltas[0],
        finish_deltas[1],
        finish_deltas[2],
        settle_tolerance,
        settle_worst_margin,
        "provisional" if latka71_accepted else "declined",
    )
)
if out_json:
    # Modified by IMSsensory (fork): latka 60 - schemaVersion 2 keeps every
    # version 1 key; band/tolerance/delta/settleFrame/noiseArc now describe the
    # filtered nominal band, and the new keys carry the sweep and raw readout.
    # Modified by IMSsensory (fork): latka 71 - schemaVersion 3 keeps every
    # version 2 key with its meaning (band/delta/deltas/worstMargin describe the
    # latka 60 settling sweep); status is the latka 71 verdict and the new keys
    # carry the first passage, the late guard and the finish deltas.
    payload = {
        "schemaVersion": 4,
        "status": "provisional" if accepted else "declined",
        "band": band_fraction,
        "tolerance": tolerance,
        "strictMaxDelta": max_delta,
        "stepRatio": round(ratio, 4),
        "stepRatioFloor": ratio_floor,
        "delta": delta,
        "sides": measured,
        "method": "median-filtered-band-sweep",
        "filterRows": filter_rows,
        "bandSpread": band_spread,
        "bands": [round(band, 4) for band in bands],
        "tolerances": tolerances,
        "deltas": deltas,
        "worstMargin": worst_margin,
        "rawBand": raw_band,
        "rawTolerance": raw_tolerance,
        "rawDelta": raw_delta,
        # Modified by IMSsensory (fork): latka 81 - schemaVersion 4 keeps every
        # version 3 key with its meaning; the new keys below decide.
        "decidingMethod": "mid-ramp-passage-settle-cap",
        "bandSweepStatus": "provisional" if band_sweep_accepted else "declined",
        "passageLevels": [round(1.0 - band, 4) for band in bands],
        "lateGuard": late_guard,
        "lateWindowOffset": max_delta,
        "finishTolerances": tolerances,
        "finishDeltas": finish_deltas,
        "finishDelta": finish_delta,
        "finishWorstMargin": finish_worst_margin,
        "midLevels": [round(level, 4) for level in mid_levels],
        "midBoxRows": mid_box_rows,
        "onsetLevel": onset_level,
        "midTolerance": mid_tolerance,
        "midDeltas": mid_deltas,
        "midDelta": mid_delta,
        "midWorstMargin": mid_worst_margin,
        "settleTolerance": settle_tolerance,
        "settleWorstMargin": settle_worst_margin,
        "latka71Status": "provisional" if latka71_accepted else "declined",
        "verdictWorstMargin": min(mid_worst_margin, settle_worst_margin),
    }
    with open(out_json, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
if ratio < ratio_floor:
    decline("hover step ratio %.3f below %.2f" % (ratio, ratio_floor))
# Modified by IMSsensory (fork): latka 71 - the decline reasons now read the
# finish deltas (first passage + late guard) instead of the settling sweep.
late_note = "".join(
    "; %s late change above %.2f of step until f-%d" % (side["side"], late_guard, side["lateChangeEnd"])
    for side in measured
    if side["lateChangeEnd"] is not None
)
# Modified by IMSsensory (fork): latka 81 - the mid-ramp passage first, then
# the settle cap (latka 71 finish at 2 * max_delta), each at the nominal level
# and then across its sweep.
if mid_delta > mid_tolerance:
    decline(
        "settling arcs differ by %.1f frames (>%d) at mid-ramp passage %.2f of step%s"
        % (mid_delta, mid_tolerance, mid_levels[1], late_note)
    )
if finish_delta > settle_tolerance:
    decline(
        "settling arcs differ by %d frames (>%d) at first passage %.2f of step (settle cap)%s"
        % (finish_delta, settle_tolerance, 1.0 - bands[1], late_note)
    )
if mid_worst_margin < 0:
    decline(
        "settling arcs differ by %.1f/%.1f/%.1f frames (>%d) across mid-ramp passage "
        "%.2f/%.2f/%.2f: verdict hinges on the band edge%s"
        % (
            mid_deltas[0],
            mid_deltas[1],
            mid_deltas[2],
            mid_tolerance,
            mid_levels[0],
            mid_levels[1],
            mid_levels[2],
            late_note,
        )
    )
if settle_worst_margin < 0:
    decline(
        "settling arcs differ by %d/%d/%d frames (>%d) across first passage "
        "%.2f/%.2f/%.2f (settle cap): verdict hinges on the band edge%s"
        % (
            finish_deltas[0],
            finish_deltas[1],
            finish_deltas[2],
            settle_tolerance,
            1.0 - bands[0],
            1.0 - bands[1],
            1.0 - bands[2],
            late_note,
        )
    )
PY
}

build_target_roi_timing_delta_frames() {
  local source_dir="$1"
  local out_dir="$2"
  local threshold="$3"
  local padding="${4:-0}"
  local frame base dimensions width height inner_width inner_height magick_args=()

  mkdir -p "$out_dir"
  rm -f "$out_dir"/f-*.png 2>/dev/null || true
  for frame in "$source_dir"/f-*.png; do
    [ -f "$frame" ] || continue
    base="$(basename "$frame")"
    # Keep the command array non-empty so nounset-safe expansion works on
    # Bash 3.2 and Bash 5.x even when padding is disabled.
    magick_args=("$frame")
    if [[ "$padding" =~ ^[0-9]+$ ]] && [ "$padding" -gt 0 ]; then
      dimensions=$(identify -format '%w %h' "$frame" 2>/dev/null || echo "0 0")
      read -r width height <<< "$dimensions"
      inner_width=$((width - 2 * padding))
      inner_height=$((height - 2 * padding))
      if [ "$inner_width" -gt 0 ] && [ "$inner_height" -gt 0 ]; then
        magick_args+=(-crop "${inner_width}x${inner_height}+${padding}+${padding}" +repage)
      fi
    fi
    # Apply a side-local material mask. Timing must not borrow support from the
    # other side at an unrelated absolute timestamp; ref/impl action onsets are
    # measured independently and aligned only after each arc is detected. The
    # timing signal excludes ROI padding so a high-contrast animated backdrop
    # outside the actual control cannot extend a small hover arc.
    if ! magick "${magick_args[@]}" \
        \( +clone -alpha off -separate -evaluate-sequence max \
          -threshold "$threshold" \) \
        -alpha off -compose Multiply -composite "$out_dir/$base"; then
      return 1
    fi
  done
  [ "$(find "$out_dir" -maxdepth 1 -type f -name 'f-*.png' | wc -l | tr -d ' ')" -gt 0 ]
}

REF_VIDEO_SOURCE=$(_selector_working_video ref) || exit 2
IMPL_VIDEO_SOURCE=$(_selector_working_video impl) || exit 2

_extract_frames "$REF_VIDEO_SOURCE" "$OUT_DIR/ref-frames" ref
_extract_frames "$IMPL_VIDEO_SOURCE" "$OUT_DIR/impl-frames" impl
if [ -n "$TARGET_ROI_SELECTOR" ]; then
  if ! write_video_source_metadata "$REF_VIDEO_SOURCE" "$OUT_DIR/ref-video/source-metadata.json" \
    || ! write_video_source_metadata "$IMPL_VIDEO_SOURCE" "$OUT_DIR/impl-video/source-metadata.json"; then
    echo -e "${RED}UNMEASURABLE: raw WebM source metadata is missing, VFR, or incompatible with extracted FPS${NC}"
    exit 2
  fi
  if ! python3 - "$OUT_DIR/ref-video/source-metadata.json" "$OUT_DIR/impl-video/source-metadata.json" <<'PY'
import json
import sys

ref = json.load(open(sys.argv[1], encoding="utf-8"))
impl = json.load(open(sys.argv[2], encoding="utf-8"))
fields = (
    "rFrameRate",
    "avgFrameRate",
    "sourceFps",
    "cfr",
    "extractedFps",
    "sourceToExtractedRatio",
)
if any(ref.get(field) != impl.get(field) for field in fields):
    raise SystemExit(1)
PY
  then
    echo -e "${RED}UNMEASURABLE: ref/impl raw WebM source cadence differs${NC}"
    exit 2
  fi
fi

# Fingerprint validation: the frames being compared must come from THIS
# run's recordings. (In-process this is guaranteed by the wipe above; the
# check protects manual phase re-runs and future refactors.)
for SIDE in ref impl; do
  FP_FILE="$OUT_DIR/${SIDE}-frames/.fingerprint"
  case "$SIDE" in
    ref) CUR_FP="$(_video_md5 "$REF_VIDEO_SOURCE")" ;;
    impl) CUR_FP="$(_video_md5 "$IMPL_VIDEO_SOURCE")" ;;
    *) CUR_FP="unreadable" ;;
  esac
  if [ ! -f "$FP_FILE" ] || [ "$(cat "$FP_FILE")" != "$CUR_FP" ]; then
    echo -e "${RED}ERROR: ${SIDE}-frames fingerprint does not match the current recording — stale frames${NC}"
    exit 2
  fi
done

REF_COUNT=$(ls "$OUT_DIR/ref-frames/"*.png 2>/dev/null | wc -l | tr -d ' ')
IMPL_COUNT=$(ls "$OUT_DIR/impl-frames/"*.png 2>/dev/null | wc -l | tr -d ' ')
MIN_COUNT=$((REF_COUNT < IMPL_COUNT ? REF_COUNT : IMPL_COUNT))

echo "  Ref frames: $REF_COUNT, Impl frames: $IMPL_COUNT, Comparing: $MIN_COUNT"

if [[ "$MIN_COUNT" -eq 0 ]]; then
  echo -e "${RED}ERROR: No frames to compare${NC}"
  exit 1
fi

# ── Phase 3.5: Timing analysis (always runs) ──
echo -e "${BOLD}▸ Analyzing transition timing...${NC}"

# Timing analysis + first-change index live in a sourceable lib so the
# synthetic-frame regression tests can drive them directly.
# shellcheck source=lib/frame-align.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/frame-align.sh"

REF_TIMING_SEARCH_START=1
IMPL_TIMING_SEARCH_START=1
REF_ACTION_ONSET_SECONDS=""
IMPL_ACTION_ONSET_SECONDS=""
REF_ACTION_ONSET_RAW_SECONDS=""
IMPL_ACTION_ONSET_RAW_SECONDS=""
ACTION_ONSET_DERIVED_FROM_RETAINED_TAIL=false
if [ -n "$TARGET_ROI_SELECTOR" ]; then
  if [[ "${UI_CLONE_VMC_SKIP_RECORD:-0}" == "1" ]]; then
    REF_ACTION_ONSET_SECONDS="${VIDEO_COMPARE_REF_ACTION_ONSET_SECONDS:-${VIDEO_COMPARE_ACTION_ONSET_SECONDS:-}}"
    IMPL_ACTION_ONSET_SECONDS="${VIDEO_COMPARE_IMPL_ACTION_ONSET_SECONDS:-${VIDEO_COMPARE_ACTION_ONSET_SECONDS:-}}"
  else
    REF_ACTION_ONSET_SECONDS=$(cat "$OUT_DIR/ref-video/action-onset-seconds.txt" 2>/dev/null || true)
    IMPL_ACTION_ONSET_SECONDS=$(cat "$OUT_DIR/impl-video/action-onset-seconds.txt" 2>/dev/null || true)
  fi
  for ACTION_ONSET_SECONDS in "$REF_ACTION_ONSET_SECONDS" "$IMPL_ACTION_ONSET_SECONDS"; do
    if [[ ! "$ACTION_ONSET_SECONDS" =~ ^[0-9]+([.][0-9]+)?$ ]] \
      || ! awk -v seconds="$ACTION_ONSET_SECONDS" \
        'BEGIN { exit !(seconds + 0 > 0) }'; then
      echo -e "${RED}UNMEASURABLE: selector action onset must be an explicit positive number${NC}"
      echo "  Set VIDEO_COMPARE_ACTION_ONSET_SECONDS for skip-record evidence."
      exit 2
    fi
  done
  REF_ACTION_ONSET_RAW_SECONDS="$REF_ACTION_ONSET_SECONDS"
  IMPL_ACTION_ONSET_RAW_SECONDS="$IMPL_ACTION_ONSET_SECONDS"
  # Modified by IMSsensory (fork): latka 87 (IMSsensory) - the working clip no longer starts
  # at raw_duration - RECORD_DURATION; map each raw onset onto it with the
  # value _selector_working_video wrote (onset - trim_start). Both sides or none.
  if [[ "${UI_CLONE_VMC_SKIP_RECORD:-0}" != "1" ]]; then
    _l87_ref_onset=$(cat "$OUT_DIR/ref-video/action-onset-working-seconds.txt" 2>/dev/null || true)
    _l87_impl_onset=$(cat "$OUT_DIR/impl-video/action-onset-working-seconds.txt" 2>/dev/null || true)
    if [ -n "$_l87_ref_onset" ] && [ -n "$_l87_impl_onset" ]; then
      REF_ACTION_ONSET_SECONDS="$_l87_ref_onset"
      IMPL_ACTION_ONSET_SECONDS="$_l87_impl_onset"
      echo "  Selector action onset on working clips: ref ${REF_ACTION_ONSET_SECONDS}s, impl ${IMPL_ACTION_ONSET_SECONDS}s"
    elif [ -n "$_l87_ref_onset" ] || [ -n "$_l87_impl_onset" ]; then
      echo -e "${RED}UNMEASURABLE: selector action onset is mapped onto only one working clip${NC}"
      exit 2
    fi
  fi
  _normalize_selector_action_onset() {
    local seconds="$1"
    local frame_count="$2"
    local fps="$3"
    local record_duration="$4"
    python3 - "$seconds" "$frame_count" "$fps" "$record_duration" <<'PY'
import math
import sys

try:
    seconds = float(sys.argv[1])
    frame_count = int(sys.argv[2])
    fps = float(sys.argv[3])
    record_duration = float(sys.argv[4])
except Exception:
    raise SystemExit(2)
if not (
    math.isfinite(seconds)
    and math.isfinite(fps)
    and math.isfinite(record_duration)
    and seconds > 0
    and frame_count > 0
    and fps > 0
    and record_duration > 0
):
    raise SystemExit(2)
if int(seconds * fps) + 1 <= frame_count:
    print(f"{seconds:.6f}\t0")
    raise SystemExit(0)
video_duration = frame_count / fps
derived = max(0.0, video_duration - record_duration)
if int(derived * fps) + 1 < 1 or int(derived * fps) + 1 > frame_count:
    raise SystemExit(2)
print(f"{derived:.6f}\t1")
PY
  }
  _ref_normalized=$(_normalize_selector_action_onset "$REF_ACTION_ONSET_SECONDS" "$REF_COUNT" "$FPS" "$RECORD_DURATION") || {
    echo -e "${RED}UNMEASURABLE: selector action onset cannot be mapped into retained ref video timeline${NC}"
    exit 2
  }
  _impl_normalized=$(_normalize_selector_action_onset "$IMPL_ACTION_ONSET_SECONDS" "$IMPL_COUNT" "$FPS" "$RECORD_DURATION") || {
    echo -e "${RED}UNMEASURABLE: selector action onset cannot be mapped into retained impl video timeline${NC}"
    exit 2
  }
  IFS=$'\t' read -r REF_ACTION_ONSET_SECONDS _ref_onset_derived <<< "$_ref_normalized"
  IFS=$'\t' read -r IMPL_ACTION_ONSET_SECONDS _impl_onset_derived <<< "$_impl_normalized"
  if [ "$_ref_onset_derived" = "1" ] || [ "$_impl_onset_derived" = "1" ]; then
    if [ "$_ref_onset_derived" != "$_impl_onset_derived" ]; then
      echo -e "${RED}UNMEASURABLE: selector action onset mapping differs between ref and impl retained videos${NC}"
      exit 2
    fi
    ACTION_ONSET_DERIVED_FROM_RETAINED_TAIL=true
    echo "  Selector action onset exceeded retained video timeline; derived onset from retained video tail (record duration ${RECORD_DURATION}s)"
  fi
  REF_TIMING_SEARCH_START=$(awk -v seconds="$REF_ACTION_ONSET_SECONDS" -v fps="$FPS" '
    BEGIN {
      printf "%d", int((seconds + 0) * (fps + 0)) + 1
    }
  ')
  IMPL_TIMING_SEARCH_START=$(awk -v seconds="$IMPL_ACTION_ONSET_SECONDS" -v fps="$FPS" '
    BEGIN {
      printf "%d", int((seconds + 0) * (fps + 0)) + 1
    }
  ')
  echo "  Selector action timing floors: ref frame $REF_TIMING_SEARCH_START (${REF_ACTION_ONSET_SECONDS}s), impl frame $IMPL_TIMING_SEARCH_START (${IMPL_ACTION_ONSET_SECONDS}s)"
fi

TARGET_REF_DELTA_BASELINE_FRAME=1
TARGET_IMPL_DELTA_BASELINE_FRAME=1
COMPARE_REF_FRAMES="$OUT_DIR/ref-frames"
COMPARE_IMPL_FRAMES="$OUT_DIR/impl-frames"
TIMING_REF_FRAMES="$OUT_DIR/ref-frames"
TIMING_IMPL_FRAMES="$OUT_DIR/impl-frames"
if [ -n "$TARGET_ROI_SELECTOR" ]; then
  if [ "$REF_TIMING_SEARCH_START" -gt 1 ]; then
    TARGET_REF_DELTA_BASELINE_FRAME=$((REF_TIMING_SEARCH_START - 1))
  fi
  if [ "$IMPL_TIMING_SEARCH_START" -gt 1 ]; then
    TARGET_IMPL_DELTA_BASELINE_FRAME=$((IMPL_TIMING_SEARCH_START - 1))
  fi
  TARGET_REF_DELTA_BASELINE_NAME=$(printf "f-%06d.png" "$TARGET_REF_DELTA_BASELINE_FRAME")
  TARGET_IMPL_DELTA_BASELINE_NAME=$(printf "f-%06d.png" "$TARGET_IMPL_DELTA_BASELINE_FRAME")
  if [ ! -f "$OUT_DIR/ref-frames/$TARGET_REF_DELTA_BASELINE_NAME" ] \
    || [ ! -f "$OUT_DIR/impl-frames/$TARGET_IMPL_DELTA_BASELINE_NAME" ]; then
    echo -e "${RED}UNMEASURABLE: pre-action target ROI baseline frame is missing${NC}"
    echo "  Expected: ref $TARGET_REF_DELTA_BASELINE_NAME, impl $TARGET_IMPL_DELTA_BASELINE_NAME"
    exit 2
  fi

  COMPARE_REF_FRAMES="$OUT_DIR/ref-delta-frames"
  COMPARE_IMPL_FRAMES="$OUT_DIR/impl-delta-frames"
  TIMING_REF_FRAMES="$OUT_DIR/ref-delta-timing-frames"
  TIMING_IMPL_FRAMES="$OUT_DIR/impl-delta-timing-frames"
  echo -e "${BOLD}▸ Normalizing selector frames to target-local deltas...${NC}"
  if ! build_target_roi_delta_frames \
      "$OUT_DIR/ref-frames" "$COMPARE_REF_FRAMES" \
      "0" "$TARGET_REF_DELTA_BASELINE_FRAME" \
    || ! build_target_roi_delta_frames \
      "$OUT_DIR/impl-frames" "$COMPARE_IMPL_FRAMES" \
      "0" "$TARGET_IMPL_DELTA_BASELINE_FRAME" \
    || ! build_target_roi_timing_delta_frames \
      "$COMPARE_REF_FRAMES" "$TIMING_REF_FRAMES" \
      "$VIDEO_COMPARE_TARGET_TIMING_NOISE_THRESHOLD" "$TARGET_ROI_PADDING" \
    || ! build_target_roi_timing_delta_frames \
      "$COMPARE_IMPL_FRAMES" "$TIMING_IMPL_FRAMES" \
      "$VIDEO_COMPARE_TARGET_TIMING_NOISE_THRESHOLD" "$TARGET_ROI_PADDING"; then
    echo -e "${RED}UNMEASURABLE: target ROI delta normalization failed${NC}"
    exit 2
  fi
  echo "  Target delta baselines: ref $TARGET_REF_DELTA_BASELINE_NAME, impl $TARGET_IMPL_DELTA_BASELINE_NAME"
fi

# Selector timing runs on the same union material-motion support used by the
# bounded static-foreground rescue. This prevents low-amplitude WebM residue
# from extending the measured arc, while reference-only material motion remains
# in both timing masks and therefore cannot be hidden by a static implementation.
FRAME_CHANGE_CLUSTER_GAP_FRAMES="$VIDEO_COMPARE_TARGET_TIMING_CLUSTER_GAP_FRAMES" \
  analyze_timing "$TIMING_REF_FRAMES" "Original" "$REF_TIMING_SEARCH_START"
FRAME_CHANGE_CLUSTER_GAP_FRAMES="$VIDEO_COMPARE_TARGET_TIMING_CLUSTER_GAP_FRAMES" \
  analyze_timing "$TIMING_IMPL_FRAMES" "Implementation" "$IMPL_TIMING_SEARCH_START"
if [ -n "$TARGET_ROI_SELECTOR" ]; then
  cp "$TIMING_REF_FRAMES/.first-change" "$OUT_DIR/ref-frames/.first-change"
  cp "$TIMING_REF_FRAMES/.last-change" "$OUT_DIR/ref-frames/.last-change"
  cp "$TIMING_IMPL_FRAMES/.first-change" "$OUT_DIR/impl-frames/.first-change"
  cp "$TIMING_IMPL_FRAMES/.last-change" "$OUT_DIR/impl-frames/.last-change"
fi

# Modified by IMSsensory (fork): latka 91 (IMSsensory) - the latka 88 receipt is
# removed BEFORE the author rule below. It stood after that rule's exit 2, so a
# run ending there kept the receipt of an earlier run (es42 file read in es44).
rm -f "$OUT_DIR/target-hover-quiet.json" 2>/dev/null || true

# Selector comparisons must prove that the reference interaction produced a
# visible state change. Otherwise target-local delta frames are all black and
# ref/impl can vacuously score 1.0 even when hover never reached the recorder.
if [ -n "$TARGET_ROI_SELECTOR" ]; then
  TARGET_REF_FC=$(cat "$OUT_DIR/ref-frames/.first-change" 2>/dev/null || echo 1)
  TARGET_REF_LC=$(cat "$OUT_DIR/ref-frames/.last-change" 2>/dev/null || echo 1)
  if [ "$TARGET_REF_FC" -eq 1 ] && [ "$TARGET_REF_LC" -eq 1 ]; then
    # Modified by IMSsensory (fork): latka 91 (IMSsensory) - only with
    # VIDEO_COMPARE_HOVER_INDEX_SCAN=1: probe the other rendered matches before
    # giving up (re-run, inert-both or FAIL exit here; no verdict falls through).
    _latka91_resolve author-rule
    # >>> latka 95 (IMSsensory)
    # Modified by IMSsensory (fork): latka 95 (IMSsensory) - the thin change proof
    # runs after the index scan; a proven run skips the exit below, FAIL exits 1.
    if _latka95_thin_change_proof; then
      L95_PROVEN=1
    else
    # <<< latka 95
    echo -e "${RED}UNMEASURABLE: reference selector interaction produced no visible target-local change${NC}"
    echo "  Selector: $TARGET_ROI_SELECTOR"
    echo "  Re-run after confirming the browser hover/click state reaches the recorder."
    exit 2
    # >>> latka 95 (IMSsensory)
    fi
    # <<< latka 95
  fi
fi

# Modified by IMSsensory (fork): latka 88 (IMSsensory) - a hover with no target-local motion
# on EITHER side is UNMEASURABLE, like the reference without visible change above.
# Its encoder residue still fires change points, so the strict arc and the
# delta-frame SSIM compared noise with noise: es39/es41 .footer__menu a FAIL
# 185-186 frames and "missing transition" (ref arc 0); .menu-primary ul>li FAIL
# 218-225 frames while the raw ref and impl frames match. Never a pass: the
# per-entry fallback probe judges the entry. Only plain hover: (hover-and-out ends
# at rest by design); a side with motion (step or excursion over the floor, see
# _latka88_hover_quiet) keeps the strict comparison, so a missing or extra hover
# still fails. Floor: the latka 58 per-side MIN_STEP, 2.0 of 255.
# Modified by IMSsensory (fork): latka 91 (IMSsensory) - the rm of
# target-hover-quiet.json moved above the author rule.
# >>> latka 95 (IMSsensory)
# Modified by IMSsensory (fork): latka 95 (IMSsensory) - a proven thin change
# skips the latka 88 quiet rule: it reads the padding-cropped ROI, where the
# proven line lies outside by construction (.button--text, y=32).
if [ "$L95_PROVEN" != "1" ]; then
# <<< latka 95
if [ -n "$TARGET_ROI_SELECTOR" ] && [[ "$ACTION" == hover:* ]] \
    && [ "$REF_TIMING_SEARCH_START" -gt 1 ] && [ "$IMPL_TIMING_SEARCH_START" -gt 1 ]; then
  if L88_QUIET=$(_latka88_hover_quiet \
      "$COMPARE_REF_FRAMES" "$REF_TIMING_SEARCH_START" \
      "$COMPARE_IMPL_FRAMES" "$IMPL_TIMING_SEARCH_START" \
      "$TARGET_ROI_PADDING" "$VIDEO_COMPARE_TARGET_NOISE_ARC_MIN_STEP" \
      "$VIDEO_COMPARE_TARGET_NOISE_ARC_FILTER_ROWS" "$OUT_DIR/target-hover-quiet.json"); then
    read -r L88_REF_STEP L88_IMPL_STEP L88_BOTH_QUIET <<< "$L88_QUIET"
    echo "  Hover step (latka 88): ref ${L88_REF_STEP} / impl ${L88_IMPL_STEP} of 255 (floor ${VIDEO_COMPARE_TARGET_NOISE_ARC_MIN_STEP})"
    if [ "$L88_BOTH_QUIET" = "1" ]; then
      # Modified by IMSsensory (fork): latka 91 (IMSsensory) - a both-quiet run whose
      # reference match changed 0 watched keys goes through the index scan too.
      if _latka91_index_scan_eligible && python3 "$HOVER_INDEX_SCAN_HELPER" style-quiet \
          "$TARGET_ROI_REF_RAW" "$OUT_DIR/ref-video/hover-action.raw.json"; then
        _latka91_resolve latka88-both-quiet
      fi
      echo -e "${RED}UNMEASURABLE: hover produced no target-local motion on either side (hover step ref ${L88_REF_STEP} / impl ${L88_IMPL_STEP} of 255, floor ${VIDEO_COMPARE_TARGET_NOISE_ARC_MIN_STEP})${NC}"
      echo "  Delta frames would compare encoder residue; see target-hover-quiet.json. The per-entry fallback probe judges this entry."
      exit 2
    fi
  else
    echo "  Hover step (latka 88): not measured; strict comparison kept"
  fi
fi
# >>> latka 95 (IMSsensory)
fi
# <<< latka 95

if [ -n "$TARGET_ROI_SELECTOR" ]; then
  if ! python3 - \
      "$TARGET_ROI_PLAN" \
      "$TARGET_REF_DELTA_BASELINE_FRAME" \
      "$TARGET_IMPL_DELTA_BASELINE_FRAME" \
      "$TARGET_REF_DELTA_BASELINE_NAME" \
      "$TARGET_IMPL_DELTA_BASELINE_NAME" \
      "$REF_ACTION_ONSET_SECONDS" \
      "$IMPL_ACTION_ONSET_SECONDS" \
      "$REF_ACTION_ONSET_RAW_SECONDS" \
      "$IMPL_ACTION_ONSET_RAW_SECONDS" \
      "$ACTION_ONSET_DERIVED_FROM_RETAINED_TAIL" \
      "$FPS" \
      "$OUT_DIR/ref-frames/.fingerprint" \
      "$OUT_DIR/impl-frames/.fingerprint" <<'PY'
import json
import math
import os
import sys
from pathlib import Path

try:
    (
        plan_path,
        ref_baseline_frame,
        impl_baseline_frame,
        ref_baseline_name,
        impl_baseline_name,
        ref_onset_seconds,
        impl_onset_seconds,
        ref_raw_onset_seconds,
        impl_raw_onset_seconds,
        onset_derived_from_retained_tail,
        fps,
        ref_fingerprint_path,
        impl_fingerprint_path,
    ) = sys.argv[1:]
    path = Path(plan_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    ref_baseline_frame = int(ref_baseline_frame)
    impl_baseline_frame = int(impl_baseline_frame)
    ref_onset_seconds = float(ref_onset_seconds)
    impl_onset_seconds = float(impl_onset_seconds)
    ref_raw_onset_seconds = float(ref_raw_onset_seconds)
    impl_raw_onset_seconds = float(impl_raw_onset_seconds)
    fps = float(fps)
    if (
        not isinstance(payload, dict)
        or payload.get("status") != "pass"
        or ref_baseline_frame < 1
        or impl_baseline_frame < 1
        or not math.isfinite(ref_onset_seconds)
        or ref_onset_seconds < 0
        or not math.isfinite(impl_onset_seconds)
        or impl_onset_seconds < 0
        or not math.isfinite(ref_raw_onset_seconds)
        or ref_raw_onset_seconds <= 0
        or not math.isfinite(impl_raw_onset_seconds)
        or impl_raw_onset_seconds <= 0
        or not math.isfinite(fps)
        or fps <= 0
    ):
        raise ValueError("invalid target normalization provenance")
    payload["normalization"] = {
        "baselineFrame": ref_baseline_frame,
        "baselineFrameName": ref_baseline_name,
        "actionOnsetSeconds": ref_onset_seconds,
        "rawActionOnsetSeconds": {
            "ref": ref_raw_onset_seconds,
            "impl": impl_raw_onset_seconds,
        },
        "onsetDerivedFromRetainedTail": onset_derived_from_retained_tail == "true",
        "baselineFrames": {
            "ref": ref_baseline_frame,
            "impl": impl_baseline_frame,
        },
        "baselineFrameNames": {
            "ref": ref_baseline_name,
            "impl": impl_baseline_name,
        },
        "actionOnsetSecondsBySide": {
            "ref": ref_onset_seconds,
            "impl": impl_onset_seconds,
        },
        "extractedFps": fps,
        "refVideoMd5": Path(ref_fingerprint_path).read_text(encoding="utf-8").strip(),
        "implVideoMd5": Path(impl_fingerprint_path).read_text(encoding="utf-8").strip(),
    }
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
except (OSError, ValueError, TypeError, json.JSONDecodeError):
    raise SystemExit(1)
PY
  then
    echo -e "${RED}UNMEASURABLE: target ROI baseline provenance could not be recorded${NC}"
    exit 2
  fi
fi

# ── Phase 4: SSIM batch comparison (optional) ──
PASS=0
FAIL=0
PIXEL_FAIL=0
RESULTS=""

if [[ "$SKIP_SSIM" == "true" ]]; then
  echo -e "${YELLOW}▸ SSIM comparison skipped (SKIP_SSIM=true)${NC}"
  echo "  Frames extracted for manual review at:"
  echo "    Ref:  $OUT_DIR/ref-frames/"
  echo "    Impl: $OUT_DIR/impl-frames/"
elif [[ "$TIMING_ONLY" == "true" ]]; then
  echo -e "${YELLOW}▸ Timing-only mode — no pixel comparison${NC}"
else
  echo -e "${BOLD}▸ Running SSIM comparison (threshold=$SSIM_THRESHOLD)...${NC}"

  # First-change alignment (codex review): the live-network ref
  # reaches first paint later than localhost. Selector actions additionally
  # ignore ROI noise before their post-PRE_ACTION_WAIT action floor. Offset each
  # side by its first action-era visual change. Anti-bypass: a side with no
  # post-action change keeps offset 0 (a missing transition cannot self-align),
  # and intra-arc timing drift still fails frame pairs.
  REF_FC=$(cat "$OUT_DIR/ref-frames/.first-change" 2>/dev/null || echo 1)
  IMPL_FC=$(cat "$OUT_DIR/impl-frames/.first-change" 2>/dev/null || echo 1)
  REF_OFF=$((REF_FC - 1))
  IMPL_OFF=$((IMPL_FC - 1))
  ALIGNED_COUNT=$MIN_COUNT
  REF_TOTAL=$(ls "$OUT_DIR/ref-frames/"*.png 2>/dev/null | wc -l | tr -d ' ')
  IMPL_TOTAL=$(ls "$OUT_DIR/impl-frames/"*.png 2>/dev/null | wc -l | tr -d ' ')

  # Loop-10 fix (b): captured-window sanity for splash. A truncated
  # recording (run-5: ref 60 frames of ~300 expected — only the settled
  # tail) produced a vacuous all-PASS; a first-change sitting in the last
  # third of the window means the arc was clipped. Either way the run is
  # UNMEASURABLE (hard error, retry the recording) — never a verdict.
  if [[ "$ACTION" == "splash" ]]; then
    EXPECTED_FRAMES=$(awk -v f="$FPS" -v d="$RECORD_DURATION" 'BEGIN{printf "%d", f*d}')
    MIN_WINDOW=$((EXPECTED_FRAMES / 2))
    if [ "$REF_TOTAL" -lt "$MIN_WINDOW" ] || [ "$IMPL_TOTAL" -lt "$MIN_WINDOW" ]; then
      echo -e "${RED}UNMEASURABLE: captured window too short (ref ${REF_TOTAL} / impl ${IMPL_TOTAL} frames; expected >= ${MIN_WINDOW})${NC}"
      echo "  Recording was truncated — a tail-only capture cannot produce a splash verdict. Re-run the recording."
      exit 2
    fi
    if [ "$REF_FC" -gt $((REF_TOTAL * 2 / 3)) ] || [ "$IMPL_FC" -gt $((IMPL_TOTAL * 2 / 3)) ]; then
      echo -e "${RED}UNMEASURABLE: first visual change sits in the last third of the captured window (ref +$((REF_FC - 1)) / impl +$((IMPL_FC - 1)))${NC}"
      echo "  The splash arc was clipped by recording-start luck. Re-run the recording."
      exit 2
    fi
  fi
  if [[ "$REF_OFF" -gt 0 || "$IMPL_OFF" -gt 0 ]]; then
    ALIGNED_COUNT=$((REF_TOTAL - REF_OFF < IMPL_TOTAL - IMPL_OFF ? REF_TOTAL - REF_OFF : IMPL_TOTAL - IMPL_OFF))
    echo "  First-change alignment: ref offset +${REF_OFF}, impl offset +${IMPL_OFF}, comparing ${ALIGNED_COUNT} aligned frames"
  fi
  # Timing defect detection is ARC-INTERNAL (first-to-last-change duration),
  # not absolute-offset based: the live-network ref's first paint jitters
  # 18-108 frames run-to-run (measured on a live reference), so an absolute offset delta
  # (the former MAX_ALIGN_DELTA=12 hard-fail) failed honest runs on network
  # latency alone. A wrong impl TIMELINE — too-long splash, missing
  # dismissal — shows up as a different arc length regardless of when paint
  # started, and a side with no change points carries arc 0 (anti-bypass:
  # cannot pass against a real arc). The offset delta stays as a note.
  OFF_DELTA=$((REF_OFF > IMPL_OFF ? REF_OFF - IMPL_OFF : IMPL_OFF - REF_OFF))
  echo "  note: first-change offset delta ${OFF_DELTA} frames (load-latency lead-in; informational)"
  REF_LC=$(cat "$OUT_DIR/ref-frames/.last-change" 2>/dev/null || echo 1)
  IMPL_LC=$(cat "$OUT_DIR/impl-frames/.last-change" 2>/dev/null || echo 1)
  # Raw (un-clamped) last-changes for the calibrated arc verdict, which does its
  # own 3-side budget clamp against the refcal recording (below).
  REF_LC_RAW=$REF_LC
  IMPL_LC_RAW=$IMPL_LC
  VIDEO_COMPARE_ARC_DELTA="${VIDEO_COMPARE_ARC_DELTA:-18}"
  ARC_CAL_MARGIN="${UI_CLONE_VMC_SPLASH_ARC_CAL_MARGIN:-20}"
  # Splash arc/SSIM calibration eligibility: a real (browser) splash run with
  # calibration left on. When eligible, a failing strict arc verdict is DEFERRED
  # (not folded into FAIL) so the live ref-vs-refcal noise floor can re-verdict
  # it; non-splash modes and skip-record test runs keep the strict verdict.
  SPLASH_CAL_ELIGIBLE=0
  if [[ "$ACTION" == "splash" && "${UI_CLONE_VMC_SPLASH_CALIBRATE:-1}" == "1" \
        && "${UI_CLONE_VMC_SKIP_RECORD:-0}" != "1" ]]; then
    SPLASH_CAL_ELIGIBLE=1
  fi
  # Looping-video arc bound (observed splash residual): a bg <video loop> that
  # defeats the freeze stub (autoplay remount after the re-pause sweeps)
  # keeps whole-frame change detection alive to the END of each clip, so the
  # measured arc equals the RECORDING length and the verdict compares
  # recorder-stop jitter (ref 486 vs impl 390 frames -> arc delta 96 ==
  # recording-length delta 96). Bound each side's last-change to a COMMON
  # per-side budget measured from ITS OWN first-change (symmetric clamp):
  # the prior absolute-cutoff clamp truncated the side with
  # the later first-change more, so equal real arcs with different load-latency
  # lead-ins false-failed. Gated ONLY on loop:true evidence from BOTH freeze
  # sidecars: a one-sided looping video (impl missing it) keeps the unbounded
  # verdict, an early-settling splash keeps last-change << cutoff, and a side
  # with no motion keeps arc 0 (anti-bypass unchanged).
  if [[ "$ACTION" == "splash" ]] \
     && has_looping_video "$OUT_DIR/media-freeze-ref.json" \
     && has_looping_video "$OUT_DIR/media-freeze-impl.json"; then
    ARC_BUDGET=$(arc_common_budget "$REF_FC" "$REF_TOTAL" "$IMPL_FC" "$IMPL_TOTAL")
    REF_LC=$(clamp_arc_last "$REF_FC" "$REF_LC" $((REF_FC + ARC_BUDGET)))
    IMPL_LC=$(clamp_arc_last "$IMPL_FC" "$IMPL_LC" $((IMPL_FC + ARC_BUDGET)))
    echo "  looping video on both sides — arc bounded symmetrically per side (budget ${ARC_BUDGET} frames from each first-change)"
  fi
  ARC_VERDICT_FAIL=0
  ARC_VERDICT_OUTPUT=""
  # Modified by IMSsensory (fork): latka 92 (IMSsensory) - a side with strict arc 0
  # from ONE change point against a real arc may be one discrete step on both
  # sides; then (only then) the arc verdict below reads 0/0 and the strict last
  # changes are restored right after it. Runs only when a strict arc is 0, so
  # two positive arcs take exactly the author's path.
  L92_SAVED_LC=""
  if [ "$REF_LC" -eq "$REF_FC" ] || [ "$IMPL_LC" -eq "$IMPL_FC" ]; then
    if _latka92_single_frame_step; then
      L92_SAVED_LC="$REF_LC $IMPL_LC"
      REF_LC="$REF_FC"
      IMPL_LC="$IMPL_FC"
    fi
  fi
  if ARC_VERDICT_OUTPUT=$(arc_timing_verdict \
      "$REF_FC" "$REF_LC" "$IMPL_FC" "$IMPL_LC" \
      "$VIDEO_COMPARE_ARC_DELTA"); then
    printf '%s\n' "$ARC_VERDICT_OUTPUT"
  else
    ARC_VERDICT_FAIL=1
    # When splash calibration is eligible, DEFER the arc fail: the static
    # max_delta false-fails ref-vs-ref on the phase-noisy splash class (cold ref
    # recording over-detects its last change vs the warm impl recording), so the
    # arc is re-verdicted below against a live ref-vs-refcal noise floor. The
    # one-side-no-motion anti-bypass stays a hard fail there. Non-splash modes
    # and skip-record runs fold the arc fail into FAIL now (strict verdict).
    if [[ "$SPLASH_CAL_ELIGIBLE" -eq 0 ]]; then
      printf '%s\n' "$ARC_VERDICT_OUTPUT"
      FAIL=$((FAIL + 1))
    else
      printf '%s\n' "$ARC_VERDICT_OUTPUT" \
        | sed 's/  ❌ arc timing:/  ⚠ provisional arc timing:/'
    fi
  fi
  # Modified by IMSsensory (fork): latka 92 (IMSsensory) - strict last changes back
  # for every consumer after the arc verdict (receipts, retry, noise arc).
  if [ -n "$L92_SAVED_LC" ]; then
    read -r REF_LC IMPL_LC <<< "$L92_SAVED_LC"
  fi
  # fork patch 58 (IMSsensory): a residue-dominated selector hover keeps firing
  # change points after it settled, so its strict arc ends at a random lull.
  # Re-measure it as a settling time on the target-local delta amplitude. This
  # is PROVISIONAL: FAIL and ARC_VERDICT_FAIL stay set and only the temporal-mean
  # parity tier (fork patch 55) may clear them. Splash keeps its calibration.
  ARC_NOISE_PROVISIONAL=0
  rm -f "$OUT_DIR/target-noise-arc.json"
  if [[ "$ARC_VERDICT_FAIL" -eq 1 && "$SPLASH_CAL_ELIGIBLE" -eq 0 \
        && -n "$TARGET_ROI_SELECTOR" && "$ACTION" != "splash" ]]; then
    if target_noise_arc_verdict \
        "$COMPARE_REF_FRAMES" "$REF_FC" "$REF_LC" \
        "$COMPARE_IMPL_FRAMES" "$IMPL_FC" "$IMPL_LC" \
        "$VIDEO_COMPARE_ARC_DELTA" "$TARGET_ROI_PADDING" \
        "$OUT_DIR/target-noise-arc.json"; then
      ARC_NOISE_PROVISIONAL=1
      echo "  ⚠ noise-level arc timing (fork patch 58): strict arc fail deferred to the temporal-mean parity tier"
    fi
  fi

  # Phase-jitter allowance (specific regression fix b): two INDEPENDENT recordings of even
  # an identical page sample fast motion at sub-frame phase offsets — measured:
  # self-compare of the same site failed 15-30 mid-flight frames per run. On a
  # failing frame, _best_frame_ssim retries against the neighboring ±N frames
  # (default 1 — 16-33ms) and keeps the best SSIM. This is jitter compensation,
  # NOT tolerance widening: the SSIM threshold is unchanged, a real
  # easing/duration defect diverges for many consecutive frames far beyond ±1,
  # and the arc-timing verdict is computed before this loop and unaffected.
  JITTER_FRAMES="${UI_CLONE_VMC_JITTER_FRAMES:-1}"
  # Splash records the full impl-vs-ref SSIM series (every compared frame, pass
  # or fail) so the distribution calibration can compare it against a live
  # ref-vs-ref series. Non-splash modes leave SPLASH_SERIES empty (no series).
  SPLASH_SERIES=""
  if [[ "$ACTION" == "splash" ]]; then
    SPLASH_SERIES="$OUT_DIR/diff-frames/splash-ssim-impl.txt"
    : > "$SPLASH_SERIES"
  fi
  TARGET_RAW_SERIES=""
  if [[ -n "$TARGET_ROI_SELECTOR" ]]; then
    TARGET_RAW_SERIES="$OUT_DIR/diff-frames/target-raw-ssim.txt"
    : > "$TARGET_RAW_SERIES"
  fi
  for k in $(seq 1 "$ALIGNED_COUNT"); do
    i=$(printf "%06d" "$k")
    REF_FRAME=$(printf "$COMPARE_REF_FRAMES/f-%06d.png" $((k + REF_OFF)))
    IMPL_FRAME=$(printf "$COMPARE_IMPL_FRAMES/f-%06d.png" $((k + IMPL_OFF)))

    if [[ ! -f "$REF_FRAME" ]] || [[ ! -f "$IMPL_FRAME" ]]; then
      continue
    fi

    SSIM=$(_best_frame_ssim "$REF_FRAME" "$COMPARE_IMPL_FRAMES" $((k + IMPL_OFF)) "$JITTER_FRAMES" "$SSIM_THRESHOLD")
    [[ -z "$SSIM" ]] && continue
    [[ -n "$SPLASH_SERIES" ]] && printf '%s\n' "$SSIM" >> "$SPLASH_SERIES"
    [[ -n "$TARGET_RAW_SERIES" ]] && printf '%s\n' "$SSIM" >> "$TARGET_RAW_SERIES"

    IS_PASS=$(awk -v a="$SSIM" -v b="$SSIM_THRESHOLD" 'BEGIN{print (a+0 >= b+0) ? 1 : 0}')

    if [[ "$IS_PASS" -eq 1 ]]; then
      PASS=$((PASS + 1))
    else
      FAIL=$((FAIL + 1))
      PIXEL_FAIL=$((PIXEL_FAIL + 1))
      compare -metric AE "$REF_FRAME" "$IMPL_FRAME" "$OUT_DIR/diff-frames/f-${i}.png" 2>/dev/null || true
      RESULTS="${RESULTS}| f-${i} | ${SSIM} | ❌ |\n"
    fi
  done

  # Loop-10 fix (c): a comparison that produced ZERO measurement rows
  # (dispatcher timeout truncation, negative aligned window from offsets
  # beyond the frame totals) must be a hard error — falling through to
  # "ALL PASS" on nothing measured is the empty-success failure mode.
  if [ $((PASS + PIXEL_FAIL)) -eq 0 ]; then
    echo -e "${RED}ERROR: comparison produced 0 measurement rows (aligned window ${ALIGNED_COUNT}) — check did not actually run${NC}"
    exit 2
  fi

  # Target-local background-color deltas can differ only at subpixel glyph
  # edges after WebM encoding even when the computed hover styles and temporal
  # arc match exactly. Keep the raw SSIM verdict first. Only when every raw row
  # is within a narrow band below the unchanged threshold, the arc already
  # passed, and ref/impl target dimensions agree within 1px, retry the same
  # aligned series with a 0.3px low-pass. This is reported separately so a
  # rescued anti-aliasing case never looks like an ordinary raw PASS.
  if [[ -n "$TARGET_ROI_SELECTOR" && "$PIXEL_FAIL" -gt 0 \
        && -s "$TARGET_RAW_SERIES" ]]; then
    TARGET_DIMENSIONS_CLOSE=$(target_dimensions_close)
    TARGET_AA_FLOOR=$(awk \
      -v threshold="$SSIM_THRESHOLD" \
      -v band="$VIDEO_COMPARE_TARGET_AA_RESCUE_BAND" \
      'BEGIN { print threshold - band }')
    TARGET_RAW_ROWS=$(wc -l < "$TARGET_RAW_SERIES" | tr -d ' ')
    TARGET_RAW_BELOW_FLOOR=$(awk -v floor="$TARGET_AA_FLOOR" \
      '$1 + 0 < floor + 0 { count++ } END { print count + 0 }' \
      "$TARGET_RAW_SERIES")
    if [[ "$ARC_VERDICT_FAIL" -eq 0 \
          && "$TARGET_DIMENSIONS_CLOSE" -eq 1 \
          && "$TARGET_RAW_ROWS" -gt 0 \
          && "$TARGET_RAW_BELOW_FLOOR" -eq 0 ]]; then
      TARGET_FILTERED_REF="$OUT_DIR/ref-delta-aa-frames"
      TARGET_FILTERED_IMPL="$OUT_DIR/impl-delta-aa-frames"
      TARGET_FILTERED_SERIES="$OUT_DIR/diff-frames/target-aa-ssim.txt"
      if build_target_roi_delta_frames \
          "$OUT_DIR/ref-frames" "$TARGET_FILTERED_REF" \
          "$VIDEO_COMPARE_TARGET_DELTA_BLUR" \
          "$TARGET_REF_DELTA_BASELINE_FRAME" \
        && build_target_roi_delta_frames \
          "$OUT_DIR/impl-frames" "$TARGET_FILTERED_IMPL" \
          "$VIDEO_COMPARE_TARGET_DELTA_BLUR" \
          "$TARGET_IMPL_DELTA_BASELINE_FRAME"; then
        compute_ssim_series \
          "$TARGET_FILTERED_REF" "$REF_OFF" \
          "$TARGET_FILTERED_IMPL" "$IMPL_OFF" \
          "$ALIGNED_COUNT" "$JITTER_FRAMES" "$SSIM_THRESHOLD" \
          > "$TARGET_FILTERED_SERIES"
        TARGET_FILTERED_ROWS=$(wc -l < "$TARGET_FILTERED_SERIES" | tr -d ' ')
        TARGET_FILTERED_FAIL=$(awk -v threshold="$SSIM_THRESHOLD" \
          '$1 + 0 < threshold + 0 { count++ } END { print count + 0 }' \
          "$TARGET_FILTERED_SERIES")
        if [[ "$TARGET_FILTERED_ROWS" -eq "$TARGET_RAW_ROWS" \
              && "$TARGET_FILTERED_FAIL" -eq 0 ]]; then
          TARGET_RAW_FAIL="$PIXEL_FAIL"
          TARGET_RAW_MIN=$(awk 'NR == 1 || $1 + 0 < min { min = $1 } END { print min }' "$TARGET_RAW_SERIES")
          TARGET_FILTERED_MIN=$(awk 'NR == 1 || $1 + 0 < min { min = $1 } END { print min }' "$TARGET_FILTERED_SERIES")
          PASS="$TARGET_RAW_ROWS"
          FAIL=$((FAIL - PIXEL_FAIL))
          PIXEL_FAIL=0
          RESULTS="| target-aa-filter | pass-by-target-aa-filter (raw min ${TARGET_RAW_MIN}; 0x${VIDEO_COMPARE_TARGET_DELTA_BLUR} min ${TARGET_FILTERED_MIN}) | ✅ |\n"
          python3 -c '
import json
import sys

(
    out,
    selector,
    threshold,
    floor,
    blur,
    raw_min,
    filtered_min,
    raw_failures,
    rows,
    ref_arc,
    impl_arc,
) = sys.argv[1:]
payload = {
    "schemaVersion": 1,
    "status": "pass-by-target-aa-filter",
    "selector": selector,
    "threshold": float(threshold),
    "rawFloor": float(floor),
    "blurSigma": float(blur),
    "rawMinSsim": float(raw_min),
    "filteredMinSsim": float(filtered_min),
    "rawFailures": int(raw_failures),
    "rows": int(rows),
    "arcFrames": {"ref": int(ref_arc), "impl": int(impl_arc)},
}
with open(out, "w", encoding="utf-8") as handle:
    json.dump(payload, handle, indent=2)
    handle.write("\n")
' \
            "$OUT_DIR/target-aa-filter.json" \
            "$TARGET_ROI_SELECTOR" \
            "$SSIM_THRESHOLD" \
            "$TARGET_AA_FLOOR" \
            "$VIDEO_COMPARE_TARGET_DELTA_BLUR" \
            "$TARGET_RAW_MIN" \
            "$TARGET_FILTERED_MIN" \
            "$TARGET_RAW_FAIL" \
            "$TARGET_RAW_ROWS" \
            "$((REF_LC - REF_FC))" \
            "$((IMPL_LC - IMPL_FC))"
          echo -e "${GREEN}  ✓ target AA rescue: raw min ${TARGET_RAW_MIN}, filtered min ${TARGET_FILTERED_MIN} — pass-by-target-aa-filter${NC}"
        fi
      fi
    fi

    # Static foreground compression residue can survive target-local baseline
    # subtraction as low-amplitude pixels that repeat after the hover settles.
    # Compare a material-delta view only after the raw selector delta failed and
    # arc timing already passed. The mask is the UNION of ref/impl material
    # deltas, so a reference-only icon/text motion stays visible as a mismatch.
    if [[ "$TARGET_DIMENSIONS_CLOSE" -eq 1 \
          && "$PIXEL_FAIL" -gt 0 \
          && "$TARGET_RAW_ROWS" -gt 0 ]]; then
      TARGET_MATERIAL_REF="$OUT_DIR/ref-delta-material-frames"
      TARGET_MATERIAL_IMPL="$OUT_DIR/impl-delta-material-frames"
      TARGET_MATERIAL_SERIES="$OUT_DIR/diff-frames/target-material-ssim.txt"
      if build_target_roi_material_delta_frames \
          "$COMPARE_REF_FRAMES" "$COMPARE_IMPL_FRAMES" \
          "$TARGET_MATERIAL_REF" "$TARGET_MATERIAL_IMPL" \
          "$VIDEO_COMPARE_TARGET_STATIC_NOISE_THRESHOLD" \
          "$REF_OFF" "$IMPL_OFF" "$ALIGNED_COUNT"; then
        compute_ssim_series \
          "$TARGET_MATERIAL_REF" "$REF_OFF" \
          "$TARGET_MATERIAL_IMPL" "$IMPL_OFF" \
          "$ALIGNED_COUNT" "$JITTER_FRAMES" "$SSIM_THRESHOLD" \
          > "$TARGET_MATERIAL_SERIES"
        TARGET_MATERIAL_ROWS=$(wc -l < "$TARGET_MATERIAL_SERIES" | tr -d ' ')
        TARGET_MATERIAL_FAIL=$(awk -v threshold="$SSIM_THRESHOLD" \
          '$1 + 0 < threshold + 0 { count++ } END { print count + 0 }' \
          "$TARGET_MATERIAL_SERIES")
        ACTUAL_SSIM_ROWS=$((PASS + PIXEL_FAIL))
        MATERIAL_RESCUE_ELIGIBLE=0
        if [[ "$ARC_VERDICT_FAIL" -eq 0 \
              && "$TARGET_MATERIAL_ROWS" -eq "$TARGET_RAW_ROWS" \
              && "$TARGET_MATERIAL_FAIL" -eq 0 ]]; then
          MATERIAL_RESCUE_ELIGIBLE=1
        elif [[ "$ARC_VERDICT_FAIL" -eq 1 ]] \
          && target_material_rescue_eligible \
              "$TARGET_ROI_SELECTOR" \
              "$SSIM_THRESHOLD" \
              "$ACTUAL_SSIM_ROWS" \
              "$TARGET_RAW_ROWS" \
              "$TARGET_MATERIAL_ROWS" \
              "$TARGET_MATERIAL_FAIL" \
              "$REF_FC" "$REF_LC_RAW" \
              "$IMPL_FC" "$IMPL_LC_RAW"; then
          MATERIAL_RESCUE_ELIGIBLE=1
        fi
        if [[ "$MATERIAL_RESCUE_ELIGIBLE" -eq 1 ]]; then
          TARGET_RAW_FAIL="$PIXEL_FAIL"
          TARGET_RAW_MIN=$(awk 'NR == 1 || $1 + 0 < min { min = $1 } END { print min }' "$TARGET_RAW_SERIES")
          TARGET_MATERIAL_MIN=$(awk 'NR == 1 || $1 + 0 < min { min = $1 } END { print min }' "$TARGET_MATERIAL_SERIES")
          PASS="$TARGET_RAW_ROWS"
          FAIL=$((FAIL - PIXEL_FAIL))
          PIXEL_FAIL=0
          if [[ "$ARC_VERDICT_FAIL" -eq 1 ]]; then
            FAIL=$((FAIL - 1))
            ARC_VERDICT_FAIL=0
          fi
          RESULTS="| target-static-foreground-filter | pass-by-target-static-foreground-filter (raw min ${TARGET_RAW_MIN}; material min ${TARGET_MATERIAL_MIN}) | ✅ |\n"
          python3 -c '
import json
import sys

(
    out,
    selector,
    threshold,
    material_threshold,
    raw_min,
    filtered_min,
    raw_failures,
    rows,
    ref_arc,
    impl_arc,
) = sys.argv[1:]
payload = {
    "schemaVersion": 1,
    "status": "pass-by-target-static-foreground-filter",
    "selector": selector,
    "threshold": float(threshold),
    "materialThreshold": material_threshold,
    "rawMinSsim": float(raw_min),
    "filteredMinSsim": float(filtered_min),
    "rawFailures": int(raw_failures),
    "rows": int(rows),
    "arcFrames": {"ref": int(ref_arc), "impl": int(impl_arc)},
    "dimensionsClose": True,
}
with open(out, "w", encoding="utf-8") as handle:
    json.dump(payload, handle, indent=2)
    handle.write("\n")
' \
            "$OUT_DIR/target-static-foreground-filter.json" \
            "$TARGET_ROI_SELECTOR" \
            "$SSIM_THRESHOLD" \
            "$VIDEO_COMPARE_TARGET_STATIC_NOISE_THRESHOLD" \
            "$TARGET_RAW_MIN" \
            "$TARGET_MATERIAL_MIN" \
            "$TARGET_RAW_FAIL" \
            "$TARGET_RAW_ROWS" \
            "$((REF_LC - REF_FC))" \
            "$((IMPL_LC - IMPL_FC))"
          echo -e "${GREEN}  ✓ target static foreground filter: raw min ${TARGET_RAW_MIN}, material min ${TARGET_MATERIAL_MIN} — pass-by-target-static-foreground-filter${NC}"
        fi

        # Modified by IMSsensory (fork): temporal-mean material-delta parity.
        # Last tier. The author's raw delta verdict stays the default and this
        # runs only after BOTH the raw verdict and the per-frame material filter
        # above have failed, so nothing that already passes changes behaviour.
        # A hover whose painted amplitude is below the per-frame WebM residue
        # (see VIDEO_COMPARE_TARGET_MEAN_DELTA_* for the measurement) cannot be
        # judged frame by frame: the residue is what the per-frame SSIM scores.
        # Averaging the SAME aligned material-delta pairs over time cancels the
        # residue, which is independent between the two recordings, and keeps
        # the hover paint, which is not. The threshold is untouched; only the
        # signal-to-noise ratio of the compared images changes.
        # Anti-bypass, all required: the arc verdict must already have passed
        # strictly (a different timeline stays a FAIL), target dimensions must
        # agree, every aligned row must be present on both sides and number at
        # least ${VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_FRAMES}, BOTH averaged
        # images must peak at or above
        # ${VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_PEAK} of 255 (an implementation
        # that paints no hover averages to black and is rejected here), the two
        # averaged energies must agree within
        # ${VIDEO_COMPARE_TARGET_MEAN_DELTA_ENERGY_RATIO}, and the averaged SSIM
        # must still clear the unchanged $SSIM_THRESHOLD (a hover painted in
        # different pixels is rejected). Reported under its own status in
        # result.txt and in its own sidecar, never as an ordinary raw PASS.
        # fork patch 58 (IMSsensory): a provisional noise-level arc also opens this
        # tier; nothing else does, and the arc FAIL stands unless this tier passes.
        # fork patch 59 (IMSsensory): residue is pervasive (es15: 262 of 262 rows
        # below threshold); raw failures confined to the capture-onset window and
        # followed by passing rows are the author's capture-phase signature. The
        # author's helper classifies the raw series at the window the capture-phase
        # block below applies; on exit 0 this tier is not attempted and that block
        # decides (receipt or FAIL). Narrows only.
        # Modified by IMSsensory (fork): latka 64 - that window comes from
        # capture_retry_window_seconds, the author's computation shared with the
        # block. A fixed 0.5s here was wider than the block's 0.3s floor whenever
        # the arcs were not duration-compatible (Codex VA4: arcs 24/32 frames at
        # 60fps, failures ending in rows 19-30 skipped this tier and got no receipt).
        TARGET_MEAN_ONSET_CONFINED=0
        if [[ "$PIXEL_FAIL" -gt 0 \
              && -n "${TARGET_RAW_SERIES:-}" \
              && -s "${TARGET_RAW_SERIES:-/dev/null}" \
              && -f "$CAPTURE_RETRY_HELPER" ]] \
           && capture_retry_window_seconds \
           && python3 "$CAPTURE_RETRY_HELPER" \
                "$TARGET_RAW_SERIES" "$SSIM_THRESHOLD" "$FPS" \
                "$CAPTURE_RETRY_WINDOW_SECONDS" /dev/null \
                "$TARGET_ROI_SELECTOR" >/dev/null 2>&1; then
          TARGET_MEAN_ONSET_CONFINED=1
          echo "  note: temporal-mean delta parity not attempted (fork patch 59): every raw failure sits in the capture-onset window — capture-phase evidence, not residue"
        fi
        if [[ "$PIXEL_FAIL" -gt 0 \
              && "$TARGET_MEAN_ONSET_CONFINED" -eq 0 \
              && ( "$ARC_VERDICT_FAIL" -eq 0 || "${ARC_NOISE_PROVISIONAL:-0}" -eq 1 ) \
              && "$TARGET_DIMENSIONS_CLOSE" -eq 1 \
              && "$TARGET_MATERIAL_ROWS" -gt 0 \
              && "$TARGET_MATERIAL_ROWS" -eq "$TARGET_RAW_ROWS" ]]; then
          TARGET_MEAN_REF_IMAGE="$OUT_DIR/ref-delta-mean.png"
          TARGET_MEAN_IMPL_IMAGE="$OUT_DIR/impl-delta-mean.png"
          TARGET_MEAN_STATS="$OUT_DIR/diff-frames/target-mean-delta-stats.tsv"
          # Modified by IMSsensory (fork): latka 64 - per-window carriers (Codex VA1).
          TARGET_MEAN_WINDOWS_DIR="$OUT_DIR/diff-frames/target-mean-delta-windows"
          if python3 - \
              "$TARGET_MATERIAL_REF" "$REF_OFF" \
              "$TARGET_MATERIAL_IMPL" "$IMPL_OFF" \
              "$ALIGNED_COUNT" \
              "$TARGET_MEAN_REF_IMAGE" "$TARGET_MEAN_IMPL_IMAGE" \
              "$VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_FRAMES" \
              "$TARGET_MEAN_WINDOWS_DIR" \
              > "$TARGET_MEAN_STATS" <<'PY'
import sys
from pathlib import Path

import numpy as np
from PIL import Image

(
    ref_dir,
    ref_offset,
    impl_dir,
    impl_offset,
    aligned_count,
    ref_out,
    impl_out,
    min_frames,
    windows_dir,
) = sys.argv[1:]
try:
    ref_offset = int(ref_offset)
    impl_offset = int(impl_offset)
    aligned_count = int(aligned_count)
    min_frames = int(min_frames)
except ValueError:
    raise SystemExit(1)
if aligned_count < 1 or ref_offset < 0 or impl_offset < 0 or min_frames < 1:
    raise SystemExit(1)
pairs = []
for k in range(1, aligned_count + 1):
    ref_path = Path(ref_dir) / ("f-%06d.png" % (k + ref_offset))
    impl_path = Path(impl_dir) / ("f-%06d.png" % (k + impl_offset))
    if not ref_path.is_file() or not impl_path.is_file():
        continue
    pairs.append((ref_path, impl_path))
rows = len(pairs)
if rows < 1:
    raise SystemExit(1)
# Modified by IMSsensory (fork): latka 64 - contiguous temporal windows of about
# min_frames rows each, never fewer than two (Codex VA1). The whole-series sums
# accumulate in the same row order as before, so the full mean is unchanged.
window_count = min(rows, max(2, rows // min_frames))
bounds = [w * rows // window_count for w in range(window_count + 1)]
ref_total = None
impl_total = None
windows = []
for w in range(window_count):
    ref_window = None
    impl_window = None
    for ref_path, impl_path in pairs[bounds[w] : bounds[w + 1]]:
        ref_frame = np.asarray(Image.open(ref_path).convert("L"), dtype=np.float64)
        impl_frame = np.asarray(Image.open(impl_path).convert("L"), dtype=np.float64)
        if ref_frame.shape != impl_frame.shape:
            raise SystemExit(1)
        ref_total = ref_frame if ref_total is None else ref_total + ref_frame
        impl_total = impl_frame if impl_total is None else impl_total + impl_frame
        ref_window = ref_frame if ref_window is None else ref_window + ref_frame
        impl_window = impl_frame if impl_window is None else impl_window + impl_frame
    windows.append((ref_window, impl_window, bounds[w + 1] - bounds[w]))
if ref_total is None or impl_total is None:
    raise SystemExit(1)
ref_mean = ref_total / rows
impl_mean = impl_total / rows
# 16-bit carriers on purpose: the averaged amplitude is a fraction of one 8-bit
# level (measured 0.92 of 255), so an 8-bit round-trip would quantize away the
# very signal being compared. The same x256 carrier gain is applied to both
# sides, so it cannot move the parity verdict in either direction.
for array, out_path in ((ref_mean, ref_out), (impl_mean, impl_out)):
    carrier = np.clip(np.rint(array * 256.0), 0, 65535).astype(np.uint16)
    Image.fromarray(carrier).save(out_path)
# Modified by IMSsensory (fork): latka 64 - one carrier pair per temporal window,
# same x256 16-bit carrier, listed in windows.tsv for the bash SSIM loop.
windows_path = Path(windows_dir)
windows_path.mkdir(parents=True, exist_ok=True)
window_lines = []
for index, (ref_window, impl_window, count) in enumerate(windows, start=1):
    ref_window_out = windows_path / ("ref-w%02d.png" % index)
    impl_window_out = windows_path / ("impl-w%02d.png" % index)
    for array, out_path in (
        (ref_window / count, ref_window_out),
        (impl_window / count, impl_window_out),
    ):
        carrier = np.clip(np.rint(array * 256.0), 0, 65535).astype(np.uint16)
        Image.fromarray(carrier).save(out_path)
    window_lines.append(
        "\t".join(
            [
                str(index),
                str(bounds[index - 1] + 1),
                str(bounds[index]),
                str(count),
                str(ref_window_out),
                str(impl_window_out),
            ]
        )
    )
(windows_path / "windows.tsv").write_text("\n".join(window_lines) + "\n", encoding="utf-8")
# Modified by IMSsensory (fork): latka 73 - sliding temporal windows (Codex VA2).
# A grid window mean is blind to the order INSIDE that window: reversing every
# window separately keeps every window sum (es20 `a`: 256 of 262 rows moved,
# window min ssim 0.968787 unchanged, tier passed). Every contiguous run of
# slide_length rows, stride one row, is averaged too. slide_length is about half
# the shortest grid window and never equal to it: for a linear ramp a per-window
# reversal keeps all sliding sums of the grid length as well.
shortest = min(bounds[w + 1] - bounds[w] for w in range(window_count))
slide_length = max(1, min(shortest, (shortest + 3) // 2))
slide_lines = []
ref_run = []
impl_run = []
ref_sum = None
impl_sum = None
for position, (ref_path, impl_path) in enumerate(pairs):
    ref_frame = np.asarray(Image.open(ref_path).convert("L"), dtype=np.float64)
    impl_frame = np.asarray(Image.open(impl_path).convert("L"), dtype=np.float64)
    ref_run.append(ref_frame)
    impl_run.append(impl_frame)
    ref_sum = ref_frame.copy() if ref_sum is None else ref_sum + ref_frame
    impl_sum = impl_frame.copy() if impl_sum is None else impl_sum + impl_frame
    if len(ref_run) > slide_length:
        ref_sum = ref_sum - ref_run.pop(0)
        impl_sum = impl_sum - impl_run.pop(0)
    if len(ref_run) < slide_length:
        continue
    index = len(slide_lines) + 1
    ref_slide_out = windows_path / ("ref-s%04d.png" % index)
    impl_slide_out = windows_path / ("impl-s%04d.png" % index)
    for array, out_path in (
        (ref_sum / slide_length, ref_slide_out),
        (impl_sum / slide_length, impl_slide_out),
    ):
        carrier = np.clip(np.rint(array * 256.0), 0, 65535).astype(np.uint16)
        Image.fromarray(carrier).save(out_path)
    slide_lines.append(
        "\t".join(
            [
                str(index),
                str(position - slide_length + 2),
                str(position + 1),
                str(slide_length),
                str(ref_slide_out),
                str(impl_slide_out),
            ]
        )
    )
(windows_path / "slides.tsv").write_text("\n".join(slide_lines) + "\n", encoding="utf-8")
print(
    "\t".join(
        [
            str(rows),
            "%.6f" % ref_mean.mean(),
            "%.6f" % impl_mean.mean(),
            "%.6f" % ref_mean.max(),
            "%.6f" % impl_mean.max(),
        ]
    )
)
PY
          then
            TARGET_MEAN_ROWS=""
            TARGET_MEAN_REF_AMP=""
            TARGET_MEAN_IMPL_AMP=""
            TARGET_MEAN_REF_PEAK=""
            TARGET_MEAN_IMPL_PEAK=""
            IFS=$'\t' read -r TARGET_MEAN_ROWS TARGET_MEAN_REF_AMP \
              TARGET_MEAN_IMPL_AMP TARGET_MEAN_REF_PEAK TARGET_MEAN_IMPL_PEAK \
              < "$TARGET_MEAN_STATS"
            TARGET_MEAN_ENERGY_RATIO=$(awk \
              -v ref_amp="$TARGET_MEAN_REF_AMP" \
              -v impl_amp="$TARGET_MEAN_IMPL_AMP" '
              BEGIN {
                if (ref_amp + 0 <= 0 || impl_amp + 0 <= 0) { print "0"; exit }
                low = (ref_amp + 0 < impl_amp + 0) ? ref_amp + 0 : impl_amp + 0
                high = (ref_amp + 0 < impl_amp + 0) ? impl_amp + 0 : ref_amp + 0
                printf "%.6f", low / high
              }')
            # Same estimator as every other row in this comparison.
            # Modified by IMSsensory (fork): latka 83 (IMSsensory) - ffmpeg must not read the caller's stdin.
            TARGET_MEAN_SSIM=$(ffmpeg -nostdin -i "$TARGET_MEAN_REF_IMAGE" \
              -i "$TARGET_MEAN_IMPL_IMAGE" -lavfi "ssim" -f null - 2>&1 \
              | grep -oE 'All:[0-9.]+' | cut -d: -f2 || echo "0")
            [[ -z "$TARGET_MEAN_SSIM" ]] && TARGET_MEAN_SSIM="0"
            # Modified by IMSsensory (fork): latka 64 - temporal order (Codex VA1).
            # The whole-series mean is blind to WHEN each paint happened: the same
            # frames reversed or shuffled average to the same image (measured on
            # es20 `a`, 262 rows: reversed and shuffled impl both give mean-delta
            # ssim 0.985841 and pass). Each contiguous window of about
            # ${VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_FRAMES} rows, at least two
            # windows, must clear the same unchanged $SSIM_THRESHOLD as well.
            # Measured on es20: aligned min 0.968787 over 8 windows; reversed
            # impl 0.837170; shuffled impl 0.797915.
            TARGET_MEAN_WINDOWS="0"
            TARGET_MEAN_WINDOW_MIN_SSIM="0"
            IFS=$'\t' read -r TARGET_MEAN_WINDOWS TARGET_MEAN_WINDOW_MIN_SSIM \
              <<< "$(target_mean_delta_window_min_ssim "$TARGET_MEAN_WINDOWS_DIR/windows.tsv")"
            # Modified by IMSsensory (fork): latka 73 - order inside each window
            # (Codex VA2). Every contiguous run of about half a window, stride one
            # row, must clear the same unchanged $SSIM_THRESHOLD as well. Measured
            # on es20 `a`: aligned min 0.961466 over 246 slides; impl reversed
            # inside each grid window 0.831466 (the grid windows alone: 0.968787).
            TARGET_MEAN_SLIDES="0"
            TARGET_MEAN_SLIDE_MIN_SSIM="0"
            IFS=$'\t' read -r TARGET_MEAN_SLIDES TARGET_MEAN_SLIDE_MIN_SSIM \
              <<< "$(target_mean_delta_window_min_ssim "$TARGET_MEAN_WINDOWS_DIR/slides.tsv")"
            if [[ "$TARGET_MEAN_ROWS" =~ ^[0-9]+$ ]] \
               && [ "$TARGET_MEAN_ROWS" -eq "$TARGET_MATERIAL_ROWS" ] \
               && [ "$TARGET_MEAN_ROWS" -ge "$VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_FRAMES" ] \
               && awk -v ref_peak="$TARGET_MEAN_REF_PEAK" \
                      -v impl_peak="$TARGET_MEAN_IMPL_PEAK" \
                      -v floor="$VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_PEAK" \
                      'BEGIN { exit !(ref_peak + 0 >= floor + 0 && impl_peak + 0 >= floor + 0) }' \
               && awk -v ratio="$TARGET_MEAN_ENERGY_RATIO" \
                      -v band="$VIDEO_COMPARE_TARGET_MEAN_DELTA_ENERGY_RATIO" \
                      'BEGIN { exit !(ratio + 0 >= band + 0) }' \
               && awk -v ssim="$TARGET_MEAN_SSIM" -v threshold="$SSIM_THRESHOLD" \
                      'BEGIN { exit !(ssim + 0 >= threshold + 0) }' \
               && [[ "$TARGET_MEAN_WINDOWS" =~ ^[0-9]+$ ]] \
               && [ "$TARGET_MEAN_WINDOWS" -ge 2 ] \
               && awk -v ssim="$TARGET_MEAN_WINDOW_MIN_SSIM" -v threshold="$SSIM_THRESHOLD" \
                      'BEGIN { exit !(ssim + 0 >= threshold + 0) }' \
               && [[ "$TARGET_MEAN_SLIDES" =~ ^[0-9]+$ ]] \
               && [ "$TARGET_MEAN_SLIDES" -ge 1 ] \
               && awk -v ssim="$TARGET_MEAN_SLIDE_MIN_SSIM" -v threshold="$SSIM_THRESHOLD" \
                      'BEGIN { exit !(ssim + 0 >= threshold + 0) }'; then
              TARGET_RAW_FAIL="$PIXEL_FAIL"
              TARGET_RAW_MIN=$(awk 'NR == 1 || $1 + 0 < min { min = $1 } END { print min }' "$TARGET_RAW_SERIES")
              TARGET_MATERIAL_MIN=$(awk 'NR == 1 || $1 + 0 < min { min = $1 } END { print min }' "$TARGET_MATERIAL_SERIES")
              PASS="$TARGET_RAW_ROWS"
              FAIL=$((FAIL - PIXEL_FAIL))
              PIXEL_FAIL=0
              # fork patch 58 (IMSsensory): the parity pass confirms the provisional
              # noise-level arc; only now is the deferred arc FAIL withdrawn.
              if [[ "$ARC_VERDICT_FAIL" -eq 1 && "${ARC_NOISE_PROVISIONAL:-0}" -eq 1 ]]; then
                FAIL=$((FAIL - 1))
                ARC_VERDICT_FAIL=0
                echo "  ✓ noise-level arc timing (fork patch 58) confirmed by temporal-mean delta parity"
              fi
              RESULTS="| target-mean-delta-parity | pass-by-target-mean-delta-parity (raw min ${TARGET_RAW_MIN}; material min ${TARGET_MATERIAL_MIN}; mean-delta ssim ${TARGET_MEAN_SSIM} over ${TARGET_MEAN_ROWS} averaged rows; energy ratio ${TARGET_MEAN_ENERGY_RATIO}; window min ssim ${TARGET_MEAN_WINDOW_MIN_SSIM} over ${TARGET_MEAN_WINDOWS} windows; sliding min ssim ${TARGET_MEAN_SLIDE_MIN_SSIM} over ${TARGET_MEAN_SLIDES} slides) | ✅ |\n"
              # Modified by IMSsensory (fork): latka 73 - the result line, the
              # sidecar and the decline note carry the sliding count and min ssim.
              # Modified by IMSsensory (fork): latka 64 - the result line above and
              # the sidecar below carry the window count and the window min ssim.
              python3 -c '
import json
import sys

(
    out,
    selector,
    threshold,
    material_threshold,
    raw_min,
    material_min,
    mean_ssim,
    energy_ratio,
    energy_ratio_floor,
    ref_amplitude,
    impl_amplitude,
    ref_peak,
    impl_peak,
    peak_floor,
    raw_failures,
    rows,
    min_rows,
    ref_arc,
    impl_arc,
    window_count,
    window_min_ssim,
    slide_count,
    slide_min_ssim,
) = sys.argv[1:]
payload = {
    "schemaVersion": 1,
    "status": "pass-by-target-mean-delta-parity",
    "selector": selector,
    "threshold": float(threshold),
    "materialThreshold": material_threshold,
    "rawMinSsim": float(raw_min),
    "materialMinSsim": float(material_min),
    "meanDeltaSsim": float(mean_ssim),
    "meanDeltaAmplitude": {
        "ref": float(ref_amplitude),
        "impl": float(impl_amplitude),
    },
    "meanDeltaPeak": {
        "ref": float(ref_peak),
        "impl": float(impl_peak),
        "minPeak": float(peak_floor),
    },
    "energyRatio": float(energy_ratio),
    "energyRatioFloor": float(energy_ratio_floor),
    "rawFailures": int(raw_failures),
    "rows": int(rows),
    "minRows": int(min_rows),
    "arcFrames": {"ref": int(ref_arc), "impl": int(impl_arc)},
    "temporalWindows": {
        "count": int(window_count),
        "minSsim": float(window_min_ssim),
        "slidingCount": int(slide_count),
        "slidingMinSsim": float(slide_min_ssim),
    },
    "dimensionsClose": True,
    "reason": (
        "per-frame target-local delta is residue-dominated for this hover "
        "amplitude; the time-averaged aligned material delta clears the "
        "unchanged SSIM threshold with matching arc, peak and energy"
    ),
}
with open(out, "w", encoding="utf-8") as handle:
    json.dump(payload, handle, indent=2)
    handle.write("\n")
' \
                "$OUT_DIR/target-mean-delta-parity.json" \
                "$TARGET_ROI_SELECTOR" \
                "$SSIM_THRESHOLD" \
                "$VIDEO_COMPARE_TARGET_STATIC_NOISE_THRESHOLD" \
                "$TARGET_RAW_MIN" \
                "$TARGET_MATERIAL_MIN" \
                "$TARGET_MEAN_SSIM" \
                "$TARGET_MEAN_ENERGY_RATIO" \
                "$VIDEO_COMPARE_TARGET_MEAN_DELTA_ENERGY_RATIO" \
                "$TARGET_MEAN_REF_AMP" \
                "$TARGET_MEAN_IMPL_AMP" \
                "$TARGET_MEAN_REF_PEAK" \
                "$TARGET_MEAN_IMPL_PEAK" \
                "$VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_PEAK" \
                "$TARGET_RAW_FAIL" \
                "$TARGET_RAW_ROWS" \
                "$VIDEO_COMPARE_TARGET_MEAN_DELTA_MIN_FRAMES" \
                "$((REF_LC - REF_FC))" \
                "$((IMPL_LC - IMPL_FC))" \
                "$TARGET_MEAN_WINDOWS" \
                "$TARGET_MEAN_WINDOW_MIN_SSIM" \
                "$TARGET_MEAN_SLIDES" \
                "$TARGET_MEAN_SLIDE_MIN_SSIM"
              echo -e "${GREEN}  ✓ target temporal-mean delta parity: raw min ${TARGET_RAW_MIN}, material min ${TARGET_MATERIAL_MIN}, mean-delta ssim ${TARGET_MEAN_SSIM} over ${TARGET_MEAN_ROWS} averaged rows (peaks ref ${TARGET_MEAN_REF_PEAK} / impl ${TARGET_MEAN_IMPL_PEAK}, energy ratio ${TARGET_MEAN_ENERGY_RATIO}) — pass-by-target-mean-delta-parity${NC}"
            else
              # Modified by IMSsensory (fork): latka 64 - window min ssim in the note.
              echo "  note: temporal-mean delta parity declined (mean-delta ssim ${TARGET_MEAN_SSIM}, peaks ref ${TARGET_MEAN_REF_PEAK} / impl ${TARGET_MEAN_IMPL_PEAK}, energy ratio ${TARGET_MEAN_ENERGY_RATIO} over ${TARGET_MEAN_ROWS} averaged rows; window min ssim ${TARGET_MEAN_WINDOW_MIN_SSIM} over ${TARGET_MEAN_WINDOWS} windows; sliding min ssim ${TARGET_MEAN_SLIDE_MIN_SSIM} over ${TARGET_MEAN_SLIDES} slides) — raw delta verdict stands"
            fi
          fi
        fi
      fi
    fi
  fi

  # ── Splash distribution + arc calibration against a live refcal ──
  # The per-frame SSIM table AND the static arc-delta both false-fail phase-noisy
  # splashes (≈12fps continuous-motion intro) even ref-vs-ref: two independent
  # recordings land mid-flight frames at different phases (SSIM noise), and the
  # cold reference recording over-detects its last change vs the warm impl
  # recording (arc noise up to ~40 frames). A per-frame ref-vs-ref floor CANNOT
  # fix the SSIM (the phase is random per recording-pair, so ref-vs-refcal[k] and
  # impl-vs-ref[k] are uncorrelated), and a static arc max false-fails the cold/
  # warm asymmetry. Both are cured by ONE live measurement: record a third
  # reference (refcal) and require the impl to be no worse than this live
  # ref-vs-ref baseline — DISTRIBUTION for SSIM (stable p50 + p75, best of the
  # two reference recordings), NEARER-of-{ref,refcal} arc delta within the live
  # |ref−refcal| noise floor for timing. A capture that diverges from a
  # consistent baseline is re-recorded (bounded), not failed. Neither widens the
  # SSIM threshold (0.90) nor uses a baked constant.
  # Anti-cheat preserved: a wrong timeline fails the arc (matches neither ref
  # recording), a missing splash fails the one-side-no-motion hard rule, a
  # genuinely different splash has a materially worse SSIM distribution, and a
  # clean-splash site keeps the strict verdict (refcal only recorded when the
  # strict arc OR SSIM already failed; the comparator also requires a phase-noisy
  # ref-vs-ref baseline before downgrading SSIM).
  SSIM_FAIL=$PIXEL_FAIL
  ARC_CAL_OK=$((1 - ARC_VERDICT_FAIL))   # 1 = arc already passed strictly
  SSIM_CAL_OK=1; [[ "$SSIM_FAIL" -gt 0 ]] && SSIM_CAL_OK=0
  SUSPECT_IMPL_RECORDING=0
  if [[ "$SPLASH_CAL_ELIGIBLE" -eq 1 && -n "$SPLASH_SERIES" \
        && ( "$ARC_VERDICT_FAIL" -eq 1 || "$SSIM_FAIL" -gt 0 ) ]]; then
    ARC_STATIC_STATUS=$([[ "$ARC_VERDICT_FAIL" -eq 1 ]] \
      && echo outside-static-bound || echo within-static-bound)
    echo -e "${BOLD}▸ Splash strict comparison pending calibration (arc=${ARC_STATIC_STATUS}, ssimSubthresholdRows=${SSIM_FAIL}) — recording a live refcal baseline...${NC}"
    _VTC_REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
    mkdir -p "$OUT_DIR/refcal-video" "$OUT_DIR/refcal-frames"
    rm -f "$OUT_DIR/refcal-frames/"*.png 2>/dev/null || true
    if _splash_record "${SESSION}-refcal" "$ORIG_URL" "$OUT_DIR/refcal-video/raw.webm" refcal; then
      agent-browser --session "${SESSION}-refcal" close 2>/dev/null
      _extract_frames "$OUT_DIR/refcal-video/raw.webm" "$OUT_DIR/refcal-frames" refcal
      analyze_timing "$OUT_DIR/refcal-frames" "Refcal (calibration)"
      REFCAL_FC=$(cat "$OUT_DIR/refcal-frames/.first-change" 2>/dev/null || echo 1)
      REFCAL_LC=$(cat "$OUT_DIR/refcal-frames/.last-change" 2>/dev/null || echo 1)
      REFCAL_OFF=$((REFCAL_FC - 1))
      REFCAL_TOTAL=$(ls "$OUT_DIR/refcal-frames/"*.png 2>/dev/null | wc -l | tr -d ' ')

      # (1) ARC calibration: re-verdict the deferred arc fail against the live
      # ref-vs-refcal noise floor.
      if [[ "$ARC_VERDICT_FAIL" -eq 1 ]]; then
        if arc_calibrated_verdict \
             "$REF_FC" "$REF_LC_RAW" "$REF_TOTAL" \
             "$IMPL_FC" "$IMPL_LC_RAW" "$IMPL_TOTAL" \
             "$REFCAL_FC" "$REFCAL_LC" "$REFCAL_TOTAL" \
             "$VIDEO_COMPARE_ARC_DELTA" "$ARC_CAL_MARGIN"; then
          echo -e "${GREEN}  ✓ arc within the live ref-vs-ref noise floor — arc pass-by-calibration${NC}"
          ARC_CAL_OK=1
          RESULTS="${RESULTS}| arc-timing | pass-by-calibration (live ref-vs-ref arc noise floor) | ✅ |\n"
        else
          ARC_CAL_OK=0
        fi
      fi

      # (2) SSIM DISTRIBUTION calibration (p50 + p75, best-of-two references):
      # build S_ref (ref-vs-refcal) AND S_impl-vs-refcal, each aligned by its
      # own first-change. The impl is faithful if it matches EITHER reference
      # recording (ref/refcal are two valid captures of a phase-noisy splash).
      if [[ "$SSIM_FAIL" -gt 0 ]]; then
        REFCAL_ALIGNED=$(( REF_TOTAL - REF_OFF < REFCAL_TOTAL - REFCAL_OFF ? REF_TOTAL - REF_OFF : REFCAL_TOTAL - REFCAL_OFF ))
        REF_SERIES="$OUT_DIR/diff-frames/splash-ssim-ref.txt"
        compute_ssim_series "$OUT_DIR/ref-frames" "$REF_OFF" "$OUT_DIR/refcal-frames" "$REFCAL_OFF" "$REFCAL_ALIGNED" "$JITTER_FRAMES" "$SSIM_THRESHOLD" > "$REF_SERIES"
        IMPL_REFCAL_ALIGNED=$(( REFCAL_TOTAL - REFCAL_OFF < IMPL_TOTAL - IMPL_OFF ? REFCAL_TOTAL - REFCAL_OFF : IMPL_TOTAL - IMPL_OFF ))
        IMPL_REFCAL_SERIES="$OUT_DIR/diff-frames/splash-ssim-impl-refcal.txt"
        compute_ssim_series "$OUT_DIR/refcal-frames" "$REFCAL_OFF" "$OUT_DIR/impl-frames" "$IMPL_OFF" "$IMPL_REFCAL_ALIGNED" "$JITTER_FRAMES" "$SSIM_THRESHOLD" > "$IMPL_REFCAL_SERIES"
        DIST_JSON="$OUT_DIR/splash-distribution.json"
        if SSIM_THRESHOLD="$SSIM_THRESHOLD" PYTHONPATH="$_VTC_REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}" \
           python3 -m ui_clone.splash_distribution "$SPLASH_SERIES" "$REF_SERIES" "$IMPL_REFCAL_SERIES" > "$DIST_JSON" 2>/dev/null; then
          echo -e "${GREEN}  ✓ impl SSIM distribution within the live ref-vs-ref noise floor — pass-by-distribution${NC}"
          python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("\n".join("    "+r for r in d.get("reasons",[])))' "$DIST_JSON" 2>/dev/null || true
          RESULTS="${RESULTS}| distribution | pass-by-distribution (ref-vs-ref noise floor); see splash-distribution.json | ✅ |\n"
          SSIM_CAL_OK=1
        else
          echo -e "${RED}  ✗ impl SSIM distribution materially worse than ref-vs-ref (or baseline not phase-noisy) — strict FAIL stands${NC}"
          python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("    engaged="+str(d.get("engaged"))); print("\n".join("    "+r for r in d.get("reasons",[])))' "$DIST_JSON" 2>/dev/null || true
          SSIM_CAL_OK=0
          # Suspect impl recording: a CONSISTENT ref-vs-ref baseline but the impl
          # matches neither reference -> the impl CAPTURE is the outlier
          # (live-site load variance), flagged for a bounded re-record below.
          if python3 -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1])).get("suspect") else 1)' "$DIST_JSON" 2>/dev/null; then
            SUSPECT_IMPL_RECORDING=1
          fi
        fi
      fi
    else
      echo -e "${YELLOW}  ⚠ refcal recording failed — keeping the strict per-frame verdict${NC}"
      ARC_CAL_OK=$((1 - ARC_VERDICT_FAIL))
      SSIM_CAL_OK=1; [[ "$SSIM_FAIL" -gt 0 ]] && SSIM_CAL_OK=0
    fi

    # Recombine FAIL from the calibrated outcomes: arc contributes 1 if it
    # failed calibration, SSIM contributes its sub-threshold count if its
    # distribution failed. A clean calibration on both collapses FAIL to 0.
    FAIL=0
    [[ "$ARC_CAL_OK" -eq 0 ]] && FAIL=$((FAIL + 1))
    [[ "$SSIM_CAL_OK" -eq 0 ]] && FAIL=$((FAIL + SSIM_FAIL))
    PIXEL_FAIL=0
    [[ "$SSIM_CAL_OK" -eq 0 ]] && PIXEL_FAIL="$SSIM_FAIL"
    if [[ "$FAIL" -eq 0 ]]; then
      RESULTS="${RESULTS//| ❌ |/| ⚠ provisional strict SSIM (resolved by live calibration) |}"
    fi

    # Suspect impl recording (live-site load variance): the impl capture
    # diverges from a CONSISTENT ref-vs-ref baseline — an unreliable
    # MEASUREMENT, not a verdict. Re-record the whole comparison (bounded),
    # exactly like the truncation/anchor retries. A genuinely different impl
    # stays divergent across re-records and fails after the retries exhaust.
    SPLASH_RETRY="${UI_CLONE_VMC_SPLASH_RETRY:-0}"
    SPLASH_MAX_RETRY="${UI_CLONE_VMC_SPLASH_MAX_RETRY:-2}"
    if [[ "$FAIL" -gt 0 && "$SUSPECT_IMPL_RECORDING" -eq 1 && "$SPLASH_RETRY" -lt "$SPLASH_MAX_RETRY" ]]; then
      echo -e "${YELLOW}↻ impl recording diverges from a consistent ref-vs-ref baseline — unreliable capture, re-recording (attempt $((SPLASH_RETRY + 1))/${SPLASH_MAX_RETRY})${NC}"
      cleanup_browsers
      exec env UI_CLONE_VMC_SPLASH_RETRY=$((SPLASH_RETRY + 1)) bash "$0" "$SESSION" "$ORIG_URL" "$IMPL_URL" "$OUT_DIR" "$ACTION"
    fi
  fi
fi

# Selector capture-phase noise can be sparse after alignment when a 10fps
# source is duplicated to the canonical 60fps extraction cadence. Preserve
# exact raw evidence and allow one bounded fresh recording only when every
# failure falls inside the observed transition arc (capped at 0.5s) and stable
# passing rows follow it. The normal 0.3s window remains the floor; extending it
# to a longer measured arc handles 0.4s CSS transitions whose four source
# samples land at different phases on ref and impl. Later/interior failures
# remain divergence, and the hover wrapper still requires a fresh retry plus
# reference-self calibration before repeated cross-site failures can become a
# verdict.
# An independent arc mismatch does not promote the run to PASS: when the pixel
# receipt proves that every visible difference is confined to the same bounded
# capture-onset window, retain both arc measurements in the receipt and return
# UNMEASURABLE. The hover wrapper then compares two fresh reference captures;
# only a clean reference-self baseline can turn repeated cross-site failures
# into a hard divergence.
CAPTURE_RETRYABLE=0
if [[ -n "$TARGET_ROI_SELECTOR" \
      && "$PIXEL_FAIL" -gt 0 \
      && -n "${TARGET_RAW_SERIES:-}" \
      && -s "${TARGET_RAW_SERIES:-/dev/null}" \
      && -f "$CAPTURE_RETRY_HELPER" ]]; then
  ACTUAL_SSIM_ROWS=$((PASS + PIXEL_FAIL))
  TARGET_RAW_ROWS=$(awk '
    $1 ~ /^[0-9]+([.][0-9]+)?$/ { count++ }
    END { print count + 0 }
  ' "$TARGET_RAW_SERIES")
  EARLY_RECEIPT_STATUS=0
  if [ "$ACTUAL_SSIM_ROWS" -ne "$ALIGNED_COUNT" ] \
    || [ "$TARGET_RAW_ROWS" -ne "$ALIGNED_COUNT" ]; then
    EARLY_RECEIPT_STATUS=2
    RESULTS="${RESULTS}| capture-phase | not-retryable (sparse-ssim-series) | ❌ |\n"
  else
    # Modified by IMSsensory (fork): latka 64 - the window computation moved
    # verbatim into capture_retry_window_seconds (top of file) so the patch-59
    # tier guard classifies at the same window; same globals, same values.
    capture_retry_window_seconds
    python3 "$CAPTURE_RETRY_HELPER" \
    "$TARGET_RAW_SERIES" \
    "$SSIM_THRESHOLD" \
    "$FPS" \
    "$CAPTURE_RETRY_WINDOW_SECONDS" \
    "$OUT_DIR/capture-retry.json" \
    "$TARGET_ROI_SELECTOR" \
    --ref-first-change "$REF_FC" \
    --ref-last-change "$REF_LC_RAW" \
    --impl-first-change "$IMPL_FC" \
    --impl-last-change "$IMPL_LC_RAW" \
    --arc-max-delta "$VIDEO_COMPARE_ARC_DELTA" \
    || EARLY_RECEIPT_STATUS=$?
    if [[ "$EARLY_RECEIPT_STATUS" -eq 0 ]]; then
      bind_capture_retry_source_metadata "$OUT_DIR/capture-retry.json" || EARLY_RECEIPT_STATUS=2
    fi
  fi
  if [[ "$EARLY_RECEIPT_STATUS" -eq 0 ]]; then
    CAPTURE_RETRYABLE=1
    if [[ "${ARC_VERDICT_FAIL:-0}" -eq 1 ]]; then
      RESULTS="${RESULTS}| capture-phase | retryable-unmeasurable (early-window-capture-phase plus unstable arc); see capture-retry.json | ⚠ |\n"
    else
      RESULTS="${RESULTS}| capture-phase | retryable-unmeasurable (early-window-capture-phase); see capture-retry.json | ⚠ |\n"
    fi
  fi
fi

# A selector run whose pixels all passed but whose independently measured arc
# failed is likewise narrowly retryable capture jitter.
if [[ -n "$TARGET_ROI_SELECTOR" \
      && "${ARC_VERDICT_FAIL:-0}" -eq 1 \
      && "$PIXEL_FAIL" -eq 0 \
      && -n "${TARGET_RAW_SERIES:-}" \
      && -s "${TARGET_RAW_SERIES:-/dev/null}" ]]; then
  ACTUAL_SSIM_ROWS=$((PASS + PIXEL_FAIL))
  TARGET_RAW_ROWS=$(awk '
    $1 ~ /^[0-9]+([.][0-9]+)?$/ { count++ }
    END { print count + 0 }
  ' "$TARGET_RAW_SERIES")
  TARGET_RAW_FAILURES=$(awk -v threshold="$SSIM_THRESHOLD" '
    $1 ~ /^[0-9]+([.][0-9]+)?$/ && $1 + 0 < threshold + 0 { count++ }
    END { print count + 0 }
  ' "$TARGET_RAW_SERIES")
  TARGET_RAW_MIN=$(awk '
    $1 ~ /^[0-9]+([.][0-9]+)?$/ {
      if (!seen || $1 + 0 < min) min = $1
      seen = 1
    }
    END { if (seen) print min }
  ' "$TARGET_RAW_SERIES")
  if [[ "$TARGET_RAW_ROWS" -gt 0 \
        && "$TARGET_RAW_ROWS" -eq "$ACTUAL_SSIM_ROWS" \
        && "$TARGET_RAW_FAILURES" -eq 0 \
        && -n "$TARGET_RAW_MIN" ]] \
     && awk -v minimum="$TARGET_RAW_MIN" -v threshold="$SSIM_THRESHOLD" \
       'BEGIN { exit !(minimum + 0 >= threshold + 0) }'; then
    python3 -c '
import json
import sys

(
    out,
    selector,
    threshold,
    rows,
    failures,
    minimum,
    ref_first,
    ref_last,
    impl_first,
    impl_last,
    arc_max_delta,
) = sys.argv[1:]
ref_first_i = int(ref_first)
ref_last_i = int(ref_last)
impl_first_i = int(impl_first)
impl_last_i = int(impl_last)
ref_duration = max(0, ref_last_i - ref_first_i)
impl_duration = max(0, impl_last_i - impl_first_i)
delta = abs(ref_duration - impl_duration)
max_delta = int(arc_max_delta)
payload = {
    "schemaVersion": 1,
    "status": "retryable-unmeasurable",
    "reason": "arc-only-capture-jitter",
    "selector": selector,
    "threshold": float(threshold),
    "rows": int(rows),
    "failures": int(failures),
    "failureRows": [],
    "firstStablePassingRow": 1,
    "lastFailureRow": 0,
    "minSsim": float(minimum),
    "ref": {"firstChange": ref_first_i, "lastChange": ref_last_i},
    "impl": {"firstChange": impl_first_i, "lastChange": impl_last_i},
    "arc": {
        "ref": {
            "firstChange": ref_first_i,
            "lastChange": ref_last_i,
            "durationFrames": ref_duration,
        },
        "impl": {
            "firstChange": impl_first_i,
            "lastChange": impl_last_i,
            "durationFrames": impl_duration,
        },
        "deltaFrames": delta,
        "maxDeltaFrames": max_delta,
        "withinTolerance": delta <= max_delta,
    },
}
with open(out, "w", encoding="utf-8") as handle:
    json.dump(payload, handle, indent=2)
    handle.write("\n")
' \
      "$OUT_DIR/capture-retry.json" \
      "$TARGET_ROI_SELECTOR" \
      "$SSIM_THRESHOLD" \
      "$TARGET_RAW_ROWS" \
      "$TARGET_RAW_FAILURES" \
      "$TARGET_RAW_MIN" \
      "$REF_FC" \
      "$REF_LC" \
      "$IMPL_FC" \
      "$IMPL_LC" \
      "$VIDEO_COMPARE_ARC_DELTA"
    if bind_capture_retry_source_metadata "$OUT_DIR/capture-retry.json"; then
      CAPTURE_RETRYABLE=1
    else
      CAPTURE_RETRYABLE=0
    fi
    RESULTS="${RESULTS}| arc-timing | retryable-unmeasurable (arc-only-capture-jitter); see capture-retry.json | ⚠ |\n"
  fi
fi

# ── Phase 5: Output results ──
echo ""
echo -e "${BOLD}═══ Results ═══${NC}"
echo "Total frames compared: ${ALIGNED_COUNT:-$MIN_COUNT}"
echo -e "Pass: ${GREEN}${PASS}${NC}, Fail: ${RED}${FAIL}${NC}"
echo ""

if [[ "$FAIL" -gt 0 ]]; then
  echo "| Frame | SSIM | Status |"
  echo "|-------|------|--------|"
  echo -e "$RESULTS"
  echo ""
  echo "Diff images saved to: $OUT_DIR/diff-frames/"
  echo -e "${YELLOW}Investigate FAIL frames by reading diff images.${NC}"
fi

# Save results without a command-substitution heredoc. Large failure tables can
# fill Bash's internal heredoc pipe before `cat` starts reading it, deadlocking
# the comparison on macOS. A direct printf block has no intermediary pipe.
{
  printf '%s\n' \
    "Transition Compare Results" \
    "==========================" \
    "Original: $ORIG_URL" \
    "Implementation: $IMPL_URL" \
    "Action: $ACTION" \
    "Total frames: $MIN_COUNT" \
    "Pass: $PASS" \
    "Fail: $FAIL" \
    "Threshold: $SSIM_THRESHOLD" \
    ""
  printf '%b' "$RESULTS"
} > "$OUT_DIR/result.txt"

if [[ "$CAPTURE_RETRYABLE" -eq 1 ]]; then
  CAPTURE_RETRY_REASON=$(python3 -c '
import json
import sys
try:
    print(json.load(open(sys.argv[1], encoding="utf-8")).get("reason", "capture-jitter"))
except Exception:
    print("capture-jitter")
' "$OUT_DIR/capture-retry.json")
  if [[ "$CAPTURE_RETRY_REASON" == "arc-only-capture-jitter" ]]; then
    CAPTURE_RETRY_LABEL="arc-only capture jitter"
  else
    CAPTURE_RETRY_LABEL="$CAPTURE_RETRY_REASON"
  fi
  echo -e "${YELLOW}UNMEASURABLE${NC} — ${CAPTURE_RETRY_LABEL}; one fresh recording is allowed"
  exit 2
elif [[ "$FAIL" -eq 0 ]]; then
  echo -e "${GREEN}ALL PASS${NC} — transition matches original"
  exit 0
else
  echo -e "${RED}${FAIL} FAIL${NC} — transition differs from original"
  exit 1
fi
