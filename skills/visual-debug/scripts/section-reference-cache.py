#!/usr/bin/env python3
"""Immutable, expiring reference/calibration snapshots; never cache clone verdicts."""
import hashlib
import json
import os
import re
import shutil
# Modified by IMSsensory (fork): subprocess runs the ref-dynamic classifier for the seed audit.
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
# Modified by IMSsensory (fork): ref-screenshot-asset.json left the key. It is the
# output of an IMPL gate (implRoot, scanned impl files, unique hashes of the
# sections/impl and sections/diff crops), rewritten by every verify run, so it moved
# the key between two runs with identical code and reference (es27 vs es28).
# section-capture-policy.json joined: it shapes the capture env of every pass.
REFERENCE_FILES = (
    'extracted.json', 'transition-spec.json', 'runtime-spec.json', 'section-map.json',
    'asset-substitution.json', 'paid-features.json', 'responsive-spec.json',
    'capture-inventory.json', 'dom.html', 'styles.css', 'computed-styles.json',
    'section-capture-policy.json',
)
REFERENCE_OUTPUTS = (
    'ref-sections.json', 'ref-runtime-sections.json', 'ref-scroll-positions.json',
    'ref-semantic-candidates.json',
)


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


# Modified by IMSsensory (fork): key_parts() builds the payload, cache_key() hashes
# it, explain() logs one digest per component so a miss names what moved.
# Modified by IMSsensory (fork): latka 77c (IMSsensory) - section-compare.sh
# reads `status` of <DIR>/ref-screenshot-asset.json in every pass, the ref/ref
# self-passes included; "fail" turns off the pass-by-dssim-strict and
# pass-by-perceptual tiers, so the self-pass FAIL rows (and the seed audit)
# depend on it. Only that bit enters the key; the impl counters stay out.
def _refshot_status(out: Path) -> str:
    try:
        data = json.loads((out / 'ref-screenshot-asset.json').read_text())
        return 'fail' if data.get('status', '') == 'fail' else 'clean'
    except (OSError, ValueError, AttributeError):
        return 'clean'


def key_parts(out: Path, url: str, env: Mapping[str, str]) -> dict:
    roots = {out.resolve()}
    if env.get('REF_ROOT_DIR'):
        roots.add(Path(env['REF_ROOT_DIR']).resolve())
    elif '/sections/viewports/' in str(out.resolve()):
        roots.add(Path(str(out.resolve()).split('/sections/viewports/')[0]))
    inputs = {}
    for root in sorted(roots):
        for name in REFERENCE_FILES:
            path = root / name
            inputs[str(path)] = digest(path) if path.is_file() else None
        for pattern in ('*.html', '*.css', 'reference_frames/*.png'):
            for path in sorted(root.glob(pattern)):
                if path.is_file():
                    inputs[str(path)] = digest(path)
        # Only captured-source directories are recursive. In particular,
        # impl/src/ref-css is generated output and must not invalidate this key.
        for folder in ('ref-css', 'css', 'resources', 'bundles', 'assets', 'reference_frames'):
            for path in sorted((root / folder).rglob('*')):
                if path.is_file():
                    inputs[str(path)] = digest(path)
    # Hash capture/comparison code too: same settings with different mechanics
    # are different baselines. This excludes all generated implementation code.
    for directory in (ROOT / 'ui_clone', ROOT / 'skills/visual-debug/scripts'):
        for path in sorted(directory.rglob('*')):
            if path.is_file() and path.suffix in ('.py', '.sh', '.js'):
                inputs[str(path.relative_to(ROOT))] = digest(path)
    # Modified by IMSsensory (fork): SECTION_REFERENCE_CACHE_KEEP (retention) is not
    # capture env; EXCLUDE_SELECTORS masks regions of every crop, so it is capture
    # env like DYNAMIC_SELECTORS, and no listed prefix covered it.
    settings = {key: value for key, value in env.items()
                if key.startswith(('VIEW', 'SECTION_', 'WAIT_', 'SKIP_', 'AGENT_BROWSER_',
                                   'DYNAMIC_', 'NO_', 'UI_CLONE_', 'MOTION_', 'PRESCROLL',
                                   'SCROLL_', 'AE_', 'DSSIM_', 'AUTO_MOTION_'))
                and key not in ('SECTION_FROZEN_RUN_NONCE', 'SECTION_REFERENCE_CACHE',
                                'SECTION_REFERENCE_CACHE_KEEP',
                                'UI_CLONE_REF_FROZEN_TTL_SEC')}
    settings['EXCLUDE_DYNAMIC'] = env.get('EXCLUDE_DYNAMIC', '1')
    settings['EXCLUDE_SELECTORS'] = env.get('EXCLUDE_SELECTORS', '')
    ttl = min(86400, max(1, int(env.get('UI_CLONE_REF_FROZEN_TTL_SEC', '3600'))))
    # Modified by IMSsensory (fork): no wall-clock expiryWindow in the key. The
    # window rolled the key at every TTL boundary, so an entry seeded at 14:59
    # was unreachable at 15:00. Expiry is still enforced: restore() refuses an
    # entry whose own creation age is >= ttl, and save() replaces such an entry.
    # Modified by IMSsensory (fork): latka 77c (IMSsensory) - perceptual veto bit.
    settings['ref-screenshot-asset.json:status'] = _refshot_status(out.resolve())
    return {'schema': 1, 'url': url, 'inputs': inputs, 'settings': settings,
            'ttl': ttl}


