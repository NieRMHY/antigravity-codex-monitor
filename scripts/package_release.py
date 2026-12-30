"""Build the user ZIP and its fallback update metadata from the same Git revision."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile
import stat
import tempfile


INPUTS = ("plugin", "install.py", "requirements.txt", "INSTALL_SKILL.md", "INSTALL_SKILL.en.md",
          "README.md", "README.en.md", "SECURITY.md", "LICENSE", "assets", "examples")
HELPERS = {"plugin/install_recovery.py", "plugin/mcp_handoff.py", "plugin/monitor_source.py"}
LOCAL_RULES = ("/rules/agents.local.md", "/rules/monitor-on-demand.md")


WATCH_FILES = {"plugin/dsh_watch.py", "plugin/dsh_alerts.py", "plugin/dsh-watch.yml",
               "plugin/scripts/dsh-alerts.mjs"}
SESSION_FILES = {"plugin/session_routes.py", "plugin/dsh_automation.py","plugin/dsh-resident.yml","plugin/scripts/dsh-automation.mjs",
                 "plugin/scripts/dsh-storage.mjs","plugin/scripts/dsh-resident.mjs"}


RETIRED = {"plugin/dsh_watch.py", "plugin/dsh-watch.yml"}
CURRENT_FILES = (WATCH_FILES - RETIRED) | SESSION_FILES | {
    "plugin/dsh_approvals.py", "plugin/report_writer.py", "plugin/scripts/dsh-approval.mjs",
    "plugin/dsh_notices.py", "plugin/dsh_receipts.py", "plugin/dsh_upgrade.py",
    "plugin/scripts/dsh-upgrade.mjs", "plugin/scripts/dsh-schedules.mjs",
}


def runtime(version):
    if version >= (2, 8, 15):
        return runtime((2, 8, 14)) | {"plugin/tool_loading.py", "plugin/tool_diagnostics.py", "plugin/history_page.py",
                                      "plugin/batch_dispatch.py", "plugin/batch_launcher.py", "plugin/session_query.py",
                                      "plugin/session_cursor.py", "plugin/session_events.py", "plugin/session_peers.py"}
    if version >= (2, 8, 14):
        return runtime((2, 8, 13)) | {'plugin/scripts/dsh-stop.mjs','plugin/scripts/dsh-schedule-control.mjs'}
    if version >= (2, 8, 13):
        return runtime((2, 8, 12)) | {'plugin/terminal_events.py', 'plugin/dispatch_notices.py',
                                      'plugin/scripts/dsh-dispatch.mjs', 'plugin/mcp_input.py'}
    if version >= (2, 8, 12):
        return CURRENT_FILES | {'plugin/dsh_answers.py', 'plugin/dsh_subagent_models.py'}
    if version >= (2, 8, 11):
        return CURRENT_FILES
    return ((WATCH_FILES if version >= (2, 8, 9) else set()) |
            (SESSION_FILES if version >= (2, 8, 10) else set()))


def package_tree(root, archive, prefix):
    # Local candidates include tracked files plus exactly the new runtime
    # modules, never arbitrary untracked files or local MCP configuration.
    raw = subprocess.check_output(["git", "ls-files", "-z", "--", *INPUTS], cwd=root)
    names = set(raw.decode().strip("\0").split("\0")) | HELPERS
    version = tuple(map(int, json.loads((root / "plugin/plugin.json").read_bytes())["version"].split(".")))
    names |= runtime(version)
    if (root / "plugin/dispatch_children.py").is_file():
        names.update({"plugin/dispatch_children.py", "plugin/codex_children.py", "plugin/scripts/dsh-children.mjs"})
    if version >= (2, 8, 11):
        names -= RETIRED
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name in sorted(names):
            if name.casefold().endswith(LOCAL_RULES):
                continue
            path = root / name
            if path.is_symlink() or path.resolve() != path or not path.is_file():
                raise ValueError(f"Invalid package input: {name}")
            # Leave room for timezone conversion by Windows ZIP extractors.
            info = zipfile.ZipInfo(prefix + name, date_time=(2000, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = 0o755 if name.endswith(".sh") else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.create_system = 3
            bundle.writestr(info, path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", help="Git commit or WORKTREE for a local, uncommitted candidate")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--notes-file", type=Path, help="GitHub Release Markdown with ## 简体中文 and ## English sections; also used by rate-limited panels")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    local = args.revision == "WORKTREE"
    if local:
        manifest = json.loads((root / "plugin/plugin.json").read_bytes())
    else:
        sha = subprocess.check_output(["git", "rev-parse", "--verify", f"{args.revision}^{{commit}}"], cwd=root, text=True).strip()
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
        if sha == head and subprocess.check_output(
                ["git", "status", "--porcelain", "--", *INPUTS, "ui-src", ".codex-plugin"], cwd=root):
            parser.error("Release inputs differ from HEAD. Use WORKTREE for an unpublished candidate.")
        manifest = json.loads(subprocess.check_output(["git", "show", f"{sha}:plugin/plugin.json"], cwd=root))
    name, tag = manifest["name"], "v" + manifest["version"]
    args.destination.mkdir(parents=True, exist_ok=True)
    archive = (args.destination / f"{name}-{tag}.zip").resolve()
    prefix = f"{name}-{tag}/"
    with tempfile.TemporaryDirectory(dir=args.destination) as stage:
        pending = Path(stage) / archive.name
        if local:
            package_tree(root, pending, prefix)
        else:
            subprocess.run(["git", "archive", "--format=zip", f"--prefix={prefix}", "-o", str(pending), sha,
                            "--", *INPUTS], cwd=root, check=True)
        with zipfile.ZipFile(pending) as bundle:
            if any(n.casefold().endswith(LOCAL_RULES) for n in bundle.namelist()):
                raise ValueError("Personal rule in package input")
            if json.loads(bundle.read(prefix + "plugin/plugin.json")) != manifest or bundle.testzip():
                raise ValueError("Inconsistent release archive")
            if tuple(map(int, manifest["version"].split("."))) >= (2, 8, 8):
                required = HELPERS | {"plugin/dispatch_worker.py", "plugin/ui/app.html", "plugin/messages.en.json"}
                version = tuple(map(int, manifest["version"].split(".")))
                required |= runtime(version)
                if version >= (2, 8, 11) and any(prefix + name in bundle.namelist() for name in RETIRED):
                    raise ValueError("Retired DSH watch component in archive")
                for rel in required:
                    if not bundle.getinfo(prefix + rel).file_size:
                        raise ValueError(f"Missing release file: {rel}")
        pending.replace(archive)
    asset = {"name": archive.name, "state": "uploaded", "size": archive.stat().st_size,
             "browser_download_url": f"https://github.com/Lyl101010/{name}/releases/download/{tag}/{archive.name}",
             "digest": "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()}
    metadata = {"tag_name": tag, "draft": False, "prerelease": False, "assets": [asset]}
    if args.notes_file:
        metadata["body"] = args.notes_file.read_text(encoding="utf-8-sig")
    (args.destination / "monitor-update.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
