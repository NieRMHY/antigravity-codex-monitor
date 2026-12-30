import { panelIcon } from './panel-views';
import { bindPicker, bindSegments, type PickerOption } from './picker';
import { tr, language } from './language';

export type DshOptions = {
  agent?: string;
  permission?: string;
  group: string;
  target: string;
  name: string;
  mode: string;
  rounds: number;
  minutes: number;
};
export type Goal = {
  id: string;
  phase: string;
  rounds: number;
  limit: number;
  reason?: string;
  report_ms?: number;
};
type RecordTurn = {
  conversation_id?: string;
  dispatch_id?: string;
  native_session_id?: string;
  status: string;
  goal?: Goal;
  goal_attempt?: string;
  can_continue?: boolean;
  dsh_external_running?: boolean;
  continue_revision?: string;
};
type Props = {
  current: () => {
    conversation_id?: string;
    catalog_cwd?: string;
    workspace_mode?: string;
    dsh_options?: DshOptions;
    dsh_defaults?: DshOptions;
  };
  find: (id: string) => RecordTurn | undefined;
  escape: (v: unknown) => string;
  save: (args: Record<string, unknown>) => Promise<{ error?: string }>;
  call: (name: string, args: Record<string, unknown>) => Promise<Record<string, unknown>>;
};

export type SessionTarget = {
  conversation_id: string;
  dispatch_id: string;
  native_session_id: string;
};

export function goalPhaseLabel(phase: string): string {
  switch (phase) {
    case 'active': return tr('执行中');
    case 'complete': return tr('已完成');
    case 'blocked': return tr('阻塞');
    case 'paused': return tr('已暂停');
    case 'cleared': return tr('已清除');
    case 'interrupted': return tr('已中断');
    default: return phase;
  }
}

export function goalTools(t: RecordTurn, esc: Props['escape']) {
  if (!t.goal) return '';
  const g = t.goal;
  const action = (name: 'pause'|'resume'|'clear', label: string) =>
    `<button type="button" data-goal-action="${name}">${panelIcon(name)}${label}</button>`;
  const controls = g.phase === 'active' && t.status === 'running'
    ? action('pause',tr('暂停目标'))+action('clear',tr('清除目标'))
    : ['paused','blocked','interrupted'].includes(g.phase)&&t.can_continue&&!t.dsh_external_running
      ? action('resume',tr('恢复目标')) : '';
  const history = t.conversation_id && t.dispatch_id
    ? `<button type="button" class="goal-history-btn" data-checkpoints="${esc(t.dispatch_id)}" data-owner="${esc(t.conversation_id)}">${panelIcon('clock')}${tr('进度记录')}</button>` : '';
  return `<div class="goal-tools" data-tools-id="${esc(t.dispatch_id)}">
    <div class="goal-label">${panelIcon('goal')}${tr('长期目标')}
      <span class="pv-phase" data-phase="${esc(g.phase)}">${esc(goalPhaseLabel(g.phase))}</span>
      <span class="pv-count">${esc(g.rounds)} / ${esc(g.limit)} ${tr('轮')}</span></div>
    <div class="pv-goal-actions">${history}${controls}</div></div>`;
}

async function copy(value: string) {
  try {
    await navigator.clipboard.writeText(value);
    return true;
  } catch {}
  const el = document.createElement('textarea');
  el.value = value;
  el.style.cssText = 'position:fixed;opacity:0;left:0;top:0';
  (document.querySelector('#dispatch-tools:modal') || document.body).append(el);
  try {
    el.select();
    return document.execCommand('copy');
  } catch {
    return false;
  } finally {
    el.remove();
  }
}

