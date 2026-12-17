// All panel pickers share the model menu's viewport positioning and top layer.
export function positionPicker(trigger: HTMLElement, menu: HTMLElement): void {
  const anchor = trigger.getBoundingClientRect();
  const { clientWidth, clientHeight } = document.documentElement;
  const preferred =
    menu.id === 'effort-options'
      ? 228
      : Math.max(anchor.width, trigger.dataset.historyScope !== undefined ? 142 : 0);
  const width = Math.min(clientWidth - 16, preferred);
  menu.style.width = width + 'px';
  menu.style.left = Math.max(8, Math.min(anchor.left, clientWidth - width - 8)) + 'px';
  const below = clientHeight - anchor.bottom - 14;
  const above = anchor.top - 14;
  const up = below < Math.min(270, menu.scrollHeight + 2) && above > below;
  menu.style.maxHeight = Math.max(0, Math.min(270, up ? above : below)) + 'px';
  menu.style.top = up ? 'auto' : anchor.bottom + 6 + 'px';
  menu.style.bottom = up ? clientHeight - anchor.top + 6 + 'px' : 'auto';
}

export function togglePicker(trigger: HTMLElement, menu: HTMLElement, open: boolean): void {
  trigger.setAttribute('aria-expanded', String(open));
  if (open) {
    menu.hidden = false;
    menu.showPopover?.();
    positionPicker(trigger, menu);
  } else if (!menu.hidden) {
    menu.hidePopover?.();
    menu.hidden = true;
  }
}

export type PickerOption = { value: string; label: string; detail?: string; badge?: string };

export function bindPicker(
  trigger: HTMLButtonElement,
  label: () => string,
  choices: () => PickerOption[],
  placeholder = () => '',
) {
  const text = document.createElement('span');
  trigger.classList.add('picker-trigger');
  trigger.append(text);
  trigger.setAttribute('aria-haspopup', 'listbox');
  trigger.setAttribute('aria-expanded', 'false');
  const menu = document.createElement('div');
  menu.id = trigger.id + '-options';
  menu.className = 'picker-options';
  menu.hidden = true;
  menu.setAttribute('popover', 'manual');
  menu.setAttribute('role', 'listbox');
  trigger.setAttribute('aria-controls', menu.id);
  trigger.after(menu);

  function badge(value: string) {
    const mark = document.createElement('span');
    mark.className = 'picker-badge';
    mark.textContent = value;
    return mark;
  }

  let events: AbortController | undefined;
  function close(restore = false) {
    if (!events) return;
    events.abort();
    events = undefined;
    togglePicker(trigger, menu, false);
    if (restore) trigger.focus({ preventScroll: true });
  }
  function refresh() {
    close();
    const selected = choices().find((item) => item.value === trigger.value);
    text.textContent = selected?.label || placeholder();
    if (selected?.badge) text.append(badge(selected.badge));
    if (selected?.detail) {
      const detail = document.createElement('small');
      detail.textContent = selected.detail;
      text.append(detail);
    }
    if (selected?.detail) trigger.title = selected.detail;
    else trigger.removeAttribute('title');
    trigger.setAttribute(
      'aria-label',
      [label(), selected?.label || placeholder(), selected?.badge, selected?.detail]
        .filter(Boolean)
        .join(' · '),
    );
    menu.setAttribute('aria-label', label());
  }
  function open(fromEnd = false) {
    const rows = choices();
    if (!rows.length || events) return;
    events = new AbortController();
    const { signal } = events;
    let index = rows.findIndex((item) => item.value === trigger.value);
    const options = rows.map((row, i) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.tabIndex = -1;
      button.dataset.value = row.value;
      button.setAttribute('role', 'option');
      button.setAttribute('aria-selected', String(i === index));
      button.textContent = row.label;
      if (row.badge) button.append(badge(row.badge));
      if (row.detail) {
        const detail = document.createElement('small');
        detail.textContent = row.detail;
        button.append(detail);
        button.title = row.detail;
      }
      button.onclick = () => {
        close(true);
        if (trigger.value === row.value) return;
        trigger.value = row.value;
        refresh();
        trigger.dispatchEvent(new Event('change', { bubbles: true }));
      };
      return button;
    });
    menu.replaceChildren(...options);
    togglePicker(trigger, menu, true);
    if (index < 0) index = fromEnd ? options.length - 1 : 0;
    const focus = (i: number) => {
      index = Math.max(0, Math.min(options.length - 1, i));
      const item = options[index];
      item.focus({ preventScroll: true });
      const bounds = item.getBoundingClientRect(),
        view = menu.getBoundingClientRect();
      if (bounds.top < view.top + 5) menu.scrollTop += bounds.top - view.top - 5;
      else if (bounds.bottom > view.bottom - 5) menu.scrollTop += bounds.bottom - view.bottom + 5;
    };
    focus(index);
    let search = '',
      lastKey = 0;
    menu.onkeydown = (e) => {
      if (e.key === 'Tab') {
        close(true);
        return;
      }
      if (e.key === 'Escape') close(true);
      else if (e.key === 'ArrowUp') focus(index - 1);
      else if (e.key === 'ArrowDown') focus(index + 1);
      else if (e.key === 'Home') focus(0);
      else if (e.key === 'End') focus(options.length - 1);
      else if (e.key.length === 1 && e.key !== ' ' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        search = (e.timeStamp - lastKey > 700 ? '' : search) + e.key.toLocaleLowerCase();
        lastKey = e.timeStamp;
        const next = rows.findIndex((row) => row.label.toLocaleLowerCase().startsWith(search));
        if (next >= 0) focus(next);
      } else return;
      e.preventDefault();
      e.stopPropagation();
    };
    const outside = (e: Event) => {
      if (!trigger.contains(e.target as Node) && !menu.contains(e.target as Node)) close();
    };
    const viewport = trigger.closest('.tools-scroll,.task-options');
    const align = () => {
      const anchor = trigger.getBoundingClientRect();
      const bounds = viewport?.getBoundingClientRect();
      if (!anchor.width || (bounds && (anchor.bottom <= bounds.top || anchor.top >= bounds.bottom)))
        close();
      else positionPicker(trigger, menu);
    };
    document.addEventListener('pointerdown', outside, { capture: true, signal });
    document.addEventListener('focusin', outside, { signal });
    window.addEventListener('resize', align, { signal });
    viewport?.addEventListener('scroll', align, { signal });
    trigger.closest('dialog')?.addEventListener('close', () => close(), { signal });
    trigger.closest('details')?.addEventListener('toggle', align, { signal });
  }
  trigger.onclick = () => (menu.hidden ? open() : close());
  trigger.onkeydown = (e) => {
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
    e.preventDefault();
    e.stopPropagation();
    open(e.key === 'ArrowUp' || e.key === 'End');
  };
  refresh();
  return refresh;
}
