#!/usr/bin/env bash
# section-compare-frozen.sh — three-pass frozen-ref + impl-path-calib wrapper
# around section-compare.sh, for the REAL-CLONE verify path (Task B / specific regression).
#
# WHY: the default single-pass section-compare captures the ref AND the impl LIVE
# each run, so a framer scroll-scrub section lands on a DIFFERENT sub-frame each
# capture -> run-to-run AE variance (specific regression: a faithful section PASSes one run,
# saturates the next). This wrapper freezes the ref ONCE and captures the impl at
# the SAME forced scroll frame so pixel AE is same-frame and meaningful again,
# while an impl-path calibration measures the ref's OWN same-frame scrub noise as
# the dynamic floor. Strict AE is KEPT (not discarded) — section_dynamic's AE
# ceiling gates same-frame defects (see ui_clone/section_dynamic.py).
#
# Generalized from ref-vs-ref-selfpass.sh::_section_compare_frozen: that meta-check
# runs all three passes with impl-url == ref-url; here PASS 2B uses the REAL impl.
#
# Usage: section-compare-frozen.sh <ref-url> <impl-url> <session> <out-dir>
# Honors: EXCLUDE_DYNAMIC (default 1), VIEW_W/VIEW_H, and every env section-compare
# already reads. PASS 2B's result.txt is the verdict. Single-viewport by design
# (the 3-pass cost is gated to the primary viewport; callers fan out separately).
set -uo pipefail

REF_URL="${1:?ref-url required}"
IMPL_URL="${2:?impl-url required}"
SESSION="${3:?session required}"
OUT_DIR="${4:?out-dir required}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SECTION_COMPARE="$SCRIPT_DIR/section-compare.sh"
CLEANUP_SESSIONS="$SCRIPT_DIR/../../../scripts/verify/cleanup-sessions.sh"
if [ ! -f "$SECTION_COMPARE" ]; then
  echo "section-compare-frozen: section-compare.sh not found at $SECTION_COMPARE" >&2
  exit 2
fi

EXCLUDE_DYNAMIC="${EXCLUDE_DYNAMIC:-1}"

# Drop stale per-viewport fan-out dirs so a later consumer does not read an older
# run's divergent matches.json (matches selfpass behavior).
rm -rf "$OUT_DIR/sections/viewports" 2>/dev/null || true
mkdir -p "$OUT_DIR/sections"
RUN_NONCE="${SECTION_FROZEN_RUN_NONCE:-$$}"
_internal_session() {  # <phase>
  local phase="$1"
  local phase_tag
  case "$phase" in
    base-a1) phase_tag="b1" ;;
    base-a2) phase_tag="b2" ;;
    cal) phase_tag="c" ;;
    run) phase_tag="r" ;;
    *) echo "Unknown frozen comparison phase: $phase" >&2; return 2 ;;
  esac
  local digest
  digest="$(
    printf '%s\n%s\n%s\n' "$SESSION" "$RUN_NONCE" "$phase" \
      | shasum -a 256 \
      | awk '{ print substr($1, 1, 12) }'
  )"
  # macOS limits the entire UNIX socket path to 103 bytes, not the session
  # alone. A 16-byte prefix + "-1920x1080-sc-impl" + the observed default
  # socket-directory/.sock overhead (68 bytes) totals 102 bytes. Keep the
  # 48-bit digest of the full caller identity, nonce, and phase for isolation.
  printf 's%s-%s\n' "$digest" "$phase_tag"
}

_cleanup_owned_sessions() {  # <prefix> <phase>
  local prefix="$1"
  local phase="$2"
  local cleanup_output
  local cleanup_rc

  if ! command -v agent-browser >/dev/null 2>&1 || [ ! -f "$CLEANUP_SESSIONS" ]; then
    return 0
  fi

  set +e
  cleanup_output="$(bash "$CLEANUP_SESSIONS" "$prefix" 2>&1)"
  cleanup_rc=$?
  set -e
  if [ "$cleanup_rc" -eq 0 ]; then
    return 0
  fi

  echo "section-compare-frozen: cleanup failed for ${phase} session prefix '$prefix' (exit ${cleanup_rc})" >&2
  [ -z "$cleanup_output" ] || printf '%s\n' "$cleanup_output" >&2
  return 1
}