# Modified by IMSsensory (fork): key = sha256 of key_parts(); helpers below log the
# components, compare them with the newest entry and prune old entries.
def digest_parts(parts: Mapping) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def cache_key(out: Path, url: str, env: Mapping[str, str]) -> str:
    return digest_parts(key_parts(out, url, env))


def _short(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:12]


def _split_inputs(parts: Mapping) -> tuple[dict, dict]:
    """Code inputs are repo-relative paths; reference inputs are absolute."""
    inputs = parts.get('inputs') or {}
    code = {k: v for k, v in inputs.items() if not Path(k).is_absolute()}
    ref = {k: v for k, v in inputs.items() if Path(k).is_absolute()}
    return code, ref


def component_digests(parts: Mapping) -> dict:
    """Short digest per key component: ref url, capture code, reference inputs, env, ttl."""
    code, ref = _split_inputs(parts)
    settings = parts.get('settings') or {}
    return {'url': _short(parts.get('url')), 'code': f'{len(code)}:{_short(code)}',
            'refInputs': f'{len(ref)}:{_short(ref)}',
            'settings': f'{len(settings)}:{_short(settings)}', 'ttl': str(parts.get('ttl'))}


def describe_change(old: Mapping, new: Mapping) -> str:
    changed = []
    if old.get('url') != new.get('url'):
        changed.append('url')
    for index, label in ((0, 'code'), (1, 'refInputs')):
        before, after = _split_inputs(old)[index], _split_inputs(new)[index]
        names = sorted(name for name in set(before) | set(after)
                       if before.get(name) != after.get(name))
        if names:
            shown = ', '.join(Path(name).name for name in names[:5])
            changed.append(f'{label}[{len(names)}: {shown}]')
    before_env, after_env = old.get('settings') or {}, new.get('settings') or {}
    names = sorted(name for name in set(before_env) | set(after_env)
                   if before_env.get(name) != after_env.get(name))
    if names:
        changed.append(f'settings[{", ".join(names)}]')
    if old.get('ttl') != new.get('ttl'):
        changed.append('ttl')
    return 'changed: ' + '; '.join(changed) if changed else 'no component changed'


def _newest_parts(base: Path, skip: str):
    best = None
    if not base.is_dir():
        return None
    for path in base.iterdir():
        if (path.name == skip or path.name.startswith('.') or path.is_symlink()
                or not path.is_dir()):
            continue
        try:
            manifest = json.loads((path / 'manifest.json').read_text())
            created = float(manifest['created'])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if best is None or created > best[0]:
            best = (created, path.name, manifest.get('keyParts'))
    return None if best is None else (best[1], best[2])


def explain(out: Path, url: str, env: Mapping[str, str]) -> str:
    parts = key_parts(out, url, env)
    key = digest_parts(parts)
    line = (f'section-compare-frozen: reference cache key={key[:12]} components: '
            + ' '.join(f'{name}={value}' for name, value in component_digests(parts).items()))
    base = out / '.section-reference-cache'
    target = base / key
    if (target / 'manifest.json').is_file():
        line += '; entry ' + ('live' if _live_entry(target, env_ttl(env)) else 'expired')
    else:
        line += '; no entry for this key'
    newest = _newest_parts(base, key)
    if newest is not None:
        name, old = newest
        line += (f'; vs newest entry {name[:12]}: '
                 + (describe_change(old, parts) if old else 'entry predates the component log'))
    return line


