import { tr } from './language';
import type { SessionTarget } from './task-tools';
export type StopTarget = { dispatch_id: string; run_token: string; conversation_id: string; all_history: boolean };
type Target = { info?:string; watchTarget?:string; row: string; title: string; session_id: string; dispatch_id: string; conversation_id: string; all_history: boolean; stop?: StopTarget; scheduled?:boolean; stopPending?:boolean; native?: SessionTarget };
export type DeleteReply = { owners?: string[]; blocked_shared?: boolean; confirmation?: string; count?: number; native?: boolean; executor?: string; deleted?: boolean; dispatch_ids?: string[]; independent_worktrees?: number; error?: string };

export function wireConversationMenu(find: (sid: string) => Target | undefined,
    request: (target: Target, confirmation: string) => Promise<DeleteReply>,
    deleted: (target: Target, ids: string[]) => void, requestStop: (run: StopTarget, scheduled?: boolean) => Promise<void>,
    copySession?: (sid: string) => Promise<void>, exportSession?: (target: SessionTarget) => void, inspect?:(id:string,button:HTMLElement)=>void) {
  const menu = document.getElementById('conversation-menu');
  const dialog = document.getElementById('delete-dialog') as HTMLDialogElement | null;
  if (!menu || !dialog) return;
  const watch = menu.querySelector<HTMLButtonElement>('#menu-watch-task');
  const info = menu.querySelector<HTMLButtonElement>('#menu-task-info');
  const details = menu.querySelector<HTMLElement>('#task-info');
  if (info && details) info.onclick = () => {
    details.hidden = !details.hidden;
    info.setAttribute('aria-expanded', String(!details.hidden));
    placeMenu();
  };
  const copy = menu.querySelector<HTMLButtonElement>('[data-copy-session]')!;
  const save = menu.querySelector<HTMLButtonElement>('[data-export-session]')!;
  const separator = menu.querySelector<HTMLElement>('[role="separator"]')!;
  const items = () => [...menu.querySelectorAll<HTMLButtonElement>('button:enabled:not([hidden])')];
  const action = menu.querySelector<HTMLButtonElement>('[data-menu-delete]')!;
  const stop = menu.querySelector<HTMLButtonElement>('[data-menu-stop]')!;
  const stopLabel = stop.querySelector<HTMLElement>('[data-stop-label]')!;
  const stopError = menu.querySelector<HTMLElement>('[data-stop-error]')!;
  const scheduleHint = menu.querySelector<HTMLElement>('#schedule-stop-hint')!;
  const stopping = new Set<string>();
  const cancel = dialog.querySelector<HTMLButtonElement>('[data-delete-cancel]')!;
  const confirm = dialog.querySelector<HTMLButtonElement>('[data-delete-confirm]')!;
  const title = dialog.querySelector<HTMLElement>('[data-delete-title]')!;
  const description = dialog.querySelector<HTMLElement>('[data-delete-detail]')!;
  const error = dialog.querySelector<HTMLElement>('[data-delete-error]')!;
  let opener: HTMLButtonElement | null = null;
  let target: Target | undefined;
  let revision = '';
  let deleting = false;
  let confirmingStop = false;

  function currentButton() {
    if (!opener || opener.isConnected) return opener;
    const list = document.getElementById(opener.dataset.list!);
    return [...list?.querySelectorAll<HTMLButtonElement>('[data-more-session]') || []]
      .find(button => button.dataset.row === opener!.dataset.row);
  }
  function hideMenu(restore = false) {
    confirmingStop = false;
    if (details) details.hidden = true;
    info?.setAttribute('aria-expanded','false');
    stopLabel.textContent = tr("中止本单");
    menu!.hidden = true;
    const button = currentButton();
    button?.setAttribute('aria-expanded', 'false');
    if (restore) button?.focus({preventScroll:true});
  }
  function placeMenu() {
    const anchor = currentButton();
    if (!anchor?.getClientRects().length) { hideMenu(); return; }
    anchor.setAttribute('aria-expanded', 'true');
    const rect = anchor.getBoundingClientRect();
    const width = menu!.offsetWidth, height = menu!.offsetHeight;
    const left = rect.right + width + 12 <= innerWidth ? rect.right + 5 : rect.left - width - 5;
    menu!.style.left = Math.max(8, left) + 'px';
    menu!.style.top = Math.max(8, Math.min(rect.top + (rect.height - height) / 2, innerHeight - height - 8)) + 'px';
  }
  function refresh() {
    if (menu!.hidden || !target) return;
    const run = target.stop;
    const row = find(target.row);
    if (info && details) {
      info.hidden = !row?.info;
      info.textContent = tr("任务详情");
      if (details.textContent !== row?.info) details.textContent = row?.info || '';
    }
    const current = row?.stop;
    const sameSession = !!target.native && target.native.native_session_id === row?.native?.native_session_id
      && target.native.conversation_id === row.native.conversation_id;
    copy.hidden = !sameSession || !copySession;
    save.hidden = !sameSession || !exportSession;
    if(watch){
      watch.hidden=!inspect || !row?.watchTarget || row.watchTarget!==target.watchTarget;
      watch.onclick=()=>{
        const id=target?.watchTarget, button=currentButton();
        if(id && button && target && find(target.row)?.watchTarget===id){hideMenu(true);inspect?.(id,button)}
      };
    }
    separator.hidden = copy.hidden && save.hidden && (!watch || watch.hidden);
    // Keep the run the user opened, even if a new turn starts in the same row.
    const live = !!run && !!current && run.run_token === current.run_token && run.dispatch_id === current.dispatch_id
      && run.conversation_id === current.conversation_id && run.all_history === current.all_history
      && !!target.scheduled === !!row?.scheduled;
    stop.disabled = !run || !live || stopping.has(run.run_token) || !!row?.stopPending;
    stop.title = live ? '' : tr("当前没有可终止的运行任务");
    scheduleHint.hidden = !target.scheduled;
    if (target.scheduled) {
      stopLabel.textContent = confirmingStop ? tr("确认中止当前轮次") : tr("中止当前轮次");
      scheduleHint.textContent = !live ? tr("轮次已变化，请刷新后重试。") : tr("后续计划仍会执行。");
      stop.setAttribute('aria-describedby',scheduleHint.id);
    } else {
      stop.removeAttribute('aria-describedby');
    }
    placeMenu();
  }
  document.addEventListener('click', event => {
    const button = (event.target as Element).closest<HTMLButtonElement>('[data-more-session]');
    if (!button) return;
    const same = currentButton() === button && !menu!.hidden;
    hideMenu();
    if (same) return;
    target = find(button.dataset.row!);
    if (!target) return;
    opener = button;
    stopError.hidden = true;
    menu!.hidden = false;
    refresh();
    items()[0]?.focus({preventScroll:true});
  });
  document.addEventListener('pointerdown', event => {
    if (!menu!.hidden && !menu!.contains(event.target as Node) && !(event.target as Element).closest('[data-more-session]')) hideMenu();
  });
  menu.addEventListener('keydown', event => {
    if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      event.preventDefault();
      const buttons = items();
      const i = buttons.indexOf(document.activeElement as HTMLButtonElement);
      const next = event.key === 'Home' ? buttons[0] : event.key === 'End' ? buttons.at(-1)
        : buttons[(i + (event.key === 'ArrowUp' ? -1 : 1) + buttons.length) % buttons.length];
      next?.focus();
      return;
    }
    if (event.key === 'Escape' || event.key === 'Tab') {
      if (event.key === 'Escape') event.preventDefault();
      hideMenu(true);
    }
  });
  window.addEventListener('resize', () => { if (!menu!.hidden) hideMenu(true); });
  document.addEventListener('scroll', event => {
    const anchor = currentButton();
    if (!menu!.hidden && anchor && event.target instanceof Node && event.target.contains(anchor)) placeMenu();
  }, true);
  copy.onclick = () => {
    refresh();
    if (menu.hidden || copy.hidden || !target?.native) return;
    hideMenu(true);
    void copySession?.(target.native.native_session_id);
  };
  save.onclick = () => {
    refresh();
    if (menu.hidden || save.hidden || !target?.native) return;
    hideMenu(true);
    exportSession?.(target.native);
  };
  stop.onclick = async () => {
    refresh();
    const chosen = target;
    if (menu!.hidden || stop.disabled || !chosen?.stop) return;
    const run = chosen.stop;
    if (!confirmingStop) {
      confirmingStop = true;
      stopLabel.textContent = chosen.scheduled ? tr("确认中止当前轮次") : tr("确认中止本单");
      placeMenu();
      return;
    }
    stopping.add(run.run_token);
    stop.disabled = true;
    stopError.hidden = true;
    try {
      await requestStop(run, chosen.scheduled);
      if (target === chosen && !menu!.hidden) hideMenu(true);
    } catch (e) {
      if (target === chosen && !menu!.hidden) {
        stopError.textContent = e instanceof Error ? e.message : String(e);
        stopError.hidden = false;
      }
    } finally {
      stopping.delete(run.run_token);
      refresh();
    }
  };
  action.onclick = async () => {
    if (!target) return;
    const chosen = target;
    hideMenu();
    title.textContent = chosen.title;
    description.textContent = tr("正在核对这段对话的派发记录…");
    error.hidden = true;
    revision = '';
    confirm.disabled = true;
    dialog!.showModal();
    cancel.focus();
    try {
      const plan = await request(chosen, '');
      if (!dialog!.open || target !== chosen) return;
      if (plan.blocked_shared) throw Error(tr("该会话还关联其他对话。请在全部历史中核对删除范围。"));
      if (!plan.confirmation) throw Error(plan.error || tr("无法读取这段对话的派发记录"));
      revision = plan.confirmation;
      const records = (plan.count ?? 1) > 1 ? plan.count + tr(" 条派发记录") : tr("对应的派发记录");
      description.textContent = tr("将删除") + (plan.native ? tr("本机聊天文件及") : '') + records + tr('。')
        + (plan.native && plan.executor === 'codex' ? tr("如有派生的子对话，也会一并删除。") : '')
        + (plan.executor === 'dsh' ? tr("关联的 Goal 进度记录和代删文件的恢复副本也会永久删除。") : '');
      if (plan.independent_worktrees) description.textContent += tr("没有其他任务或计划使用且内容未改动的并行工作树也会一并清理。");
      if (plan.owners?.length) description.textContent += tr("涉及以下对话：{0}", plan.owners.join(", "));
      confirm.disabled = false;
    } catch (e) {
      if (!dialog!.open || target !== chosen) return;
      description.textContent = '';
      error.textContent = e instanceof Error ? e.message : String(e);
      error.hidden = false;
    }
  };
  cancel.onclick = () => dialog!.close();
  dialog.addEventListener('cancel', event => { if (deleting) event.preventDefault(); });
  dialog.addEventListener('close', () => {
    target = undefined;
    const button = currentButton();
    if (button?.getClientRects().length) button.focus({preventScroll:true});
    else document.getElementById(matchMedia('(max-width:780px)').matches ? 'task-trigger' : 'side-search')?.focus({preventScroll:true});
  });
  confirm.onclick = async () => {
    if (!target || !revision || deleting) return;
    deleting = true;
    confirm.disabled = cancel.disabled = true;
    confirm.textContent = tr("正在删除…");
    error.hidden = true;
    try {
      const reply = await request(target, revision);
      if (!reply.deleted) throw Error(reply.error || tr("删除未完成"));
      deleted(target, reply.dispatch_ids || []);
      dialog!.close();
    } catch (e) {
      error.textContent = e instanceof Error ? e.message : String(e);
      error.hidden = false;
    } finally {
      deleting = false;
      cancel.disabled = confirm.disabled = false;
      confirm.textContent = tr("永久删除");
    }
  };
  return refresh;
}