export function wireTaskTools({ current, find, escape: esc, save, call }: Props) {
  const dialog = document.getElementById('dispatch-tools') as HTMLDialogElement;
  if (!dialog) return;
  const body = document.getElementById('tools-body')!;
  const message = document.getElementById('tools-message')!;
  let seq = 0;
  function show(title: string, html: string) {
    document.getElementById('tools-title')!.textContent = title;
    message.textContent = '';
    body.innerHTML = html;
    const back = dialog.querySelector<HTMLButtonElement>('.pv-back')!;
    back.hidden = !body.querySelector('.dsh-form');
    dialog.dataset.view = back.hidden ? 'action' : 'dsh';
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
    return ++seq;
  }
  function error(e: unknown) {
    return e instanceof Error ? e.message : tr('操作失败');
  }
  function config(global: boolean) {
    const state = current(),
      conversation_id = state.conversation_id;
    const opt = global ? state.dsh_defaults : state.dsh_options;
    if (!opt) return;
    const groupLabel = global ? tr('未绑定项目的默认工作区') : tr('工作区位置');
    const modeLabel = tr('任务模式');
    const targetLabel = tr('已有工作区');
    const groups: PickerOption[] = [
      { value: 'project', label: tr('使用项目文件夹'), badge: global ? tr('推荐') : undefined },
      ...(global ? [] : [{ value: 'new', label: tr('新建 DSH 工作区') }]),
      { value: 'existing', label: tr('选择已有工作区') },
    ];
    const icon = (path: string) => `<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24"
      fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">${path}</svg>`;
    const folderIcon = icon('<path d="M3 7V5a1 1 0 0 1 1-1h5l2.5 3H20a1 1 0 0 1 1 1v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z"/><path d="M3 10h18"/>');
    const tuning = icon('<path d="M3 7h4m4 0h10M3 17h10m4 0h4"/><circle cx="9" cy="7" r="2.4"/><circle cx="15" cy="17" r="2.4"/>');
    const info = (key: string, label: string) => `<button class="dsh-info" type="button"
      aria-controls="${key}" aria-expanded="false" aria-label="${esc(label)}">${icon('<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.3"/>')}</button>`;
    const heading = global ? tr('新对话的 DSH 默认配置') : tr('DSH 设置');
    const id = show(
      heading,
      `<form class="dsh-form">
      <div id="dsh-tabs" role="tablist" aria-label="${heading}" hidden>
        <button type="button" role="tab" id="tab-workspace" aria-controls="dsh-workspace" aria-selected="true">${folderIcon}${tr('工作区')}</button>
        <button type="button" role="tab" id="tab-execution" aria-controls="dsh-run" aria-selected="false" tabindex="-1">${tuning}${tr('任务执行')}</button>
      </div>
      <div class="tools-scroll dsh-pages">
      <section class="tool-section" id="dsh-workspace">
        <div class="tool-field"><label for="dsh-group">${groupLabel}${global && groupLabel ? ` <small class="picker-badge">${tr('推荐')} · ${tr('使用项目文件夹')}</small>` : ''}</label>
          <button id="dsh-group" name="group" type="button" aria-describedby="group-hint dsh-destination"></button></div>
        <div class="tool-field" hidden><label for="dsh-target">${targetLabel}</label>
          <button id="dsh-target" name="target" type="button"></button></div>
        <div class="dsh-location" hidden>${folderIcon}<span id="dsh-destination" dir="auto"></span></div>
        <p id="project-binding" hidden></p>
        <p id="group-hint" hidden></p>
        <div id="workspace-tools" hidden>
          <div class="tool-field" id="dsh-folder-row" hidden>
            <label for="dsh-folder">${tr('工作区文件夹')}</label>
            <div class="dsh-folder-picker"><input id="dsh-folder" name="folder" dir="ltr" autocomplete="off" placeholder="${tr('输入完整路径')}">
              <button type="button" id="dsh-browse">${tr('选择文件夹')}</button></div>
          </div>
          <label class="tool-field">${tr('工作区名称')}<input name="workspaceTitle" maxlength="80" autocomplete="off"></label>
          <div class="dsh-toggles">
            <label class="workspace-check"><input type="checkbox" role="switch" name="sync">${tr('同时绑定本项目的其他文件夹')}</label>
            <label class="workspace-check"><input type="checkbox" role="switch" name="copy">${tr('复制一次项目指令文件')}</label>
            <div class="dsh-caption">
              <label class="workspace-check"><input type="checkbox" role="switch" name="local" checked aria-describedby="dsh-instructions">${tr('共享本地指令文件')}</label>
              ${info('dsh-instructions', tr('哪些指令会共享？'))}
            </div>
            <p id="dsh-instructions" class="dsh-explain" hidden>${tr('默认读取工作区的 AGENTS.md 和 CLAUDE.md。勾选后也会读取 AGENTS.local.md 和 CLAUDE.local.md。复制时同样适用。')}</p>
          </div>
          <div id="history-action">
            <div class="tool-field">
              <div class="dsh-caption"><label for="dsh-history">${tr('历史会话')}</label>${info('history-hint',tr('如何处理历史会话？'))}</div>
              <button id="dsh-history" type="button" name="history" aria-describedby="history-hint"></button>
              <p id="history-hint" class="dsh-explain" hidden></p>
              <p id="history-warning" hidden></p>
            </div>
            <label class="workspace-check"><input type="checkbox" role="switch" name="native" checked>${tr('包含独立的 DSH 会话')}</label>
            <div class="tool-field" hidden><label for="dsh-source">${tr('会话来源')}</label>
              <button type="button" id="dsh-source" name="nativeSource"></button></div>
          </div>
        </div>
      </section>
      <section class="tool-section" id="dsh-run">
        <div class="tool-field"><label for="dsh-agent">${tr('Agent 模式')}</label>
          <button type="button" name="agent" id="dsh-agent"></button></div>
        <div class="tool-field">
          <div class="dsh-caption"><label for="dsh-permission">${tr('审查权限')}</label>${info('dsh-permission-note',tr('续派时如何设置权限？'))}</div>
          <button type="button" name="permission" id="dsh-permission" aria-describedby="dsh-permission-note"></button>
          <p id="dsh-permission-note" class="dsh-explain" hidden>${tr('续派时可以调整权限，但不能超过本次派单允许的范围。')}</p>
        </div>
        <div class="tool-field"><label for="dsh-mode">${modeLabel}</label>
          <button id="dsh-mode" name="mode" type="button"></button></div>
        <div class="goal-fields" hidden><label class="tool-field">${tr('最大轮数')}<input type="number" inputmode="numeric" required min="1" max="1000" name="rounds"></label>
        <label class="tool-field">${tr('回报间隔（分钟）')}<input type="number" inputmode="numeric" required min="0" max="1440" name="minutes"></label></div>
        <p data-goal-hint hidden>${language==='en'?'Checkpoints are silent. Set 0 to disable them. Timer polling uses additional turns.':'进度仅记录，不唤醒聊天。填 0 关闭记录。另设的定时轮询仍消耗回合。'}</p>
        <div id="dsh-git" hidden>
          <div class="dsh-caption">${tr('Git 隔离')}${info('dsh-git-note',tr('任务在哪个目录执行？'))}<span id="dsh-execution"></span></div>
          <p id="dsh-git-note" class="dsh-explain" hidden>${tr('新任务沿用对话的 Git 设置，也可以单独指定。续派继续使用原目录。')}</p>
        </div>
      </section>
      </div>
      <section id="dsh-review" class="tools-scroll" aria-live="polite" hidden></section>
      <div class="model-settings-footer">
        <span data-bridge-status role="status"></span>
        <button id="dsh-back" type="button" hidden>${tr('返回修改')}</button>
        <button class="primary" type="submit">${tr('保存')}</button>
      </div></form>`,
    );
    const form = body.querySelector('form')!;
    const field = (name: string) => form.elements.namedItem(name) as HTMLInputElement | HTMLButtonElement;
    const group = field('group') as HTMLButtonElement;
    const target = field('target') as HTMLButtonElement;
    const mode = field('mode') as HTMLButtonElement;
    const title = field('workspaceTitle') as HTMLInputElement;
    const history = form.querySelector<HTMLButtonElement>('button[name=history]')!;
    history.value = 'none';
    const historyChoices = [
      {value:'none', label:tr('保持原样')},
      {value:'memory', label:tr('仅更新共享指令')},
      {value:'move', label:tr('迁移到所选工作区')},
    ];
    const syncHistory = bindPicker(history, () => tr('历史会话'), () => historyChoices);
    const scope = global ? '' : conversation_id;
    const submit = form.querySelector<HTMLButtonElement>('[type="submit"]')!;
    for (const [key, v] of Object.entries(opt)) {
      const el = field(key);
      if (!el) continue;
      if (el instanceof HTMLInputElement && el.type === 'checkbox') el.checked = !!v;
      else el.value = String(v);
    }
    if (group.value !== 'existing') group.value = 'project';
    const syncGroup = (global ? bindSegments : bindPicker)(group, () => groupLabel, () => groups);
    const syncMode = bindSegments(mode, () => modeLabel, () => [
      { value: 'normal', label: tr('普通任务') },
      { value: 'goal', label: tr('长期目标') },
    ]);
    const labels: Record<string, string> = {
      standard: tr('标准模式'),
      chat: tr('聊天模式'),
      ptc: 'PTC',
      minimal: tr('极简模式'),
      cordis: tr('创造模式'),
      'read-only': tr('仅可查看'),
      'workspace-write': tr('工作区内修改'),
      'danger-full-access': tr('完全权限'),
      auto: tr('自动审查 EXP'),
    };
    const choices: Record<string, PickerOption[]> = {};
    const refresh = ['agent', 'permission'].map((key) => {
      const btn = field(key) as HTMLButtonElement;
      const title = key === 'agent' ? tr('Agent 模式') : tr('审查权限');
      const initial = key === 'agent' ? tr('跟随 DSH') : tr('跟随当前配置');
      choices[key] = [{ value: '', label: initial }];
      return bindPicker(
        btn,
        () => title,
        () => choices[key],
        () => btn.value || initial,
      );
    });
    let workspaces: PickerOption[] = [];
    let loading = true,
      workspaceError = '',
      saving = false;
    const syncTarget = bindPicker(
      target,
      () => targetLabel,
      () => workspaces,
      () =>
        loading ? tr('正在加载工作区…') : workspaces.length ? tr('选择已有工作区') : tr('暂无 DSH 工作区'),
    );
    const tools = form.querySelector<HTMLElement>('#workspace-tools')!;
    const binding = form.querySelector<HTMLElement>('#project-binding')!;
    const scroll = form.querySelector<HTMLElement>('.tools-scroll')!;
    const review = form.querySelector<HTMLElement>('#dsh-review')!;
    const back = form.querySelector<HTMLButtonElement>('#dsh-back')!;
    const box = (key: string) => field(key) as HTMLInputElement;
    let project = '', projectTitle = '', linked = '', folders: string[] = [];
    let touched = false, bridge = false, nativeMove = true, done = false;
    const source = field('nativeSource') as HTMLButtonElement;
    const syncSource = bindPicker(source, () => tr('会话来源'), () =>
      [{ value: '', label: tr('当前项目文件夹') }, ...workspaces]);
    let confirm: { token: string; args: Record<string, unknown> } | undefined;
    const tabs = form.querySelector<HTMLElement>('#dsh-tabs')!;
    const tabItems = Array.from(tabs.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
    const workspace = form.querySelector<HTMLElement>('#dsh-workspace')!;
    const run = form.querySelector<HTMLElement>('#dsh-run')!;
    const bridgeStatus = form.querySelector<HTMLElement>('[data-bridge-status]')!;
    const dialogTitle = document.getElementById('tools-title')!;
    let currentTab = 0, original = '';
    function selectTab(index: number) {
      const split = !global && !!project;
      // Anchor the tab strip, not the height of the longer form.
      if (split && index && !currentTab)
        dialog.style.setProperty('--dsh-tab-top', dialog.getBoundingClientRect().top + 'px');
      currentTab = index;
      tabs.hidden = !split || !review.hidden;
      [workspace, run].forEach((pane, i) => {
        const tab = tabItems[i];
        tab.setAttribute('aria-selected', String(i === index));
        tab.tabIndex = i === index ? 0 : -1;
        pane.hidden = split && i !== index;
        if (split) {
          pane.setAttribute('role', 'tabpanel');
          pane.setAttribute('aria-labelledby', tab.id);
        }
      });
      scroll.scrollTop = 0;
    }
    tabItems.forEach((tab, index) => {
      tab.onclick = () => selectTab(index);
      tab.onkeydown = e => {
        if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(e.key)) return;
        e.preventDefault();
        const next = e.key === 'Home' ? 0 : e.key === 'End' ? 1 : 1 - index;
        selectTab(next);
        tabItems[next].focus();
      };
    });
    // A required field on the other tab still participates in form validation.
    form.addEventListener('invalid', e => {
      if (run.hidden && run.contains(e.target as Node)) selectTab(1);
    }, true);
    for (const button of form.querySelectorAll<HTMLButtonElement>('.dsh-info')) {
      const note = form.querySelector<HTMLElement>('#' + button.getAttribute('aria-controls'))!;
      button.onclick = () => {
        note.hidden = !note.hidden;
        button.setAttribute('aria-expanded', String(!note.hidden));
        if (!note.hidden) note.scrollIntoView({ block: 'nearest' });
      };
    }
    function hint(el: HTMLElement, text: string) {
      el.hidden = !text;
      el.textContent = text;
    }
    const shouldPreview = () => !global && !!project && (touched || history.value !== 'none');
    const destination = form.querySelector<HTMLElement>('#dsh-destination')!;
    const groupHint = form.querySelector<HTMLElement>('#group-hint')!;
    const git = form.querySelector<HTMLElement>('#dsh-git')!;
    const historyWarning = form.querySelector<HTMLElement>('#history-warning')!;
    const historyHint = form.querySelector<HTMLElement>('#history-hint')!;
    const selected = () => workspaces.find(w => group.value === 'existing' ? w.value === target.value :
      group.value === 'project' && w.detail === project);
    const folder = () => group.value === 'new' ? field('folder').value.trim() :
      group.value === 'existing' ? selected()?.detail || '' : project;
    function prefill() {
      title.value = selected()?.label || (group.value === 'existing' ? '' :
        projectTitle || project.split(/[\\/]/).pop() || '');
    }
    function update() {
      const existing = group.value === 'existing', create = group.value === 'new', goal = mode.value === 'goal';
      const path = folder(), past = history.value !== 'none';
      const temporary = !global && !project && !loading;
      tools.hidden = global || !project;
      workspace.classList.toggle('dsh-temporary', temporary);
      group.parentElement!.hidden = temporary;
      target.parentElement!.hidden = !existing || temporary;
      group.disabled = loading;
      if (global) syncGroup();
      syncMode();
      field('agent').disabled = field('permission').disabled = loading;
      target.disabled = !workspaces.length;
      form.querySelector<HTMLElement>('#dsh-folder-row')!.hidden = !create;
      box('sync').parentElement!.hidden = folders.length < 2;
      box('copy').parentElement!.hidden = !path || path === project;
      if (!path || path === project) box('copy').checked = false;
      box('native').parentElement!.hidden = !past;
      source.parentElement!.hidden = !past || !box('native').checked;
      historyHint.textContent = !past ? tr('只对新派单生效。') : history.value === 'memory'
        ? tr('会话留在原工作区，改用所选工作区的指令。')
        : tr('迁移前会备份，会话 ID 和工作目录不变。已在这里的会话只更新指令。');
      hint(historyWarning, !nativeMove && bridge
        ? tr('当前存储只支持更新指令，无法迁移会话。') : '');
      const changed = !temporary && original && path !== original;
      destination.parentElement!.hidden = global || !project || existing || create;
      destination.textContent = path;
      hint(binding, changed ? tr('原工作区：{0}', original) : '');
      const renaming = selected() && title.value.trim() !== selected()?.label;
      hint(groupHint, temporary ? tr('临时对话使用 Scratch，保留独立的执行目录。') :
        global ? tr('项目绑定优先。临时对话使用 Scratch。') :
        renaming ? tr('所有使用此工作区的会话都会看到新名称。') :
        create ? tr('选择现有文件夹，项目文件留在原处。') :
        !existing && linked ? tr('保存后将改用项目文件夹。') : '');
      git.hidden = global || !project;
      const ws = state.workspace_mode;
      form.querySelector('#dsh-execution')!.textContent = ws === 'in-place' ? tr('原地执行') :
        ws === 'worktree' ? tr('独立工作副本') : tr('自动选择');
      if (!confirm && !done) submit.textContent = shouldPreview() ? tr('预览更改') : tr('保存');
      form.querySelector<HTMLElement>('.goal-fields')!.hidden = !goal;
      form.querySelector<HTMLElement>('[data-goal-hint]')!.hidden = !goal;
      field('rounds').disabled = field('minutes').disabled = !goal;
      const needsDesktop = !global && project && (past || create || title.value.trim() !==
        (selected()?.label || project.split(/[\\/]/).pop()));
      submit.disabled = saving || loading || !!workspaceError ||
        (!temporary && existing && !selected()) || (!tools.hidden && (!title.value.trim() || !path)) ||
        (!!needsDesktop && !bridge && touched);
      message.textContent = workspaceError || (needsDesktop && !bridge && touched ?
        tr('请打开 DSH 并加载桌面桥接后再保存。') : '');
    }
    form.addEventListener('input', event => {
      if (tools.contains(event.target as Element)) {
        touched = true;
        update();
      }
    });
    form.onchange = event => {
      if (review.contains(event.target as Node)) {
        const all = review.querySelector<HTMLInputElement>('[data-select-all]');
        if (!all) return;
        const sessions = Array.from(review.querySelectorAll<HTMLInputElement>('[data-session]'));
        if (event.target === all) sessions.forEach(el => { el.checked = all.checked; });
        const count = sessions.filter(el => el.checked).length;
        all.checked = count === sessions.length;
        all.indeterminate = count > 0 && count < sessions.length;
        return;
      }
      if (event.target === group || event.target === target) {
        prefill();
        box('copy').checked = false;
        touched = true;
      }
      if (tools.contains(event.target as Element)) touched = true;
      update();
      if (event.target === mode && mode.value === 'goal')
        form.querySelector('.goal-fields')?.scrollIntoView({ block: 'nearest' });
    };
    update();
    const currentDialog = () => id === seq && dialog.open && current().conversation_id === conversation_id;
    const browse = form.querySelector<HTMLButtonElement>('#dsh-browse')!;
    browse.onclick = async () => {
      if (!currentDialog() || saving || loading || group.value !== 'new') return;
      saving = browse.disabled = submit.disabled = true;
      scroll.inert = true;
      let failure = '';
      try {
        const picked = await call('configure_dsh_project', {action:'pick_folder',
          conversation_id:scope, cwd:project, draft:{}, options:{}});
        if (!currentDialog()) return;
        if (picked.path) {
          field('folder').value = String(picked.path);
          touched = true;
        } else if (picked.unavailable) failure = tr('无法打开文件夹选择器，请直接输入完整路径。');
      } catch (e) { failure = error(e); }
      finally {
        saving = browse.disabled = scroll.inert = false;
        if (currentDialog()) { update(); if (failure) message.textContent = failure; }
      }
    };
    void call('list_dsh_workspaces', { conversation_id: scope || '', cwd: global ? '' : state.catalog_cwd || '' })
      .then(data => {
        if (!currentDialog()) return;
        bridge = !!data.bridge && !data.restart;
        nativeMove = data.native_move !== false;
        if (!nativeMove) {
          historyChoices.pop();
          syncHistory();
        }
        bridgeStatus.dataset.online = String(bridge);
        bridgeStatus.textContent = data.restart ? tr('请重启 DSH') : bridge ? tr('DSH 已连接') : tr('DSH 未连接');
        bridgeStatus.title = data.restart ? tr('DSH 仍在使用旧版桥接。请重启 DSH，再重新打开设置。')
          : bridge ? tr('DSH 桌面桥接已连接') : tr('未加载 DSH 桌面桥接');
        for (const key of ['agent', 'permission']) {
          for (const value of (data[key + 's'] as string[]) || [])
            choices[key].push({ value, label: labels[value] || value });
        }
        refresh.forEach(fn => fn());
        project = String(data.project_path || '');
        projectTitle = String(data.project_title || '');
        folders = data.folders as string[] || [];
        const choice = data.project_choice as {group?:string;target?:string;skip_local?:boolean} || {};
        linked = choice.target || '';
        if (!global && choice.group) {
          group.value = linked ? 'existing' : 'project';
          target.value = linked;
          box('local').checked = !choice.skip_local;
        }
        const rows = (data.workspaces as { title: string; path: string; id: string }[]) || [];
        workspaces = rows.map(w => ({ value: w.id, label: w.title, detail: w.path }));
        if (!global) {
          if (project && !choice.group && opt.group !== 'project') touched = true;
          original = !project ? '' :
            group.value === 'existing' ? selected()?.detail || tr('工作区不可用，请重新选择') : project;
        }
        selectTab(0);
        if (!global && project && bridge && nativeMove) {
          history.value = 'move';
          syncHistory();
        }
        source.value = linked && workspaces.some(w => w.value === linked) ? linked : '';
        syncGroup(); syncTarget(); syncSource(); prefill();
      })
      .catch(e => { workspaceError = error(e); })
      .finally(() => { if (currentDialog()) { loading = false; update(); } });
    function showReview(html: string) {
      scroll.hidden = true;
      tabs.hidden = true;
      bridgeStatus.hidden = true;
      dialogTitle.textContent = done ? tr('保存结果') : tr('确认更改');
      review.hidden = false;
      review.innerHTML = html;
      review.scrollTop = 0;
      back.hidden = done;
      submit.textContent = done ? tr('完成') : tr('确认保存');
      message.textContent = '';
    }
    function reset() {
      confirm = undefined;
      scroll.hidden = false;
      review.hidden = back.hidden = true;
      bridgeStatus.hidden = false;
      dialogTitle.textContent = heading;
      selectTab(currentTab);
      update();
    }
    back.onclick = reset;
    const line = (text: string) => '<p>' + esc(text) + '</p>';
    function preview(data: any, draft: any) {
      const stats = data.stats;
      const rows = [`<div class="dsh-summary"><strong>${esc(data.title)}</strong>${line(data.path)}</div>`];
      if (data.reuse) rows.push(line(tr('将继续绑定上次已创建的工作区。')));
      if (data.rename) rows.push(line(tr('将“{0}”重命名为“{1}”', data.rename, data.title)));
      if (data.roots.length !== 1 || data.roots[0] !== data.path)
        rows.push(`<div class="dsh-summary"><strong>${tr('关联的项目文件夹')}</strong>${data.roots.map(line).join('')}</div>`);
      if (draft.local) rows.push(line(tr('同时共享 AGENTS.local.md 和 CLAUDE.local.md。')));
      for (const f of data.files) {
        const label = f.change === 'overwrite' ? tr('将覆盖') : f.change === 'create' ? tr('将复制') : tr('内容相同，跳过');
        rows.push(`<p class="${f.change === 'overwrite' ? 'dsh-warning' : ''}">${esc(label)} <bdi>${esc(f.name)}</bdi></p>`);
      }
      const executionChanges = ['agent', 'permission', 'mode'].filter(key =>
        field(key).value !== (opt?.[key as keyof DshOptions] || ''));
      if (mode.value === 'goal' && (Number(field('rounds').value) !== opt?.rounds ||
          Number(field('minutes').value) !== opt?.minutes) && !executionChanges.includes('mode'))
        executionChanges.push('mode');
      if (executionChanges.length) {
        rows.push('<strong class="dsh-review-heading">' + tr('任务执行') + '</strong>');
        for (const key of executionChanges) {
          const control = field(key);
          const name = form.querySelector(`label[for="${control.id}"]`)?.textContent;
          rows.push(line(tr('{0}（{1}）', name, control.textContent)));
        }
        if (mode.value === 'goal' && executionChanges.includes('mode')) {
          rows.push(line(tr('{0}（{1}）', tr('最大轮数'), field('rounds').value)));
          rows.push(line(tr('{0}（{1}）', tr('回报间隔（分钟）'), field('minutes').value)));
        }
      }
      if (draft.history !== 'none') {
        const moving = draft.history === 'move';
        const count = data.items.length;
        rows.push(`<strong class="dsh-review-heading">${esc(moving ? tr('迁移会话') : tr('更新共享指令'))} (${count})</strong>`);
        if (stats.busy) rows.push(line(tr('{0} 个会话正在使用，关闭后可重试。', stats.busy)));
        if (stats.unavailable) rows.push(line(tr('{0} 个会话的来源或目录无法确认，已跳过。', stats.unavailable)));
        if (count && moving) rows.push(line(tr('迁移前会备份，工作目录不变。取消勾选即可跳过。')));
        if (count && !moving) rows.push(line(tr('会话留在原工作区，改用所选工作区的指令。')));
        if (!count) rows.push(line(tr('没有可处理的历史会话。')));
        else if (draft.native && !data.items.some((item: any) => item.standalone))
          rows.push(line(tr('所选来源中没有可选的独立原生会话。')));
        if (data.items.length)
          rows.push('<label class="workspace-check"><input type="checkbox" data-select-all checked>' +
            esc(tr('全选会话')) + '</label>');
        for (const item of data.items) {
          const label = item.standalone ? tr('独立原生会话') : item.imported ? tr('已接续的原生会话') :
            item.manual ? tr('手动分组') : tr('派单');
          const selection = item.standalone ? 'data-native checked' : 'checked';
          const name = item.title || item.dispatch;
          const meta = !name ? label : tr('{0}（{1}）', name, label);
          rows.push('<div class="dsh-session-row"><label class="workspace-check"><input type="checkbox" ' + selection +
            ' data-session="' + esc(item.session) + '"><span>' + esc(meta) + '</span></label>' +
            '<details><summary>' + esc(item.cwd) + '</summary>' +
            (item.origin && item.origin !== item.cwd ? '<small>' + esc(tr('原工作区：{0}', item.origin)) + '</small>' : '') +
            '<small>' + esc(item.session) + '</small></details></div>');
        }
      }
      showReview(rows.join(''));
      if (draft.history === 'move' && data.items.length) submit.textContent = tr('确认迁移并保存');
      if (data.files.some((f: any) => f.change === 'overwrite')) submit.textContent = tr('确认覆盖并保存');
    }
    function report(data: any, draft: any) {
      const reasons: Record<string,string> = {
        busy: tr('会话正打开或被占用，请关闭后重试'),
        directory: tr('目录变化，请恢复原工作副本'),
        changed: tr('绑定已变化，请重新预览'),
        unsupported: tr('此存储格式不支持迁移，可只更新记忆'),
        remote: tr('远程执行中的会话已跳过'),
        cache: tr('旧缓存未能清理，已取消本次迁移'),
        conflict: tr('检测到重复或变化的日志，已保留原记录'),
        ledger_rollback: tr('Monitor 数据库写入失败，已恢复这条会话的原工作区和指令绑定。请重新预览后重试。'),
        recovery: tr('迁移等待恢复。请关闭这条会话，重启 DSH 后重载 Monitor，再检查工作区。'),
      };
      const rows = [`<div class="dsh-summary"><strong>${esc(tr('工作区设置已保存'))}</strong>${line(data.path)}</div>`];
      if (data.copied?.length) rows.push(line(tr('已复制 {0}，后续修改不会同步。', data.copied.join(', '))));
      if (draft.history !== 'none') {
        rows.push(line(tr('已处理 {0} 个，跳过 {1} 个，失败 {2} 个。', data.success, data.skipped, data.failed)));
        if (data.backup) rows.push('<details><summary>' + tr('查看备份位置') + '</summary>' + line(data.backup) + '</details>');
        for (const item of data.results)
          rows.push(`<div class="dsh-summary"><strong>${esc(reasons[item.reason] || item.reason)}</strong>${line(item.session)}</div>`);
      }
      showReview(rows.join(''));
    }
    form.onsubmit = async e => {
      e.preventDefault();
      if (!currentDialog() || submit.disabled) return;
      if (done) { dialog.close(); return; }
      const options = {
        agent: field('agent').value, permission: field('permission').value, mode: mode.value,
        rounds: field('rounds').disabled ? opt.rounds : Number(field('rounds').value),
        minutes: field('minutes').disabled ? opt.minutes : Number(field('minutes').value),
      };
      saving = submit.disabled = back.disabled = true;
      tabs.inert = scroll.inert = review.inert = true;
      message.textContent = tr('正在处理…');
      try {
        if (!shouldPreview()) {
          const settings = { ...options, group: global ? group.value : project ? opt.group : 'project',
            target: global ? target.value : project ? opt.target : '', name: global ? '' : opt.name };
          const result = await save(global ? { dsh_defaults: settings } : { chat_dsh: settings });
          if (result.error) throw Error(result.error);
          if (currentDialog()) dialog.close();
          return;
        }
        if (!confirm) {
          const draft = { choice: group.value, target: target.value, title: title.value.trim(),
            folder: folder(), local: box('local').checked, sync: box('sync').checked,
            copy: box('copy').checked, history: history.value, manual: true, imported: true,
            native: history.value !== 'none' && box('native').checked, native_source: source.value };
          // Preserve choices changed in another window before this preview.
          const changed = Object.fromEntries(Object.entries(options).filter(
            ([key,value]) => value !== (opt[key as keyof DshOptions] ?? '')));
          const args = { conversation_id: scope, cwd: project, draft, options:changed };
          const data = await call('configure_dsh_project', { ...args, action: 'preview' });
          if (!currentDialog()) return;
          confirm = { token: String(data.token), args };
          preview(data, draft);
        } else {
          const exclude = Array.from(review.querySelectorAll<HTMLInputElement>('[data-session]:not(:checked)'),
            el => el.dataset.session!);
          const native_selection = Array.from(review.querySelectorAll<HTMLInputElement>('[data-native]:checked'),
            el => el.dataset.session!);
          const data = await call('configure_dsh_project', {
            ...confirm.args, action: 'apply', token: confirm.token, exclude, native_selection,
          });
          if (!currentDialog()) return;
          Object.assign(opt, options, {group:'project',target:'',name:''});
          done = true;
          report(data, confirm.args.draft);
        }
      } catch (e) {
        if (currentDialog()) { reset(); message.textContent = error(e); }
      } finally {
        saving = submit.disabled = back.disabled = false;
        tabs.inert = scroll.inert = review.inert = false;
        if (!scroll.hidden) {
          const failure = message.textContent;
          update();
          if (failure) message.textContent = failure;
        }
      }
    };
  }
  function exportLogs(owner: string, turn?: SessionTarget) {
    const dispatch_id = turn?.dispatch_id || '';
    const session = turn?.native_session_id;
    if (turn && (!session || !dispatch_id)) return;
    const id = show(
      session ? tr('导出完整子会话') : tr('导出整个 Antigravity 对话'),
      `
   <div class="pv-export">
    ${session ? `<div class="tools-path" dir="ltr">${esc(session)}</div>
      <p>${tr('包含本对话中共用此 Session ID 的全部派单和续派。')}</p>` : ''}
    <div class="pv-includes">
      ${session ? '' : `<div>${panelIcon('chat')}<span>${tr('当前主聊天')}</span>${panelIcon('check')}</div>`}
      <div>${panelIcon('tasks')}<span>${tr('全部派单与续派')}<small>${session ? 'Session ID' : 'Codex · DSH'}</small></span>${panelIcon('check')}</div>
      <label class="tools-check"><input type="checkbox" role="switch" id="include-native"><span title="${tr('按执行轮次提取')}">${tr('附带原生日志')}</span></label>
    </div>
    <p class="pv-note">${panelIcon('info')}${tr('即使不附带原生日志，ZIP 也可能含有代码、路径和密钥。分享前请检查。')}</p>
   </div>
   <div class="export-location" hidden>
     <bdi id="export-path" dir="ltr"></bdi>
     <button type="button" class="reset-location" title="${tr('恢复下载目录')}" aria-label="${tr('恢复下载目录')}">${panelIcon('close')}</button>
   </div>
   <div class="pv-export-footer">
     <button type="button" class="pick-folder" title="${tr('选择保存目录')}" aria-describedby="export-path">
       ${panelIcon('folder')}<span>${tr('选择保存位置')}</span>${panelIcon('right')}
     </button>
     <button type="button" class="primary" aria-describedby="export-path">${panelIcon('download')}${tr('保存 ZIP')}</button>
   </div>`,
    );
    dialog.dataset.view = 'export';
    const scope = {conversation_id: owner, dispatch_id, ...(session ? {expected_session_id: session} : {})};
    const host = current().conversation_id;
    const active = () => id === seq && dialog.open && current().conversation_id === host;
    const button = body.querySelector<HTMLButtonElement>('.primary')!;
    const toggle = body.querySelector<HTMLInputElement>('#include-native')!;
    const picker = body.querySelector<HTMLButtonElement>('.pick-folder')!;
    const reset = body.querySelector<HTMLButtonElement>('.reset-location')!;
    const location = body.querySelector<HTMLElement>('.export-location')!;
    const display = body.querySelector<HTMLElement>('#export-path')!;
    let token = '';
    function lock(busy: boolean) {
      picker.disabled = reset.disabled = button.disabled = toggle.disabled = busy;
    }
    function destination(path = '', key = '') {
      token = key;
      location.hidden = !key;
      display.textContent = path;
      const label = key ? tr('更改位置') : tr('选择保存位置');
      picker.querySelector('span')!.textContent = label;
      picker.title = key ? label : tr('默认保存到 Downloads/Antigravity Monitor');
      picker.setAttribute('aria-label', key ? label : label + ' · ' + picker.title);
      message.textContent = '';
    }
    destination();
    reset.onclick = () => destination();
    picker.onclick = async () => {
      if (!active() || picker.disabled) return;
      lock(true);
      const prior = message.textContent;
      message.textContent = tr('正在选择目录…');
      try {
        const picked = await call('export_monitor_logs', {...scope, action: 'pick_folder', folder_token: token});
        if (!active()) return;
        if (picked.cancelled) {
          message.textContent = prior;
        } else if (typeof picked.path === 'string' && picked.path &&
                   typeof picked.folder_token === 'string' && picked.folder_token) {
          destination(picked.path, picked.folder_token);
        } else {
          throw Error(tr('无法选择目录，请重试。'));
        }
      } catch (e) {
        if (active()) message.textContent = error(e);
      } finally {
        lock(false);
      }
    };
    button.onclick = async () => {
      if (!active() || button.disabled) return;
      lock(true);
      message.textContent = tr('正在导出…');
      try {
        const data = await call('export_monitor_logs', {
          ...scope, raw: toggle.checked, ...(token ? {folder_token: token} : {}),
        });
        if (!active()) return;
        const path = data.path;
        if (typeof path !== 'string' || !path) throw Error(tr('操作失败'));
        const count = Number(data.count);
        const absent = Array.isArray(data.missing) ? data.missing : [];
        const hostMissing = !session && (data.host_included === false ||
          (data.host_included == null && absent[0] === 'Antigravity'));
        const summary = session || hostMissing ? tr('已导出 {0} 笔派单', count)
          : count ? tr('已导出主聊天和 {0} 笔派单', count) : tr('已导出主聊天');
        const missing = [
          hostMissing ? tr('未找到主聊天记录，ZIP 仅包含派单记录。') : '',
          absent.length > Number(hostMissing) ? tr('缺少部分原生日志，详见压缩包内的说明。') : '',
        ].filter(Boolean).join(' ');
        body.innerHTML = `<p class="pv-success" role="status">${panelIcon('check')}${summary}</p>
          <div class="tools-path" dir="ltr">${esc(path)}</div>
          <div class="export-actions">
            <button type="button" class="copy-path">${panelIcon('copy')}<span>${tr('复制文件路径')}</span></button>
            <button type="button" class="open-folder primary">${panelIcon('folder')}${tr('打开所在文件夹')}</button>
          </div>`;
        body.scrollTop = 0;
        message.textContent = missing;
        const copyButton = body.querySelector<HTMLButtonElement>('.copy-path')!;
        copyButton.onclick = async () => {
          copyButton.querySelector('span')!.textContent = (await copy(path)) ? tr('已复制') : tr('请手动复制');
        };
        const open = body.querySelector<HTMLButtonElement>('.open-folder')!;
        open.hidden = !data.folder_token;
        open.onclick = async () => {
          if (!active() || open.disabled || !data.folder_token) return;
          open.disabled = true;
          message.textContent = missing;
          try {
            const result = await call('export_monitor_logs', {...scope, action: 'open_folder', folder_token: data.folder_token});
            if (!result.opened) throw Error(tr('无法打开文件夹，请重试或复制文件路径。'));
          } catch (e) {
            if (active()) message.textContent = [missing, error(e)].filter(Boolean).join(' ');
          } finally {
            open.disabled = false;
          }
        };
      } catch (e) {
        if (active()) {
          message.textContent = error(e);
          lock(false);
          button.textContent = tr('重试');
        }
      }
    };
  }
  document.addEventListener('click', async (event) => {
    const b = (event.target as Element).closest<HTMLButtonElement>('button');
    if (!b) return;
    if (b.dataset.dshOptions) {
      config(b.dataset.dshOptions === 'global');
      return;
    }
    const parent = b.closest<HTMLElement>('[data-tools-id]')?.dataset.toolsId;
    const t = parent ? find(parent) : undefined;
    const conversation_id = t?.conversation_id || current().conversation_id;
    if (!conversation_id) return;
    if (b.hasAttribute('data-export-all')) {
      exportLogs(conversation_id);
      return;
    }
    if (!t || !parent) return;
    const action = b.dataset.goalAction;
    if (!action || !t.goal) return;
    const running = t.goal.phase==='active' && t.status==='running';
    const resumable = ['paused','blocked','interrupted'].includes(t.goal.phase) && t.can_continue && !t.dsh_external_running;
    if (!(action==='resume' ? resumable : (action==='pause'||action==='clear') && running)) return;
    const resume = action === 'resume',
      clear = action === 'clear';
    const extra = current().dsh_options?.rounds;
    const id = show(
      b.textContent!,
      `<p>${
        clear
          ? tr('清除后将无法恢复该目标。')
          : resume
            ? tr('从原会话继续。若已达上限，将追加本对话设置的轮数。')
            : tr('停止自动续跑，等待本轮结束。')
      }${resume && t.goal.rounds>=t.goal.limit && extra ? ' '+tr('目标上限将增加 {0} 轮。',extra) : ''}</p>
     <div class="pv-export-footer"><button type="button" data-cancel-goal>${tr('取消')}</button>
       <button type="button" class="primary" data-confirm-goal="${action}">${esc(b.textContent)}</button></div>`,
    );
    body.querySelector<HTMLButtonElement>('[data-cancel-goal]')!.onclick=()=>dialog.close();
    const confirm = body.querySelector<HTMLButtonElement>('[data-confirm-goal]')!;
    const child = crypto.randomUUID();
    confirm.onclick = async () => {
      const latest = find(parent);
      if (!latest || latest.goal?.id!==t.goal!.id || latest.goal_attempt!==t.goal_attempt ||
          (resume ? !latest.can_continue || latest.dsh_external_running || !['paused','blocked','interrupted'].includes(latest.goal?.phase||'')
                  : latest.status!=='running' || latest.goal?.phase!=='active')) {
        message.textContent=language==='en'?'Task status changed. Reopen the task.':'任务状态已变化，请重新打开任务。';
        return;
      }
      confirm.disabled = true;
      try {
        if (resume)
          await call('continue_monitor_dispatch', {
            conversation_id,
            parent_dispatch_id: parent,
            dispatch_id: child,
            reply: '/goal resume',
            origin: 'panel',
            expected_parent_revision: t.continue_revision || '',
          });
        else
          await call('control_dsh_goal', {
            conversation_id,
            dispatch_id: parent,
            attempt_id: t.goal_attempt,
            goal_id: t.goal!.id,
            action,
          });
        if (id === seq) dialog.close();
      } catch (e) {
        if (id === seq) {
          message.textContent = error(e);
          confirm.disabled = false;
        }
      }
    };
  });
  let copiedTimer = 0;
  return {
    async copySession(sid: string) {
      if (!(await copy(sid))) {
        show(tr('请手动复制'), `<div class="tools-path">${esc(sid)}</div>`);
        return;
      }
      const status = document.getElementById('session-feedback')!;
      status.textContent = tr('已复制 Session ID');
      window.clearTimeout(copiedTimer);
      copiedTimer = window.setTimeout(() => {
        status.textContent = '';
      }, 1600);
    },
    exportSession(target: SessionTarget) {
      exportLogs(target.conversation_id, target);
    },
  };
}