def prune(base: Path, ttl: int, keep: int, current: str | None = None) -> list:
    """Drop expired entries and stale temp dirs, then keep only the newest `keep`."""
    now = time.time()
    removed: list = []
    live: list = []
    for path in sorted(base.iterdir()):
        if path.is_symlink() or not path.is_dir():
            continue
        if path.name.startswith(('.pending-', '.expired-')):
            try:
                stale = now - path.stat().st_mtime >= max(ttl, 3600)
            except OSError:
                continue
            if stale:
                shutil.rmtree(path, ignore_errors=True)
                removed.append(path.name)
            continue
        if path.name.startswith('.'):
            continue
        if path.name == current:
            live.append((float('inf'), path))
            continue
        try:
            created = float(json.loads((path / 'manifest.json').read_text())['created'])
        except (OSError, ValueError, KeyError, TypeError):
            created = None
        if created is None or not 0 <= now - created < ttl:
            shutil.rmtree(path, ignore_errors=True)
            removed.append(path.name)
        else:
            live.append((created, path))
    live.sort(key=lambda item: item[0], reverse=True)
    for _created, path in live[max(1, keep):]:
        shutil.rmtree(path, ignore_errors=True)
        removed.append(path.name)
    return removed


def allowed(name: str) -> bool:
    parts = Path(name).parts
    if not parts or parts[0] != 'sections' or '..' in parts:
        return False
    local = parts[1:]
    if len(local) >= 3 and local[0] == 'viewports':
        if not re.fullmatch(r'\d+x\d+', local[1]) or local[2] != 'sections':
            return False
        local = local[3:]
    return ((len(local) == 1 and local[0] in REFERENCE_OUTPUTS)
            or (len(local) == 2 and local[0] in ('ref', 'ref-calib')
                and local[1].endswith('.png')))


def complete(files: Iterable[str]) -> bool:
    groups: dict[str, set[str]] = {}
    for name in files:
        path = Path(name)
        group = path.parent.parent if path.suffix == '.png' else path.parent
        groups.setdefault(str(group), set()).add(name)
    return bool(groups) and all(
        f'{group}/ref-sections.json' in names
        and any(name.startswith(f'{group}/ref/') for name in names)
        and {Path(name).name for name in names if name.startswith(f'{group}/ref/')}
        == {Path(name).name for name in names if name.startswith(f'{group}/ref-calib/')}
        for group, names in groups.items())


# Modified by IMSsensory (fork): helpers for save(). A group is the directory
# holding ref-sections.json (sections/ or sections/viewports/<WxH>/sections).
def _group(name: str) -> str:
    path = Path(name)
    return str(path.parent.parent if path.suffix == '.png' else path.parent)


def _drop_stale_groups(files: dict[str, str]) -> dict[str, str]:
    """Ignore a group made only of leftover JSON (no ref-sections.json, no crop).

    A multi-viewport run never rewrites top-level sections/ref-runtime-sections.json,
    ref-scroll-positions.json or ref-semantic-candidates.json left by an older
    single-viewport run; before this, that orphan group made complete() false and
    no entry was ever written. A group with any crop or ref-sections.json is kept,
    so a partially captured group still fails complete().
    """
    groups: dict[str, set[str]] = {}
    for name in files:
        groups.setdefault(_group(name), set()).add(name)
    live = {group for group, names in groups.items()
            if f'{group}/ref-sections.json' in names
            or any(name.endswith('.png') for name in names)}
    return {name: value for name, value in files.items() if _group(name) in live}


def _live_entry(target: Path, ttl: int) -> bool:
    try:
        manifest = json.loads((target / 'manifest.json').read_text())
        age = time.time() - manifest['created']
        return manifest.get('schema') == 1 and 0 <= age < ttl
    except (OSError, ValueError, KeyError, TypeError):
        return False


