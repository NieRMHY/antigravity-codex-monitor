// All panel pickers share the model menu's viewport positioning and top layer.
export function positionPicker(trigger: HTMLElement, menu: HTMLElement): void {
  const anchor = trigger.getBoundingClientRect();
  const { clientWidth, clientHeight } = document.documentElement;
  const preferred =
    menu.id === 'effort-options'
      ? 228
      : Math.max(anchor.width, trigger.dataset.historyScope !== undefined ? 142 : Number(trigger.dataset.pickerMinWidth || 0));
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

export type PickerOption = { value: string; label: string; detail?: string; badge?: string; disabled?: boolean };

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
        .join(document.documentElement.lang==='en'?', ':'，'),
    );
    menu.setAttribute('aria-label', label());
  }
  function open(fromEnd = false) {
    const rows = choices();
    if (events || trigger.disabled || !rows.some(row => !row.disabled)) return;
    events = new AbortController();
    const { signal } = events;
    let index = rows.findIndex((item) => item.value === trigger.value);
    const options = rows.map((row, i) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.tabIndex = -1;
      button.disabled = !!row.disabled;
      button.dataset.value = row.value;
      button.setAttribute('role', 'option');
      button.setAttribute('aria-selected', String(i === index));
      button.textContent = row.label;
      button.title = row.label;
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
    if (index < 0 || rows[index].disabled) index = fromEnd ? options.length - 1 : 0;
    const focus = (i: number, step = 1) => {
      while (options[i]?.disabled) i += step;
      if (!options[i]) return;
      index = i;
      const item = options[index];
      item.focus({ preventScroll: true });
      const bounds = item.getBoundingClientRect(),
        view = menu.getBoundingClientRect();
      if (bounds.top < view.top + 5) menu.scrollTop += bounds.top - view.top - 5;
      else if (bounds.bottom > view.bottom - 5) menu.scrollTop += bounds.bottom - view.bottom + 5;
    };
    focus(index, fromEnd ? -1 : 1);
    let search = '',
      lastKey = 0;
    menu.onkeydown = (e) => {
      if (e.key === 'Tab') {
        close(true);
        return;
      }
      if (e.key === 'Escape') close(true);
      else if (e.key === 'ArrowUp') focus(index - 1, -1);
      else if (e.key === 'ArrowDown') focus(index + 1);
      else if (e.key === 'Home') focus(0);
      else if (e.key === 'End') focus(options.length - 1, -1);
      else if (e.key.length === 1 && e.key !== ' ' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        search = (e.timeStamp - lastKey > 700 ? '' : search) + e.key.toLocaleLowerCase();
        lastKey = e.timeStamp;
        const next = rows.findIndex((row) => !row.disabled && row.label.toLocaleLowerCase().startsWith(search));
        if (next >= 0) focus(next);
      } else return;
      e.preventDefault();
      e.stopPropagation();
    };
    const outside = (e: Event) => {
      if (!trigger.contains(e.target as Node) && !menu.contains(e.target as Node)) close();
    };
    const viewport = trigger.closest('.tools-scroll,.task-options,#iw-content,#approval-content,.native-fields,.branch-pane,.chat-feed,dialog');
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
    // Dynamic forms may be replaced by a new server response while open.
    const observer = new ResizeObserver(align);
    observer.observe(trigger);
    signal.addEventListener('abort', () => observer.disconnect(), { once: true });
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

// Keep native options, constraint validation and change handlers as the form's
// source of truth. Use the same top-layer picker in drawers and inline forms.
const fieldPickers = new WeakMap<HTMLSelectElement, () => void>();
let nextFieldId = 0;

export function syncSelects(container: HTMLElement) {
  for (const field of container.querySelectorAll<HTMLSelectElement>('select:not([multiple])')) {
    let sync = fieldPickers.get(field);
    if (!sync && field.hasAttribute('data-segmented')) {
      sync = bindSegments(field, () => field.getAttribute('aria-label') || '',
        () => Array.from(field.options, o => ({value:o.value,label:o.label})));
      field.addEventListener('change',sync);
      fieldPickers.set(field,sync);
    }
    if (!sync) {
      const trigger = document.createElement('button');
      trigger.type = 'button';
      trigger.id = field.id ? field.id + '-picker' : 'field-picker-' + ++nextFieldId;
      trigger.className = 'field-picker';
      trigger.dataset.pickerMinWidth = '184';
      const label = () => field.getAttribute('aria-label') ||
        field.closest('label')?.firstChild?.textContent?.trim() || '';
      const options = () => Array.from(field.options, option => ({
        value: option.value, label: option.label, disabled: option.disabled, detail: option.dataset.detail,
      }));
      const placeholder = () => document.documentElement.lang === 'en' ? 'Choose a session' : '选择会话';
      field.before(trigger);
      const refresh = bindPicker(trigger, label, options, placeholder);
      let previous = '';
      sync = () => {
        const signature = JSON.stringify([label(), field.value, field.disabled, options(), placeholder()]);
        if (signature === previous) return;
        previous = signature;
        trigger.value = field.value;
        trigger.disabled = field.disabled || !field.options.length;
        refresh();
        const selected = field.selectedOptions[0];
        trigger.title = [selected?.label, selected?.dataset.detail].filter(Boolean).join(document.documentElement.lang==='en'?', ':'，');
        trigger.classList.toggle('is-placeholder', field.required && !field.value);
      };
      trigger.addEventListener('change', event => {
        event.stopPropagation();
        field.value = trigger.value;
        field.dispatchEvent(new Event('input', { bubbles: true }));
        field.dispatchEvent(new Event('change', { bubbles: true }));
      });
      field.addEventListener('change', sync);
      field.addEventListener('invalid', event => {
        event.preventDefault();
        trigger.focus();
      });
      field.hidden = true;
      fieldPickers.set(field, sync);
    }
    sync();
  }
}

// The original value control owns form state and emits the same change event as a picker.
export function bindSegments(
  field: HTMLSelectElement | HTMLButtonElement,
  label: () => string,
  options: () => PickerOption[],
) {
  const group = document.createElement('div');
  group.className = 'pv-segments';
  group.id = field.id + '-segments';
  group.setAttribute('role', 'radiogroup');
  field.hidden = true;
  field.after(group);
  const buttons = options().map(option => {
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.value = option.value;
    button.setAttribute('role', 'radio');
    button.textContent = option.label;
    if (option.badge) button.title = option.badge;
    button.onclick = () => {
      if (field.disabled || button.disabled || field.value === option.value) return;
      field.value = option.value;
      sync();
      field.dispatchEvent(new Event('input', { bubbles: true }));
      field.dispatchEvent(new Event('change', { bubbles: true }));
    };
    button.onkeydown = e => {
      const items = buttons.filter(b=>!b.disabled), n=items.length, i=items.indexOf(button);
      if (i < 0) return;
      const next = {ArrowUp:i-1,ArrowDown:i+1,ArrowLeft:i-1,ArrowRight:i+1,Home:0,End:n-1}[e.key];
      if (next === undefined) return;
      e.preventDefault();
      const target = items[(next+n)%n];
      target.click();
      target.focus();
    };
    group.append(button);
    return button;
  });
  function sync() {
    group.setAttribute('aria-label',label());
    for (const b of buttons) {
      const active = b.dataset.value === field.value;
      b.setAttribute('aria-checked',String(active));
      b.disabled = field.disabled;
      b.tabIndex = active ? 0 : -1;
    }
  }
  sync();
  return sync;
}
