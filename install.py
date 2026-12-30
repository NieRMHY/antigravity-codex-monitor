import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import queue
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

if __name__ == "__main__":
    import runpy
    runpy.run_path(str(Path(__file__).resolve().parent / "plugin" / "monitor_source.py"))["use_source"]()

from plugin.monitor_language import active_language, localize, use_language
from plugin import dsh_groups, install_recovery, updates, tool_loading
from plugin.dispatch_log import retry_sharing, worker_alive
from plugin.codex_paths import codex_home, dsh_home, monitor_env, monitor_connection

ROOT = Path(__file__).resolve().parent
DEFAULT_TARGET = Path.home() / '.gemini/config/plugins/antigravity-codex-monitor'
APP_URI = 'ui://antigravity-codex-monitor/app.html'
PLUGIN_NAME = 'antigravity-codex-monitor'

from plugin.mcp_input import MODEL_TOOLS


def configure_direct_tools(monitor, previous="", *, keep=False):
    return tool_loading.defaults(monitor, previous, keep=keep)


def run_checked(args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8',
                          errors='replace', env={**os.environ, 'PYTHONIOENCODING': 'utf-8'}, timeout=12, check=False)


def python_candidates():
    candidates = [[sys.executable]]
    for name in ('python3', 'python'):
        found = shutil.which(name)
        if found:
            candidates.append([found])
    if os.name == 'nt' and shutil.which('py'):
        candidates.append([shutil.which('py'), '-3'])
    for p in (Path.home()/'.local/bin/python3', Path.home()/'.venv/bin/python', Path.home()/'.venv/Scripts/python.exe'):
        if p.is_file():
            candidates.append([str(p)])
    return candidates


def discover_python(explicit=None):
    probe = '''
import importlib.metadata
import sys

from mcp.types import CallToolResult, TextContent

try:
    from mcp.server import MCPServer
except ImportError:
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        from mcp.server.fastmcp import FastMCP as MCPServer

print(sys.executable)
print(importlib.metadata.version("mcp"))
'''
    for cmd in ([[explicit]] if explicit is not None else python_candidates()):
        try:
            p = run_checked(cmd + ['-c', probe])
            lines = p.stdout.strip().splitlines()
            if p.returncode == 0 and len(lines) >= 2 and Path(lines[-2]).is_file():
                return {'path': os.path.abspath(lines[-2]), 'mcp_version': lines[-1]}
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def executor_report(target, entry, script, python):
    env = monitor_env(entry, target)
    env.update(CODEX_HOME=str(codex_home(env, cwd=target)), DSH_HOME=str(dsh_home(env, cwd=target)))
    env["ANTIGRAVITY_MONITOR_PROBE_LANG"] = active_language()
    result = subprocess.run([python, str(script.resolve())], cwd=target if target.is_dir() else ROOT, env=env, capture_output=True,
                            stdin=subprocess.DEVNULL, timeout=25, check=True)
    return json.loads(result.stdout)


def doctor(args):
    target = args.target_dir.expanduser().resolve()
    try:
        _, entry = tool_loading.connection(read_install_config(target))
    except (ValueError, OSError, RuntimeError):
        # A damaged registration is a diagnostic result. Probe local defaults
        # without executing a command from the rejected configuration.
        entry = {}
    loading = tool_loading.local_status(target)
    if getattr(args, 'host', False):
        from plugin.tool_diagnostics import check_host
        workspace = getattr(args, 'workspace', None)
        loading["host"] = check_host(target, loading, workspace.expanduser() if workspace else None)
    python = discover_python(args.python or entry.get('command'))
    if not python and not args.python and entry.get('command'):
        python = discover_python()
    report = executor_report(target, entry, ROOT / 'plugin/executables.py', sys.executable)
    conflict = (Path.home()/'.gemini/config/skills/codex-worker').exists()
    previous = updates.installed_version(target)
    package = updates.installed_version(ROOT / 'plugin')
    return {'installed_version': previous, 'package_version': package, 'tool_loading': loading,
            'major_upgrade': updates.major_notice(previous, package), 'python':python, 'codex':report['codex']['path'], 'codex_version':report['codex'].get('version'), 'dsh':report['dsh']['path'], 'executors':report, 'installed':(target/'plugin.json').is_file(), 'source_ui_exists':(ROOT/'plugin/ui/app.html').is_file(), 'installed_ui_exists':(target/'ui/app.html').is_file(),
            'standalone_skill_conflict':conflict, 'warning':localize('将保留独立的 codex-worker 技能。Monitor 使用内置的 monitor-dispatch 技能。') if conflict else None}


def check_target(target):
    target = target.expanduser().resolve()
    data_homes = (codex_home(), dsh_home(), (Path.home()/'.codex').resolve(), (Path.home()/'.dsh').resolve())
    if (
        target == target.parent or target == Path.home().resolve()
        or target == ROOT or target in ROOT.parents or ROOT in target.parents
        or any(target == home or home in target.parents for home in data_homes)
    ):
        raise ValueError(localize('目标目录不适合安装插件'))
    return target


RETAINED_MANIFEST = '.monitor-retained.json'


def retained_install(target):
    return not (target / 'plugin.json').exists() and (target / RETAINED_MANIFEST).is_file()


def require_owned_plugin(target):
    manifest = target / (RETAINED_MANIFEST if retained_install(target) else 'plugin.json')
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding='utf-8-sig'))
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get('name') == PLUGIN_NAME:
            return
    raise ValueError(localize('目标目录缺少 {0} 插件清单，无法修改', PLUGIN_NAME))


