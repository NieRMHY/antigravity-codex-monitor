# 更新日志 / Changelog

[v2.8.15](https://github.com/Lyl101010/antigravity-codex-monitor/releases/tag/v2.8.15) | [v2.8.14](https://github.com/Lyl101010/antigravity-codex-monitor/releases/tag/v2.8.14) | [v2.8.13](https://github.com/Lyl101010/antigravity-codex-monitor/releases/tag/v2.8.13) | [v2.8.12](https://github.com/Lyl101010/antigravity-codex-monitor/releases/tag/v2.8.12) | [v2.8.11](https://github.com/Lyl101010/antigravity-codex-monitor/releases/tag/v2.8.11) | [历史版本 / Earlier releases](https://github.com/Lyl101010/antigravity-codex-monitor/releases)

## v2.8.15

[#139](https://github.com/Lyl101010/antigravity-codex-monitor/issues/139) 减少面板刷新和事件监听的重复读盘。DSH 运行进度变化时优先更新受影响的会话。单笔任务连接常驻 DSH 服务时省去额外的命令行进程。#139 保持开放，剩余架构改造计划在 v2.8.16 完成。

Panel refreshes and the event listener now read fewer files. DSH progress updates refresh affected sessions when possible. Single dispatches connect directly to resident DSH services. Issue #139 remains open for the remaining architecture work planned for v2.8.16.

[#140](https://github.com/Lyl101010/antigravity-codex-monitor/issues/140) 在 App 和独立浏览器中续派 Codex 或 DSH 任务时，只需选择回执方式和接收对话。App 从当前对话发起，独立浏览器面板从选中任务的所属对话发起。跨对话续派可保留父单收件人，也可在本机确认后转给发起对话或同项目其他对话。

The App and standalone browser now offer separate receipt and recipient menus for Codex and DSH replies. The reply form shows the receiving chat. Changing it transfers the session and future notices after local confirmation.

[#128](https://github.com/Lyl101010/antigravity-codex-monitor/issues/128) 已启动的 DSH 任务采用默认正常通知时也会显示回执标识。续派转交后，旧轮次保留当时的回执标识。

DSH turns now show a normal receipt badge even when the default required no override. Earlier turns retain their own badges after a transfer.

[#137](https://github.com/Lyl101010/antigravity-codex-monitor/issues/137) 缩短派单和续接工具的说明，省去输入结构中重复的自动标题。保留全部参数、默认值与运行时校验。根据桌面宿主实测更新工具用量估算。

Dispatch and continuation use shorter descriptions and omit redundant input titles. All parameters, defaults and runtime checks are preserved. Tool estimates reflect measurements from the desktop host.

在“首次询问”模式下，指定可用执行器后会提示提交一笔任务并等待面板确认。如果指定的执行器不可用，即使模型继续提交，也不会自动派给另一个执行器。

In Ask mode, requesting an available executor now prompts the model to submit a single task for panel confirmation. If that executor is unavailable, a subsequent submission cannot silently run on the other executor.

修复长会话或多个不可读来源使 `read_session` 重复翻页的问题。面板在极小的响应上限下会省略空白的可选字段，保留任务操作、模型和工作目录。

Session queries now finish paging through long histories and unavailable sources. Under very small response limits, the panel can omit empty optional fields while keeping task controls, model information and workspace paths.

[#133](https://github.com/Lyl101010/antigravity-codex-monitor/issues/133) 感谢 [@Henghada](https://github.com/Henghada) 提议统一查询。反重力、Codex 和 DSH 可用 `read_session` 读取可见消息和工具错误，逐会话续读。主聊天和派单的授权可分别撤销。`include_thinking=true` 仅查询公开的思考摘要，缺少摘要时明确标注。

Thanks to [@Henghada](https://github.com/Henghada) for proposing a shared read-only session tool. Antigravity, Codex and DSH can inspect messages and tool errors with per-session cursors. Host and worker permissions are independent. `include_thinking=true` requests public summaries and reports their availability per session.

[#136](https://github.com/Lyl101010/antigravity-codex-monitor/issues/136) 支持同一聊天批量派发 DSH 普通新任务，逐笔登记、限流启动和核对回执。单笔回执不再重复加载整个面板。并行任务卡片保留最新动态，长日志按需查看。

DSH batches return per-task receipts and launch in bounded groups. Single submissions skip the dashboard scan. Parallel cards retain their latest activity when long logs are paged.

修复缺少宿主工具缓存时的首次派单、弹窗标题错位、并行任务活动丢失和翻页失败后跳页。托管工作树默认只允许一个写任务。当前工作区的高级设置可允许不同会话写入同一个已有工作树。只读评审直接读取工作树现有文件。精简回执核对当前任务的执行批次和版本，旧文件被占用时可回退到标准回执。

Fixed first dispatches without a host cache, dialog titles, missing activity on parallel tasks and page jumps after failed requests. A managed worktree defaults to one writer. The advanced workspace setting lets distinct sessions share an existing checkout. Reviews read existing files without modifying the checkout. Brief receipts now check both the attempt and revision and fall back to standard receipts when older files are locked.

[#119](https://github.com/Lyl101010/antigravity-codex-monitor/issues/119) [@gxxc](https://github.com/gxxc) 在 [#132](https://github.com/Lyl101010/antigravity-codex-monitor/pull/132) 贡献了实验性的精简终态回执，默认关闭。在 `CODEX_HOME` 下创建内容为 `1` 的 `monitor-brief.flag` 可开启。环境变量 `ANTIGRAVITY_MONITOR_BRIEF_RECEIPT` 优先，仅 `1`、`true`、`on`、`yes` 开启。写入任务超过 2300 字符、只读任务超过 4000 字符时保留首尾并另存全文。有待答问题或全文保存失败时沿用标准回执。

Thanks to [@gxxc](https://github.com/gxxc) for the opt-in brief terminal receipts in [#132](https://github.com/Lyl101010/antigravity-codex-monitor/pull/132). To enable them, write `1` to `monitor-brief.flag` in `CODEX_HOME`. The environment variable `ANTIGRAVITY_MONITOR_BRIEF_RECEIPT` takes precedence. Only `1`, `true`, `on` and `yes` enable the feature. Write replies over 2,300 characters and read-only replies over 4,000 use excerpts with a separate full file. Open questions or a failed full save use the standard receipt.

[#127](https://github.com/Lyl101010/antigravity-codex-monitor/issues/127) 默认仅预加载派单和续接，其余 15 项按需加载。升级时迁移 v2.8.13 和 v2.8.14 的旧默认配置，支持保留和撤销。如果工具从宿主清单消失，可通过面板或安装包检查加载设置，用 `doctor --host` 核对裁剪情况。

[#120](https://github.com/Lyl101010/antigravity-codex-monitor/issues/120) 按需调用首次传对象，兼容已到达钩子的历史文本。拒绝混用外壳和未知字段，保留原聊天绑定与授权检查。宿主可能在调用钩子前拒绝字符串，遇到投递结果不明时先核对原回执。

[#128](https://github.com/Lyl101010/antigravity-codex-monitor/issues/128) 新派单置顶，续派、定时唤醒及完成时保留原顺序。长派单单击展开，全文原位替换预览。DSH 按每轮实际记录显示回执策略。

[#129](https://github.com/Lyl101010/antigravity-codex-monitor/issues/129) 卡片、侧栏与弹窗共享本对话页码和总数，选中页外任务时仍保留整页。历史和搜索单独计数。翻页复用按会话合并的摘要，选中时再加载详情。

[#130](https://github.com/Lyl101010/antigravity-codex-monitor/issues/130) 派单和续接向宿主直接声明 9 处可选字符串枚举，沿用原有参数校验和默认值。更新预加载用量估算。

[#131](https://github.com/Lyl101010/antigravity-codex-monitor/issues/131) 始终原地和始终 Worktree 支持 Codex 与 DSH 在同一目录并行读写，覆盖跨聊天和普通文件夹。工作树快照全部准备好后，其他聊天即可在源目录写入，无需等待工作树任务结束。智能决定继续按占用情况隔离新写单。同一原生会话、快照源目录和旧启动器的安全检查独立生效。

Dispatch and continuation now publish nine optional string enums directly and retain server-side validation. In-place and Worktree allow parallel reads and writes across chats and executors, including in plain folders. Once all snapshots are ready, other chats can write to the source directory while worktree jobs continue. Auto still isolates busy Git projects. Native sessions and worktree snapshots keep their existing protections.

New tasks appear first. Continuing, waking or completing a task preserves its position. A single click replaces the request preview with the full text. DSH labels reflect the stored receipt policy for each round. Chat cards, the sidebar and the picker share the same total and page. History and search counts stay independent. Paging reuses session summaries and fetches the selected log separately.

Only submit and continue preload by default. The other 15 tools use object input on demand. Existing stock all-preloaded settings can be kept or restored. The panel and installer provide loading checks and recovery instructions. The hook accepts legacy text when delivered, and both routes validate fields before dispatch. A host can reject strings before invoking the hook.

## v2.8.14

[#124](https://github.com/Lyl101010/antigravity-codex-monitor/issues/124) 中止 DSH 派单时按执行编号核对父回合与子代理，等待收尾期间保留写入占用。首单结束后，原聊天可以单停本轮、暂停指定计划或一起执行。普通续接最多等待 120 秒，保留无法确认来源的输入。监听器退出或停止推进后会尝试恢复，慢发送不再让其他空闲聊天排队等待同一条发送命令。

独立浏览器面板新增「定时管理」。从任务菜单或顶部菜单进入，按所属对话查看和修改计划。暂停计划、中止当前轮及组合操作分别显示作用范围。更改计划时仍需在本机确认。

[#125](https://github.com/Lyl101010/antigravity-codex-monitor/issues/125) 在「新对话默认配置」中新增「Codex 派单成功后自动标为已读」，默认关闭。仅对支持此功能的 `app-server` 新派单和续派生效。已有未读消息、手动未读标记和其他窗口的新结果都会保留。

DSH cancellation tracks the parent and its subagents by attempt, keeping the writer lease until the stop is confirmed. The original chat can stop a single scheduled turn, pause selected schedules or do both after the first dispatch finishes. Continuations wait up to 120 seconds and preserve unknown input. The receipt service supervises its listener and sends to different chats in parallel.

The standalone browser panel now offers **Schedules** from each task menu and the toolbar. Schedule changes stay scoped to the owning chat and require local confirmation. You can pause a schedule, stop a run, or do both when a single schedule owns the run.

[#125](https://github.com/Lyl101010/antigravity-codex-monitor/issues/125) adds **Mark successful Codex tasks as read** to **New chat defaults**. This opt-in setting works for new tasks and follow-ups on supported `app-server` versions. Earlier unread messages, manual unread marks and newer results from other windows stay unread.

升级后重载 Monitor 和 DSH 桌面桥。常驻 SDK 请在空闲时重启。手动安装只需插件 ZIP。GitHub 暂时限制更新查询时，面板可从 `monitor-update.json` 读取版本和 ZIP 信息。

After upgrading, reload Monitor and the DSH desktop bridge. Restart the resident SDK when idle. Manual installation only needs the plugin ZIP. The panel can read version and ZIP information from `monitor-update.json` when GitHub temporarily limits update queries.

## v2.8.13

[#120](https://github.com/Lyl101010/antigravity-codex-monitor/issues/120) 安装时默认直接注册模型可用的全部 16 个工具，包括 Codex 和 DSH 的模型查询。每轮会多加载这些工具的参数说明，保留用户已设置的加载方式。旧入口和 MCP 服务可以还原一层或两层 JSON 字符串包裹的参数对象。参数异常只记录类型和处理结果，不记录内容。仅限面板的操作保持原权限。

原生工具现在可以直接接收整段 `Arguments` 对象或 JSON 文本，在同一次调用内还原并校验字段。桌面端附带的 `toolSummary` 文本只用于显示，不会传给执行器。移除根据失败日志提示模型重试的逻辑。Antigravity 内置的 `call_mcp_tool` 仍需传对象。

适配 DSH 0.4.0 的工作区目录和会话归属规则，修复历史迁移、失败回滚和迁移后续接。保留对 DSH 0.3.0-rc.4 的兼容。

已绑定的 DSH 会话允许从其他项目续接。`keep` 保留原收件人，`switch` 切换管理对话。两个聊天都保存「始终原地」才可共享原始 Git 目录，并发写入前请分开文件，同一文件上的修改可能冲突。

[#121](https://github.com/Lyl101010/antigravity-codex-monitor/issues/121) 收件方按用户已约定的角色、任务和范围处理指令。重整派单指引。Codex 和 DSH 派单可以互发单向提醒。历史按项目、管理对话和任务分组，点标题打开，详情按需加载。底部可切换子代理并查看完成记录。

[#122](https://github.com/Lyl101010/antigravity-codex-monitor/issues/122) 多进程共用 DSH SDK 启动锁，补充超时诊断与回收。普通终态合并通知，每单独立留档。已确认结果、主动中止按规则静默，问题与审批保留原通道。DSH 在原会话定时唤醒后，可从任务详情或三点菜单选择「中止当前轮次」。后续计划仍按原定时间执行，上一轮的确认不会中止下一轮。

升级前先等活跃任务结束。升级后重载 Monitor，若 DSH 桥接提示版本过旧，再重载对应宿主。SDK 启动失败时按提示检查启动路径和进程。投递待核对时先查原生输入和回执，避免重复提交。回退前先暂停调度并核对待发提醒，旧版无法处理新版专用队列。

**English** · All 16 model-visible tools, including both model catalogs, now register their schemas up front by default. This uses more context per turn and preserves explicit loading preferences. The hook and MCP server accept objects encoded as JSON strings once or twice. Input diagnostics omit parameter values. Panel-only permissions stay unchanged.

Each native tool now accepts an entire `Arguments` object or JSON string and validates it in the same call. Desktop `toolSummary` text stays out of the task sent to the executor. Removed transcript-based retry prompts. Antigravity's built-in `call_mcp_tool` still requires an object.

Updated workspace directory and session ownership handling for DSH 0.4.0. Fixed history migration, rollback and resuming migrated sessions. DSH 0.3.0-rc.4 remains supported.

Verified DSH sessions can resume across projects with `keep` or `switch` ownership. Both chats must save In-place to share a checkout. Assign distinct files to avoid conflicting edits.

Receiving chats follow the user's existing assignments. The dispatch guide groups options by intent. Codex and DSH workers can send one-way reminders. Open the title for history grouped by project, managing chat and task. Details load on demand and the subagent control stays at the bottom.

Concurrent DSH workers share one SDK startup with timeout diagnostics and cleanup. Terminal notifications are grouped while individual receipts remain available. Questions and approvals remain separate. For DSH schedules in the original session, choose **Stop current run** in the task details or the three-dot menu. Future runs stay scheduled. A late confirmation cannot stop the next run.

Finish running work before upgrading, then reload Monitor and any outdated DSH bridge. Check the launcher and process on startup failure. Verify uncertain deliveries in native history before retrying. Pause schedules and review outstanding reminders before rolling back. Older versions cannot process the new queue.

## v2.8.12 · 简体中文

### 查看子代理进度，直接给它插话

在派单详情里切到「子代理」，点选一个子代理就能单独查看它的输出和工具调用。切换时会保留各自的阅读位置。DSH 活跃子代理可以接收本轮插话或下一轮消息。Codex 默认的 `app-server` 支持给活跃子线程插话，`exec` 模式只支持查看。[#109](https://github.com/Lyl101010/antigravity-codex-monitor/issues/109)

允许 DSH 使用子代理时，如果 `headless` 或 `sdk-preset` 没有单独设置子代理模型白名单，Monitor 会沿用 DSH 桌面端已启用的白名单。已有设置优先，包括明确关闭的设置。[#117](https://github.com/Lyl101010/antigravity-codex-monitor/issues/117)

### 同一项目并行派单，聊天之间直接发消息

选择「始终原地」后，Codex 和 DSH 可以同时写入同一目录。面板会标出并发写入的任务，请让它们修改不同文件。「智能决定」会在目录忙时使用独立工作树。源目录正在写入时，新工作树从已提交的版本开始。删除最后一条相关历史时，Monitor 只会清理确认无改动、无人使用的额外并行工作树。[#108](https://github.com/Lyl101010/antigravity-codex-monitor/issues/108)

在「DSH 管理 → 通知与定时 → 项目内通信」开启互发，聊天之间就能直接发送消息。获准通知的 DSH 也可以指定收件对话。对方忙时消息排队，收件方可拒收。派单归属和审批权保持不变。派单标题行和发起对话选择器会显示聊天名称和短 ID。[#110](https://github.com/Lyl101010/antigravity-codex-monitor/issues/110) [#113](https://github.com/Lyl101010/antigravity-codex-monitor/issues/113)

### 自己决定何时派单，升级保留个人规则

「新对话默认配置 → 派单策略」默认选中「主动派单」。改选「仅点名派单」后，反重力会自行处理常规任务，只有你明确要求 Codex 或 DSH 执行时才派单。保存后请重载 Monitor 并新建对话。切换策略不会中断已有任务。[#114](https://github.com/Lyl101010/antigravity-codex-monitor/issues/114)

需要细化分工时，请在插件目录的 `rules/AGENTS.local.md` 中编写个人规则。当前指令优先，其次是已启用的个人规则，再按面板策略执行。升级和覆盖重装会保留个人规则和面板选择。随附的 `rules/AGENTS.md` 会随版本更新。

### 让反重力代答 DSH 提问，单独设置文件权限

在「DSH 管理 → 审批」中勾选「代答 DSH 普通提问」，并在原聊天中告诉反重力如何选择。此项默认关闭，仅在事件跟进时生效。聊天忙时先排队，送达后 60 秒内没有答复或授权到期，就交回你处理。你也可以随时接管。单独授权代答不会授予文件操作权限。[#116](https://github.com/Lyl101010/antigravity-codex-monitor/issues/116)

文件委托可以编辑、续期，按时长或本地截止时间到期。次数和单个文件大小可分别设为不限。调高权限上限不会提升派单本身的权限。委托删除仅限本单独占、已登记的外置工作树或临时工作区中的单个文件。永久删除派单历史会一并清除恢复副本，请先恢复需要保留的文件。命令和联网仍由你审批。[#107](https://github.com/Lyl101010/antigravity-codex-monitor/issues/107)

### Goal 静默记录进度，定时任务忙时等待续派

开启 Goal 进度记录后，例行进度只写入面板，不唤醒原聊天。需要即时报告时，可以授权主动通知并说明何时提醒。定时唤醒经核实后，一次性报告许可适用于各沙箱模式，拒收设置仍然生效。[#105](https://github.com/Lyl101010/antigravity-codex-monitor/issues/105) [#106](https://github.com/Lyl101010/antigravity-codex-monitor/issues/106)

普通 DSH 续派遇到定时任务正在执行时，会在原会话等待最多 30 秒。空闲后自动提交一次，超时仍忙时会明确提示未提交。[#115](https://github.com/Lyl101010/antigravity-codex-monitor/issues/115)

### 安装与升级

已安装的用户可在面板点击「检查更新」。手动安装只需下载 **`antigravity-codex-monitor-v2.8.12.zip`**。`monitor-update.json` 供面板在 GitHub 暂时限制更新查询时读取版本和安装包信息，无需手动下载。

升级后请重载 Monitor 和事件服务。使用桌面桥接的用户还需重启 DSH 桌面端。

### 致谢

感谢 [@Henghada](https://github.com/Henghada) 提供并行派单、子代理、跨对话通信和 DSH 的实测案例，感谢 [@luo1999-alter](https://github.com/luo1999-alter) 提出保留个人规则和增加派单策略开关的建议。

## v2.8.12 · English

### Follow each subagent and steer it directly

Open **Subagents** under a task to see each child's output and tool calls. Each view remembers its scroll position. Send input to an active DSH subagent now or queue it for the next turn. The default Codex `app-server` transport lets you steer an active child thread. Codex `exec` supports viewing only. [#109](https://github.com/Lyl101010/antigravity-codex-monitor/issues/109)

When subagents are enabled, DSH `headless` and `sdk-preset` inherit the enabled model allowlist from DSH Desktop unless the profile already has its own setting. Explicit settings take priority, including an explicit opt-out. [#117](https://github.com/Lyl101010/antigravity-codex-monitor/issues/117)

### Run tasks in parallel and send messages between project chats

With **In-place**, Codex and DSH can write to the same directory at the same time. The panel shows concurrent writers. Assign different files to each task. **Auto** uses a separate worktree when the directory is busy. If an in-place write is active, the new worktree starts from committed files. When you delete the last linked history entry, Monitor removes an extra parallel worktree only after confirming it is clean and unused. [#108](https://github.com/Lyl101010/antigravity-codex-monitor/issues/108)

Enable **DSH controls → Schedules → Project messages** to let chats in the same project contact each other. DSH sessions with notification permission can also address a specific chat. Messages wait until the recipient is idle. Recipients can mute delivery. Ownership and approval rights stay with the original chat. Task headers and the sending chat picker now show chat titles and short IDs. [#110](https://github.com/Lyl101010/antigravity-codex-monitor/issues/110) [#113](https://github.com/Lyl101010/antigravity-codex-monitor/issues/113)

### Choose when to delegate and keep personal rules through upgrades

**New chat defaults → Dispatch policy** starts on **Proactive**. Choose **On demand** for Antigravity to handle routine work directly until you explicitly ask Codex or DSH to take a task. Save, reload Monitor and start a new chat. Existing tasks keep running. [#114](https://github.com/Lyl101010/antigravity-codex-monitor/issues/114)

For finer control, put personal rules in `rules/AGENTS.local.md` inside the plugin folder. Your current instructions take priority, followed by active personal rules and the panel setting. Upgrades and reinstalls preserve both your rules and your selection. The bundled `rules/AGENTS.md` is updated with each release.

### Delegate DSH questions separately from file approvals

Select **Answer ordinary DSH questions** under **DSH controls → Approvals** and give Antigravity your decision criteria in the original chat. This option is off by default and requires event follow-up. Questions queue while the chat is busy. You can take over at any time. If no answer arrives within 60 seconds of delivery or the grant expires, the question returns to you. Delegating answers alone grants no file access. [#116](https://github.com/Lyl101010/antigravity-codex-monitor/issues/116)

Edit or renew file grants and set a duration or local expiry time. You can remove the limits on uses and file size independently. A higher ceiling cannot raise the task's permissions. Delegated deletion covers one file at a time in a registered external worktree or temporary workspace used exclusively by that task. Restore any files you need before permanently deleting task history, which also removes recovery copies. Commands and network access still require your approval. [#107](https://github.com/Lyl101010/antigravity-codex-monitor/issues/107)

### Record Goal progress quietly and resume after scheduled work

When enabled, routine Goal checkpoints appear in the panel without waking the original chat. To receive immediate alerts, authorize notifications and specify when to send them. Verified scheduled turns can use one-time reporting permission in all sandbox modes. Mute settings still apply. [#105](https://github.com/Lyl101010/antigravity-codex-monitor/issues/105) [#106](https://github.com/Lyl101010/antigravity-codex-monitor/issues/106)

If a scheduled turn is running, a regular DSH follow-up waits up to 30 seconds for the same session to become idle. Monitor submits the follow-up once when the session is free. If the wait times out, the panel tells you that nothing was submitted. [#115](https://github.com/Lyl101010/antigravity-codex-monitor/issues/115)

### Installation and upgrades

Choose **Check for updates** in the panel or download only **`antigravity-codex-monitor-v2.8.12.zip`** for manual installation. The panel uses `monitor-update.json` to find the version and ZIP when GitHub temporarily limits update queries. You can skip that file.

Reload Monitor and the event sidecar after upgrading. If you use the desktop bridge, restart DSH Desktop as well.

### Acknowledgments

Thanks to [@Henghada](https://github.com/Henghada) for testing parallel tasks, subagents, project messages and DSH, and to [@luo1999-alter](https://github.com/luo1999-alter) for suggesting persistent personal rules and a dispatch policy switch.
