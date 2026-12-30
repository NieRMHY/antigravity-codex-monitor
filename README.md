# Antigravity Codex Monitor

> [!NOTE]
> **项目出处说明**：本仓库基于原作者 [@Lyl101010](https://github.com/Lyl101010) 的开源项目 [Lyl101010/antigravity-codex-monitor](https://github.com/Lyl101010/antigravity-codex-monitor)（MIT License，当前合入基线 `v2.8.15`）独立拉取并做二次开发与定制维护，后续视上游进展按需合并更新。原项目的版权与致谢归原作者所有，详见 [LICENSE](./LICENSE)。

**简体中文** · [English](./README.en.md) · [🎮 在线交互试玩（免安装）](https://lyl101010.github.io/antigravity-codex-monitor/)

[![Version](https://img.shields.io/badge/version-2.8.15-3D6470.svg)](https://github.com/NieRMHY/antigravity-codex-monitor/releases)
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
[![已收录至 Awesome Codex CLI](https://img.shields.io/badge/Awesome-Codex%20CLI-FC60A8?logo=awesomelists&logoColor=white)](https://github.com/RoggeOhta/awesome-codex-cli#monitoring--analytics)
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

在完整保留上游 `v2.8.15` 全部功能的前提下，本仓库做了 4 项面向日常开发的深度定制：

1. **终末地风（Endfield UI）双执行器统一控制台（已全面适配 `v2.8.15` 新界面）**：
   - **双执行器统一同屏 + 2 行瘦身顶栏**：顶栏精简为紧凑 2 行，并排展示 **Codex 模型** 与 **DSH 模型** 入口（低频的检查更新/语言/主题切换收纳进 `⋯` 菜单）；左侧栏支持 `[◧]` 一键折叠展开、默认混合展示双执行器任务并内置 `[ 全部 | CODEX | DSH ]` 筛选条与 `3px` 语义色左轨；Codex 额度按钮移至底栏居中（向上展开不挤顶栏）；切换 `[Codex / DSH]` 不再整页跳色换肤。
   - **深色 Dark Carbon & 浅色瓷白双模式 + 对称玻璃框透传**：深色模式采用碳黑画布、三阶钢灰卡片、半透明回复纸卡（透出右侧暗石板斜纹 **CAD 稀疏双权断弧底纹** 与 `SEC-02 // CARBON` 悬臂顶帽），并全面适配 `v2.8.15` 新增的 `dialog.pv` 面板视图、工具加载诊断弹窗、底部子代理停靠栏（`#branch-dock`）、DSH 审批与目标历史时间线；浅色模式采用纯白瓷面 + 荧光黄等高线破框色场。
   - **极速渲染与克制 GPU 动效**：中文优先使用 **鸿蒙黑体（`HarmonyOS Sans SC`）**，英文/数字离线内嵌 `Saira` 可变宽体字体并通过原生 CSS `@font-face` 异步解码，底纹走轻量化内联 SVG；冷启动播放一次性 ~640ms 机械装配动效，轮询零重播且严格遵循 `prefers-reduced-motion`。
2. **完整兼容官方派单策略与个人规则体系**：同步上游 `v2.8.15` 原生 `rules/AGENTS.md` 与「新对话默认配置 → 派单策略（仅点名派单）」开关及 `rules/AGENTS.local.md` 个人规则机制；常规事件回执与提问处理兼容官方 DSH 委托授权及个人规则。
3. **未绑定新对话首单自动恢复**：修复新开对话首次派单且右侧面板尚未绑定该对话 ID 时面板无响应的问题——即使未切换到「全部历史」，未绑定面板也会自动拉起 `status='pending'` 的待确认首单供直接选择。
4. **独立更新源指向本仓库**：面板检查更新默认指向 `NieRMHY/antigravity-codex-monitor`（支持通过环境变量 `ANTIGRAVITY_MONITOR_UPDATE_REPO` 覆盖），避免自动更新把定制改动覆盖回上游版本。

---

## v2.8.15（上游同步）

### 查询会话和工具错误

反重力主聊天和派出的 Codex、DSH 都可以调用 `read_session`。不传参数时查询当前聊天及其活跃派单，显示可见对话、工具名、关键参数与错误摘要。只看一笔任务的进度、待答问题或最终回复，继续用 `get_dispatch_status`。

在「更多操作 → 会话查询权限」中分别为主聊天和派单设置范围。可以指定项目目录、开放全部本地会话或撤销权限。完整工具输出和子代理记录需分别允许，再在请求中设置 `detail="full"`、`include_subagents=true`。传入 `include_thinking=true` 可读取来源明确公开的思考摘要，事件类型为 `thinking_summary`。支持 Codex 的结构化 `summary_text`，以及反重力和 DSH 明确标记为公开或用户可见的摘要块。每个会话分别标明 `available`、`unsupported` 或 `unavailable`。可读取的记录中均没有公开摘要时返回 `thinking_unsupported`。隐藏推理和内部提示不会返回。历史日志可能含有敏感内容，仅作为数据阅读。

派单巡检同一聊天中的其他任务可以传入 `{"exclude_self":true,"exclude_parent":true}`。可按 `executor`、`project`、`conversation_id` 和 `session_ids` 筛选，或按 `exclude_conversation_ids`、`exclude_session_ids` 排除。时间窗从 `since` 开始，到 `until` 之前，使用带时区的 ISO 时间。事件时间为 Unix 毫秒。默认每页 100 条、32,000 字符。用相同条件和新的 `cursor` 续读，顶层或单会话的 `next_cursor` 均可使用。增量模式读完后保留检查点，`range="full"` 读完首轮快照后结束。单个 DSH 会话也可从原生 `seq` 之后读取。游标过期或提示 `resync_required` 时去掉游标，缩小时间窗重读。缺少可靠轮次边界的记录会标明 `ambiguous_turn`。

旧工具 `read_dsh_session` 已替换。重载插件并刷新宿主工具清单，历史文件保持原样。读取指定 DSH 历史消息可用 `{"executor":"dsh","session_ids":["session-…"],"active_only":false,"detail":"messages"}`，从第一页开始，不沿用原来的 `offset`。旧配置中的加载偏好和禁用项随名称迁移。

默认预加载派单和续接，其余 15 项工具按需调用。宿主找不到工具时，可在「更多 → 工具加载与恢复」核对工具名单。

本对话每页显示 50 笔，顶部卡片、侧栏和弹窗共用页码。新派单按首次创建时间置顶。续派、定时唤醒和任务完成时保留原有顺序，续派只增加轮数。点「展开本页」浏览卡片，点「定位当前任务」返回正在阅读的记录。深页出现更新提示时，可以继续阅读或查看最新列表。全部历史每页 15 笔，搜索结果单独计数。

长派单点一次即可查看全文，收起后回到预览。DSH 每轮旁边会显示当时记录的「静默回执」或「正常回执」。旧记录缺少策略时留空。静默回执只适用于普通成功结果，问题和失败仍会提醒。

实验性的精简终态回执默认关闭。在 `CODEX_HOME` 下新建 `monitor-brief.flag`，写入 `1` 即可开启。写入任务的回复超过 2300 字符、只读任务超过 4000 字符时，回执保留首尾，全文另存。遇到待答问题、全文保存失败或版本不一致时使用标准回执。感谢 [@gxxc](https://github.com/gxxc) 贡献 [#132](https://github.com/Lyl101010/antigravity-codex-monitor/pull/132)。

## v2.8.14

针对 [#124](https://github.com/Lyl101010/antigravity-codex-monitor/issues/124)，中止 DSH 派单时会核对本次执行启动的子代理。父回合先结束时也会继续跟踪子代理。看到「中止未确认」时，先检查原 DSH 宿主，暂时不要让另一条任务接手写入。

首单完成后，仍可在原聊天要求「只中止本轮」「只暂停指定计划」或「暂停计划并中止当前轮」。只中止本轮会保留下次触发。多个计划共用一轮或混有用户消息时，可先单独暂停指定计划。三种操作都保留计划记录。

回执服务会在宿主保持运行时尝试恢复监听，并分开处理不同聊天的发送。同一聊天按顺序处理，投递结果不明时先核对宿主日志。续接等待上限为 120 秒，未识别的排队消息会保留。升级后请重载 Monitor 和已打开的 DSH 桌面桥，常驻 SDK 请在任务结束后重启。

[#125](https://github.com/Lyl101010/antigravity-codex-monitor/issues/125) 在「新对话默认配置」中新增「Codex 派单成功后自动标为已读」，默认关闭。开启并保存后，所有对话之后通过 `app-server` 启动的新派单和续派都适用。仅当本轮成功且只有本轮结果未读时，Monitor 才会标为已读。已有未读、手动标记、失败和中止都会保留提醒。切换到 `exec` 或使用不支持此功能的 CLI 时会自动跳过。

## v2.8.13

点面板顶部标题即可切换本对话任务和全部历史。历史按项目、管理对话和任务分组。打开时先读列表，选中后加载详情。子代理入口固定在底部，完成后可查看只读记录。

两个聊天都保存「始终原地」后，可以在同一 Git 目录并行写不同文件。互相提醒时，给监视任务指定目标派单 ID 和提醒条件即可。Codex 和 DSH 都能使用 `notify_dispatch`。普通提醒只发一跳，纯提醒续接成功时静默。严重异常请另行约定汇报对象。权限、审批和接管仍由原有流程控制。

同一聊天忙碌期间积压的终态回执会在空闲后合并送达。单笔结果仍可查，已确认的错误和主动中止留档，问题与审批单独处理。首次并发派单会共用 DSH SDK 启动过程。

## v2.8.12 有哪些变化？

**子代理卡住时，可以直接找它。** 在派单详情里点「子代理」，就能逐个查看进度，给正在工作的 DSH 子代理或 Codex app-server 子线程插话。Codex 的 `exec` 模式支持查看记录。

同一项目里，可以让 Codex 和 DSH **并行修改不同文件**，也可以让它们各用一份独立工作树。开启「项目内通信」后，负责评审的聊天能把结论直接发给负责实现的聊天。对方忙时，消息会排队。

想自己决定什么时候派单？在「新对话默认配置 → 派单策略」选择 **仅点名派单**，保存后重载 Monitor 并新建对话。DSH 的普通提问也能单独委托反重力代答，默认仍由你回答。

感谢 [@Henghada](https://github.com/Henghada) 提供并行派单、子代理和 DSH 的实测反馈，感谢 [@luo1999-alter](https://github.com/luo1999-alter) 提出保留个人规则和切换派单策略的建议。查看[完整更新日志与升级说明](https://github.com/Lyl101010/antigravity-codex-monitor/releases/tag/v2.8.12)。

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
  点击宽面板顶栏的滑杆按钮，或在窄侧栏打开 **⋯ → 新对话默认配置**。可设置派单策略、默认执行器、Git 工作区、Codex 速度、两种执行器的模型与思考强度，以及 DSH 子代理开关。首单或首次编辑时会为该对话保存一份设置，之后修改默认配置会保留已有对话的选择。
- **当前对话的工作区**<br>
  点击主面板上的文件夹按钮，或在窄侧栏打开 **⋯ → 当前工作区**，选择「智能决定」「始终原地」或「始终 Worktree」。选择后立即保存，仅影响本对话新派的 Git 任务。运行中和续跑的任务沿用原目录。
- **运行中「插队发送」（Mid-turn Steer）、卡片答题与多轮追问**<br>
  - **中途纠偏不用重跑**：任务执行期间既能在面板点「插队发送」，也能直接在主对话让 Antigravity 调用 `steer_monitor_dispatch` 注入补充指令；若任务恰好跑完，会自动继承原设置无缝续跑。
  - **卡片内直接拍板**：执行器提问时点顶部提醒直达题卡，点选或手填答案后实时显示「已送达」，重开面板随时回看（执行中也可提前写好草稿）。
  - **同会话多轮追问与失败换模重试**：任务结束后点「回复并继续」（或由主对话调用 `continue_monitor_dispatch`）即可在原会话与原目录连续追问多轮；子单超时或报错后还能自动回溯原生会话，并在重试时直接切换模型或子代理开关。
- **双模式选模、Codex Fast 与 DSH 子代理控制**<br>
  默认「**跟随配置**」使用本机 CLI 或环境变量中的模型。派单或续派时明确指定 `codex_model` 或 `dsh_model`（含 `provider/model`），会自动为发起对话开启对应的「**自定义**」，指定的型号只用于这一单。省略时沿用面板默认值。可在顶栏「**Codex 模型**」或「**DSH 模型**」中保存常用型号与思考档位。切换顶栏的 **Fast** 开关可调整当前对话的速度。手动调整后，点开关旁的回转箭头可恢复跟随 Codex 配置。DSH 模型弹层内置对话级 **「允许调用子代理」** 开关（亦支持按单 `dsh_allow_subagents` 覆盖）。

  允许调用子代理时，如果 DSH 的 `headless` 或 `sdk-preset` 没有自行设置子代理模型白名单，Monitor 会在派单时读取桌面端已启用的白名单。已有设置（包括明确关闭）优先。Monitor 不会把白名单写回配置文件。
- **事件驱动的原对话自动跟进**<br>
  在 Antigravity 标准插件目录安装或升级时，默认启用内置 **Followup Sidecar**：任务完成、失败、中止或等待回答时，等原聊天空闲后自动回传回执；切去别的聊天或关掉面板都不影响投递，等待期间**零模型轮询、无 20 次上限**（详见 [Sidecar 配置说明](https://antigravity.google/docs/sidecars/#user-configuration-configjson)）。若当前环境暂不支持 Sidecar，会自动降级为宿主 `schedule` 定时跟进（每单最多检查 20 次）。

  Windows 中文用户名无需更改系统代码页。通知优先使用宿主提供的 `ANTIGRAVITY_AGENTAPI_EXE`，也能从标准 UTF-8 批处理入口定位原生程序。若普通回执仍积压，可查看 `sidecar.log` 中对应事件的退出码和错误摘要。
- **选择何时派单与个人规则**<br>
  支持在 **新对话默认配置 → 派单策略** 切换「主动派单」或「仅点名派单」（保存后重载 Monitor 并新建对话生效），也可在插件目录的 `rules/AGENTS.local.md` 编写个人派单与提问处理规则（升级和重装自动保留）。两种模式都尊重「直接改」「只讲方案」或「暂停」等明确要求。

### 3. 并发隔离与免维护更新

- **多单并发与 Git 隔离工作树护航**<br>
  - **始终 Worktree** 是安装和升级后的默认选择。首次创建隔离副本时，会带上所选目录内未提交的增删改与已初始化的子模块。新仓库首次提交前需要 Git 2.42 或更高版本。
  - **始终原地** 直接修改项目文件。两个聊天要同时写入同一 Git 原目录，双方都须保存该选项或沿用已保存的全局原地设置。单次原地选择只对该单生效。已有任务在原地写入时，Monitor 会提醒你，并允许新任务并行写入。先结束的原地写任务也可在原目录续派，无需等其他会话结束。请让各任务分别修改不同的文件。展开目录可核对已有写入者、冲突和实际路径。Monitor 不合并同一文件上的改动。
  - 使用「始终原地」或「始终 Worktree」时，Codex 和 DSH 可以在同一聊天或不同聊天中并行读写，普通文件夹也适用。审查正在修改的文件时，保留 `read-only`，并核对实际目录。要查看某笔任务的工作树，请指定该工作树路径。读到的内容可能还在变化。
  - 每个托管工作树默认同时只允许一个写任务。在「当前工作区 → 高级设置 · 共享写入」中开启「允许同一 Worktree 并行写入」后，指定同一已有工作树或续接到该工作树的不同会话可以并行写入。跨对话共享需要双方开启。请分开编辑文件，避免覆盖修改或引发 Git 暂存区冲突。关闭后已获准的任务继续运行。从原项目并发新派写任务仍会分配独立工作树。只读评审可同时查看已有工作树，不会从原项目补拷文件或更新子模块。
  - **智能决定** 空闲时原地写，有占用时使用独立工作树。Codex 与 DSH 的新写任务均可单独指定模式，省略时沿用聊天设置。从固定工作树改为原地需确认。源目录正在写入时，新工作树只读已提交版本。需要未提交内容时请等原地写入结束。
  - 永久删除最后一条相关历史时，Monitor 会尝试清理并行派单额外创建的独立工作树。固定工作树、仍有任务或计划使用的目录，以及有改动、新文件（包括 Git 忽略的文件）或本地提交的工作树都会保留。
  - 清理前，Monitor 会核对当前配置下的 Codex 会话（含已归档会话）和 DSH 原生会话，包括在 Monitor 之外开启的会话。只要会话记录指向工作树或其子目录，或者历史记录无法核实、检查超时或中途发生变化，就保留该工作树。
  - 在「新工作树」中选择「改用外置目录」可切换新任务的位置。要带上原工作树的改动，选择「复制并供新单使用」。已有会话、续派和定时计划沿用原目录。
  - 如果复制中断，未登记的副本会留在原处，新任务不会使用它。选择「重新复制」会从原工作树复制最新内容到新目录。如果你已在残留副本里修改文件，请先核对这些改动。

有可核实的子代理时，可在派单下切换到「子代理」查看任务与公开记录。DSH 活跃子代理可选择本轮插话或下轮投递。Codex app-server 仅向匹配的活动子线程插话，exec 仅供查看。收件确认表示目标已接收，执行结果另行显示。确认不明时先核对历史。可在插件目录运行 `python dispatch_children.py <对话ID> <派单ID>` 查询。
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

当前聊天已选 DSH 时，可用按需工具 `open_codex_monitor_batch` 一次提交 1 至 50 笔相互独立的普通新任务，请求上限为 1 MiB。传入 `conversation_id`、唯一的 `batch_id` 和 `tasks` 数组。每项单独指定 `dispatch_id`、`prompt`、实际目录 `cwd` 和 `mode`。原地并行写入时给每笔任务分配不同文件。Goal、续接和需要确认的工作区例外走单笔流程。

批量回执按输入顺序列出登记结果和每笔的跟进方式。面板区分等待启动、正在启动和执行中，各张运行卡片会持续更新。丢失回执时用原编号查状态，或用完全相同的批次核对。只修正未登记的项目，用新的批次编号提交。已登记或投递情况未明的项目不要换号重发。旧宿主需要完整单笔面板时，可在 MCP 环境中设置 `ANTIGRAVITY_MONITOR_FULL_DISPATCH_STATE=1`。设置 `ANTIGRAVITY_MONITOR_DISABLE_BATCH=1` 可暂停受理新批次，已登记项仍可恢复和核对。`ANTIGRAVITY_MONITOR_FULL_LIVE_ROWS=1` 可恢复逐张读取可见运行卡片。

在面板「更多操作」中选择「续接原生会话」，也可以用 `list_dsh_sessions` 或 `list_codex_sessions` 查找项目内的主会话。`read_session` 可分页读取授权范围内的会话，`get_dispatch_status` 单独返回最新桌面消息。给 `open_codex_monitor` 传入 `resume_session_id` 时请省略 `cwd` 或使用原目录。首次绑定无需弹窗，原有目录检查和操作审批继续生效。送达状态不明时先核对原生记录。

已由 Monitor 管理的 DSH 会话可以跨项目明确续接，须核对原生 ID 与实际目录。首次导入、Codex 与项目内会话列表仍按原范围检查。项目未绑定文件夹时，新聊天也能直接续接，Monitor 会核对双方的项目 ID 和原生会话的实际工作目录。在独立浏览器面板中续接原生会话时，可选择同项目中尚未派过单的聊天。标题行显示归属和发起聊天的标题与短 ID，悬停可核对完整 ID。跨对话续派时，在「接收对话」中选「继承父单」保留原归属，或选「其他对话」指定发起对话或同项目的另一对话。`open_codex_monitor` 和 `continue_monitor_dispatch` 的 `ownership` 默认是 `switch`，本次回执和后续通知交给发起对话。传 `keep` 则仍交给原对话。已产生的回执和排队的通知保留原收件人。接管方新增授权不会取消旧提醒，原授权撤销时停止投递。

普通 DSH 续派撞上定时回合时，Monitor 在同一会话最多等待 120 秒。到期仍忙会提示未提交。提交后的结果不明时请核实历史，不要直接重发。

### 个人派单规则

「仅点名派单」下，说「帮我写个脚本」由反重力直接处理，说「请让 DSH 写个脚本」则派给 DSH。默认执行器只决定需要派单时用谁。切换策略不会中断已有任务。

面板用插件目录中的 `rules/monitor-on-demand.md` 保存「仅点名派单」。切回「主动派单」时只移除面板生成的规则。如果该文件被手动修改，面板会提示检查并保留原文。

需要更细的分工时，可在插件安装目录新建 `rules/AGENTS.local.md`。用户当前指令优先，其次是已启用的个人规则，最后是面板策略。切换策略不会改写个人规则。升级和覆盖重装会保留两份文件。修改后重新加载 Monitor，再新建对话。

```markdown
---
trigger: always_on
---
默认由 Antigravity 直接完成常规任务。仅当我明确指定 Codex 或 DSH 时，才通过 Monitor 派单。
```

续接 Codex 前请先退出持有该会话的其他 CLI，包括停在输入提示符的终端。Monitor 会提示近期写入的记录，无法锁住外部 Codex 进程。DSH 仍有宿主忙碌检查。同一原生会话一次只允许一笔任务执行。复制工作树快照期间，Monitor 会保护源目录。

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

普通任务默认执行一轮。要自动推进，可选择 **长期目标** 或在单笔 DSH 派单开头写 `/goal ` 加目标。需要支持原生目标服务的 DSH。默认最多 10 轮，进度记录默认关闭。设置间隔后，Monitor 会按时保存轮数和文件变更，原对话不会因此被唤醒。选择静默回执时，Goal 仍沿用已有的主动通知权限。达到上限会阻塞，恢复时可追加本对话配置的轮数。暂停和清除会停止后续轮次。最终回执包含目标状态和累计轮数。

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
```

在安装目录中运行以下命令。

```bash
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

### 工具消失或参数报错

v2.8.15 默认预加载派单 `open_codex_monitor` 和续接 `continue_monitor_dispatch`，其余 15 项按需加载。32 项面板操作仍只供面板使用。从 v2.8.13 或 v2.8.14 升级时，完全匹配旧版全开默认值的配置会迁移一次。若要保留全开，请在安装命令中加 `--keep-tool-loading`。混合设置和已有禁用限制会保留。

派单和续接保留全部参数，缩短了说明，并省去重复的参数标题。可选枚举直接列出字符串选项，沿用默认值时省略对应字段。即使 MCP 页显示已登记 49 项，宿主也可能因工具总占用超出预算而裁掉派单和续接。

找不到工具或宿主提示未启用时，先停下该操作。可在「更多 → 工具加载与恢复」查看本地名单并复制命令。即使面板打不开，也可以直接在解压的 v2.8.15 安装包目录中检查。

```sh
python install.py doctor --host
python install.py tools --mode recommended
python install.py tools --mode lazy
python install.py tools --enable list_dsh_models
python install.py tools --undo
```

每条 `tools` 命令单独预览一种方案。确认影响范围后，只给选中的命令加 `--apply`。`recommended` 恢复推荐设置，`open` 或 `continue` 只预加载相应入口，两项都消失时可试 `lazy` 全部按需。用 `--disable 工具名` 可将单项改回按需。设置对所有聊天生效，保留服务禁用状态与授权限制。请等任务结束后应用，再手动刷新 Monitor 或重载插件，重新检查。撤销会保留后来手改的字段。若退版时也要恢复之前的加载设置，请先撤销再退版。

`doctor` 查看本地配置。`--host` 尝试核对唯一匹配的桌面实例，加 `--workspace "项目绝对路径"` 可计入项目技能。重点看 `dropped` 中是否有目标工具。余量为负时，宿主也可能只裁掉别的服务。若宿主状态未知，请检查注册名、禁用项和当前实际工具列表。全按需仍超限时，请自行减少其他定制内容。切换设置不会补发请求。

如果诊断建议 `check_cache_and_reload`，宿主实际预加载了全部工具。检查当前用户对工具缓存目录的写入权限，再手动重载。若缓存无法写入，改成全部按需后宿主仍可能全量预加载。

优先用本轮实际列出的原生入口。对列在按需清单里的工具，用 `call_mcp_tool` 传对象，例如 `{"ServerName":"antigravity-codex-monitor_monitor","ToolName":"list_dsh_models","Arguments":{}}`。服务名以实际注册为准，已有 JSON 文本请先解析。

已有整段 JSON 时，可以直接交给对应的原生工具。例如，调用原生 `get_dispatch_status` 时，`{"dispatch_id":"review-1"}`、`{"Arguments":{"dispatch_id":"review-1"}}` 和 `{"Arguments":"{\"dispatch_id\":\"review-1\"}"}` 均可。使用 `Arguments` 时，把全部业务字段放在里面，勿混用两种写法。插件在本次调用中还原参数并按原工具校验，保留聊天绑定与授权检查，不再读取失败记录提示模型补发。

Antigravity CLI 1.6.4 可能在钩子运行前拒绝字符串。只有明确在执行前被拒绝的只读查询，才可将相同参数改成对象纠正一次。若某一项反复报错，可预览单项预加载并检查预算。写操作、超时或投递结果不明时先核对原始 ID 和回执，不自动重发。

MCP 服务收到异常编码时，会在已有的 `CODEX_HOME` 目录下尝试追加 `monitor-mcp-input.jsonl`，默认目录为 `~/.codex`。日志记录时间、入口、已知工具名、异常字段的类型和处理结果，不写入聊天 ID、提示词或参数值。达到 256 KiB 后停止追加。若报错发生在宿主将请求送达服务之前，请同时记录宿主版本、时间和错误提示。

### 可选：深度自定义全局派单规则
想改变 Monitor 何时派单，可在面板选择「仅点名派单」或在 `rules/AGENTS.local.md` 中编写个人规则（详见[个人派单规则](#个人派单规则)）。如果还需要跨项目的工作流程，例如让本机 Codex 写代码、远程 GPU 服务器跑训练，可将 [`examples/codex-delegation-rule.md`](./examples/codex-delegation-rule.md) 复制到 `~/.gemini/config/rules/`，按自己的分工修改。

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
| `ANTIGRAVITY_MONITOR_BRIEF_RECEIPT` | 实验性精简终态回执。仅 `1`、`true`、`on`、`yes` 开启。进程环境优先于 MCP 配置，两者均优先于 `monitor-brief.flag` | 关闭 |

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

### DSH 回执、定时通知与审批

选中 DSH 后，点派单栏的铃铛可以只设置下一单。在 **⋯ → DSH 管理 → 回执** 里可以设置当前聊天，或选择跟随全局。全局回执在“新对话默认配置”里，影响所有选择跟随的聊天，包括已有聊天。保存时需在本机确认。旧版已保存的聊天选择会保留。

待确认派单可以单独选择回执。单笔明确值优先，其次是下一单、当前聊天、全局默认，未设置时正常通知。即使单笔明确指定，成功派给 DSH 后也会清除匹配的下一单设置。取消、派单失败、重试、Codex 和续派不消耗它。运行中的任务不变。在 App 和独立浏览器面板的 Codex、DSH「回复并继续」中，「回执方式」可选正常通知或静默回执，初始值沿用父单。「接收对话」默认继承父单。App 自动从当前对话发起续派，独立浏览器面板自动从选中任务的所属对话发起。选择「其他对话」后，选定发起对话或同项目的另一对话并在本机确认。确认续派成功后，会话、本次回执和后续通知转交给所选对话。静默需要 App 事件服务，定时检查仍按原方式跟进。

在「通知与定时」里查看当前聊天绑定的 DSH 会话、实际宿主、预设和计划。全局或聊天可设置主动通知默认值。会话可以继承、允许或禁止。禁止优先于允许。撤销后待发提醒失效，定时计划仍会运行并消耗额度，请在同一页暂停或停止。

删除原聊天前，请先停止不再需要的计划。事件服务确认本机聊天索引、会话数据库和聊天目录持续缺失至少一分钟后，会撤销该聊天的通知授权并清除待发正文。暂时离线或只有索引缺失时不会清理。消息不会转交给其他聊天。复制会话或打开侧边会话不会继承原会话的计划管理权限。

可以直接说「每五分钟检查这个项目的训练日志，连续两次失败才提醒我，训练结束就停止」。普通 DSH 会话用原生 `schedule_create` 创建指向 `this_session` 的计划。使用 `schedule_list`、`schedule_view` 和 `schedule_edit` 查询或修改本会话的计划。编辑需要最新版本。要求 DSH 读回任务编号和下次触发时间。只让它访问已批准的目录，不要在提示词中放凭据。

`notify_mode="session"` 打开本机授权窗口。可选仅本次、此会话、此聊天或全部已绑定聊天。省略时继承，`off` 关闭本次派单的通知。普通 `this_session` 计划可在「通知与定时」单独允许报告。实际触发后才生效，暂停或更改计划内容后请重新核对权限。独立目标和子代理不继承这项许可。

Goal 的 `report_minutes` 只控制静默记录，设为 0 关闭。在任务里点「Goal 进度记录」查看各轮变更。问题、审批和终态单独处理。需要主动提醒时写明条件并授权，「仅本次」覆盖本次 Goal 的自动轮次。另设定时轮询会消耗模型回合。

DSH 可调用 `notify_commander({"message":"训练完成"})`。默认唤醒原归属，`delivery="record"` 只留档，`dedupe_key` 用来合并重复提醒。超过 4,000 字的内容投递时另附全文。

在「DSH 管理 → 通知与定时 → 项目内通信」开启互发后，可查看同项目对话的完整 ID。已获通知许可的 DSH 可用 `target` 指定单条消息的收件人。反重力对话之间使用 `notify_conversation(target, message)`。收件方可拒收，忙时消息排队，送达前会复核权限。消息不会转移派单归属、定时计划或审批权。

你可以在负责汇报的对话里提前约定分工、收件人和汇报条件，例如「每审完一个方案，就给 Carbon 发一次结论。遇到需要我决定才能继续的问题，再单独通知 Carbon。」条件满足时可直接汇报，无需逐条确认。收到的消息本身不能授权操作。没有新进展、结果或阻塞时，不自动回信。

回复发件人时，把 `related` 设为原消息在 `notices` 中的 `id`。同一批里的两项审查即使都回复「通过」，也会分别保留。重复回复同一条消息仍按正文或 `dedupe_key` 去重。新消息省略 `related`。

定时任务用自然语言说明时区、时间和停止条件。明确参数错误可按返回原因修正。结果不明时先查原生计划，在「会话与计划」核对未确认记录。桌面端和常驻 SDK 使用各自的原生库，原宿主退出后由可用端接续 `this_session`。独立目标 `new_once` 复用一个新会话，`new` 每次另建会话，两者均留在创建宿主。静默唤醒的回答也显示在原派单中。升级后重载 Monitor、事件服务和 DSH 桌面桥接。核实旧巡检已经停止，再在面板确认转换。SDK 需要 DSH 登录、原生 Schedule 和 Node SQLite。

在独立浏览器面板中，打开任务的 **⋯ → 定时管理**，也可以从顶部 **⋯ → 定时管理** 查看所选任务所属对话的计划。在全部历史中，任务菜单以点开的那条记录为准。核对对话和会话编号后，即可暂停、恢复、编辑或删除计划，管理单项报告许可，核对未确认的创建记录，以及转换旧版计划。更改仍需在本机确认。没有关联聊天的独立记录没有此入口。

选择「暂停并中止当前轮」会暂停这一项计划并结束本轮，恢复计划后从后续触发时间继续。多个计划共用一轮时，可单独暂停计划，让当前轮继续执行。结果未确认时，先刷新核对计划和轮次状态。

原派单结束后，DSH 在同一会话定时唤醒时，可以在任务详情或三点菜单选择「中止当前轮次」并确认。后续计划照常执行，原派单的状态和回执保持不变。若本轮同时处理用户输入，或面板无法核实正在执行的轮次，该入口会隐藏。若确认时已换到下一轮，请刷新后重新核对。

需要无人值守时，打开「⋯ → DSH 管理 → 审批」，勾选「代答 DSH 普通提问」，选择范围、次数和有效期后确认。代答默认关闭。先在原聊天里和反重力约定如何选择。事件跟进时，反重力可代答普通表单和回合结束时识别到的选择题。你可以抢先回复或接管。聊天忙时，问题会先排队。反重力确认收到问题后才开始计时。送达后 60 秒未答复、授权失效或改用定时跟进时，由你回答。每份代答与同一授权下的文件操作共用次数。只勾选代答无需选择目录，也不会授予文件、命令或联网权限。

普通和 Goal 写派单默认由用户审批。只读任务须获授权后显式用 `mode="write"` 续派。在「⋯ → DSH 管理 → 审批」按会话、聊天或全局分别授权报告、新建、编辑、替换或单文件删除。可编辑或续期，按时长或本地截止时间计算到期，二者都填时取较早值。次数与单文件大小可分别选不限，剩余 0 次表示用尽。

普通文件使用 `write` 或 `edit` 和指定外部目录直属文件的绝对路径。报告授权仅允许 `create_text_report` 新建 .txt 或 .md。代删须单独调用 `delete_dispatch_file(file_path)`，仅限登记在本单且独占的外置工作树或临时工作区。删除保留恢复副本，恢复不覆盖同名文件。永久删除派单历史时会一并清理关联的恢复副本和 Goal 进度记录，请先恢复要保留的文件。主检出、宿主数据和链接文件均不适用。提高权限上限仅作用于已获相应权限的受控请求。原生完全访问命令仍遵循宿主策略。命令、联网、远端操作和提权交人工处理。委托 60 秒未答、交还或授权失效时回到人工审批。

文件授权无法限定命令的执行范围或联网目标，因此目前不能委托这两类审批。若将来支持，命令需有可执行程序和参数前缀白名单，联网需有目标主机和用途白名单。执行器还需在每次操作前核对授权版本、有效期和剩余次数，拦截超出范围的请求，并记录审批与执行结果。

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