# Modified by IMSsensory (fork): seed audit stored in the manifest; an EXPIRED
# (or unreadable) entry for the same key is replaced, because keys no longer roll
# hourly. A live entry is still never refreshed or overwritten.
# Modified by IMSsensory (fork): parts (the key payload) lands in the manifest for
# explain(); after a successful write, expired and surplus entries are pruned.
def save(out: Path, key: str, seed: Mapping | None = None, ttl: int = 3600,
         parts: Mapping | None = None, keep: int = 3) -> bool:
    base = out / '.section-reference-cache'
    base.mkdir(exist_ok=True)
    target = base / key
    if target.is_symlink():
        return False
    if target.exists():
        if _live_entry(target, ttl):
            return False  # Live entries are never refreshed or overwritten.
        expired = Path(tempfile.mkdtemp(prefix='.expired-', dir=base))
        target.rename(expired / 'entry')
        shutil.rmtree(expired)
    files = {str(path.relative_to(out)): digest(path)
             for path in (out / 'sections').rglob('*')
             if path.is_file() and not path.is_symlink()
             and allowed(str(path.relative_to(out)))}
    files = _drop_stale_groups(files)
    if not complete(files):
        return False
    temporary = Path(tempfile.mkdtemp(prefix='.pending-', dir=base))
    try:
        for name in files:
            dest = temporary / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out / name, dest)
        # Modified by IMSsensory (fork): keyParts stored; prune after the write.
        (temporary / 'manifest.json').write_text(json.dumps(
            {'schema': 1, 'key': key, 'created': time.time(), 'files': files,
             'seed': dict(seed or {}), 'keyParts': dict(parts or {})}))
        temporary.rename(target)
        prune(base, ttl, keep, key)
        return True
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def restore(out: Path, key: str, ttl: int) -> bool:
    target = out / '.section-reference-cache' / key
    try:
        if target.is_symlink() or (target / 'manifest.json').is_symlink():
            return False
        manifest = json.loads((target / 'manifest.json').read_text())
        age = time.time() - manifest['created']
        if manifest.get('schema') != 1 or manifest['key'] != key or not 0 <= age < ttl:
            return False
        files = manifest['files']
        if not isinstance(files, dict) or not complete(files):
            return False
        for name, checksum in files.items():
            path = target / name
            if (not allowed(name) or any(p.is_symlink() for p in (path, *path.parents))
                    or not path.is_file() or digest(path) != checksum):
                return False
            if path.suffix == '.json':
                json.loads(path.read_text())
            dest = out / name
            if any(p.is_symlink() for p in (dest, *dest.parents)):
                return False
        # Validation completes before altering output. Remove stale reference
        # files only; clone crops, matches and verdicts are never restored.
        for path in (out / 'sections').rglob('*'):
            if path.is_file() and allowed(str(path.relative_to(out))):
                path.unlink()
        for name in files:
            dest = out / name
            if any(p.is_symlink() for p in (dest, *dest.parents)):
                return False
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(target / name, dest)
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


# Modified by IMSsensory (fork): seed audit. A reference pass that exited 1 may
# seed the cache only when every FAIL row of that pass is a section the reference
# itself cannot self-match (ref vs ref-calib through lib/ref-dynamic-classify.py,
# the same classifier and thresholds PASS 2B applies before its verdict).
SEED_DIR = '.frozen-seed'
_EXIT_RE = re.compile(r'^\[(\d+x\d+)\] exit: (\d+)\s*$')
_FAILING = ('fail', 'saturated')


def env_ttl(env: Mapping[str, str]) -> int:
    return min(86400, max(0, int(env.get('UI_CLONE_REF_FROZEN_TTL_SEC', '3600'))))


# Modified by IMSsensory (fork): cap on entries kept after a write (newest first).
def env_keep(env: Mapping[str, str]) -> int:
    return min(50, max(1, int(env.get('SECTION_REFERENCE_CACHE_KEEP', '3'))))


def group_dirs(out: Path) -> list[Path]:
    viewports = sorted(path / 'sections'
                       for path in (out / 'sections' / 'viewports').glob('*')
                       if path.is_dir())
    return viewports or [out / 'sections']


