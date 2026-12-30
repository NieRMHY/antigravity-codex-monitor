"""Discover and install stable Monitor releases from the project's public GitHub repository."""
from contextlib import closing, contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib import request
from urllib.error import HTTPError
from urllib.parse import urlsplit
import zipfile

if __package__:
    from .monitor_language import active_language, localize
    from . import codex_context, dispatch_log
else:
    from monitor_language import active_language, localize
    import codex_context
    import dispatch_log


def install_lock(root, *, timeout=10):
    return dispatch_log.locked(root.parent / f".{root.name}.install.lock", timeout=timeout)


def _updating(root):
    boot = root / "_monitor_boot"
    return (root / ".monitor-pending-update").is_file() or (
        (boot / ".owned").is_file() and any((boot / n).is_file() for n in ("pending.bak", "pending.undo")))


_desktop_workers = {}
_desktop_guard = threading.Lock()


def _repair_once(root):
    if __package__:
        from . import dsh_groups
        from .codex_paths import codex_home, dsh_home, monitor_connection, monitor_env
    else:
        import dsh_groups
        from codex_paths import codex_home, dsh_home, monitor_connection, monitor_env
    if (os.environ.get("ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY") == "1"
            or root != (Path.home() / ".gemini/config/plugins" / NAME).resolve()):
        return False
    # Re-resolve both homes and rebuild the proposed change on every attempt.
    # The user may have removed the plugin or disabled the bridge while busy.
    with install_lock(root, timeout=.15):
        if not installed_version(root) or _updating(root):
            return False
        path = root / "mcp_config.json"
        raw = path.read_bytes()
        config = json.loads(raw.decode("utf-8-sig"))
        entry = config["mcpServers"][monitor_connection(config)]
        env = monitor_env(entry, root)
        desktop = dsh_home(env, cwd=root, resolve=False)
        change = dsh_groups.interrupted_registration(root, desktop)
        if not change:
            return False
        with idle_dispatches(codex_home(env, cwd=root), timeout=.15):
            if path.read_bytes() != raw or _updating(root):
                return False
            return dsh_groups.publish_desktop(change)


def _desktop_attempt(root):
    try:
        return _repair_once(root)
    except (TasksRunning, PermissionError, BlockingIOError, sqlite3.OperationalError):
        return None
    except (KeyError, TypeError, AttributeError, ValueError, OSError, RuntimeError, sqlite3.Error) as error:
        print(f"Monitor desktop recovery deferred: {error}", file=sys.stderr)
        return False


def _retry_desktop(root):
    try:
        delay = .5
        deadline = time.monotonic() + 24 * 3600
        while time.monotonic() < deadline:
            time.sleep(delay)
            if _desktop_attempt(root) is not None:
                return
            delay = min(10, delay * 2)
        print("Monitor desktop recovery timed out", file=sys.stderr)
    finally:
        with _desktop_guard:
            _desktop_workers.pop(root, None)


def repair_desktop(root):
    """One short probe, then one background waiter per installation if busy."""
    result = _desktop_attempt(root)
    if result is None:
        with _desktop_guard:
            if root not in _desktop_workers:
                worker = threading.Thread(target=_retry_desktop, args=(root,),
                                          name="monitor-desktop-repair", daemon=True)
                _desktop_workers[root] = worker
                worker.start()
    return bool(result)


NAME = "antigravity-codex-monitor"
# Modify by MHY, 默认指向自有 GitHub 仓库，避免面板自动更新误拉上游覆盖二开
REPO = os.environ.get("ANTIGRAVITY_MONITOR_UPDATE_REPO") or ("NieRMHY/" + NAME)
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
LATEST_METADATA = f"https://github.com/{REPO}/releases/latest/download/monitor-update.json"
NOTICE_FILE = "major-upgrade.json"
MAX_ZIP = 32 * 1024 * 1024
MAX_UNPACKED = 128 * 1024 * 1024
MAJOR_MESSAGE = "2.x 新增 DeepSeek Harness（DSH）。你可以继续只用 Codex，也可以安装 DSH 后在每个对话中选择执行器。"


