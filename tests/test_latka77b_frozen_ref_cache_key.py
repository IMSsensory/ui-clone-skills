"""Latka 77b (IMSsensory fork): a second verify run with unchanged capture code and
reference must reach the same frozen-ref cache key; the key components are logged;
old entries are pruned on write. Capture code, capture env, ref url and reference
artifacts still move the key."""
# Modified by IMSsensory (fork): new test module for fork patch 77b.
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).parents[1]
SCRIPT = REPO / 'skills/visual-debug/scripts/section-reference-cache.py'
URL = 'https://ref.example/'


def helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location('reference_cache_l77b', SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def evidence(tmp_path: Path) -> tuple[Path, Path]:
    out = tmp_path / 'ref' / 'home'
    out.mkdir(parents=True)
    (out / 'section-map.json').write_text('{"sections": ["hero"]}')
    (out / 'extracted.json').write_text('{"title": "x"}')
    (out / 'ref-screenshot-asset.json').write_text(
        json.dumps({'implRoot': str(tmp_path / 'impl'), 'refScreenshotCount': 2525}))
    impl = tmp_path / 'impl' / 'src' / 'styles' / 'overrides.css'
    impl.parent.mkdir(parents=True)
    impl.write_text('body{}')
    return out, impl


def complete_sections(out: Path) -> None:
    group = out / 'sections'
    (group / 'ref').mkdir(parents=True, exist_ok=True)
    (group / 'ref-calib').mkdir(parents=True, exist_ok=True)
    (group / 'ref-sections.json').write_text('[]')
    (group / 'ref' / 'hero.png').write_bytes(b'png-ref')
    (group / 'ref-calib' / 'hero.png').write_bytes(b'png-calib')


def fake_entry(base: Path, name: str, created: float) -> Path:
    entry = base / name
    (entry / 'sections').mkdir(parents=True)
    (entry / 'manifest.json').write_text(json.dumps(
        {'schema': 1, 'key': name, 'created': created, 'files': {}}))
    return entry


def test_second_run_same_key_despite_impl_gate_rewrite(tmp_path):
    """es27 vs es28: same code and ref; the impl run touched overrides.css and the
    ref-screenshot-asset gate rewrote its artifact (new impl/diff crop hashes)."""
    module = helper()
    out, impl = evidence(tmp_path)
    env = {'EXCLUDE_DYNAMIC': '1', 'VIEWPORTS': '1440x900'}
    first = module.cache_key(out, URL, env)
    assert module.cache_key(out, URL, env) == first
    later = time.time() + 120
    os.utime(impl, (later, later))
    (out / 'ref-screenshot-asset.json').write_text(
        json.dumps({'implRoot': str(tmp_path / 'impl'), 'refScreenshotCount': 2557}))
    assert module.cache_key(out, URL, env) == first


def test_key_still_moves_on_code_env_url_and_reference(tmp_path, monkeypatch):
    module = helper()
    out, _impl = evidence(tmp_path)
    code_root = tmp_path / 'repo'
    script = code_root / 'skills/visual-debug/scripts/section-compare.sh'
    script.parent.mkdir(parents=True)
    script.write_text('echo one\n')
    (code_root / 'ui_clone').mkdir()
    (code_root / 'ui_clone' / 'section_capture.py').write_text('X = 1\n')
    monkeypatch.setattr(module, 'ROOT', code_root)
    env = {'EXCLUDE_DYNAMIC': '1', 'VIEWPORTS': '1440x900',
           'AGENT_BROWSER_ARGS': '--a', 'DYNAMIC_SELECTORS': 'canvas',
           'EXCLUDE_SELECTORS': '.cookie'}
    base = module.cache_key(out, URL, env)
    for name, value in (('AGENT_BROWSER_ARGS', '--b'), ('EXCLUDE_DYNAMIC', '0'),
                        ('DYNAMIC_SELECTORS', 'iframe'), ('EXCLUDE_SELECTORS', '.banner'),
                        ('VIEWPORTS', '1440x900,390x844')):
        assert module.cache_key(out, URL, {**env, name: value}) != base, name
    assert module.cache_key(out, 'https://other.example/', env) != base
    script.write_text('echo two\n')
    assert module.cache_key(out, URL, env) != base
    script.write_text('echo one\n')
    assert module.cache_key(out, URL, env) == base
    for name, body in (('section-map.json', '{"sections": ["hero", "footer"]}'),
                       ('section-capture-policy.json', '{"WAIT_LAZY_LOAD": "4"}')):
        before = module.cache_key(out, URL, env)
        (out / name).write_text(body)
        assert module.cache_key(out, URL, env) != before, name
    # Retention knob is not capture env.
    keyed = module.cache_key(out, URL, env)
    assert module.cache_key(out, URL, {**env, 'SECTION_REFERENCE_CACHE_KEEP': '9'}) == keyed


def test_explain_logs_components_on_stdout(tmp_path):
    out, _impl = evidence(tmp_path)
    env = {**os.environ, 'EXCLUDE_DYNAMIC': '1'}
    key = subprocess.run([sys.executable, str(SCRIPT), 'key', str(out), URL], env=env,
                         capture_output=True, text=True, check=True).stdout.strip()
    proc = subprocess.run([sys.executable, str(SCRIPT), 'explain', str(out), URL], env=env,
                          capture_output=True, text=True)
    assert proc.returncode == 0
    line = proc.stdout.strip()
    assert line.startswith(f'section-compare-frozen: reference cache key={key[:12]} components:')
    for component in ('url=', 'code=', 'refInputs=', 'settings=', 'ttl='):
        assert component in line, component
    assert 'no entry for this key' in line


def test_explain_names_the_input_that_moved(tmp_path):
    module = helper()
    out, _impl = evidence(tmp_path)
    complete_sections(out)
    env = {'EXCLUDE_DYNAMIC': '1'}
    parts = module.key_parts(out, URL, env)
    key = module.digest_parts(parts)
    assert module.save(out, key, {}, 3600, parts)
    assert 'entry live' in module.explain(out, URL, env)
    (out / 'section-map.json').write_text('{"sections": ["moved"]}')
    line = module.explain(out, URL, env)
    assert 'refInputs[1: section-map.json]' in line, line
    line = module.explain(out, URL, {**env, 'EXCLUDE_SELECTORS': '.x'})
    assert 'settings[EXCLUDE_SELECTORS]' in line, line


def test_save_prunes_expired_and_keeps_three_newest(tmp_path):
    module = helper()
    out, _impl = evidence(tmp_path)
    complete_sections(out)
    base = out / '.section-reference-cache'
    base.mkdir()
    now = time.time()
    fake_entry(base, 'a' * 64, now - 7200)   # expired
    fake_entry(base, 'b' * 64, now - 3700)   # expired
    fake_entry(base, 'c' * 64, now - 300)
    fake_entry(base, 'd' * 64, now - 200)
    fake_entry(base, 'e' * 64, now - 100)
    stale_pending = base / '.pending-old'
    stale_pending.mkdir()
    old = now - 7200
    os.utime(stale_pending, (old, old))
    key = module.cache_key(out, URL, {'EXCLUDE_DYNAMIC': '1'})
    assert module.save(out, key, {}, 3600)
    left = sorted(path.name for path in base.iterdir())
    assert left == sorted([key, 'd' * 64, 'e' * 64])
    # A second save of the same live key is refused and prunes nothing more.
    assert not module.save(out, key, {}, 3600)
    assert sorted(path.name for path in base.iterdir()) == left
