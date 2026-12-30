---
name: install-antigravity-codex-monitor
description: Automated deployment, verification, and uninstallation contract for the Antigravity Codex Monitor native MCP App plugin (Windows, macOS, Linux).
---

# Antigravity Codex Monitor — AI Agent 部署契约

本指引供 Antigravity、Claude Code、Codex、Cursor 等自动安装插件时使用。面板已预编译为 `plugin/ui/app.html`，安装 Monitor 只需 Python 3.10+（含 `mcp` 包）和至少一个可用的本机执行器（Codex 或 DeepSeek Harness），无需 Node.js 或 npm。

**Windows 已安装微软商店版（Microsoft Store）Codex 时，无需额外安装 Codex CLI。** Monitor v2.7.3 起能自动识别桌面端自带的 CLI。即使终端找不到 `codex` 命令，也应先运行下方的环境检查。

[English installation guide](./INSTALL_SKILL.en.md)。安装提示默认使用中文，添加 `--lang en` 可查看英文提示。面板语言可安装后单独切换。

## Step 1：前置环境诊断

在 macOS 或 Linux 遇到 `externally-managed-environment` 时，运行 `python3 -m venv ~/.local/share/antigravity-monitor/venv` 并使用该环境的 `bin/python` 完成依赖安装、体检、安装和验收。保留该解释器供 Monitor 启动。

在仓库根目录执行：

```bash
python3 install.py doctor --json
# Windows 若 python3 不可用，改用 python 或 py -3：
python install.py doctor --json
```

重点检查输出字段：
1. `python`：探测可用的 Python 解释器及 `mcp` 版本，支持 `mcp` 1.x（`FastMCP`）和 2.x（`MCPServer`）。
   - 若为 `null`：引导用户在目标 Python 环境中在仓库目录执行 `python -m pip install -r requirements.txt`（或指定已装好 `mcp` 的解释器路径 `--python "<path>"`），不要强行写入不可用的解释器。
   - 若 `major_upgrade` 有值，单独向用户说明当前版本、目标版本以及 DSH 是 2.x 新增的可选执行器。只使用 Codex 的用户可以照常升级。首次安装和 2.x 内的小更新不显示这个跨版提醒。