def _mtime(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def snapshot(out: Path, phase: str, stamp: Path) -> dict:
    """Record this phase's per-section rows; rows older than the stamp are stale."""
    since = _mtime(stamp)
    groups: dict[str, dict] = {}
    dirs = group_dirs(out)
    for group in dirs:
        written = _mtime(group / 'result.json')
        entry: dict = {'fresh': since is not None and written is not None and written >= since}
        try:
            data = json.loads((group / 'result.json').read_text(encoding='utf-8'))
            entry['summary'] = data['summary']
            entry['rows'] = [{'name': row['name'], 'status': row['status'],
                              'severity': row.get('severity')} for row in data['sections']]
        except (OSError, ValueError, KeyError, TypeError):
            entry['fresh'] = False
        groups[str(group.relative_to(out))] = entry
    exits = None
    if dirs != [out / 'sections']:
        exits = {}
        aggregate = out / 'sections' / 'result.txt'
        written = _mtime(aggregate)
        if since is not None and written is not None and written >= since:
            for line in aggregate.read_text(encoding='utf-8', errors='replace').splitlines():
                match = _EXIT_RE.match(line)
                if match:
                    exits[match.group(1)] = int(match.group(2))
    record = {'schema': 1, 'phase': phase, 'groups': groups, 'viewportExits': exits}
    folder = out / 'sections' / SEED_DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{phase}.json').write_text(json.dumps(record, indent=2, sort_keys=True))
    return record


def phase_failures(record, rc: int, groups: list[str]) -> tuple[dict | None, str]:
    """Return {group: [FAIL section names]} that fully explain rc, or (None, reason)."""
    if rc != 1:
        return None, f'rc={rc}; only 0, or 1 explained by FAIL rows, may seed'
    if not isinstance(record, dict) or not isinstance(record.get('groups'), dict):
        return None, 'no seed snapshot'
    exits = record.get('viewportExits')
    if exits is not None and set(exits) != {Path(group).parent.name for group in groups}:
        return None, f'viewport exits {exits} do not cover {groups}'
    found: dict[str, list[str]] = {}
    for group in groups:
        if exits is not None:
            code = exits[Path(group).parent.name]
            if code == 0:
                found[group] = []
                continue
            if code != 1:
                return None, f'{group}: viewport exit {code}'
        entry = record['groups'].get(group)
        if not isinstance(entry, dict) or not entry.get('fresh'):
            return None, f'{group}: result.json missing or not from this pass'
        failing = []
        for row in entry.get('rows') or []:
            status = row.get('status')
            if status in _FAILING:
                failing.append(row.get('name'))
            elif status == 'pass' or (status == 'unknown'
                                      and row.get('severity') == 'dynamic-parity'):
                continue
            else:
                return None, f'{group}: row {row.get("name")} has status {status}'
        summary = entry.get('summary') or {}
        if not failing or summary.get('fail') != len(failing) or summary.get('skip', 0) != 0:
            return None, f'{group}: FAIL rows {failing} do not explain rc=1 (summary {summary})'
        found[group] = failing
    # Modified by IMSsensory (fork): latka 77c (IMSsensory) - fail-closed: rc=1
    # with every viewport at exit 0 and no FAIL row anywhere is not explained.
    if not any(found.values()):
        return None, f'rc=1 but no FAIL row in any group (viewport exits {exits})'
    return found, 'ok'


def dynamic_sections(group: Path, env: Mapping[str, str]) -> set[str] | None:
    """Ref-proven dynamic sections of a group, computed exactly as PASS 2B does."""
    classifier = Path(__file__).resolve().parent / 'lib' / 'ref-dynamic-classify.py'
    if not classifier.is_file():
        return None
    with tempfile.TemporaryDirectory(prefix='seed-classify-') as scratch:
        work = Path(scratch)
        for name in ('ref', 'ref-calib'):
            (work / name).mkdir()
            for png in sorted((group / name).glob('*.png')):
                shutil.copyfile(png, work / name / png.name)
        child = {**env,
                 'SECTION_DYNAMIC_THRESHOLD': env.get('SECTION_DYNAMIC_REF_SELF_AE_PER_MPX', '2000'),
                 'SECTION_FUZZ': env.get('SECTION_FUZZ', '8%'),
                 'PYTHONPATH': os.pathsep.join(
                     part for part in (str(ROOT), env.get('PYTHONPATH', '')) if part)}
        try:
            proc = subprocess.run([sys.executable, str(classifier), str(work)], env=child,
                                  capture_output=True, text=True, timeout=900, check=False)
            if proc.returncode != 0:
                return None
            data = json.loads((work / 'ref-dynamic.json').read_text())
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    if not isinstance(data, dict):
        return None
    return {name for name, rec in data.items()
            if isinstance(rec, dict) and rec.get('dynamic') is True}


def seed_decision(out: Path, pass1_rc: int, calib_rc: int,
                  env: Mapping[str, str]) -> tuple[bool, str, dict]:
    groups = [str(group.relative_to(out)) for group in group_dirs(out)]
    seed: dict = {'pass1Rc': pass1_rc, 'calibRc': calib_rc,
                  'toleratedDynamicFailures': {}, 'refDynamic': {}}
    if pass1_rc == 0 and calib_rc == 0:
        return True, 'pass 1 and pass 2a exited 0', seed
    failures: dict[str, dict] = {}
    for phase, rc in (('pass1', pass1_rc), ('calib', calib_rc)):
        if rc == 0:
            continue
        try:
            record = json.loads((out / 'sections' / SEED_DIR / f'{phase}.json').read_text())
        except (OSError, ValueError):
            record = None
        found, reason = phase_failures(record, rc, groups)
        if found is None:
            return False, f'{phase}: {reason}', seed
        failures[phase] = found
    for group in groups:
        names = {name for found in failures.values() for name in found.get(group, [])}
        if not names:
            continue
        dynamic = dynamic_sections(out / group, env)
        if dynamic is None:
            return False, f'{group}: ref-dynamic classification unavailable', seed
        static = sorted(names - dynamic)
        if static:
            return False, f'{group}: FAIL on sections the reference self-matches: {static}', seed
        seed['refDynamic'][group] = sorted(dynamic)
        seed['toleratedDynamicFailures'][group] = {
            phase: sorted(found[group]) for phase, found in failures.items() if found.get(group)}
    return True, 'nonzero rc explained only by ref-dynamic sections', seed


def main() -> int:
    mode, directory, value = sys.argv[1:4]
    out = Path(directory).resolve()
    if mode == 'key':
        print(cache_key(out, value, os.environ))
        return 0
    # Modified by IMSsensory (fork): one stdout line with the key components.
    if mode == 'explain':
        print(explain(out, value, os.environ))
        return 0
    if mode == 'save':
        try:
            # Modified by IMSsensory (fork): retention cap from env.
            return 0 if save(out, value, None, env_ttl(os.environ),
                             keep=env_keep(os.environ)) else 1
        except OSError:
            return 1
    if mode == 'snapshot':
        try:
            snapshot(out, value, Path(sys.argv[4]))
        except OSError:
            pass
        return 0
    if mode == 'seed-save':
        try:
            pass1_rc, calib_rc = int(sys.argv[4]), int(sys.argv[5])
        except (IndexError, ValueError):
            print('section-compare-frozen: reference cache NOT saved: bad rc arguments')
            return 1
        ok, reason, seed = seed_decision(out, pass1_rc, calib_rc, os.environ)
        # Modified by IMSsensory (fork): optional 6th argument (ref url) lets the entry
        # store its key components; parts that no longer hash to the key (inputs
        # moved during the run) are flagged in the reason and in the manifest.
        parts = None
        if len(sys.argv) > 6:
            parts = key_parts(out, sys.argv[6], os.environ)
            if digest_parts(parts) != value:
                reason += '; key inputs moved during the run'
                parts = {**parts, 'movedDuringRun': True}
        saved = False
        if ok:
            try:
                saved = save(out, value, seed, env_ttl(os.environ), parts,
                             env_keep(os.environ))
            except OSError:
                saved = False
            if not saved:
                reason += '; live entry already present or capture incomplete'
        tolerated = json.dumps(seed['toleratedDynamicFailures'], sort_keys=True)
        print(f'section-compare-frozen: reference cache {"saved" if saved else "NOT saved"} '
              f'(pass1 rc={pass1_rc}, pass2a rc={calib_rc}, key={value[:12]}): {reason}; '
              f'tolerated dynamic FAIL rows: {tolerated}')
        # Modified by IMSsensory (fork): components ride on the line the run log keeps.
        if parts is not None:
            print('section-compare-frozen: reference cache key components: '
                  + ' '.join(f'{name}={val}' for name, val in component_digests(parts).items()))
        return 0 if saved else 1
    ttl = env_ttl(os.environ)
    if not restore(out, value, ttl):
        return 1
    try:
        manifest = json.loads((out / '.section-reference-cache' / value / 'manifest.json').read_text())
        print('section-compare-frozen: cache entry seed: '
              + json.dumps(manifest.get('seed', {}), sort_keys=True))
    except (OSError, ValueError):
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
