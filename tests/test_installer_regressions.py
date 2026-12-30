import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import venv

import install
from plugin import dsh_groups, updates


class InstallerRegressions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.target = self.base / "plugin"
        self.target.mkdir()
        self.manifest = self.target / "plugin.json"
        self.manifest.write_text(json.dumps({"name": install.PLUGIN_NAME, "version": "2.2.3"}))
        self.config = self.target / "mcp_config.json"
        self.history = self.base / "history"
        self.terminal_dsh = self.base / "terminal-dsh"
        env = patch.dict(os.environ, CODEX_HOME=str(self.history), DSH_HOME=str(self.terminal_dsh))
        env.start()
        self.addCleanup(env.stop)
        self.args = argparse.Namespace(target_dir=self.target, python=None, force=True, update_from=None)

    def test_personal_rules_last_change_and_deletion_win(self):
        local = self.target / "rules/AGENTS.local.md"
        local.parent.mkdir()
        local.write_bytes(b"")
        updated = "\ufeff---\r\ntrigger: always_on\r\n---\r\n只在点名时".encode()
        verify = install.validate_runtime
        def modify(staged):
            verify(staged)
            if staged == install.ROOT / "plugin":
                return
            self.assertFalse((staged / "rules/AGENTS.local.md").exists())
            local.write_bytes(updated)
        def remove(staged):
            verify(staged)
            if staged != install.ROOT / "plugin":
                local.unlink()
        info = {"python": {"path": sys.executable}, "standalone_skill_conflict": False}
        with patch.object(install, "doctor", return_value=info):
            with patch.object(install, "validate_runtime", side_effect=modify):
                install.install(self.args)
            self.assertEqual(local.read_bytes(), updated)
            with patch.object(install, "validate_runtime", side_effect=remove):
                install.install(self.args)
            self.assertFalse(local.exists())

    def test_locked_personal_rules_ignore_inventory_and_incoming_file(self):
        local = self.target / "rules/AGENTS.local.md"
        local.parent.mkdir()
        local.write_bytes(b"")
        policy = self.target / install.install_recovery.ON_DEMAND
        policy.write_bytes(b"local policy")
        (self.target / install.PACKAGE_FILES).write_text(json.dumps(install.install_recovery.LOCAL_RULES))
        stage = self.base / "candidate"
        (stage / "rules").mkdir(parents=True)
        (stage / "rules/AGENTS.md").write_text("current")
        (stage / "rules/AGENTS.local.md").write_text("foreign")
        (stage / install.install_recovery.ON_DEMAND).write_text("foreign policy")
        install.replace_locked_install(stage, self.target)
        self.assertEqual(local.read_bytes(), b"")
        self.assertEqual(policy.read_bytes(), b"local policy")
        self.assertEqual((local.parent / "AGENTS.md").read_text(), "current")
        local.unlink()
        local.mkdir()
        with self.assertRaises(ValueError):
            install.install_recovery.personal_rule(self.target)

    def test_personal_rules_never_follow_links(self):
        local = self.target / "rules/AGENTS.local.md"
        local.parent.mkdir()
        try:
            local.symlink_to(self.manifest)
        except OSError:
            self.skipTest("symbolic links unavailable")
        with self.assertRaises(ValueError):
            install.install_recovery.personal_rule(self.target)
        local.unlink()
        local.parent.rmdir()
        local.parent.symlink_to(self.history, target_is_directory=True)
        with self.assertRaises(ValueError):
            install.install_recovery.personal_rule(self.target)

    def test_upgrade_configures_only_monitor_sidecar_and_preserves_explicit_choices(self):
        target = self.base / "config/plugins" / install.PLUGIN_NAME
        target.mkdir(parents=True)
        host = target.parent.parent / "config.json"
        key = target.name + "/followup"
        previous = {"other": [1,2], "plugins": {"second": {"enabled": True}},
                    "sidecars": {"other-plugin/report": {"enabled": False}, key: {"projectId": "keep"}}}
        host.write_text(json.dumps(previous))
        with patch.object(install, "DEFAULT_TARGET", target):
            install.configure_followup_sidecar(target, "timer")
            self.assertEqual(json.loads(host.read_bytes()), previous)
            install.configure_followup_sidecar(target, "auto")
            previous["sidecars"][key]["enabled"] = True
            self.assertEqual(json.loads(host.read_bytes()), previous)
            previous["sidecars"][key]["enabled"] = False
            host.write_text(json.dumps(previous))
            install.configure_followup_sidecar(target, "auto")
            self.assertEqual(json.loads(host.read_bytes()), previous)

    def test_app_upgrade_keeps_monitor_name_and_explicit_timer(self):
        target = self.base / "config/plugins" / install.PLUGIN_NAME
        target.mkdir(parents=True)
        manifest = {"name": install.PLUGIN_NAME, "version": "2.4.6"}
        (target / "plugin.json").write_text(json.dumps(manifest))
        unrelated = {"command": "other", "disabled": True}
        original = {"args": ["${PLUGIN_ROOT}/server.py", "--enable-http"], "timeout": 82,
                    "env": {"ANTIGRAVITY_MONITOR_FOLLOWUP_MODE": "timer"}}
        config = target / "mcp_config.json"
        config.write_text(json.dumps({"mcpServers": {"monitor": original, "extra": unrelated}}))
        self.args.target_dir = target
        info = {"python": {"path": sys.executable}, "standalone_skill_conflict": False}
        before = updates.MonitorUpdates(target)
        with patch.object(install, "DEFAULT_TARGET", target), patch.object(install, "doctor", return_value=info):
            install.install(self.args)
            saved = json.loads(config.read_bytes())
            self.assertTrue(before.local_state()["reload_required"])
            name = install.monitor_connection(saved)
            self.assertEqual(name, "monitor")
            self.assertEqual(set(saved["mcpServers"]), {name, "extra"})
            self.assertEqual(saved["mcpServers"]["extra"], unrelated)
            entry = saved["mcpServers"][name]
            self.assertEqual(set(entry["tools"]), {
                "open_codex_monitor", "open_codex_monitor_batch", "continue_monitor_dispatch", "get_dispatch_status",
                "set_monitor_executor", "reply_to_monitor_question", "steer_monitor_dispatch",
                "cancel_monitor_dispatch", "notify_conversation",
                "list_codex_models", "list_dsh_models", "list_dsh_workspaces", "manage_dsh_workspace",
                "list_codex_sessions", "list_dsh_sessions", "read_session", "respond_to_dsh_delegation",
            })
            self.assertEqual({n for n, c in entry["tools"].items() if c["eager"]},
                             {"open_codex_monitor", "continue_monitor_dispatch"})
            self.assertEqual(entry["env"], original["env"])
            self.assertEqual(entry["timeout"], 82)
            self.assertEqual(entry["args"], original["args"])
            self.assertFalse((target.parent.parent / "config.json").exists())
            preview = json.loads(config.read_bytes())
            preview_entry = preview["mcpServers"].pop(name)
            preview_entry["args"].append("--monitor-connection=v2_5_0")
            preview["mcpServers"]["v2_5_0"] = preview_entry
            config.write_text(json.dumps(preview))
            install.install(self.args)
            self.assertEqual(json.loads(config.read_bytes()), saved)

    def test_native_tools_respect_explicit_loading_and_background_preferences(self):
        entry = {"tools": {"open_codex_monitor": {"eager": False},
                           "get_dispatch_status": {"background": "off"},
                           "some_other_tool": {"eager": False}}}
        install.configure_direct_tools(entry)
        install.configure_direct_tools(entry)
        self.assertEqual(entry["tools"]["open_codex_monitor"], {"eager": False})
        self.assertEqual(entry["tools"]["get_dispatch_status"], {"background": "off", "eager": False})
        self.assertEqual(entry["tools"]["some_other_tool"], {"eager": False})
        self.assertNotIn("approve_dsh_action", entry["tools"])

    def test_dispatch_policy_survives_reinstall_without_editing_personal_rules(self):
        info = {"python": {"path": sys.executable}, "standalone_skill_conflict": False}
        def run(code):
            subprocess.run([sys.executable, "-B", "-c", "import routing; " + code],
                           cwd=self.target, check=True, env=dict(os.environ, PYTHONPATH=""))
        with patch.object(install, "doctor", return_value=info):
            install.install(self.args)
            policy = self.target / install.install_recovery.ON_DEMAND
            local = self.target / install.install_recovery.PERSONAL
            original = "\ufeff---\r\ntrigger: always_on\r\n---\r\n我的个人规则。".encode()
            run("assert routing.dispatch_policy() == 'proactive'")
            self.assertFalse(policy.exists() or local.exists())
            local.write_bytes(original)
            run("routing.save_global_defaults(dispatch_policy='on-demand', default_executor='dsh')")
            self.assertEqual(local.read_bytes(), original)
            content = policy.read_bytes()
            self.assertTrue(content.startswith(b"---\ntrigger: always_on\n---\n"))
            self.assertIn(b"Codex or DSH", content)
            install.install(self.args)
            self.assertEqual(policy.read_bytes(), content)
            inventory = json.loads((self.target / install.PACKAGE_FILES).read_bytes())
            self.assertTrue(set(install.install_recovery.LOCAL_RULES).isdisjoint(inventory))
            run("assert routing.dispatch_policy() == 'on-demand'; routing.save_global_defaults(codex_speed='fast')")
            self.assertEqual(policy.read_bytes(), content)
            run("routing.save_global_defaults(dispatch_policy='proactive')")
            self.assertFalse(policy.exists())
            self.assertEqual(local.read_bytes(), original)
            install.install(self.args)
            run("assert routing.dispatch_policy() == 'proactive'")
            self.assertEqual(local.read_bytes(), original)

    def test_transport_survives_package_replacement_and_process_restart(self):
        info = {"python": {"path": sys.executable}, "standalone_skill_conflict": False}
        def run(code):
            return subprocess.check_output([sys.executable, "-B", "-c", "import routing; " + code],
                                           cwd=self.target, env=dict(os.environ, ANTIGRAVITY_MONITOR_CODEX_TRANSPORT="app-server"))
        with patch.object(install, "doctor", return_value=info):
            install.install(self.args)
            run("routing.save_global_defaults(codex_transport='exec')")
            install.install(self.args)
            self.assertEqual(run("print(routing.context_state('')['global_defaults']['codex_transport'])").strip(), b"exec")

    def test_clean_and_legacy_skill_installs_use_identical_monitor_workflow(self):
        target = self.base / ".gemini/config/plugins" / install.PLUGIN_NAME
        self.args.target_dir = target
        self.args.followup_mode = "timer"
        legacy = self.base / ".gemini/config/skills/codex-worker/SKILL.md"
        current = target / "skills/monitor-dispatch/SKILL.md"
        alias = target / "skills/codex-worker/SKILL.md"
        with (patch.object(install, "DEFAULT_TARGET", target), patch.object(Path, "home", return_value=self.base),
              patch.object(install, "discover_python", return_value={"path": sys.executable}),
              patch.object(install, "executor_report", return_value={"codex": {"path": None}, "dsh": {"path": None}})):
            self.assertFalse(install.install(self.args)["standalone_skill_conflict"])
            workflow = current.read_bytes()
            rules = (target / "rules/AGENTS.md").read_bytes()
            self.assertIn(b"../monitor-dispatch/SKILL.md", alias.read_bytes())
            self.assertIn(b"monitor-dispatch", rules)
            for feature in ("antigravity-codex-monitor_monitor", "continue_monitor_dispatch", "event", "timer",
                            "low", "medium", "high", "xhigh", "max", "ultra", "persistent"):
                self.assertIn(feature.encode(), workflow)
            legacy.parent.mkdir(parents=True)
            original = b"---\nname: codex-worker\n---\nOld personal rule. Use only low or medium."
            legacy.write_bytes(original)
            self.assertTrue(install.install(self.args)["standalone_skill_conflict"])
            self.assertFalse(alias.exists())
            self.assertNotIn("skills/codex-worker/SKILL.md", json.loads((target / install.PACKAGE_FILES).read_bytes()))
            self.assertEqual(current.read_bytes(), workflow)
            self.assertEqual((target / "rules/AGENTS.md").read_bytes(), rules)
            self.assertEqual(legacy.read_bytes(), original)

    def test_upgrade_preserves_nested_interpreter_and_rolls_back_on_failure(self):
        nested = self.target / ".venv"
        venv.EnvBuilder(with_pip=False, system_site_packages=True, symlinks=os.name != "nt").create(nested)
        python = nested / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        self.config.write_text(json.dumps({"mcpServers": {"monitor": {"command": str(python)}}}))
        before = self.manifest.read_bytes()
        self.args.update_from = "2.2.3"
        info = {"python": {"path": str(python)}, "standalone_skill_conflict": False}
        with patch.object(install, "doctor", return_value=info):
            with patch.object(install, "verify", side_effect=RuntimeError("MCP verification failed")):
                with self.assertRaisesRegex(RuntimeError, "MCP verification failed"):
                    install.install(self.args)
            self.assertEqual(self.manifest.read_bytes(), before)
            self.assertTrue(python.is_file())
            self.assertFalse((self.target / "server.py").exists())
            self.args.update_from = None
            installed = install.install(self.args)
        self.assertEqual(installed["python"]["path"], str(python))
        prefix = subprocess.check_output([python, "-c", "import sys; print(sys.prefix)"], text=True).strip()
        self.assertEqual(Path(prefix).resolve(), nested)

    def test_registration_and_uninstall_use_configured_relative_dsh_home(self):
        configured_home = self.target / "user-data" / "dsh"
        profiles = []
        for home in (self.terminal_dsh, configured_home):
            patch_file = home / "profiles/desktop/cordis.patch.yml"
            patch_file.parent.mkdir(parents=True)
            patch_file.write_bytes(b"---\n[] # user's profile\n")
            profiles.append(patch_file)
        before = profiles[0].read_bytes()
        entry = {"env": {"DSH_HOME": "user-data/dsh"}}
        self.config.write_text(json.dumps({"mcpServers": {"monitor": entry}}))
        info = {"python": {"path": sys.executable}, "standalone_skill_conflict": False}
        with patch.object(install, "DEFAULT_TARGET", self.target), patch.object(install, "doctor", return_value=info):
            self.assertTrue(install.install(self.args)["dsh_desktop_groups"])
            self.assertEqual(profiles[0].read_bytes(), before)
            self.assertIn(b"antigravity-monitor-workspaces", profiles[1].read_bytes())
            self.assertEqual(install.uninstall(self.args)["preserved_data"], [str(configured_home)])
        for profile in profiles:
            self.assertEqual(profile.read_bytes(), before)

    def test_empty_desktop_profile_keeps_bridge_revision_on_first_install(self):
        desktop = self.terminal_dsh / "profiles/desktop"
        desktop.mkdir(parents=True)
        overlay = desktop / "cordis.patch.yml"
        revision = "0123456789abcdef0123"
        for original in (None, b"", b"# user settings\r\n", b"---\n# profile\n"):
            with self.subTest(original=original):
                if original is not None:
                    overlay.write_bytes(original)
                change = dsh_groups.desktop_change(self.target, revision=revision)
                registered = change[2].decode()
                self.assertIn(dsh_groups.PLUGIN_ENTRY_ID + "-" + revision, registered)
                self.assertIn(f"/{dsh_groups.DESKTOP_DIR}/{revision}/monitor-view/host.mjs", registered)
                self.assertTrue(registered.startswith((original or b"").decode()))
                dsh_groups.publish_desktop(change)
                self.assertEqual(dsh_groups.desktop_change(self.target, revision=revision)[2], change[2])

    def test_desktop_generation_rotation_and_removal(self):
        desktop = self.terminal_dsh / "profiles/desktop"
        desktop.mkdir(parents=True)
        overlay = desktop / "cordis.patch.yml"
        original = b"# user profile\n- id: hmr\n  disabled: true\n"
        overlay.write_bytes(original)
        dsh_groups.configure_desktop(self.target)
        info = {"python": {"path": sys.executable}, "standalone_skill_conflict": False}
        with patch.object(install, "DEFAULT_TARGET", self.target), patch.object(install, "doctor", return_value=info):
            with patch.object(install.subprocess, "run", wraps=subprocess.run) as run:
                install.install(self.args)
                self.assertFalse(any("workspace_names.py" in str(call) for call in run.call_args_list))
            revision = dsh_groups.installed_revision(self.target)
            self.assertTrue(revision)
            generated = self.target / dsh_groups.DESKTOP_DIR / revision
            self.assertTrue((generated / "monitor-view/host.mjs").is_file())
            self.assertEqual((generated / "dsh-session.mjs").read_bytes(),
                             (self.target / "scripts/dsh-session.mjs").read_bytes())
            registered = overlay.read_bytes()
            self.assertIn((dsh_groups.PLUGIN_ENTRY_ID + "-" + revision).encode(), registered)
            self.assertEqual(registered.count(dsh_groups.PLUGIN_ENTRY_ID.encode()), 1)
            self.assertFalse(dsh_groups.wait_for_revision(self.terminal_dsh, revision, timeout=0))
            install.install(self.args)
            self.assertEqual(overlay.read_bytes(), registered)
            install.uninstall(self.args)
            self.assertEqual(overlay.read_bytes(), original)

    def test_running_jobs_block_uninstall_with_external_or_nested_history(self):
        for home in (self.history, self.target / "history"):
            with self.subTest(home=home):
                home.mkdir()
                entry = {"env": {"CODEX_HOME": str(home)}}
                self.config.write_text(json.dumps({"mcpServers": {"monitor": entry}}))
                with sqlite3.connect(home / "antigravity-monitor.sqlite") as db:
                    db.execute("CREATE TABLE jobs (updated INTEGER, trace TEXT, status TEXT)")
                    db.execute("INSERT INTO jobs VALUES (0, ?, 'running')", (json.dumps({"worker": os.getpid()}),))
                db.close()
                with self.assertRaises(updates.TasksRunning):
                    install.uninstall(self.args)
                self.assertTrue(self.manifest.is_file())

    def test_patch_lists_preserve_entries_comments_encoding_and_document_markers(self):
        overlay = self.terminal_dsh / "profiles/desktop/cordis.patch.yml"
        overlay.parent.mkdir(parents=True)
        for source in ("---\n[] # no overrides\n...\n", "--- [{id: first}, {id: other}] # keep\n",
                       "---\n&items [\n  {id: user}, # note\n]\n",
                       "# local\r\n---\r\n  - id: example\r\n... # end\r\n",
                       "---\n- value: |+\n    no final newline"):
            with self.subTest(source=source):
                overlay.write_bytes(source.encode("utf-8-sig"))
                dsh_groups.configure_desktop(self.target)
                installed = overlay.read_bytes()
                self.assertEqual(installed.count(b"antigravity-monitor-workspaces"), 1)
                if "[" in source:
                    self.assertIn(b"[ # BEGIN antigravity-codex-monitor", installed)
                if "..." in source:
                    self.assertLess(installed.index(b"antigravity-monitor-workspaces"), installed.index(b"..."))
                dsh_groups.configure_desktop(self.target)
                self.assertEqual(overlay.read_bytes(), installed)
                dsh_groups.configure_desktop(self.target, enable=False)
                self.assertEqual(overlay.read_bytes(), source.encode("utf-8-sig"))
        overlay.write_bytes(b"settings: {user: value}\n")
        with self.assertRaisesRegex(ValueError, "cordis.patch.yml"):
            dsh_groups.configure_desktop(self.target)
        self.assertEqual(overlay.read_bytes(), b"settings: {user: value}\n")

    def test_desktop_change_preserves_user_entries_inside_marker_block(self):
        overlay = self.terminal_dsh / "profiles/desktop/cordis.patch.yml"
        overlay.parent.mkdir(parents=True)
        # Reproduces DSH Desktop appending entries before the trailing # END marker
        # while wrapping Monitor's name scalar and spacing its flow inject list.
        source = (
            "- id: agent-default-model\n"
            "  config:\n"
            "    provider: dsh-opencode-go\n"
            "    model: deepseek-v4.1-flash\n"
            "# BEGIN antigravity-codex-monitor workspace groups\n"
            "- insert:\n"
            "    - id: antigravity-monitor-workspaces\n"
            "      name: \"C:/Users/example/.gemini/config/plugins/antigravity-codex-monitor/scripts/\\\n"
            "        dsh-workspaces.mjs\"\n"
            "      inject: [ workspaceRegistry, sessionController ]\n"
            "- id: plugin-market\n"
            "  name: \"@deepseek-ai/dsh-plugin-market\"\n"
            "  config:\n"
            "    indexes:\n"
            "      - https://dshopen.org/index.json\n"
            "- id: opencode-go\n"
            "  name: dsh-opencode-go\n"
            "  config:\n"
            "    proxyURL: http://127.0.0.1:7897\n"
            "\n"
            "# END antigravity-codex-monitor workspace groups\n"
        )
        overlay.write_text(source, encoding="utf-8")
        dsh_groups.configure_desktop(self.target)
        updated = overlay.read_text(encoding="utf-8")
        self.assertIn("- id: plugin-market\n", updated)
        self.assertIn("- id: opencode-go\n", updated)
        self.assertIn("proxyURL: http://127.0.0.1:7897\n", updated)
        self.assertEqual(updated.count("antigravity-monitor-workspaces"), 1)
        # Reinserted at top of the block list so later EOF appends stay outside markers.
        self.assertLess(updated.index(dsh_groups.GROUP_END), updated.index("- id: agent-default-model"))
        self.assertLess(updated.index(dsh_groups.GROUP_END), updated.index("- id: plugin-market"))
        # Uninstall keeps all user entries intact.
        dsh_groups.configure_desktop(self.target, enable=False)
        uninstalled = overlay.read_text(encoding="utf-8")
        self.assertNotIn("antigravity-monitor-workspaces", uninstalled)
        self.assertNotIn(dsh_groups.GROUP_START, uninstalled)
        self.assertNotIn(dsh_groups.GROUP_END, uninstalled)
        self.assertIn("- id: plugin-market\n", uninstalled)
        self.assertIn("- id: opencode-go\n", uninstalled)
        self.assertIn("proxyURL: http://127.0.0.1:7897\n", uninstalled)

    def test_desktop_change_preserves_sibling_entries_and_reordered_fields_and_flow_items(self):
        overlay = self.terminal_dsh / "profiles/desktop/cordis.patch.yml"
        overlay.parent.mkdir(parents=True)
        # Shared - insert list, entry placed before - insert, and reordered fields.
        cases = (
            (
                "# BEGIN antigravity-codex-monitor workspace groups\n"
                "- id: before-monitor\n"
                "  config:\n"
                "    id: antigravity-monitor-workspaces\n"
                "- insert:\n"
                "    - id: antigravity-monitor-workspaces\n"
                "      name: \"C:/old/host.mjs\"\n"
                "      inject: [workspaceRegistry, sessionController]\n"
                "    - id: custom-sidebar\n"
                "      name: \"C:/custom/sidebar.mjs\"\n"
                "# END antigravity-codex-monitor workspace groups\n",
                ["- id: before-monitor", "id: antigravity-monitor-workspaces", "- id: custom-sidebar"],
            ),
            (
                "# BEGIN antigravity-codex-monitor workspace groups\n"
                "- insert:\n"
                "    - name: \"C:/old/host.mjs\"\n"
                "      id: \"antigravity-monitor-workspaces\"\n"
                "      inject:\n"
                "        - workspaceRegistry\n"
                "        - sessionController\n"
                "- id: after-monitor\n"
                "# END antigravity-codex-monitor workspace groups\n",
                ["- id: after-monitor"],
            ),
            (
                "[ # BEGIN antigravity-codex-monitor workspace groups (flow)\n"
                "{\"insert\": [{\"id\": \"antigravity-monitor-workspaces\", \"name\": \"C:/old/host.mjs\"}, {\"id\": \"peer\"}]},\n"
                "{\"id\": \"user-flow\"},\n"
                "# END antigravity-codex-monitor workspace groups (flow)\n"
                "]\n",
                ['{"id": "peer"}', '{"id": "user-flow"}'],
            ),
        )
        for source, expected in cases:
            with self.subTest(expected=expected):
                overlay.write_text(source, encoding="utf-8")
                dsh_groups.configure_desktop(self.target, enable=False)
                result = overlay.read_text(encoding="utf-8")
                self.assertNotIn(dsh_groups.GROUP_START, result)
                self.assertNotIn(dsh_groups.GROUP_END, result)
                for snippet in expected:
                    self.assertIn(snippet, result)
                if "before-monitor" not in source:
                    self.assertNotIn("antigravity-monitor-workspaces", result)
                else:
                    self.assertEqual(result.count("antigravity-monitor-workspaces"), 1)

    def test_rewritten_desktop_flow_and_backup(self):
        overlay = self.terminal_dsh / "profiles/desktop/cordis.patch.yml"
        overlay.parent.mkdir(parents=True)
        for body in (
            '[\n  # BEGIN antigravity-codex-monitor workspace groups (flow)\n'
            '  { "insert": [\n   { "id": "antigravity-monitor-workspaces",\n'
            '     "name": "C:/old/scripts/monitor-view/host.mjs" }\n  ] },\n'
            '  { id: plugin-market } # peer\n] # END antigravity-codex-monitor workspace groups (flow)\n',
            '- insert: [{id: antigravity-monitor-workspaces, name: /monitor-view/host.mjs}, {id: plugin-market}] # peer\n',
            '- insert:\n    - id: antigravity-monitor-workspaces\n      name: /monitor-view/host.mjs\n'
            '    # peer\n    - id: plugin-market\n',
        ):
            with self.subTest(source=body):
                overlay.write_bytes(body.encode())
                for _ in range(2):
                    dsh_groups.configure_desktop(self.target)
                    self.assertEqual(overlay.read_text().count(dsh_groups.PLUGIN_ENTRY_ID), 1)
                dsh_groups.configure_desktop(self.target, enable=False)
                self.assertNotIn(dsh_groups.PLUGIN_ENTRY_ID, overlay.read_text())
                self.assertIn('plugin-market', overlay.read_text())
                self.assertIn('# peer', overlay.read_text())
                backups = self.terminal_dsh / 'antigravity-monitor/backups'
                self.assertIn(body.encode(), [b.read_bytes() for b in backups.glob('*.yml')])

    def test_unknown_same_id_is_not_overwritten(self):
        overlay = self.terminal_dsh / "profiles/desktop/cordis.patch.yml"
        overlay.parent.mkdir(parents=True)
        example = b'- insert: [{id: antigravity-monitor-workspaces, name: user-plugin}]\n'
        overlay.write_bytes(example)
        with self.assertRaises(ValueError):
            dsh_groups.configure_desktop(self.target)
        self.assertEqual(overlay.read_bytes(), example)
