# Antigravity Codex Monitor

> [!NOTE]
> **Upstream Attribution**: This repository is a standalone derivative based on [Lyl101010/antigravity-codex-monitor](https://github.com/Lyl101010/antigravity-codex-monitor) by [@Lyl101010](https://github.com/Lyl101010) (MIT License, synced to `v2.8.10`) for personal customization and further development, with upstream changes selectively merged as needed. Original copyright and credit remain with the upstream author; see [LICENSE](./LICENSE).

[简体中文](./README.md) · **English** · [🎮 Live Interactive Demo (No Install)](https://lyl101010.github.io/antigravity-codex-monitor/?lang=en)

[![Version](https://img.shields.io/badge/version-2.8.10-3D6470.svg)](https://github.com/NieRMHY/antigravity-codex-monitor/releases)
[![Antigravity](https://img.shields.io/badge/Antigravity-2.x%20MCP%20App-C96442.svg)](#quick-install-new-users)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-4B5563.svg)](#quick-install-new-users)
[![Windows, macOS, and Linux verification](https://github.com/Lyl101010/antigravity-codex-monitor/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/Lyl101010/antigravity-codex-monitor/actions/workflows/verify.yml?query=branch%3Amain)
[![Zero Patch](https://img.shields.io/badge/Zero%20CDP%20%2F%20No%20ASAR-2E7D5B.svg)](#how-it-works--local-data)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Antigravity Codex Monitor MCP server](https://glama.ai/mcp/servers/Lyl101010/antigravity-codex-monitor/badges/score.svg)](https://glama.ai/mcp/servers/Lyl101010/antigravity-codex-monitor)
[![Listed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-lyl101010-antigravity-codex-monitor-df339f8a/badge.svg)](https://www.tensorblock.co/mcp/servers/github-lyl101010-antigravity-codex-monitor-df339f8a)
[![Listed in Awesome MCP Servers (Sagargupta16)](https://sagargupta.online/awesome-mcp-servers/badge.svg)](https://github.com/Sagargupta16/awesome-mcp-servers#developer-tools)
[![Listed on mcpHQ](https://img.shields.io/badge/Listed%20on-mcpHQ-8A2BE2)](https://github.com/mcpHQ/awesome-mcp-servers#developer-tools-and-code-intelligence)
[![Listed in Awesome MCP ZH](https://img.shields.io/badge/Awesome%20MCP%20ZH-Listed-9D474B.svg)](https://github.com/yzfly/Awesome-MCP-ZH#-%E5%BC%80%E5%8F%91%E4%B8%8E%E4%BB%A3%E7%A0%81%E6%89%A7%E8%A1%8C)
[![Mentioned in Awesome Antigravity Plugins](https://img.shields.io/badge/Awesome-Antigravity%20Plugins-6366f1?logo=google&logoColor=white)](https://github.com/biTQ-m/awesome-antigravity-plugins)
[![Antigravity Codex Monitor publisher badge](https://img.shields.io/endpoint?url=https%3A%2F%2Fhol.org%2Fapi%2Fregistry%2Fbadges%2Fplugin%3Fslug%3Dlyl101010%252Fantigravity-codex-monitor%26metric%3Dpublisher%26style%3Dflat)](https://hol.org/registry/plugins/lyl101010%2Fantigravity-codex-monitor)
[![Antigravity Codex Monitor trust badge](https://img.shields.io/endpoint?url=https%3A%2F%2Fhol.org%2Fapi%2Fregistry%2Fbadges%2Fplugin%3Fslug%3Dlyl101010%252Fantigravity-codex-monitor%26metric%3Dtrust%26style%3Dflat)](https://hol.org/registry/plugins/lyl101010%2Fantigravity-codex-monitor)

> **Stop guessing what your background CLI agent is doing.**<br>
> Dispatch coding, refactoring, and test runs straight from **Google Antigravity** to your local **Codex CLI** or **DeepSeek Harness (DSH)**—watch live commands, syntax-highlighted diffs, adaptive progress bars, and token usage in the side pane, **steer tasks mid-turn**, and answer agent questions right inside the card.

During a task, the panel reads local state about every 0.8 seconds. When idle, it gradually backs off to 4.8 seconds. Hiding the panel pauses polling, and reopening it requests fresh state immediately. These reads use **no extra model tokens**. Built as a native **MCP App** with **no `.asar` patching and no CDP injection**, so Antigravity client updates never break your setup.

> **Installed Codex from the Microsoft Store on Windows? You can skip the separate CLI installation.** Monitor v2.7.3 and later automatically detect the CLI bundled with the desktop app.<br>
> 🤖 **Want your AI agent to install it for you?** See [`INSTALL_SKILL.en.md`](./INSTALL_SKILL.en.md) or jump to [One-Prompt Agent Install](#option-1-let-antigravity-install-it-for-you-recommended).<br>
> 💡 **Want to click around first?** Try the zero-install [Live Interactive Demo (Light Codex)](https://lyl101010.github.io/antigravity-codex-monitor/?lang=en) / [Dark DSH Theme](https://lyl101010.github.io/antigravity-codex-monitor/?theme=dark&lang=en), or open `plugin/ui/app.html?demo=1&lang=en` locally in any browser.

---

## Customizations in This Branch (vs. Upstream)

While preserving all upstream `v2.8.10` capabilities, this derivative adds 5 workflow- and design-focused customizations:

1. **Endfield UI Unified Dual-Executor Console**:
   - **Unified Codex + DSH workspace**: Displays **Codex** and **DSH** model controls side-by-side in the toolbar (edit either executor's model/effort without switching the active route), adds a `[ All | CODEX | DSH ]` sidebar filter strip with `3px` semantic color rails, and keeps one cohesive visual shell instead of flipping the entire viewport background when toggling executors.
   - **Dark Carbon & Porcelain Light modes**: Dark mode pairs a deep carbon blueprint grid (`#0c0d0f`) with elevated steel cards (`#16191e`), a right-hand slate contour field (`2px` / `6px` signal-yellow rails + `SEC-02 // CARBON` top cap), a subtle horizontal yellow horizon line, `2px` CMY top registration bars, bottom-right yellow L-brackets on reply cards, and custom dark scrollbars; Light mode pairs a porcelain paper canvas with an edge-breaking fluorescent-yellow topographic contour field. Both modes pass Chromium WCAG AA (≥ 4.5:1) contrast checks.
   - **Restrained GPU-only mechanical motion**: Bundles `Saira` variable font and fixed-seed topographic contours completely offline; runs a one-shot ~640ms cold-boot mechanical reveal (CMY spectrum unroll, print-registered `A` monogram snap, dialogue contour curtain unfold) plus a `2px` yellow sweep on manual executor switch—zero replay during 0.8s polling and full `prefers-reduced-motion` support.
2. **Explicit-trigger-only dispatch & slimmed rules**: Rewrote `plugin/rules/AGENTS.md` (~78% smaller always-on footprint) so Antigravity **never dispatches proactively**—only when you explicitly ask to dispatch or operate Monitor—preventing unintended dispatches and avoiding prompt pollution across projects.
3. **Agent-handled routine questions & in-scope approvals**: Routine executor questions, technical choices, and safe in-scope approvals are evaluated and answered directly by Antigravity via `reply_to_monitor_question`; only destructive/high-risk actions, genuine requirement trade-offs, or first-dispatch executor selection are escalated to the user.
4. **Unbound panel pending-dispatch recovery**: Fixed the issue where a newly opened chat's first dispatch showed nothing in an unbound side pane—even with **All History** turned off, an unbound panel automatically surfaces `status='pending'` dispatches so you can confirm immediately.
5. **Custom update source**: In-panel update checks point to `NieRMHY/antigravity-codex-monitor` by default (overridable via `ANTIGRAVITY_MONITOR_UPDATE_REPO`), preventing upstream releases from overwriting local customizations.

---

## See It in Action

### 🌙 Endfield Dark Carbon · Unified Dual-Executor Console
Deep carbon blueprint grid, elevated steel paper cards, side-by-side **Codex / DSH** model controls, `[ All | CODEX | DSH ]` sidebar filter, and an edge-breaking dialogue-stage contour field with horizontal signal-yellow horizon line and CMY-topped reply cards.

![Endfield Dark Carbon unified console with side-by-side model controls, sidebar executor filter, and dialogue-stage edge-breaking contour field](assets/endfield-dark.png)

### ☀️ Endfield Porcelain · Light Edge-Breaking Mode
Porcelain white paper canvas with crisp `0px` architectural corners, de-boxed open execution timeline, and an edge-breaking fluorescent-yellow topographic field behind reply cards.

![Endfield Porcelain light mode with clean header and dialogue-stage edge-breaking yellow contour field](assets/endfield-light.png)

> 💡 Upstream live interaction demo (progress bars, sticky auto-follow, and completion summary):
> ![Animated demo of Codex and DSH live progress, sticky auto-follow, and completion summary](assets/demo.gif?v=2.6.0)

---

## Highlights

### 1. Zero-Cost Live Observability

- **Adaptive Executor-Colored Sticky Progress Bars**<br>
  Warm amber for Codex, signature blue for DSH. Pace adapts dynamically from the task description, similar completed runs, and live work. With **Auto-follow** enabled, the progress bar stays pinned above growing command logs and brightens on completion before revealing the summary.
- **Live Commands, Highlighted Diffs & Token Breakdown**<br>
  Expand live shell/PowerShell output, syntax-highlighted source & Markdown reads, and red/green diffs. Audit the real dispatcher and executor models, reasoning effort, and input/output/cached token totals at a glance—and page through truncated long prompts or replies inline.
- **Codex context and manual compaction**<br>
  Expand **Context** above a task to see the latest reported tokens used, remaining space, window size, update time and compaction count. Monitor highlights 70% and 85% usage. Codex decides when to compact automatically.<br>
  In the latest Monitor dispatch for a Codex thread, choose **Compact context** and confirm. Codex summarizes older context and may use quota. During a task you can queue compaction for the end of a successful turn or cancel before it starts. Monitor skips the request if Codex compacts first. Use the original client for standalone threads.<br>
  After upgrading, restart Monitor MCP and reopen the panel. If the latest task in an existing thread can resume and still has its native thread and turn IDs, you can compact it immediately. When historical usage is missing, the percentage appears with the next Codex usage report.<br>
  The task list collapses once all tasks finish successfully. Expand the task heading to see the list, or open **Steer this turn** or **Reply and continue** to write a message. Folding the editor preserves drafts.
- **Conversation-Scoped Focus & Global History Search**<br>
  Opens on the current chat's tasks by default; switch to **All History** to search across projects or inspect standalone Codex runs started in your terminal (even in narrow side panes).

### 2. Two-Way Control & Fine-Grained Model Routing (Expanded in v2.6)

- **Codex & DSH in One Panel**<br>
  If only one executor is available, the first task starts immediately. With both installed, choose once per chat or set a default. With a fixed default, you can ask the main chat to switch to Codex or DSH before the first task. New tasks in that chat keep using your choice until you switch again. Write tasks use full access by default, with optional workspace-only sandboxing. Reviews keep read-only access.
- **New chat defaults**<br>
  Select the sliders in the wide header or **⋯ → New chat defaults** in a narrow pane. Set the executor, Git workspace, Codex speed, models, reasoning effort and DSH subagent permission. Each chat keeps its own settings from the first dispatch or settings edit, even when you change the defaults later.
- **Workspace for this chat**<br>
  Select the folder button on the main panel or **⋯ → Workspace** in a narrow pane. Choosing Auto, In-place or Worktree immediately saves the mode for new Git tasks in this chat. Running and resumed tasks keep their original directory.
- **Mid-Turn Steer, In-Card Question Replies & Multi-Turn Recovery**<br>
  - **Course-correct without restarting**: Inject guidance into a running Codex or DSH task from the panel's **Steer** composer or directly from chat via `steer_monitor_dispatch` (if the turn just finished, it automatically continues in a child run with your overrides preserved).
  - **Answer questions inline**: Jump from the top banner straight to open executor questions, pick options or type free-text answers (or pre-draft while the task runs), and track delivery confirmation persistently.
  - **Multi-turn continuation & failed-run recovery**: Click **Reply and continue** (or call `continue_monitor_dispatch`) across multiple rounds in the same native session and workdir—even recovering from a failed or timed-out child turn while switching `dsh_model` or subagent permissions on retry.
- **Two-Mode Model Control, Codex Fast & DSH Subagent Toggle**<br>
  Defaults to **Follow configuration** (honoring local CLI config or env vars while blocking unapproved AI model overrides). Switch **Codex model** or **DSH model** in the toolbar to **Customize** to pick conversation defaults from your live local catalog, or pass per-dispatch `codex_model` / cross-provider `dsh_model` (`provider/model`). Use **Fast** to set the speed for this chat. After a manual change, the reset arrow beside the switch restores the Codex speed setting. DSH supports **Allow subagent calls** (`dsh_allow_subagents`) per chat or dispatch.
- **Event-Driven Automatic Follow-Up**<br>
  Installing or upgrading in the standard Antigravity App plugin directory automatically enables Monitor's **Followup Sidecar**: completions, errors, stops, and pending questions arrive back in the originating chat once idle—even if you switch chats or close the panel—with **zero model polling and no 20-check cap** while waiting ([Sidecar docs](https://antigravity.google/docs/sidecars/#user-configuration-configjson)). Automatically falls back to host timer follow-up (up to 20 checks) when the sidecar is unavailable.

  Windows users with non-ASCII profile paths can keep their current code page. Notifications prefer the executable supplied by `ANTIGRAVITY_AGENTAPI_EXE` and can also resolve the native executable from a standard UTF-8 batch wrapper. For pending receipts, check the event ID, exit code and diagnostic excerpt in `sidecar.log`.
- **Explicit-Trigger Delegation Rules (Custom Branch)**<br>
  Enabling the plugin loads slim collaboration rules that **do not dispatch proactively**—Antigravity handles tasks directly unless you explicitly ask to dispatch to Codex/DSH or open Monitor, keeping always-on context minimal. Routine executor questions and in-scope approvals are answered directly by Antigravity via `reply_to_monitor_question`, escalating only destructive/high-risk actions, genuine trade-offs, or first-dispatch executor choice. Copy [`examples/codex-delegation-rule.md`](./examples/codex-delegation-rule.md) into `~/.gemini/config/rules/` if you prefer proactive delegation.

### 3. Safe Concurrency & Effortless Maintenance

- **Parallel Dispatches & Isolated Git Worktrees**<br>
  - **Worktree** remains the default after installing or upgrading. A new worktree carries over uncommitted changes, deletions, new files and initialized submodules in the selected scope. Repositories without a first commit require Git 2.42 or later.
  - **In-place** edits the open project directly, so your IDE, local dependencies and dev server see changes immediately. Monitor asks you to wait if another task has a conflicting reservation.
  - **Auto** can edit in place when idle and uses a worktree for concurrent writes or when the model requests isolation. Antigravity can select Auto, In-place or Worktree for one new DSH write. Omitting the mode inherits the chat setting. A single task leaves that setting unchanged. Resumed sessions keep their directory and fixed Codex modes take precedence. During an in-place write, a new worktree starts from committed files only. Wait for that task to finish if you need uncommitted files or submodules.
  - Look for **In-place / Worktree** in the task header and history. Expand the workspace details to check the path. Continuing an existing task keeps its directory.
  - **Sparse checkouts** carry over newly included files when you dispatch to a newly selected directory in the same chat. Existing worktree edits, staged changes and deletions stay in place.
  - **Plain-folder concurrency**: Run concurrent tasks on distinct subdirectories/files in non-Git folders (e.g., `frontend/` vs `backend/`); no-workspace chats share one clean scratch directory across both executors.
- **Instant Stop, Safe Cleanup & Opt-In In-Panel Updates**<br>
  Stop any running or queued dispatch from its row menu (**`⋮` → Stop task immediately**) or straight from chat (`cancel_monitor_dispatch`), and permanently delete finished dispatch sessions after reviewing a clear scope preview. Opening the panel checks GitHub Releases automatically (and every 6 hours while open), downloading only after you click **Update to v…** and waiting safely for active tasks to finish.

### 4. Session review and DSH integration (v2.8.8)

In history, open **⋮** beside a session to **Copy Session ID** or **Export full session**. The export includes all dispatches and follow-ups in that chat with the same executor and native Session ID. Choose **⋯ → Export entire Antigravity chat** at the top of the panel to save the main transcript and all Codex and DSH dispatches to one ZIP.

Open `README.md` in the ZIP for the overview and `manifest.json` for parent IDs and session IDs. Optional native logs are scoped to matching turns. The archive lists missing logs. Review files in `~/Downloads/Antigravity Monitor` for code and secrets before sharing.

The compact list shows one task with priority given to running work. Drag the divider to resize the expanded list. Wide and narrow panels remember separate heights. Double-click to reset.

Open **Workspace → DSH workspace and goals**. The Workspace tab controls folders, shared instructions and past sessions. Use Execution for the agent preset, permissions and goals. Switching tabs keeps your edits. Select an info button for details. Use **New chat defaults** for future chats. Resumed sessions keep their preset and respect the task permission limit.

**Workspace location** lets you use the project folder, register an existing folder as a new workspace or select a DSH workspace. Use Browse to choose a folder or enter its absolute path. A rename affects all sessions in that workspace. Return to the project folder to unlink an external workspace. You can bind other folders from the same Antigravity project. Select **Review changes** to check the affected paths before confirming. Project settings take priority over new chat defaults. Temporary chats use Scratch.

**Shared instructions** come from `AGENTS.md`, `CLAUDE.md`, `AGENTS.local.md` and `CLAUDE.local.md` in the selected workspace root by default. If the local files contain private instructions, uncheck the local files option before saving to exclude them from sharing and one-time copies. DSH still loads its own checkout instructions. Monitor skips identical content. A one-time copy lists replacements for confirmation. Edits in a checkout stay in that checkout.

When a session resumes in Monitor or DSH Desktop, the plugin repairs missing or stale instruction bindings using the native workspace and keeps the original execution directory. An explicit instructions-only source stays in effect until the next move. The panel and `copy_dsh_project_memory` default to previewing the same four files. Copying requires confirmation.

Use `list_dsh_sessions` and `read_dsh_session` to find native sessions and page through user and assistant messages. `get_dispatch_status` reports the latest desktop turn separately. Select DSH and pass `resume_session_id` to `open_codex_monitor` to resume an external session. Omit `cwd` to keep the original directory. Replies accept model, effort, permission and mode overrides within the configured limits. Check native history before retrying an unconfirmed delivery.

**Past sessions** default to **Move to the selected workspace** when DSH Desktop is connected and supports migration. Sessions already there refresh their instructions without rewriting logs. Select **Review changes** to check sessions. Expand a working folder to see the session ID. Uncheck any sessions to skip them. Choose **Leave unchanged** to apply settings only to new tasks or **Update shared instructions only** to change instructions without moving sessions.

**Standalone native sessions** in the selected source are included by default, even if Monitor never resumed them. Change the source, exclude standalone sessions as a group, or select all, clear all and adjust individual sessions in the preview. Native sessions keep their identity without a Monitor badge. Moves preserve IDs, execution directories and uncommitted work. Close open sessions before retrying. Sessions with unverified sources or changed checkouts are skipped.

Native moves require per-session JSONL storage (including Zstandard), write leases and a compatible registry. For other providers, try updating instructions only. Keep the original logs in `$DSH_HOME/antigravity-monitor/backups/moved/` private. Desktop and remote sidebars use native workspaces. Review and explicitly migrate any previous virtual groups. Restore missing or replaced checkouts before resuming.

Monitor confirms each session separately. If the database write fails, Monitor restores that session’s previous workspace and instruction settings. Saved project settings and other successful moves stay in place. If recovery is pending, close the affected session, restart DSH and reload Monitor. Monitor checks the database to finish committed moves and undo uncommitted ones. Keep the backup and original checkout until recovery finishes.

Monitor uses the connected DSH host when available and SDK-Preset when the desktop is offline and the profile is supported. Older installations retain the compatible headless path. Desktop messages appear separately and do not trigger dispatch receipts. Available presets, permissions and models depend on the active host. Third-party providers must be registered in that profile.

Expand **Context** to review the usage estimate and capacity reported by DSH. Compact an idle session or queue and cancel a request while a task runs. Later user input invalidates a stale compaction request. Summarization may consume model credits. With a supported DSH compaction engine, Monitor limits the default summary length to the output budget reported by Magpie and adjusts the reserve if it would leave too little space for history. Per-model policies and dedicated summary models take precedence. If a model switch fails, check the task status before retrying.

After upgrading through the installer or panel, reload Monitor MCP and reopen the panel. DSH Desktop switches to the new bridge automatically when profile hot reload is enabled. Allow a few seconds. If DSH settings still show “Restart DSH”, fully quit and reopen DSH. The installer preserves your hot reload preference.

Monitor checks the contents of runtime and panel files even when the version stays the same. In the global panel, **This chat** follows the displayed task's Antigravity conversation. Switching back to **All history** restores dispatch prompts across chats and keeps your manual selection as a viewing preference. A panel opened for a specific chat handles dispatch choices only for that chat. **All history** also shows standalone tasks.

If Monitor cannot verify `plugin.json` or read its runtime files, it pauses new dispatches and keeps history accessible. Check directory permissions and restore damaged files from the matching package. The panel checks again automatically. If the reload notice remains, reload the plugin and reopen the panel. The loader reads its own source at startup, so there is no need to clear the Python cache.

The notification service loads updated code between deliveries. Older listeners may need a one-time restart. When idle, open **Automations** in the plugin details, select **Monitor event follow-up** and click **Restart**. With web preview enabled, `http://127.0.0.1:18423/api/health` reports the builds loaded by MCP and the listener separately.

If the connection drops during an update, reload Monitor and reopen the panel to check the version. Once the package is verified and the recovery records are ready, Monitor resumes the update and checks the DSH bridge path. This works even on the first upgrade from an older version, before the main files are replaced. If a task is running, Monitor switches to the new version automatically once it finishes. You do not need to reload again. The switch does not resend submitted tool calls.

If the download, verification or recovery preparation was incomplete, the previous version remains available. Click update again to retry. If the main record is damaged, Monitor uses the backup. If both are damaged, it uses the rollback record to restore the previous version. Monitor leaves removed or customized bridge entries alone.

During recovery the panel keeps history available. If it reports a file conflict, review the warning and run `python install.py install --force` from the full package. The installer backs up conflicting files under `plugin-backups/antigravity-codex-monitor/` in the host configuration directory. To delete a native session shared across chats, review all affected chats in All history and confirm the scope.

An identical continuation request to the same parent without a `dispatch_id` reuses its receipt. Supply a fresh child ID to deliberately repeat a request. If the desktop created a workspace but linking failed, preview again to review reuse of the existing directory.

Changes to the desktop configuration create backups under DSH_HOME/antigravity-monitor/backups. Upgrades back up the existing dispatch database under CODEX_HOME/antigravity-monitor-backups. Keep these files private.

Ordinary tasks run one turn by default. Select **Long-term goal** or prefix a single DSH task with `/goal ` to use the native goal service on a supported DSH installation. The default limit is 10 rounds. Periodic reports start off disabled. Set a minute interval to report rounds and changed files when the original chat is idle in event mode or at the next check in timer mode. Reports combine undelivered file changes across intervals. The final receipt includes any remaining changes. Resuming a goal at its limit adds the chat's configured number of rounds. Pause and clear stop further rounds. The final receipt includes the phase and cumulative round count.

### Automatic Reasoning Effort Matching

Monitor uses its bundled `monitor-dispatch` skill. The installer preserves a standalone `codex-worker` and provides the legacy alias only when the name is free. Update custom Monitor rules that reference the old skill to use `monitor-dispatch`.

Panel choices and explicit user instructions take priority. One-off model requests use an effort supported by that model. Subsequent ordinary dispatches keep the chat defaults. DSH maps the requested effort to a level its selected model supports.

| Effort Tier | Best For | Behavior |
| :--- | :--- | :--- |
| `low` | Batch renames, formatting, fixed boilerplate | Fastest, lowest token cost |
| `medium` (default) | Everyday scripts, unit tests, single-module bug fixes | Balanced speed and first-pass accuracy |
| `high` | Multi-file refactors, tricky debugging, training/eval pipelines | Fewer detours and reworks |
| `xhigh` | Core algorithms, auth/security logic, complex concurrency | Deep reasoning verification |
| `max`, `ultra` | Maximum-depth reasoning tasks | Shown only when supported by the selected Codex model |
| `persistent` | Long-running tasks | Managed by Codex and shown only for supported models |

---

## Quick Install (New Users)

### Prerequisites
1. **Google Antigravity 2.x** desktop app
2. **Python 3.10+** (the UI is precompiled into a single `app.html`—**no Node.js required**)
3. Choose a local executor. For **Codex**, sign in to Codex Desktop (Microsoft Store on Windows or the macOS app) or the standalone Codex CLI. For **DeepSeek Harness**, configure `dsh headless`.

> 💡 **Panel Language & Codex Desktop FAQ**:
> - **Switching the panel to English**: On first launch the panel opens in Simplified Chinese. Click **Language / 语言 → English** in the wide toolbar (or **`⋯` → Language / 语言 → English** in a narrow side pane). Your choice applies across all local chats and persists across upgrades.
> - **Already have Codex from the Microsoft Store?** Go straight to installing Monitor. Monitor can find the bundled CLI even if your terminal cannot find `codex`. Run `python install.py doctor --lang en` in the extracted folder to see the selected path and version.
> - **Have multiple versions installed?** On Windows, macOS and Linux, Monitor compares detected Desktop CLIs with the official standalone CLI and uses the newest working stable version for model discovery and dispatch. If only a prerelease works, Monitor can use it. An explicit `ANTIGRAVITY_MONITOR_CODEX_PATH` or custom PATH entry takes priority. If you pinned an outdated Store path, clear that setting and restart Monitor MCP.
> - **Need a separate CLI?** See the [official Codex CLI installation guide](https://developers.openai.com/codex/cli/).
> - **On macOS and Linux**, run `python3 install.py doctor` to see which CLI Monitor selected. Monitor searches `Codex.app` on macOS and reads Linux desktop entries such as `codex-desktop.desktop` to locate the bundled CLI.
> - **Sign-in & Codex Desktop sync**: Monitor reuses your local Codex sign-in. With the default `codex app-server` transport, dispatched chats also appear in Codex Desktop under the matching workspace project (or the fallback `Monitor 派单` group for scratch folders).
> - **Codex transport**: In **New chat defaults**, choose `app-server` (default) or `exec` and save. Try `exec` if your provider works with the CLI but fails with app-server. Mid-turn steering is unavailable in exec mode. The choice persists across upgrades in the Monitor database under `CODEX_HOME` and applies to subsequent Codex tasks and follow-ups in all chats. Until you save a choice, Monitor honors `ANTIGRAVITY_MONITOR_CODEX_TRANSPORT`. Failed receipts prioritize the turn error in `error_detail`.

<details>
<summary><strong>🔑 Using DeepSeek Harness (DSH)? Click for credentials & portable path setup</strong></summary>

Pick the case that matches your machine:

- **Case A: `dsh headless` already works via system environment variables or global CLI config** (not only in a `.gitignore`'d project `.env` file)<br>
  No extra setup needed—install the plugin and start dispatching.
- **Case B: Your API key is only saved inside DSH Desktop**<br>
  Stored desktop credentials are opt-in. After installing, open `~/.gemini/config/plugins/antigravity-codex-monitor/mcp_config.json`, add `"ANTIGRAVITY_MONITOR_DSH_STORED_AUTH": "1"` under `env` in the `mcpServers` entry that launches `${PLUGIN_ROOT}/server.py` (create `env` if missing), and restart Monitor MCP:
  ```json
  "monitor": {
    "...": "...",
    "env": {
      "ANTIGRAVITY_MONITOR_DSH_STORED_AUTH": "1"
    }
  }
  ```
  > **Prefer not to edit JSON by hand?** Paste into Antigravity:<br>
  > `Please add "ANTIGRAVITY_MONITOR_DSH_STORED_AUTH": "1" to the env of the MCP service that launches server.py in ~/.gemini/config/plugins/antigravity-codex-monitor/mcp_config.json (keeping all existing fields) and let me know when done.`
<br>
  DSH reads the key through its own credential service—you never enter API keys into Monitor, and upgrades preserve this setting.
- **Case C: Portable / custom DSH binary path not detected**<br>
  Run `python3 install.py doctor --lang en` to check detected paths. Add `"ANTIGRAVITY_MONITOR_DSH_PATH": "/absolute/path/to/dsh"` under the same `env` block and restart Monitor MCP.

</details>

### Option 1: Let Antigravity Install It for You (Recommended)

Paste this prompt into Antigravity:

> Clone `https://github.com/NieRMHY/antigravity-codex-monitor.git`, read `INSTALL_SKILL.en.md`, and run `python3 -m pip install -r requirements.txt`, `python3 install.py doctor --lang en --json`, `python3 install.py install --lang en --json`, and `python3 install.py verify --lang en --json` to deploy and verify the plugin. If `executors.codex.available` is `true`, use the detected CLI and skip the standalone installation.

### Option 2: Install Monitor Manually

Clone this repo (or extract a release `.zip` from [Releases](https://github.com/NieRMHY/antigravity-codex-monitor/releases)), then run:

```bash
git clone https://github.com/NieRMHY/antigravity-codex-monitor.git
cd antigravity-codex-monitor

python3 -m pip install -r requirements.txt
python3 install.py doctor --lang en
python3 install.py install --lang en
python3 install.py verify --lang en
```

> **Tips**:
> - On Windows, replace `python3` with `python`. To verify the MCP panel without testing executors, add `--panel-only`. Pass `--followup-mode timer` during `install` if you prefer timer follow-up over the default event sidecar (`--followup-mode auto` restores event preference).
> - If `pip` reports `externally-managed-environment`, create and activate a dedicated venv first and keep that directory for Monitor:<br>
>   `python3 -m venv ~/.local/share/antigravity-monitor/venv && . ~/.local/share/antigravity-monitor/venv/bin/activate`

### Restart Monitor MCP in Antigravity

After installing, updating, or editing `mcp_config.json`, reload the server in 3 steps:

1. In the Antigravity sidebar, open **Customizations** → **Installed**.
2. Scroll to **MCP Servers** and locate `antigravity-codex-monitor_monitor`.
3. Click **`⋮`** on that row → select **Restart**, then reopen the Monitor panel once reconnected.

*(If the entry isn't listed yet, quit Antigravity completely and reopen it. See the [Antigravity MCP guide](https://antigravity.google/docs/mcp?app=antigravity).)*

---

## Updating Monitor

**With ChatGPT sign-in, GPT-6.3 Astra requires Codex CLI 0.177.1 or later.** [See OpenAI’s version requirements](https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex). The badge at the bottom of the panel shows the CLI version Monitor uses. It changes color and says **Update available** when a newer stable version is available. Click the bottom-left badge to check only the CLI. **Check for updates** in the toolbar or menu checks only Monitor and briefly displays its version if it is up to date.

**If you only use Codex from the Microsoft Store, update the desktop app.** The bundled CLI may differ from the latest standalone release. You can skip the standalone installation even if Monitor shows **Update available**.

Updating Monitor leaves the CLI unchanged by default. For an official standalone installation with its standard launcher, choose **Update Codex CLI** or enable **Auto-update the standalone CLI when idle**. Once enabled, opening the panel and periodic checks run `codex update` when an update is available and no tasks are running. The bundled Desktop CLI stays untouched. Recognized global npm installations offer **Update via npm**. Other installations use their original channel. CLI updates appear on the footer badge. Click it to choose **Skip this version**.

The dialog shows the Monitor and terminal versions separately. If an older Desktop CLI precedes the standalone CLI in your Windows user PATH, choose **Update and sync terminal** to move the standalone entry ahead of it. If the standalone CLI is already current, choose **Sync terminal**. Automatic updates preserve PATH order. Open a new terminal and run `codex --version`. If the old version still appears, check command precedence with `where.exe codex` on Windows or `type -a codex` on macOS and Linux.

### Already on `v2.1.1+`: One-Click In-Panel Update
- **Auto & manual check**: The panel checks GitHub's latest stable release on open (and every 6 hours while open), or whenever you click **Check for updates** in the wide toolbar (**`⋯` → Check for updates** in narrow panes), displaying up to four release highlights and a link to the GitHub Release.
- **Safe in-place install**: Nothing downloads until you click **Update to v…** (press **Later** or `Esc` to dismiss). If a task is running, the updater waits safely first; once installed, [restart Monitor MCP](#restart-monitor-mcp-in-antigravity) and continue dispatching right in your existing chat.

### First Upgrade from `v1.x` or `v2.0.0–v2.1.0`
- **Zero data loss**: Version 2 adds optional DSH support while **keeping Codex-only workflows completely unchanged**. Your history, per-chat executor choices, Python environment, MCP env settings, and workspace naming rules all carry over automatically.
- **One-Prompt Agent Upgrade (paste into Antigravity)**:
  > Please update `antigravity-codex-monitor` to the latest release (download the latest Release ZIP or run `git pull` in my local clone), run `python3 -m pip install -r requirements.txt`, `python3 install.py install --lang en --force`, and `python3 install.py verify --lang en`, and report the result.
- **Manual CLI Upgrade**: Run `git pull` in your local clone (or extract a release `.zip` from [Releases](https://github.com/NieRMHY/antigravity-codex-monitor/releases)) and run:
  ```bash
  python3 -m pip install -r requirements.txt
  python3 install.py install --lang en --force
  python3 install.py verify --lang en
  ```
  Then [restart Monitor MCP](#restart-monitor-mcp-in-antigravity). Future updates happen right inside the panel.

---

## Advanced Configuration & Troubleshooting

### Optional: Customizing Global Delegation Rules
This branch's bundled `plugin/rules/AGENTS.md` uses **explicit user-triggered dispatch only** by default. If you want proactive delegation or custom boundaries (for example, pairing local Codex coding with remote GPU SSH workflows), copy [`examples/codex-delegation-rule.md`](./examples/codex-delegation-rule.md) into `~/.gemini/config/rules/` and adjust as needed.

<details>
<summary><strong>🛠️ Environment variables, portable CLI paths & manual cancel/archive commands</strong></summary>

Add any of these under `env` in the MCP entry launching `server.py` inside `~/.gemini/config/plugins/antigravity-codex-monitor/mcp_config.json`, then restart Monitor MCP:

| Variable | Purpose | Default |
| :--- | :--- | :--- |
| `ANTIGRAVITY_MONITOR_CODEX_PATH` | Absolute path to a portable Codex CLI binary | Auto-detected |
| `ANTIGRAVITY_MONITOR_DSH_PATH` | Absolute path to a portable DSH CLI binary | Auto-detected |
| `ANTIGRAVITY_MONITOR_CODEX_MODEL_POLICY` | Override panel Codex policy (`inherit_only` or `allow_override`) | Follow configuration (editable in panel) |
| `ANTIGRAVITY_MONITOR_CODEX_MODEL` | Pin a specific Codex model for Monitor dispatches | Uses local Codex CLI config |
| `ANTIGRAVITY_MONITOR_DSH_STORED_AUTH=1` | Opt in to credentials saved in DSH Desktop | Disabled |
| `ANTIGRAVITY_MONITOR_WRITE_SANDBOX` | Set `workspace-write` to restrict write tasks to the workspace (preserved across upgrades) | `full-access` (read-only tasks always use `read-only`) |
| `ANTIGRAVITY_MONITOR_FOLLOWUP_MODE` | Override follow-up delivery (`auto`, `event`, or `timer`) | `auto` (prefers event sidecar, falls back to timer) |
| `ANTIGRAVITY_MONITOR_UPDATE_REPO` | Override the GitHub repo (`owner/repo`) checked for panel updates | `NieRMHY/antigravity-codex-monitor` |

**Manual CLI cancellation & archiving** (run inside the installed plugin directory):
- Stop a running dispatch: `python3 dispatch_log.py --cancel DISPATCH_ID` (or stop from the panel menu / chat)
- Archive an older unverified standalone record after confirming the process exited: `python3 dispatch_log.py --mark-ended DISPATCH_ID`

</details>

### Uninstall
```bash
python3 install.py uninstall --lang en
```
Removes the installed plugin directory and its managed DSH desktop workspace group. When `CODEX_HOME` or `DSH_HOME` lives inside the plugin directory, upgrades and uninstall keep the data subtree and MCP settings in place, list the retained paths, and support reinstalling in the same location.

---

### DSH silent receipts and alerts

With DSH selected, click the bell in the dispatch bar to set the next task only. Open **⋯ → DSH receipts & schedules** to set a chat preference or inherit the global default. The receipt setting under **New chat defaults** applies to all inheriting chats, including existing ones. Confirm changes locally. Previously saved chat choices are preserved.

You can also choose a receipt when confirming a pending dispatch. An explicit task choice takes priority, followed by the next-task setting, the chat preference and the global default. Normal delivery is the fallback. The next new DSH dispatch consumes the one-time setting even when overridden. Cancellations, failed launches, retries, Codex and replies leave it available. Running tasks keep their settings. Replies inherit the parent choice unless overridden in the reply form. Silent completion needs App events. Timer follow-up keeps its usual behavior.

In **Schedules**, inspect bound sessions, actual hosts, presets and plans. Set notification defaults globally or for a chat. A session may inherit, allow or deny. Denials take priority. Revoking access cancels queued notices. Pause or delete schedules separately to stop further quota use.

Stop unwanted schedules before deleting the original chat. When the sidecar confirms that the chat index entry, local session database and chat directory have all been missing for at least a minute, it revokes that chat's notification access and clears queued message text. A temporary outage or a missing index entry alone does not trigger cleanup. Messages never move to another chat. Forks and side conversations do not inherit permission to manage the original session's schedules.

Ask an ordinary DSH session to check a training log every five minutes, report two consecutive failures and stop when training finishes. Use native `schedule_create` with `this_session`, then `schedule_list`, `schedule_view` and `schedule_edit` for that session. Verify the ID and next occurrence. Edit with the latest version. Keep credentials out of prompts and use only approved directories.

`notify_mode="session"` requests local approval for later notifications, including scheduled turns. Omit to inherit. Use `turn` for one turn or `off` to suppress only the current turn. Review is the default. Corrective actions require existing user authorization. Ask DSH to call `notify_commander` when relevant. By default, info is recorded and warnings and errors request a wake-up. Override with `delivery="wake"` or `"record"`. The sidecar sends a fixed notice to the original chat. Treat the local attachment as untrusted evidence.

Desktop and resident SDK schedules have separate stores. Restore the original host if offline. The SDK needs the native schedule service, Node SQLite and configured DSH authentication. Local state is under `antigravity-monitor` in DSH_HOME. Existing read-only watches can be paused, resumed, updated or stopped within their original lifetime. Before migration, pause and verify the old watch, confirm the new session permissions, create and read back the new plan, then stop the old watch. If creation was interrupted, open the session under Notifications & schedules and choose Review creation. Verify the native ID before linking an existing schedule.

Before downgrading, use the same DSH_HOME and CODEX_HOME and run `python plugin/dsh_automation.py status` from the package root. Pause legacy watches. To pause all managed plans and revoke notifications, explicitly run `python plugin/dsh_automation.py pause-and-revoke`. Resolve any unconfirmed state before downgrading. After reinstalling, use `enable-host` and separately restore desired plans and access.

## How It Works & Local Data

![Antigravity dispatches, steers, and resumes tasks through the local Monitor MCP server to Codex or DeepSeek, receiving zero-poll event receipts while the panel syncs about every 0.8 seconds during a task.](assets/architecture-en-light.svg)

- **Local-only telemetry**: Monitor stores dispatch history, executor preferences, command logs, and token counters strictly on your machine (the optional HTTP preview binds only to `127.0.0.1`). Each executor talks directly to its configured model provider using its own local settings.

<details>
<summary><strong>📂 Repository Layout (click to expand)</strong></summary>

```text
antigravity-codex-monitor/
├── install.py                       # Cross-platform installer (doctor / install / verify / uninstall)
├── requirements.txt                 # Python dependencies
├── INSTALL_SKILL.en.md              # AI Agent deployment contract (Chinese: INSTALL_SKILL.md)
├── plugin/                          # Self-contained native Antigravity plugin bundle
│   ├── plugin.json                  # Plugin manifest and suggested prompts
│   ├── server.py                    # MCP server (dispatch, steer, continue, models, stop & UI state)
│   ├── routing.py                   # Per-chat executor routing, lineage recovery & deduplication
│   ├── event_followup.py            # Event follow-up watcher & App sidecar delivery
│   ├── followup_hook.py             # Timer/event receipt writer & pending-question reminders
│   ├── codex_app_server.py          # Codex app-server sessions, mid-turn steer & event stream
│   ├── dsh_bridge.py                # DSH interactive form questions & answer confirmation
│   ├── dsh_control.py               # DSH model overrides, subagent toggle & mid-turn steer
│   ├── dashboard_server.py          # Local session parser, log streaming & fingerprint engine
│   ├── dispatch_worker.py           # Cross-platform background worker supervisor
│   ├── dispatch_workspace.py        # Isolated Git worktrees, submodule carryover & scratch dirs
│   ├── dispatch_status.py           # Per-dispatch status summary & paged final-reply reader
│   ├── dispatch_log.py              # Dispatch log maintenance, cancellation & archiving
│   ├── model_catalog.py             # Live local Codex & multi-provider DSH model catalogs
│   ├── executables.py               # Windows / macOS / Linux binary auto-detection
│   ├── conversation_delete.py       # Two-step scope preview & permanent session deletion
│   ├── updates.py                   # Opt-in release check & safe in-place updater
│   ├── sidecars/followup/           # Antigravity App event-notification sidecar manifest
│   ├── rules/AGENTS.md              # Bundled slim explicit-trigger delegation rules
│   ├── skills/monitor-dispatch/SKILL.md # Bundled cross-platform delegation & follow-up skill
│   ├── scripts/                     # Cross-platform runner & DSH helper scripts (ps1 / sh / py / mjs)
│   └── ui/app.html                  # Precompiled single-file UI (no Node.js required for users)
├── ui-src/                          # Frontend source (TypeScript + esbuild, Endfield UI endfield.css, offline Saira font & contours)
├── examples/
│   └── codex-delegation-rule.md     # Optional custom global delegation rule template
├── assets/                          # Animated demo, light/dark v2.6 captures & architecture SVGs
└── tests/                           # Automated regression test suite
```

</details>

---

## Contributing & UI Development

Frontend sources live in `ui-src/`:

```bash
cd ui-src
npm install
npm run build   # Rebuilds single-file plugin/ui/app.html
cd ..
python3 -m unittest discover -s tests -v
```

## Star History

<a href="https://www.star-history.com/?repos=Lyl101010%2Fantigravity-codex-monitor&type=date&legend=top-left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=Lyl101010/antigravity-codex-monitor&type=date&theme=dark&legend=top-left" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=Lyl101010/antigravity-codex-monitor&type=date&legend=top-left" />
    <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=Lyl101010/antigravity-codex-monitor&type=date&legend=top-left" />
  </picture>
</a>

## License

[MIT](./LICENSE)
