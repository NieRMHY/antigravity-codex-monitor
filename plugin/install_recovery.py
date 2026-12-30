"""Resume an approved, verified in-place update after the host stops Monitor.

The app can kill the entire process tree on a plugin change. There is no
reliable finally block in that case. Keep two atomic, private records with
the changed bytes, independent of the download and installer directories.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import re
import sqlite3
import sys
import threading
import time
import uuid
import zipfile
import tempfile

if __package__:
    from .dispatch_log import locked, retry_sharing
else:
    from dispatch_log import locked, retry_sharing


NAME = 'antigravity-codex-monitor'
PENDING = '.monitor-pending-update'
BOOT_DIR = '_monitor_boot'
BACKUP = BOOT_DIR + '/pending.bak'
ROLLBACK = BOOT_DIR + '/pending.undo'
ABORT = BOOT_DIR + '/rolling-back'
MANIFEST = 'plugin.json'
# Install both entry points before changing the code they import.
BOOT = ('server.py', 'event_followup.py')
BOOT_LIBS = ('codex_paths.py', 'monitor_language.py', 'dispatch_log.py', 'codex_context.py',
             'install_recovery.py', 'updates.py', 'dsh_groups.py', 'mcp_handoff.py')


PERSONAL = 'rules/AGENTS.local.md'
ON_DEMAND = 'rules/monitor-on-demand.md'
LOCAL_RULES = (PERSONAL, ON_DEMAND)


def personal_path(name):
    return Path(name).as_posix().casefold() in {rule.casefold() for rule in LOCAL_RULES}


def personal_rule(root, name=PERSONAL):
    """Read only the installed file. Never serialize it into a recovery plan."""
    if name not in LOCAL_RULES:
        raise ValueError('Unknown local rule')
    directory = root / 'rules'
    path = root / name
    for entry in (root, directory, path):
        try:
            info = entry.lstat()
        except FileNotFoundError:
            return None
        if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 1024
                or not (stat.S_ISREG if entry == path else stat.S_ISDIR)(info.st_mode)):
            raise ValueError(f'Unsafe personal rule path: {entry}')
    with path.open('rb') as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())) or path.resolve() != path:
            raise ValueError(f'Personal rule changed during upgrade: {path}')
        return stream.read()


def local_rules(root):
    return {name: personal_rule(root, name) for name in LOCAL_RULES}


def _digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _path(root, name):
    # Never use an absolute destination, redirection or a path outside the
    # installation, even when processing an incomplete or damaged record.
    rel = Path(name)
    dest = root / rel
    if (not rel.parts or rel.anchor or '..' in rel.parts or ':' in name or '\\' in name
            or rel.as_posix() != name or name.startswith(PENDING) or rel.parts[0] == BOOT_DIR
            or dest.resolve() != dest
            or not dest.is_relative_to(root) or dest.is_symlink()):
        raise ValueError('Unsafe Monitor update path')
    return dest


_ANY = object()


def _write(path, data, mode=0o600, expected=_ANY):
    def publish(tmp=None):
        if expected is not _ANY and (path.is_symlink() or _read(path) != expected):
            raise ValueError(f'Monitor file changed during update: {path.name}')
        if tmp is None:
            path.unlink(missing_ok=True)
        else:
            os.replace(tmp, path)
    if data is None:
        retry_sharing(publish)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.monitor-write-')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, mode & 0o777)
        retry_sharing(publish, tmp)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _record(root, staged, stale, protected, change, sidecar):
    local_rules(root)
    files = {}
    for source in staged.rglob('*'):
        if not source.is_file() or '__pycache__' in source.relative_to(staged).parts:
            continue
        name = source.relative_to(staged).as_posix()
        if personal_path(name):
            continue
        path = _path(root, name)
        if any(path.is_relative_to(home) or home.is_relative_to(path) for home in protected):
            raise ValueError('Monitor update overlaps a protected directory')
        old, new = _read(path), source.read_bytes()
        if name == 'workspace-names.json' and old is not None:
            continue  # An installed policy is user-owned, including edits during verification.
        if old != new:
            files[name] = [_digest(old), base64.b64encode(new).decode('ascii'),
                           stat.S_IMODE(source.stat().st_mode)]
    for path in stale:
        name = path.relative_to(root).as_posix()
        if personal_path(name):
            continue
        old = _read(_path(root, name))
        if old is not None and name not in files:
            files[name] = [_digest(old), None, 0]
    desktop = None
    if change:
        patch, before, after = change
        desktop = [str(patch), _digest(before), _digest(after)]
    return dict(format=1, target=str(root), files=files, desktop=desktop, sidecar=sidecar)


class InvalidRecord(ValueError):
    """An unusable record must not block a working MCP or authorize writes."""


def pending(root):
    return (root / PENDING).is_file() or (
        (root / BOOT_DIR / '.owned').is_file() and
        any((root / name).is_file() for name in (BACKUP, ROLLBACK)))


def _encode(plan):
    data = json.dumps(plan, ensure_ascii=True, separators=(',', ':')).encode()
    return _digest(data).encode() + b'\n' + data


def _save(root, plan):
    _write(root / PENDING, _encode(plan))


def _reverse(root, plan, change):
    """Reverse only files whose live bytes still match the interrupted write."""
    files = {}
    for name, (before, encoded, _) in plan['files'].items():
        path = _path(root, name)
        original = _read(path)
        if _digest(original) != before:
            raise ValueError(f'Monitor file changed during preparation: {name}')
        installed = base64.b64decode(encoded, validate=True) if encoded is not None else None
        files[name] = [_digest(installed), base64.b64encode(original).decode('ascii') if original is not None else None,
                       stat.S_IMODE(path.stat().st_mode) if original is not None else 0]
    desktop, profile = None, None
    if change:
        path, before, after = change
        desktop = [str(path), _digest(after), _digest(before)]
        profile = base64.b64encode(before).decode('ascii') if before is not None else None
    return dict(format=1, target=str(root), files=files, desktop=desktop, sidecar=False,
                rollback=True, profile=profile)


def _validate(root, plan):
    if (not isinstance(plan, dict) or plan.get('format') != 1 or plan.get('target') != str(root)
            or not isinstance(plan.get('files'), dict) or type(plan.get('sidecar')) is not bool
            or 'desktop' not in plan):
        raise InvalidRecord('Invalid Monitor update record')
    def digest(value):
        return value is None or (isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value))
    if type(plan.get('rollback', False)) is not bool:
        raise InvalidRecord('Invalid Monitor update direction')
    armed = plan.get('armed', {})
    if not isinstance(armed, dict) or any(k not in BOOT or not digest(v) for k, v in armed.items()):
        raise InvalidRecord('Invalid Monitor entry points')
    desktop = plan['desktop']
    if desktop is not None and not (isinstance(desktop, list) and len(desktop) == 3
            and isinstance(desktop[0], str) and all(digest(x) for x in desktop[1:])):
        raise InvalidRecord('Invalid desktop update')
    if plan.get('rollback') and desktop:
        encoded = plan.get('profile')
        original = base64.b64decode(encoded, validate=True) if encoded is not None else None
        if _digest(original) != desktop[2]:
            raise InvalidRecord('Invalid previous desktop configuration')
    for name, spec in plan['files'].items():
        _path(root, name)
        if not isinstance(spec, list) or len(spec) != 3:
            raise InvalidRecord('Invalid Monitor file entry')
        before, encoded, mode = spec
        if not digest(before) or type(mode) is not int or not 0 <= mode <= 0o7777:
            raise InvalidRecord('Invalid Monitor file metadata')
        if encoded is not None:
            if not isinstance(encoded, str):
                raise InvalidRecord('Invalid Monitor file content')
            base64.b64decode(encoded, validate=True)


def _load(root, name=PENDING):
    marker = root / name
    if marker.resolve() != marker or marker.is_symlink():
        raise InvalidRecord('Invalid Monitor update record path')
    expected, _, data = marker.read_bytes().partition(b'\n')
    if expected != _digest(data).encode():
        raise InvalidRecord('Incomplete Monitor update record')
    try:
        plan = json.loads(data)
        _validate(root, plan)
    except (ValueError, TypeError, RecursionError) as error:
        raise InvalidRecord('Invalid Monitor update record') from error
    return plan


def _read_plan(root):
    # The second copy is committed before the first live file changes. Both
    # contain the same approved bytes. Never merge two different records.
    owned = (root / BOOT_DIR / '.owned').is_file()
    if owned and (root / ABORT).is_file():
        # An interrupted rollback must not restart the failed install.
        plan = _load(root, ROLLBACK)
        if not plan.get('rollback'):
            raise InvalidRecord('Missing Monitor rollback plan')
        return plan
    plan = None
    for name in ((PENDING, BACKUP, ROLLBACK) if owned else (PENDING,)):
        if name == ROLLBACK and plan is not None:
            break
        path = root / name
        if not path.is_file():
            continue
        try:
            candidate = _load(root, name)
            if bool(candidate.get('rollback')) != (name == ROLLBACK):
                raise InvalidRecord('Incorrect Monitor update record type')
        except InvalidRecord:
            if path.resolve() == path and not path.is_symlink():
                quarantine = root / (PENDING + '.damaged-' + uuid.uuid4().hex)
                retry_sharing(path.rename, quarantine)
            print(f'Monitor ignored a damaged update record: {name}', file=sys.stderr)
            continue
        if plan is not None and candidate != plan:
            raise InvalidRecord('Conflicting Monitor recovery records')
        plan = candidate
    return plan


# Legacy entry points do not know how to look for a prepared update. Put a
# dormant hook in front of them before the first recovery record goes live.
# Until the private directory is ready, the unmodified old body still runs.
_LEGACY_HOOK = b'''# Monitor upgrade entry v1
if __name__ == "__main__":
    from pathlib import Path as _MonitorPath
    _monitor_root = _MonitorPath(__file__).resolve().parent
    _monitor_boot = _monitor_root / "_monitor_boot"
    if _monitor_boot.resolve() == _monitor_boot and (_monitor_boot / ".owned").is_file():
        try:
            from _monitor_boot import install_recovery as _monitor_recovery
        except ImportError:
            if (_monitor_boot / ".owned").is_file():
                raise
        else:
            _monitor_recovery.enter(_monitor_root, __file__)
    if not _MonitorPath(__file__).read_bytes().startswith(b"# Monitor upgrade entry v1"):
        import runpy
        runpy.run_path(__file__, run_name="__main__")
        raise SystemExit(0)
'''


def _arm_entries(root, staged, plan, reverse):
    """Prepare compatible entry points before publishing the recovery package."""
    digests, entries = {}, []
    for name in BOOT:
        change = plan['files'].get(name)
        if not change or change[0] is None:
            continue
        path = _path(root, name)
        old = path.read_bytes()
        if _digest(old) != change[0]:
            raise ValueError(f'Monitor entry point changed: {name}')
        if old.startswith(_LEGACY_HOOK) or b'install_recovery.enter(' in old:
            continue
        hook = _LEGACY_HOOK + old
        compile(hook, str(path), 'exec', dont_inherit=True)
        mode = path.stat().st_mode
        ready = staged.parent / ('entry-' + name)
        with ready.open('xb') as stream:
            stream.write(hook)
            stream.flush()
            os.fsync(stream.fileno())
        ready.chmod(mode & 0o777)
        entries.append((ready, path, old, mode, hook))
        digests[name] = _digest(hook)
    plan['armed'] = reverse['armed'] = digests
    return entries


def enter(root, entry):
    """Only a busy startup needs a live handoff. Normal launches stay direct."""
    worker = '--monitor-recovery-worker' in sys.argv
    if worker:
        return 'busy'
    handoff = None
    if Path(entry).name == 'server.py' and pending(root):
        try:
            if __package__:
                from . import mcp_handoff as handoff
            else:
                import mcp_handoff as handoff
        except ImportError:
            if pending(root):
                raise
    status = startup(root)
    if status in ('busy', 'deferred') and handoff is not None:
        handoff.serve(root, pending, conflict=status == 'deferred')
        raise SystemExit(0)
    return status


def _prepare_boot(root, staged, plan, reverse, undo):
    # Prepare the verified recovery code as a unit, outside the live module
    # namespace. The first replace of server.py can then recover on its own,
    # even on a release with no install_recovery.py or older dependencies.
    entries = _arm_entries(root, staged, plan, reverse)
    folder = staged.parent / BOOT_DIR
    folder.mkdir(mode=0o700)
    (folder / '__init__.py').touch()
    (folder / '.owned').touch()
    for name in (*BOOT_LIBS, 'messages.en.json'):
        shutil.copyfile(staged / name, folder / name)
    shutil.copytree(staged / '_yaml', folder / '_yaml', ignore=shutil.ignore_patterns('__pycache__'))
    # Host discovery must never see a second unpacked manifest here.
    # This image is independent of which live file replacement got interrupted.
    # Extraction in a different time zone can move a DOS epoch timestamp
    # into 1979. Clamp the reader's metadata without changing source files.
    with zipfile.ZipFile(folder / "reader.zip", "x", zipfile.ZIP_DEFLATED, strict_timestamps=False) as reader:
        for path in staged.rglob("*"):
            rel = path.relative_to(staged)
            if path.is_file() and rel.parts[0] not in ("desktop-bridge", "mcp_config.json") and "__pycache__" not in rel.parts:
                reader.write(path, rel.as_posix())
    # Both recovery directions are complete before the first live replace.
    for name, record in ((BACKUP, plan), (ROLLBACK, reverse)):
        with (staged.parent / name).open('xb') as stream:
            stream.write(_encode(record))
            stream.flush()
            os.fsync(stream.fileno())
    # Until publication a reload still runs the legacy application. From the
    # instant the ready package is visible, both entry points can resume it.
    for ready, path, old, mode, hook in entries:
        if path.read_bytes() != old:
            raise ValueError(f'Monitor entry point changed: {path.name}')
        undo.append((path, old, mode, hook))
        def arm():
            if path.read_bytes() != old or path.is_symlink():
                raise ValueError(f'Monitor entry point changed: {path.name}')
            ready.replace(path)
        retry_sharing(arm)
    dest = root / BOOT_DIR
    if not dest.exists():
        folder.rename(dest)
        return
    # A Windows watcher can keep even an empty directory open. Reuse only
    # its empty skeleton, with the readiness flag last, before any live swap.
    if (dest.resolve() != dest or not dest.is_dir() or any(
            p.resolve() != p or not p.is_dir() or p.relative_to(dest).as_posix() not in
            ('_yaml', '__pycache__', '_yaml/__pycache__') for p in dest.rglob('*'))):
        raise FileExistsError('Monitor recovery directory already in use')
    (dest / '.incomplete').touch(exist_ok=False)
    for path in folder.rglob('*'):
        if path.is_file() and path.name != '.owned':
            output = dest / path.relative_to(folder)
            output.parent.mkdir(parents=True, exist_ok=True)
            retry_sharing(path.replace, output)
    retry_sharing((folder / '.owned').replace, dest / '.owned')
    (dest / '.incomplete').unlink(missing_ok=True)


def _retire_boot(root):
    folder = root / BOOT_DIR
    if not folder.is_dir() or folder.resolve() != folder:
        return
    # Only remove files from the private copy we created. A leftover from a
    # stopped process must not prevent the next approved upgrade.
    owner = folder / '.owned'
    incomplete = folder / '.incomplete'
    if not any(p.is_file() and not p.is_symlink() and p.stat().st_size == 0 for p in (owner, incomplete)):
        return
    retired = root / (BOOT_DIR + '-old-' + uuid.uuid4().hex)
    try:
        folder.rename(retired)
    except OSError:
        # Directory change notifications can deny a rename of the entire
        # tree even though its files are no longer in use. The installer
        # holds the exclusive lock here. Disarm before retiring in place.
        if pending(root):
            return
        # Keep an ownership flag until the last file is gone. If the host
        # stops us here the next install can safely finish the cleanup.
        try:
            if owner.is_file():
                retry_sharing(owner.replace, incomplete)
            for path in sorted(folder.rglob('*'), key=lambda p: len(p.parts), reverse=True):
                if path == incomplete or path.resolve() != path:
                    continue
                if path.is_dir():
                    try:
                        path.rmdir()
                    except OSError:
                        pass
                else:
                    retry_sharing(path.unlink, missing_ok=True)
            incomplete.unlink(missing_ok=True)
            folder.rmdir()
        except OSError:
            pass
        return
    shutil.rmtree(retired, ignore_errors=True)


def _complete(root):
    # If killed during cleanup, a remaining forward record is safe to replay.
    boot = root / BOOT_DIR
    owned = boot.resolve() == boot and (boot / '.owned').is_file()
    aborting = owned and (root / ABORT).is_file()
    if owned and not aborting:
        retry_sharing((root / ROLLBACK).unlink, missing_ok=True)
    retry_sharing((root / PENDING).unlink, missing_ok=True)
    if owned:
        retry_sharing((root / BACKUP).unlink, missing_ok=True)
        if aborting:
            retry_sharing((root / ROLLBACK).unlink, missing_ok=True)
        _retire_boot(root)


def _apply(root, plan, undo, *, repair=False):
    # Validate the entire plan before touching any files. Replaying a value
    # already installed is a no-op, including after a second interruption.
    local_rules(root)
    writes = {}
    conflicts = []
    for name, (before, encoded, mode) in plan['files'].items():
        if personal_path(name):
            continue
        path = _path(root, name)
        new = base64.b64decode(encoded, validate=True) if encoded is not None else None
        old = _read(path)
        if old == new:
            continue
        armed = plan.get('armed', {}).get(name) if name in BOOT else None
        if _digest(old) != before and not (armed and _digest(old) == armed):
            if name in ('mcp_config.json', 'workspace-names.json') or name.endswith('.pyc'):
                continue  # Never roll back a user's edits or a regenerated cache.
            if not repair:
                if (root / BOOT_DIR / ".owned").is_file():
                    _write(root / BOOT_DIR / "conflict", name.encode("utf-8"))
                raise ValueError(f'Monitor file changed during update: {name}')
            conflicts.append((name, old))
        writes[name] = (path, old, new, mode)

    if conflicts:
        # Explicit local repair/uninstall only. Never overwrite an intervening
        # edit on automatic recovery or let a backup reside inside the plugin.
        folder = root.parent.parent / "plugin-backups" / NAME / ("conflict-" + uuid.uuid4().hex)
        if folder.resolve() != folder:
            raise ValueError("Redirected backup directory")
        folder.mkdir(parents=True, mode=0o700)
        for name, data in conflicts:
            if data is not None:
                _write(_path(folder, name), data, expected=None)
                if (folder / name).read_bytes() != data:
                    raise OSError("Cannot verify conflict backup")
        print(f"Monitor recovery backup: {folder}", file=sys.stderr)

    def apply(name):
        if name not in writes:
            return
        path, old, new, mode = writes.pop(name)
        if _read(path) != old:
            raise ValueError(f'Monitor file changed during update: {name}')
        if undo is not None:
            undo.append((path, old, path.stat().st_mode if old is not None else 0, new))
        _write(path, new, mode, old)

    restoring = plan.get('rollback', False)
    if not restoring:
        for name in BOOT:
            apply(name)
    if undo is not None:
        _save(root, plan)
    for name in BOOT_LIBS:
        apply(name)
    for name in list(writes):
        if name not in BOOT and name != MANIFEST and (writes[name][2] is not None or name.endswith('.pyc')):
            apply(name)

    # Both generations are present until the desktop points at the new one.
    # A changed/removed profile must never be overwritten on replay.
    if __package__:
        from . import dsh_groups
        from .codex_paths import dsh_home, monitor_env, monitor_connection
    else:
        import dsh_groups
        from codex_paths import dsh_home, monitor_env, monitor_connection
    config = json.loads((root / 'mcp_config.json').read_text(encoding='utf-8-sig'))
    entry = config['mcpServers'][monitor_connection(config)]
    env = monitor_env(entry, root)
    keep_bridge = False
    if plan['desktop']:
        home = dsh_home(env, cwd=root, resolve=False)
        patch = home / 'profiles/desktop/cordis.patch.yml'
        expected, before, after = plan['desktop']
        current = _digest(_read(patch))
        if str(patch) != expected or patch.is_symlink():
            keep_bridge = True
        elif restoring and current == before and before != after:
            original = plan['profile']
            profile_bytes = _read(patch)
            if _digest(profile_bytes) == before:
                _write(patch, base64.b64decode(original, validate=True) if original is not None else None,
                       0o600, profile_bytes)
            else:
                keep_bridge = True
        elif current == before and before != after:
            change = dsh_groups.desktop_change(root, data_home=home)
            if not change or _digest(change[1]) != before or _digest(change[2]) != after:
                raise ValueError('Monitor desktop configuration changed during update')
            if undo is not None:
                undo.append((patch, change[1], patch.stat().st_mode if change[1] is not None else 0, change[2]))
            dsh_groups.publish_desktop(change)
        elif current != after:
            keep_bridge = True
    if restoring:
        _undo_sidecar(root)
    if plan['sidecar'] and env.get('ANTIGRAVITY_MONITOR_FOLLOWUP_MODE') != 'timer':
        ensure_sidecar(root)
    for name in list(writes):
        if name not in BOOT and name != MANIFEST and not (keep_bridge and name.startswith('desktop-bridge/')):
            apply(name)
    # Antigravity may stop this process immediately after observing plugin.json.
    apply(MANIFEST)
    for name in reversed(BOOT):
        apply(name)


def install(root, staged, stale, protected, change, sidecar):
    if pending(root):
        raise RuntimeError('A Monitor update is still pending')
    plan = _record(root, staged, stale, protected, change, sidecar)
    _validate(root, plan)
    reverse = _reverse(root, plan, change)
    _retire_boot(root)
    undo = []
    try:
        _prepare_boot(root, staged, plan, reverse, undo)
        # Activate the two entry points before publishing the normal journal
        # or replacing updates.py. The prepared copy covers both entry points.
        _apply(root, plan, undo)
    except BaseException:
        if (root / BOOT_DIR / '.owned').is_file() and (root / ROLLBACK).is_file():
            _write(root / ABORT, b'')
            _undo_sidecar(root)
        for path, original, mode, applied in reversed(undo):
            if _read(path) == applied:
                _write(path, original, mode, applied)
        _complete(root)
        raise
    # Cleanup failure is not a failed installation. Keep the committed files
    # and replay the remaining record instead of undoing a published manifest.
    _complete(root)


def resume_locked(root, *, repair=False):
    if not pending(root):
        return False
    plan = _read_plan(root)
    if plan is None:
        _retire_boot(root)
        return False
    if __package__:
        from . import updates
        from .codex_paths import codex_home, monitor_env, monitor_connection
    else:
        import updates
        from codex_paths import codex_home, monitor_env, monitor_connection
    config_path = root / 'mcp_config.json'
    original = config_path.read_bytes()
    config = json.loads(original.decode('utf-8-sig'))
    entry = config['mcpServers'][monitor_connection(config)]
    home = codex_home(monitor_env(entry, root), cwd=root)
    with updates.idle_dispatches(home, timeout=.25):
        if config_path.read_bytes() != original:
            raise updates.TasksRunning('Monitor settings changed during recovery')
        _apply(root, plan, None, repair=repair)
        _complete(root)
    return 'restored' if plan.get('rollback') else 'resumed'


def _attempt(root, *, timeout):
    if __package__:
        from . import updates
    else:
        import updates
    try:
        with locked(root.parent / f'.{root.name}.install.lock', timeout=timeout):
            resumed = resume_locked(root)
    except (updates.TasksRunning, PermissionError, BlockingIOError, sqlite3.OperationalError):
        return 'busy'
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, sqlite3.Error) as error:
        print(f'Monitor could not resume update: {error}', file=sys.stderr)
        return 'deferred'
    return resumed or 'idle'


_workers = {}
_guard = threading.Lock()


def _retry(root):
    # Do not hold either gate while a job runs. Competing app instances will
    # find no record once the first one commits. No downloads or task retries.
    try:
        delay = .5
        deadline = time.monotonic() + 24 * 3600
        while pending(root) and time.monotonic() < deadline:
            time.sleep(delay)
            if not pending(root) or _attempt(root, timeout=.25) != 'busy':
                break
            delay = min(5, delay * 2)
    finally:
        with _guard:
            _workers.pop(root, None)


def startup(root):
    """Start serving even when a job or another installer owns the gate."""
    if (os.environ.get('ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY') == '1'
            or root != (Path.home() / '.gemini/config/plugins' / NAME).resolve()
            or not pending(root)):
        return
    status = _attempt(root, timeout=.5)
    if status == 'busy':
        with _guard:
            if root not in _workers:
                worker = threading.Thread(target=_retry, args=(root,), name='monitor-update-recovery', daemon=True)
                _workers[root] = worker
                worker.start()
    elif status in ('resumed', 'restored') and not __package__:
        # The dispatch gate imported updates before the manifest commit.
        import updates
        updates.monitor = updates.MonitorUpdates(root)
    return status


def _undo_sidecar(target):
    journal = target / BOOT_DIR / "sidecar.undo"
    if not journal.is_file():
        return
    stamp = json.loads(journal.read_bytes())
    path = target.parent.parent / "config.json"
    original = _read(path)
    if original is None or path.is_symlink():
        return
    config = json.loads(original.decode("utf-8-sig"))
    entries = config.get("sidecars") if isinstance(config, dict) else None
    key = target.name + "/followup"
    if not isinstance(entries, dict) or key not in entries:
        return
    if _digest(json.dumps(entries[key], sort_keys=True).encode()) != stamp["entry"]:
        return  # The user changed this registration after publication.
    if stamp["existing"]:
        entries[key].pop("enabled", None)
    else:
        del entries[key]
    if not entries and not stamp["section"]:
        del config["sidecars"]
    data = (json.dumps(config, indent=2, ensure_ascii=False) + "\n").encode() if config or stamp["file"] else None
    _write(path, data, path.stat().st_mode, original)


def ensure_sidecar(target):
    path = target.parent.parent / 'config.json'
    key = target.name + '/followup'
    for _ in range(5):
        original = path.read_bytes() if path.exists() else None
        config = json.loads(original.decode('utf-8-sig')) if original is not None else {}
        section = isinstance(config, dict) and "sidecars" in config
        if not isinstance(config, dict) or not isinstance(config.setdefault('sidecars', {}), dict):
            raise ValueError('Invalid Antigravity sidecar configuration')
        existing = key in config["sidecars"]
        entry = config['sidecars'].setdefault(key, {})
        if not isinstance(entry, dict):
            raise ValueError('Invalid Monitor sidecar configuration')
        if 'enabled' in entry:  # This includes a user's explicit opt-out.
            return
        entry['enabled'] = True
        if (target / BOOT_DIR / ".owned").is_file():
            stamp = dict(file=original is not None, section=section, existing=existing,
                         entry=_digest(json.dumps(entry, sort_keys=True).encode()))
            _write(target / BOOT_DIR / "sidecar.undo", json.dumps(stamp).encode())
        fd, name = tempfile.mkstemp(prefix='.monitor-sidecar-', dir=path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(config, stream, indent=2, ensure_ascii=False)
                stream.write('\n')
            if path.exists():
                shutil.copymode(path, name)
            if (path.read_bytes() if path.exists() else None) != original:
                continue
            def publish():
                if path.is_symlink() or _read(path) != original:
                    return False
                os.replace(name, path)
                return True
            if retry_sharing(publish):
                return
        finally:
            Path(name).unlink(missing_ok=True)
    raise RuntimeError('Antigravity configuration changed during installation. Retry the update.')