def configured_homes(target, config):
    entry = config.get('mcpServers', {}).get(monitor_connection(config), {})
    service_env = monitor_env(entry, target)
    homes = {(Path.home() / name).resolve() for name in ('.codex', '.dsh')}
    for env in (service_env, os.environ):
        for data_home in (codex_home, dsh_home):
            path = data_home(env, cwd=target, resolve=False)
            homes.update((path, path.resolve()))
    if any(target.is_relative_to(home) for home in homes):
        raise ValueError(localize("插件目录与执行器数据目录重叠，请将插件安装在独立目录。"))
    return codex_home(service_env, cwd=target), {home for home in homes if home.is_relative_to(target)}


def read_install_config(target):
    raw = tool_loading.read(target)
    return tool_loading.parse(raw) if raw is not None else {}


def tools(args):
    """Preview a single loading change, or apply it under the install and worker gates."""
    target = check_target(args.target_dir)
    require_owned_plugin(target)
    if retained_install(target) or (target / "plugin.json").is_symlink():
        raise ValueError("Monitor is not installed")
    raw = tool_loading.read(target)
    if raw is None:
        raise ValueError("Monitor configuration missing")
    config = tool_loading.parse(raw)
    name, entry = tool_loading.connection(config, installed=True)
    journal = tool_loading.read(target, tool_loading.RECORD)
    rows = tool_loading.history(journal, entry)
    after, stack, report = tool_loading.preview(entry, rows, mode=args.mode, enable=args.enable,
                                                disable=args.disable, undo=args.undo)
    report.update(server=target.name+'_'+name, undo_available=bool(rows),
                  pending_update=install_recovery.pending(target))
    if not args.apply or (not report['changed'] and not args.undo):
        return report
    home, _ = configured_homes(target, config)
    config["mcpServers"][name] = after
    encoded = (json.dumps(config, indent=2)+'\n').encode()
    with updates.install_lock(target):
        require_owned_plugin(target)
        if retained_install(target) or install_recovery.pending(target):
            raise ValueError("Finish Monitor installation before changing tool settings")
        with updates.idle_dispatches(home):
            if (tool_loading.read(target) != raw or
                    tool_loading.read(target, tool_loading.RECORD) != journal):
                raise ValueError("Monitor settings changed. Preview again.")
            record = target / tool_loading.RECORD
            path = target / tool_loading.CONFIG
            if not report['changed']:
                install_recovery._write(record, tool_loading.record(stack), expected=journal)
                report.update(applied=True, undo_available=bool(stack))
                return report
            prepared = tool_loading.record(rows if args.undo else stack, pending="undo" if args.undo else "change")
            install_recovery._write(record, prepared, expected=journal)
            try:
                install_recovery._write(path, encoded, expected=raw)
            except BaseException:
                if tool_loading.read(target) != encoded:
                    install_recovery._write(record, journal, expected=prepared)
                raise
            if tool_loading.read(target) != encoded:
                raise ValueError("Monitor configuration changed after saving. Check tool settings.")
            install_recovery._write(record, tool_loading.record(stack), expected=prepared)
    report.update(applied=True, undo_available=bool(stack), reload_required=True,
                  next_step=localize("请手动刷新 Monitor 或重载插件，再检查宿主工具状态。"))
    return report


PACKAGE_FILES = '.monitor-package-files.json'
PROFILE_FILE = ".monitor-managed-desktop.json"


def desktop_ownership(target):
    marker = target / PROFILE_FILE
    if not marker.is_file() or marker.is_symlink():
        return None
    raw = json.loads(marker.read_bytes())
    if not isinstance(raw, dict) or raw.get("plugin") != str(target):
        return None
    home = Path(raw["home"])
    return home if home.is_absolute() and home.resolve() == home else None


def retire_desktop(target, previous, current):
    if previous is None or previous == current:
        return None
    try:
        change = dsh_groups.desktop_change(target, enable=False, data_home=previous)
        if change:
            # Only remove a canonical registration owned by this installation.
            expected = target.as_posix() + "/desktop-bridge/"
            if expected.encode() in (change[1] or b"") and change[1] != change[2]:
                dsh_groups.publish_desktop(change)
                return None
            if not dsh_groups.has_registration(change[1]):
                return None
    except (OSError, ValueError, RuntimeError):
        pass
    return localize("已保留旧 DSH 配置，请核对该目录中的 Monitor 桥接：{0}", previous)



def stale_package_files(staged, target, protected, *, retain_bridge=False):
    previous = target / PACKAGE_FILES
    paths = json.loads(previous.read_text(encoding='utf-8')) if previous.is_file() else []
    if not isinstance(paths, list) or not all(isinstance(name, str) for name in paths):
        raise ValueError(localize("旧版插件文件清单无效"))
    # Older releases had no inventory. Only sweep bytecode beside package source.
    folders = {target / src.parent.relative_to(staged) for src in staged.rglob('*.py')}
    for name in paths:
        if install_recovery.personal_path(name):
            continue
        rel = Path(name)
        dest = target / rel
        if rel.is_absolute() or '..' in rel.parts or dest.resolve() != dest or dest == target:
            raise ValueError(localize('插件目录中存在意外的链接路径：{0}', rel))
        if any(dest.is_relative_to(home) or home.is_relative_to(dest) for home in protected):
            continue
        if retain_bridge and rel.parts[0] == dsh_groups.DESKTOP_DIR:
            continue
        if rel.suffix == '.py':
            folders.add(dest.parent)
        if not (staged / rel).exists() and dest.is_file():
            yield dest
    for folder in folders:
        cache = folder / '__pycache__'
        if cache.resolve() == cache and not any(cache.is_relative_to(home) for home in protected):
            yield from (file for file in cache.glob('*.pyc') if file.is_file() and file.resolve() == file)


