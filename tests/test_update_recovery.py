"""Abrupt host termination, rather than an exception caught by the installer."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import queue
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import install
from plugin import dsh_groups, install_recovery as recovery, updates, mcp_handoff


ROOT = Path(__file__).resolve().parents[1]
# Stand-in for an installed server which predates recovery. Only the old
# server understands 'legacy-once'. The new child runs the packaged MCP.
LEGACY = r"""
import json, os, sys, time
from pathlib import Path
for line in sys.stdin:
    request = json.loads(line)
    if 'id' not in request:
        continue
    reply = {'legacy': True}
    if request['method'] == 'tools/call':
        with Path('called').open('a') as stream:
            stream.write('called\n')
        while not Path('release').exists():
            time.sleep(.02)
        reply = {'legacy': True, 'done': True}
    print(json.dumps(dict(jsonrpc='2.0', id=request['id'], result=reply)), flush=True)
"""

CRASH = """
import os, sys, install
from plugin import install_recovery as rec, dsh_groups
from pathlib import Path
point = sys.argv[1]
prepare = rec._prepare_boot
def prepared(*args):
    if os.environ.get('MONITOR_TEST_ZIP_EPOCH') == '1':
        os.utime(args[1] / 'server.py', (315504000, 315504000))
    prepare(*args)
    if point == 'prepared':
        os._exit(83)
rec._prepare_boot = prepared
write = rec._write
def interrupt(path, data, *a):
    write(path, data, *a)
    if path.relative_to(install.DEFAULT_TARGET).as_posix() == point:
        os._exit(83)
rec._write = interrupt
publish = dsh_groups.publish_desktop
def switch(change):
    publish(change)
    if point == "desktop":
        os._exit(83)
