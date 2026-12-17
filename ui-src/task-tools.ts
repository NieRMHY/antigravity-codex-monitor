import { bindPicker, type PickerOption } from './picker';
import { tr } from './language';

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
  continue_revision?: string;
};
type Props = {
  current: () => {
    conversation_id?: string;
    catalog_cwd?: string;
    dsh_options?: DshOptions;
    dsh_defaults?: DshOptions;
  };
  find: (id: string) => RecordTurn | undefined;
  escape: (v: unknown) => string;
  save: (args: Record<string, unknown>) => Promise<{ error?: string; queued?: number }>;
  call: (name: string, args: Record<string, unknown>) => Promise<Record<string, unknown>>;
};

export type SessionTarget = {
  conversation_id: string;
  dispatch_id: string;
  native_session_id: string;
};

export function goalTools(t: RecordTurn, esc: Props['escape']) {
  if (!t.goal) return '';
  const g = t.goal;
  const phase: Record<string, string> = {
    active: tr('执行中'),
    complete: tr('已完成'),
    blocked: tr('阻塞'),
    paused: tr('已暂停'),
    cleared: tr('已清除'),
    interrupted: tr('已中断'),
  };
  const controls =
    g.phase === 'active' && t.status === 'running'
      ? `<button data-goal-action="pause">${tr('暂停目标')}</button><button data-goal-action="clear">${tr('清除目标')}</button>`
      : ['paused', 'blocked', 'interrupted'].includes(g.phase) && t.can_continue
        ? `<button data-goal-action="resume">${tr('恢复目标')}</button>`
        : '';
  return `<div class="goal-tools" data-tools-id="${esc(t.dispatch_id)}"><span class="goal-label">${tr('长期目标')} · ${esc(phase[g.phase] || g.phase)} · ${esc(g.rounds)} / ${esc(g.limit)} ${tr('轮')}</span>${controls}</div>`;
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
    const groupLabel = tr('DSH 工作区归属');
    const modeLabel = tr('DSH 执行模式');
    const targetLabel = tr('已有工作区');
    const groups = [
      {
        value: 'original',
        label: tr('按实际工作目录分组'),
        hint: tr('同一目录的派单放在一起。不同工作副本或临时目录分开显示。'),
      },
      {
        value: 'project',
        label: tr('按项目聚合'),
        badge: tr('推荐'),
        hint: tr('不同对话的派单按项目归组，工作目录不变。'),
      },
      {
        value: 'existing',
        label: tr('选择已有工作区'),
        hint: tr('新派单在所选 DSH 工作区下显示，仍在原定目录执行。'),
      },
      {
        value: 'named',
        label: tr('新建并命名分组'),
        hint: tr('用相同名称可将不同对话的派单放到同一分组，执行目录保持不变。'),
      },
    ];
    const id = show(
      global ? tr('新对话的 DSH 默认配置') : tr('本对话的 DSH 设置'),
      `<form>
      <div class="tools-scroll">
      <section class="tool-section">
        <div class="tool-field"><label for="dsh-group">${groupLabel}</label>
          <button id="dsh-group" name="group" type="button" aria-describedby="group-hint"></button></div>
        <div class="tool-field" hidden><label for="dsh-target">${targetLabel}</label>
          <button id="dsh-target" name="target" type="button"></button></div>
        <label class="tool-field" hidden>${tr('分组名称')}<input name="name" maxlength="80" autocomplete="off"></label>
        <p id="group-hint"></p>
        <div id="history-action">
          <button type="button" id="regroup-history" aria-describedby="regroup-scope">${tr('整理历史派单')}</button>
          <p id="history-status" role="status"></p>
          <p id="regroup-scope">${
            global
              ? tr('只整理一次，按项目归类所有对话的历史派单。')
              : tr('只整理一次，范围包括同项目下的其他对话。')
          } ${tr('保留手动分组，跳过运行中和来源不明的会话。')}</p>
        </div>
      </section>
      <section class="tool-section">
        <div class="tool-field"><label for="dsh-agent">${tr('Agent 模式')}</label>
          <button type="button" name="agent" id="dsh-agent"></button></div>
        <div class="tool-field"><label for="dsh-permission">${tr('审查权限')}</label>
          <button type="button" name="permission" id="dsh-permission"></button></div>
        <p>${tr('仅用于新会话。续派沿用已有模式和权限，受派单范围限制。')}</p>
        <p data-bridge-status></p>
        <div class="tool-field"><label for="dsh-mode">${modeLabel}</label>
          <button id="dsh-mode" name="mode" type="button"></button></div>
        <div class="goal-fields" hidden><label class="tool-field">${tr('最大轮数')}<input type="number" inputmode="numeric" required min="1" max="1000" name="rounds"></label>
        <label class="tool-field">${tr('回报间隔（分钟）')}<input type="number" inputmode="numeric" required min="0" max="1440" name="minutes"></label></div>
        <p data-goal-hint hidden>${tr('目标会自动续跑并消耗额度。回报间隔设为 0 可关闭定期回报。事件模式会在原对话空闲时推送。')}</p>
      </section>
      </div>
      <div class="model-settings-footer"><button class="primary" type="submit">${tr('保存')}</button></div></form>`,
    );
    const form = body.querySelector('form')!;
    const field = (name: string) => form.elements.namedItem(name) as HTMLInputElement | HTMLButtonElement;
    const group = field('group') as HTMLButtonElement;
    const target = field('target') as HTMLButtonElement;
    const mode = field('mode') as HTMLButtonElement;
    const name = field('name') as HTMLInputElement;
    const history = form.querySelector<HTMLButtonElement>('#regroup-history')!;
    const status = form.querySelector<HTMLElement>('#history-status')!;
    let action = 'preview',
      batch = '',
      skipped = 0;
    const scope = global ? '' : conversation_id;
    const memo = 'monitor.history.' + (scope || 'global');
    try {
      batch = sessionStorage.getItem(memo) || '';
      if (batch) action = 'status';
    } catch {}
    const organize = async () => {
      if ((!global && !scope) || (scope && current().conversation_id !== scope) || !dialog.open || id !== seq)
        return;
      history.disabled = true;
      try {
        const result = await call('organize_dsh_history', {
          action,
          batch,
          conversation_id: scope || '',
          cwd: global ? '' : state.catalog_cwd || '',
        });
        if (id !== seq || !dialog.open) return;
        batch = String(result.batch || '');
        if (result.state === 'preview') {
          skipped = Number(result.skipped || 0);
          status.textContent = tr('可整理 {0} 个，跳过 {1} 个。', result.count, skipped);
          action = result.count ? 'submit' : 'preview';
          history.textContent = result.count ? tr('确认整理') : tr('重新预览');
        } else if (result.state === 'pending') {
          action = 'status';
          try {
            sessionStorage.setItem(memo, batch);
          } catch {}
          history.textContent = tr('查看进度');
          status.textContent = tr('已排队，等待 DSH 桌面端处理。');
          setTimeout(() => {
            if (action === 'status' && !history.disabled) void organize();
          }, 3500);
        } else {
          try {
            sessionStorage.removeItem(memo);
          } catch {}
          const labels: Record<string, string> = {
            manual: tr('手动分组'),
            pending: tr('待处理'),
            directory: tr('目录变化'),
            membership: tr('归属变化'),
            renamed: tr('已改名'),
            changed: tr('已变化'),
            unavailable: tr('不可用或运行中'),
          };
          const detail = Object.entries(result.reasons || {})
            .map(([k, n]) => (labels[k] || k) + ' ' + n)
            .join(' · ');
          status.textContent =
            tr(
              '已整理 {0} 个，跳过 {1} 个，失败 {2} 个。',
              result.success,
              skipped + Number(result.skipped || 0),
              result.failed,
            ) +
            ' ' +
            detail;
          action = result.failed ? 'retry' : 'preview';
          history.textContent = result.failed ? tr('重试失败项') : tr('重新预览');
        }
      } catch (e) {
        status.textContent = error(e);
        action = 'preview';
        history.textContent = tr('重新预览');
      } finally {
        history.disabled = false;
      }
    };
    history.onclick = () => void organize();
    if (action === 'status') void organize();
    const submit = form.querySelector<HTMLButtonElement>('[type="submit"]')!;
    for (const [key, v] of Object.entries(opt)) if (field(key)) field(key).value = String(v);
    bindPicker(
      group,
      () => groupLabel,
      () => groups,
    );
    bindPicker(
      mode,
      () => modeLabel,
      () => [
        { value: 'normal', label: tr('普通任务') },
        { value: 'goal', label: tr('长期目标') },
      ],
    );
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
    function update() {
      const named = group.value === 'named',
        existing = group.value === 'existing',
        goal = mode.value === 'goal';
      name.parentElement!.hidden = !named;
      name.required = named;
      target.parentElement!.hidden = !existing;
      target.disabled = !workspaces.length;
      form.querySelector<HTMLElement>('#group-hint')!.textContent =
        groups.find((item) => item.value === group.value)?.hint || '';
      form.querySelector<HTMLElement>('.goal-fields')!.hidden = !goal;
      form.querySelector<HTMLElement>('[data-goal-hint]')!.hidden = !goal;
      field('rounds').disabled = field('minutes').disabled = !goal;
      submit.disabled = saving || (existing && !workspaces.some((item) => item.value === target.value));
      message.textContent = existing ? workspaceError : '';
    }
    form.onchange = (event) => {
      update();
      // Reveal newly enabled fields in short panes while keeping Save in reach.
      if (event.target === mode && mode.value === 'goal') {
        form.querySelector('.goal-fields')?.scrollIntoView({ block: 'nearest' });
      }
    };
    update();
    void call('list_dsh_workspaces', { conversation_id: conversation_id || '' })
      .then((data) => {
        if (id !== seq) return;
        form.querySelector<HTMLElement>('[data-bridge-status]')!.textContent = data.bridge
          ? tr('DSH 桌面桥接已连接')
          : tr('未加载 DSH 桌面桥接');
        for (const key of ['agent', 'permission']) {
          for (const value of (data[key + 's'] as string[]) || [])
            choices[key].push({ value, label: labels[value] || value });
        }
        refresh.forEach((fn) => fn());
        const rows = (data.workspaces as { title: string; path: string; id: string }[]) || [];
        workspaces = rows.map((w) => ({ value: w.id, label: w.title, detail: w.path }));
      })
      .catch((e) => {
        workspaceError = error(e);
      })
      .finally(() => {
        if (id !== seq) return;
        loading = false;
        syncTarget();
        update();
      });
    form.onsubmit = async (e) => {
      e.preventDefault();
      if (id !== seq || submit.disabled || current().conversation_id !== conversation_id) return;
      const settings = {
        agent: field('agent').value,
        permission: field('permission').value,
        group: field('group').value,
        target: target.value,
        name: field('name').value,
        mode: field('mode').value,
        rounds: field('rounds').disabled ? opt.rounds : Number(field('rounds').value),
        minutes: field('minutes').disabled ? opt.minutes : Number(field('minutes').value),
      };
      saving = submit.disabled = true;
      const { error: failure } = await save(global ? { dsh_defaults: settings } : { chat_dsh: settings });
      if (id !== seq || !dialog.open) return;
      if (failure) {
        saving = false;
        update();
        message.textContent = failure;
      } else dialog.close();
    };
  }
  function exportLogs(owner: string, turn?: SessionTarget) {
    const dispatch_id = turn?.dispatch_id || '';
    const session = turn?.native_session_id;
    if (turn && (!session || !dispatch_id)) return;
    const id = show(
      session ? tr('导出完整子会话') : tr('导出整个 Antigravity 对话'),
      `
   ${session ? `<p>${tr('包含本对话中共用此 Session ID 的全部派单和续派。')}</p><div class="tools-path" dir="ltr">${esc(session)}</div>` : `<p>${tr('包含当前 Antigravity 对话及其全部 Codex 和 DSH 派单。')}</p>`}
   <label class="tools-check"><input type="checkbox" id="include-native">${tr('附带原生日志（按执行轮次提取）')}</label>
   <p>${tr('日志可能包含代码、路径和密钥。文件只保存到本机，分享前请检查。')}</p>
   <button type="button" class="primary">${tr('保存 ZIP 到下载目录')}</button>`,
    );
    const button = body.querySelector('button')!;
    button.onclick = async () => {
      button.disabled = true;
      message.textContent = tr('正在导出…');
      try {
        const data = await call('export_monitor_logs', {
          conversation_id: owner,
          dispatch_id,
          ...(session ? { expected_session_id: session } : {}),
          raw: body.querySelector('input')!.checked,
        });
        if (id !== seq) return;
        const path = String(data.path);
        const missing = data.missing as string[];
        body.innerHTML = `<p>${tr('已导出 {0} 笔派单', Number(data.count))}</p><div class="tools-path">${esc(path)}</div>
         <button class="defaults-model-btn copy-path">${tr('复制文件路径')}</button>`;
        message.textContent = missing?.length ? tr('缺少部分原生日志，详见压缩包内的说明。') : '';
        body.querySelector('button')!.onclick = async (ev) => {
          const btn = ev.currentTarget as HTMLButtonElement;
          btn.textContent = (await copy(path)) ? tr('已复制') : tr('请手动复制');
        };
      } catch (e) {
        if (id === seq) {
          message.textContent = error(e);
          button.disabled = false;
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
    const resume = action === 'resume',
      clear = action === 'clear';
    const id = show(
      b.textContent!,
      `<p>${
        clear
          ? tr('清除后将无法恢复该目标。')
          : resume
            ? tr('从原会话继续。若已达上限，将追加本对话设置的轮数。')
            : tr('停止自动续跑，等待本轮结束。')
      }</p>
     <button class="primary">${esc(b.textContent)}</button>`,
    );
    const confirm = body.querySelector('button')!;
    const child = crypto.randomUUID();
    confirm.onclick = async () => {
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