def replace_locked_install(staged, target, finish=None, protected=()):
    # Windows hosts can hold the plugin directory as their working directory.
    # In that case its files can still be replaced atomically, one at a time.
    saved = staged.parent / 'rollback'
    changed = []
    install_recovery.local_rules(target)
    sources = [p for p in staged.rglob('*') if p.is_file() and not install_recovery.personal_path(p.relative_to(staged))]
    sources.sort(key=lambda p: (p.name == 'plugin.json', (target / p.relative_to(staged)).exists()))
    try:
        for obsolete in stale_package_files(staged, target, protected):
            original = saved / obsolete.relative_to(target)
            original.parent.mkdir(parents=True, exist_ok=True)
            retry_sharing(obsolete.replace, original)
            changed.append((obsolete, original))
        for src in sources:
            rel = src.relative_to(staged)
            dest = target / rel
            if dest.resolve() != dest or not dest.is_relative_to(target):
                raise ValueError(localize('插件目录中存在意外的链接路径：{0}', rel))
            if any(dest.is_relative_to(home) or home.is_relative_to(dest) for home in protected):
                raise ValueError(localize("插件文件与需要保留的目录重叠：{0}。请先迁移该目录。", dest))
            original = None
            if dest.exists():
                if src.read_bytes() == dest.read_bytes():
                    continue
                original = saved / rel
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest, original)
            dest.parent.mkdir(parents=True, exist_ok=True)
            retry_sharing(src.replace, dest)
            changed.append((dest, original))
        if finish:
            finish()
    except BaseException:
        for dest, original in reversed(changed):
            if original is None:
                retry_sharing(dest.unlink)
            else:
                retry_sharing(original.replace, dest)
        raise