dsh_groups.publish_desktop = switch
install.doctor = lambda args: dict(python=dict(path=sys.executable), standalone_skill_conflict=False)
install.ensure_log_reader = lambda path: None
install.verify = lambda args: None
raise SystemExit(install.main(['install', '--force', '--update-from', '2.8.6', '--json']))
"""


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.target = self.home / '.gemini/config/plugins' / install.PLUGIN_NAME
        self.target.mkdir(parents=True)
        self.desktop = self.home / '.dsh/profiles/desktop'
        self.desktop.mkdir(parents=True)
        self.overlay = self.desktop / 'cordis.patch.yml'
        self.original = b'# my setting\r\n- id: hmr\r\n  disabled: true\r\n'
        self.overlay.write_bytes(self.original)
        self.env = dict(HOME=str(self.home), USERPROFILE=str(self.home),
                        CODEX_HOME=str(self.home/'.codex'), DSH_HOME=str(self.home/'.dsh'),
                        DSH_AGENTS_HOME=str(self.home/'.agents'), ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY='0')
        env = patch.dict(os.environ, self.env)
        env.start()
        self.addCleanup(env.stop)
        self.manifest = self.target / 'plugin.json'
        self.manifest.write_text(json.dumps(dict(name=install.PLUGIN_NAME, version='2.8.6')))
        self.config = self.target / 'mcp_config.json'
        self.settings = dict(ANTIGRAVITY_MONITOR_WRITE_SANDBOX='workspace-write',
                             ANTIGRAVITY_MONITOR_FOLLOWUP_MODE='timer')
        self.config.write_text(json.dumps(dict(mcpServers=dict(monitor=dict(
            command=sys.executable, args=['${PLUGIN_ROOT}/server.py'], env=self.settings)))))
        self.policy = self.target / 'workspace-names.json'
        self.policy.write_bytes(b'{"one": "keep"}')
        self.pending = self.target / recovery.PENDING
        shutil.copytree(ROOT / 'plugin/scripts', self.target / 'scripts')
        script = self.target / 'scripts/dsh-session.mjs'
        script.write_bytes(script.read_bytes()+b'\n// previous version\n')
        self.old = dsh_groups.stage_desktop_bridge(self.target)
        dsh_groups.configure_desktop(self.target)
        self.before = self.overlay.read_bytes()
        self.oldpath = self.target / dsh_groups.DESKTOP_DIR / self.old / 'monitor-view/host.mjs'
        self.inventory = self.target / install.PACKAGE_FILES
        self.inventory.write_text(json.dumps([self.oldpath.relative_to(self.target).as_posix()]))
        self.host_config = self.target.parent.parent / 'config.json'
        self.host_config.write_text(json.dumps({'sidecars': {install.PLUGIN_NAME+'/followup': {'enabled': False}}}))

    def interrupt(self, point):
        proc = subprocess.run([sys.executable, '-B', '-c', CRASH, point],
                              cwd=ROOT, capture_output=True, timeout=40)
        self.assertEqual(proc.returncode, 83, proc.stderr[-500:])
        self.assertTrue(recovery.pending(self.target))

    def check(self):
        self.assertFalse(recovery.pending(self.target))
        self.assertFalse((self.target/recovery.BOOT_DIR).exists())
        self.assertEqual(self.manifest.read_bytes(), (ROOT/'plugin/plugin.json').read_bytes())
        revision = dsh_groups.installed_revision(self.target)
        self.assertNotEqual(revision, self.old)
        self.assertEqual(self.overlay.read_bytes(), self.before.replace(self.old.encode(), revision.encode()))
        self.assertTrue((self.target/dsh_groups.DESKTOP_DIR/revision/'monitor-view/host.mjs').is_file())
        self.assertFalse(self.oldpath.exists())
        self.assertEqual(json.loads(self.config.read_bytes())['mcpServers']['monitor']['env'], self.settings)
        self.assertEqual(self.policy.read_bytes(), b'{"one": "keep"}')
        self.assertFalse(json.loads(self.host_config.read_bytes())['sidecars'][install.PLUGIN_NAME+'/followup']['enabled'])
        self.assertTrue(all((self.target/k).is_file() for k in json.loads(self.inventory.read_bytes())))
        stamp = self.overlay.stat().st_mtime_ns
        recovery.startup(self.target)
        self.assertFalse(updates.repair_desktop(self.target))
        self.assertEqual(stamp, self.overlay.stat().st_mtime_ns)

    def test_recovery_reader_accepts_pre_1980_extracted_files(self):
        with patch.dict(os.environ, MONITOR_TEST_ZIP_EPOCH='1'):
            self.interrupt('prepared')

    def test_kill_during_copy_and_reload_real_mcp(self):
        self.interrupt('server.py')
        self.assertTrue(self.oldpath.exists())
        self.assertEqual(self.overlay.read_bytes(), self.before)
        self.assertEqual(updates.installed_version(self.target), '2.8.6')
        # No installer, staged tree or network is needed by the next process.
        args = [sys.executable, '-B', str(self.target/'server.py')]
        p = subprocess.run(args, cwd=self.target, input=b'', capture_output=True, timeout=40)
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.check()

    def test_first_upgrade_bootstrap_precedes_manifest_and_helpers(self):
        self.interrupt(recovery.PENDING)
        self.assertFalse((self.target/'install_recovery.py').exists())
        self.assertFalse((self.target/'updates.py').exists())
        p = subprocess.run([sys.executable, '-B', str(self.target/'server.py')], cwd=self.target,
                           input=b'', capture_output=True, timeout=40)
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.check()

    def test_legacy_reload_at_publication_resumes_without_installer(self):
        (self.target/'server.py').write_text(LEGACY, encoding='utf-8')
        self.interrupt('prepared')
        self.assertFalse(self.pending.exists())
        self.assertFalse((self.target/'install_recovery.py').exists())
        self.assertEqual(updates.installed_version(self.target), '2.8.6')
        p = subprocess.run([sys.executable, '-B', 'server.py'], cwd=self.target, input=b'',
                           capture_output=True, timeout=40)
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.check()

    def test_corrupt_prepared_upgrade_restores_original_legacy_script(self):
        (self.target/'server.py').write_bytes(LEGACY.encode())
        self.interrupt('prepared')
        (self.target/recovery.BACKUP).write_bytes(b'bad')
        p = subprocess.run([sys.executable, '-B', 'server.py'], cwd=self.target, input=b'',
                           capture_output=True, timeout=40)
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual((self.target/'server.py').read_bytes(), LEGACY.encode())
        self.assertFalse(recovery.pending(self.target))
        self.assertEqual(self.overlay.read_bytes(), self.before)

    def test_one_connection_drains_old_call_then_uses_new_mcp(self):
        (self.target/'server.py').write_bytes(LEGACY.encode())
        self.interrupt('prepared')
        replies = queue.Queue()
        def read():
            for line in process.stdout:
                replies.put(json.loads(line))
        def send(method, seq=None, params=None):
            msg = dict(jsonrpc='2.0', method=method, params=params or {})
            if seq is not None:
                msg['id'] = seq
            process.stdin.write(json.dumps(msg).encode()+b'\n')
            process.stdin.flush()
        def receive(seq):
            reply = replies.get(timeout=25)
            self.assertEqual(reply.get('id'),seq, str(reply)[:200])
            return reply['result']
        def until(condition):
            deadline = time.monotonic()+25
            while not condition() and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertTrue(condition())
        release = self.target/'release'
        def close():
            release.touch()
            process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=10)
            process.stdout.close()
        with updates.install_lock(self.target):
            process = subprocess.Popen([sys.executable,'-B','server.py'], cwd=self.target,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.addCleanup(close)
            threading.Thread(target=read, daemon=True).start()
            send('initialize', 1, dict(protocolVersion='2025-03-26', capabilities={},
                                       clientInfo={'name':'upgrade-test','version':'1'}))
            self.assertTrue(receive(1)['legacy'])
            send('notifications/initialized')
            send('tools/call', 2, dict(name='legacy-once', arguments={}))
            until((self.target/'called').exists)
        until(lambda: not recovery.pending(self.target))
        # A second call held behind the old one must never run if cancelled.
        send('tools/call', 5, dict(name='legacy-once', arguments={}))
        send('notifications/cancelled', params={'requestId': 5})
        cancelled = replies.get(timeout=10)
        self.assertEqual((cancelled['id'], cancelled['error']['code']), (5, -32800))
        send('tools/list', 3)
        release.touch()
        self.assertEqual(receive(2), {'legacy': True, 'done': True})
        self.assertIn('open_codex_monitor', {t['name'] for t in receive(3)['tools']})
        self.assertEqual((self.target/'called').read_text(), 'called\n')
        send('resources/read', 4, {'uri': 'ui://antigravity-codex-monitor/app.html'})
        self.assertEqual(receive(4)['contents'][0]['text'], (ROOT/'plugin/ui/app.html').read_text(encoding='utf-8'))
        self.assertIsNone(process.poll())
        self.check()

    def test_kill_after_desktop_switch_and_resume_twice(self):
        self.interrupt('desktop')
        self.assertTrue(self.oldpath.exists())
        self.assertNotEqual(self.overlay.read_bytes(), self.before)
        self.assertEqual(updates.installed_version(self.target), '2.8.6')
        with patch.object(recovery, '_write', side_effect=PermissionError('busy')):
            self.assertEqual(recovery.startup(self.target), 'busy')
        self.assertTrue(self.pending.is_file())
        self.wait_for_recovery()
        self.check()

    def test_kill_at_manifest_already_has_new_bridge(self):
        self.interrupt('plugin.json')
        self.assertNotEqual(self.overlay.read_bytes(), self.before)
        self.assertNotIn(self.old.encode(), self.overlay.read_bytes())
        self.assertEqual(updates.installed_version(self.target), updates.installed_version(ROOT/'plugin'))
        recovery.startup(self.target)
        self.check()

    def test_read_only_probe_never_completes_update(self):
        self.interrupt('desktop-bridge/revision')
        with patch.dict(os.environ, ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY='1'):
            recovery.startup(self.target)
            self.assertFalse(updates.repair_desktop(self.target))
        self.assertEqual(self.before, self.overlay.read_bytes())
        self.assertTrue(self.pending.exists())
        recovery.startup(self.target)
        self.check()

    def test_second_panel_reuses_local_update_even_without_network(self):
        manager = updates.MonitorUpdates(self.target)
        self.interrupt('desktop-bridge/revision')
        with patch.object(updates, 'latest_release', side_effect=AssertionError('unexpected fetch')):
            state = manager.install(updates.installed_version(ROOT/'plugin'))
        self.assertTrue(state['reload_required'])
        self.check()

    def test_simultaneous_reloads_publish_once(self):
        self.interrupt('desktop-bridge/revision')
        with patch.object(dsh_groups, 'publish_desktop', wraps=dsh_groups.publish_desktop) as publish:
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(recovery.startup, [self.target]*3))
            self.assertEqual(publish.call_count, 1)
        self.wait_for_recovery()
        self.check()

    def wait_for_recovery(self):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            with recovery._guard:
                if self.target not in recovery._workers:
                    break
            time.sleep(.05)
        self.assertFalse(recovery.pending(self.target))

    def test_task_started_after_interruption_keeps_update_pending(self):
        self.interrupt('desktop-bridge/revision')
        db = sqlite3.connect(self.home/'.codex/antigravity-monitor.sqlite')
        try:
            db.execute('CREATE TABLE jobs (updated INTEGER, trace TEXT, status TEXT)')
            db.execute("INSERT INTO jobs VALUES (0, ?, 'running')", (json.dumps({'worker':os.getpid()}),))
            db.commit()
            self.assertEqual(recovery.startup(self.target), 'busy')
            self.assertEqual(recovery.startup(self.target), 'busy')
            with recovery._guard:
                self.assertIn(self.target, recovery._workers)
            state = updates.MonitorUpdates(self.target).install(updates.installed_version(ROOT/'plugin'))
            self.assertTrue(state['waiting_for_tasks'])
            self.assertEqual(self.before, self.overlay.read_bytes())
            self.assertTrue(self.pending.exists())
            db.execute("UPDATE jobs SET status='completed'")
            db.commit()
        finally:
            db.close()
        self.wait_for_recovery()
        self.check()

    def test_busy_database_does_not_block_startup_and_resumes_on_unlock(self):
        self.interrupt('desktop-bridge/revision')
        db = sqlite3.connect(self.home/'.codex/antigravity-monitor.sqlite')
        try:
            db.execute('BEGIN IMMEDIATE')
            self.assertEqual(recovery.startup(self.target), 'busy')
            self.assertTrue(recovery.pending(self.target))
            self.assertEqual(self.before, self.overlay.read_bytes())
        finally:
            db.close()
        self.wait_for_recovery()
        self.check()

    def test_host_watching_boot_directory_cannot_block_next_update(self):
        boot = self.target / recovery.BOOT_DIR
        rename = Path.rename
        def watched(path, dest):
            if path == boot:
                raise PermissionError('directory is watched')
            return rename(path, dest)
        info = dict(python=dict(path=sys.executable), standalone_skill_conflict=False)
        args = argparse.Namespace(target_dir=self.target, force=True, python=None, update_from=None)
        with (patch.object(install, 'DEFAULT_TARGET', self.target), patch.object(install, 'doctor', return_value=info),
              patch.object(install, 'ensure_log_reader'), patch.object(Path, 'rename', watched)):
            install.install(args)
            self.assertFalse(boot.exists())
            (boot / '_yaml').mkdir(parents=True)
            install.install(args)
            boot.mkdir()
            (boot / '.incomplete').touch()
            (boot / 'server.py').write_bytes(b'incomplete')
            install.install(args)
        self.check()

    def test_failed_profile_switch_during_recovery_does_not_stop_mcp(self):
        self.interrupt('desktop-bridge/revision')
        with patch.object(dsh_groups, 'publish_desktop', side_effect=PermissionError('locked')):
            self.assertEqual(recovery.startup(self.target), 'busy')
            self.assertTrue(recovery.pending(self.target))
            self.assertEqual(self.before, self.overlay.read_bytes())
        self.wait_for_recovery()
        self.check()

    def test_preserve_user_changes_while_interrupted(self):
        dispatch_rule = self.target / recovery.ON_DEMAND
        dispatch_rule.parent.mkdir(exist_ok=True)
        dispatch_rule.write_bytes(b"keep my panel preference")
        self.interrupt('server.py')
        self.overlay.write_bytes(self.original)
        entry = json.loads(self.config.read_bytes())
        entry['mcpServers']['monitor']['env']['after'] = 'custom'
        self.config.write_text(json.dumps(entry))
        self.policy.write_bytes(b'{"new":true}')
        recovery.startup(self.target)
        self.assertFalse(updates.repair_desktop(self.target))
        self.assertEqual(self.original, self.overlay.read_bytes())
        self.assertEqual(json.loads(self.config.read_bytes()), entry)
        self.assertEqual(self.policy.read_bytes(), b'{"new":true}')
        self.assertEqual(dispatch_rule.read_bytes(), b"keep my panel preference")
        self.assertFalse(self.pending.exists())

    def test_truncated_record_resumes_from_private_copy(self):
        self.interrupt('desktop-bridge/revision')
        self.pending.write_bytes(self.pending.read_bytes()[:-2])
        self.assertEqual(recovery.startup(self.target), 'resumed')
        self.assertEqual(len(list(self.target.glob(recovery.PENDING + '.damaged-*'))), 1)
        self.check()

    def test_two_corrupt_records_restore_previous_install_even_after_profile_commit(self):
        before = {p.relative_to(self.target):p.read_bytes() for p in self.target.rglob('*') if p.is_file()}
        self.interrupt('plugin.json')
        for name in (recovery.PENDING, recovery.BACKUP):
            (self.target/name).write_bytes(b'corrupt')
        self.assertEqual(recovery.startup(self.target), 'restored')
        self.assertFalse(recovery.pending(self.target))
        self.assertEqual(self.before, self.overlay.read_bytes())
        current = {p.relative_to(self.target):p.read_bytes() for p in self.target.rglob('*')
                   if p.is_file() and '.damaged-' not in p.name}
        self.assertEqual(before.keys(), current.keys())
        self.assertTrue(before == current)

    def test_single_legacy_damaged_record_does_not_block_startup(self):
        self.pending.write_bytes(b'corrupt')
        self.assertEqual(recovery.startup(self.target), 'idle')
        self.assertFalse(recovery.pending(self.target))
        self.assertEqual(self.before, self.overlay.read_bytes())

    def test_escaping_record_cannot_overwrite_files(self):
        other = self.target.parent / 'other'
        other.write_bytes(b'keep')
        recovery._save(self.target, dict(format=1, target=str(self.target), desktop=None, sidecar=False, files={
            '../other': [recovery._digest(b'keep'), None, 0]}))
        self.assertEqual(recovery.startup(self.target), 'idle')
        self.assertFalse(self.pending.exists())
        self.assertEqual(other.read_bytes(), b'keep')
        self.assertEqual(self.before, self.overlay.read_bytes())

    def test_verify_and_publish_errors_keep_old_install(self):
        info = dict(python=dict(path=sys.executable), standalone_skill_conflict=False)
        args = argparse.Namespace(target_dir=self.target, force=True, python=None, update_from='2.8.6')
        oldfiles = {p.relative_to(self.target):p.read_bytes() for p in self.target.rglob('*') if p.is_file()}
        with (patch.object(install, 'DEFAULT_TARGET', self.target), patch.object(install, 'doctor', return_value=info),
              patch.object(install, 'ensure_log_reader'), patch.object(install, 'verify') as verify):
            verify.side_effect = RuntimeError('bad package')
            with self.assertRaisesRegex(RuntimeError, 'bad package'):
                install.install(args)
            self.assertNotEqual(verify.call_args[0][0].target_dir, self.target)
            verify.side_effect = None
            with patch.object(dsh_groups, 'publish_desktop', side_effect=OSError('busy')):
                with self.assertRaisesRegex(OSError, 'busy'):
                    install.install(args)
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.before, self.overlay.read_bytes())
        self.assertEqual({p.relative_to(self.target):p.read_bytes() for p in self.target.rglob('*') if p.is_file()}, oldfiles)

    def legacy(self):
        shutil.copyfile(ROOT/'plugin/scripts/dsh-session.mjs', self.target/'scripts/dsh-session.mjs')
        revision = dsh_groups.stage_desktop_bridge(self.target)
        self.oldpath.unlink()
        return revision

    def test_repair_287_dangling_registration_and_backup(self):
        revision = self.legacy()
        self.assertTrue(updates.repair_desktop(self.target))
        self.assertEqual(self.overlay.read_bytes(), self.before.replace(self.old.encode(), revision.encode()))
        self.assertFalse(updates.repair_desktop(self.target))
        backups = (self.home/'.dsh/antigravity-monitor/backups').glob('desktop-*.yml')
        self.assertIn(self.before, [p.read_bytes() for p in backups])

    def test_legacy_repair_ignores_foreign_or_customized_entries_and_incomplete_bundle(self):
        revision = self.legacy()
        for raw in (self.original, self.before.replace(b'/desktop-bridge/', b'/other/'),
                    self.before.replace(b'inject:', b'disabled: true\r\n      inject:'),
                    self.before + self.before, b'not a list'):
            self.overlay.write_bytes(raw)
            self.assertFalse(updates.repair_desktop(self.target))
            self.assertEqual(self.overlay.read_bytes(),raw)
        self.overlay.write_bytes(self.before)
        (self.target/dsh_groups.DESKTOP_DIR/revision/'dsh-session.mjs').write_bytes(b'bad')
        self.assertFalse(updates.repair_desktop(self.target))
        self.assertEqual(self.overlay.read_bytes(), self.before)

    def wait_desktop(self):
        with updates._desktop_guard:
            worker = updates._desktop_workers.get(self.target)
        if worker:
            worker.join(8)
            self.assertFalse(worker.is_alive())

    def test_legacy_retries_after_active_task_without_reload(self):
        revision = self.legacy()
        home = self.home/'.codex'
        home.mkdir(exist_ok=True)
        db = sqlite3.connect(home/'antigravity-monitor.sqlite')
        try:
            db.execute("CREATE TABLE jobs (updated INTEGER, trace TEXT, status TEXT)")
            db.execute("INSERT INTO jobs VALUES (0,?,'running')", (json.dumps({'worker':os.getpid()}),))
            db.commit()
            self.assertFalse(updates.repair_desktop(self.target))
            self.assertFalse(updates.repair_desktop(self.target))
            self.assertEqual(self.before, self.overlay.read_bytes())
            db.execute("UPDATE jobs SET status='completed'")
            db.commit()
        finally:
            db.close()
        self.wait_desktop()
        self.assertEqual(self.overlay.read_bytes(), self.before.replace(self.old.encode(), revision.encode()))

    def test_legacy_retries_after_database_writer(self):
        revision = self.legacy()
        home = self.home/'.codex'
        home.mkdir(exist_ok=True)
        db = sqlite3.connect(home/'antigravity-monitor.sqlite')
        try:
            db.execute("BEGIN IMMEDIATE")
            start = time.monotonic()
            self.assertFalse(updates.repair_desktop(self.target))
            self.assertLess(time.monotonic()-start, 2)
        finally:
            db.close()
        self.wait_desktop()
        self.assertIn(revision.encode(), self.overlay.read_bytes())

    def test_legacy_install_lock_and_two_reloads_use_one_waiter(self):
        revision = self.legacy()
        with updates.install_lock(self.target):
            for _ in range(2):
                self.assertFalse(updates.repair_desktop(self.target))
                worker = updates._desktop_workers[self.target]
            self.assertEqual(self.before, self.overlay.read_bytes())
        worker.join(8)
        self.assertFalse(worker.is_alive())
        self.assertIn(revision.encode(), self.overlay.read_bytes())

    def test_legacy_retries_temporary_profile_denial(self):
        revision = self.legacy()
        with patch.object(dsh_groups, 'publish_desktop', side_effect=PermissionError('busy')):
            self.assertFalse(updates.repair_desktop(self.target))
        self.wait_desktop()
        self.assertIn(revision.encode(), self.overlay.read_bytes())

    def test_legacy_respects_disable_during_wait(self):
        self.legacy()
        with updates.install_lock(self.target):
            self.assertFalse(updates.repair_desktop(self.target))
            self.overlay.write_bytes(self.original)
        self.wait_desktop()
        self.assertEqual(self.overlay.read_bytes(), self.original)

    def test_legacy_read_only_verifier_never_schedules_repair(self):
        self.legacy()
        with patch.dict(os.environ, ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY='1'):
            self.assertFalse(updates.repair_desktop(self.target))
            self.assertNotIn(self.target, updates._desktop_workers)
        self.assertEqual(self.overlay.read_bytes(), self.before)

    def test_corrupt_dispatch_log_never_means_idle(self):
        home = self.home/'.codex'
        home.mkdir(exist_ok=True)
        (home/'codex-worker-dispatches.json').write_bytes(b'[{')
        with self.assertRaises(ValueError), updates.idle_dispatches(home):
            self.fail('unreadable launcher history was ignored')

    def test_desktop_change_during_last_replace_keeps_user_edit(self):
        with self.assertRaises(ValueError):
            dsh_groups.atomic_write(self.overlay, b'bad', expected=self.original)
        self.assertEqual(self.overlay.read_bytes(), self.before)

    def reinstall(self):
        info = dict(python=dict(path=sys.executable), standalone_skill_conflict=False)
        args = argparse.Namespace(target_dir=self.target, force=True, python=None, update_from=None)
        with (patch.object(install, 'DEFAULT_TARGET', self.target), patch.object(install, 'doctor', return_value=info),
              patch.object(install, 'ensure_log_reader')):
            return install.install(args)

    def test_personal_rule_warning_survives_pending_bridge_reload(self):
        rule = self.target / 'rules' / 'AGENTS.local.md'
        rule.parent.mkdir(exist_ok=True)
        original = b'Only dispatch on request.\r\n'
        rule.write_bytes(original)
        with (patch.object(dsh_groups, 'bridge_descriptor', return_value={'bridgeRevision': self.old}),
              patch.object(dsh_groups, 'wait_for_revision', return_value=False) as waited):
            warning = self.reinstall()['warning']
        waited.assert_called_once()
        self.assertEqual(rule.read_bytes(), original)
        self.assertIn('trigger: always_on', warning)
        self.assertIn('DSH', warning)

    def test_disabled_or_removed_bridge_stays_disabled_on_reinstall(self):
        disabled = self.before.replace(b'inject:', b'disabled: true\r\n      inject:')
        self.assertNotEqual(disabled, self.before)
        for raw in (disabled, self.original):
            self.overlay.write_bytes(raw)
            self.assertFalse(self.reinstall()['dsh_desktop_groups'])
            self.assertEqual(self.overlay.read_bytes(), raw)
            self.assertTrue(self.oldpath.is_file())

    def test_failed_rollback_resumes_rollback_not_upgrade(self):
        original_write = recovery._write
        def blocked(path, data, *args):
            if (self.target/recovery.ABORT).is_file() and path.name == 'updates.py':
                raise PermissionError('interrupted rollback')
            original_write(path, data, *args)
        with (patch.object(dsh_groups, 'publish_desktop', side_effect=OSError('busy')),
              patch.object(recovery, '_write', blocked)):
            with self.assertRaisesRegex(PermissionError, 'interrupted rollback'):
                self.reinstall()
        self.assertTrue(recovery.pending(self.target))
        self.assertEqual(recovery.startup(self.target), 'restored')
        self.assertFalse(recovery.pending(self.target))
        self.assertEqual(updates.installed_version(self.target), '2.8.6')
        self.assertFalse((self.target/'updates.py').exists())
        self.assertEqual(self.overlay.read_bytes(), self.before)

    def test_cleanup_error_does_not_reverse_committed_manifest(self):
        with patch.object(recovery, '_complete', side_effect=PermissionError('watcher')):
            with self.assertRaises(PermissionError):
                self.reinstall()
        self.assertEqual(updates.installed_version(self.target), '2.8.15')
        self.assertEqual(recovery.startup(self.target), 'resumed')
        self.check()

    def test_duplicate_waiting_tool_call_has_one_delivery(self):
        held = []
        line = b'{"id":"request","method":"tools/call"}'
        for _ in range(2):
            self.assertTrue(mcp_handoff._hold(held, line))
        self.assertEqual(held, [line])

    def test_setting_edited_while_installer_probes_is_not_reverted(self):
        changed = json.loads(self.config.read_bytes())
        changed['mcpServers']['monitor']['env']['original'] = 'keep-new'
        stage = dsh_groups.stage_desktop_bridge
        def edit(staged):
            self.config.write_text(json.dumps(changed))
            return stage(staged)
        with patch.object(dsh_groups, 'stage_desktop_bridge', edit):
            with self.assertRaisesRegex(ValueError, 'settings changed'):
                self.reinstall()
        self.assertEqual(json.loads(self.config.read_bytes()), changed)
        self.assertEqual(self.before, self.overlay.read_bytes())
        self.assertFalse(recovery.pending(self.target))

    def test_old_dispatch_trace_is_validated_before_update(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute("CREATE TABLE jobs (updated INTEGER, trace TEXT, status TEXT)")
        db.execute("INSERT INTO jobs VALUES (0, '[]', 'running')")
        with self.assertRaises(ValueError):
            updates.running_dispatches(db, self.home / 'absent')
