"""Version checks for the CLI used by Monitor. Automatic installs are limited to the official standalone CLI."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from urllib import request

if __package__:
    from . import executables, updates
    from .codex_paths import codex_home, codex_environment
    from .monitor_language import localize
else:
    import executables, updates
    from codex_paths import codex_home, codex_environment
    from monitor_language import localize


# ChatGPT sign-in: https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex
ASTRA_MINIMUM = "0.177.1"
GITHUB = "https://api.github.com/repos/openai/codex/releases/latest"
NPM = "https://registry.npmjs.org/@openai%2fcodex/latest"
_lock = threading.Lock()
_checked = float("-inf")
_latest = ""


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _fetch_latest():
    opener = request.build_opener(_NoRedirect())
    for url in (GITHUB, NPM):
        try:
            req = request.Request(url, headers={"User-Agent": updates.NAME, "Accept": "application/json"})
            with opener.open(req, timeout=4) as response:
                info = json.loads(response.read(512 * 1024))
            if not isinstance(info, dict):
                continue
            if url == GITHUB:
                tag = info.get("tag_name")
                if info.get("draft") or info.get("prerelease") or not isinstance(tag, str) or not tag.startswith("rust-v"):
                    continue
                version = tag[6:]
            elif info.get("name") == "@openai/codex":
                version = info.get("version")
            else:
                continue
            if updates.version_number(version):
                return version
        except (OSError, ValueError, http.client.HTTPException):
            continue
    return ""


def latest_version(manual=False):
    global _checked, _latest
    with _lock:
        if manual or time.monotonic() - _checked >= (6 * 3600 if _latest else 60):
            _latest = _fetch_latest()
            _checked = time.monotonic()
        return _latest


def _standalone(active):
    """Never run update on a PATH shim, user override or Desktop's private executable."""
    if not active or os.environ.get("ANTIGRAVITY_MONITOR_CODEX_PATH"):
        return None
    home = codex_home()
    root = home / "packages/standalone/current"
    entry = "bin/codex.exe" if sys.platform == "win32" else "bin/codex"
    binary = root / entry
    try:
        manifest = json.loads((root / "codex-package.json").read_bytes())
        if (not isinstance(manifest, dict) or manifest.get("layoutVersion") != 1
                or manifest.get("variant") != "codex" or manifest.get("entrypoint") != entry
                or not updates.version_number(manifest.get("version")) or not binary.is_file()
                or not os.access(binary, os.X_OK)):
            return None
        if binary.samefile(active):
            return binary
        if _desktop(active):
            return binary
    except (ValueError, OSError):
        pass
    return None


_desktop = executables.desktop_codex


def _same(left, right):
    try:
        return bool(left and right and Path(left).samefile(right))
    except OSError:
        return False


def _update_directory(binary):
    """Only refresh an existing launcher. The installer can otherwise add itself to PATH."""
    if sys.platform == "win32":
        import winreg
        local = executables.absolute(os.environ.get("LOCALAPPDATA"))
        if not local:
            return None
        folder = local / "Programs/OpenAI/Codex/bin"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                raw, kind = winreg.QueryValueEx(key, "Path")
            if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                return None
            value = os.path.expandvars(raw) if kind == winreg.REG_EXPAND_SZ else raw
            if not any(part.rstrip("\\").casefold() == str(folder).casefold() for part in value.split(";")):
                return None
        except OSError:
            return None
    else:
        folder = Path.home() / ".local/bin"
    return folder if _same(folder / binary.name, binary) else None


def _installer_home(home, version):
    # Windows PowerShell's Test-Path can reject a valid staged executable at
    # MAX_PATH. Use the existing short spelling in the installer process only.
    if sys.platform != "win32":
        return home
    staged = (Path(home) / "packages/standalone/releases" / f".staging.{version}-x86_64-pc-windows-msvc.4294967295"
              / "codex-resources/codex-windows-sandbox-setup.exe")
    if len(str(staged).encode("utf-16-le")) < 520:
        return home
    import ctypes
    try:
        short = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(home), short, len(short))
        if 0 < length < len(short) and len(short.value) < len(str(home)) and _same(short.value, home):
            return short.value
    except (ValueError, OSError):
        pass
    return home