def version_number(value):
    if isinstance(value, str) and re.fullmatch(r"(?:0|[1-9]\d{0,7})(?:\.(?:0|[1-9]\d{0,7})){2}", value, re.ASCII):
        return tuple(map(int, value.split(".")))
    return ()


def _manifest_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Ambiguous Monitor manifest")
    return data


def installed_version(root):
    path = root / "plugin.json"
    try:
        if path.is_symlink() or not path.is_file():
            return ""
        manifest = json.loads(path.read_bytes().decode("utf-8-sig"), object_pairs_hook=_manifest_object)
    except (ValueError, OSError, RecursionError):
        return ""
    if not isinstance(manifest, dict) or manifest.get("name") != NAME:
        return ""
    version = manifest.get("version")
    return version if version_number(version) else ""


_RUNTIME_2813 = ["dispatch_notices.py", "terminal_events.py", "scripts/dsh-dispatch.mjs", "mcp_input.py"]
_RUNTIME_2814 = ["scripts/dsh-schedule-control.mjs", "scripts/dsh-stop.mjs"]
_RUNTIME_2815 = ["tool_loading.py", "tool_diagnostics.py", "history_page.py", "batch_dispatch.py", "batch_launcher.py",
                 "session_cursor.py","session_query.py","session_events.py","session_peers.py"]
RUNTIME_FILES = """
_yaml/__init__.py _yaml/composer.py _yaml/error.py _yaml/events.py _yaml/nodes.py _yaml/parser.py
_yaml/reader.py _yaml/resolver.py _yaml/scanner.py _yaml/tokens.py cli_updates.py codex_app_server.py
codex_children.py codex_context.py codex_paths.py codex_sidebar.py conversation_delete.py dashboard_server.py dispatch_log.py
dispatch_children.py dispatch_status.py dispatch_worker.py dispatch_workspace.py dsh-catalog.yml dsh-effort.yml dsh-goal.yml
dsh-native.yml dsh-resident.yml dsh-no-subagent.yml dsh-stored-auth.yml dsh_automation.py dsh_bridge.py dsh_context.py dsh_control.py
dsh_file_changes.py dsh_subagent_models.py dsh_groups.py dsh_history.py dsh_native.py dsh_options.py dsh_project.py
event_followup.py dsh_alerts.py dsh_answers.py dsh_approvals.py report_writer.py dsh_notices.py dsh_receipts.py dsh_upgrade.py executables.py followup_hook.py hooks.json install_recovery.py interaction_io.py
legacy_dispatch.py manual_compaction.py mcp_handoff.py messages.en.json model_catalog.py monitor_language.py
monitor_source.py question_detect.py rollout_compat.py session_routes.py routing.py run_models.py scripts/conversation.py
scripts/dsh-catalog.mjs scripts/dsh-children.mjs scripts/dsh-compaction.mjs scripts/dsh-effort.mjs scripts/dsh-file-changes.mjs
scripts/dsh-goal.mjs scripts/dsh-management.mjs scripts/dsh-native.mjs scripts/dsh-questions.mjs
scripts/dsh-alerts.mjs scripts/dsh-approval.mjs scripts/dsh-schedules.mjs scripts/dsh-upgrade.mjs scripts/dsh-automation.mjs scripts/dsh-resident.mjs scripts/dsh-storage.mjs scripts/dsh-session.mjs scripts/dsh-steer.mjs scripts/dsh-transfer.mjs scripts/dsh-workspaces.mjs
scripts/monitor-view/bridge.mjs scripts/monitor-view/client.js scripts/monitor-view/host.mjs scripts/monitor-view/package.json
scripts/monitor-view/remote.mjs scripts/monitor-view/sync.mjs scripts/run-codex.ps1 scripts/run-codex.sh
scripts/supervise_codex.py server.py session_export.py sidecars/followup/sidecar.json state_payload.py
ui/app.html updates.py windows_job.py workspace_names.py
""".split() + _RUNTIME_2813 + _RUNTIME_2814 + _RUNTIME_2815


