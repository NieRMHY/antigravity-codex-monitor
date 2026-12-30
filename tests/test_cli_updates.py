"""CLI releases are independent of Monitor releases, selected models and DSH."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from test_audit_panel import exercise_panel
from test_language import PAGE
from test_multitask_ui import chromium

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))
import cli_updates as cli
import executables
from executables import terminal_codex
import updates


class CliUpdateTests(unittest.TestCase):
    def mock(self, manager):
        self.addCleanup(manager.stop)
        return manager.start()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # codex_home() canonicalizes the path, including macOS /var → /private/var.
        self.home = Path(tmp.name).resolve()
        self.mock(patch.dict(os.environ, CODEX_HOME=tmp.name, ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY="",
                                     ANTIGRAVITY_MONITOR_CODEX_PATH=""))
        root = self.home / "monitor"
        root.mkdir()
        (root / "plugin.json").write_text(json.dumps({"name": updates.NAME, "version": "2.7.2"}))
        (root / "mcp_config.json").write_text('{}')
        self.mock(patch.object(updates, "monitor", updates.MonitorUpdates(root)))
        self.mock(patch.object(cli, "_checked", float("-inf")))
        self.mock(patch.object(cli, "_latest", ""))
        self.fetch = self.mock(patch.object(cli, "_fetch_latest", return_value="0.177.3"))
        self.entry = "bin/codex.exe" if sys.platform == "win32" else "bin/codex"
        folder = self.home / "packages/standalone/current"
        self.binary = folder / self.entry
        self.binary.parent.mkdir(parents=True)
        self.binary.touch(mode=0o755)
        (folder / "codex-package.json").write_text(json.dumps({
            "layoutVersion": 1, "entrypoint": self.entry, "variant": "codex", "version": "0.172.0"}))
        self.probe = {"path": str(self.binary), "version": "codex-cli 0.172.0", "available": True}
        self.mock(patch.object(executables, "probe", return_value=self.probe))
        self.mock(patch.object(executables, "executable", return_value=str(self.binary)))
        self.mock(patch.object(executables, "terminal_codex", return_value=str(self.binary)))
        self.folder = self.mock(patch.object(cli, "_update_directory", return_value=self.home / "bin"))
        self.run = self.mock(patch.object(cli, "_run_update", return_value=0))

    def test_npm_manual_only_and_exact_version(self):
        prefix = self.home / "npm"
        package = (prefix if sys.platform == "win32" else prefix / "lib") / "node_modules/@openai/codex"
        (package / "bin").mkdir(parents=True)
        (package / "package.json").write_text('{"name":"@openai/codex"}')
        entry = package / "bin/codex.js"
        entry.touch()
        if sys.platform == "win32":
            shim = prefix / "codex.cmd"
            shim.write_bytes(br'"%dp0%\node_modules\@openai\codex\bin\codex.js" %*')
            (prefix / "node.exe").touch()
            npm = prefix / "node_modules/npm/bin/npm-cli.js"
            npm.parent.mkdir(parents=True)
            npm.touch()
            self.mock(patch.dict(os.environ, PATH=str(prefix)))
        else:
            shim = prefix / "bin/codex"
            shim.parent.mkdir()
            shim.symlink_to(entry)
            self.mock(patch.object(cli.shutil, "which", return_value="/usr/bin/npm"))
        self.probe["path"] = str(shim)
        executables.executable.return_value = executables.terminal_codex.return_value = str(shim)
        def upgrade(cmd, **kwargs):
            self.assertIn("@openai/codex@0.177.3", cmd)
            self.assertEqual(cmd[cmd.index("--prefix")+1], str(prefix))
            self.probe["version"] = "codex-cli 0.177.3"
            return MagicMock(returncode=0)
        # Mock only the updater. Desktop detection uses its own subprocess
        # for macOS Launch Services and must not be counted as an npm install.
        with patch.object(cli, "subprocess", wraps=cli.subprocess) as child:
            run = child.run
            run.side_effect = upgrade
            self.assertTrue(cli.status("0.177.3")["npm_update"])
            with self.assertRaises(ValueError):
                cli.manage("npm", "0.177.2")
            cli.manage("auto", "0.177.3")
            run.assert_not_called()
            self.assertFalse(cli.manage("npm", "0.177.3")["cli"]["failed"])
            run.assert_called_once()

    def test_threshold_offline_and_stable_releases(self):
        for current, latest, warning, available in (
                ("0.177.0", "", True, False), ("0.177.1", "0.177.1", False, False),
                ("0.177.1", "0.177.3", False, True), ("0.178.0", "0.177.3", False, False),
                ("0.99.0", "0.177.3", True, True), ("0.178.0-alpha.1", "0.177.3", False, False)):
            self.probe["version"] = "codex-cli " + current
            with self.subTest(current=current):
                status = cli.status(latest)
                self.assertEqual((status["current"], status["minimum"], status["below_minimum"], status["has_update"]),
                                 (current, "0.177.1", warning, available))
        self.run.assert_not_called()

    def test_monitor_failure_is_independent_and_checks_do_not_install(self):
        with patch.object(updates, "latest_release", side_effect=OSError("offline")):
            first = cli.check()
            self.assertTrue(first["check_error"])
            self.assertTrue(first["cli"]["has_update"])
            self.assertFalse(first["cli"]["auto_enabled"])
            cli.check()
            self.fetch.assert_called_once()
            self.fetch.return_value = ""
            self.assertTrue(cli.check(True)["cli"]["below_minimum"])
            self.assertEqual(self.fetch.call_count, 2)
        self.run.assert_not_called()

    def test_targeted_checks_never_query_the_other_release_source(self):
        with patch.object(updates.monitor, "check", return_value={"installed_version": "2.7.2"}) as monitor:
            result = cli.check(True, "monitor")
            monitor.assert_called_once_with(True)
            self.assertNotIn("cli", result)
            self.fetch.assert_not_called()
            executables.probe.assert_not_called()
            monitor.reset_mock()
            result = cli.check(True, "cli")
            monitor.assert_not_called()
            self.fetch.assert_called_once()
            self.assertTrue(result["cli"]["has_update"])
            self.assertNotIn("available_version", result)
            with self.assertRaises(ValueError):
                cli.check(True, "unknown")
        self.run.assert_not_called()

    def test_auto_requires_opt_in_and_idle_and_verifies_effective_version(self):
        self.assertFalse(cli.manage("auto", "0.177.3")["cli"]["auto_enabled"])
        self.assertTrue(cli.manage("enable")["cli"]["auto_enabled"])
        with patch.object(updates, "running_dispatches", return_value=True):
            self.assertTrue(cli.manage("auto", "0.177.3")["waiting_for_tasks"])
        with self.assertRaises(ValueError):
            cli.manage("install", "0.177.2")
        self.run.assert_not_called()
        self.assertTrue(cli.manage("install", "0.177.3")["cli"]["failed"])
        def update(binary, folder, version):
            self.assertEqual((binary, folder, version), (self.binary, self.home / "bin", "0.177.3"))
            self.probe["version"] = "codex-cli 0.177.3"
            return self.run.return_value
        self.run.side_effect = update
        result = cli.manage("auto", "0.177.3")["cli"]
        self.assertFalse(result["has_update"] or result["below_minimum"])
        self.assertFalse(cli.manage("disable")["cli"]["auto_enabled"])

    def test_never_updates_override_or_unrecognized_cli(self):
        with patch.dict(os.environ, ANTIGRAVITY_MONITOR_CODEX_PATH=str(self.binary)):
            self.assertFalse(cli.status("0.177.3")["supported"])
            with self.assertRaises(ValueError):
                cli.manage("enable")
        other = self.home / self.binary.name
        other.touch()
        self.probe["path"] = str(other)
        executables.terminal_codex.return_value = str(other)
        with self.assertRaises(ValueError):
            cli.manage("install", "0.177.3")
        with patch.dict(os.environ, ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY="1"), self.assertRaises(ValueError):
            cli.manage("enable")
        self.run.assert_not_called()

    def test_desktop_already_current_updates_older_terminal_only(self):
        desktop = self.home / "desktop/codex.exe"
        desktop.parent.mkdir()
        desktop.touch()
        self.probe.update(path=str(desktop), version="codex-cli 0.177.3")
        executables.executable.return_value = str(desktop)
        self.mock(patch.object(cli, "_desktop", side_effect=lambda p: p == str(desktop)))
        terminal = {"version": "codex-cli 0.172.0"}
        self.mock(patch.object(executables, "_probe_path", return_value=terminal))
        before = cli.status("0.177.3")
        self.assertTrue(before["has_update"] and before["terminal_update"] and before["can_install"])
        self.assertFalse(before["monitor_update"])
        def update(binary, folder, version):
            self.assertEqual(binary, self.binary)
            terminal["version"] = "codex-cli 0.177.3"
            return self.run.return_value
        self.run.side_effect = update
        after = cli.manage("install", "0.177.3")["cli"]
        self.assertEqual(after["terminal"], after["current"])
        self.assertFalse(after["has_update"])

    def test_store_desktop_keeps_updates_targeted_at_the_official_standalone(self):
        package = self.home / "WindowsApps/OpenAI.Codex_26.1209.2770.0_x64__2p2nqsd0c76g0"
        store = package / "app/resources/codex.exe"
        store.parent.mkdir(parents=True)
        store.touch(mode=0o755)
        binary = self.binary.with_name("codex.exe")
        binary.touch(mode=0o755)
        manifest = binary.parent.parent / "codex-package.json"
        manifest.write_text(json.dumps({**json.loads(manifest.read_bytes()), "entrypoint": "bin/codex.exe"}))
        self.probe.update(path=str(store), version="codex-cli 0.177.3")
        executables.executable.return_value = str(store)
        executables.terminal_codex.return_value = str(binary)
        terminal = {"version": "codex-cli 0.172.0"}

        def install(target, folder, version):
            self.assertEqual(target, binary)
            terminal["version"] = "codex-cli " + version
            return 0

        self.run.side_effect = install
        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, LOCALAPPDATA=str(self.home)), \
                patch.object(executables, "_windows_store_roots", return_value=(package,)) as roots, \
                patch.object(executables, "_probe_path", return_value=terminal):
            before = cli.status("0.177.3")
            self.assertEqual((before["current"], before["standalone"]), ("0.177.3", "0.172.0"))
            self.assertTrue(before["standalone_update"] and before["can_install"])
            after = cli.manage("install", "0.177.3")["cli"]
            self.assertFalse(after["has_update"])
            self.run.assert_called_once_with(binary, self.home / "bin", "0.177.3")
            with patch.dict(os.environ, ANTIGRAVITY_MONITOR_CODEX_PATH=str(store)):
                self.assertFalse(cli.status("0.177.3")["supported"])
            roots.return_value = ()
            self.assertFalse(cli.status("0.177.3")["supported"])
            roots.return_value = (package,)
            binary.unlink()
            self.assertFalse(cli.status("0.177.3")["can_install"])

    def test_custom_terminal_remains_visible_and_does_not_trigger_an_install_loop(self):
        self.probe["version"] = "codex-cli 0.177.3"
        executables.terminal_codex.return_value = str(self.home / "custom/codex.exe")
        self.mock(patch.object(executables, "_probe_path", return_value={"version":"codex-cli 0.172.0"}))
        state = cli.status("0.177.3")
        self.assertTrue(state["terminal_update"])
        self.assertFalse(state["can_install"])
        self.assertIn("custom", state["terminal_path"])
        self.run.assert_not_called()

    def test_windows_path_order_and_explicit_sync_scope(self):
        desktop = self.home / "OpenAI/Codex/bin/abcd1234abcd1234/codex.exe"
        desktop.parent.mkdir(parents=True)
        for file in (desktop, desktop.parent / "codex-command-runner.exe"):
            file.touch(mode=0o755)
        launcher = self.binary.parent / "codex.exe"
        launcher.touch(mode=0o755)
        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, LOCALAPPDATA=str(self.home)), \
             patch.object(executables, "windows_path_dirs", return_value=[str(desktop.parent), str(launcher.parent)]) as registry:
            self.assertEqual(terminal_codex(), str(desktop))
            registry.assert_called_once_with(system_first=True)
            raw = f"start;{desktop.parent};middle;{launcher.parent};end"
            self.assertEqual(cli._promoted_path(raw, str(desktop), launcher),
                             f"start;{launcher.parent};{desktop.parent};middle;end")
            self.assertIsNone(cli._promoted_path(raw, str(self.home / "custom/codex.exe"), launcher))
            self.assertIsNone(cli._promoted_path(str(launcher.parent), str(desktop), launcher))

    def test_auto_upgrades_standalone_behind_desktop_without_edits_or_repeat(self):
        desktop = self.home / "desktop/codex.exe"
        desktop.parent.mkdir()
        desktop.touch()
        executables.terminal_codex.return_value = str(desktop)
        self.mock(patch.object(executables, "_probe_path", return_value={"version":"codex-cli 0.171.0"}))
        self.mock(patch.object(cli, "_can_sync_path", return_value=True))
        sync = self.mock(patch.object(cli, "_sync_path"))
        before = cli.manage("enable")["cli"]
        self.assertTrue(before["path_change"] and before["standalone_update"])
        def install(binary, folder, version):
            self.assertEqual(binary, self.binary)
            self.probe["version"] = "codex-cli 0.177.3"
            return self.run.return_value
        self.run.side_effect = install
        for _ in range(2):
            after = cli.manage("auto", "0.177.3")["cli"]
            self.assertNotIn("failed", after)
            self.assertTrue(after["path_change"] and after["terminal_update"])
            self.assertFalse(after["standalone_update"] or after["monitor_update"])
            self.assertEqual((after["current"], after["terminal"]), ("0.177.3", "0.171.0"))
        self.run.assert_called_once()
        sync.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows user PATH")
    def test_verified_sync_and_rollback_with_isolated_user_path(self):
        desktop = self.home / "OpenAI/Codex/bin/0123456789abcdef/codex.exe"
        desktop.parent.mkdir(parents=True)
        desktop.touch()
        (desktop.parent / "codex-command-runner.exe").touch()
        self.probe["version"] = "codex-cli 0.177.3"
        original = f"{desktop.parent};data;{self.binary.parent}"
        # Never write the real registry or broadcast real environment changes.
        reg = MagicMock(REG_SZ=1, REG_EXPAND_SZ=2)
        reg.value = original
        reg.QueryValueEx.side_effect = lambda *a: (reg.value, 2)
        reg.SetValueEx.side_effect = lambda *a: setattr(reg, "value", a[-1])
        self.mock(patch.dict(sys.modules, winreg=reg, ctypes=MagicMock()))
        self.mock(patch.dict(os.environ, LOCALAPPDATA=str(self.home)))
        self.mock(patch.object(executables, "_probe_path", return_value={"version":"codex-cli 0.172.0"}))
        executables.terminal_codex.side_effect = lambda system_only=False: str(desktop)
        self.assertFalse(cli.status("0.177.3")["path_change"])  # machine PATH wins
        executables.terminal_codex.side_effect = lambda system_only=False: None if system_only else str(desktop)
        reg.value = str(desktop.parent)
        self.assertFalse(cli.status("0.177.3")["path_change"])  # no standalone entry to move
        reg.value = original
        self.assertTrue(cli.status("0.177.3")["path_change"])
        cli.manage("install", "0.177.3")
        reg.SetValueEx.assert_not_called()
        # Machine PATH still wins. The editor must restore the exact original.
        result = cli.manage("sync", "0.177.3")["cli"]
        self.assertTrue(result["failed"] and result["terminal_update"])
        self.assertEqual(reg.value, original)
        self.assertEqual(reg.SetValueEx.call_count, 2)
        with patch.object(reg, "SetValueEx", side_effect=PermissionError()):
            self.assertTrue(cli.manage("sync", "0.177.3")["cli"]["failed"])
        executables.terminal_codex.side_effect = lambda system_only=False: None if system_only else str(desktop if reg.value == original else self.binary)
        result = cli.manage("sync", "0.177.3")["cli"]
        self.assertFalse(result["has_update"])
        self.assertEqual(result["terminal"], result["current"])
        self.assertEqual(reg.value, f"{self.binary.parent};{desktop.parent};data")
        self.run.assert_not_called()


class ReleaseSourceTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell installer paths")
    def test_long_home_may_only_use_an_alias_of_the_same_directory(self):
        home = "C:\\" + "long-profile\\" * 12 + "codex"
        short = "C:\\LONG~1\\codex"
        def alias(path, buf, size):
            self.assertEqual(path, home)
            buf.value = short
            return len(short)
        with patch("ctypes.windll.kernel32.GetShortPathNameW", side_effect=alias), \
                patch.object(cli, "_same", return_value=True) as same:
            self.assertEqual(cli._installer_home(home, "0.177.3"), short)
            same.assert_called_once_with(short, home)
            same.return_value = False
            self.assertEqual(cli._installer_home(home, "0.177.3"), home)
            self.assertEqual(cli._installer_home("C:\\normal", "0.177.3"), "C:\\normal")

    def test_child_installer_is_bound_to_confirmed_version_and_existing_launcher(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory).resolve() / "bin"
            binary = folder / ("codex.exe" if sys.platform == "win32" else "codex")
            original = os.environ.get("PATH")
            with patch.dict(os.environ, CODEX_MANAGED_BY_NPM="1", CODEX_RELEASE="old", CODEX_INSTALL_DAEMON_ONLY="1"), \
                    patch.object(cli.subprocess, "Popen") as spawn:
                spawn.return_value.__enter__.return_value.wait.return_value = 0
                self.assertEqual(cli._run_update(binary, folder, "0.177.3"), 0)
                self.assertEqual(spawn.call_args.args[0][-2:], [str(binary), "update"])
                env = spawn.call_args.kwargs["env"]
                self.assertEqual(env["PATH"].split(os.pathsep)[0], str(folder))
                self.assertEqual(env["CODEX_INSTALL_DIR"], str(folder))
                self.assertEqual(env["CODEX_NON_INTERACTIVE"], "1")
                self.assertEqual(env["CODEX_RELEASE"], "0.177.3")
                self.assertNotIn("CODEX_MANAGED_BY_NPM", env)
                self.assertNotIn("CODEX_INSTALL_DAEMON_ONLY", env)
                self.assertEqual(os.environ.get("PATH"), original)

    def test_hidden_installer_will_not_add_a_new_path_or_replace_a_custom_launcher(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            binary = root / ("codex.exe" if sys.platform == "win32" else "codex")
            binary.touch()
            folder = root / ("Programs/OpenAI/Codex/bin" if sys.platform == "win32" else ".local/bin")
            folder.mkdir(parents=True)
            visible = folder / binary.name
            reg = MagicMock(REG_SZ=1, REG_EXPAND_SZ=2)
            with patch.object(Path, "home", return_value=root), patch.dict(os.environ, LOCALAPPDATA=str(root)), \
                    patch.dict(sys.modules, winreg=reg):
                reg.QueryValueEx.return_value = (str(folder), 2)
                self.assertIsNone(cli._update_directory(binary))
                visible.touch()
                self.assertIsNone(cli._update_directory(binary))
                visible.unlink()
                os.link(binary, visible)
                self.assertEqual(cli._update_directory(binary), folder)
                if sys.platform == "win32":
                    reg.QueryValueEx.return_value = ("other", 2)
                    self.assertIsNone(cli._update_directory(binary))
                    reg.SetValueEx.assert_not_called()

    def test_fallback_only_accepts_stable_official_versions(self):
        with patch.object(cli.request, "build_opener") as opener:
            response = opener.return_value.open
            response.side_effect = [io.BytesIO(b'{"tag_name":"rust-v0.177.4","prerelease":true}'),
                                    io.BytesIO(b'{"name":"@openai/codex","version":"0.177.3"}')]
            self.assertEqual(cli._fetch_latest(), "0.177.3")
            response.side_effect = [OSError(), io.BytesIO(b'{"name":"@openai/codex","version":"0.178.0-beta.1"}')]
            self.assertEqual(cli._fetch_latest(), "")

    @unittest.skipUnless(chromium(), "requires Chromium")
    def test_panel(self):
        self.assertEqual(exercise_panel(ROOT / "plugin/ui/app.html", CLI_PAGE), "passed")


CLI_PAGE = PAGE.split("async function start(){")[0].replace(
    "  if(name==='check_monitor_update')return reply(", r"""
  if(name==='check_monitor_update'){
    checks.push(args.target||'both');
    const {cli,...monitor}=statusData;
    if(args.manual && args.target==='monitor')return reply(monitor);
    if(args.manual && args.target==='cli')return reply({installed_version:monitor.installed_version,cli});
    return reply(statusData);
  }
  if(name==='manage_codex_cli_update'){
    actions.push(args.action);
    if(args.action==='enable'||args.action==='disable')statusData.cli.auto_enabled=args.action==='enable';
    else if(args.action==='auto'&&statusData.cli.path_change)Object.assign(statusData.cli,{
      current:statusData.cli.latest,standalone:statusData.cli.latest,standalone_update:false,
      monitor_update:false,below_minimum:false});
    else Object.assign(statusData.cli,{current:statusData.cli.latest,terminal:statusData.cli.latest,
      below_minimum:false,has_update:false,monitor_update:false,terminal_update:false,can_install:false,path_change:false,standalone_update:false});
    return reply(statusData);
  }
  if(false)return reply(""") + r'''
const actions=[],checks=[];
const statusData={installed_version:'2.7.2', cli:{current:'0.172.0',latest:'0.177.2',minimum:'0.177.1',
  terminal:'0.172.0',terminal_update:true,monitor_update:true,can_install:true,
  below_minimum:true,has_update:true,supported:true,separate:false,auto_enabled:false}};
function hit(selector) {
  const el=q(selector);el.scrollIntoView({block:'nearest'});
  const r=el.getBoundingClientRect();
  check(r.width>0&&r.left>=0&&r.right<=frame.clientWidth&&!el.disabled,selector+' not clickable');
  check(el.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2)),selector+' covered');
  el.click();
}
async function show(){
  await until(()=>q('#release-dialog')?.open&&!q('#cli-auto').disabled,'update dialog');
  const d=q('#release-dialog');
  check(d.scrollWidth<=d.clientWidth,'dialog overflow');
  check(!q('#release-cli').hidden && q('#release-section').hidden && q('#release-install').hidden,'CLI only dialog');
  checkMinimum();
}
function checkMinimum(){
  const box=q('#cli-requirement-box');
  if(!statusData.cli.below_minimum){
    check(!box.offsetHeight&&!q('#release-cli').textContent.includes('GPT-6.3 Astra'),'stale Astra warning');
    return;
  }
  check(box.offsetHeight>0&&box.textContent.includes('0.177.1')&&box.textContent.includes('GPT-6.3 Astra'),'missing minimum');
  check(box.textContent.includes(doc().documentElement.lang==='en'?'ChatGPT sign-in':'使用 ChatGPT 登录时'),'warning language');
  const red=frame.contentWindow.getComputedStyle(q('#cli-requirement')).color.match(/[0-9]+/g).map(Number);
  check(red[0]>red[1]+70 && red[0]>red[2]+70,'minimum version must be red');
}
async function run(){
  frame.src='panel.html';
  await until(()=>q('#cli-badge')?.dataset.tone==='old'&&!q('#cli-badge').disabled,'startup badge');
  check(!q('#release-dialog').open,'CLI update opened at startup');
  hit('#cli-badge');await show();
  check(!q('#cli-warning').hidden&&q('#cli-warning').textContent.includes('0.172.0'),'minimum warning');
  check(!q('#cli-auto').checked&&actions.length===0,'unexpected automatic update');
  hit('#cli-skip');
  check(q('#cli-badge').dataset.tone==='old'&&!q('#cli-new').textContent,'skipped version, minimum retained');
  const savedCli=frame.contentWindow.localStorage.getItem('ag_monitor_skipped_cli_version');
  check(checks.join(',')==='both,cli'&&savedCli===statusData.cli.latest,'startup check');
  statusData.cli.latest='0.177.3';
  Object.assign(statusData.cli,{current:'0.177.1',below_minimum:false,separate:true});
  statusData.localized_highlights={'zh-CN':['🔴 修复模型','其他更新'],en:['Models fixed','Other updates']};
  function pluginCheck(){
    if(q('#check-update-btn').offsetWidth)hit('#check-update-btn');
    else {hit('#more-btn');hit('#menu-check-update');}
  }
  for(const width of [360,1200]){
    frame.style.width=width+'px';await wait(35);
    for(const lang of ['zh-CN','en']){
      if(doc().documentElement.lang!==lang)await change(lang);
      const english=lang==='en';
      doc().documentElement.dataset.theme=english?'dark':'light';
      const before=checks.length;
      const cliText=q('#cli-badge').textContent;
      const dismissed=frame.contentWindow.localStorage.getItem('ag_monitor_skipped_cli_version');
      delete statusData.available_version;
      pluginCheck();
      await until(()=>q('#release-toast').textContent===(english?'Already up to date: v2.7.2':'已经是最新版 v2.7.2'),'plugin toast');
      check(!q('#release-dialog').open&&q('#cli-badge').textContent===cliText,'no CLI popup or badge changes');
      statusData.available_version='2.8.0';
      pluginCheck();
      await until(()=>q('#release-dialog').open,'monitor dialog');
      const [lead,rest]=q('#release-notes').children;
      check(q('#release-title').textContent==='v2.8.0'&&lead.textContent===(english?'Models fixed':'🔴 修复模型'),'release notes as published');
      const style=el=>frame.contentWindow.getComputedStyle(el);
      check(['color','fontWeight','backgroundColor','borderInlineStart','listStyleType'].every(key=>style(lead)[key]===style(rest)[key]),'uniform release notes');
      check(q('#release-cli').hidden && !q('#release-install').hidden && !q('#cli-install').offsetWidth,'plugin only dialog');
      hit('#release-later');
      check(frame.contentWindow.localStorage.getItem('ag_monitor_skipped_cli_version')===dismissed,'dismissing Monitor changed CLI');
      hit('#cli-badge');await show();
      check(checks.slice(before).join(',')==='monitor,monitor,cli','manual targets '+checks);
      check(q('#cli-install').offsetWidth>0 && q('#release-notes').hidden,'CLI controls only');
      hit('#release-later');
      check(frame.contentWindow.localStorage.getItem('ag_monitor_deferred_release')==='2.8.0','dismissing CLI changed Monitor');
      check(q('#cli-badge').dataset.tone==='new'&&q('#cli-version').textContent==='Codex CLI 0.177.1','current CLI');
      check(q('#cli-new').textContent===(english?'Update available':'有新版'),'badge translation');
      check(q('#cli-footer').scrollWidth<=q('#cli-footer').clientWidth,'badge overflow');
      Object.assign(statusData.cli,{current:'0.177.0',below_minimum:true});
      hit('#cli-badge');await show();
      hit('#cli-auto');await until(()=>!q('#cli-auto').disabled&&q('#cli-auto').checked,'enable');
      hit('#cli-auto');await until(()=>!q('#cli-auto').disabled&&!q('#cli-auto').checked,'disable');
      Object.assign(statusData.cli,{current:'0.177.1',below_minimum:false});
      hit('#release-later');
    }
  }
  delete statusData.available_version;
  Object.assign(statusData.cli,{current:'0.177.3',monitor_update:false});
  hit('#cli-badge');await show();
  check(q('#cli-terminal').textContent.includes('0.172.0, update available: 0.177.3')&&q('#cli-active').textContent==='Monitor uses: 0.177.3','terminal only');
  check(q('#release-install').hidden,'no plugin update');
  hit('#cli-install');
  await until(()=>q('#cli-install').hidden&&q('#cli-result').textContent.includes('updated'),'updated');
  hit('#release-later');
  check(!q('#cli-new').textContent&&q('#cli-version').textContent.includes('0.177.3'),'badge refreshed');
  check(actions.join(',')==='enable,disable,'.repeat(4)+'install','unexpected CLI action');
  pluginCheck();
  await until(()=>q('#release-toast').textContent==='Already up to date: v2.7.2','up-to-date after CLI install');
  check(!q('#release-dialog').open,'unexpected dialog when both up to date');
  hit('#cli-badge');await show();
  check(q('#cli-install').hidden&&q('#cli-detail').textContent.includes('latest stable CLI'),'CLI latest details');
  hit('#release-later');
  Object.assign(statusData.cli,{current:'0.177.0',below_minimum:true,has_update:true,monitor_update:true,can_install:true});
  statusData.cli.latest='0.177.3';
  hit('#cli-badge');await show();
  hit('#cli-install');
  await until(()=>q('#cli-install').hidden&&q('#cli-result').textContent.includes('updated'),'upgrade old CLI in place');
  check(q('#release-dialog').open,'check the warning without reopening');
  checkMinimum();
  hit('#release-later');
  Object.assign(statusData.cli,{current:'0.177.1',has_update:true,monitor_update:true,can_install:true,auto_enabled:true,standalone_update:true});
  const loaded=new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));
  frame.contentWindow.location.reload();await loaded;
  await until(()=>actions.at(-1)==='auto'&&q('#cli-version')?.textContent.includes('0.177.3'),'automatic update');
  check(!q('#release-dialog').open,'no extra prompt');
  for(const width of [360,1200])for(const lang of ['zh-CN','en']){
    frame.style.width=width+'px';await wait(35);
    if(doc().documentElement.lang!==lang)await change(lang);
    const previous=actions.length;
    Object.assign(statusData.cli,{current:'0.177.0',terminal:'0.177.0',has_update:true,below_minimum:true,auto_enabled:false,
      monitor_update:true,terminal_update:true,can_install:true,standalone_update:true});
    hit('#cli-badge');await show();
    Object.assign(statusData.cli,{current:'0.177.3',terminal:'0.177.3',has_update:false,below_minimum:false,
      monitor_update:false,terminal_update:false,can_install:false,standalone_update:false});
    state.executors.codex.version='0.177.3';push();
    await until(()=>q('#cli-install').hidden&&q('#cli-active').textContent.endsWith('0.177.3'),'external upgrade in dialog');
    checkMinimum();hit('#release-later');push();await wait(75);
    check(q('#cli-version').textContent==='Codex CLI 0.177.3'&&!q('#cli-new').textContent
      &&!q('#release-dialog').open&&actions.length===previous,'stale badge or unexpected installation');
    delete state.executors.codex.version;
    Object.assign(statusData.cli,{current:'0.177.1',terminal:'0.172.0',has_update:true,monitor_update:true,terminal_update:true,
      standalone_update:true,can_install:true,auto_enabled:true,path_change:true,separate:false});
    const ready=new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));
    frame.contentWindow.location.reload();await ready;
    await until(()=>actions.length===previous+1&&q('#cli-version')?.textContent.includes('0.177.3')&&!q('#cli-badge').disabled,'desktop-first auto');
    check(actions.at(-1)==='auto'&&statusData.cli.terminal==='0.172.0','auto modified terminal');
    if(!q('#release-dialog').open)hit('#cli-badge');
    await show();
    check(q('#cli-install').textContent===(lang==='en'?'Sync terminal':'同步终端'),'sync-only action');
    hit('#cli-install');await until(()=>actions.at(-1)==='sync'&&q('#cli-install').hidden,'explicit sync');
    check(statusData.cli.terminal==='0.177.3'&&!q('#cli-new').textContent,'terminal after sync');
    hit('#release-later');
  }
  document.body.dataset.result='passed';
}
run().catch(e=>document.body.dataset.result='error: '+e.message);
</script>'''
