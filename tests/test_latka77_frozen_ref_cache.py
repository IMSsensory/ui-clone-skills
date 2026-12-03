"""Latka 77 (IMSsensory fork): the frozen reference cache must seed when PASS 1 / 2A
fail only on ref-proven dynamic sections, never otherwise, and hits must classify
every section exactly as the seeding run did."""
# Modified by IMSsensory (fork): new test module for fork patch 77.
import importlib.util
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).parents[1]
SCRIPT = REPO / 'skills/visual-debug/scripts/section-reference-cache.py'
CLASSIFIER = REPO / 'skills/visual-debug/scripts/lib/ref-dynamic-classify.py'
needs_magick = pytest.mark.skipif(
    not (shutil.which('magick') and shutil.which('dssim')), reason='magick and dssim required')


def helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location('reference_cache_l77', SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def image(path: Path, spec: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(['magick', '-size', '96x64', *spec.split(), str(path)], check=True)


def group_fixture(group: Path) -> None:
    """hero is static (identical frames); carousel moves (frames differ)."""
    for side, seed in (('ref', '1'), ('ref-calib', '2')):
        image(group / side / 'hero.png', 'xc:red')
        image(group / side / 'carousel.png', f'-seed {seed} plasma:fractal')
    (group / 'ref-sections.json').write_text('[{"id":"hero"},{"id":"carousel"}]')


def result_json(group: Path, rows: list[tuple[str, str, str]], fail: int, skip: int = 0) -> None:
    (group / 'result.json').write_text(json.dumps({
        'summary': {'pass': len(rows) - fail, 'fail': fail, 'skip': skip, 'structuralOnly': 0},
        'sections': [{'name': n, 'status': s, 'severity': v} for n, s, v in rows]}))


def multi(tmp_path: Path, rows, fail: int, exit_code: int = 1, stale: bool = False) -> Path:
    group = tmp_path / 'sections/viewports/1440x900/sections'
    group_fixture(group)
    seed_dir = tmp_path / 'sections/.frozen-seed'
    seed_dir.mkdir(parents=True)
    stamp = seed_dir / 'pass1.stamp'
    if stale:
        result_json(group, rows, fail)
        (tmp_path / 'sections/result.txt').write_text(f'[1440x900] exit: {exit_code}\n')
        time.sleep(0.02)
        stamp.touch()
    else:
        stamp.touch()
        time.sleep(0.02)
        result_json(group, rows, fail)
        (tmp_path / 'sections/result.txt').write_text(f'[1440x900] exit: {exit_code}\n')
    helper().snapshot(tmp_path, 'pass1', stamp)
    return group


DYN_FAIL = [('hero', 'pass', 'minor'), ('carousel', 'fail', 'major')]


def test_key_does_not_roll_with_wall_clock(tmp_path: Path, monkeypatch) -> None:
    cache = helper()
    (tmp_path / 'dom.html').write_text('reference')
    now = time.time()
    monkeypatch.setattr(cache.time, 'time', lambda: now)
    first = cache.cache_key(tmp_path, 'https://example.org', {})
    monkeypatch.setattr(cache.time, 'time', lambda: now + 7 * 3600)
    assert first == cache.cache_key(tmp_path, 'https://example.org', {})
    # The TTL setting itself still separates keys, and inputs still invalidate.
    assert first != cache.cache_key(tmp_path, 'https://example.org',
                                    {'UI_CLONE_REF_FROZEN_TTL_SEC': '7200'})
    (tmp_path / 'dom.html').write_text('changed reference')
    assert first != cache.cache_key(tmp_path, 'https://example.org', {})


def test_live_entry_kept_expired_entry_replaced_and_restore_still_expires(tmp_path: Path) -> None:
    cache = helper()
    sections = tmp_path / 'sections'
    for name in ('ref', 'ref-calib'):
        (sections / name).mkdir(parents=True)
        (sections / name / 'hero.png').write_bytes(b'old')
    (sections / 'ref-sections.json').write_text('[]')
    key = cache.cache_key(tmp_path, 'https://example.org', {})
    assert cache.save(tmp_path, key, {'pass1Rc': 0}, 3600)
    (sections / 'ref/hero.png').write_bytes(b'new')
    (sections / 'ref-calib/hero.png').write_bytes(b'new')
    assert not cache.save(tmp_path, key, {}, 3600)  # live entry never overwritten
    manifest_path = tmp_path / '.section-reference-cache' / key / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    assert manifest['seed'] == {'pass1Rc': 0}
    manifest['created'] -= 7200
    manifest_path.write_text(json.dumps(manifest))
    assert not cache.restore(tmp_path, key, 3600)  # expiry still enforced on restore
    assert cache.save(tmp_path, key, {'pass1Rc': 1}, 3600)  # expired entry replaced
    (sections / 'ref/hero.png').write_bytes(b'other')
    assert cache.restore(tmp_path, key, 3600)
    assert (sections / 'ref/hero.png').read_bytes() == b'new'
    assert not list((tmp_path / '.section-reference-cache').glob('.expired-*'))


def test_orphan_json_group_ignored_but_partial_group_still_refused(tmp_path: Path) -> None:
    cache = helper()
    group = tmp_path / 'sections/viewports/1440x900/sections'
    for name in ('ref', 'ref-calib'):
        (group / name).mkdir(parents=True)
        (group / name / 'hero.png').write_bytes(b'px')
    (group / 'ref-sections.json').write_text('[]')
    for name in ('ref-runtime-sections.json', 'ref-scroll-positions.json',
                 'ref-semantic-candidates.json'):
        (tmp_path / 'sections' / name).write_text('{}')  # left by an older single-viewport run
    key = cache.cache_key(tmp_path, 'https://example.org', {})
    assert cache.save(tmp_path, key)
    files = json.loads((tmp_path / '.section-reference-cache' / key / 'manifest.json')
                       .read_text())['files']
    assert all('/viewports/' in name for name in files)
    other = tmp_path / 'partial'
    (other / 'sections/ref').mkdir(parents=True)
    (other / 'sections/ref/hero.png').write_bytes(b'px')
    (other / 'sections/ref-runtime-sections.json').write_text('{}')
    assert not cache.save(other, 'k')  # a crop without ref-sections.json is incomplete


@needs_magick
def test_seed_allowed_only_for_failures_on_ref_dynamic_sections(tmp_path: Path) -> None:
    cache = helper()
    group = multi(tmp_path, DYN_FAIL, fail=1)
    ok, reason, seed = cache.seed_decision(tmp_path, 1, 0, os.environ)
    assert ok, reason
    rel = 'sections/viewports/1440x900/sections'
    assert seed['toleratedDynamicFailures'] == {rel: {'pass1': ['carousel']}}
    assert seed['refDynamic'] == {rel: ['carousel']}
    assert (group / 'ref/hero.png').is_file()


@needs_magick
@pytest.mark.parametrize('case', ['static-fail', 'rc2', 'stale', 'unmeasured', 'vp-exit-2',
                                  'summary-mismatch', 'skip', 'no-fail-rows'])
def test_seed_refused_for_any_other_nonzero_outcome(tmp_path: Path, case: str) -> None:
    cache = helper()
    rows, fail, rc, exit_code, stale = DYN_FAIL, 1, 1, 1, False
    if case == 'static-fail':
        rows = [('hero', 'fail', 'major'), ('carousel', 'pass', 'minor')]
    if case == 'rc2':
        rc = 2
    if case == 'stale':
        stale = True
    if case == 'unmeasured':
        rows = DYN_FAIL + [('footer', 'unmeasured', 'unmeasured')]
    if case == 'vp-exit-2':
        exit_code = 2
    if case == 'summary-mismatch':
        fail = 2
    if case == 'no-fail-rows':
        rows, fail = [('hero', 'pass', 'minor'), ('carousel', 'pass', 'minor')], 0
    multi(tmp_path, rows, fail, exit_code, stale)
    if case == 'skip':
        group = tmp_path / 'sections/viewports/1440x900/sections'
        result_json(group, rows, fail, skip=1)
        helper().snapshot(tmp_path, 'pass1', tmp_path / 'sections/.frozen-seed/pass1.stamp')
    ok, reason, _seed = cache.seed_decision(tmp_path, rc, 0, os.environ)
    assert not ok, case
    assert reason


@needs_magick
def test_cli_seed_save_then_hit_reclassifies_identically(tmp_path: Path) -> None:
    cache = helper()
    group = multi(tmp_path, DYN_FAIL, fail=1)
    # PASS 2A also failed on the same moving section.
    stamp = tmp_path / 'sections/.frozen-seed/calib.stamp'
    stamp.touch()
    time.sleep(0.02)
    result_json(group, DYN_FAIL, 1)
    (tmp_path / 'sections/result.txt').write_text('[1440x900] exit: 1\n')
    cache.snapshot(tmp_path, 'calib', stamp)
    key = cache.cache_key(tmp_path, 'https://example.org', {})
    saved = subprocess.run(['python3', str(SCRIPT), 'seed-save', str(tmp_path), key, '1', '1'],
                           capture_output=True, text=True, timeout=300)
    assert saved.returncode == 0, saved.stdout + saved.stderr
    assert 'reference cache saved' in saved.stdout and 'carousel' in saved.stdout
    before = {p.name: p.read_bytes() for side in ('ref', 'ref-calib')
              for p in (group / side).glob('*.png')}
    for side in ('ref', 'ref-calib'):
        shutil.rmtree(group / side)
    (group / 'ref-sections.json').unlink()
    hit = subprocess.run(['python3', str(SCRIPT), 'restore', str(tmp_path), key],
                         capture_output=True, text=True, timeout=300)
    assert hit.returncode == 0, hit.stderr
    assert '"toleratedDynamicFailures"' in hit.stdout
    after = {p.name: p.read_bytes() for side in ('ref', 'ref-calib')
             for p in (group / side).glob('*.png')}
    assert before == after
    # PASS 2B classification from the restored pixels equals the seed's.
    subprocess.run(['python3', str(CLASSIFIER), str(group)], check=True, capture_output=True,
                   env={**os.environ, 'PYTHONPATH': str(REPO)})
    dynamic = json.loads((group / 'ref-dynamic.json').read_text())
    assert sorted(n for n, r in dynamic.items() if r['dynamic']) == ['carousel']
    assert dynamic['hero']['dynamic'] is False


STUB = r'''#!/bin/bash
# Stub section-compare: hero static, carousel changes every capture.
n=$(( $([ -f "$CALLS" ] && wc -l < "$CALLS" || echo 0) + 1 ))
echo "$2" >> "$CALLS"
S="$4/sections"
mkdir -p "$S/ref" "$S/impl"
sides="impl"
[ "${RECATCH_REF:-1}" = "1" ] && sides="ref impl"
k=0
for side in $sides; do
  k=$((k + 1))
  magick -size 96x64 xc:red "$S/$side/hero.png"
  magick -size 96x64 -seed "$((n * 10 + k))" plasma:fractal "$S/$side/carousel.png"
done
echo '[{"id":"hero"},{"id":"carousel"}]' > "$S/impl-sections.json"
[ "${RECATCH_REF:-1}" = "1" ] && cp "$S/impl-sections.json" "$S/ref-sections.json"
if [ "$2" = "$1" ]; then
  fail_name="$STUB_FAIL"
  cat > "$S/result.json" <<JSON
{"summary": {"pass": 1, "fail": 1, "skip": 0, "structuralOnly": 0},
 "sections": [{"name": "hero", "status": "$([ "$fail_name" = hero ] && echo fail || echo pass)", "severity": "minor"},
              {"name": "carousel", "status": "$([ "$fail_name" = carousel ] && echo fail || echo pass)", "severity": "major"}]}
JSON
  exit 1
fi
exit 0
'''


@needs_magick
@pytest.mark.parametrize('fail_name,expect_hit', [('carousel', True), ('hero', False)])
def test_wrapper_seeds_on_dynamic_only_rc1(tmp_path: Path, fail_name: str, expect_hit: bool) -> None:
    scripts = tmp_path / 'skills/visual-debug/scripts'
    (scripts / 'lib').mkdir(parents=True)
    for name in ('section-reference-cache.py', 'section-compare-frozen.sh'):
        shutil.copyfile(SCRIPT.parent / name, scripts / name)
    shutil.copyfile(CLASSIFIER, scripts / 'lib/ref-dynamic-classify.py')
    (scripts / 'section-compare.sh').write_text(STUB)
    calls = tmp_path / 'calls'
    out = tmp_path / 'output'
    env = {**os.environ, 'CALLS': str(calls), 'STUB_FAIL': fail_name,
           'PYTHONPATH': str(REPO)}
    command = ['bash', str(scripts / 'section-compare-frozen.sh'),
               'https://example.org', 'http://localhost:3000', 'proof', str(out)]
    first = subprocess.run(command, env=env, capture_output=True, text=True, timeout=300)
    assert first.returncode == 0, first.stdout + first.stderr
    assert 'pass 1 attempt 1 rc=1' in first.stdout
    assert 'pass 2a rc=1' in first.stdout
    assert (out / 'sections/section-compare-frozen-pass2a.log').is_file()
    second = subprocess.run(command, env=env, capture_output=True, text=True, timeout=300)
    assert second.returncode == 0, second.stdout + second.stderr
    lines = calls.read_text().splitlines()
    if expect_hit:
        assert 'reference cache saved' in first.stdout, first.stdout
        assert 'cache hit' in second.stdout
        assert len(lines) == 4
    else:
        assert 'reference cache NOT saved' in first.stdout, first.stdout
        assert 'self-matches' in first.stdout
        assert 'cache hit' not in second.stdout
        assert len(lines) == 6