def missing_runtime(root):
    # An inventory generated from the live directory cannot detect cold-start
    # omissions. This list is shipped in the verifier, outside that inventory.
    for folder in ("_yaml", "scripts", "scripts/monitor-view", "sidecars", "sidecars/followup", "ui"):
        if (root / folder).is_symlink():
            return folder
    # A loaded candidate can observe a complete older runtime after rollback.
    version = installed_version(root)
    for rel in RUNTIME_FILES:
        if version_number(version) < (2, 8, 15) and rel in _RUNTIME_2815:
            continue
        if version in ("2.8.12", "2.8.13") and rel in _RUNTIME_2814:
            continue
        if version == "2.8.12" and rel in _RUNTIME_2813:
            continue
        path = root / rel
        if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
            return rel
    return ""


def runtime_build(root, *, cache=None):
    """Explicit checks always read current bytes, including same-stat Windows edits."""
    refreshed = {}
    digest = hashlib.sha256()
    try:
        if (version_number(installed_version(root)) >= (2, 8, 8) or
                (root / ".monitor-package-files.json").is_file()) and missing_runtime(root):
            return ""
        for folder, suffixes in (
            (root, (".py", ".yml",)),
            (root / "_yaml", (".py",)),
            (root / "ui", (".html",)),
            (root / "scripts", (".py", ".sh", ".ps1", ".mjs", ".js")),
            (root / "scripts/monitor-view", (".json", ".mjs", ".js")),
            (root / "sidecars/followup", (".json",)),
        ):
            if not folder.is_dir() or folder.is_symlink():
                continue
            for path in sorted(folder.iterdir(), key=lambda p: p.name):
                filename = os.path.normcase(path.name)
                if os.path.normcase(path.suffix) not in suffixes and filename not in ("plugin.json", "messages.en.json", "hooks.json"):
                    continue
                if path.is_symlink():
                    continue
                info = path.stat()
                if not stat.S_ISREG(info.st_mode):
                    continue
                digest.update(path.relative_to(root).as_posix().encode() + b"\0")
                key = (path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                part = cache.get(key) if cache is not None else None
                if part is None:
                    part = hashlib.sha256(path.read_bytes()).digest()
                if cache is not None:
                    refreshed[key] = part
                digest.update(part)
    except OSError:
        return ""  # The caller must not treat an unreadable build as verified.
    if cache is not None:
        cache.clear()
        cache.update(refreshed)
    return digest.hexdigest()[:24]


def major_notice(old, new):
    previous, target = version_number(old), version_number(new)
    if previous and target and previous[0] == 1 and target[0] >= 2:
        return {"from_version": old, "to_version": new, "message": localize(MAJOR_MESSAGE), "message_key": MAJOR_MESSAGE}
    return None


def read_notice(root):
    try:
        record = json.loads((root / NOTICE_FILE).read_text(encoding="utf-8"))
        if isinstance(record, dict):
            return major_notice(record.get("from_version"), record.get("to_version"))
    except (OSError, ValueError):
        pass
    return None


class ReleaseRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme != "https" or dest.netloc not in {
            "api.github.com", "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"
        }:
            raise ValueError(localize("GitHub 下载地址异常"))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_github(url, accept):
    req = request.Request(url, headers={"Accept": accept, "User-Agent": NAME})
    opener = request.build_opener(ReleaseRedirect())
    try:
        return opener.open(req, timeout=10)
    except HTTPError as exc:
        if exc.code != 618 or not url.startswith(f"https://github.com/{REPO}/releases/"):
            raise
        exc.close()
        # An intermediate cache can retain GitHub's expired signed asset redirect.
        req = request.Request(f"{url}?refresh={time.time_ns()}", headers=req.headers)
        return opener.open(req, timeout=10)


def release_highlights(body):
    """Prefer the feature headings, or the lead phrases of a bulleted release."""
    if not isinstance(body, str):
        return []
    text = re.sub(r"<details\b[^>]*>.*?(?:</details>|$)|```.*?(?:```|$)", "", body, flags=re.I | re.S)
    section = re.search(r"(?im)^#{1,6}[^\w\n]+(?:这次(?:更新|修)了什么|更新(?:内容|亮点|摘要)|"
                        r"主要(?:变化|更新)|what['’]s (?:new|changed)|highlights)\s*$", text)
    if section:
        text = text[section.end():]
    highlights = []
    intro = ""
    use_bullets = True
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith((">", "<", "!", "---")):
            continue
        heading = re.match(r"^#{1,6}\s+(.+)", line)
        bullet = re.match(r"^(?:[-*+]\s+|\d+[.)、]\s*)(.+)", line)
        if heading:
            line = re.sub(r"^[^\w]*(?:\d+[.)、]\s*)?", "", heading[1])
            if re.match(r"如何(?:升级|安装)|(?:升级|安装)(?:方法|说明)|下载(?:地址|方式)|"
                        r"English\b|installation\b|how to (?:install|upgrade)|full changelog", line, re.I):
                break
            use_bullets = bool(re.fullmatch(r"features|fixes|bug fixes|changes|新增功能|问题修复|"
                                            r"面板细节打磨|v?\d+\.\d+\.\d+", line, re.I))
            if use_bullets:
                continue
        elif bullet:
            if not use_bullets:
                continue
            line = bullet[1]
        line = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"<[^>]+>|\*\*|__|`", "", line)
        line = re.split(r"[：。；]|:\s", line, maxsplit=1)[0].strip()
        if len(line) > 72:
            line = line[:71].rstrip() + "…"
        if not (heading or bullet):
            intro = intro or line
        elif line and line not in highlights:
            highlights.append(line)
            if len(highlights) == 4:
                break
    return highlights or ([intro] if intro else [])