def _run_update(binary, folder, version):
    # Give the child the same launcher that we verified. In particular, the
    # official installer must not detect npm or Desktop as a competing command.
    env = codex_environment()
    for key in tuple(env):
        if key.startswith(("CODEX_MANAGED_BY_", "CODEX_INSTALL_")) or key == "CODEX_UPDATE_FROM_RELEASE":
            env.pop(key)
    env.update(CODEX_HOME=_installer_home(env["CODEX_HOME"], version),
               CODEX_NON_INTERACTIVE="1", CODEX_RELEASE=version, CODEX_INSTALL_DIR=str(folder),
               PATH=str(folder) + os.pathsep + env.get("PATH", os.defpath))
    command = [str(binary), "update"]
    if os.name == "nt":
        command = [sys._base_executable, "-I", str(Path(__file__).with_name("windows_job.py")), *command]
    with subprocess.Popen(command, cwd=codex_home(), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=os.name != "nt",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
        try:
            return child.wait(timeout=140)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                child.kill()  # windows_job owns the installer and its children.
            else:
                os.killpg(child.pid, signal.SIGKILL)
            raise


def _promoted_path(value, terminal, binary):
    """Move only an existing standalone entry ahead of a managed Desktop entry."""
    parts = value.split(";")
    dirs = [executables.absolute(p) for p in parts]
    local = executables.absolute(os.environ.get("LOCALAPPDATA"))
    if not local or not _desktop(terminal) or Path(terminal).parent not in dirs:
        return None
    before = dirs.index(Path(terminal).parent)
    for i, folder in enumerate(dirs):
        if (i > before and folder in (binary.parent, local / "Programs/OpenAI/Codex/bin")
                and _same(folder / "codex.exe", binary)):
            parts.insert(before, parts.pop(i))
            return ";".join(parts)
    return None


def _can_sync_path(binary, terminal):
    """Offer sync only where reordering the two user entries can actually win."""
    if not _desktop(terminal) or executables.terminal_codex(system_only=True):
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            original, kind = winreg.QueryValueEx(key, "Path")
            return kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) and bool(_promoted_path(original, terminal, binary))
    except OSError:
        return False


def _sync_path(binary, terminal):
    """After explicit consent, reorder managed entries in the user's PATH only."""
    import winreg
    import ctypes

    if not _desktop(terminal) or executables.terminal_codex() != terminal:
        return False
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        original, kind = winreg.QueryValueEx(key, "Path")
        if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
            return False
        updated = _promoted_path(original, terminal, binary)
        if updated and winreg.QueryValueEx(key, "Path") == (original, kind):
            winreg.SetValueEx(key, "Path", 0, kind, updated)
            # A machine-level PATH entry can still win. Avoid leaving a user
            # preference change behind if it did not select the desired CLI.
            if not _same(executables.terminal_codex(), binary):
                if winreg.QueryValueEx(key, "Path") == (updated, kind):
                    winreg.SetValueEx(key, "Path", 0, kind, original)
                return False
            # Notify Explorer so terminals started there inherit the new order.
            ctypes.windll.user32.SendMessageTimeoutW(0xffff, 0x1a, 0, "Environment", 2, 1000, None)
            return True
    return False


def _preference():
    return codex_home() / "antigravity-monitor-auto-update-cli"


def _enabled():
    try:
        return _preference().read_bytes() == b"enabled\n"
    except OSError:
        return False


def _npm_installation(active):
    """Only a global npm package behind this exact launcher. Never run a project shim."""
    if not active or os.environ.get("ANTIGRAVITY_MONITOR_CODEX_PATH"):
        return None
    shim = Path(active)
    if not shim.is_absolute() or not shim.is_file():
        return None
    windows = sys.platform == "win32"
    prefix = shim.parent if windows else shim.parent.parent
    if "node_modules" in prefix.parts or ".pnpm" in prefix.parts:
        return None
    package = (prefix if windows else prefix / "lib") / "node_modules/@openai/codex"
    entry = package / "bin/codex.js"
    try:
        if package.resolve() != package or not entry.is_file():
            return None
        manifest = json.loads((package / "package.json").read_bytes())
        if not isinstance(manifest, dict) or manifest.get("name") != "@openai/codex":
            return None
        if windows:
            if shim.name.lower() != "codex.cmd" or shim.stat().st_size > 16384:
                return None
            if not re.search(rb'%dp0%\\?node_modules\\@openai\\codex\\bin\\codex\.js"', shim.read_bytes(), re.I):
                return None
            node = next((Path(p) / "node.exe" for p in os.get_exec_path()
                         if Path(p).is_absolute() and (Path(p) / "node.exe").is_file()), None)
            if not node:
                return None
            cli = node.parent / "node_modules/npm/bin/npm-cli.js"
            if not cli.is_file():
                return None
            return prefix, [str(node), str(cli)]
        if shim.name != "codex" or shim.parent.name != "bin" or not _same(shim, entry):
            return None
        npm = shutil.which("npm", path=os.pathsep.join(p for p in os.get_exec_path() if Path(p).is_absolute()))
        if npm:
            return prefix, [npm]
    except (OSError, ValueError, RuntimeError):
        return None