# A reference-only cache skips both self-comparisons across clone edits. The
# helper validates source/settings hashes, per-file integrity and capture age.
_CACHE_HELPER="$SCRIPT_DIR/section-reference-cache.py"
_cache_key=""
_cache_hit=0
# Modified by IMSsensory (fork): latka 77c (IMSsensory) - the dispatcher keeps
# only tail -3 of this script, so the key and rc lines also go to a key log
# (truncated per run) and are repeated after PASS 2B.
_KEY_LOG="$OUT_DIR/sections/section-compare-frozen-key.txt"
: > "$_KEY_LOG" 2>/dev/null || true
_explain_line=""
_outcome_line=""
_pass1_rcs=""
_keylog() {  # <line>: stdout and the key log
  printf '%s\n' "$1"
  printf '%s\n' "$1" >> "$_KEY_LOG" 2>/dev/null || true
}
if [ "${SECTION_REFERENCE_CACHE:-1}" = "1" ] && [ -f "$_CACHE_HELPER" ]; then
  _cache_key="$(EXCLUDE_DYNAMIC="$EXCLUDE_DYNAMIC" python3 "$_CACHE_HELPER" key "$OUT_DIR" "$REF_URL")" || _cache_key=""
  # Modified by IMSsensory (fork): log the key components and, against the newest
  # entry, which component moved, so a cache miss is diagnosable from the run log.
  if [ -n "$_cache_key" ]; then
    # Modified by IMSsensory (fork): latka 77c (IMSsensory) - explain to the key log.
    _explain_line="$(EXCLUDE_DYNAMIC="$EXCLUDE_DYNAMIC" python3 "$_CACHE_HELPER" explain "$OUT_DIR" "$REF_URL")" || _explain_line=""
    if [ -n "$_explain_line" ]; then _keylog "$_explain_line"; fi
  fi
  if [ -n "$_cache_key" ] && _restore_out="$(python3 "$_CACHE_HELPER" restore "$OUT_DIR" "$_cache_key")"; then
    _cache_hit=1
    if [ -n "$_restore_out" ]; then _keylog "$_restore_out"; fi
    _outcome_line="section-compare-frozen: validated reference/calibration cache hit; capturing implementation fresh"
    _keylog "$_outcome_line"
  fi