def backup_ledger(home, version):
    """Snapshot through a read-only connection while idle_dispatches holds the writer gate."""
    database = home / "antigravity-monitor.sqlite"
    if not database.exists() or not database.stat().st_size:
        return
    folder = home / "antigravity-monitor-backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f"before-{version}-{time.time_ns()}-", suffix=".sqlite",dir=folder)
    os.close(fd)
    try:
        with closing(sqlite3.connect(database.as_uri()+"?mode=ro",uri=True)) as src, closing(sqlite3.connect(name)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Monitor database backup failed verification")
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def validate_runtime(root):
    if not updates.installed_version(root):
        raise ValueError(localize("安装包中的插件名称或版本不匹配"))
    missing = updates.missing_runtime(root)
    if missing:
        raise ValueError(f"Incomplete Monitor package: {missing}")
    for name in updates.RUNTIME_FILES:
        path = root / name
        if name.endswith(".py"):
            try:
                compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
            except SyntaxError as error:
                raise ValueError(f"Invalid Monitor module: {name}") from error
        elif name.endswith(".json") and not isinstance(json.loads(path.read_bytes()), dict):
            raise ValueError(f"Invalid Monitor JSON: {name}")
    if b"<html" not in (root / "ui/app.html").read_bytes().lower():
        raise ValueError(localize("面板资源无效"))


def install(args):
    target = check_target(args.target_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    with updates.install_lock(target):
        if target.exists() and not install_recovery.pending(target):
            require_owned_plugin(target)
        validate_runtime(ROOT / "plugin")
        if target == DEFAULT_TARGET.resolve() and target.name == PLUGIN_NAME:
            install_recovery.resume_locked(target, repair=bool(args.force and not getattr(args, "update_from", None)))
        if target.exists() and (args.force or retained_install(target)):
            require_owned_plugin(target)
            config = read_install_config(target)
            tool_loading.connection(config)
            active, protected = configured_homes(target, config)
            previous = updates.version_number(updates.installed_version(target))
            incoming = updates.installed_version(ROOT/"plugin")
            expected = getattr(args,'update_from',None)
            if expected and (updates.installed_version(target)!=expected or not previous
                             or updates.version_number(incoming)<=previous):
                raise ValueError(localize("本机版本已变化，请重新检查更新"))
            if previous and previous <= updates.version_number(incoming):
                from plugin import dsh_upgrade
                with updates.idle_dispatches(active,include_legacy=False):
                    if previous < updates.version_number(incoming):
                        backup_ledger(active,incoming)
                # Old sidecars must be able to commit the stop acknowledgment.
                dsh_upgrade.prepare(active)
            with updates.idle_dispatches(active):
                result = install_locked(args, target, config, protected=protected)
            if previous and previous < (2, 5, 0):
                wait_for_upgraded_sidecar(target, active)
            return result
        return install_locked(args, target)


def wait_for_upgraded_sidecar(target, home, timeout=30):
    """Release the dispatch lock before a sidecar and a connected legacy MCP share the ledger."""
    if target.parent != DEFAULT_TARGET.resolve().parent or target.name != PLUGIN_NAME:
        return
    schema = Path.home()/'.gemini/antigravity/mcp'/(target.name+'_monitor')/'open_codex_monitor.json'
    try:
        if 'followup_mode' in json.loads(schema.read_bytes())['parameters']['properties']:
            return
        host = json.loads((target.parent.parent/'config.json').read_bytes())
        if host['sidecars'][target.name+'/followup'].get('enabled') is not True:
            return
        env = read_install_config(target)['mcpServers']['monitor'].get('env', {})
        if env.get('ANTIGRAVITY_MONITOR_FOLLOWUP_MODE') == 'timer':
            return
    except (KeyError, OSError, ValueError, TypeError):
        return
    ledger = home/'antigravity-monitor.sqlite'
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with closing(sqlite3.connect(ledger.as_uri()+'?mode=ro', uri=True, timeout=.15)) as db:
                row = db.execute("SELECT pid FROM event_listeners WHERE owner='*'").fetchone()
            if row and worker_alive(row[0]):
                return
        except sqlite3.OperationalError:
            pass
        time.sleep(.15)


def hook_command(command):
    if os.name != 'nt':
        return shlex.join(command)
    # An unquoted command name keeps the outer host shell from stripping the path quotes.
    return 'cmd.exe /d /v:off /s /c "' + ' '.join('"' + value + '"' for value in command) + '"'


def ensure_log_reader(python):
    check = 'import sys\nif sys.version_info < (3, 14): from backports import zstd\nelse: from compression import zstd'
    if run_checked([python, '-c', check]).returncode == 0:
        return
    result = subprocess.run([python, '-m', 'pip', 'install', '--disable-pip-version-check', '-r', str(ROOT / 'requirements.txt')],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=75)
    if result.returncode or run_checked([python, '-c', check]).returncode:
        raise RuntimeError(localize("安装压缩日志依赖失败，请用 {0} -m pip install -r requirements.txt 后重试", python))


def configure_followup_sidecar(target, mode):
    if target == DEFAULT_TARGET.resolve() and target.name == PLUGIN_NAME and mode != 'timer':
        install_recovery.ensure_sidecar(target)


def install_locked(args, target, config=None, *, protected=()):
    previous = updates.installed_version(target)
    version = updates.installed_version(ROOT / 'plugin')
    expected = getattr(args, 'update_from', None)
    if expected and (previous != expected or not updates.version_number(previous)
                     or updates.version_number(version) <= updates.version_number(previous)):
        raise ValueError(localize("本机版本已变化，请重新检查更新"))
    notice = updates.major_notice(previous, version)
    if target.exists():
        require_owned_plugin(target)
        if not args.force and not retained_install(target):
            raise FileExistsError(localize('目标已存在。如需升级，请添加 --force'))
    if notice:
        print(localize("大版本更新 v{0} → v{1}。{2}", previous, version, notice['message']), file=sys.stderr, flush=True)
    if config is None:
        config = read_install_config(target)
    tool_loading.connection(config)
    source_config = json.loads(json.dumps(config))
    servers = config.setdefault('mcpServers', {})
    connection = monitor_connection(config)
    monitor = servers.setdefault(connection, {})
    app_install = target.parent == DEFAULT_TARGET.resolve().parent and target.name == PLUGIN_NAME
    if app_install and connection != 'monitor':
        # Migrate the local preview without changing settings of another MCP service.
        if 'monitor' in servers:
            raise ValueError('MCP registration monitor already belongs to another service.')
        servers['monitor'] = servers.pop(connection)
        connection = 'monitor'
    info = doctor(args)
    py = info['python']
    configured = monitor.get('command')
    if args.python is None and isinstance(configured, str) and Path(configured).is_absolute():
        if not py or os.path.normcase(configured) != os.path.normcase(py['path']):
            py = discover_python(configured) or py
    warnings = []
    if not py:
        if args.python is not None:
            raise RuntimeError(localize('指定的 Python 解释器未通过 MCP 检查：{0}', args.python))
        if not args.force or target.exists():
            raise RuntimeError(localize('找不到已安装 MCP 的 Python。请运行 python -m pip install -r requirements.txt'))
        py = {'path':os.path.abspath(sys.executable), 'mcp_version':None}
        warnings.append(localize('已强制安装，请运行 python -m pip install -r requirements.txt 配置 MCP 依赖。'))
    else:
        ensure_log_reader(py['path'])
    server_script = '${PLUGIN_ROOT}/server.py'
    launch_args = monitor.get('args', [])
    if server_script not in launch_args:
        launch_args = [server_script] + [flag for flag in launch_args if flag == '--enable-http']
    # A virtualenv's python can resolve to the system binary. Preserve the
    # environment at its launch path as well as a runtime reached via a symlink.
    protected = set(protected)
    for command in (configured, py['path']):
        if isinstance(command, str) and Path(command).is_absolute():
            executable = Path(command)
            for path in (executable, executable.parent.resolve() / executable.name, executable.resolve()):
                if path.is_relative_to(target) and path != target:
                    protected.add(target / path.relative_to(target).parts[0])
    if app_install:
        launch_args = [arg for arg in launch_args if not arg.startswith('--monitor-connection=')]
    monitor.update(command=py['path'], args=launch_args)
    previous_record = tool_loading.read(target, tool_loading.RECORD)
    rows = tool_loading.history(previous_record, monitor)
    migrated = configure_direct_tools(monitor, previous, keep=getattr(args, 'keep_tool_loading', False))
    if migrated:
        rows.append(dict(kind='migration', edits=migrated))
        warnings.append(localize("旧版默认工具已改为仅预加载派单和续接。可用 python install.py tools --undo --apply 撤销。"))
    if getattr(args, 'followup_mode', None):
        monitor.setdefault('env', {})['ANTIGRAVITY_MONITOR_FOLLOWUP_MODE'] = args.followup_mode
    elif target.parent == DEFAULT_TARGET.resolve().parent and target.name == PLUGIN_NAME:
        # An older default timer was implicit. An explicit timer is already in the MCP environment.
        monitor.setdefault('env', {}).setdefault('ANTIGRAVITY_MONITOR_FOLLOWUP_MODE',
                                                os.environ.get('ANTIGRAVITY_MONITOR_FOLLOWUP_MODE', 'auto'))
    service_env = monitor_env(monitor, target)
    desktop_home = dsh_home(service_env, cwd=target, resolve=False)
    change = None
    previous_home = desktop_ownership(target) if app_install else None
    live_desktop = False
    first_registration = False
    def finish():
        if expected:
            verify(argparse.Namespace(target_dir=target, python=py['path'], panel_only=True))
        dsh_groups.publish_desktop(change)
        try:
            configure_followup_sidecar(target, service_env.get('ANTIGRAVITY_MONITOR_FOLLOWUP_MODE'))
        except BaseException:
            if change and change[0].read_bytes() == change[2]:
                if change[1] is None:
                    change[0].unlink()
                else:
                    dsh_groups.atomic_write(change[0], change[1], expected=change[2])
            raise

    # Antigravity watches the plugins directory. A staged manifest there can
    # trigger a reload before the real installation is ready.
    staging_parent = target.parent.parent if app_install and target.parent.name == 'plugins' else target.parent
    with tempfile.TemporaryDirectory(dir=staging_parent, prefix=f'.{target.name}-') as staging:
        staged = Path(staging)/'plugin'
        excluded_rules = {Path(rule).name.casefold() for rule in install_recovery.LOCAL_RULES}
        shutil.copytree(ROOT/'plugin', staged, ignore=lambda folder, names: {
            name for name in names if name == '__pycache__' or name.endswith('.pyc') or name.casefold() in excluded_rules})
        if target == DEFAULT_TARGET.resolve() and (desktop_home/'profiles/desktop').is_dir():
            revision = dsh_groups.stage_desktop_bridge(staged)
            change = dsh_groups.desktop_change(target, data_home=desktop_home, revision=revision)
            first_registration = bool(change and not dsh_groups.has_registration(change[1]))
            if (first_registration and previous_home in (None, desktop_home)
                    and (target / dsh_groups.DESKTOP_DIR / 'revision').is_file()):
                # A previous managed profile now has no entry. Respect removal.
                change = None
                first_registration = False
            if change:
                (staged / PROFILE_FILE).write_text(json.dumps(dict(plugin=str(target), home=str(desktop_home))))
            elif previous_home is not None:
                shutil.copy2(target / PROFILE_FILE, staged / PROFILE_FILE)
            live_desktop = bool(dsh_groups.bridge_descriptor(desktop_home))
        # Keep the legacy name available only if it isn't already registered by
        # the user. The real Monitor workflow always has its own stable name.
        if info['standalone_skill_conflict']:
            alias = staged/'skills/codex-worker/SKILL.md'
            alias.unlink()
            alias.parent.rmdir()
        if app_install:
            owner = PLUGIN_NAME + '_' + connection
            for instructions in (staged/'rules/AGENTS.md', staged/'skills/monitor-dispatch/SKILL.md'):
                with instructions.open('a', encoding='utf-8') as stream:
                    stream.write(f'\nFor this installation, call Monitor tools on MCP server `{owner}`. '
                                 'Use this registered server when continuing a chat opened before an upgrade. '
                                 'For a listed lazy tool use call_mcp_tool with an object, e.g. '
                                 f'`{{"ServerName":"{owner}","ToolName":"get_dispatch_status",'
                                 '"Arguments":{"dispatch_id":"review-1"}}`. Substitute the actual ID.\n')
        inventory = sorted(path.relative_to(staged).as_posix() for path in staged.rglob('*') if path.is_file())
        (staged / PACKAGE_FILES).write_text(json.dumps(inventory), encoding='utf-8')
        migration = notice or updates.read_notice(target)
        if migration:
            (staged / updates.NOTICE_FILE).write_text(json.dumps(migration, ensure_ascii=False), encoding='utf-8')
        policy = target / 'workspace-names.json'
        if policy.is_file() and not policy.is_symlink():
            shutil.copy2(policy, staged / policy.name)
        (staged/'mcp_config.json').write_text(json.dumps(config, indent=2)+'\n',encoding='utf-8')
        if previous_record is not None or rows:
            (staged/tool_loading.RECORD).write_bytes(tool_loading.record(rows))
        sidecar_path = staged/'sidecars/followup/sidecar.json'
        sidecar = json.loads(sidecar_path.read_text(encoding='utf-8'))
        sidecar['command'] = py['path']
        sidecar_path.write_text(json.dumps(sidecar, indent=2)+'\n', encoding='utf-8')
        hooks_path = staged/'hooks.json'
        hooks = json.loads(hooks_path.read_text(encoding='utf-8'))
        commands = [(hooks['monitor-conversation']['PreToolUse'][0]['hooks'][0], 'scripts/conversation.py'),
                    (hooks['monitor-followup']['PreToolUse'][0]['hooks'][0], 'followup_hook.py'),
                    (hooks['monitor-followup']['PostToolUse'][0]['hooks'][0], 'followup_hook.py'),
                    (hooks['monitor-followup']['PreInvocation'][0], 'followup_hook.py')]
        for handler, script in commands:
            command = [py['path'], str(target / script)]
            if app_install and script == 'scripts/conversation.py':
                command.append(owner)
            handler['command'] = hook_command(command)
        if app_install:
            rule = hooks['monitor-conversation']['PreToolUse'][0]
            rule['matcher'] = rule['matcher'].replace('(antigravity.codex.monitor|monitor)', '(' + owner.replace('-', '.') + '|monitor)')
        hooks_path.write_text(json.dumps(hooks, indent=2)+'\n', encoding='utf-8')
        if os.name != 'nt':
            (staged/'scripts/run-codex.sh').chmod(0o755)
        validate_runtime(staged)
        backup = None
        if target.exists():
            require_owned_plugin(target)
            install_recovery.local_rules(target)
            if (read_install_config(target) != source_config or
                    tool_loading.read(target, tool_loading.RECORD) != previous_record):
                raise ValueError("Monitor settings changed during installation. Retry the update.")
            if app_install and not retained_install(target):
                # Exercise the complete package before creating the recovery
                # record. A killed verifier leaves the live installation intact.
                if expected:
                    verify(argparse.Namespace(target_dir=staged, python=py['path'], panel_only=True))
                if (read_install_config(target) != source_config or
                        tool_loading.read(target, tool_loading.RECORD) != previous_record):
                    raise ValueError("Monitor settings changed during installation. Retry the update.")
                if policy.is_file() and not policy.is_symlink():
                    shutil.copy2(policy, staged / policy.name)
                stale = stale_package_files(staged, target, protected, retain_bridge=not change)
                install_recovery.install(target, staged, stale, protected, change, service_env.get('ANTIGRAVITY_MONITOR_FOLLOWUP_MODE') != 'timer')
            elif protected or retained_install(target):
                replace_locked_install(staged, target, finish, protected)
                (target / RETAINED_MANIFEST).unlink(missing_ok=True)
            else:
                backup = Path(staging + '.backup')
        published = False
        try:
            if backup:
                try:
                    target.rename(backup)
                except OSError as exc:
                    if os.name != 'nt' or getattr(exc, 'winerror', None) not in (5, 32, 33):
                        raise
                    replace_locked_install(staged, target, finish)
                    backup = None
            if backup:
                # Read after the rename so edits made during validation win.
                if read_install_config(backup) != source_config or tool_loading.read(backup, tool_loading.RECORD) != previous_record:
                    raise ValueError("Monitor settings changed during installation. Retry the update.")
                for name, content in install_recovery.local_rules(backup).items():
                    if content is not None:
                        (staged / name).write_bytes(content)
                        shutil.copymode(backup / name, staged / name)
            if not target.exists():
                staged.rename(target)
                published = True
                finish()
        except BaseException:
            if published:
                target.rename(staged)
            if backup and backup.exists() and not target.exists():
                backup.rename(target)
            raise
        if backup:
            shutil.rmtree(backup)
    local = install_recovery.personal_rule(target)
    if local is not None:
        lines = local.decode('utf-8-sig', 'replace').splitlines()
        end = lines.index('---', 1) if '---' in lines[1:] else 0
        if not end or lines[0] != '---' or not any(line.startswith('trigger:') and line[8:].strip() for line in lines[1:end]):
            warnings.append(str(target / install_recovery.PERSONAL) + (
                ' — preserved. Add YAML front matter with trigger: always_on to enable this rule.'
                if active_language() == 'en' else ' 已保留。请在文件开头的两行 --- 之间添加 trigger: always_on 以启用规则。'))
    grouped = bool(change)
    if grouped and previous_home != desktop_home:
        if warning := retire_desktop(target, previous_home, desktop_home):
            warnings.append(warning)
    # Hold the existing dispatch gate through the desktop's configuration reload.
    # Disabled HMR is a supported setting. Keep the new registration for next boot.
    if grouped and live_desktop and not dsh_groups.wait_for_revision(desktop_home, revision):
        warnings.append(localize("Monitor 已安装，DSH 尚未加载新版桥接。请重启 DSH 桌面端。"))
    # Rotating a bridge entry must not rename historical workspaces.
    if first_registration:
        try:
            subprocess.run([py['path'], str(target / 'workspace_names.py')], check=True, env=service_env, cwd=target)
        except (OSError, subprocess.SubprocessError) as exc:
            warnings.append(localize("插件已安装，已有工作区名称同步失败：{0}", exc))
    warning = '\n'.join(warnings) or None
    return {'installed':str(target), 'version':version, 'major_upgrade':notice, 'python':py, 'warning':warning,
            'tool_loading':tool_loading.local_status(target), 'migrated_tools':list(migrated),
            'standalone_skill_conflict':info['standalone_skill_conflict'], 'dsh_desktop_groups':grouped}


def verify(args):
    target = check_target(args.target_dir)
    validate_runtime(target)
    config = json.loads((target/'mcp_config.json').read_text(encoding='utf-8-sig'))
    entry = config['mcpServers'][monitor_connection(config)]
    command = args.python or entry['command']
    cmd = [command] + [x.replace('${PLUGIN_ROOT}', str(target)) for x in entry['args'] if x != '--enable-http']
    env = {**monitor_env(entry, target), 'ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY': '1',
           'PYTHONDONTWRITEBYTECODE': '1', 'CODEX_MONITOR_ENABLE_HTTP': '0'}
    proc = subprocess.Popen(cmd, env=env, cwd=target, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1)
    responses = queue.Queue()
    def read():
        for line in proc.stdout:
            try:
                responses.put(json.loads(line))
            except json.JSONDecodeError:
                continue
        responses.put(None)
    threading.Thread(target=read, daemon=True).start()
    def send(message):
        proc.stdin.write(json.dumps(message)+'\n')
        proc.stdin.flush()
    def request(number, method, params):
        send({'jsonrpc':'2.0','id':number,'method':method,'params':params})
        while True:
            try:
                item = responses.get(timeout=15)
            except queue.Empty as exc:
                raise RuntimeError(localize('MCP 响应超时：')+method) from exc
            if item is None:
                raise RuntimeError(localize('MCP 服务意外退出：')+method)
            if item.get('id') == number:
                if 'error' in item:
                    raise RuntimeError(str(item['error']))
                return item['result']
    try:
        request(1,'initialize',{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'monitor-verify','version':'1.0'}})
        send({'jsonrpc':'2.0','method':'notifications/initialized'})
        tools = request(2,'tools/list',{})
        listed = {tool['name']: tool for tool in tools['tools']}
        names = set(listed)
        panel_tools = {'export_monitor_logs', 'configure_dsh_project', 'copy_dsh_project_memory', 'control_dsh_goal', 'save_new_chat_models', 'save_global_defaults', 'save_workspace_mode',
                       'save_dsh_model_settings', 'save_codex_model_settings', 'set_codex_model_policy', 'set_default_codex_model', 'set_next_codex_effort',
                       'cancel_pending_dispatch', 'get_monitor_text', 'manage_codex_cli_update', 'compact_codex_context','compact_dsh_context','approve_dsh_action',
                       'control_session_access','control_dsh_watch','control_dsh_approvals','monitor_goal_history','monitor_subagents'}
        required = {'open_codex_monitor', 'open_codex_monitor_batch', 'get_codex_state', 'get_dispatch_status', 'get_monitor_events', 'cancel_monitor_dispatch', 'delete_monitor_chat',
                    'confirm_monitor_dispatch', 'continue_monitor_dispatch', 'steer_monitor_dispatch', 'reply_to_monitor_question', 'set_monitor_executor', 'set_codex_dispatch_speed',
                    'notify_conversation','respond_to_dsh_delegation','list_codex_sessions', 'list_dsh_sessions', 'read_session', 'list_dsh_workspaces', 'manage_dsh_workspace',
                    'list_dsh_models', 'list_codex_models', 'check_monitor_update', 'install_monitor_update', 'dismiss_monitor_upgrade'} | panel_tools
        invalid = [name for name in names if len("mcp_antigravity-codex-monitor_monitor_" + name) > 64]
        if invalid:
            raise RuntimeError(localize('MCP 工具名称超出 Antigravity 的长度限制：') + ", ".join(sorted(invalid)))
        if not required <= names:
            raise RuntimeError(localize('缺少 MCP 工具：') + ', '.join(sorted(required - names)))
        for name in sorted(names - set(MODEL_TOOLS)):
            meta = listed[name].get('_meta') or {}
            ui = meta.get('ui') if isinstance(meta, dict) else None
            if not isinstance(ui, dict) or ui.get('visibility') != ['app']:
                raise RuntimeError(localize('此工具应仅对面板可见：') + name)
        resource = request(3,'resources/read',{'uri':APP_URI})
        html = resource['contents'][0].get('text','')
        size = len(html.encode('utf-8'))
        if not 0 < size < 10*1024*1024 or '<html' not in html.lower():
            raise RuntimeError(localize('面板资源无效'))
        state = request(4, 'tools/call', {'name': 'get_codex_state', 'arguments': {'all_history': True, 'limit': 1}})
        if state.get('isError') or not isinstance((state.get('structuredContent') or {}).get('sessions'), list):
            raise RuntimeError(localize("无法读取已安装面板的任务状态，请检查配置和本地历史记录。"))
        panel_only = getattr(args, 'panel_only', False)
        facts = {'verified': True, 'panel_verified': True, 'state_verified': True, 'html_bytes': size, 'tools': sorted(names)}
        if not panel_only:
            executors = executor_report(target, entry, target / 'executables.py', command)
            if not any(item['available'] for item in executors.values()):
                reasons = ', '.join(f"{name}: {info['reason']}" for name, info in executors.items())
                raise RuntimeError(localize("MCP 面板正常，两个执行器均未通过启动检测。{0}", reasons))
            facts['executors'] = executors
        return facts
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill(); proc.wait()
        proc.stdin.close(); proc.stdout.close()


def uninstall(args):
    target = check_target(args.target_dir)
    if not target.exists():
        return {'uninstalled':str(target), 'warning':None}
    with updates.install_lock(target):
        if target == DEFAULT_TARGET.resolve() and target.name == PLUGIN_NAME:
            install_recovery.resume_locked(target, repair=True)
        return uninstall_locked(target)


def uninstall_locked(target):
    warning = None
    if target.exists():
        require_owned_plugin(target)
        if retained_install(target):
            return {'uninstalled': str(target), 'warning': None}
        config = read_install_config(target)
        active, protected = configured_homes(target, config)
        with updates.idle_dispatches(active):
            change = None
            if target == DEFAULT_TARGET.resolve():
                entry = config.get('mcpServers', {}).get(monitor_connection(config), {})
                desktop_home = dsh_home(monitor_env(entry, target), cwd=target, resolve=False)
                try:
                    change = dsh_groups.desktop_change(target, enable=False, data_home=desktop_home)
                    warning = retire_desktop(target, desktop_ownership(target), desktop_home)
                    if not change and (desktop_home / "profiles/desktop/cordis.patch.yml").exists():
                        warning = localize("已保留旧 DSH 配置，请核对该目录中的 Monitor 桥接：{0}", desktop_home)
                except ValueError as exc:
                    warning = localize("已保留原 DSH 配置，请手动移除 antigravity-monitor workspace groups 分组段。{0}", exc)
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=f'.{target.name}-uninstall-') as staging:
                saved = Path(staging)
                moved = []
                try:
                    if protected:
                        keep = {target / home.relative_to(target).parts[0] for home in protected}
                        keep.update(target / name for name in ('plugin.json', 'mcp_config.json',
                                                               tool_loading.RECORD, RETAINED_MANIFEST))
                        local = install_recovery.local_rules(target)
                        if any(value is not None for value in local.values()) and target / 'rules' not in keep:
                            keep.add(target / 'rules')
                            (saved / 'rules').mkdir()
                            for rule in (target / 'rules').iterdir():
                                if not install_recovery.personal_path(rule.relative_to(target)):
                                    dest = saved / 'rules' / rule.name
                                    rule.rename(dest)
                                    moved.append((rule, dest))
                        for path in target.iterdir():
                            if path not in keep:
                                dest = saved / path.name
                                path.rename(dest)
                                moved.append((path, dest))
                        manifest = target / 'plugin.json'
                        retained = target / RETAINED_MANIFEST
                        manifest.replace(retained)
                        moved.append((manifest, retained))
                    else:
                        backup = saved / 'plugin'
                        try:
                            target.rename(backup)
                        except OSError as exc:
                            if os.name != 'nt' or getattr(exc, 'winerror', None) not in (5, 32, 33):
                                raise
                            raise ValueError(localize("插件目录正被占用，请先关闭 Monitor MCP，再重试卸载。")) from exc
                        moved.append((target, backup))
                    dsh_groups.publish_desktop(change)
                except BaseException:
                    for original, dest in reversed(moved):
                        retry_sharing(dest.rename, original)
                    raise
            if protected:
                return {'uninstalled': str(target), 'preserved_data': sorted(map(str, protected)), 'warning': warning}
    return {'uninstalled':str(target), 'warning':warning}


