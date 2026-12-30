import { wireToolLoading } from './tool-loading';
import { language, tr } from './language';
type Notice = {from_version: string; to_version: string; message: string; message_key?: string};
type Channel = 'monitor' | 'cli';
type CliStatus = {
  current: string; latest: string; minimum: string; below_minimum: boolean; has_update: boolean;
  supported: boolean; auto_enabled: boolean; separate: boolean;
  terminal: string; terminal_path: string; terminal_update: boolean; monitor_update: boolean;
  npm_update?: boolean; standalone?: string; standalone_update?: boolean;
  can_install: boolean; path_change: boolean; failed?: boolean; sync_failed?: boolean;
};
export type UpdateState = {
  installed_version: string;
  tool_loading?: {status: string; mode?: string; eager?: string[]; lazy?: string[]; disabled?: string[];
    undo_available?: boolean; migrated?: boolean};
  cli?: CliStatus;
  latest_release_version?: string;
  available_version?: string;
  release_highlights?: string[];
  localized_highlights?: Partial<Record<typeof language, string[]>>;
  reload_required?: boolean;
  runtime_file?: string;
  runtime_error?: 'manifest' | 'files' | 'recovering' | 'conflict';
  upgrade_notice?: Notice | null;
  major_update?: Notice | null;
  waiting_for_tasks?: boolean;
  check_error?: string;
  error?: string;
};
export type UpdateAction = 'check' | 'install' | 'dismiss' | 'cli';
type Call = (action: UpdateAction, args: Record<string, string>) => Promise<UpdateState>;
const SIX_HOURS = 6 * 60 * 60 * 1000;