fi
if [ "$_cache_hit" != "1" ]; then
# Remove stale crops so a failed capture cannot appear materialized.
rm -rf "$OUT_DIR/sections/ref" "$OUT_DIR/sections/ref-calib" "$OUT_DIR/sections/impl"
rm -f "$OUT_DIR/sections/ref-sections.json" "$OUT_DIR/sections/impl-sections.json"
# Modified by IMSsensory (fork): per-phase seed audit (rc + per-section rows of
# PASS 1 and PASS 2A) so a nonzero reference pass can be judged for caching.
_SEED_DIR="$OUT_DIR/sections/.frozen-seed"
rm -rf "$_SEED_DIR"
mkdir -p "$_SEED_DIR"
# ── PASS 1: materialize the FROZEN ref baseline (ref-path capture, urls=ref/ref).
# Viewport-aware materialization check: a single-viewport run freezes the ref at
# top-level sections/ref/; a multi-viewport run fans out into
# sections/viewports/<WxH>/sections/ref/. Accept either.
_have_frozen_ref() {
  if [ -s "$OUT_DIR/sections/ref-sections.json" ] \
     && ls "$OUT_DIR/sections/ref/"*.png >/dev/null 2>&1; then
    return 0
  fi
  ls "$OUT_DIR/sections/viewports/"*/sections/ref/*.png >/dev/null 2>&1
}
_pass1_last_log=""
for _pass1_attempt in 1 2; do
  # Every attempt gets a never-reused session family. Pre-closing a guessed
  # session name is unsafe: some agent-browser versions create a registration
  # while handling `close`, which can turn cleanup of a nonexistent session
  # into the very ghost session this retry is meant to avoid.
  _pass1_session="$(_internal_session "base-a${_pass1_attempt}")"
  _pass1_last_log="$OUT_DIR/sections/section-compare-frozen-pass1-attempt${_pass1_attempt}.log"
  # Modified by IMSsensory (fork): stamp, so the snapshot reads only this attempt's rows.
  touch "$_SEED_DIR/pass1.stamp"
  set +e
  EXCLUDE_DYNAMIC="$EXCLUDE_DYNAMIC" RECATCH_REF=1 SECTION_SKIP_IMPL_RESIZE=1 \
    SECTION_CAPTURE_IMPL_IS_REFERENCE=1 \
    SECTION_CAPTURE_REQUIRE_SCROLL_CAP_NORMALIZED=1 \
    bash "$SECTION_COMPARE" "$REF_URL" "$REF_URL" "$_pass1_session" "$OUT_DIR" \
    >"$_pass1_last_log" 2>&1
  _pass1_rc=$?
  set -e
  # Modified by IMSsensory (fork): log rc and snapshot this attempt's per-section rows.
  # Modified by IMSsensory (fork): latka 77c (IMSsensory) - to the key log too.
  _keylog "section-compare-frozen: pass 1 attempt ${_pass1_attempt} rc=${_pass1_rc}"
  _pass1_rcs="${_pass1_rcs}${_pass1_rcs:+, }attempt ${_pass1_attempt} rc=${_pass1_rc}"
  if [ -n "$_cache_key" ]; then
    python3 "$_CACHE_HELPER" snapshot "$OUT_DIR" pass1 "$_SEED_DIR/pass1.stamp" || true
  fi
  if ! _cleanup_owned_sessions "$_pass1_session" "pass 1 attempt ${_pass1_attempt}"; then
    if [ "$_pass1_rc" -ne 0 ]; then
      exit "$_pass1_rc"
    fi
    exit 2
  fi
  if _have_frozen_ref; then
    break
  fi
  echo "section-compare-frozen: pass 1 attempt ${_pass1_attempt} did not materialize a frozen ref baseline; see $_pass1_last_log" >&2
done
if ! _have_frozen_ref; then
  echo "section-compare-frozen: frozen ref baseline not materialized (pass 1); last log: $_pass1_last_log" >&2
  exit 2
fi

# PASS 1 compares ref/ref, but the two sides travel different capture paths.
# Promote the impl-path side of that self-compare to the frozen baseline so the
# later real impl is measured against reference pixels and section metadata
# captured through the same path. This also recovers a viewport where the
# direct ref enumerator returned an empty list while the self-compare's impl
# path captured the reference successfully.
_promote_impl_path_ref() {  # <sections-dir>
  local section_dir="$1"
  local impl_dir="$section_dir/impl"
  local ref_dir="$section_dir/ref"
  local promoted_sections="$section_dir/ref-sections.promoted.json"
  local capture_matches="$section_dir/frozen-capture-matches.json"
  if [ ! -s "$section_dir/impl-sections.json" ] \
     || ! ls "$impl_dir/"*.png >/dev/null 2>&1; then
    return 1
  fi
  rm -rf "$ref_dir"
  mkdir -p "$ref_dir"
  cp "$impl_dir/"*.png "$ref_dir/"
  if [ ! -s "$capture_matches" ]; then
    capture_matches="$section_dir/matches.json"
  fi
  if [ -s "$capture_matches" ] \
     && PYTHONPATH="$SCRIPT_DIR/../../..${PYTHONPATH:+:$PYTHONPATH}" \
       python3 -m ui_clone.section_compare_sections promote-impl-path \
       "$capture_matches" "$promoted_sections"; then
    mv "$promoted_sections" "$section_dir/ref-sections.json"
  else
    rm -f "$promoted_sections"
    cp "$section_dir/impl-sections.json" "$section_dir/ref-sections.json"
  fi
  cp "$section_dir/ref-sections.json" "$section_dir/ref-runtime-sections.json"
  if [ -s "$section_dir/impl-scroll-positions.json" ]; then
    cp "$section_dir/impl-scroll-positions.json" \
      "$section_dir/ref-scroll-positions.json"
  fi
  if [ -s "$section_dir/capture-failures.json" ]; then
    # The promoted crops were captured on the impl side; carry their
    # per-section screenshot failures over as reference failures.
    python3 - "$section_dir/capture-failures.json" <<'PY' || true
import json, sys
path = sys.argv[1]
try:
    data = json.load(open(path, encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(0)
if not isinstance(data, dict):
    raise SystemExit(0)
out = {}
for name, sides in data.items():
    if isinstance(sides, dict) and isinstance(sides.get("impl"), str):
        out[name] = {"ref": sides["impl"]}
with open(path, "w", encoding="utf-8") as fh:
    json.dump(out, fh, indent=2)
    fh.write("\n")
PY
  fi
  if [ -d "$section_dir/foreground-roi/impl" ]; then
    rm -rf "$section_dir/foreground-roi/ref"
    mkdir -p "$section_dir/foreground-roi/ref"
    cp "$section_dir/foreground-roi/impl/"*.png \
      "$section_dir/foreground-roi/ref/" 2>/dev/null || true
  fi
  if [ -s "$section_dir/impl-foreground-rois.json" ]; then
    cp "$section_dir/impl-foreground-rois.json" \
      "$section_dir/ref-foreground-rois.json"
  fi
  if [ -s "$section_dir/impl-semantic-candidates.json" ]; then
    cp "$section_dir/impl-semantic-candidates.json" \
      "$section_dir/ref-semantic-candidates.json"
  fi
}
_promoted_ref=0
if ls -d "$OUT_DIR/sections/viewports/"*/ >/dev/null 2>&1; then
  for _vp in "$OUT_DIR/sections/viewports/"*/; do
    if _promote_impl_path_ref "${_vp}sections"; then
      _promoted_ref=1
    fi
  done
elif _promote_impl_path_ref "$OUT_DIR/sections"; then
  _promoted_ref=1
fi
if [ "$_promoted_ref" = "1" ]; then
  echo "section-compare-frozen: promoted pass-1 impl-path self-capture to frozen reference baseline"
fi

# ── PASS 2A: impl-path calibration (urls=ref/ref). Capture the REF a second time
# through the IMPL path at the frozen forced positions; snapshot those crops as
# ref-calib = the ref's OWN same-frame scrub noise floor. SECTION_SKIP_IMPL_RESIZE
# keeps native box dims so the layout-box self-variance is real.
# A failed calibration must not mistake pass-1 implementation crops for its
# own measurements. The reference baseline has already been promoted above.
rm -f "$OUT_DIR/sections/impl/"*.png
for _vp in "$OUT_DIR/sections/viewports/"*/; do
  [ -d "$_vp" ] || continue
  rm -f "${_vp}sections/impl/"*.png
done
_calib_session="$(_internal_session cal)"
# Modified by IMSsensory (fork): PASS 2A output goes to its own log (was
# /dev/null) and its rc is logged, so a skipped cache seed is diagnosable.
touch "$_SEED_DIR/calib.stamp"
set +e
EXCLUDE_DYNAMIC="$EXCLUDE_DYNAMIC" RECATCH_REF=0 SECTION_SKIP_IMPL_RESIZE=1 \
  SECTION_CAPTURE_IMPL_IS_REFERENCE=1 \
  SECTION_CAPTURE_REQUIRE_SCROLL_CAP_NORMALIZED=1 \
  bash "$SECTION_COMPARE" "$REF_URL" "$REF_URL" "$_calib_session" "$OUT_DIR" \
  >"$OUT_DIR/sections/section-compare-frozen-pass2a.log" 2>&1
_calib_rc=$?
set -e
# Modified by IMSsensory (fork): latka 77c (IMSsensory) - to the key log too.
_keylog "section-compare-frozen: pass 2a rc=${_calib_rc}"
if [ -n "$_cache_key" ]; then
  python3 "$_CACHE_HELPER" snapshot "$OUT_DIR" calib "$_SEED_DIR/calib.stamp" || true
fi
if ! _cleanup_owned_sessions "$_calib_session" "pass 2a"; then
  if [ "$_calib_rc" -ne 0 ]; then
    exit "$_calib_rc"
  fi
  exit 2
fi
# Snapshot the pass-2A impl(=ref) crops as ref-calib. Viewport-aware: a multi-
# viewport run fans out into sections/viewports/<WxH>/sections/{impl,ref-calib}/
# — each viewport gets its OWN impl-path noise floor (closes the known
# multi-viewport copy-calib gap); a single-viewport run uses sections/{impl,ref-calib}/.
_calib_copied=0
_calib_one() {  # <impl-dir> <calib-dir>
  if ls "$1/"*.png >/dev/null 2>&1; then
    rm -rf "$2"; mkdir -p "$2"
    cp "$1/"*.png "$2/" 2>/dev/null || true
    _calib_copied=1
  fi
}
if ls -d "$OUT_DIR/sections/viewports/"*/ >/dev/null 2>&1; then
  for _vp in "$OUT_DIR/sections/viewports/"*/; do
    _calib_one "${_vp}sections/impl" "${_vp}sections/ref-calib"
  done
else
  _calib_one "$OUT_DIR/sections/impl" "$OUT_DIR/sections/ref-calib"
fi
if [ "$_calib_copied" != "1" ]; then
  # F4 (review): do NOT silently revert to single-pass strict AE — surface it.
  echo "section-compare-frozen: impl-path calib frames not materialized (pass 2a) \
— dynamic classification will be absent; NOT a faithful single-pass result" >&2
  printf 'ref-calib not produced at pass 2a (%s)\n' "$(date -u +%FT%TZ 2>/dev/null || echo unknown)" \
    > "$OUT_DIR/sections/ref-calib-missing.txt"
  exit 2
fi

# Modified by IMSsensory (fork): a reference pass may seed the cache when it
# exited 0, OR when it exited 1 and every FAIL row of that pass is a section the
# reference itself cannot self-match (ref vs ref-calib, same classifier and
# thresholds PASS 2B applies). Any other nonzero outcome (rc 2, stale or missing
# result.json, MISSING/UNMEASURED/SKIP rows, FAIL on a self-matching section)
# still never becomes reusable evidence. Decision and tolerated sections are
# logged and stored in the entry manifest. PASS 2B recomputes ref-dynamic.json
# from the cached ref + ref-calib pixels, so a hit classifies every section the
# same way as the run that seeded it.
if [ -n "$_cache_key" ]; then
  # Modified by IMSsensory (fork): ref url as 6th argument so the entry stores its key
  # components (same env as the key call).
  # Modified by IMSsensory (fork): latka 77c (IMSsensory) - seed-save lines to the
  # key log; the saved / NOT saved line is repeated after PASS 2B.
  _seed_out="$(EXCLUDE_DYNAMIC="$EXCLUDE_DYNAMIC" python3 "$_CACHE_HELPER" seed-save "$OUT_DIR" \
    "$_cache_key" "$_pass1_rc" "$_calib_rc" "$REF_URL")" || true
  if [ -n "$_seed_out" ]; then
    while IFS= read -r _seed_line; do _keylog "$_seed_line"; done <<<"$_seed_out"
    _outcome_line="$(printf '%s\n' "$_seed_out" | grep -m1 -E 'reference cache (saved|NOT saved)')" || _outcome_line=""
  fi
fi
fi

# ── PASS 2B: measurement (urls=ref/REAL-IMPL). Reuse the frozen ref + ref-calib;
# capture the REAL clone at the SAME forced scroll frame. THIS result.txt is the
# verdict. section-compare classifies scroll-scrub sections dynamic and applies
# the same-frame AE ceiling + dssim floor; static sections keep strict AE.
_measurement_session="$(_internal_session run)"
set +e
EXCLUDE_DYNAMIC="$EXCLUDE_DYNAMIC" RECATCH_REF=0 ONLY_IF_CHANGED=0 \
  bash "$SECTION_COMPARE" "$REF_URL" "$IMPL_URL" "$_measurement_session" "$OUT_DIR"
_measurement_rc=$?
set -e
if ! _cleanup_owned_sessions "$_measurement_session" "pass 2b"; then
  if [ "$_measurement_rc" -ne 0 ]; then
    exit "$_measurement_rc"
  fi
  exit 2
fi
# Modified by IMSsensory (fork): latka 77c (IMSsensory) - the last three stdout
# lines are the ones run-required-checks.sh keeps: rc summary, explain, outcome.
if [ -n "$_cache_key" ]; then
  if [ "$_cache_hit" = "1" ]; then
    _keylog "section-compare-frozen: pass 1 and pass 2a skipped (cache hit); pass 2b rc=${_measurement_rc}; key log ${_KEY_LOG}"
  else
    _keylog "section-compare-frozen: pass 1 ${_pass1_rcs:-not run}; pass 2a rc=${_calib_rc:-not run}; pass 2b rc=${_measurement_rc}; key log ${_KEY_LOG}"
  fi
  if [ -n "$_explain_line" ]; then printf '%s\n' "$_explain_line"; fi
  if [ -n "$_outcome_line" ]; then printf '%s\n' "$_outcome_line"; fi
fi
exit "$_measurement_rc"