def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--target-dir', type=Path, default=DEFAULT_TARGET)
    common.add_argument('--python')
    common.add_argument('--lang', choices=('zh-CN', 'en'), default='zh-CN', help='安装提示语言 / Installer language')
    common.add_argument('--json', action='store_true')
    common.add_argument('--panel-only', action='store_true', help='Verify just the MCP tools and panel (no executors required)')
    common.add_argument('--followup-mode', choices=('auto', 'timer', 'event'),
                        help='Automatic follow-up for new dispatches (default: auto)')
    common.add_argument('--force', action='store_true')
    common.add_argument('--update-from', help='Apply a panel update only to this installed version and verify before committing')
    parser = argparse.ArgumentParser(parents=[common])
    subs = parser.add_subparsers(dest='command', required=True)
    for name in ('doctor','install','verify','uninstall','tools'):
        sub = subs.add_parser(name)
        if name == 'install':
            sub.add_argument('--keep-tool-loading', action='store_true', help='Preserve v2.8.13/14 all-eager preferences')
        if name == 'doctor':
            sub.add_argument('--host', action='store_true', help='Read local Desktop tool status and customization budget')
            sub.add_argument('--workspace', type=Path, help='Check this workspace instead of the global budget')
        if name == 'tools':
            modes = sub.add_mutually_exclusive_group(required=True)
            modes.add_argument('--mode', choices=tool_loading.MODES)
            modes.add_argument('--enable', choices=MODEL_TOOLS, help='Preload one tool')
            modes.add_argument('--disable', choices=MODEL_TOOLS, help='Load one tool lazily')
            modes.add_argument('--undo', action='store_true', help='Undo the last loading change')
            sub.add_argument('--apply', action='store_true', help='Write the change. Default is preview only.')
        for action in common._actions:
            if action.dest != 'help':
                import copy
                clone = copy.copy(action)
                clone.default = argparse.SUPPRESS
                sub._add_action(clone)
    args = parser.parse_args(argv)
    try:
        with use_language(args.lang):
            result = globals()[args.command](args)
            if not args.json:
                summary = {"doctor": "环境检查完成。", "install": "插件已安装。", "verify": "插件验证通过。", "uninstall": "插件已卸载。"}
                if args.command == 'tools':
                    print(localize("工具设置已保存。" if result['applied'] else "仅预览，未修改工具设置。"), file=sys.stderr)
                else:
                    print(localize(summary[args.command]), file=sys.stderr)
        if args.json:
            print(json.dumps(result))  # A machine-readable receipt must survive any redirected code page.
        else:
            try:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            except UnicodeEncodeError:
                print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, sqlite3.Error, subprocess.SubprocessError) as exc:
        failure = {'error': str(exc)}
        if isinstance(exc, updates.TasksRunning):
            failure['waiting_for_tasks'] = True
        print(json.dumps(failure) if args.json else str(exc), file=sys.stderr)
        return 1

if __name__ == '__main__':
    sys.exit(main())
