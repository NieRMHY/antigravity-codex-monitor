import { tr } from './language';
import type { UpdateState } from './updates';

type Loading = UpdateState['tool_loading'];
const paths = {
  tune: 'M3 6h4m4 0h10M3 12h11m4 0h3M3 18h4m4 0h10M7 6a2 2 0 1 0 4 0 2 2 0 1 0-4 0M14 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0M7 18a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
  x: 'M6 6l12 12M6 18 18 6',
  forward: 'M4 12h16m-6-6 6 6-6 6',
  back: 'M20 12H4m6-6-6 6 6 6',
  right: 'm9 6 6 6-6 6',
  copy: 'M10 8h9q2 0 2 2v9q0 2-2 2h-9q-2 0-2-2v-9q0-2 2-2ZM15 5V4a1 1 0 0 0-1-1H5Q3 3 3 5v9q0 1 1 1h1',
  done: 'm5 12 4 4L19 6',
  ok: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM8 12l2.6 2.7L16 9',
  info: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 11v5M12 8v.2',
  send: 'M21 3 3 10.2l7.3 3.5L14 21ZM10.3 13.7 21 3',
  resume: 'M4 10h10a6 6 0 0 1 0 12h-3M9 5l-5 5 5 5',
  batch: 'm12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5',
  pulse: 'M2 12h5l3-8 4 16 3-8h5',
  switch: 'M3 8h17l-4-4M21 16H4l4 4',
  chat: 'M4 4h16q1 0 1 2v10q0 2-2 2H9l-6 4V6q0-2 1-2ZM7 9h9M7 13h6',
  stop: 'M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0ZM9 9h6v6H9Z',
  folder: 'M3 7v12h18V6H11L9 4H3ZM3 9h18',
  list: 'M8 6h12M8 12h12M8 18h12M3 6h.5M3 12h.5M3 18h.5',
  shield: 'M12 2 4 5v6c0 5 4 9 8 11 4-2 8-6 8-11V5Zm-4 10 3 3 5-6',
  book: 'M5 4h14v16H5ZM9 8h6M9 12h6M9 16h4',
  bell: 'M4 17c2-3 2-4 2-8a6 6 0 0 1 12 0c0 4 0 5 2 8ZM10 20q2 3 4 0'
};
type Icon = keyof typeof paths;

// Match by ID, since each tool can move between groups in local settings.
const tools = new Map<string, [string, Icon]>([
  ['open_codex_monitor', ['发起派单', 'send']],
  ['continue_monitor_dispatch', ['续接派单', 'resume']],
  ['open_codex_monitor_batch', ['批量派单', 'batch']],
  ['get_dispatch_status', ['查询派单状态', 'pulse']],
  ['set_monitor_executor', ['切换执行器', 'switch']],
  ['reply_to_monitor_question', ['回复任务提问', 'chat']],
  ['steer_monitor_dispatch', ['补充执行指令', 'send']],
  ['cancel_monitor_dispatch', ['取消派单', 'stop']],
  ['list_dsh_models', ['查看 DSH 模型', 'batch']],
  ['list_codex_models', ['查看 Codex 模型', 'batch']],
  ['list_dsh_workspaces', ['查看 DSH 工作区', 'folder']],
  ['manage_dsh_workspace', ['管理 DSH 工作区', 'tune']],
  ['list_codex_sessions', ['查看 Codex 会话', 'list']],
  ['list_dsh_sessions', ['查看 DSH 会话', 'list']],
  ['read_session', ['读取会话记录', 'book']],
  ['notify_conversation', ['通知其他对话', 'bell']],
  ['respond_to_dsh_delegation', ['回应 DSH 委托', 'shield']],
]);

function icon(name: Icon): SVGSVGElement {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', paths[name]);
  svg.append(path);
  return svg;
}

