import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr
import hashlib
from http.client import HTTPConnection
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))
import dashboard_server
import updates


def release_json(version, data=b"fixture"):
    name = f"{updates.NAME}-v{version}.zip"
    return {"tag_name": "v" + version, "draft": False, "prerelease": False, "assets": [{
        "name": name, "state": "uploaded", "size": len(data),
        "browser_download_url": f"https://github.com/{updates.REPO}/releases/download/v{version}/{name}",
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
    }]}


class UpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        env = patch.dict(os.environ, CODEX_HOME=str(self.base / "history"))
        env.start()
        self.addCleanup(env.stop)
        self.target = self.base / "installed"
        self.target.mkdir()
        (self.target / "plugin.json").write_text(json.dumps({"name": updates.NAME, "version": "1.1.2"}))
        self.config = {"mcpServers": {"monitor": {"command": sys.executable, "args": ["${PLUGIN_ROOT}/server.py"],
                                                   "env": {"CUSTOM_SETTING": "keep"}}}}
        (self.target / "mcp_config.json").write_text(json.dumps(self.config))
        self.manager = updates.MonitorUpdates(self.target)

    def test_update_reserves_routed_and_standalone_launches(self):
        home = self.base / "history"
        with updates.idle_dispatches(home):
            with closing(sqlite3.connect(home / "antigravity-monitor.sqlite", timeout=0)) as other:
                with self.assertRaises(sqlite3.OperationalError):
                    other.execute("BEGIN IMMEDIATE")
            with self.assertRaises(OSError), updates.dispatch_log.locked(home / "codex-worker-dispatches.json.os-lock", wait=False):
                self.fail("a standalone launcher entered the install window")
        with closing(sqlite3.connect(home / "antigravity-monitor.sqlite")) as db:
            db.execute("CREATE TABLE jobs (updated INTEGER, trace TEXT, status TEXT)")
            db.execute("INSERT INTO jobs VALUES (0, ?, 'running')", (json.dumps({"worker": os.getpid()}),))
            db.commit()
        with self.assertRaises(updates.TasksRunning), updates.idle_dispatches(home):
            self.fail("a running dispatch must finish before updating")
        with closing(sqlite3.connect(home / "antigravity-monitor.sqlite")) as db:
            db.execute("UPDATE jobs SET status='completed'")
            db.commit()
        with updates.idle_dispatches(home):
            pass

    def test_nested_history_survives_upgrade_uninstall_and_reinstall(self):
        self.check_retained_history("CODEX_HOME", "data/history")

    def test_nested_dsh_home_survives_upgrade_uninstall_and_reinstall(self):
        self.check_retained_history("DSH_HOME", "${PLUGIN_ROOT}/data/history")

    def check_retained_history(self, variable, configured):
        self.config["mcpServers"]["monitor"]["env"][variable] = configured
        (self.target / "mcp_config.json").write_text(json.dumps(self.config))
        home = self.target / "data/history"
        home.mkdir(parents=True)
        marker = home / "sample.jsonl"
        marker.write_bytes(b"preserve history")
        def run(*args):
            result = subprocess.run([sys.executable, str(ROOT / "install.py"), *args,
                "--target-dir", str(self.target), "--json"], capture_output=True, text=True, timeout=45)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(marker.read_bytes(), b"preserve history")
            return json.loads(result.stdout)
        run("install", "--force")
        self.assertEqual(run("uninstall")["preserved_data"], [str(home.resolve())])
        self.assertFalse((self.target / "plugin.json").exists())
        run("uninstall")
        run("install")
        self.assertTrue((self.target / "plugin.json").is_file())
        rule = Path("rules/AGENTS.md")
        self.assertEqual((self.target / rule).read_bytes(), (ROOT / "plugin" / rule).read_bytes())

    def test_force_install_uses_configured_profile_for_tilde_home(self):
        profile = self.base / "monitor-profile"
        home = profile / ".codex"
        home.mkdir(parents=True)
        self.config["mcpServers"]["monitor"]["env"].update({
            "USERPROFILE" if os.name == "nt" else "HOME": str(profile),
            "CODEX_HOME": "~/.codex",
        })
        (self.target / "mcp_config.json").write_text(json.dumps(self.config))
        with closing(sqlite3.connect(home / "antigravity-monitor.sqlite")) as db:
            db.execute("CREATE TABLE jobs (updated INTEGER, trace TEXT, status TEXT)")
            db.execute("INSERT INTO jobs VALUES (0, ?, 'running')", (json.dumps({"worker": os.getpid()}),))
            db.commit()
        result = subprocess.run([sys.executable, str(ROOT / "install.py"), "install", "--force",
            "--target-dir", str(self.target), "--json"], cwd=self.base, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(json.loads(result.stderr)["waiting_for_tasks"])
        self.assertEqual(updates.installed_version(self.target), "1.1.2")
        self.assertFalse((self.target / "~").exists())

    def test_rate_limited_api_uses_project_release_metadata(self):
        for code in (403, 429):
            error = HTTPError(updates.LATEST_API, code, "rate limited", {}, None)
            body = io.BytesIO(json.dumps({**release_json("2.11.0"), "body": "## 简体中文\n- **显示更新摘要**：说明\n\n## English\n- Update summary"}).encode())
            with patch.object(updates, "open_github", side_effect=[error, body]) as opened:
                release = updates.latest_release()
                self.assertEqual(release["version"], "2.11.0")
                self.assertEqual(release["highlights"], ["显示更新摘要"])
                self.assertEqual(release["localized_highlights"]["en"], ["Update summary"])
                self.assertEqual(opened.call_args.args[0], updates.LATEST_METADATA)

    def test_local_candidate_reports_published_version_separately(self):
        (self.target / "plugin.json").write_text(json.dumps({"name": updates.NAME, "version": "2.3.5"}))
        metadata = json.dumps(release_json("2.3.4")).encode()
        with patch.object(updates, "open_github", return_value=io.BytesIO(metadata)):
            state = updates.MonitorUpdates(self.target).check()
        self.assertEqual((state["installed_version"], state["latest_release_version"]), ("2.3.5", "2.3.4"))
        self.assertNotIn("available_version", state)

    def test_release_dialog_uses_latest_features_across_skipped_versions(self):
        body = ("概述\n## ✨ 这次更新了什么\n### 1. 使用 `Git` 子模块\n- 更长的说明\n"
                "### 2. 续跑改进\n<details>其他版本变化</details>\n## 如何升级\n- 安装命令")
        data = {**release_json("2.1.4"), "body": body}
        (self.target / "plugin.json").write_text(json.dumps({"name": updates.NAME, "version": "2.1.1"}))
        with patch.object(updates, "open_github", return_value=io.BytesIO(json.dumps(data).encode())):
            status = updates.MonitorUpdates(self.target).check()
        self.assertEqual(status["available_version"], "2.1.4")
        self.assertEqual(status["release_highlights"], ["使用 Git 子模块", "续跑改进"])
        self.assertEqual(updates.release_highlights(None), [])

    def test_same_version_code_changes_require_reload_but_preferences_do_not(self):
        entry = self.target / "server.py"
        entry.write_bytes(b"version = 1")
        before = updates.MonitorUpdates(self.target)
        (self.target / "workspace-names.json").write_bytes(b"{}")
        (self.target / "mcp_config.json").write_bytes(b"{}")
        entry.write_bytes(b"version = 1")
        self.assertFalse(before.local_state()["reload_required"])
        replacement = self.target / "new"
        replacement.write_bytes(b"version = 2")
        stamp = entry.stat().st_mtime_ns
        os.utime(replacement, ns=(stamp, stamp))
        replacement.replace(entry)
        result = before.local_state()
        self.assertEqual(result["installed_version"], result["loaded_version"])
        self.assertNotEqual(result["installed_build"], result["loaded_build"])
        self.assertTrue(result["reload_required"])
        with patch.object(updates, "latest_release") as network, self.assertRaises(ValueError):
            before.install("2.0.0")
        network.assert_not_called()
        after = updates.MonitorUpdates(self.target)
        self.assertFalse(after.local_state()["reload_required"])
        (self.target / "ui").mkdir()
        (self.target / "ui/app.html").write_bytes(b"<html>new</html>")
        self.assertTrue(after.local_state()["reload_required"])
        (self.target / "ui/app.html").unlink()
        self.assertFalse(after.local_state()["reload_required"])

    def test_manifest_failure_pauses_both_executors_until_verified(self):
        import routing
        manifest = self.target / "plugin.json"
        original = manifest.read_bytes()
        entry = self.target / "server.py"
        entry.write_bytes(b"old")
        manager = updates.MonitorUpdates(self.target)
        self.assertFalse(manager.runtime_state(poll=True)["reload_required"])
        with patch.object(updates, "monitor", manager):
            for bad in (None, b"{", b"\xff", b"null", b"{}", b'{"name":"other","version":"1.1.2"}',
                        b'{"name":"antigravity-codex-monitor","version":"bad","version":"1.1.2"}',
                        *[json.dumps({"name":updates.NAME, "version":v}).encode()
                          for v in (None, [1], "broken", "1.2", 1)]):
                with self.subTest(manifest=bad):
                    if bad is None:
                        manifest.unlink()
                    else:
                        manifest.write_bytes(bad)
                    self.assertEqual(manager.runtime_state(poll=True)["runtime_error"], "manifest")
                    for executor in ("codex", "dsh"):
                        with self.assertRaisesRegex(ValueError, "plugin.json"):
                            routing.start_job(None, "never-start", executor)
                    state = manager.runtime_state(poll=True)
                    self.assertEqual(state["runtime_error"], "manifest")
                    self.assertEqual(state["installed_version"], "")
                    self.assertTrue(state["reload_required"])
                    self.assertTrue(updates.MonitorUpdates(self.target).runtime_state()["reload_required"])
                    manifest.write_bytes(original)
                    self.assertFalse(manager.runtime_state(poll=True)["reload_required"])
            entry.write_bytes(b"new")
            manifest.unlink()
            cold = updates.MonitorUpdates(self.target)
            self.assertTrue(manager.local_state()["reload_required"])
            manifest.write_bytes(original)
            self.assertTrue(manager.local_state()["reload_required"])
            self.assertTrue(cold.runtime_state()["reload_required"])
            self.assertFalse(updates.MonitorUpdates(self.target).runtime_state()["reload_required"])
            entry.write_bytes(b"old")
            self.assertFalse(manager.local_state()["reload_required"])

    def test_unreadable_installation_recovers_without_caching_an_error(self):
        manifest = self.target / "plugin.json"
        read = Path.read_bytes
        def deny(path):
            if path == manifest:
                raise PermissionError("busy")
            return read(path)
        with patch.object(Path, "read_bytes", deny), patch.object(updates, "latest_release") as network:
            state = self.manager.check(manual=True)
            network.assert_not_called()
            self.assertTrue(state["reload_required"])
            self.assertEqual(state["runtime_error"], "manifest")
        with patch.object(updates, "runtime_build", return_value=""):
            self.assertEqual(self.manager.runtime_state()["runtime_error"], "files")
        self.assertFalse(self.manager.runtime_state(poll=True)["reload_required"])

    def test_manifest_change_during_digest_blocks_admission(self):
        digest = updates.runtime_build
        def interrupted(root):
            result = digest(root)
            (root / "plugin.json").write_bytes(b"{")
            return result
        with patch.object(updates, "runtime_build", side_effect=interrupted):
            state = self.manager.runtime_state()
        self.assertTrue(state["reload_required"])
        self.assertEqual(state["runtime_error"], "manifest")

    def test_same_identity_in_place_edit_and_rollback_recheck_bytes(self):
        entry = self.target / "server.py"
        entry.write_bytes(b"one")
        before = updates.MonitorUpdates(self.target)
        stamp = entry.stat()
        with patch.object(updates.time, "monotonic", return_value=10):
            self.assertFalse(before.runtime_state(poll=True)["reload_required"])
            entry.write_bytes(b"two")
            os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(entry.stat().st_ino, stamp.st_ino)
            self.assertTrue(before.local_state()["reload_required"])
            self.assertTrue(before.runtime_state(poll=True)["reload_required"])
            entry.write_bytes(b"one")
            os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertFalse(before.runtime_state()["reload_required"])
            entry.write_bytes(b"two")
            os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with patch.object(updates.time, "monotonic", return_value=13.1):
            self.assertTrue(before.runtime_state(poll=True)["reload_required"])
        self.assertFalse(updates.MonitorUpdates(self.target).runtime_state()["reload_required"])

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "installed MCP SDK required")
    def test_mcp_reload_ignores_old_equal_size_timestamp_bytecode(self):
        import py_compile
        import shutil
        root = self.base / "helper"
        shutil.copytree(ROOT / "plugin", root, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("monitor_source.py", "monitor_language.py"):
            module = root / name
            source, stamp = module.read_bytes(), module.stat()
            module.write_bytes(b"raise RuntimeError('stale cached module')\n".ljust(len(source), b" "))
            os.utime(module, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            py_compile.compile(str(module), doraise=True,
                               invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
            module.write_bytes(source)
            os.utime(module, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        env = dict(os.environ, ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY="1", CODEX_MONITOR_ENABLE_HTTP="0",
                   PYTHONPATH=str(root), DSH_HOME=str(self.base / "dsh"))
        entries = [str(root / "server.py")]
        if os.name == "nt":
            entries.extend([entries[0].upper(), entries[0].lower()])
        for entry in entries:
            with self.subTest(entry=entry):
                result = subprocess.run([sys.executable, "-B", entry], cwd=self.base, env=env,
                                        input=b"", capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr[-600:])

    def test_checks_share_metadata_and_keep_migration_visible_offline(self):
        latest = {"version": "2.10.0"}
        with patch.object(updates, "latest_release", return_value=latest) as api, patch.object(updates, "fetch_package") as download:
            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(lambda _: self.manager.check(), range(12)))
            self.assertTrue(all(r["major_update"]["from_version"] == "1.1.2" for r in results))
            self.assertIn("DSH", results[0]["major_update"]["message"])
            api.assert_called_once()
            download.assert_not_called()
            self.assertGreater(updates.version_number("2.10.0"), updates.version_number("2.9.9"))
            self.assertIsNone(updates.major_notice("2.0.0", "2.10.0"))
        (self.target / updates.NOTICE_FILE).write_text(json.dumps(updates.major_notice("1.1.0", "2.1.1")))
        self.manager.checked_at = float("-inf")
        with patch.object(updates, "latest_release", side_effect=OSError("offline")):
            status = self.manager.check()
        self.assertEqual(status["upgrade_notice"]["from_version"], "1.1.0")
        self.assertTrue(status["check_error"])

    def test_latest_accepts_only_the_projects_stable_release_asset(self):
        for change in ("stable", "draft", "prerelease", "wrong_url", "missing_asset", "missing_digest", "beta"):
            with self.subTest(change=change):
                data = release_json("2.11.0")
                if change in {"draft", "prerelease"}:
                    data[change] = True
                elif change == "wrong_url":
                    data["assets"][0]["browser_download_url"] = "https://example.org/unrelated.zip"
                elif change == "missing_asset":
                    data["assets"] = []
                elif change == "missing_digest":
                    data["assets"][0].pop("digest")
                elif change == "beta":
                    data["tag_name"] += "-beta.1"
                with patch.object(updates, "open_github", return_value=io.BytesIO(json.dumps(data).encode())):
                    if change == "stable":
                        self.assertEqual(updates.latest_release()["version"], "2.11.0")
                    else:
                        with self.assertRaises(ValueError):
                            updates.latest_release()

    def test_clicked_version_does_not_follow_a_newer_tag_or_start_during_a_task(self):
        with patch.object(updates, "active_jobs", return_value=True), patch.object(updates, "latest_release") as api:
            self.assertTrue(self.manager.install("2.1.1")["waiting_for_tasks"])
            api.assert_not_called()
        with patch.object(updates, "active_jobs", return_value=False), patch.object(updates, "fetch_package") as download:
            with patch.object(updates, "latest_release", return_value={"version": "2.2.0"}):
                with self.assertRaisesRegex(ValueError, "正式版已变化"):
                    self.manager.install("2.1.1")
            download.assert_not_called()
        release = {"size": 3, "digest": hashlib.sha256(b"abc").hexdigest(), "url": "fixture"}
        with patch.object(updates, "open_github", return_value=io.BytesIO(b"bad")):
            with self.assertRaisesRegex(ValueError, "校验失败"):
                updates.fetch_package(release, self.base / "bad.zip")
        self.assertEqual(updates.installed_version(self.target), "1.1.2")

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "installed MCP SDK required")
    def test_click_installs_verified_bundle_once_and_notice_can_be_dismissed(self):
        version = updates.installed_version(ROOT / "plugin")
        prefix = f"{updates.NAME}-v{version}/"
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w", zipfile.ZIP_DEFLATED) as bundle:
            bundle.write(ROOT / "install.py", prefix + "install.py")
            for path in (ROOT / "plugin").rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts and path.name != "mcp_config.json":
                    bundle.write(path, prefix + path.relative_to(ROOT).as_posix())
        archive = content.getvalue()
        metadata = json.dumps(release_json(version, archive)).encode()
        policy = b'{"custom": true}'
        (self.target / "workspace-names.json").write_bytes(policy)
        def github(url, _accept):
            return io.BytesIO(metadata if url == updates.LATEST_API else archive)
        with patch.object(updates, "open_github", side_effect=github) as api, patch.object(updates, "active_jobs", return_value=False):
            self.assertEqual(self.manager.check()["available_version"], version)
            self.assertEqual(api.call_count, 1)
            response = self.manager.install(version)
            self.assertTrue(response["reload_required"])
            self.assertEqual(response["installed_version"], version)
            self.assertEqual(response["upgrade_notice"]["from_version"], "1.1.2")
            self.manager.install(version)
            self.assertEqual(api.call_count, 3)
        saved = json.loads((self.target / "mcp_config.json").read_text())
        tools = saved["mcpServers"]["monitor"].pop("tools")
        self.assertTrue(tools["open_codex_monitor"]["eager"])
        self.assertTrue(tools["continue_monitor_dispatch"]["eager"])
        self.assertEqual(len(tools), 17)
        self.assertFalse(tools['open_codex_monitor_batch']['eager'])
        self.assertEqual(sum(t["eager"] is False for t in tools.values()), 15)
        self.assertEqual(saved, self.config)
        self.assertEqual((self.target / "workspace-names.json").read_bytes(), policy)
        for name in ("cli_updates.py", "executables.py", "ui/app.html", "skills/monitor-dispatch/SKILL.md"):
            self.assertEqual((self.target / name).read_bytes(), (ROOT / "plugin" / name).read_bytes(), name)
        reopened = updates.MonitorUpdates(self.target)
        self.assertFalse(reopened.local_state()["reload_required"])
        self.assertTrue(reopened.acknowledge("1.0.0", version)["upgrade_notice"])
        self.assertIsNone(reopened.acknowledge("1.1.2", version)["upgrade_notice"])
        self.assertIsNone(updates.read_notice(self.target))

    def test_failed_update_verification_restores_original_installation(self):
        spec = importlib.util.spec_from_file_location("monitor_installer_test", ROOT / "install.py")
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        args = argparse.Namespace(target_dir=self.target, force=True, python=sys.executable, update_from="1.1.2")
        before = {p.name: p.read_bytes() for p in self.target.iterdir()}
        info = {"python": {"path": sys.executable}, "standalone_skill_conflict": False}
        stream = io.StringIO()
        with patch.object(installer, "doctor", return_value=info), redirect_stderr(stream):
            with patch.object(installer, "verify", side_effect=RuntimeError("bad MCP")):
                with self.assertRaisesRegex(RuntimeError, "bad MCP"):
                    installer.install(args)
        self.assertIn("大版本更新", stream.getvalue())
        self.assertIn("DSH", stream.getvalue())
        self.assertEqual({p.name: p.read_bytes() for p in self.target.iterdir()}, before)

    def test_preview_check_is_read_only_and_install_requires_a_same_origin_post(self):
        class Quiet(dashboard_server.DashboardHandler):
            def log_message(self, *args):
                pass
        with dashboard_server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_port
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                with patch.object(updates, "latest_release") as network:
                    conn.request("GET", "/api/health")
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    status = json.loads(response.read())
                    self.assertTrue(status['ok'])
                    self.assertEqual(status['pid'], os.getpid())
                    self.assertEqual(status['loaded_build'], status['installed_build'])
                    self.assertEqual(status['listener']['state'], 'inactive')
                    with patch.object(updates, "monitor", self.manager):
                        (self.target / "plugin.json").unlink()
                        conn.request("GET", "/api/health")
                        invalid = json.load(conn.getresponse())
                        self.assertFalse(invalid['ok'])
                        self.assertTrue(invalid['reload_required'])
                        self.assertEqual(invalid['runtime_error'], 'manifest')
                    network.assert_not_called()
                headers = {"Content-Type": "application/json", "X-Monitor-Action": "update"}
                with patch.object(dashboard_server.cli_updates, "check", return_value={"available_version": "2.1.1"}) as check, \
                     patch.object(updates.monitor, "install", return_value={"installed_version": "2.1.1"}) as install:
                    conn.request("GET", "/api/update")
                    response = conn.getresponse()
                    self.assertEqual(json.load(response)["available_version"], "2.1.1")
                    check.assert_called_once_with(False, "both")
                    for target in ("monitor", "cli"):
                        conn.request("GET", "/api/update?manual=1&target=" + target)
                        response = conn.getresponse()
                        response.read()
                        self.assertEqual(response.status, 200)
                        check.assert_called_with(True, target)
                    conn.request("POST", "/api/update/install", '{"version":"2.1.1"}', headers)
                    response = conn.getresponse()
                    response.read()
                    self.assertEqual(response.status, 403)
                    install.assert_not_called()
                    with patch.object(dashboard_server.cli_updates, "manage") as manage:
                        conn.request("POST", "/api/update/cli", '{"action":"enable"}', headers)
                        denied = conn.getresponse()
                        denied.read()
                        self.assertEqual(denied.status, 403)
                        manage.assert_not_called()
                    headers["Origin"] = f"http://127.0.0.1:{port}"
                    conn.request("POST", "/api/update/install", '{"version":"2.1.1"}', headers)
                    response = conn.getresponse()
                    self.assertEqual(json.load(response)["installed_version"], "2.1.1")
                    install.assert_called_once_with("2.1.1")
                with patch.object(dashboard_server, "stop_dispatch", return_value={"requested": True}) as stop:
                    body = json.dumps({"dispatch_id": "selected-job", "run_token": "selected-run"})
                    for origin, action in ((None, "stop"), (headers["Origin"], "delete")):
                        h = {"Content-Type": "application/json", "X-Monitor-Action": action}
                        if origin:
                            h["Origin"] = origin
                        conn.request("POST", "/api/dispatch/stop", body, h)
                        response = conn.getresponse()
                        response.read()
                        self.assertEqual(response.status, 403)
                    stop.assert_not_called()
                    conn.request("POST", "/api/dispatch/stop", body, {**headers, "X-Monitor-Action": "stop"})
                    self.assertTrue(json.load(conn.getresponse())["requested"])
                    stop.assert_called_once_with("selected-job", "selected-run", "")
                conn.close()
            finally:
                server.shutdown()
                thread.join()
