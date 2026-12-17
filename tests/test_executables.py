"""CLI discovery with installation records outside the process PATH."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
import executables


class ExecutableTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for manager in (patch.dict(os.environ, {"PATH": ""}, clear=True),
                        patch.object(Path, "home", return_value=self.root)):
            manager.start()
            self.addCleanup(manager.stop)
        executables.refresh()
        self.addCleanup(executables.refresh)

    def make_cli(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        path.chmod(0o755)
        return path

    def test_custom_npm_prefix_and_explicit_portable_binary(self):
        prefix = self.root / "自定义 tools"
        (self.root / ".npmrc").write_text(f'prefix="{prefix}"\n', encoding="utf-8")
        for name in ("codex", "dsh"):
            rel = name + ".cmd" if os.name == "nt" else "bin/" + name
            cli = self.make_cli(prefix / rel)
            self.assertEqual(executables.executable(name), str(cli))
        extra = self.make_cli("portable/独立程序.exe")
        with patch.dict(os.environ, ANTIGRAVITY_MONITOR_CODEX_PATH=str(extra)):
            self.assertEqual(executables.executable("codex"), str(extra))
            extra.unlink()
            self.assertIsNone(executables.executable("codex"))

    def test_transient_version_probe_retries_before_success_cache_expires(self):
        cli = self.make_cli("temporary.exe")
        with patch.object(executables, "executable", return_value=str(cli)), \
                patch.object(executables, "_probe", side_effect=[{"available": False}, {"available": True}]) as probe, \
                patch.object(executables.time, "monotonic", return_value=10) as now:
            self.assertFalse(executables.probe("codex")["available"])
            now.return_value = 12
            self.assertFalse(executables.probe("codex")["available"])
            now.return_value = 14
            self.assertTrue(executables.probe("codex")["available"])
            now.return_value = 70
            self.assertTrue(executables.probe("codex")["available"])
            self.assertEqual(probe.call_count, 2)

    def test_secondary_bundle_reuses_version_until_replaced_without_skipping_health_checks(self):
        binary = self.make_cli("codex.exe")
        with patch.object(executables.time, "monotonic", return_value=10) as now, \
                patch.object(executables, "_probe", return_value={"available": True, "version": "codex-cli 1.2.3"}) as probe:
            executables._managed_version(binary)
            now.return_value = 80
            self.assertEqual(executables._managed_version(binary), "1.2.3")
            self.assertEqual(probe.call_count, 1)
            executables._probe_path("codex", str(binary))
            self.assertEqual(probe.call_count, 2)
            old = binary.stat()
            binary.write_bytes(b"replacement")
            os.utime(binary, ns=(old.st_atime_ns, old.st_mtime_ns))
            probe.return_value = {"available": True, "version": "codex-cli 2.0.0"}
            self.assertEqual(executables._managed_version(binary), "2.0.0")
            self.assertEqual(probe.call_count, 3)

    @unittest.skipUnless(os.name == "nt", "Windows pnpm shims")
    def test_versioned_pnpm_shim_uses_the_referenced_package(self):
        shim = self.make_cli("pnpm/codex.cmd")
        entry = self.make_cli("pnpm/global/5/node_modules/@openai/codex/bin/codex.js")
        shim.write_text(r'@node "%~dp0global\5\node_modules\@openai\codex\bin\codex.js" %*', encoding="ascii")
        node = self.make_cli("pnpm/node.exe")
        self.assertEqual(executables.codex_command(str(shim)), [str(node), str(entry)])

    def test_standalone_codex_with_nonstandard_home(self):
        store = self.root / "my codex home"
        cli = self.make_cli(store / "packages/standalone/current/bin" / ("codex.exe" if os.name == "nt" else "codex"))
        with patch.dict(os.environ, CODEX_HOME=str(store)):
            self.assertEqual(executables.executable("codex"), str(cli))

    def test_windows_npm_shims_resolve_without_current_directory_search(self):
        prefix = self.root / "npm prefix"
        entry = self.make_cli(prefix / "node_modules/@openai/codex/bin/codex.js")
        project = self.make_cli("project/node.exe").parent
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(project)
        with patch.object(sys, "platform", "win32"), patch.object(executables.platform, "machine", return_value="AMD64"):
            for filename, reference in (("codex.cmd", r"%dp0%\node_modules\@openai\codex\bin\codex.js"),
                                        ("codex.bat", r"%~dp0node_modules\@openai\codex\bin\codex.js")):
                shim = self.make_cli(prefix / filename)
                shim.write_text('@node "' + reference + '" %*\n', encoding="ascii")
                with patch.dict(os.environ, PATH="."):
                    with self.assertRaisesRegex(ValueError, "安全启动"):
                        executables.codex_command(shim)
                    node = self.make_cli(prefix / "node.exe")
                    self.assertEqual(executables.codex_command(shim), [str(node), str(entry)])
                    native = self.make_cli(prefix / "node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/codex/codex.exe")
                    self.assertEqual(executables.codex_command(shim), [str(native)])
                    node.unlink()
                    native.unlink()
                    colocated = self.make_cli(prefix / "codex.exe")
                    self.assertEqual(executables.codex_command(shim), [str(colocated)])
                    colocated.unlink()
            local = self.make_cli(prefix / "node_modules/.bin/codex.cmd")
            local.write_text(r'@"%dp0%\..\@openai\codex\bin\codex.exe" %*', encoding="ascii")
            binary = self.make_cli(entry.with_suffix(".exe"))
            self.assertEqual(executables.codex_command(local), [str(binary)])

    def test_windows_detects_registered_desktop_and_updated_user_path(self):
        cli = self.make_cli("custom DSH/resources/runtime/cli/bin/dsh.cmd")
        codex = self.make_cli("custom Codex/codex.exe")
        with patch.object(sys, "platform", "win32"), \
             patch.object(executables, "windows_install_dirs", return_value=[self.root / "custom DSH"]), \
             patch.object(executables, "windows_path_dirs", return_value=[str(codex.parent)]):
            self.assertEqual(executables.executable("dsh"), str(cli))
            self.assertEqual(executables.executable("codex"), str(codex))

    def test_windows_desktop_and_standalone_share_the_newer_stable_cli(self):
        standalone = self.make_cli("Programs/OpenAI/Codex/bin/codex.exe")
        runtime = self.make_cli("OpenAI/Codex/bin/0123456789abcdef/codex.exe")
        self.make_cli(runtime.parent / "codex-command-runner.exe")
        self.make_cli("OpenAI/Codex/bin/aaaaaaaaaaaaaaaa/codex.exe")  # stale, incomplete
        self.make_cli("OpenAI/Codex/bin/other/codex.exe")
        portable = self.make_cli("portable/app/resources/codex.exe")
        versions = {standalone: "0.99.1", runtime: "0.102.0"}
        def probe(name, path, **kwargs):
            self.assertEqual(name, "codex")
            return {"available": True, "path": path, "version": "codex-cli " + versions[Path(path)]}
        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, LOCALAPPDATA=str(self.root),
                PATH=str(standalone.parent)), patch.object(executables, "_windows_store_roots", return_value=()), \
                patch.object(executables, "_probe", side_effect=probe) as read:
            self.assertEqual(executables.executable("codex"), str(runtime))
            self.assertEqual(executables.executable("codex"), str(runtime))
            self.assertEqual(executables.ready_executable("codex"), str(runtime))
            self.assertEqual(read.call_count, 2)
            self.assertLessEqual(read.call_args_list[0].kwargs["timeout"], 3)
            self.assertEqual(read.call_args_list[1].kwargs["timeout"], 2)
            with patch.dict(os.environ, ANTIGRAVITY_MONITOR_CODEX_PATH=str(standalone)):
                self.assertEqual(executables.executable("codex"), str(standalone))
            with patch.dict(os.environ, PATH=str(portable.parent)):
                self.assertEqual(executables.executable("codex"), str(portable))
            with patch.dict(os.environ, PATH=str(runtime.parent)):
                versions[standalone] = "0.177.3"
                executables.refresh()
                self.assertEqual(executables.executable("codex"), str(standalone))
                versions[standalone] = "0.99.1"
                executables.refresh()
            for version in ("0.99.1", "0.90.0", "0.103.0-alpha.1", "invalid"):
                versions[runtime] = version
                executables.refresh()
                self.assertEqual(executables.executable("codex"), str(standalone))
            versions[runtime] = "0.102.0"
            executables.refresh()
            with patch.object(executables, "_probe", side_effect=[probe("codex", str(standalone)), {"available": False}]):
                self.assertEqual(executables.ready_executable("codex"), str(standalone))
            runtime.unlink()
            self.assertEqual(executables.executable("codex"), str(standalone))

    def test_windows_unhealthy_or_prerelease_primary_yields_to_working_stable_cli(self):
        standalone = self.make_cli("Programs/OpenAI/Codex/bin/codex.exe")
        runtime = self.make_cli("OpenAI/Codex/bin/0123456789abcdef/codex.exe")
        self.make_cli(runtime.parent / "codex-command-runner.exe")
        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, LOCALAPPDATA=str(self.root)), \
                patch.object(executables, "_windows_store_roots", return_value=()):
            for primary, other in [(standalone, runtime), (runtime, standalone)]:
                for invalid in (None, "bad", "0.180.0-beta.1"):
                    def fake(name, path, **kwargs):
                        version = invalid if Path(path) == primary else "0.177.3"
                        return {"available": bool(version), "path": path, "version": "codex-cli " + (version or "")}
                    with self.subTest(primary=primary, invalid=invalid), patch.dict(os.environ, PATH=str(primary.parent)), \
                            patch.object(executables, "_probe", side_effect=fake):
                        executables.refresh()
                        self.assertEqual(executables.executable("codex"), str(other))
                        self.assertEqual(executables.ready_executable("codex"), str(other))
                        with patch.dict(os.environ, ANTIGRAVITY_MONITOR_CODEX_PATH=str(primary)):
                            self.assertEqual(executables.executable("codex"), str(primary))

    def test_windows_desktop_only_and_invalid_override(self):
        runtime = self.make_cli("OpenAI/Codex/bin/0123456789abcdef/codex.exe")
        self.make_cli(runtime.parent / "codex-command-runner.exe")
        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, LOCALAPPDATA=str(self.root)), \
                patch.object(executables, "registered_dirs", return_value=[]), \
                patch.object(executables, "_windows_store_roots", return_value=()), \
                patch.object(executables, "_probe", return_value={"available": True, "version": "codex-cli 1.0.0"}):
            self.assertEqual(executables.executable("codex"), str(runtime))
            with patch.dict(os.environ, ANTIGRAVITY_MONITOR_CODEX_PATH=str(self.root / "missing.exe")):
                self.assertIsNone(executables.executable("codex"))

    def test_windows_detects_store_package_and_prefers_newer_stable_cli(self):
        store_old = self.root / "WindowsApps/OpenAI.Codex_26.1201.5006.0_x64__2p2nqsd0c76g0"
        store_new = self.root / "WindowsApps/OpenAI.Codex_26.1209.2770.0_x64__2p2nqsd0c76g0"
        framework = self.root / "WindowsApps/OpenAI.CodexPrimaryRuntime.v26-1130-87-0_26.1130.87.0_x64__3k8sg7r9htsxt"
        old_cli = self.make_cli(store_old / "app/resources/codex.exe")
        new_cli = self.make_cli(store_new / "app/resources/codex.exe")
        self.make_cli(framework / "app/resources/codex.exe")
        unrelated = self.root / "WindowsApps/OpenAI.Codex_26.1210.1000.0_x64__othergroup123"
        self.make_cli(unrelated / "app/resources/codex.exe")
        standalone = self.make_cli("Programs/OpenAI/Codex/bin/codex.exe")
        runtime = self.make_cli("OpenAI/Codex/bin/0123456789abcdef/codex.exe")
        self.make_cli(runtime.parent / "codex-command-runner.exe")

        packages = {
            unrelated.name: str(unrelated),
            "OpenAI.CodexPrimaryRuntime.v26-1130-87-0_26.1130.87.0_x64__3k8sg7r9htsxt": str(framework),
            "OpenAI.Codex_26.1201.5006.0_x64__2p2nqsd0c76g0": str(store_old),
            "OpenAI.Codex_26.1209.2770.0_x64__2p2nqsd0c76g0": str(store_new),
        }
        pkg_names = list(packages)
        appmodel_path = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"

        class FakeKey:
            def __init__(self, target):
                self.target = target

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def open_key(hive, subkey, *args):
            if isinstance(hive, FakeKey) and hive.target[0] == "packages" and subkey in packages:
                return FakeKey(("pkg", subkey))
            if subkey == appmodel_path:
                return FakeKey(("packages", None))
            prefix = appmodel_path + "\\"
            if subkey.startswith(prefix):
                pkg = subkey[len(prefix):]
                if pkg in packages:
                    return FakeKey(("pkg", pkg))
            raise OSError("missing key")

        def query_info(key):
            kind, _ = key.target
            if kind == "packages":
                return (len(pkg_names), 0, 0)
            raise OSError("not iterable")

        def enum_key(key, index):
            kind, _ = key.target
            if kind == "packages":
                return pkg_names[index]
            raise OSError("out of range")

        def query_value(key, name):
            kind, pkg = key.target
            if kind == "pkg" and name == "PackageRootFolder":
                return (packages[pkg], 1)
            raise OSError("missing value")

        reg = MagicMock(HKEY_CURRENT_USER=1, HKEY_LOCAL_MACHINE=2, KEY_READ=1, KEY_WOW64_64KEY=1, KEY_WOW64_32KEY=2)
        reg.OpenKey.side_effect = open_key
        reg.QueryInfoKey.side_effect = query_info
        reg.EnumKey.side_effect = enum_key
        reg.QueryValueEx.side_effect = query_value

        versions = {old_cli: "0.172.0", new_cli: "0.177.1", standalone: "0.172.0", runtime: "0.171.0-alpha.13.2"}

        def probe(name, path, **kwargs):
            self.assertEqual(name, "codex")
            return {"available": True, "path": path, "version": "codex-cli " + versions[Path(path)]}

        with patch.object(sys, "platform", "win32"), patch.dict(sys.modules, winreg=reg), \
                patch.dict(os.environ, LOCALAPPDATA=str(self.root)), \
                patch.object(executables, "_probe", side_effect=probe):
            executables.refresh()
            self.assertEqual(list(executables.windows_install_dirs("codex")), [store_new, store_old])
            self.assertTrue(executables.desktop_codex(new_cli))
            self.assertFalse(executables.desktop_codex(unrelated / "app/resources/codex.exe"))
            # Store package beats older standalone and prerelease desktop cache.
            self.assertEqual(executables.executable("codex"), str(new_cli))
            with patch.dict(os.environ, PATH=str(old_cli.parent)):
                self.assertEqual(executables.executable("codex"), str(new_cli))
            with patch.dict(os.environ, ANTIGRAVITY_MONITOR_CODEX_PATH=str(old_cli)):
                self.assertEqual(executables.executable("codex"), str(old_cli))
            # Newer desktop runtime beats Store package.
            versions[runtime] = "0.178.0"
            executables.refresh()
            self.assertEqual(executables.executable("codex"), str(runtime))
            # Newer standalone beats Store package and older desktop runtime.
            versions[runtime] = "0.175.0"
            versions[standalone] = "0.179.0"
            executables.refresh()
            self.assertEqual(executables.executable("codex"), str(standalone))
            # Without standalone or desktop cache, Store package alone still resolves.
            standalone.unlink()
            runtime.unlink()
            executables.refresh()
            self.assertEqual(executables.executable("codex"), str(new_cli))
            # An automatic Store update can remove the current package.
            new_cli.unlink()
            self.assertEqual(executables.executable("codex"), str(old_cli))

    def test_broken_primary_does_not_hide_a_valid_desktop_prerelease(self):
        primary = self.make_cli("Programs/OpenAI/Codex/bin/codex.exe")
        runtime = self.make_cli("OpenAI/Codex/bin/0123456789abcdef/codex.exe")
        self.make_cli(runtime.parent / "codex-command-runner.exe")

        def probe(name, path, **kwargs):
            return {"path": path, "available": Path(path) == runtime, "version": "codex-cli 0.171.0-alpha.13.2"}

        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, LOCALAPPDATA=str(self.root)), \
                patch.object(executables, "registered_dirs", return_value=[]), \
                patch.object(executables, "_windows_store_roots", return_value=()), \
                patch.object(executables, "_probe", side_effect=probe):
            self.assertEqual(executables.ready_executable("codex"), str(runtime))
            with patch.dict(os.environ, ANTIGRAVITY_MONITOR_CODEX_PATH=str(primary)):
                self.assertIsNone(executables.ready_executable("codex"))

    def test_windows_desktop_prerelease_fallback_when_no_stable_cli_exists(self):
        runtime = self.make_cli("OpenAI/Codex/bin/0123456789abcdef/codex.exe")
        self.make_cli(runtime.parent / "codex-command-runner.exe")
        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, LOCALAPPDATA=str(self.root)), \
                patch.object(executables, "registered_dirs", return_value=[]), \
                patch.object(executables, "_windows_store_roots", return_value=()):
            with patch.object(executables, "_probe", return_value={"available": True, "version": "codex-cli 0.171.0-alpha.13.2"}):
                executables.refresh()
                self.assertEqual(executables.executable("codex"), str(runtime))
            with patch.object(executables, "_probe", return_value={"available": False, "reason": "broken"}):
                executables.refresh()
                self.assertIsNone(executables.executable("codex"))
            with patch.object(executables, "_probe", return_value={"available": True, "version": "other 1.2"}):
                executables.refresh()
                self.assertIsNone(executables.executable("codex"))

    def test_macos_uses_cli_from_registered_moved_bundle(self):
        for name, relative in (("dsh", "runtime/cli/bin/dsh"), ("codex", "codex")):
            bundle = self.root / "Tools" / (name + ".app")
            cli = self.make_cli(bundle / "Contents/Resources" / relative)
            result = subprocess.CompletedProcess([], 0, str(bundle) + "\n", "")
            with patch.object(sys, "platform", "darwin"), patch.object(subprocess, "run", return_value=result) as lookup:
                self.assertEqual(executables.executable(name), str(cli))
                self.assertIn("URLForApplicationWithBundleIdentifier", lookup.call_args.args[0][-1])

    @unittest.skipUnless(sys.platform == "darwin", "requires native Launch Services")
    def test_native_launch_services_returns_an_installed_application(self):
        finder = executables.mac_app("com.apple.finder")
        self.assertIsNotNone(finder)
        self.assertTrue((finder / "Contents/Info.plist").is_file())

    def test_linux_reads_xdg_launcher_without_executing_it(self):
        data = self.root / "custom-data"
        apps = data / "applications"
        apps.mkdir(parents=True)
        for name, desktop_id, relative in (("dsh", "com.deepseek.dsh", "resources/runtime/cli/bin/dsh"),
                                           ("codex", "com.openai.codex", "resources/codex")):
            root = self.root / ("moved app " + name)
            cli = self.make_cli(root / relative)
            (apps / (desktop_id + ".desktop")).write_text(
                f'[Desktop Entry]\nExec="{(root / "Launcher").as_posix()}" %U\n', encoding="utf-8")
            with patch.object(sys, "platform", "linux"), patch.dict(os.environ, XDG_DATA_HOME=str(data)), \
                 patch.object(subprocess, "run", side_effect=AssertionError("desktop launcher must not run")):
                self.assertEqual(executables.executable(name), str(cli))

    def test_linux_codex_desktop_id_and_newer_stable_selection(self):
        data = self.root / "xdg-data"
        apps = data / "applications"
        apps.mkdir(parents=True)
        desktop_root = self.root / "opt-codex-desktop"
        desktop_cli = self.make_cli(desktop_root / "resources/codex")
        (apps / "codex-desktop.desktop").write_text(
            f'[Desktop Entry]\nExec="{(desktop_root / "start.sh").as_posix()}" %U\n', encoding="utf-8")
        standalone = self.make_cli(self.root / ".codex/packages/standalone/current/bin/codex")
        custom = self.make_cli(self.root / "custom-npm/bin/codex")
        versions = {standalone: "0.173.0", desktop_cli: "0.177.1"}

        def probe(name, path, **kwargs):
            self.assertEqual(name, "codex")
            target = Path(path).resolve()
            return {"available": True, "path": path, "version": "codex-cli " + versions[target]}

        with patch.object(sys, "platform", "linux"), \
                patch.dict(os.environ, XDG_DATA_HOME=str(data), XDG_DATA_DIRS="", PATH=str(standalone.parent)), \
                patch.object(executables, "_probe", side_effect=probe):
            executables.refresh()
            self.assertTrue(executables.desktop_codex(desktop_cli))
            self.assertFalse(executables.desktop_codex(custom))
            # Newer Desktop CLI beats an older standalone.
            self.assertEqual(executables.executable("codex"), str(desktop_cli))
            # Newer standalone beats older Desktop CLI.
            versions[standalone] = "0.178.0"
            executables.refresh()
            self.assertEqual(executables.executable("codex"), str(standalone))
            # Custom npm/PATH binary is never overridden by Desktop.
            with patch.dict(os.environ, PATH=str(custom.parent)):
                executables.refresh()
                self.assertEqual(executables.executable("codex"), str(custom))
            # Explicit override always wins.
            with patch.dict(os.environ, ANTIGRAVITY_MONITOR_CODEX_PATH=str(desktop_cli)):
                self.assertEqual(executables.executable("codex"), str(desktop_cli))

    def test_standalone_symlink_is_probed_only_once(self):
        standalone = self.make_cli(".codex/packages/standalone/current/bin/codex")
        launcher = self.root / ".local/bin/codex"
        launcher.parent.mkdir(parents=True, exist_ok=True)
        try:
            launcher.symlink_to(standalone)
        except (NotImplementedError, PermissionError) as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            self.skipTest("Windows requires permission to create symbolic links")
        desktop = self.make_cli("desktop/resources/codex")
        with patch.object(sys, "platform", "linux"), patch.dict(os.environ, PATH=str(launcher.parent)), \
                patch.object(executables, "_posix_desktop_codex_dirs", return_value=[desktop.parent]), \
                patch.object(executables, "_managed_version", return_value="0.177.1") as probe:
            self.assertEqual(executables.executable("codex"), str(launcher))
            self.assertEqual([c.args[0] for c in probe.call_args_list], [launcher, desktop])

    def test_posix_compares_every_registered_desktop_cli(self):
        user = self.make_cli("user/resources/codex")
        system = self.make_cli("system/resources/codex")
        standalone = self.make_cli(".codex/packages/standalone/current/bin/codex")
        not_a_file = self.root / "invalid/codex"
        not_a_file.mkdir(parents=True)
        folders = [user.parent, user.parent, not_a_file.parent, system.parent]
        versions = {standalone: "0.174.0", user: "0.173.0", system: "0.179.0"}

        def probe(path, *, info, timeout):
            self.assertTrue(0 < timeout <= 3)
            return versions[path]

        for platform in ("linux", "darwin"):
            with self.subTest(platform=platform), patch.object(sys, "platform", platform), \
                    patch.object(executables, "registered_dirs", return_value=folders), \
                    patch.object(executables, "_managed_version", side_effect=probe) as read:
                self.assertEqual(executables.executable("codex"), str(system))
                self.assertEqual([c.args[0] for c in read.call_args_list], [standalone, user, system])
                self.assertLessEqual(sum(c.kwargs["timeout"] for c in read.call_args_list), 6)

        standalone.unlink()
        for platform in ("linux", "darwin"):
            for version in ("", "0.190.0-beta.1"):
                versions[user] = version
                with self.subTest(platform=platform, first=version), patch.object(sys, "platform", platform), \
                        patch.object(executables, "registered_dirs", return_value=folders), \
                        patch.dict(os.environ, PATH=str(user.parent)), \
                        patch.object(executables, "_managed_version", side_effect=probe) as read:
                    self.assertEqual(executables.executable("codex"), str(system))
                    self.assertEqual([c.args[0] for c in read.call_args_list], [user, system])

    def test_managed_version_checks_share_a_deadline(self):
        candidates = [self.make_cli(f"bundle-{i}/codex") for i in range(3)]
        with patch.object(executables.time, "monotonic", side_effect=[0, 0, 5.9, 6.1]), \
                patch.object(executables, "_managed_version", side_effect=["0.174.0", ""]) as read:
            result = executables._pick_newest_codex(candidates[0], candidates, None)
        self.assertEqual(result, str(candidates[0]))
        self.assertEqual(read.call_count, 2)
        self.assertAlmostEqual(read.call_args_list[1].kwargs["timeout"], .1)

    def test_macos_desktop_and_standalone_share_the_newer_stable_cli(self):
        bundle = self.root / "Applications/Codex.app"
        desktop_cli = self.make_cli(bundle / "Contents/Resources/codex")
        standalone = self.make_cli(self.root / ".codex/packages/standalone/current/bin/codex")
        versions = {standalone: "0.173.0", desktop_cli: "0.177.1"}

        def probe(name, path, **kwargs):
            self.assertEqual(name, "codex")
            return {"available": True, "path": path, "version": "codex-cli " + versions[Path(path)]}

        with patch.object(sys, "platform", "darwin"), \
                patch.object(executables, "mac_app", return_value=bundle), \
                patch.object(executables, "_probe", side_effect=probe):
            executables.refresh()
            self.assertTrue(executables.desktop_codex(desktop_cli))
            self.assertEqual(executables.executable("codex"), str(desktop_cli))
            versions[standalone] = "0.179.0"
            executables.refresh()
            self.assertEqual(executables.executable("codex"), str(standalone))
