# Antigravity Codex Monitor

> [!NOTE]
> **项目出处说明**：本仓库基于原作者 [@Lyl101010](https://github.com/Lyl101010) 的开源项目 [Lyl101010/antigravity-codex-monitor](https://github.com/Lyl101010/antigravity-codex-monitor)（MIT License，当前合入基线 `v2.8.10`）独立拉取并做二次开发与定制维护，后续视上游进展按需合并更新。原项目的版权与致谢归原作者所有，详见 [LICENSE](./LICENSE)。

**简体中文** · [English](./README.en.md) · [🎮 在线交互试玩（免安装）](https://lyl101010.github.io/antigravity-codex-monitor/)

[![Version](https://img.shields.io/badge/version-2.8.10-3D6470.svg)](https://github.com/NieRMHY/antigravity-codex-monitor/releases)
[![Antigravity](https://img.shields.io/badge/Antigravity-2.x%20MCP%20App-C96442.svg)](#快速安装新用户)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-4B5563.svg)](#快速安装新用户)
[![Windows、macOS 和 Linux 验证](https://github.com/Lyl101010/antigravity-codex-monitor/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/Lyl101010/antigravity-codex-monitor/actions/workflows/verify.yml?query=branch%3Amain)
[![Zero Patch](https://img.shields.io/badge/Zero%20CDP%20%2F%20No%20ASAR-2E7D5B.svg)](#背后是怎么跑的)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Antigravity Codex Monitor MCP server](https://glama.ai/mcp/servers/Lyl101010/antigravity-codex-monitor/badges/score.svg)](https://glama.ai/mcp/servers/Lyl101010/antigravity-codex-monitor)
[![已收录至 TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-lyl101010-antigravity-codex-monitor-df339f8a/badge.svg)](https://www.tensorblock.co/mcp/servers/github-lyl101010-antigravity-codex-monitor-df339f8a)
[![已收录至 Awesome MCP Servers（Sagargupta16）](https://sagargupta.online/awesome-mcp-servers/badge.svg)](https://github.com/Sagargupta16/awesome-mcp-servers#developer-tools)
[![已收录至 mcpHQ](https://img.shields.io/badge/Listed%20on-mcpHQ-8A2BE2)](https://github.com/mcpHQ/awesome-mcp-servers#developer-tools-and-code-intelligence)
[![已收录至 Awesome MCP ZH](https://img.shields.io/badge/Awesome%20MCP%20ZH-Listed-9D474B.svg)](https://github.com/yzfly/Awesome-MCP-ZH#-%E5%BC%80%E5%8F%91%E4%B8%8E%E4%BB%A3%E7%A0%81%E6%89%A7%E8%A1%8C)
[![Mentioned in Awesome Antigravity Plugins](https://img.shields.io/badge/Awesome-Antigravity%20Plugins-6366f1?logo=google&logoColor=white)](https://github.com/biTQ-m/awesome-antigravity-plugins)
[![Antigravity Codex Monitor publisher badge](https://img.shields.io/endpoint?url=https%3A%2F%2Fhol.org%2Fapi%2Fregistry%2Fbadges%2Fplugin%3Fslug%3Dlyl101010%252Fantigravity-codex-monitor%26metric%3Dpublisher%26style%3Dflat)](https://hol.org/registry/plugins/lyl101010%2Fantigravity-codex-monitor)
[![Antigravity Codex Monitor trust badge](https://img.shields.io/endpoint?url=https%3A%2F%2Fhol.org%2Fapi%2Fregistry%2Fbadges%2Fplugin%3Fslug%3Dlyl101010%252Fantigravity-codex-monitor%26metric%3Dtrust%26style%3Dflat)](https://hol.org/registry/plugins/lyl101010%2Fantigravity-codex-monitor)

> **别再盲猜后台 CLI 在干嘛了。**<br>
> 在 **Google Antigravity** 右侧栏里，把编码、重构、跑测试的活直接派给本机 **Codex CLI** 或 **DeepSeek Harness（DSH）**，像看直播一样盯着它敲命令、改红绿 Diff、跑进度条和算 Token；方向偏了随时**插队纠偏**，有疑问直接在卡片里拍板回复。

任务运行时，面板约每 0.8 秒从本机刷新状态。长时间空闲时，间隔逐步延长至 4.8 秒。收起面板会暂停查询，重新展开会立即刷新。**面板刷新不额外消耗模型额度**；走原生 MCP App 规范，**不改 `.asar`、不搞 CDP 注入**，Antigravity 客户端怎么升级都照样稳。

> **Windows 上已装微软商店版 Codex？无需额外安装 Codex CLI。** Monitor 从 v2.7.3 起会自动识别桌面端自带的 CLI。<br>
> 🤖 **想让 AI 直接帮你装？** 看 [`INSTALL_SKILL.md`](./INSTALL_SKILL.md) 或跳到下方 [复制一句话一键安装](#方式一让-antigravity-帮你一键装推荐)。<br>
> 💡 **还没装也想先点着玩？** 直接点开浏览器 [在线交互面板（浅色 Codex）](https://lyl101010.github.io/antigravity-codex-monitor/) / [深色 DSH 视角](https://lyl101010.github.io/antigravity-codex-monitor/?theme=dark)，或克隆仓库后用浏览器打开 `plugin/ui/app.html?demo=1`。

---

## 本分支特色改动（相对上游）

在完整保留上游 `v2.8.10` 全部功能的前提下，本仓库做了 5 项面向日常开发的深度定制：

1. **终末地风（Endfield UI）双执行器统一控制台**：
   - **双执行器统一同屏 + 2 行瘦身顶栏**：顶栏精简为紧凑 2 行，并排展示 **Codex 模型** 与 **DSH 模型** 入口（低频的检查更新/语言/主题切换收纳进 `⋯` 菜单）；左侧栏支持 `[◧]` 一键折叠展开、默认混合展示双执行器任务并内置 `[ 全部 | CODEX | DSH ]` 筛选条与 `3px` 语义色左轨；Codex 额度按钮移至底栏居中（向上展开不挤顶栏）；切换 `[Codex / DSH]` 不再整页跳色换肤。
   - **深色 Dark Carbon & 浅色瓷白双模式**：深色模式采用碳黑工程网格画布、三阶钢灰卡片、对话区右侧暗石板斜纹 **CAD 稀疏双权断弧底纹**（左 `2px` / 右 `6px` 亮黄双轨 + `SEC-02 // CARBON` 悬臂顶帽）与底部均匀亮度亮黄地平线（含左侧 `2px×26px` 高亮端块），主回复纸卡配 `2px` CMY 印刷校准顶线与右下信号黄 L 角标；浅色模式采用纯白瓷面 + 对话区右侧荧光黄等高线破框色场；双模式均通过 WCAG AA ≥ 4.5:1 对比度校验并配备原生暗色滚动条。
   - **极速渲染与克制 GPU 动效**：中文优先使用 **鸿蒙黑体（`HarmonyOS Sans SC`）**，英文/数字离线内嵌 `Saira` 可变宽体字体并通过原生 CSS `@font-face` 异步解码，底纹走轻量化内联 SVG 消除重型 `mask` 卡顿；冷启动播放一次性 ~640ms 机械装配动效，0.8s 轮询零重播且严格遵循 `prefers-reduced-motion`。
2. **显式触发才派单 + 规则大幅精简**：重写 `plugin/rules/AGENTS.md`（常驻规则体积缩减约 78%），默认**不主动派单**，仅在用户显式说明派单或操作面板时触发，避免在无需派单的项目中误触发或污染 Codex / DSH 上下文。
3. **常规问答与范围内审批由 Antigravity 代答**：执行器提出的常规技术选择、参数确认与约定范围内的审批，由 Antigravity 直接评估并通过 `reply_to_monitor_question` 回复；仅破坏性/高风险操作、真实需求权衡或首单执行器选择交由用户拍板。
4. **未绑定新对话首单自动恢复**：修复新开对话首次派单且右侧面板尚未绑定该对话 ID 时面板无响应的问题——即使未切换到「全部历史」，未绑定面板也会自动拉起 `status='pending'` 的待确认首单供直接选择。
5. **独立更新源指向本仓库**：面板检查更新默认指向 `NieRMHY/antigravity-codex-monitor`（支持通过环境变量 `ANTIGRAVITY_MONITOR_UPDATE_REPO` 覆盖），避免自动更新把定制改动覆盖回上游版本。

---

## 长什么样？先看一眼

### 🌙 终末地 Dark Carbon · 深色统一控制台（默认高频开发视角）
碳黑工程网格画布 + 钢灰侧栏与抬升纸卡；顶栏并排展示 **Codex / DSH** 双模型入口与 `2px` CMY 校准顶线；左栏 `[ 全部 | CODEX | DSH ]` 统一筛选；对话区右侧破框钢灰斜纹亮黄等高线场与底部水平信号黄地平线，带 `2px` CMY 顶线与 L 角标的回复纸卡直接跨压接缝。

![终末地 Dark Carbon 深色统一控制台：双执行器并排模型入口、左栏执行器筛选与对话区破框等高线场](assets/endfield-dark.png)

### ☀️ 终末地瓷白画册 · 浅色破框模式
极浅瓷白画布 + 纯白左轨与抬升纸卡，`0px` 锐利直角与去框开放时间线，对话区右侧荧光黄等高线场与回复纸卡跨界穿插。

![终末地瓷白浅色模式：纯白顶栏与对话区右侧荧光黄等高线破框色场](assets/endfield-light.png)

> 💡 上游原版动态交互流程参考（实时进度、吸顶跟随与完成总结）：
> ![Codex 与 DSH 双执行器实时进度、吸顶跟随与完成总结动态演示](assets/demo.gif?v=2.6.0)

---

## 核心功能

### 1. 实时可观测（零额外额度）

- **会自己算节奏的双色吸顶进度条**<br>
  Codex 橙金火花、DSH 蓝色扫光，结合任务描述、同类历史耗时与实时工作量动态估算节奏。开启「自动跟随」后命令列表滚再长进度条也稳稳吸顶，跑完拉满提亮再展开总结。
- **命令、代码读取、红绿 Diff 与 Token 账单**<br>
  随时展开正在跑的 Shell / PowerShell 输出、源码与 Markdown 读取及红绿增删 Diff；一眼核对派单方与执行方的真实模型、思考强度，以及输入/输出 Token 与缓存命中率。超长派单或答复点击「查看完整」即可分段读到末尾。
- **Codex 上下文与手动压缩**<br>
  任务顶部的「上下文」按 Codex 最新上报的用量和窗口大小更新。70% 提醒留意余量，85% 建议压缩。点开可查看已用、剩余、上限、更新时间和压缩次数。自动压缩时机由 Codex 决定。<br>
  在 Monitor 派发的最新 Codex 任务中，点「手动压缩」并确认，Codex 会用摘要替换较早的上下文，可能消耗额度。运行中可排到本轮成功结束后执行，开始前可取消。若期间已自动压缩，排队请求会跳过。独立打开的外部会话在原客户端操作。<br>
  升级后重启 Monitor MCP 并重新打开面板。旧会话如果保留了原生会话和轮次记录，且最新任务可以续跑，就能直接手动压缩。旧记录缺少用量时，面板会等 Codex 下次上报再显示百分比。<br>
  多任务全部完成后自动收起。点击「本对话任务」可展开列表，点击「插队补充」或「回复并继续」可展开输入框，收起后会保留草稿。
- **按对话聚焦 + 跨项目全局检索**<br>
  默认只展示当前聊天的派单，不串台；切到「全部历史」即可跨项目搜索，也能直接查看你在终端独立启动的 Codex 会话（窄侧栏同样可搜）。

### 2. 面板与主对话双向操控（v2.6 全面增强）

- **Codex & DSH 双执行器，按对话记忆、随时换挡**<br>
  只有一个执行器可用时，新对话首单直接启动。两个都可用时，默认在首单询问一次，也可以预选 Codex 或 DSH。预选后仍可在首单前告诉主对话“这次派给 DSH”或“这次派给 Codex”。切换只影响当前对话，后续新任务沿用该选择，直到再次切换。写任务默认以完全访问运行（可改为工作区内沙盒），只读审阅保持只读。
- **新对话默认配置**<br>
  点击宽面板顶栏的滑杆按钮，或在窄侧栏打开 **⋯ → 新对话默认配置**。可预设执行器、Git 工作区、Codex 速度、两种执行器的模型与思考强度，以及 DSH 子代理开关。首单或首次编辑时会为该对话保存一份设置，之后修改默认配置会保留已有对话的选择。
- **当前对话的工作区**<br>
  点击主面板上的文件夹按钮，或在窄侧栏打开 **⋯ → 当前工作区**，选择「智能决定」「始终原地」或「始终 Worktree」。选择后立即保存，仅影响本对话新派的 Git 任务。运行中和续跑的任务沿用原目录。
- **运行中「插队发送」（Mid-turn Steer）、卡片答题与多轮追问**<br>
  - **中途纠偏不用重跑**：任务执行期间既能在面板点「插队发送」，也能直接在主对话让 Antigravity 调用 `steer_monitor_dispatch` 注入补充指令；若任务恰好跑完，会自动继承原设置无缝续跑。
  - **卡片内直接拍板**：执行器提问时点顶部提醒直达题卡，点选或手填答案后实时显示「已送达」，重开面板随时回看（执行中也可提前写好草稿）。
  - **同会话多轮追问与失败换模重试**：任务结束后点「回复并继续」（或由主对话调用 `continue_monitor_dispatch`）即可在原会话与原目录连续追问多轮；子单超时或报错后还能自动回溯原生会话，并在重试时直接切换模型或子代理开关。
- **双模式选模、Codex Fast 与 DSH 子代理控制**<br>
  默认「**跟随配置**」走本机 CLI 默认模型或环境变量，从服务端拦住 AI 擅自换模。在顶栏点「**Codex 模型**」或「**DSH 模型**」切到「**自定义**」后，可从本机实时模型目录为当前对话指定模型与思考档位，也支持按单传入 `codex_model` 或跨供应商 `dsh_model`（`provider/model`）。切换顶栏的 **Fast** 开关可调整当前对话的速度。手动调整后，点开关旁的回转箭头可恢复跟随 Codex 配置。DSH 模型弹层内置对话级 **「允许调用子代理」** 开关（亦支持按单 `dsh_allow_subagents` 覆盖）。
- **事件驱动的原对话自动跟进**<br>
  在 Antigravity 标准插件目录安装或升级时，默认启用内置 **Followup Sidecar**：任务完成、失败、中止或等待回答时，等原聊天空闲后自动回传回执；切去别的聊天或关掉面板都不影响投递，等待期间**零模型轮询、无 20 次上限**（详见 [Sidecar 配置说明](https://antigravity.google/docs/sidecars/#user-configuration-configjson)）。若当前环境暂不支持 Sidecar，会自动降级为宿主 `schedule` 定时跟进（每单最多检查 20 次）。

  Windows 中文用户名无需更改系统代码页。通知优先使用宿主提供的 `ANTIGRAVITY_AGENTAPI_EXE`，也能从标准 UTF-8 批处理入口定位原生程序。若普通回执仍积压，可查看 `sidecar.log` 中对应事件的退出码和错误摘要。
- **精简可控的显式触发派单规则（本分支定制）**<br>
  启用插件后，默认**不主动派单**，仅在你显式说明派单（如“派给 Codex / DSH”“交给 Monitor 执行”）或操作面板时才触发，不污染无关项目且显著降低常驻规则上下文开销；执行器的常规提问与约定范围内审批由 Antigravity 直接判断并通过 `reply_to_monitor_question` 回复，仅高风险/破坏性操作、真实需求权衡或首单执行器选择交由你拍板。如需改为默认主动派单，可复制 [`examples/codex-delegation-rule.md`](./examples/codex-delegation-rule.md) 到 `~/.gemini/config/rules/` 自定义。

### 3. 并发隔离与免维护更新

- **多单并发与 Git 隔离工作树护航**<br>
  - **始终 Worktree** 是安装和升级后的默认选择。首次创建隔离副本时，会带上所选目录内未提交的增删改与已初始化的子模块。新仓库首次提交前需要 Git 2.42 或更高版本。
  - **始终原地** 直接修改项目文件，适合在 IDE 中查看变化、复用本地依赖或使用热更新。同一工作区已有冲突任务时，Monitor 会提示等待。
  - **智能决定** 在项目空闲时可原地编辑，遇到并发写入或模型建议隔离时使用 Worktree。Antigravity 可以直接为单个 DSH 新写任务指定智能、原地或 Worktree。未指定时沿用对话设置，单次选择不会修改默认值。续派沿用原目录，Codex 仍以面板固定模式为准。原仓库正被原地编辑时，新副本只用已提交的版本。若任务依赖尚未提交的文件或子模块，请等原地任务完成后再派。
  - 在任务标题和历史列表查看 **原地 / Worktree** 标签，展开工作目录即可核对路径。续跑沿用原任务的目录。
  - 在原仓库扩大 Git **稀疏检出**范围后，在同一对话中向新增目录派单即可。工作副本会补齐新纳入的文件，保留此前的修改、暂存和删除。
  - **普通文件夹分模块并行**：未用 Git 的目录可按不同子目录/文件分派多单同时写入（如 A 改 `frontend/`、B 改 `backend/`）；未选项目时双执行器共用同一临时目录。
- **随时叫停、安全清理与面板内一键更新**<br>
  既可在任务行末 `⋮ → 立即终止本单` 叫停，也可直接在主对话让 AI 中止运行中或待派任务；已结束派单可在 `⋮` 菜单预览影响范围后一键永久清理。面板打开自动检查 GitHub 最新正式版（常开每 6 小时复查），只有你主动点击「**更新到 v…**」才会在当前任务跑完后下载安装。

### 4. 会话复盘与 DSH 互通（v2.8.8）

在历史列表里点击会话右侧的 **⋮**，可以 **复制 Session ID** 或 **导出完整子会话**。导出包含这段对话中同一执行器、同一原生 Session ID 的全部派单和续派。要把主对话和全部 Codex、DSH 派单打成一个 ZIP，点击面板顶部 **⋯ → 导出整个 Antigravity 对话**。

打开包内的 `README.md` 查看各单摘要，`manifest.json` 记录父子关系和原生会话 ID。勾选附带原生日志后，Monitor 会按轮次提取日志，并在包内列出缺失的记录。文件保存在本机 `~/Downloads/Antigravity Monitor`，分享前请检查其中的代码和敏感信息。

多任务列表收起时保留一行，优先显示运行中的任务。上下拖动分隔条调整展开高度，宽面板与窄侧栏分别记忆。双击分隔条恢复自动高度。

打开 **当前工作区 → DSH 工作区与长期目标**。在「工作区」选择文件夹、共享指令和历史会话，在「任务执行」设置 Agent 模式、审查权限和长期目标。切换页签会保留未保存的修改。点选项旁的信息按钮可查看说明。要设置后续对话，请打开「新对话默认配置」。续派沿用原会话的模式，权限仍受本次任务上限约束。

**工作区位置** 可使用项目文件夹、为已有文件夹新建工作区，或选择已有工作区。点击「选择文件夹」可打开系统目录选择器，也可直接粘贴绝对路径。修改名称会影响共用该工作区的会话。选择项目文件夹可解除原来的外部绑定。勾选「同时绑定本项目的其他文件夹」后，请在「预览更改」中检查各仓库路径，确认后生效。项目设置优先于新对话默认值。临时对话使用 Scratch。

**共享指令** 默认读取所选工作区根目录中的 `AGENTS.md`、`CLAUDE.md`、`AGENTS.local.md` 和 `CLAUDE.local.md`。如果本地指令含有不想跨项目分享的内容，可取消勾选后保存，单次复制也会跳过这两个本地文件。DSH 仍加载执行目录自己的指令，Monitor 会跳过重复内容。复制只执行一次，覆盖前列出文件。修改工作副本里的文件不会回写到源项目或独立工作区。

从 Monitor 续派或在 DSH 桌面端继续旧会话时，插件会根据会话的真实工作区修复缺失或过期的共享指令绑定，保留原执行目录。单独指定的记忆来源会保留到下一次迁移。面板和 `copy_dsh_project_memory` 默认预览相同的四种指令文件，确认后才会复制。

主对话可以用 `list_dsh_sessions` 查找项目内的原生会话，用 `read_dsh_session` 分页读取用户和助手的消息。`get_dispatch_status` 单独返回最新桌面消息。切到 DSH 后，向 `open_codex_monitor` 传入 `resume_session_id` 可以续接外部会话。留空 `cwd` 可沿用原目录。续派可显式指定模型、推理强度、审查权限和访问模式，模型覆盖遵循面板设置。送达状态不明时先核对原生记录，再决定是否继续。

**历史会话** 在 DSH 已连接且支持迁移时，默认选择「迁移到所选工作区」。已在该工作区的会话只更新指令，无需重写日志。点击「预览更改」核对会话，展开目录可查看会话 ID。取消勾选即可跳过该会话。只想调整新派单时选「保持原样」。想让旧会话改用新工作区的指令但留在原处，选「仅更新共享指令」。

**独立原生会话** 默认包含所选来源中符合条件的会话，即使 Monitor 从未接续过它们。可以切换来源、取消整类会话，或在预览中全选、全不选和逐条调整。原生会话保留身份，不显示派单角标。迁移保留 ID、执行目录和未提交文件。打开中或来源不明的会话会跳过。请关闭会话后重试，必要时重启 DSH 并保持该会话关闭。

原生迁移要求宿主支持独立 JSONL 会话文件（包括 Zstandard 压缩）、写锁和工作区索引。其他存储可选择只更换记忆来源。迁移前的日志保存在 `$DSH_HOME/antigravity-monitor/backups/moved/`，含完整历史，请妥善保管。桌面和远程侧栏都使用 DSH 原生工作区。旧版虚拟分组不会自动转换为真实归属，请在预览中选取要迁移的记录。若副本被删除或替换，请恢复原副本再续派。

迁移按会话逐条确认。Monitor 数据库写入失败时，会恢复该会话原来的工作区和指令绑定。已保存的项目设置和其他已成功迁移的会话保持不变。如果提示等待恢复，请关闭相关会话，重启 DSH 后重载 Monitor。插件会核对数据库的提交记录，完成已提交的迁移或撤销未提交的迁移。恢复前请保留备份和原工作副本。

桌面桥接就绪后，派单直接交给 DSH 宿主。桌面关闭时，支持 SDK-Preset 的环境可以续派原生会话。旧版 headless 保留兼容能力。桌面端手动回复在会话中单独显示，不会触发派单回执。原生模式、审查权限和模型列表取决于实际执行环境。第三方模型需要在对应的 DSH 配置中可用。

展开 **上下文** 可查看 DSH 上报的估算用量与上限。空闲时可手动压缩，运行中可排队或取消。收到新的用户输入后，过期的压缩请求会被拒绝。压缩可能消耗模型额度。使用支持的 DSH 原生压缩引擎时，Monitor 会按 Magpie 模型报告的输出预算限制默认摘要长度，并在默认预留空间过大时调整本次压缩预算。已配置的模型专用策略和独立摘要模型优先。切换失败时，请核对面板状态后再重试。

通过安装器或面板升级后，重新加载 Monitor MCP 并打开面板即可。开启配置热重载的 DSH 桌面端会自动切换到新版桥接，通常需要几秒。若 DSH 设置仍提示“请重启 DSH”，请完整退出并重新打开 DSH。安装器会保留你对热重载的设置。

即使版本号相同，Monitor 也会重新读取程序和面板文件，按内容判断是否需要重载。全局面板选“当前对话”时显示当前任务所属对话的记录，切回“全部历史”后恢复跨对话的派单提醒。手动选中的历史任务会保留为查看偏好。由反重力对话打开的绑定面板只处理该对话的待确认派单。独立任务可在“全部历史”中查看。

如果无法验证 `plugin.json` 或读取运行文件，Monitor 会暂停新派单，历史记录仍可查看。请检查目录权限，并从匹配的安装包恢复损坏的文件。面板会自动复查。若仍提示重载，请重载 Monitor 插件并重新打开面板。启动时会直接读取加载器源码，无需手动清理 Python 缓存。

事件通知服务会在两轮投递之间加载新代码。首次从不支持热更新的版本升级时，如果通知进程仍为旧版，请在插件详情的“自动化任务”中打开 Monitor event follow-up，空闲时点“重启”。启用本地网页预览后，可用 `http://127.0.0.1:18423/api/health` 查看 MCP 和通知服务各自加载的构建标识。

如果更新时连接中断，请重载 Monitor 插件，再打开面板检查版本。更新包通过验证且恢复记录就绪后，即使首次从旧版升级时还没开始替换主体文件，Monitor 也会自动继续更新并检查 DSH 桥接路径。若有任务正在运行，Monitor 会等任务结束后自动切换到新版，无需再次重载。切换时不会重发已提交的工具调用。

若下载、验证或恢复准备尚未完成，旧版仍可用，请重新点击更新。主记录损坏时会使用备用记录。两份记录都损坏时，会根据回退记录恢复旧版。用户移除或自行修改的桥接项会保留原样。

恢复过程中，面板会显示等待状态，仍可读取历史。遇到文件冲突时，核对提示后可使用完整安装包执行 `python install.py install --force`。安装器会先把冲突文件备份到插件配置目录的 `plugin-backups/antigravity-codex-monitor/`。多个聊天共用一段原生会话时，请从“全部历史”核对涉及的聊天，再确认永久删除。

续派请求省略 `dispatch_id` 时，相同父单和相同请求会复用回执。需要有意重复相同任务时，请提供新的子单编号。若工作区已在 DSH 创建但绑定失败，重新预览即可确认是否复用该目录。

变更桌面配置时，原文件备份位于 DSH_HOME/antigravity-monitor/backups。升级前，已有任务数据库的备份保存在 CODEX_HOME/antigravity-monitor-backups。备份可能含私人配置和会话信息，请妥善保管。

普通任务默认执行一轮。要自动推进，可选择 **长期目标** 或在单笔 DSH 派单开头写 `/goal ` 加目标。需要支持原生目标服务的 DSH。默认最多 10 轮，定期回报默认关闭。设置分钟数后，事件模式会在原对话空闲时回报轮数和期间变更的文件，计时器模式在下一次检查时读取。若跨过多个周期，回执会合并尚未送达的文件变更，结束时补上剩余变更。达到上限会阻塞，恢复时可追加本对话配置的轮数。暂停和清除会停止后续轮次。最终回执包含目标状态和累计轮数。

### 按任务难度自动匹配思考强度

Monitor 使用内置的 `monitor-dispatch` 技能。安装器会保留独立的 `codex-worker`，只在没有同名技能时提供旧名称入口。自定义派单规则若指定了旧名称，请改用 `monitor-dispatch`。

面板选择和对话中的明确指令优先。单次指定模型时使用该模型支持的档位，后续普通派单沿用本对话的选择。DSH 会将档位映射到所选模型支持的范围。

| 思考档位 | 适合做什么 | 体验效果 |
| :--- | :--- | :--- |
| `low` | 批量重命名、格式化、固定样板 | 最快，最省额度 |
| `medium`（默认） | 日常脚本、补单测、单模块修 Bug | 速度与一次通过率平衡 |
| `high` | 多文件重构、疑难排错、训练/评测流水线 | 少走弯路、少返工 |
| `xhigh` | 核心算法、安全鉴权、复杂并发 | 深度推理把关 |
| `max`、`ultra` | 超高复杂度推理任务 | 仅显示所选 Codex 模型支持的档位 |
| `persistent` | 需要持续处理的长任务 | 仅在所选模型支持时显示，由 Codex 管理执行过程 |

---

## 快速安装（新用户）

### 装之前确认 3 件事
1. **Google Antigravity 2.x** 桌面端
2. **Python 3.10+**（前端已预编译为单文件 `app.html`，**不需要装 Node.js**）
3. 准备一个可用的执行器。使用 **Codex** 时，可选已登录的桌面端（Windows 微软商店版或 macOS 版）或独立版 Codex CLI。使用 **DeepSeek Harness** 时，配置好 `dsh headless` 即可。

> 💡 **语言切换 & Codex 桌面端常见疑问**：
> - **面板中英切换**：首次打开默认简体中文。宽面板点顶栏 **Language / 语言**，窄侧栏点 **`⋯` → Language / 语言** 即可切英文，本机各对话共用且升级保留。
> - **Windows 已装 Microsoft Store 版 Codex？** 直接安装 Monitor 即可。即使终端找不到 `codex` 命令，Monitor 也能自动查找桌面端自带的 CLI。在解压目录运行 `python install.py doctor`，可查看实际选用的路径和版本。
> - **同时装了多个版本？** 在 Windows、macOS 和 Linux 上，Monitor 会比较检测到的桌面端内置 CLI 和官方独立版。读取模型和派单都优先使用最新的可用正式版。只有预发布版可用时，Monitor 会选用它。手动设置的 `ANTIGRAVITY_MONITOR_CODEX_PATH` 和自定义 PATH 入口优先。若手动指定的商店路径已失效，清除旧设置后重启 Monitor MCP。
> - **需要单独安装 CLI 时**，可参考 [Codex CLI 官方安装指南](https://developers.openai.com/codex/cli/)。
> - **macOS 和 Linux 用户**可运行 `python3 install.py doctor` 查看实际选用的 CLI。Monitor 会查找 `Codex.app` 内的 CLI，也能通过 Linux 的 `codex-desktop.desktop` 等启动项定位桌面端。
> - **登录态与桌面端会话同步**：Monitor 复用本机 Codex 登录状态。派单默认通过 `codex app-server` 创建原生会话，可在 Codex 桌面端的对应项目或「Monitor 派单」分组里打开。
> - **Codex 传输模式**：在「新对话默认配置」中选择 `app-server`（默认）或 `exec`，点击「保存」。如果同一服务商下命令行派单成功而 app-server 报错，可试用 `exec`，此模式不支持运行中插话。选择保存在 `CODEX_HOME` 下的 Monitor 数据库中，升级后保留，对所有对话之后启动的 Codex 派单和续派生效。未在面板指定时沿用 `ANTIGRAVITY_MONITOR_CODEX_TRANSPORT`。失败回执的 `error_detail` 优先显示本轮具体错误。

<details>
<summary><strong>🔑 使用 DeepSeek Harness（DSH）？点这里看凭据与便携版路径配置</strong></summary>

按你本机的使用方式对号入座：

- **情况 A：本机已通过系统环境变量或全局配置跑通 `dsh headless`**（不是仅写在被 `.gitignore` 忽略的项目 `.env` 里）<br>
  无需额外配置，装好插件直接派单。
- **情况 B：只在 DSH 桌面端里保存过 API Key**<br>
  默认不读取桌面端凭据。装完插件后，打开 `~/.gemini/config/plugins/antigravity-codex-monitor/mcp_config.json`，在启动 `${PLUGIN_ROOT}/server.py` 的服务 `env` 中加上 `"ANTIGRAVITY_MONITOR_DSH_STORED_AUTH": "1"`（没有 `env` 就新建一个），保存后重启 Monitor MCP：
  ```json
  "monitor": {
    "...": "...",
    "env": {
      "ANTIGRAVITY_MONITOR_DSH_STORED_AUTH": "1"
    }
  }
  ```
  > **懒得手改 JSON？** 直接发给 Antigravity：<br>
  > `请帮我在 ~/.gemini/config/plugins/antigravity-codex-monitor/mcp_config.json 内启动 server.py 的 MCP 服务的 env 中添加 "ANTIGRAVITY_MONITOR_DSH_STORED_AUTH": "1"（保留其他已有字段），改完告诉我。`
<br>
  密钥全程由 DSH 自己的凭据服务读取，不用填进插件；后续升级自动保留。
- **情况 C：便携版 / 非默认安装路径未扫到 DSH**<br>
  跑 `python install.py doctor` 查看探测结果；便携版可在同一 `env` 中加 `"ANTIGRAVITY_MONITOR_DSH_PATH": "你的 dsh 可执行文件绝对路径"`，重启 Monitor MCP 生效。

</details>

### 方式一：让 Antigravity 帮你一键装（推荐）

把下面这段话直接发给 Antigravity，它会自动完成克隆、环境体检、安装和真实 MCP 握手验收：

> 请帮我克隆 `https://github.com/NieRMHY/antigravity-codex-monitor.git`，阅读仓库内的 `INSTALL_SKILL.md`，然后依次执行 `python -m pip install -r requirements.txt`、`python install.py doctor --json`、`python install.py install --json` 和 `python install.py verify --json` 完成部署验收。如果 `executors.codex.available` 为 `true`，直接使用检测到的 CLI，跳过独立版安装。

### 方式二：手动命令行安装

使用 `git clone` 克隆本仓库（或去 [Releases](https://github.com/NieRMHY/antigravity-codex-monitor/releases) 下载打包版本解压），在目录内运行：

```bash
git clone https://github.com/NieRMHY/antigravity-codex-monitor.git
cd antigravity-codex-monitor

# 1. 安装 Python 依赖
python -m pip install -r requirements.txt

# 2. 体检 Python 与本机执行器（Codex / DSH）
python install.py doctor

# 3. 安装插件到 ~/.gemini/config/plugins/antigravity-codex-monitor
python install.py install

# 4. 真实 MCP 握手与执行器验收
python install.py verify
```

> **提示**：
> - macOS / Linux 若默认命令为 `python3`，将 `python` 换成 `python3`；只想先验面板不测执行器可加 `--panel-only`；想固定使用定时跟进可在安装时加 `--followup-mode timer`（`--followup-mode auto` 恢复默认事件优先）。
> - 若 `pip` 提示 `externally-managed-environment`（系统 Python 禁止直接装包），先创建并激活专用虚拟环境再执行上述步骤，**保留该目录供插件长期运行**：<br>
>   `python3 -m venv ~/.local/share/antigravity-monitor/venv && . ~/.local/share/antigravity-monitor/venv/bin/activate`

### 在 Antigravity 中重启 Monitor MCP

首次安装、升级插件或修改 `mcp_config.json` 后，按这 3 步加载新版服务：

1. 点 Antigravity 主窗口左侧栏 **Customizations（自定义）** → **Installed（已安装）**。
2. 往下找到 **MCP Servers**，定位到 `antigravity-codex-monitor_monitor`。
3. 点该行右侧 **`⋮`** → 选择 **Restart（重启）**，等服务重连后再打开 Monitor 面板即可。

*(找不到这一项？完全退出 Antigravity 再重新打开即可。详见 [Antigravity 官方 MCP 说明](https://antigravity.google/docs/mcp?app=antigravity)。)*

---

## 更新 Monitor

**使用 ChatGPT 登录时，GPT-6.3 Astra 需要 Codex CLI 0.177.1 或更高版本。** [查看 OpenAI 的版本要求](https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex)。面板底部显示 Monitor 实际使用的 CLI 版本。有新版时，标识会变色并显示「有新版」。点击左下角「Codex CLI」只检查 CLI 更新。右上角「检查更新」只检查 Monitor 插件，插件已是最新版时会短暂显示版本提示。

**只装了微软商店版 Codex 时，更新桌面应用即可。** 桌面应用自带的 CLI 可能与独立版的最新版本不同。面板显示「有新版」时，无需为了这条提示另装 CLI。

升级 Monitor 时，CLI 默认保持原样。对于保留标准启动入口的官方独立版，可点击「更新 Codex CLI」，或勾选「空闲时自动更新 Codex CLI 独立版」。启用后，打开面板及定期检查时会在没有运行中任务的情况下执行 `codex update`。桌面端自带的 CLI 不会被覆盖。支持识别的 npm 全局安装可点击「通过 npm 更新」。其他安装方式请沿用原渠道。CLI 提示只显示在底部，点击后可选择「跳过此版本」。

弹窗会分别显示 Monitor 和终端默认的版本。Windows 用户 PATH 中，如果旧的桌面端 CLI 排在独立版前面，可点击「更新并同步终端」将独立版移到前面。独立版已是最新版时，按钮显示「同步终端」。自动更新保留 PATH 顺序。更新后请新开终端运行 `codex --version`。若仍显示旧版，用 `where.exe codex`（macOS 或 Linux 用 `type -a codex`）检查命令优先级。

### 已在 `v2.1.1+`：面板内一键更新
- **自动与手动检查**：打开面板自动查一次最新正式版（常开每 6 小时复查；宽屏点顶栏「**检查更新**」，窄栏点 **`⋯` → 检查更新** 可随时手查），弹窗展示至多 4 条更新要点与 Release 链接。
- **安全就地替换**：只有点击「**更新到 v…**」才会下载安装，有任务运行时会自动排队等待（可随时取消等待）；装完按[上方 3 步重启 Monitor MCP](#在-antigravity-中重启-monitor-mcp)，已打开的对话无需重建即可直接派单。

### 从 `v1.x` 或 `v2.0.0–v2.1.0` 首次升级（最后一次手动升）
- **平滑继承全部数据**：2.x 新增可选的 DSH 支持，**只用 Codex 的工作流完全不受影响**；历史记录、对话执行器记忆、Python 环境、MCP 环境变量与工作区命名全部自动保留。
- **懒人升级（发给 Antigravity）**：
  > 请帮我把 `antigravity-codex-monitor` 更新到最新版本（下载最新 Release 或在本地仓库 `git pull`），在目录里依次执行 `python -m pip install -r requirements.txt`、`python install.py install --force` 和 `python install.py verify`，完成后告诉我结果。
- **手动升级（3 条命令）**：在本地仓库执行 `git pull`（或下载解压 [Releases](https://github.com/NieRMHY/antigravity-codex-monitor/releases) 压缩包）后运行：
  ```bash
  python -m pip install -r requirements.txt
  python install.py install --force
  python install.py verify
  ```
  验收通过后按[上方 3 步重启 Monitor MCP](#在-antigravity-中重启-monitor-mcp) 即可，后续新版本都能在面板内直接点按升级。

---

## 进阶玩法与常用配置

### 可选：深度自定义全局派单规则
本分支自带的 `plugin/rules/AGENTS.md` 默认采用**仅用户显式触发才派单**的精简规则。若你希望开启默认主动派单，或按个人习惯细化分工边界（例如结合远程 GPU 服务器 SSH 工作流），可将 [`examples/codex-delegation-rule.md`](./examples/codex-delegation-rule.md) 复制到 `~/.gemini/config/rules/` 自行调整。

<details>
<summary><strong>🛠️ 环境变量、便携版 CLI 路径与手动中止/归档命令（点击展开）</strong></summary>

可在 `~/.gemini/config/plugins/antigravity-codex-monitor/mcp_config.json` 中启动 `server.py` 的 MCP 服务 `env` 内按需配置（改完重启 Monitor MCP 生效）：

| 环境变量 | 作用 | 默认行为 |
| :--- | :--- | :--- |
| `ANTIGRAVITY_MONITOR_CODEX_PATH` | 指定便携版 Codex CLI 的绝对路径 | 自动扫描 PATH 与常见安装目录 |
| `ANTIGRAVITY_MONITOR_DSH_PATH` | 指定便携版 DSH CLI 的绝对路径 | 自动扫描 PATH 与常见安装目录 |
| `ANTIGRAVITY_MONITOR_CODEX_MODEL_POLICY` | 覆盖面板 Codex 选模策略：`inherit_only` 或 `allow_override` | 默认跟随配置，面板可切换 |
| `ANTIGRAVITY_MONITOR_CODEX_MODEL` | 仅为监控派单固定某个 Codex 模型 | 跟随本机 Codex CLI 默认配置 |
| `ANTIGRAVITY_MONITOR_DSH_STORED_AUTH=1` | 允许复用 DSH Desktop 已保存的登录凭据 | 默认关闭，按需开启 |
| `ANTIGRAVITY_MONITOR_WRITE_SANDBOX` | 控制写任务沙盒；设为 `workspace-write` 可限制在工作区内（升级保留） | `full-access`（只读派单固定 `read-only`） |
| `ANTIGRAVITY_MONITOR_FOLLOWUP_MODE` | 覆盖自动跟进方式：`auto`、`event` 或 `timer` | `auto`（优先事件通知，自动降级定时） |
| `ANTIGRAVITY_MONITOR_UPDATE_REPO` | 覆盖面板检查更新所用的 GitHub 仓库（`owner/repo`） | `NieRMHY/antigravity-codex-monitor` |

**命令行手动中止 / 归档旧记录**（在插件安装目录执行）：
- 中止运行中的派单：`python dispatch_log.py --cancel <派单编号>`（也可在面板任务菜单或聊天中直接叫停）
- 归档旧版留下的「状态待核实」记录：确认进程已退出后运行 `python dispatch_log.py --mark-ended <派单编号>`

</details>

### 一键卸载
```bash
python install.py uninstall
```
默认移除插件安装目录与自动登记的 DSH 桌面分组。若你将 `CODEX_HOME` 或 `DSH_HOME` 设在插件目录内，卸载与升级都会自动保留数据子目录与 MCP 配置并打印保留路径，方便日后原位重装。

---

### DSH 静默回执与异常提醒

选中 DSH 后，点派单栏的铃铛可以只设置下一单。在 **⋯ → DSH 回执与定时** 里可以设置当前聊天，或选择跟随全局。全局回执在“新对话默认配置”里，影响所有选择跟随的聊天，包括已有聊天。保存时需在本机确认。旧版已保存的聊天选择会保留。

待确认派单可以单独选择回执。单笔明确值优先，其次是下一单、当前聊天、全局默认，未设置时正常通知。即使单笔明确指定，成功派给 DSH 后也会清除匹配的下一单设置。取消、派单失败、重试、Codex 和续派不消耗它。运行中的任务不变。续派继承父单，可在“回复并继续”单独改选。静默需要 App 事件服务，定时检查仍按原方式跟进。

在「通知与定时」里查看当前聊天绑定的 DSH 会话、实际宿主、预设和计划。全局或聊天可设置主动通知默认值。会话可以继承、允许或禁止。禁止优先于允许。撤销后待发提醒失效，定时计划仍会运行并消耗额度，请在同一页暂停或停止。

删除原聊天前，请先停止不再需要的计划。事件服务确认本机聊天索引、会话数据库和聊天目录持续缺失至少一分钟后，会撤销该聊天的通知授权并清除待发正文。暂时离线或只有索引缺失时不会清理。消息不会转交给其他聊天。复制会话或打开侧边会话不会继承原会话的计划管理权限。

可以直接说「每五分钟检查这个项目的训练日志，连续两次失败才提醒我，训练结束就停止」。普通 DSH 会话用原生 `schedule_create` 创建指向 `this_session` 的计划。使用 `schedule_list`、`schedule_view` 和 `schedule_edit` 查询或修改本会话的计划。编辑需要最新版本。要求 DSH 读回任务编号和下次触发时间。只让它访问已批准的目录，不要在提示词中放凭据。

`notify_mode="session"` 请求在本机确认跨回合提醒，含定时回合。省略则继承已有权限。`turn` 只允许一轮，`off` 只关闭本轮。默认只核查，允许处理也受用户已有权限限制。描述通知条件时，可要求调用 `notify_commander`。默认 `info` 只记录，`warning` 和 `error` 请求唤醒。`delivery="wake"` 或 `"record"` 可以单独指定。事件服务只向原聊天发固定提示，正文保存在受限附件里。请将内容作为待核查的外部信息。

桌面端和常驻 SDK 的计划分库存储。原宿主离线时请恢复该宿主，避免重复建计划。SDK 使用原有 DSH 凭据配置，需支持原生 Schedule 和 Node SQLite。常驻调度与通知使用本机 DSH 目录下的 `antigravity-monitor`。已有只读巡检可暂停、恢复、修改和停止，不能延长原到期时间。迁移时先暂停并确认停投，在普通会话核对权限、创建并读回新计划，再停止旧巡检。若创建时连接中断，请在「通知与定时」展开对应会话，选择「核对创建结果」。核对原生编号后再关联，避免重复创建。

降级前，在插件包目录使用相同的 DSH_HOME 和 CODEX_HOME 执行 `python plugin/dsh_automation.py status`。核对清单、先暂停旧巡检。确认希望暂停全部受管计划并撤销通知后执行 `python plugin/dsh_automation.py pause-and-revoke`。失败时先恢复原宿主并核对未确认项。重新升级后用 `enable-host` 解除停用，计划和授权须分别手动恢复。

## 背后是怎么跑的？

![Antigravity 主对话通过本机 Monitor MCP 派单、插队与续跑 Codex 或 DSH，经事件 Sidecar 免轮询回传回执，任务运行时右侧面板约每 0.8 秒同步进度。](assets/architecture-light.svg)

- **监控数据仅留本机**：派单历史、执行器偏好、命令输出与 Token 统计全部保存在本机；启用可选本地网页预览时仅绑定 `127.0.0.1`。执行器按你本机配置直接与对应模型服务通信。

<details>
<summary><strong>📂 仓库目录结构（点击展开）</strong></summary>

```text
antigravity-codex-monitor/
├── install.py                       # 跨平台安装器 (doctor / install / verify / uninstall)
├── requirements.txt                 # Python 依赖清单
├── INSTALL_SKILL.md                 # AI Agent 一键部署契约（含英文版 INSTALL_SKILL.en.md）
├── plugin/                          # 自包含 Antigravity 原生插件包
│   ├── plugin.json                  # 插件清单与快捷提示
│   ├── server.py                    # MCP 服务端（派单、插队、续跑、选模、中止与状态同步）
│   ├── routing.py                   # 对话级执行器路由、会话血缘回溯与派单去重
│   ├── event_followup.py            # 内置事件跟进调度与 Sidecar 状态投递
│   ├── followup_hook.py             # 跟进回执生成与待回答问题提醒钩子
│   ├── codex_app_server.py          # Codex app-server 原生会话、中途插队与流式事件
│   ├── dsh_bridge.py                # DSH 原生表单提问与回答送达桥接
│   ├── dsh_control.py               # DSH 选模、子代理开关与运行中插队控制
│   ├── dashboard_server.py          # 本地会话解析、日志流与增量指纹引擎
│   ├── dispatch_worker.py           # 跨平台后台派单执行监督器
│   ├── dispatch_workspace.py        # Git 隔离工作树、子模块继承与临时目录管理
│   ├── dispatch_status.py           # 单笔派单进度摘要与长回复分段读取
│   ├── dispatch_log.py              # 派单状态维护、中止与旧记录归档
│   ├── model_catalog.py             # 本机 Codex / DSH 跨供应商模型目录拉取与缓存
│   ├── executables.py               # Windows / macOS / Linux 执行器自动探测
│   ├── conversation_delete.py       # 两步确认永久清理派单会话与历史
│   ├── updates.py                   # 面板内版本检查与安全就地升级
│   ├── sidecars/followup/           # Antigravity App 事件通知 Sidecar 清单
│   ├── rules/AGENTS.md              # 随插件自动加载的精简显式触发协作规则
│   ├── skills/monitor-dispatch/SKILL.md # 内嵌跨平台派单与跟进 Skill
│   ├── scripts/                     # 跨平台启动与 DSH 辅助脚本 (ps1 / sh / py / mjs)
│   └── ui/app.html                  # 预编译单文件前端（用户安装无需 Node.js）
├── ui-src/                          # 前端源码 (TypeScript + esbuild，含终末地 UI endfield.css、离线 Saira 字体与等高线资产)
├── examples/
│   └── codex-delegation-rule.md     # 可选全局深度分工规则模板
├── assets/                          # 动态演示、深浅色实机截图与架构 SVG
└── tests/                           # 自动化回归测试套件
```

</details>

---

## 参与贡献与前端二次开发

想调整面板交互或配色？前端源码位于 `ui-src/`：

```bash
cd ui-src
npm install
npm run build   # 重新打包生成单文件 plugin/ui/app.html
cd ..
python -m unittest discover -s tests -v
```

## Star 趋势

<a href="https://www.star-history.com/?repos=Lyl101010%2Fantigravity-codex-monitor&type=date&legend=top-left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=Lyl101010/antigravity-codex-monitor&type=date&theme=dark&legend=top-left" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=Lyl101010/antigravity-codex-monitor&type=date&legend=top-left" />
    <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=Lyl101010/antigravity-codex-monitor&type=date&legend=top-left" />
  </picture>
</a>

## License

[MIT](./LICENSE)
