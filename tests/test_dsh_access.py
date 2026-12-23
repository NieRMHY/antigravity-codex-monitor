"""Run the installed Windows DSH desktop bundles with an isolated profile and loopback model."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

import test_dsh_checkout as checkout
import test_issue86 as fixture
import test_v285 as native
import dispatch_status
import dsh_groups
import dsh_native
import routing


DESKTOP = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/DeepSeek Harness"
RUNTIME = DESKTOP / "resources/app.asar/dsh"
DRIVER = """
const path = require('node:path');
const [runtime, projectDir] = process.argv.slice(2);
const load = require('node:module').createRequire(path.join(runtime, 'package.json'));
const {runProfile} = load('@deepseek-ai/dsh/profile-boot');
const {loadProfileDirectory, loadLayeredEnv} = load('@deepseek-ai/dsh-app-boot');
const installAnchor = path.join(runtime, 'node_modules', '@deepseek-ai', 'dsh', 'package.json');
const profile = loadProfileDirectory('dsh', projectDir, installAnchor);
runProfile({
  environment: loadLayeredEnv('dsh'), profile: 'desktop', resolvedProfile: {profile, installAnchor},
  patchFiles: [], args: ['--no-open', '--host', '127.0.0.1', '--port', '0']
}).catch(e => {console.error(String(e)); process.exitCode = 1;});
"""


class AccessChecks(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_late_checkout_failure_and_unverified_sandbox(self):
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["node", str(Path(__file__).with_name("dsh-access.mjs"))],
                           env=dict(os.environ, DSH_HOME=root), check=True, timeout=20)

    def test_restore_requires_original_request_and_source(self):
        trace = dict(dsh_request="real", dsh_delivery="prepared", workdir="new", source_workdir="old")
        event = dict(type="checkout_unchanged", request="real", cwd="old")
        for bad in (dict(event, request="other"), dict(event, cwd="unrelated")):
            self.assertFalse(dsh_native.project(trace, bad, 0))
            self.assertEqual(trace["workdir"], "new")
        self.assertTrue(dsh_native.project(trace, event, 0))
        self.assertEqual(trace["workdir"], "old")
        self.assertFalse(dsh_native.project(trace, event, 0))


@unittest.skipUnless(os.name == "nt" and (DESKTOP / "DeepSeek Harness.exe").is_file(), "requires DSH Desktop")
class DesktopAccess(unittest.TestCase):
    wait = checkout.ReadToWrite.wait
    start = fixture.NativeTransfer.start

    def setUp(self):
        fixture.NativeTransfer.setUp(self)
        os.environ.update(DSH_AGENTS_HOME=str(self.home / ".agents"),
                          ANTIGRAVITY_MONITOR_WRITE_SANDBOX="full-access")
        self.peer = self.start(fixture.Capture)
        self.peer.inputs = []
        checkout.initialize(self.cwd)
        profile = dsh_groups.home() / "profiles/desktop"
        profile.mkdir(parents=True)
        bundles = ["@deepseek-ai/dsh-" + name for name in
                   ("base", "web-app", "desktop-host", "experimental-auto-review")]
        (profile / "package.json").write_text(json.dumps(dict(
            name="isolated-desktop", private=True, dependencies={name: "*" for name in bundles},
            dsh=dict(profile=dict(bundles=bundles)))))
        (profile / "cordis.yml").write_text("[]\n")
        (profile / "cordis.patch.yml").write_text(
            '- id: permission\n  name: "@deepseek-ai/dsh-permission-presets"\n  config:\n'
            '    defaultPreset: danger-full-access\n')
        dsh_groups.configure_desktop(Path(dsh_native.__file__).parent)
        driver = self.home / "desktop.cjs"
        driver.write_text(DRIVER)
        env = dict(routing.codex_environment(), ELECTRON_RUN_AS_NODE="1", LOCALAPPDATA=str(self.home / "Local"),
                   APPDATA=str(self.home / "Roaming"), DSH_PRIMARY_RUNTIME=str(DESKTOP / "resources/runtime/primary-runtime"))
        self.assertTrue(Path(env["DSH_HOME"]).is_relative_to(self.home))
        args = [DESKTOP / "DeepSeek Harness.exe", "--expose-internals", driver, RUNTIME, profile]
        with open(self.home / "host.log", "wb") as output:
            self.proc = subprocess.Popen(args, cwd=self.cwd, env=env, stdout=output,
                                         stderr=output, creationflags=dsh_native.FLAGS)
        self.addCleanup(self.stop_host)
        for _ in range(200):
            if dsh_native.descriptor() or self.proc.poll() is not None:
                break
            time.sleep(.1)
        host = dsh_native.descriptor()
        self.assertTrue(host, "Desktop profile did not start")
        self.assertEqual(host["projectProtocol"], dsh_native.PROJECT_PROTOCOL)
        self.assertEqual(host["permissions"].count("read-only"), 1)
        self.assertIn("workspace-write", host["permissions"])
        routing.save_global_defaults(default_executor="dsh", workspace_mode="worktree")

    def stop_host(self):
        if self.proc.poll() is None:
            self.proc.terminate()
        self.proc.wait(timeout=15)

    def test_live_bridge_recreates_missing_descriptor_without_restart(self):
        profile = dsh_groups.home()
        path = profile / "antigravity-monitor/bridge.json"
        original = dsh_native.descriptor()
        path.unlink()
        for _ in range(100):
            if dsh_native.descriptor():
                break
            time.sleep(.1)
        self.assertIsNone(self.proc.poll())
        self.assertEqual(dsh_native.descriptor(), original)
        self.assertIsInstance(dsh_native.query("sessions", limit=1), dict)

    def test_desktop_reloads_old_entry_then_changed_dependency(self):
        routing.prepare("room", "initial", "Read", str(self.cwd), mode="read-only")
        sid = self.wait("initial")["session_id"]
        profile = dsh_groups.home()
        plugin = self.home / "Monitor 插件"
        shutil.copytree(Path(dsh_native.__file__).parent / "scripts", plugin / "scripts")
        overlay = profile / "profiles/desktop/cordis.patch.yml"
        original = overlay.read_bytes()
        self.assertTrue(dsh_groups.has_registration(original))
        self.assertNotIn("bridgeRevision", dsh_native.descriptor())

        def refresh():
            rev = dsh_groups.stage_desktop_bridge(plugin)
            dsh_groups.configure_desktop(plugin)
            self.assertTrue(dsh_groups.wait_for_revision(profile, rev, timeout=20))
            self.assertIsNone(self.proc.poll())
            self.assertEqual(overlay.read_text().count(dsh_groups.PLUGIN_ENTRY_ID), 1)
            self.assertEqual(dsh_groups._clean(overlay.read_bytes().decode()), dsh_groups._clean(original.decode()))
            return rev

        first = refresh()
        host = dsh_native.descriptor()
        self.assertEqual(refresh(), first)
        self.assertEqual(dsh_native.descriptor()["port"], host["port"])
        # Keep the protocol constant. A cached ESM dependency would still
        # advertise the original capabilities, even after the entry changed.
        module = plugin / "scripts/dsh-session.mjs"
        content = module.read_bytes()
        module.write_bytes(content.replace(b"projectProtocol:", b"probeUpdated: true, projectProtocol:"))
        self.assertNotEqual(refresh(), first)
        self.assertTrue(dsh_native.descriptor().get("probeUpdated"))
        module.write_bytes(content)
        self.assertEqual(refresh(), first)
        self.assertNotIn("probeUpdated", dsh_native.descriptor())
        self.peer.RequestHandlerClass = native.WriteHandler
        routing.continue_dispatch("room", "initial", "write", "Write native-proof.txt", mode="write")
        tr = self.wait("write")
        self.assertEqual(tr["session_id"], sid)
        self.assertEqual((Path(tr["workdir"]) / "native-proof.txt").read_text(), "checkout only")
        self.assertFalse((self.cwd / "native-proof.txt").exists())

    def failed(self, did, reason):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            state = dispatch_status.summary("room", did)
            if state["status"] not in ("running", "pending"):
                self.assertEqual(state["status"], "failed", state)
                self.assertIn(reason, state["error_detail"])
                with routing.connection() as db:
                    return json.loads(db.execute("SELECT trace FROM jobs WHERE id=?", (did,)).fetchone()[0])
            time.sleep(.1)
        self.fail("Timed out waiting for " + did)

    def test_failed_restriction_still_limits_resumes(self):
        routing.save_workspace_mode("room", "in-place")
        routing.save_dsh_model_settings("room", policy="allow_override")
        for case in ("temporary", "explicit", "parent"):
            folder = self.cwd / case
            folder.mkdir()
            first, failed = "base-" + case, "failed-" + case
            self.peer.RequestHandlerClass = fixture.Capture
            routing.prepare("room", first, "Say OK", str(folder), mode="write", dsh_permission="workspace-write")
            sid = self.wait(first)["session_id"]
            restriction = dict(mode="write", dsh_permission="read-only") if case == "explicit" else dict(mode="read-only")
            routing.continue_dispatch("room", first, failed, "Only inspect", dsh_model="missing-provider/fixture",
                                      **restriction)
            self.assertFalse(self.failed(failed, "missing-provider").get("session_id"))
            self.peer.RequestHandlerClass = native.WriteHandler
            if case == "parent":
                routing.continue_dispatch("room", failed, case, "Continue")
            else:
                routing.prepare("room", case, "Continue", "", resume=sid)
            self.assertEqual(self.denied(case)["session_id"], sid)

    def test_rejected_permission_keeps_original_directory(self):
        routing.prepare("room", "inspect", "Read", str(self.cwd), mode="read-only")
        sid = self.wait("inspect")["session_id"]
        before = len(self.peer.inputs)
        routing.continue_dispatch("room", "inspect", "bad", "Write", mode="write", dsh_permission="unknown-test")
        failed = self.failed("bad", "unknown-test")
        self.assertEqual(len(self.peer.inputs), before)
        self.assertEqual(Path(failed["workdir"]), self.cwd)
        self.assertEqual(Path(dsh_native.query("inspect", session=sid)["workdir"]), self.cwd)
        self.peer.RequestHandlerClass = native.WriteHandler
        routing.continue_dispatch("room", "bad", "recover", "Write native-proof.txt", mode="write")
        recovered = self.wait("recover")
        self.assertEqual(recovered["session_id"], sid)
        self.assertEqual(recovered["dsh_permission"], "workspace-write")
        self.assertNotEqual(Path(recovered["workdir"]), self.cwd)
        self.assertEqual((Path(recovered["workdir"]) / "native-proof.txt").read_text(), "checkout only")
        self.assertFalse((self.cwd / "native-proof.txt").exists())

    def denied(self, did):
        trace = self.wait(did)
        self.assertEqual(trace["transport_kind"], "dsh_desktop")
        self.assertEqual(trace["dsh_permission"], "read-only")
        with routing.connection() as db:
            events = [json.loads(r[0]) for r in db.execute("SELECT event FROM job_events WHERE job_id=?", (did,))]
        self.assertTrue(any(e.get("phase") == "error" and "read-only" in e.get("output", "") for e in events))
        self.assertFalse(list(self.home.rglob("native-proof.txt")))
        return trace

    def test_switch_and_sticky_read_only(self):
        routing.prepare("room", "inspect", "Read", str(self.cwd), mode="read-only")
        first = self.wait("inspect")
        sid = first["session_id"]
        self.assertEqual(first["dsh_permission"], "read-only")
        self.assertEqual(Path(first["workdir"]), self.cwd)
        routing.continue_dispatch("room", "inspect", "edit", "Say OK", mode="write")
        writable = self.wait("edit")
        self.assertEqual(writable["dsh_permission"], "workspace-write")
        self.assertNotEqual(Path(writable["workdir"]), self.cwd)
        self.peer.RequestHandlerClass = native.WriteHandler
        routing.continue_dispatch("room", "edit", "view", "Write native-proof.txt", mode="read-only")
        protected = self.denied("view")
        self.assertEqual((protected["session_id"], protected["workdir"]), (sid, writable["workdir"]))
        self.peer.RequestHandlerClass = fixture.Capture
        routing.prepare("room", "again", "Say OK", "", mode="write", resume=sid)
        self.assertEqual(self.wait("again")["dsh_permission"], "workspace-write")

    def test_preset_does_not_move_or_write(self):
        routing.prepare("room", "read", "Read", str(self.cwd), mode="read-only", dsh_permission="read-only")
        sid = self.wait("read")["session_id"]
        self.peer.RequestHandlerClass = native.WriteHandler
        routing.continue_dispatch("room", "read", "blocked", "Write native-proof.txt", mode="write")
        self.assertEqual(Path(self.denied("blocked")["workdir"]), self.cwd)
        self.assertEqual(Path(dsh_native.query("inspect", session=sid)["workdir"]), self.cwd)
        self.assertFalse((self.home / "scratch/worktrees").exists())
        routing.save_global_defaults(conversation="room", chat_dsh={"permission": "read-only"})
        routing.prepare("room", "saved", "Write native-proof.txt", str(self.cwd),
                        mode="write", dsh_permission="workspace-write")
        self.assertEqual(Path(self.denied("saved")["workdir"]), self.cwd)
