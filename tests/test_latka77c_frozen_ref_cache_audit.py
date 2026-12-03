# Latka 77c (IMSsensory fork): the frozen-ref cache seed audit is fail-closed
# (rc=1 with no FAIL row anywhere never seeds), the key carries the one field of
# ref-screenshot-asset.json that changes a self-pass verdict (status fail/clean),
# prune() keeps `current` even when it is older than the other live entries, and
# the wrapper writes its key/rc lines to sections/section-compare-frozen-key.txt
# and repeats them at the end of stdout (the dispatcher keeps only tail -3).
# Modified by IMSsensory (fork): latka 77c (IMSsensory) tests - new test module.
import importlib.util
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).parents[1]
SCRIPTS = REPO / 'skills/visual-debug/scripts'
SCRIPT = SCRIPTS / 'section-reference-cache.py'
URL = 'https://ref.example/'
VP_GROUP = 'sections/viewports/1440x900/sections'


def helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location('reference_cache_l77c', SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def record(exits: dict | None, groups: dict) -> dict:
    return {'schema': 1, 'phase': 'pass1', 'groups': groups, 'viewportExits': exits}


def fresh(rows: list, summary: dict) -> dict:
    return {'fresh': True, 'rows': rows, 'summary': summary}


# FA1 ------------------------------------------------------------------------

def test_rc1_with_every_viewport_exit0_and_no_fail_row_is_refused():
    module = helper()
    rec = record({'1440x900': 0},
                 {VP_GROUP: fresh([{'name': 'hero', 'status': 'pass'}],
                                  {'pass': 1, 'fail': 0, 'skip': 0})})
    found, reason = module.phase_failures(rec, 1, [VP_GROUP])
    assert found is None, reason


def test_rc1_two_viewports_both_exit0_is_refused():
    module = helper()
    other = 'sections/viewports/390x844/sections'
    rows = [{'name': 'hero', 'status': 'pass'}]
    summary = {'pass': 1, 'fail': 0, 'skip': 0}
    rec = record({'1440x900': 0, '390x844': 0},
                 {VP_GROUP: fresh(rows, summary), other: fresh(rows, summary)})
    found, _reason = module.phase_failures(rec, 1, [other, VP_GROUP])
    assert found is None


def test_rc1_explained_by_one_viewport_still_accepted():
    module = helper()
    other = 'sections/viewports/390x844/sections'
    rec = record({'1440x900': 1, '390x844': 0},
                 {VP_GROUP: fresh([{'name': 'carousel', 'status': 'fail'},
                                   {'name': 'hero', 'status': 'pass'}],
                                  {'pass': 1, 'fail': 1, 'skip': 0}),
                  other: fresh([{'name': 'hero', 'status': 'pass'}],
                               {'pass': 1, 'fail': 0, 'skip': 0})})
    found, reason = module.phase_failures(rec, 1, [other, VP_GROUP])
    assert found == {VP_GROUP: ['carousel'], other: []}, reason


def test_seed_decision_refuses_unexplained_rc1(tmp_path):
    module = helper()
    out = tmp_path / 'ref' / 'home'
    (out / VP_GROUP).mkdir(parents=True)
    seed_dir = out / 'sections' / module.SEED_DIR
    seed_dir.mkdir(parents=True)
    rec = record({'1440x900': 0},
                 {VP_GROUP: fresh([{'name': 'hero', 'status': 'pass'}],
                                  {'pass': 1, 'fail': 0, 'skip': 0})})
    (seed_dir / 'pass1.json').write_text(json.dumps(rec))
    module.dynamic_sections = lambda group, env: {'carousel'}
    ok, reason, _seed = module.seed_decision(out, 1, 0, {})
    assert ok is False, reason


# FB1 ------------------------------------------------------------------------

def _evidence(tmp_path: Path) -> Path:
    out = tmp_path / 'ref' / 'home'
    out.mkdir(parents=True)
    (out / 'section-map.json').write_text('{"sections": ["hero"]}')
    return out


def _shot(out: Path, status: str | None, count: int) -> None:
    body = {'implRoot': '/impl', 'refScreenshotCount': count}
    if status is not None:
        body['status'] = status
    (out / 'ref-screenshot-asset.json').write_text(json.dumps(body))


def test_key_follows_ref_screenshot_status_not_impl_counters(tmp_path):
    module = helper()
    out = _evidence(tmp_path)
    env = {'EXCLUDE_DYNAMIC': '1'}
    _shot(out, 'pass', 2525)
    clean = module.cache_key(out, URL, env)
    _shot(out, 'pass', 2600)  # PASS 2B of the impl grows the counter
    assert module.cache_key(out, URL, env) == clean
    _shot(out, None, 7)  # section-compare reads a missing status as clean
    assert module.cache_key(out, URL, env) == clean
    (out / 'ref-screenshot-asset.json').unlink()
    assert module.cache_key(out, URL, env) == clean
    _shot(out, 'fail', 2600)  # perceptual tiers off in every self-pass
    vetoed = module.cache_key(out, URL, env)
    assert vetoed != clean
    _shot(out, 'fail', 9999)
    assert module.cache_key(out, URL, env) == vetoed


def test_explain_names_the_status_component(tmp_path):
    module = helper()
    out = _evidence(tmp_path)
    env = {'EXCLUDE_DYNAMIC': '1'}
    _shot(out, 'pass', 1)
    key = module.cache_key(out, URL, env)
    base = out / '.section-reference-cache'
    (base / key / 'sections').mkdir(parents=True)
    (base / key / 'manifest.json').write_text(json.dumps(
        {'schema': 1, 'key': key, 'created': time.time(), 'files': {},
         'keyParts': module.key_parts(out, URL, env)}))
    _shot(out, 'fail', 1)
    line = module.explain(out, URL, env)
    assert 'ref-screenshot-asset.json:status' in line, line


# FB4 ------------------------------------------------------------------------

def _entry(base: Path, name: str, created: float) -> None:
    (base / name / 'sections').mkdir(parents=True)
    (base / name / 'manifest.json').write_text(json.dumps(
        {'schema': 1, 'key': name, 'created': created, 'files': {}}))


def test_prune_keeps_current_older_than_other_live_entries(tmp_path):
    module = helper()
    base = tmp_path / '.section-reference-cache'
    base.mkdir()
    now = time.time()
    current = 'c' * 64
    _entry(base, current, now - 300)     # oldest live entry, but the one in use
    _entry(base, 'd' * 64, now - 200)
    _entry(base, 'e' * 64, now - 100)    # newest
    removed = module.prune(base, 3600, 1, current)
    assert sorted(path.name for path in base.iterdir()) == [current]
    assert sorted(removed) == ['d' * 64, 'e' * 64]


# FA5 ------------------------------------------------------------------------

STUB = r'''#!/usr/bin/env bash
# test stub for section-compare.sh: no browser, deterministic crops
OUT="$4"; S="$OUT/sections"; mkdir -p "$S/ref" "$S/impl"
if [ "${SECTION_CAPTURE_IMPL_IS_REFERENCE:-0}" = "1" ]; then
  if [ "${RECATCH_REF:-0}" = "1" ]; then
    printf 'png-ref' > "$S/ref/hero.png"; echo '[{"name":"hero"}]' > "$S/ref-sections.json"
  fi
  printf 'png-impl' > "$S/impl/hero.png"; echo '[{"name":"hero"}]' > "$S/impl-sections.json"
  echo '{"summary":{"pass":1,"fail":0,"skip":0},"sections":[{"name":"hero","status":"pass"}]}' > "$S/result.json"
  echo "stub self-pass"
  # pass 2a (RECATCH_REF=0) rc is steerable, so the seed audit can refuse
  [ "${RECATCH_REF:-0}" = "1" ] || exit "${L77E_PASS2A_RC:-0}"
  exit 0
fi
echo "stub pass 2b line 1"
echo "stub pass 2b line 2"
echo "stub pass 2b line 3"
exit 0
'''


def _frozen_tree(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / 'repo'
    scripts = root / 'skills/visual-debug/scripts'
    scripts.mkdir(parents=True)
    for name in ('section-compare-frozen.sh', 'section-reference-cache.py'):
        shutil.copyfile(SCRIPTS / name, scripts / name)
    (scripts / 'section-compare.sh').write_text(STUB)
    out = tmp_path / 'ref' / 'home'
    out.mkdir(parents=True)
    (out / 'section-map.json').write_text('{"sections": ["hero"]}')
    return scripts / 'section-compare-frozen.sh', out


def _run(wrapper: Path, out: Path, extra_env: dict | None = None) -> list[str]:
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('SECTION_', 'VIEWPORTS', 'UI_CLONE_', 'L77E_'))}
    env['SECTION_FROZEN_RUN_NONCE'] = 'l77c'
    env.update(extra_env or {})
    proc = subprocess.run(['bash', str(wrapper), URL, URL, 'l77c', str(out)],
                          capture_output=True, text=True, env=env, timeout=120,
                          stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return (proc.stdout + proc.stderr).splitlines()


# Modified by IMSsensory (fork): latka 77e (IMSsensory) - tail -3 is checked
# position by position (Codex FC4: any() accepted 6 of 6 orders).
def _assert_tail3(tail: list[str], summary: str, explain: str, outcome: str) -> None:
    assert len(tail) == 3, tail
    assert tail[0].startswith(summary), tail
    assert tail[1] == explain, tail
    assert outcome in tail[2], tail


def test_wrapper_writes_key_log_and_keeps_key_lines_in_tail3(tmp_path):
    wrapper, out = _frozen_tree(tmp_path)
    log = out / 'sections' / 'section-compare-frozen-key.txt'

    first = _run(wrapper, out)
    lines = log.read_text().splitlines()
    explain = [line for line in lines if 'reference cache key=' in line]
    assert len(explain) == 1, lines
    assert 'section-compare-frozen: pass 1 attempt 1 rc=0' in lines
    assert 'section-compare-frozen: pass 2a rc=0' in lines
    assert any('reference cache saved' in line for line in lines), lines
    _assert_tail3(first[-3:],
                  'section-compare-frozen: pass 1 attempt 1 rc=0; pass 2a rc=0; pass 2b rc=0',
                  explain[0], 'reference cache saved')
    components = [line for line in lines if 'reference cache key components:' in line]
    assert len(components) == 1
    assert components[0].split('components: ', 1)[1] in explain[0]

    second = _run(wrapper, out)
    lines = log.read_text().splitlines()
    assert not any('pass 1 attempt' in line for line in lines), lines  # overwritten
    assert any('reference cache key=' in line and 'entry live' in line for line in lines)
    assert any('cache hit' in line for line in lines), lines
    explain = [line for line in lines if 'reference cache key=' in line]
    assert len(explain) == 1, lines
    _assert_tail3(second[-3:],
                  'section-compare-frozen: pass 1 and pass 2a skipped (cache hit); pass 2b rc=0',
                  explain[0],
                  'section-compare-frozen: validated reference/calibration cache hit')


# Modified by IMSsensory (fork): latka 77e (IMSsensory) - the third PASS 2B path:
# the seed audit refuses (pass 2a rc=2), so the outcome line is NOT saved.
def test_wrapper_not_saved_path_keeps_order_in_tail3(tmp_path):
    wrapper, out = _frozen_tree(tmp_path)
    log = out / 'sections' / 'section-compare-frozen-key.txt'

    run = _run(wrapper, out, {'L77E_PASS2A_RC': '2'})
    lines = log.read_text().splitlines()
    explain = [line for line in lines if 'reference cache key=' in line]
    assert len(explain) == 1, lines
    assert 'section-compare-frozen: pass 2a rc=2' in lines
    assert any('reference cache NOT saved' in line for line in lines), lines
    assert not any('reference cache saved' in line for line in lines), lines
    _assert_tail3(run[-3:],
                  'section-compare-frozen: pass 1 attempt 1 rc=0; pass 2a rc=2; pass 2b rc=0',
                  explain[0], 'reference cache NOT saved')