def localized_highlights(body):
    """New releases use two level-two language headings in both metadata transports."""
    text = body if isinstance(body, str) else ""
    headings = list(re.finditer(r"(?im)^##[ \t]+(English|简体中文|中文)[ \t]*\r?$", text))
    if not headings:
        legacy = release_highlights(text)
        # Old releases may contain only one language. Link to the full notes in the other view.
        return {"zh-CN": legacy, "en": [] if any(re.search(r"[\u3400-\u9fff]", s) for s in legacy) else legacy}
    # Earlier bilingual releases put Chinese notes before their only "English" heading.
    prefix = text[:headings[0].start()]
    by_language = {"zh-CN": release_highlights(prefix) if headings[0][1].lower() == "english" else [], "en": []}
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        by_language["en" if heading[1].lower() == "english" else "zh-CN"] = release_highlights(text[heading.end():end])
    return by_language


def latest_release():
    try:
        response = open_github(LATEST_API, "application/vnd.github+json")
    except HTTPError as exc:
        if exc.code not in (403, 429):
            raise
        exc.close()
        response = open_github(LATEST_METADATA, "application/json")
    with response:
        raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError(localize("GitHub 版本信息过大"))
    release = json.loads(raw)
    if not isinstance(release, dict) or release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError(localize("GitHub 暂无可用的正式版"))
    tag = release.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v") or not version_number(tag[1:]):
        raise ValueError(localize("GitHub 正式版的版本号无效"))
    asset_name = f"{NAME}-{tag}.zip"
    url = f"https://github.com/{REPO}/releases/download/{tag}/{asset_name}"
    for asset in release.get("assets") or []:
        if not isinstance(asset, dict) or asset.get("name") != asset_name or asset.get("state") != "uploaded":
            continue
        size = asset.get("size")
        digest = asset.get("digest") or ""
        if (asset.get("browser_download_url") == url and type(size) is int and 0 < size <= MAX_ZIP
                and isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
            summaries = localized_highlights(release.get("body"))
            return {"version": tag[1:], "url": url, "size": size, "digest": digest[7:],
                    "highlights": summaries["zh-CN"], "localized_highlights": summaries}
    raise ValueError(localize("GitHub 正式版安装包尚未就绪，请稍后再试"))


def fetch_package(release, destination):
    digest = hashlib.sha256()
    actual = 0
    with open_github(release["url"], "application/octet-stream") as response, destination.open("xb") as target:
        while chunk := response.read(128 * 1024):
            actual += len(chunk)
            if actual > release["size"]:
                raise ValueError(localize("安装包大小与正式发布记录不一致"))
            digest.update(chunk)
            target.write(chunk)
    if actual != release["size"] or digest.hexdigest() != release["digest"]:
        raise ValueError(localize("安装包校验失败，已停止更新"))


def extract_package(archive, dest, version):
    # Only unpack an installer and its plugin into this new temporary directory.
    # Other release assets (e.g. screenshots) are not needed to install the update.
    with zipfile.ZipFile(archive) as bundle:
        infos = bundle.infolist()
        if len(infos) > 2048 or sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise ValueError(localize("安装包超出大小限制"))
        prefix = f"{NAME}-v{version}/" if f"{NAME}-v{version}/install.py" in bundle.namelist() else ""
        seen = set()
        for info in infos:
            if info.is_dir() or not info.filename.startswith(prefix):
                continue
            rel = info.filename[len(prefix):]
            if rel not in {"install.py", "requirements.txt"} and not rel.startswith("plugin/"):
                continue
            parts = rel.split("/")
            if (any(not part or part in {".", ".."} or part.endswith((".", " "))
                    or re.fullmatch(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])(?:\..*)?", part, re.I)
                    or re.search(r'[\\:<>"|?*\x00-\x1f]', part) for part in parts)
                    or stat.S_IFMT(info.external_attr >> 16) not in {0, stat.S_IFREG}
                    or rel.casefold() in seen):
                raise ValueError(localize("安装包包含无效路径"))
            seen.add(rel.casefold())
            path = dest.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst)
    if not (dest / "install.py").is_file() or installed_version(dest / "plugin") != version:
        raise ValueError(localize("安装包中的插件名称或版本不匹配"))