export function wireToolLoading() {
  const dialog = document.getElementById('tools-dialog') as HTMLDialogElement;
  const entry = document.getElementById('menu-tools')!;
  const get = (name: string) => document.getElementById('tools-' + name)!;
  const tabs = Array.from(dialog.querySelectorAll<HTMLButtonElement>('[role=tab]'));
  const list = get('list'), guide = get('guide'), steps = get('steps');
  const hint = get('hint') as HTMLDetailsElement;
  const feedback = get('feedback');
  const groups = ['eager', 'lazy', 'disabled'] as const;
  const empty = ['当前没有预加载的工具', '当前没有按需加载的工具', '当前没有禁用的工具'];
  let loading: Loading, active = 0, timer = 0, copyRevision = 0;

  for (const el of dialog.querySelectorAll<HTMLElement>('[data-tl-icon]')) {
    el.append(icon(el.dataset.tlIcon as Icon));
  }

  function resetFeedback() {
    copyRevision++;
    window.clearTimeout(timer);
    feedback.textContent = '';
    steps.hidden = true;
    steps.textContent = '';
  }

  async function copy(text: string, button: HTMLElement, source?: HTMLElement) {
    resetFeedback();
    const revision = copyRevision;
    try {
      await navigator.clipboard.writeText(text);
      if (!dialog.open || revision !== copyRevision) return;
      if (source) {
        button.replaceChildren(icon('done'));
        button.classList.add('tl-done');
        window.setTimeout(() => {
          button.replaceChildren(icon('copy'));
          button.classList.remove('tl-done');
        }, 1400);
      }
      feedback.textContent = source ? tr('已复制') : tr('已复制两条命令');
    } catch {
      if (!dialog.open || revision !== copyRevision) return;
      // For combined copy, select only the two commands, never the surrounding instructions.
      const target = source ?? steps;
      if (!source) {
        steps.hidden = false;
        steps.textContent = text;
        steps.focus();
        steps.scrollIntoView({block: 'nearest'});
      }
      const range = document.createRange();
      range.selectNodeContents(target);
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
      feedback.textContent = tr('内容已选中，请手动复制');
    }
    timer = window.setTimeout(() => { feedback.textContent = ''; }, 2100);
  }

  function copyButton(code: HTMLElement, label: string) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'tl-icon tl-copy';
    button.title = label;
    button.setAttribute('aria-label', label);
    button.append(icon('copy'));
    button.onclick = () => void copy(code.textContent!, button, code);
    return button;
  }

  function select(index: number) {
    resetFeedback();
    active = index;
    tabs.forEach((tab, i) => {
      tab.setAttribute('aria-selected', String(index === i));
      tab.tabIndex = index === i ? 0 : -1;
    });
    list.setAttribute('aria-labelledby', tabs[index].id);
    list.replaceChildren();
    const ids = loading?.[groups[index]] ?? [];
    for (const id of ids) {
      const [label, symbol] = tools.get(id) ?? ['其他工具', 'list'];
      const row = document.createElement('div');
      row.className = 'tl-row';
      const mark = document.createElement('span');
      mark.className = 'tl-mark';
      mark.append(icon(symbol));
      const words = document.createElement('div');
      words.className = 'tl-words';
      const title = document.createElement('h3');
      title.textContent = tr(label);
      const code = document.createElement('code');
      code.textContent = id;
      words.append(title, code);
      row.append(mark, words, copyButton(code, tr('复制工具名 {0}', id)));
      list.append(row);
    }
    if (!ids.length) {
      const message = document.createElement('div');
      message.className = 'tl-empty';
      message.append(icon('ok'), tr(empty[index]));
      list.append(message);
    }
    list.scrollTop = 0;
  }

  tabs.forEach((tab, i) => { tab.onclick = () => select(i); });
  get('tabs').onkeydown = event => {
    const last = tabs.length - 1;
    const moves: Record<string, number> = {ArrowLeft: active ? active - 1 : last,
      ArrowRight: active === last ? 0 : active + 1, Home: 0, End: last};
    const index = moves[event.key];
    if (index == null) return;
    event.preventDefault();
    select(index);
    tabs[index].focus();
  };

  function showPage(recover: boolean) {
    resetFeedback();
    const known = loading?.status === 'config_only';
    const total = groups.reduce((n, group) => n + (loading?.[group]?.length ?? 0), 0);
    get('loading-title').textContent = recover ? tr('检查与恢复') : tr('工具加载与恢复');
    get('count').textContent = recover ? tr('请在解压后的安装包目录中运行')
      : known ? tr('本地配置 · 共 {0} 个工具', total) : tr('暂时无法读取工具配置');
    dialog.querySelector<HTMLElement>('.tl-emblem')!.hidden = recover;
    get('details').hidden = recover || !known;
    get('status').hidden = get('overview').hidden = recover;
    get('back').hidden = get('actions').hidden = guide.hidden = !recover;
    hint.open = false;
    guide.scrollTop = dialog.scrollTop = 0;
  }

  function command(id: string, suffix: string, label: string) {
    const code = document.createElement('code');
    const python = document.createElement('span');
    python.textContent = 'python';
    const option = document.createElement('span');
    option.className = 'tl-option';
    option.textContent = suffix;
    code.append(python, ' install.py ' + (id === 'doctor' ? 'doctor ' : 'tools '), option);
    get(id).replaceChildren(code, copyButton(code, label));
    return code.textContent!;
  }

  function draw(opening = false) {
    const known = loading?.status === 'config_only';
    const undo = known && !!loading?.undo_available;
    const lazy = known && loading?.mode === 'recommended';
    const counts = groups.map(key => loading?.[key]?.length ?? 0);
    tabs.forEach((tab, i) => { tab.querySelector('b')!.textContent = String(counts[i]); });
    get('migration').hidden = !known || !loading?.migrated;
    get('status').lastElementChild!.textContent = [
      known ? tr('共享预算不足时，宿主可能跳过部分工具。') : tr('请先检查宿主和本地配置，再决定是否调整加载方式。'),
      known && counts[2] ? tr('加载方式不会解除工具禁用限制。') : ''
    ].filter(Boolean).join(' ');
    if (opening) active = Math.max(0, counts.findIndex(n => n > 0));
    if (known) select(active);
    else list.replaceChildren();

    const doctor = command('doctor', '--host', tr('复制检查命令'));
    const preview = command('preview', lazy ? '--mode lazy' : '--mode recommended', tr('复制预览命令'));
    get('mode').textContent = lazy ? tr('预览按需加载') : tr('预览推荐设置');
    get('advice').textContent = lazy ? tr('若派单和续接都缺失，可试试全部按需加载。') : tr('推荐仅预加载派单和续接。');
    get('apply-label').textContent = undo ? tr('如何应用或撤销') : tr('如何应用设置');
    get('undo').hidden = !undo;
    if (undo) command('rollback', '--undo', tr('复制撤销预览命令'));
    else get('rollback').replaceChildren();
    get('copy').onclick = () => void copy(doctor + '\n' + preview, get('copy'));
    showPage(!opening && !guide.hidden);
  }

  entry.hidden = false;
  entry.onclick = () => { draw(true); dialog.showModal(); };
  get('close').onclick = () => dialog.close();
  dialog.addEventListener('close', resetFeedback);
  get('recover').onclick = () => { showPage(true); get('back').focus({preventScroll: true}); };
  get('back').onclick = () => { showPage(false); get('recover').focus({preventScroll: true}); };
  return {
    update(next: Loading) {
      if (JSON.stringify(loading) === JSON.stringify(next)) return;
      loading = next;
      if (dialog.open) draw();
    },
    redraw() { if (dialog.open) draw(); }
  };
}
