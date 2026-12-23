# Install Antigravity Codex Monitor

[简体中文](./INSTALL_SKILL.md)

Clone `https://github.com/NieRMHY/antigravity-codex-monitor.git` or download and extract a release ZIP. The panel is prebuilt. The separate `monitor-update.json` asset supplies the version, ZIP URL and release notes to the panel when GitHub limits update queries. Manual installation uses the repo clone or ZIP alone.

**If you installed Codex from the Microsoft Store on Windows, you do not need to install Codex CLI separately.** Monitor v2.7.3 and later detect the CLI bundled with the desktop app even if your terminal cannot find `codex`.

## Check the environment

Run the following commands in the extracted directory with Python 3.10 or later. On Windows, use `python` or `py -3` in place of `python3`. If your system Python is externally managed, create a virtual environment, use its Python for every command and keep it after installation.

```sh
python3 -m pip install -r requirements.txt
python3 install.py doctor --lang en --json
```

Check that the report lists a Python interpreter with MCP and at least one available executor. Look at `executors.codex.available` and `executors.dsh.available`.

If `executors.codex.available` is `true`, use the detected CLI and skip the standalone installation. The top-level `codex` and `codex_version` fields show the selected path and version. To check sign-in on Windows, use that path in PowerShell. Skip this step if you only use DSH.

```powershell
$report = python install.py doctor --lang en --json | ConvertFrom-Json
if ($report.executors.codex.available) { & $report.codex login status }
```

If sign-in is required, run `login` with that same executable. If Codex is needed but detection fails, read `executors.codex.reason` and check whether `ANTIGRAVITY_MONITOR_CODEX_PATH` points to an outdated Store path. If the path is stale, ask the user to clear that override and run `doctor` again. The bundled CLI updates with the desktop app, so leave its versioned path unpinned. If no usable CLI is available, see the [standalone installation guide](https://developers.openai.com/codex/cli/).

For an undetected portable CLI, set `ANTIGRAVITY_MONITOR_CODEX_PATH` or `ANTIGRAVITY_MONITOR_DSH_PATH` to its absolute executable path in the Monitor MCP environment.

Monitor dispatches use the bundled `monitor-dispatch` skill. The installer preserves an existing standalone `codex-worker` and omits the legacy alias in that case. Point any custom Monitor delegation rules at `monitor-dispatch`.

## Install or upgrade

```sh
python3 install.py install --lang en --json
python3 install.py verify --lang en --json
```

In the standard Antigravity App plugin directory the installer enables Monitor’s followup sidecar. The App starts it automatically. The MCP connection name stays `monitor` across upgrades. After the upgrade returns, the first dispatch can be submitted in the existing chat. The first dispatch waits for the sidecar to become ready. An explicit timer selection or disabled sidecar is preserved.

For an existing installation, wait for active tasks to finish, then use `install --force --lang en` from the new ZIP. To select a Python interpreter explicitly, add `--python "/absolute/path/to/python"`. The default destination is `~/.gemini/config/plugins/antigravity-codex-monitor`. Verification opens an MCP connection to the installed plugin. Look for `"verified": true`, a nonempty HTML resource, and the Monitor tools (`open_codex_monitor`, `continue_monitor_dispatch`, `steer_monitor_dispatch`, `reply_to_monitor_question`, `get_dispatch_status`, `cancel_monitor_dispatch`, `list_codex_models`, `list_dsh_models`, `set_monitor_executor`, plus panel state, model settings, history, and update tools). The `--panel-only` option verifies the panel when no executor is available.

## Open the English panel

Open Codex Monitor in the side pane. On first use the panel shows Simplified Chinese. Choose **⋯ → Language / 语言 → English**. A wide panel has the same control beside the theme button. The first-dispatch dialog also has a language button. The choice is shared across chats on this installation and survives upgrades. Installer `--lang en` applies to the current command.

> Note: This customized branch defaults to **explicit user-triggered dispatch only** (routine executor questions and in-scope approvals are answered directly by Antigravity). Copy `examples/codex-delegation-rule.md` into `~/.gemini/config/rules/` if you want proactive delegation rules.

## Uninstall

```sh
python3 install.py uninstall --lang en --json
```

The uninstaller removes the plugin and its managed DSH desktop group. Executor data configured inside the plugin directory is preserved.