def running_dispatches(db, log, *, include_legacy=True):
    # An upgrade preflight lets the incoming installer request an acknowledged
    # stop. The final writer gate still blocks all active legacy checks.
    if include_legacy and db is not None and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitor_watch'").fetchone():
        if db.execute("""SELECT 1 FROM monitor_watch WHERE state IN ('active','changing','pending')
                         AND expires>? LIMIT 1""",(time.time_ns()//1_000_000,)).fetchone():
            return True
    if db is not None and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone():
        # A manual compaction owns its CLI after the dispatch has finished.
        if db.execute("PRAGMA user_version").fetchone()[0] >= 16 and codex_context.active_compaction(
                db, time.time_ns() // 1_000_000):
            return True
        for updated, raw in db.execute("SELECT updated,trace FROM jobs WHERE status='running'"):
            trace = json.loads(raw)
            if not isinstance(trace, dict) or not isinstance(updated, (int, float)):
                raise ValueError("Invalid running Monitor task")
            if trace.get("batch_launch") in ("queued", "starting"):
                return True
            if trace.get("dsh_host") and trace.get("sending_prompt"):
                # The client can die before the bridge settles its subagents.
                # Only the reaper can release a bridged writer after verification.
                return True
            pid = trace.get("worker") or trace.get("launch_pid")
            if pid is not None and (type(pid) is not int or not 0 < pid <= 0x7fffffff):
                raise ValueError("Invalid Monitor worker ID")
            if (pid and dispatch_log.worker_alive(pid)) or time.time_ns() // 1_000_000 - updated < 15000:
                return True
    # The display cache treats a temporarily unreadable log as empty. An
    # installer must not make that assumption while excluding new launches.
    return any(dispatch_log.active(log, row) is True for row in dispatch_log.read(log)
               if isinstance(row, dict) and row.get("status") == "running")


def active_jobs(*,include_legacy=True):
    import routing
    routing.reap_interrupted()
    with routing.connection() as db:
        return running_dispatches(db, dispatch_log.log_path(),include_legacy=include_legacy)


class TasksRunning(RuntimeError):
    pass


def _busy(message):
    try:
        return TasksRunning(localize(message))
    except (OSError, ValueError, KeyError, AttributeError):
        return TasksRunning(message)


@contextmanager
def idle_dispatches(home, *, timeout=12, include_legacy=True):
    # Both gates already exist in older launchers. A routed worker must commit its
    # row, and a standalone launcher must publish its lease, before executing a CLI.
    home.mkdir(parents=True, exist_ok=True)
    log = home / "codex-worker-dispatches.json"
    with closing(sqlite3.connect(home / "antigravity-monitor.sqlite", timeout=timeout)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower():
                raise _busy("有任务正在启动，请在任务结束后重试更新。") from exc
            raise
        with dispatch_log.locked(log.with_suffix(".json.os-lock"), timeout=min(10, timeout)):
            if running_dispatches(db, log,include_legacy=include_legacy):
                raise _busy("有任务正在运行，请在任务结束后重试更新。")
            yield


class DirectoryChanges:
    """Nonblocking Windows subtree notification. No worker thread or event queue."""
    def __init__(self):
        self.handle = None
        self.identity = None

    def close(self):
        if self.handle:
            self.kernel.FindCloseChangeNotification(self.handle)
            self.handle = None

    def __del__(self):
        self.close()

    def quiet(self, root):
        if os.name != "nt":
            return False
        import ctypes
        from ctypes import wintypes as wt
        try:
            st = root.stat()
            identity = (root, st.st_dev, st.st_ino)
            if self.handle and self.identity == identity:
                result = self.kernel.WaitForSingleObject(self.handle, 0)
                if result == 258:  # WAIT_TIMEOUT
                    return True
                if result == 0 and self.kernel.FindNextChangeNotification(self.handle):
                    return False
            self.close()
            kernel = ctypes.WinDLL("kernel32")
            kernel.FindFirstChangeNotificationW.restype = wt.HANDLE
            # Names, directory replacement, attributes, size, writes and security.
            handle = kernel.FindFirstChangeNotificationW(str(root), True, 0x11f)
            if handle and handle != wt.HANDLE(-1).value:
                self.kernel, self.handle, self.identity = kernel, wt.HANDLE(handle), identity
        except (OSError, AttributeError):
            self.close()
        return False


class RuntimeProbe:
    """Bounded fast path for periodic checks only. A missing watch fails open to a full read."""
    def __init__(self):
        self.watch = DirectoryChanges()
        self.parts = {}
        self.checked = float("-inf")
        self.build = ""

    def read(self, root, now):
        audit = now - self.checked >= 60 or now < self.checked
        if os.name == "nt":
            # Arm before reading. A concurrent edit will invalidate the next sample.
            if self.watch.quiet(root) and self.build and not audit:
                return self.build
            self.build = runtime_build(root)
            self.checked = now
        else:
            # POSIX ctime changes even if an editor restores mtime and size.
            if audit:
                self.parts.clear()
                self.checked = now
            self.build = runtime_build(root, cache=self.parts)
        return self.build


class MonitorUpdates:
    def __init__(self, root):
        self.root = root
        self.loaded_version = installed_version(root)
        self.loaded_build = runtime_build(root) if self.loaded_version else ""
        self._polled_at = float("-inf")
        self._runtime = None
        self._probe = RuntimeProbe()
        self._runtime_lock = threading.Lock()
        self.check_lock = threading.Lock()
        self.apply_lock = threading.Lock()
        self.checked_at = float("-inf")
        self.latest = None
        self.check_error = ""

    def runtime_state(self, *, poll=False):
        # Explicit update and dispatch checks always read fresh bytes.
        with self._runtime_lock:
            return self._runtime_state(poll)

    def _runtime_state(self, poll):
        now = time.monotonic()
        installed = installed_version(self.root)
        # Coalesce only the expensive tree digest. Even a quiet panel must
        # report a lost manifest on its next poll.
        recovery = os.environ.get("ANTIGRAVITY_MONITOR_RECOVERY_VIEW", "")
        affected = ""
        if recovery or _updating(self.root):
            recovery = recovery or "recovering"
            live = Path(os.environ.get("ANTIGRAVITY_MONITOR_RECOVERY_ROOT") or self.root)
            try:
                affected = (live / "_monitor_boot/conflict").read_text(encoding="utf-8")[:256]
                recovery = "conflict"
            except OSError:
                pass
        if (poll and installed and not recovery and now - self._polled_at < 3 and self._runtime is not None
                and "tool_loading" in self._runtime
                and self._runtime["installed_version"] == installed):
            return self._runtime
        if poll:
            build = self._probe.read(self.root, now) if installed else ""
        else:
            self._probe.build = ""
            self._probe.parts.clear()
            build = runtime_build(self.root) if installed else ""
        if installed and installed_version(self.root) != installed:
            installed = build = ""  # The manifest changed while we were reading.
        # A missing or malformed manifest must not look like an unchanged
        # installation, including on cold start. Keep the loaded identity
        # immutable so a repair cannot bless a different build in this process.
        error = recovery or ("manifest" if not installed else "files" if not build else "")
        changed = bool(error or installed != self.loaded_version or build != self.loaded_build)
        result = dict(installed_version=installed, loaded_version=self.loaded_version,
                      installed_build=build, loaded_build=self.loaded_build, reload_required=changed)
        if poll and not error and version_number(installed) >= (2, 8, 15) and not (__package__ or "").endswith("_monitor_boot"):
            # The embedded panel and the independent dashboard share this local heartbeat.
            if __package__:
                from .tool_loading import local_status
            else:
                from tool_loading import local_status
            result["tool_loading"] = local_status(self.root)
        if error:
            result["runtime_error"] = error
            if affected:
                result["runtime_file"] = affected
        self._runtime = result
        self._polled_at = now if not error else float("-inf")
        return result

    def local_state(self):
        return {**self.runtime_state(), "upgrade_notice": read_notice(self.root)}

    def check(self, manual=False):
        state = self.local_state()
        if state.get("runtime_error"):
            return state
        with self.check_lock:
            # Several panels can open at once. Coalesce that burst without putting GitHub on the live poll.
            if (manual and self.check_error) or time.monotonic() - self.checked_at >= 60:
                try:
                    self.latest = latest_release()
                    self.check_error = ""
                except (ValueError, OSError, http.client.HTTPException) as exc:
                    self.check_error = str(exc)
                self.checked_at = time.monotonic()
            version = self.latest["version"] if self.latest else ""
            if self.check_error:
                state["check_error"] = localize("暂时无法检查 GitHub 版本")
            elif version:
                state["latest_release_version"] = version
            if version_number(state["installed_version"]) and version_number(version) > version_number(state["installed_version"]):
                state.update(available_version=version, release_highlights=self.latest.get("highlights", []),
                             localized_highlights=self.latest.get("localized_highlights"),
                             major_update=major_notice(state["installed_version"], version))
        return state

    def acknowledge(self, from_version, to_version):
        with install_lock(self.root):
            notice = read_notice(self.root)
            if notice and (notice["from_version"], notice["to_version"]) == (from_version, to_version):
                (self.root / NOTICE_FILE).unlink(missing_ok=True)
        return self.local_state()

    def install(self, version):
        if not version_number(version):
            raise ValueError(localize("无效的更新版本"))
        if not self.apply_lock.acquire(blocking=False):
            raise ValueError(localize("另一个面板正在更新，请稍后刷新"))
        try:
            self._finish_interrupted()
            current = installed_version(self.root)
            if not version_number(current) or not (self.root / "mcp_config.json").is_file():
                raise ValueError(localize("请从已安装的 Monitor 面板更新"))
            if current == version:
                return self.local_state()
            if version_number(version) <= version_number(current) or self.runtime_state()["reload_required"]:
                raise ValueError(localize("本机版本已变化，请重新加载 Monitor MCP"))
            if active_jobs(include_legacy=False):
                return {**self.local_state(), "waiting_for_tasks": True}
            release = latest_release()
            if release["version"] != version:
                # The user approved exactly the version shown on the button.
                with self.check_lock:
                    self.latest, self.check_error, self.checked_at = release, "", time.monotonic()
                raise ValueError(localize("GitHub 正式版已变化，请重新检查后选择新版"))
            with tempfile.TemporaryDirectory(prefix="ag-monitor-update-") as tmp:
                work = Path(tmp)
                fetch_package(release, work / "release.zip")
                package = work / "source"
                package.mkdir()
                extract_package(work / "release.zip", package, version)
                if active_jobs(include_legacy=False):
                    return {**self.local_state(), "waiting_for_tasks": True}
                if self.runtime_state()["reload_required"]:
                    return self.local_state()
                cmd = [sys.executable, "-B", str(package / "install.py"), "install", "--force",
                       "--target-dir", str(self.root), "--update-from", current, "--json", "--lang", active_language()]
                try:
                    result = subprocess.run(cmd, cwd=package, stdin=subprocess.DEVNULL, capture_output=True,
                                            encoding="utf-8", errors="replace", timeout=150, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                except subprocess.TimeoutExpired:
                    self._finish_interrupted()
                    if installed_version(self.root) == version:
                        return self.local_state()
                    raise
                if result.returncode:
                    self._finish_interrupted()
                    # A second host can finish the same update while this one downloads.
                    with install_lock(self.root):
                        if installed_version(self.root) == version:
                            return self.local_state()
                    lines = result.stderr.strip().splitlines()
                    reason = localize("安装器未能完成更新")
                    if lines:
                        try:
                            failure = json.loads(lines[-1])
                            if failure.get("waiting_for_tasks"):
                                return {**self.local_state(), "waiting_for_tasks": True}
                            reason = failure.get("error") or reason
                        except (ValueError, AttributeError):
                            pass
                    raise ValueError(str(reason)[:400])
            if installed_version(self.root) != version:
                raise ValueError(localize("更新后的版本验收失败"))
            return self.local_state()
        except TasksRunning:
            return {**self.local_state(), "waiting_for_tasks": True}
        finally:
            self.apply_lock.release()

    def _finish_interrupted(self):
        # If only the installer died the original MCP may still be serving.
        # Reuse the approved local update, never redownload or select a newer one.
        if (self.root != (Path.home() / ".gemini/config/plugins" / NAME).resolve()
                or os.environ.get("ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY") == "1"):
            return
        try:
            if __package__:
                from . import install_recovery
            else:
                import install_recovery
        except ImportError:
            # A first upgrade from a legacy build may have been interrupted
            # before installing the helper. Allow a fresh, verified retry.
            return
        if install_recovery.pending(self.root):
            with install_lock(self.root):
                install_recovery.resume_locked(self.root)


monitor = MonitorUpdates(Path(__file__).resolve().parent)


def update_result(action, *args):
    try:
        return action(*args)
    except subprocess.TimeoutExpired:
        return {"error": localize("安装器响应超时，请核对本机版本后重试")}
    except (ValueError, OSError, RuntimeError, sqlite3.Error, http.client.HTTPException, zipfile.BadZipFile) as exc:
        return {"error": str(exc)[:400]}