2. 检查 `executors.codex.available` 和 `executors.dsh.available`。只有一个执行器可用时，首次派单直接使用它。两者都可用时，用户可在首次派单时选择。
   - 若 `executors.codex.available` 为 `true`，直接使用检测到的 CLI，跳过独立版安装。顶层的 `codex` 和 `codex_version` 分别给出实际路径和版本。需要核对登录状态时，用该路径运行 `login status`。未登录时，引导用户用同一路径运行 `login`。
   - 若用户要使用 Codex 且检测失败，先查看 `executors.codex.reason`，检查 `ANTIGRAVITY_MONITOR_CODEX_PATH` 是否指向已失效的旧商店路径。若路径已失效，提醒用户清除旧设置后再运行 `doctor`。内置 CLI 随桌面应用更新，无需固定带版本号的路径。仍无可用 CLI 时，再提供 [独立版安装指南](https://developers.openai.com/codex/cli/)。
   - 对于未自动识别的便携版，在 Monitor MCP 环境中将 `ANTIGRAVITY_MONITOR_CODEX_PATH` 或 `ANTIGRAVITY_MONITOR_DSH_PATH` 设为对应可执行文件的绝对路径。
3. `standalone_skill_conflict` 为 `true` 时，安装器会保留已有的独立 `codex-worker` 并跳过同名兼容入口。Monitor 派单统一使用内置的 `monitor-dispatch`。若用户有自定义派单规则引用旧名称，提示更新该引用。

Python 3.10 至 3.13 读取压缩日志需要 `backports.zstd`。在选定的解释器中执行 `python -m pip install -r requirements.txt` 可安装全部依赖。安装器也会检查压缩日志模块，并在缺少时用同一解释器补装。

在 Windows PowerShell 中，可直接用检测到的路径检查 Codex 登录状态。只使用 DSH 时可跳过。

```powershell
$report = python install.py doctor --json | ConvertFrom-Json
if ($report.executors.codex.available) { & $report.codex login status }
```

## Step 2：安装插件

```bash
python install.py install --json
# 如需显式指定 Python 解释器或目标目录：
python install.py install --python "<PYTHON_EXE_PATH>" --json
```

v2.1.1 起可直接在面板点「更新到 v…」。较早的版本用安装器升级一次即可启用。升级已有安装时从新版目录运行 `python install.py install --force`，再运行 `python install.py verify`。验收会加载已安装插件的环境设置并确认至少一个执行器可以启动。只验收面板可用 `python install.py verify --panel-only`。沿用可用的原 Python、MCP 设置和工作区命名设置。在 Antigravity App 标准目录升级时，安装器会启用 Monitor 自己的 followup sidecar，首单会等待服务就绪。此前明确指定定时跟进或关闭 sidecar 的设置会保留。MCP 连接名固定为 `monitor`。升级返回后，可直接在原聊天派第一单。

安装器会：
- 将自包含插件目录 `plugin/` 安装至 `~/.gemini/config/plugins/antigravity-codex-monitor/`；
- 生成指向已验证 Python 绝对路径的 `mcp_config.json`（不写死任何开发者个人路径）；
- 根据解释器和目标目录写入插件自己的 `hooks.json`。默认安装位置检测到 DSH 桌面配置时，会在该配置的 `profiles/desktop/cordis.patch.yml` 登记工作区分组。
- 在 macOS / Linux 下自动为 `scripts/run-codex.sh` 赋予可执行权限。

### 升级时核对工具加载

升级后刷新宿主工具清单，确认 `read_session` 取代 `read_dsh_session`。保留原有禁用、白名单和自定义加载设置。无需移动日志或沿用旧的消息偏移量。

升级到 v2.8.15 后，按提示重新加载插件并重新打开面板。可在历史超过 50 笔的对话中核对翻页前后的总数、最新一轮排序和长派单展开。旧 DSH 轮次未记录回执策略时不显示标签。分页缓存只在内存中保留，无需迁移历史库。

v2.8.15 默认仅预加载派单和续接，其余 15 项按需加载。v2.8.13 和 v2.8.14 的 16 项配置完全匹配旧默认时会迁移。若用户要求保留全开，在安装时加 `--keep-tool-loading`。检查回执中的 `migrated_tools` 和 `tool_loading`，按实际名单说明，保留用户的混合配置。

重载后如仍缺工具，在解压目录运行 `python install.py doctor --host --json`，可加 `--workspace "项目绝对路径"`。检查服务注册、禁用项、已加载名单和 `dropped`。宿主状态未知时只报告本地设置。两项都被裁时可预览 `python install.py tools --mode lazy`。若某项反复出现参数类型错误，先确认按需调用传入对象，再用 `python install.py tools --enable list_dsh_models` 预览单项变更，替换为实际工具名。

仅在用户选择后给对应的预览命令追加 `--apply`，等待活动任务结束，提示用户手动刷新或重载并再次检查。恢复推荐用 `tools --mode recommended`，撤销最近一次变更用 `tools --undo`，同样先预览。退版时如需恢复此前的加载设置，请先撤销再退版。核对原任务回执，禁止自动补发。

## Step 3：真实 MCP 握手验收

```bash
python install.py verify --json
```

确认返回：
- `"verified": true`
- `"html_bytes"` > 0 且小于 10 MiB
- `tools` 列出实际握手取得的工具，包括 `open_codex_monitor`、`open_codex_monitor_batch`、`get_codex_state`、`get_dispatch_status`、`continue_monitor_dispatch`、`steer_monitor_dispatch`、`reply_to_monitor_question`、`cancel_monitor_dispatch`、`list_codex_models`、`list_dsh_models`、`set_monitor_executor`，以及模型配置、历史分页与面板更新工具。

## Step 4：启用与交付指引

- Antigravity 会自动发现 `~/.gemini/config/plugins/antigravity-codex-monitor/`（如果当前运行会话尚未加载新 MCP 工具，引导用户刷新 MCP Servers 或重开一个新对话）。
- 若检测到本机已安装 `dsh`，在交付时顺带提示用户：若本机 `dsh headless` 已可直接运行则无需额外配置；若只在 DSH 桌面端保存过 API Key，可征得用户同意后在 `~/.gemini/config/plugins/antigravity-codex-monitor/mcp_config.json` 中启动 `server.py` 的 MCP 服务的 `env` 里添加 `"ANTIGRAVITY_MONITOR_DSH_STORED_AUTH": "1"`（保留其余字段）并重载 Monitor MCP，密钥仍由 DSH 自行读取。
- 在回复中可附上插件管理链接 `[antigravity-codex-monitor](customization://antigravity-codex-monitor)`。上游 `v2.8.12+` 已原生支持派单策略开关：可在「新对话默认配置 → 派单策略」选「仅点名派单」（保存后重载 Monitor 并新建对话），也可在插件目录的 `rules/AGENTS.local.md` 编写个人派单与提问处理规则（升级和覆盖重装均会保留）。

## 卸载

```bash
python install.py uninstall --json
```

卸载会移除插件文件和 Monitor 在 DSH 桌面配置中登记的分组。配置在插件目录内的执行器数据会保留。
