import { tr, language } from './language';

const paths = {
  clock: 'M12 7v5l3 2m6-2a9 9 0 1 1-9-9 9 9 0 0 1 9 9Z',
  goal: 'M21 12a9 9 0 1 1-9-9m5 9a5 5 0 1 1-5-5m0 5 8-8m-3-1v4h4',
  file: 'M6 3h8l5 5v13H5V3Zm7 0v6h6M9 13h6m-6 4h5',
  pause: 'M8 5v14M16 5v14', resume: 'm6 4 13 8-13 8Z',
  clear: 'M4 6h16m-13 0 1 15h8l1-15m-8 0V3h6v3M10 10v6m4-6v6',
  back: 'M20 12H4m6-6-6 6 6 6', close: 'M6 6l12 12M6 18 18 6',
  right: 'm9 6 6 6-6 6',
  copy: 'M9 8h10a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2ZM16 5V3H3v13h1',
  chat: 'M4 4h16q1 0 1 2v10q0 2-2 2H9l-6 4V6q0-2 1-2ZM7 9h9M7 13h6',
  folder: 'M3 7v12h18V6H11L9 4H3ZM3 9h18', send: 'M21 3 3 10.2l7.3 3.5L14 21ZM10.3 13.7 21 3',
  check: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM8 12l2.6 2.7L16 9',
  download: 'M12 3v12m-5-5 5 5 5-5M3 15v4q0 2 2 2h14q2 0 2-2v-4',
  info: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 11v5M12 8v.2',
  native: 'M4 10h10a6 6 0 0 1 0 12h-3M9 5l-5 5 5 5',
  lookup: 'M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0Zm-2 6 5 5',
  tasks: 'M3 6h5v5H3zm13 7h5v5h-5zM8 8.5h4v7h4',
};
export function panelIcon(key: keyof typeof paths) {
  return `<svg class="pv-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[key]}"/></svg>`;
}

export function wireDefaultPages(dialog: HTMLDialogElement) {
  const tabs = Array.from(dialog.querySelectorAll<HTMLButtonElement>('[data-default-tab]'));
  const body = dialog.querySelector<HTMLElement>('#defaults-body')!;
  const subtitle = dialog.querySelector<HTMLElement>('.pv-head small')!;
  const hints = ['管理派单方式和 Git 工作区', '传输模式适用于所有对话', '管理回执、模型与任务执行'];
  const offsets = [0, 0, 0];
  let active = 0;
  function select(index: number, reset = false) {
    if (reset) offsets.fill(0);
    else offsets[active] = body.scrollTop;
    active = index;
    tabs.forEach((tab, i) => {
      const show = i === active;
      tab.tabIndex = show ? 0 : -1;
      tab.setAttribute('aria-selected', String(show));
      document.getElementById(tab.getAttribute('aria-controls')!)!.hidden = !show;
    });
    subtitle.textContent = tr(hints[index]);
    body.scrollTop = offsets[index];
  }
  tabs.forEach((tab, i) => {
    tab.onclick = () => select(i);
    tab.onkeydown = event => {
      const n = tabs.length;
      const next = { ArrowLeft: (i + n - 1) % n, ArrowRight: (i + 1) % n, Home: 0, End: n - 1 }[event.key];
      if (next === undefined) return;
      event.preventDefault();
      select(next);
      tabs[next].focus();
    };
  });
  return () => select(0, true);
}

type Checkpoint = {report_ms: number; rounds: number; phase: string; changed_count?: number; changed_files?: string[]};

// Only static icons use HTML. Task names and paths can contain arbitrary text.
export function checkpointList(container: HTMLElement) {
  let previousDay = '';
  let first = true;
  return (g: Checkpoint, phase: string) => {
    const date = new Date(g.report_ms);
    const day = date.toLocaleDateString(language, {dateStyle: 'long'});
    if (day !== previousDay) {
      const caption = document.createElement('h3');
      caption.textContent = day;
      container.append(caption);
      previousDay = day;
    }
    const item = document.createElement('article');
    item.className = 'pv-record';
    const fileNames = g.changed_files || [];
    const count = Math.max(fileNames.length, g.changed_count || 0);
    const title = document.createElement('header');
    const round = document.createElement('b');
    round.textContent = language === 'en' ? 'Round '+g.rounds : '第 '+g.rounds+' 轮';
    const badge = document.createElement('span');
    badge.className = 'pv-phase';
    badge.dataset.phase = g.phase;
    badge.textContent = phase;
    const time = document.createElement('time');
    time.textContent = date.toLocaleTimeString(language, {hour12:false});
    title.append(round, badge, time);
    item.append(title);
    const truncated = count > fileNames.length;
    const files = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = tr('{0} 个文件', count);
    if (truncated) {
      const mark = document.createElement('small');
      mark.textContent = tr('文件列表已截断');
      summary.append(mark);
    }
    files.append(summary);
    const list = document.createElement('ul');
    for (const name of fileNames) {
      const row = document.createElement('li');
      row.innerHTML = panelIcon('file');
      const path = document.createElement('bdi');
      const end = Math.max(name.lastIndexOf('/'),name.lastIndexOf('\\')) + 1;
      const base = document.createElement('b');
      base.textContent = name.slice(end);
      path.append(name.slice(0,end),base);
      row.append(path);
      list.append(row);
    }
    if (truncated) {
      const ellipsis = document.createElement('li');
      ellipsis.textContent = '…';
      list.append(ellipsis);
    }
    if (count) {
      files.append(list);
      files.open = first;
      item.append(files);
    } else {
      const none = document.createElement('small');
      none.textContent = summary.textContent;
      item.append(none);
    }
    first = false;
    container.append(item);
  };
}