export function wireUpdates(call: Call) {
  const bar = document.getElementById('release-update')!;
  const message = document.getElementById('release-message')!;
  const toast = document.getElementById('release-toast')!;
  const button = document.getElementById('release-action') as HTMLButtonElement;
  const dialog = document.getElementById('release-dialog') as HTMLDialogElement;
  const notes = document.getElementById('release-notes')!;
  const badge = document.getElementById('cli-badge') as HTMLButtonElement | null;
  const cliInstall = document.getElementById('cli-install') as HTMLButtonElement | null;
  const cliAuto = document.getElementById('cli-auto') as HTMLInputElement | null;
  const installButton = document.getElementById('release-install') as HTMLButtonElement;
  const migration = document.getElementById('major-upgrade')!;
  const migrationTitle = document.getElementById('major-title')!;
  const migrationBody = document.getElementById('major-message')!;
  const dismiss = document.getElementById('major-dismiss') as HTMLButtonElement;
  const checkButtons = ['check-update-btn', 'menu-check-update'].map(id => document.getElementById(id) as HTMLButtonElement);
  const tools = wireToolLoading();
  let state: UpdateState = {installed_version: ''};
  let actionError = '';
  let toastTimer = 0;
  let installing = false;
  let checking = false;
  let waiting = '';
  let retry = 0;
  let waitId = 0;
  let channel: Channel = 'monitor';
  let offerPending = false;
  let deferredVersion = '';
  let deferredCli = '';
  let localCli = '';
  let refreshPending = false;
  let cliBusy = false;
  let cliMessage = '';
  const preferenceKey = 'ag_monitor_deferred_release';
  const cliKey = 'ag_monitor_skipped_cli_version';
  const skip = document.getElementById('cli-skip') as HTMLButtonElement | null;
  try {
    deferredVersion = localStorage.getItem(preferenceKey) || '';
    deferredCli = localStorage.getItem(cliKey) || '';
  } catch { /* Storage is optional in the host. */ }

  function cliOffer(): string {
    const cli = state.cli;
    if (!cli || (!cli.has_update && !cli.below_minimum)) return '';
    return cli.latest || cli.minimum;
  }

  function drawBadge(): void {
    if (!badge) return;
    const cli = state.cli;
    const version = localCli || cli?.current;
    badge.hidden = !version && !cli;
    document.getElementById('monitor-version')!.textContent = state.installed_version ? 'Monitor v' + state.installed_version : '';
    badge.disabled = checking || installing || cliBusy || !!waiting;
    const skipped = !!deferredCli && deferredCli === cliOffer();
    badge.dataset.tone = cli?.below_minimum ? 'old' : !skipped && cli?.has_update ? 'new' : '';
    badge.title = tr("检查 Codex CLI 更新");
    document.getElementById('cli-version')!.textContent = 'Codex CLI ' + (version || tr("未检测到"));
    document.getElementById('cli-new')!.textContent = cliBusy ? tr("更新中…")
      : skipped ? '' : cli?.terminal_update && !cli.monitor_update ? tr("终端有新版")
      : cli?.standalone_update && !cli.monitor_update ? tr("独立版有新版")
      : cli?.has_update ? tr("有新版") : cli?.below_minimum ? tr("需升级") : '';
  }

  function drawCli(cli: CliStatus): void {
    document.getElementById('cli-requirement-box')!.hidden = !cli.below_minimum;
    document.getElementById('cli-requirement')!.textContent = cli.below_minimum
      ? tr("使用 ChatGPT 登录时，GPT-6.3 Astra 需要 Codex CLI {0} 或更高版本。", cli.minimum) : '';
    document.getElementById('cli-warning')!.textContent = cli.below_minimum
      ? tr("当前版本为 {0}，请先升级再使用 GPT-6.3 Astra。", cli.current) : '';
    const versionText = (version: string, available: boolean) => !version ? tr("未检测到")
      : available && cli.latest ? tr("{0}，可更新到 {1}", version, cli.latest) : version;
    document.getElementById('cli-active')!.textContent = tr("Monitor 使用的版本：{0}", versionText(cli.current, cli.monitor_update));
    const terminal = document.getElementById('cli-terminal')!;
    terminal.textContent = tr("终端默认版本：{0}", versionText(cli.terminal, cli.terminal_update));
    terminal.title = cli.terminal_path;
    const details = [];
    if (!cli.latest) details.push(tr("暂时无法获取 CLI 最新版本。"));
    else if (!cli.has_update && cli.current === cli.latest && cli.terminal === cli.latest) details.push(tr("当前已是最新正式版。"));
    if (cli.separate && cli.standalone && cli.standalone !== cli.terminal && cli.standalone_update) {
      details.push(tr("独立版 {0} 可更新到 {1}。", cli.standalone, cli.latest));
    }
    if (cli.separate && (cli.has_update || cli.auto_enabled)) details.push(tr("当前使用桌面端自带的 CLI。更新会升级独立版，Monitor 会优先使用较新的正式版。"));
    if (!cli.supported && !cli.npm_update && (cli.monitor_update || cli.below_minimum || !cli.current)) details.push(tr("请通过原安装方式更新 Codex CLI，并检查指定的路径。"));
    if (cli.path_change) details.push(tr("点击同步会在用户 PATH 中将独立版移到桌面端 CLI 前面。"));
    if (!cli.terminal || (cli.terminal_update && (!cli.can_install || cli.failed))) {
      if (cli.terminal_path) details.push(tr("终端入口为 {0}。", cli.terminal_path));
      details.push(tr("请更新终端默认的 CLI，或将新版目录移到 PATH 前面，然后新开终端运行 codex --version。"));
    }
    document.getElementById('cli-detail')!.textContent = details.join(' ');
    document.getElementById('cli-auto-label')!.hidden = !cli.supported && !cli.auto_enabled;
    cliAuto!.checked = cli.auto_enabled;
    cliAuto!.disabled = cliBusy || checking;
    cliInstall!.hidden = !cli.can_install;
    cliInstall!.textContent = cli.npm_update ? tr("通过 npm 更新") : cli.path_change
      ? cli.standalone_update === false ? tr("同步终端") : tr("更新并同步终端")
      : tr("更新 Codex CLI");
    cliInstall!.disabled = cliBusy || checking;
    document.getElementById('cli-result')!.textContent = cliBusy ? tr("更新中…") : cliMessage;
  }

  function showOffer(): void {
    const version = channel === 'monitor' && !state.check_error ? state.available_version : '';
    const cli = channel === 'cli' ? state.cli : undefined;
    if (!offerPending || (!version && !cli) || document.hidden || (!dialog.open && document.querySelector('dialog[open]'))) return;
    offerPending = false;
    if (badge) {
      document.getElementById('release-cli')!.hidden = !cli;
      document.getElementById('release-section')!.hidden = !version;
      document.getElementById('release-label')!.textContent = version ? tr("Monitor 有新版本")
        : cli?.has_update ? tr("Codex CLI 有新版") : tr("检查更新");
      document.getElementById('release-later')!.textContent = version || (cli && cliOffer()) ? tr("稍后再更新") : tr("关闭");
      if (skip) {
        skip.hidden = !cli || !cliOffer() || deferredCli === cliOffer();
        skip.disabled = cliBusy;
      }
      if (cli) drawCli(cli);
    }
    document.getElementById('release-current')!.textContent = version ? tr("当前 v") + state.installed_version
      : '';
    document.getElementById('release-title')!.textContent = version ? 'v' + version
      : cli?.has_update ? 'v' + cli.latest : 'Codex CLI';
    const link = document.getElementById('release-link') as HTMLAnchorElement;
    // Modify by MHY, 指向自有 GitHub 仓库 Release 页面
    if (version) link.href = 'https://github.com/NieRMHY/antigravity-codex-monitor/releases/tag/v' + encodeURIComponent(version);
    const highlights = version ? (state.localized_highlights?.[language] ?? state.release_highlights ?? []) : [];
    notes.replaceChildren(...highlights.map(text => {
      const item = document.createElement('li');
      item.textContent = text;
      return item;
    }));
    notes.hidden = !highlights.length;
    document.getElementById('release-empty')!.hidden = !version || !!highlights.length;
    const major = document.getElementById('release-major')!;
    major.textContent = version && state.major_update ? tr(state.major_update.message_key || state.major_update.message) : '';
    major.hidden = !major.textContent;
    installButton.hidden = !version;
    if (version) installButton.textContent = tr("更新到 v") + version;
    if (!dialog.open) dialog.showModal();
  }

  function deferOffer(): void {
    if (channel === 'monitor') deferredVersion = state.available_version || '';
    try {
      if (channel === 'monitor') localStorage.setItem(preferenceKey, deferredVersion);
    } catch { /* Keep the choice for this panel. */ }
    offerPending = false;
    dialog.close();
  }

  function showCheckToast(text: string): void {
    window.clearTimeout(toastTimer);
    toast.textContent = text;
    if (text) toastTimer = window.setTimeout(() => { toast.textContent = ''; }, 3000);
  }

  function cancelWaiting(): void {
    waitId++;
    window.clearTimeout(retry);
    showCheckToast('');
    waiting = '';
    draw();
    refreshLocalStatus();
  }
  let lastCheck = -Infinity;
  let revision = 0;

  function draw(): void {
    drawBadge();
    for (const control of checkButtons) control.disabled = checking || installing || cliBusy || !!waiting;
    installButton.disabled = cliBusy;
    if (channel === 'cli' && state.cli && dialog.open) drawCli(state.cli);
    const notice = state.upgrade_notice;
    migration.hidden = !notice;
    if (notice) {
      migrationTitle.textContent = tr("Monitor 已从 v{0} 升级到 v{1}", notice.from_version, notice.to_version);
      migrationBody.textContent = tr(notice.message_key || notice.message);
    }
    const available = state.available_version;
    bar.hidden = !actionError && !state.reload_required && !waiting && !installing;
    const reload = state.runtime_error === 'conflict'
      ? tr("恢复更新时发现文件冲突，已暂停派单。请用完整安装包强制重装，安装程序会先备份冲突文件。")
        + (state.runtime_file ? tr("冲突文件：{0}", state.runtime_file) : '')
      : state.runtime_error === 'recovering'
      ? tr("任务结束或文件解除占用后，更新会自动继续。你可以先查看历史记录。")
      : state.runtime_error === 'manifest'
      ? tr("无法验证 plugin.json，已暂停新派单。请修复插件清单。")
      : state.runtime_error === 'files'
        ? tr("无法读取运行文件，已暂停新派单。请检查安装目录。")
        : tr("已安装 v{0}，当前面板仍在使用旧版。请重新加载 Monitor 插件，再打开面板。", state.installed_version);
    message.textContent = installing ? tr("正在下载、安装并验证新版…")
      : waiting ? tr("任务还在运行。完成后将更新到 v{0}，等待期间请保持面板打开。", waiting)
      : state.reload_required ? reload : actionError;
    button.hidden = installing || !!state.reload_required || (!waiting && !available);
    button.disabled = installing;
    button.textContent = waiting ? tr("取消等待") : tr("查看更新");
  }

  async function manageCli(action: 'npm' | 'enable' | 'disable' | 'install' | 'sync' | 'auto'): Promise<void> {
    if (cliBusy || installing || !state.cli || (action !== 'auto' && (!dialog.open || channel !== 'cli'))) return;
    cliBusy = true;
    cliMessage = '';
    draw();
    try {
      const result = await call('cli', {action, version: state.cli.latest});
      if (result.cli) {
        state.cli = result.cli;
        localCli = result.cli.current;
      }
      if (result.waiting_for_tasks) cliMessage = tr("任务运行中，请在结束后重试。");
      else if (action === 'install' || action === 'npm' || action === 'auto' || action === 'sync') {
        if (state.cli.sync_failed) cliMessage = tr("独立版已更新，终端同步失败。请检查用户 PATH。");
        else if (state.cli.failed) cliMessage = tr("升级未完成，请检查安装权限和路径后重试。");
        else if (!state.cli.terminal || state.cli.terminal_update) cliMessage = tr("独立版已更新，终端默认版本仍需确认。");
        else if (!state.cli.has_update) cliMessage = tr("已更新 Codex CLI。请新开终端使用新版。");
      }
    } catch (err) {
      cliMessage = err instanceof Error ? err.message : tr("更新失败，请稍后重试。");
    } finally {
      cliBusy = false;
      draw();
      if (dialog.open) { offerPending = true; showOffer(); }
      else if (cliMessage && action !== 'auto') showCheckToast(cliMessage);
      refreshLocalStatus();
    }
  }

  // An external CLI replacement is a status refresh, never a new update
  // offer or permission to install. Keep an open Monitor dialog untouched.
  function refreshLocalStatus(): void {
    if (!refreshPending || checking || installing || cliBusy || waiting || state.reload_required) return;
    refreshPending = false;
    void check('cli', false, true);
  }

  async function check(target: Channel | 'both' = 'both', manual = false, refreshOnly = false): Promise<void> {
    if (checking || installing || cliBusy || waiting || (dialog.open && !refreshOnly)) return;
    checking = true;
    const snapshot = revision;
    if (target === 'both') lastCheck = Date.now();
    if (manual) showCheckToast(target === 'cli' ? tr("正在检查 Codex CLI 更新…") : tr("正在检查 GitHub 正式版…"));
    draw();
    try {
      const args: Record<string, string> = {};
      if (manual) args.manual = 'true';
      if (target !== 'both') args.target = target;
      const next = await call('check', args);
      if (snapshot !== revision) return;

      // A manual check never replaces the other channel's status or dismissal.
      if (target !== 'cli') {
        state = {...next, cli: state.cli};
        actionError = '';
      }
      if (target !== 'monitor') {
        state.cli = next.cli;
        if (!refreshPending) localCli = next.cli?.current ?? localCli;
        cliMessage = '';
        if (target === 'cli') {
          state.installed_version = next.installed_version;
          state.reload_required = next.reload_required;
          state.runtime_error = next.runtime_error;
          state.runtime_file = next.runtime_file;
        }
        if (refreshOnly) {
          if (dialog.open && channel === 'cli' && next.cli) { offerPending = true; showOffer(); }
          return;
        }
        if (!manual && !refreshPending && !next.reload_required && next.cli?.auto_enabled
            && (!deferredCli || deferredCli !== cliOffer())
            && (next.cli.standalone_update ?? (next.cli.can_install && !next.cli.path_change))) {
          await manageCli('auto');
        }
      }

      const monitorOffer = target !== 'cli' && next.available_version && !next.check_error
        && (manual || next.available_version !== deferredVersion);
      const cliPrompt = manual && target === 'cli' && state.cli;
      // Show one update at a time. A pending CLI update remains on the badge.
      offerPending = !next.reload_required && !!(monitorOffer || cliPrompt);
      if (offerPending) {
        channel = monitorOffer ? 'monitor' : 'cli';
        showOffer();
      }
      if (manual) {
        if (target === 'cli') showCheckToast(next.cli ? '' : tr("暂时无法获取 CLI 最新版本。"));
        else if (next.check_error) showCheckToast(next.check_error);
        else if (next.available_version || next.reload_required) showCheckToast('');
        else showCheckToast(tr("已经是最新版 v") + next.installed_version);
      }
    } catch {
      if (manual && snapshot === revision) showCheckToast(target === 'cli'
        ? tr("暂时无法获取 CLI 最新版本。") : tr("检查失败，请稍后再试。刚完成升级时，请先重新加载 Monitor MCP。"));
    } finally {
      checking = false;
      draw();
      refreshLocalStatus();
    }
  }

  async function apply(version: string): Promise<void> {
    if (installing) return;
    revision++;
    const intent = waitId;
    installing = true;
    actionError = '';
    showCheckToast('');
    draw();
    try {
      const next = await call('install', {version});
      if (next.waiting_for_tasks) {
        if (intent !== waitId) return;
        waiting = version;
        retry = window.setTimeout(() => void apply(version), 15000);
      } else {
        waiting = '';
        state = {...next, cli: state.cli};
      }
    } catch (err) {
      waiting = '';
      const reason = err instanceof Error ? err.message : String(err);
      const disconnected = /\bEOF\b|connection closed|disconnected|failed to call MCP tool|MCP.*(?:断开|关闭)/i.test(reason);
      actionError = disconnected ? tr("更新时连接中断。请重载 Monitor 插件并重新打开面板，检查版本。")
        : reason || tr("更新失败，请稍后重试。");
      // Only read status after a dropped response. Never replay the install.
      for (const delay of disconnected ? [0, 900, 2200] : [0]) {
        if (delay) await new Promise(resolve => window.setTimeout(resolve, delay));
        try {
          const current = await call('check', {target:'monitor'});
          state = {...current, cli: state.cli};
          if (current.installed_version === version) {
            actionError = '';
            if (!current.reload_required) showCheckToast(tr("已经是最新版 v") + version);
            break;
          }
        } catch { /* Wait for the host to reconnect. */ }
      }
    } finally {
      installing = false;
      draw();
      refreshLocalStatus();
    }
  }

  button.onclick = () => {
    if (waiting) {
      cancelWaiting();
    } else if (state.available_version) {
      channel = 'monitor';
      offerPending = true;
      showOffer();
    }
  };
  document.getElementById('release-later')!.onclick = deferOffer;
  if (skip) skip.onclick = () => {
    if (channel !== 'cli' || !dialog.open || !cliOffer() || cliBusy) return;
    deferredCli = cliOffer();
    try { localStorage.setItem(cliKey, deferredCli); } catch { /* Session only. */ }
    deferOffer();
    drawBadge();
  };
  if (badge) badge.onclick = () => void check('cli', true);
  if (cliInstall) cliInstall.onclick = () => void manageCli(state.cli?.npm_update ? 'npm' : state.cli?.path_change ? 'sync' : 'install');
  if (cliAuto) cliAuto.onchange = () => void manageCli(cliAuto.checked ? 'enable' : 'disable');
  dialog.oncancel = event => { event.preventDefault(); deferOffer(); };
  installButton.onclick = () => {
    if (!dialog.open || channel !== 'monitor' || !state.available_version || cliBusy || state.check_error) return;
    dialog.close();
    void apply(state.available_version);
  };
  document.addEventListener('close', showOffer, true);
  dismiss.onclick = async () => {
    const notice = state.upgrade_notice;
    if (!notice) return;
    dismiss.disabled = true;
    try {
      const next = await call('dismiss', {from_version: notice.from_version, to_version: notice.to_version});
      revision++;
      state.upgrade_notice = next.upgrade_notice;
    } catch {
      actionError = tr("提醒暂未关闭，请稍后再试。");
    } finally { dismiss.disabled = false; draw(); }
  };
  for (const control of checkButtons) {
    control.hidden = false;
    control.onclick = () => void check('monitor', true);
  }
  const timer = window.setInterval(() => {
    if (!document.hidden && document.documentElement?.dataset?.panelSuspended !== 'true') void check();
  }, SIX_HOURS);
  document.addEventListener('visibilitychange', () => {
    showOffer();
    if (!document.hidden && Date.now() - lastCheck >= SIX_HOURS) void check();
  });
  window.addEventListener('pagehide', cancelWaiting);
  return {cancelWaiting, showHint: showCheckToast,
    runtime(next: Pick<UpdateState, 'installed_version' | 'reload_required' | 'runtime_error' | 'runtime_file' | 'tool_loading'>) {
      tools.update(next.tool_loading);
      if (installing || (!next.installed_version && !next.runtime_error)) return;
      const changed = !!next.reload_required !== !!state.reload_required || next.runtime_error !== state.runtime_error || next.runtime_file !== state.runtime_file;
      if (!changed && next.installed_version === state.installed_version) return;
      if (changed) revision++;
      state.installed_version = next.installed_version;
      state.reload_required = next.reload_required;
      state.runtime_error = next.runtime_error;
      state.runtime_file = next.runtime_file;
      if (next.reload_required) {
        cancelWaiting();
        offerPending = false;
        if (dialog.open && channel === 'monitor') dialog.close();
      }
      draw();
    }, localVersion(version?: string) {
    if (!version || cliBusy || localCli === version) return;
    localCli = version;
    if (state.cli && state.cli.current !== version) refreshPending = true;
    drawBadge();
    refreshLocalStatus();
  }, dispose() { window.clearInterval(timer); cancelWaiting(); }, redraw() {
    tools.redraw();
    draw();
    if (dialog.open) { offerPending = true; showOffer(); }
  }, opened() { if (Date.now() - lastCheck >= 60000) void check(); }};
}