def _install_npm(latest):
    executables.refresh()
    before = status(latest)
    active = executables.executable("codex")
    install = _npm_installation(active)
    if not install or not before["npm_update"] or not re.fullmatch(r"\d+\.\d+\.\d+", latest):
        raise ValueError(localize("请通过原安装方式更新 Codex CLI。"))
    prefix, command = install
    try:
        result = subprocess.run([*command, "install", "--global", "--prefix", str(prefix),
                                 "--no-audit", "--no-fund", "@openai/codex@" + latest],
                                cwd=prefix, stdin=subprocess.DEVNULL, capture_output=True, timeout=150,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        success = result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        success = False
    executables.refresh()
    after = status(latest)
    success = success and after["current"] == latest and _same(active, executables.executable("codex"))
    return {**after, "failed": not success}


def status(latest):
    probe = executables.probe("codex")
    current = executables.codex_version(probe)
    number = updates.version_number(current)
    target = _standalone(probe.get("path")) if number else None
    default = executables.terminal_codex()
    terminal = current if _same(default, probe.get("path")) else executables.codex_version(
        executables._probe_path("codex", default))
    installed = updates.version_number(terminal)
    newest = updates.version_number(latest)
    monitor_old = bool(number and number < newest)
    terminal_old = bool(installed and installed < newest)
    # These are independent decisions. Updating the standalone binary never
    # implies permission to change the user's terminal or its PATH.
    separate = bool(target and not _same(target, probe["path"]))
    standalone = ""
    if target:
        if not separate:
            standalone = current
        elif _same(default, target):
            standalone = terminal
        else:
            standalone = executables.codex_version(executables._probe_path("codex", str(target)))
    standalone_number = updates.version_number(standalone)
    supported = bool(standalone_number and _update_directory(target))
    npm_update = bool(monitor_old and not target and _npm_installation(probe.get("path")))
    upgrade = bool(supported and standalone_number < newest)
    path_change = bool(standalone_number and (upgrade or standalone_number >= newest)
                       and terminal_old and _can_sync_path(target, default))
    return {"current": current, "latest": latest, "minimum": ASTRA_MINIMUM,
            "terminal": terminal, "terminal_path": default or "", "terminal_update": terminal_old,
            "below_minimum": bool(number and number < updates.version_number(ASTRA_MINIMUM)),
            "has_update": monitor_old or terminal_old or upgrade, "monitor_update": monitor_old,
            "standalone": standalone, "standalone_update": upgrade, "can_install": upgrade or path_change or npm_update,
            "npm_update": npm_update,
            "path_change": path_change, "supported": supported, "auto_enabled": _enabled(),
            "separate": separate}


def check(manual=False, target="both"):
    """Manual checks only contact the requested source. Startup can check both."""
    if target == "monitor":
        return updates.monitor.check(manual)
    if target == "cli":
        return {**updates.monitor.local_state(), "cli": status(latest_version(manual))}
    if target != "both":
        raise ValueError(localize("无效的更新目标"))
    # Preserve the combined startup request for older panels.
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(latest_version, manual)
        state = updates.monitor.check(manual)
        state["cli"] = status(pending.result())
        return state


def _install(latest, allow_path):
    executables.refresh()
    before = status(latest)
    if not before["standalone_update"] and not (allow_path and before["path_change"]):
        return before
    binary = _standalone(executables.executable("codex"))
    if not binary:
        raise ValueError(localize("请通过原安装方式更新 Codex CLI。"))
    try:
        if before["standalone_update"]:
            folder = _update_directory(binary)
            if not folder or _run_update(binary, folder, latest):
                executables.refresh()
                return {**status(latest), "failed": True}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        executables.refresh()
        return {**status(latest), "failed": True}
    executables.refresh()
    after = status(latest)
    if (not after["current"] or after["monitor_update"]
            or updates.version_number(after["standalone"]) < updates.version_number(latest)):
        return {**after, "failed": True}
    if allow_path and before["path_change"] and after["terminal_update"]:
        try:
            if (not after["path_change"] or before["terminal_path"] != after["terminal_path"]
                    or not _sync_path(binary, before["terminal_path"])):
                return {**status(latest), "failed": True, "sync_failed": True}
        except (OSError, ValueError):
            return {**status(latest), "failed": True, "sync_failed": True}
        after = status(latest)
        if after["terminal_update"] or not after["terminal"]:
            return {**after, "failed": True, "sync_failed": True}
    return after


def manage(action, version=""):
    monitor = updates.monitor
    if os.environ.get("ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY") == "1" or not (monitor.root / "mcp_config.json").is_file():
        raise ValueError(localize("请从已安装的 Monitor 面板更新"))
    if action not in ("enable", "disable", "install", "sync", "auto", "npm"):
        raise ValueError(localize("无效的更新版本"))
    latest = latest_version()
    with updates.install_lock(monitor.root):
        state = monitor.local_state()
        if state["reload_required"]:
            raise ValueError(localize("本机版本已变化，请重新加载 Monitor MCP"))
        if action == "disable":
            _preference().unlink(missing_ok=True)
        else:
            if action == "auto" and not _enabled():
                return {**state, "cli": status(latest)}
            current = status(latest)
            if action == "npm":
                if not current["npm_update"]:
                    raise ValueError(localize("请通过原安装方式更新 Codex CLI。"))
            elif not current["supported"] and not (action == "sync" and current["path_change"]):
                raise ValueError(localize("请通过原安装方式更新 Codex CLI。"))
            if action == "enable":
                _preference().parent.mkdir(parents=True, exist_ok=True)
                _preference().write_bytes(b"enabled\n")
            elif not latest or latest != version:
                raise ValueError(localize("GitHub 正式版已变化，请重新检查后选择新版"))
            else:
                try:
                    with updates.idle_dispatches(codex_home()):
                        return {**state, "cli": _install_npm(latest) if action == "npm" else _install(latest, action == "sync")}
                except updates.TasksRunning:
                    state["waiting_for_tasks"] = True
        return {**state, "cli": status(latest)}
