"""Verify the local ZIP against released installers, including both rollback orders."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

from upgrade_2814 import NAME, PERSONAL, Profile, PROBE, REPO, SEED

VERSION = "2.8.15"
CORE = {"open_codex_monitor", "continue_monitor_dispatch"}
LEGACY = CORE | {
    "get_dispatch_status", "set_monitor_executor", "reply_to_monitor_question",
    "steer_monitor_dispatch", "cancel_monitor_dispatch", "list_dsh_models",
    "list_codex_models", "list_dsh_workspaces", "manage_dsh_workspace",
    "list_codex_sessions", "list_dsh_sessions", "read_dsh_session",
    "notify_conversation", "respond_to_dsh_delegation",
}
RENAMED = LEGACY - {"read_dsh_session"} | {"read_session"}
CURRENT = RENAMED | {"open_codex_monitor_batch"}


class Installation(Profile):
    def __init__(self, home):
        super().__init__(home)
        if os.environ.get("PYTHONPATH"):
            self.env["PYTHONPATH"] = os.environ["PYTHONPATH"]
        self.config = self.target / "mcp_config.json"

    def command(self, source, action, *args):
        return json.loads(self.run(source, "install.py", action, "--target-dir", str(self.target),
                                   "--json", "--panel-only", *args))

    def install(self, source, version, *args):
        receipt = self.command(source, "install", "--python", sys.executable, *args)
        report = self.command(source, "verify")
        assert report["panel_verified"] and report["state_verified"] and report["verified"]
        assert json.loads((self.target/"plugin.json").read_bytes())["version"] == version
        if args:
            assert self.personal.read_bytes() == PERSONAL
        print("PASS install, MCP panel and state", self.home.name, version, *args, flush=True)
        return receipt

    def flags(self, expected=CURRENT):
        tools = json.loads(self.config.read_bytes())["mcpServers"]["monitor"]["tools"]
        assert set(tools) == expected, (set(tools) - expected, expected - set(tools))
        assert all(type(v["eager"]) is bool for v in tools.values())
        return {k for k, v in tools.items() if v["eager"]}


def exercise(archive):
    assert archive.name == NAME+"-v"+VERSION+".zip"
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        with zipfile.ZipFile(archive) as package:
            assert not package.testzip()
            package.extractall(root)
        candidate = root / archive.stem
        assert not (candidate/"plugin/rules/AGENTS.local.md").exists()
        fresh = Installation(root/"new")
        fresh.install(candidate, VERSION)
        assert fresh.flags() == CORE
        fresh.personal.write_bytes(PERSONAL)
        fresh.command(candidate, "tools", "--enable", "list_dsh_models", "--apply")
        fresh.install(candidate, VERSION, "--force")
        assert fresh.flags() == CORE | {"list_dsh_models"}
        # Only installs with embedded user data use the retained uninstall path.
        config = json.loads(fresh.config.read_bytes())
        config["mcpServers"]["monitor"]["env"]["DSH_HOME"] = "user-data/dsh"
        fresh.config.write_text(json.dumps(config), encoding="utf8")
        (fresh.target/"user-data/dsh").mkdir(parents=True)
        fresh.uninstall(candidate)
        fresh.install(candidate, VERSION)
        assert fresh.flags() == CORE | {"list_dsh_models"} and fresh.personal.read_bytes() == PERSONAL
        assert fresh.command(candidate, "tools", "--undo", "--apply")["applied"]
        assert fresh.flags() == CORE

        for version in ("2.8.12", "2.8.13", "2.8.14"):
            old = root / version
            subprocess.run(["git", "archive", "--format=zip", "--prefix="+version+"/", "-o", str(root/"old.zip"),
                            "v"+version, "--", "install.py", "plugin", "requirements.txt"], cwd=REPO, check=True)
            with zipfile.ZipFile(root/"old.zip") as package:
                package.extractall(root)
            profile = Installation(root/("from"+version))
            profile.install(old, version)
            profile.personal.write_bytes(PERSONAL)
            if version == "2.8.14":
                profile.probe(SEED + PROBE)
            receipt = profile.install(candidate, VERSION, "--force", "--update-from", version)
            assert profile.flags() == CORE
            migrated = set() if version == "2.8.12" else CURRENT - CORE
            assert sorted(receipt["migrated_tools"]) == sorted(migrated)
            if version != "2.8.14":
                continue

            profile.probe(PROBE)
            profile.install(old, version, "--force")
            # The old installer retains unfamiliar entries and adds its own reader.
            assert profile.flags(CURRENT | LEGACY) == CORE | {"read_dsh_session"}
            profile.probe(PROBE)
            profile.install(candidate, VERSION, "--force", "--update-from", version)
            assert profile.flags() == CORE
            profile.probe(PROBE)
            print("PASS rollback preserving explicit false flags, jobs, queues and schedules", flush=True)

        for case in ("undo", "keep", "mixed"):
            p = Installation(root/case)
            p.install(old, version)
            p.personal.write_bytes(PERSONAL)
            assert p.flags(LEGACY) == LEGACY
            if case == "mixed":
                config = json.loads(p.config.read_bytes())
                for k in CORE:
                    config["mcpServers"]["monitor"]["tools"][k]["eager"] = False
                p.config.write_text(json.dumps(config), encoding="utf8")
            p.install(candidate, VERSION, "--force", *(["--keep-tool-loading"] if case == "keep" else []))
            if case == "undo":
                assert p.flags() == CORE
                assert p.command(candidate, "tools", "--undo", "--apply")["applied"]
                # Undo removes the new batch flag, retaining the reader's new name.
                assert p.flags(RENAMED) == RENAMED
                p.install(old, version, "--force")
                assert p.flags(RENAMED | LEGACY) == RENAMED | LEGACY
                p.install(candidate, VERSION, "--force")
                assert p.flags() == CORE
            else:
                assert p.flags() == (RENAMED if case == "keep" else RENAMED - CORE)
            print("PASS", case, flush=True)


if __name__ == "__main__":
    exercise(Path(sys.argv[1]).resolve())
