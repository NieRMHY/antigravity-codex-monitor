// The preferred height belongs to the viewport, not to a particular dispatch.
export function wireDeckSize(expand: () => void) {
  const deck = document.getElementById('multi-task-deck')!;
  const list = document.getElementById('multi-deck-list')!;
  const grip = document.getElementById('mt-divider')!;
  const feed = document.getElementById('chat-scroll')!;
  const branches = document.getElementById('branch-dock');
  if (!deck || !list || !feed || !grip) return;
  let desired = 0,
    lastKey = '',
    pointer: number | null = null,
    start = 0,
    height = 0;
  function size(remember = false) {
    const key = innerWidth <= 780 ? 'ag_monitor_deck_narrow' : 'ag_monitor_deck_wide';
    if (key !== lastKey) {
      lastKey = key;
      try {
        desired = Number(localStorage.getItem(key)) || 0;
      } catch {
        desired = 0;
      }
    }
    const available = list.clientHeight + (feed.clientHeight || branches?.clientHeight || 0);
    const maximum = Math.max(56, Math.floor(available - Math.min(190, available * 0.56)));
    const target = Math.min(maximum, Math.max(56, desired || Math.min(360, available * 0.48)));
    const nextHeight = Math.round(target) + 'px';
    if (deck.style.getPropertyValue('--deck-height') !== nextHeight) {
      deck.style.setProperty('--deck-height', nextHeight);
    }
    grip.setAttribute('aria-valuemax', String(maximum));
    grip.setAttribute('aria-valuenow', String(Math.round(target)));
    if (remember) {
      desired = Math.round(target);
      try {
        localStorage.setItem(key, String(desired));
      } catch {}
    }
  }
  grip.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || pointer !== null) return;
    e.preventDefault();
    pointer = e.pointerId;
    start = e.clientY;
    height = list.clientHeight;
    grip.setPointerCapture(pointer);
  });
  grip.addEventListener('pointermove', (e) => {
    if (e.pointerId !== pointer || Math.abs(e.clientY - start) < 3) return;
    if (!deck.classList.contains('is-deck-expanded')) expand();
    desired = height + e.clientY - start;
    size(true);
  });
  grip.addEventListener('lostpointercapture', () => {
    pointer = null;
  });
  grip.addEventListener('keydown', (e) => {
    if (!['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(e.key)) return;
    e.preventDefault();
    const current = list.clientHeight;
    if (!deck.classList.contains('is-deck-expanded')) expand();
    desired =
      e.key === 'Home' ? 56 : e.key === 'End' ? innerHeight : current + (e.key === 'ArrowDown' ? 28 : -28);
    size(true);
  });
  grip.addEventListener('dblclick', () => {
    desired = 0;
    try {
      localStorage.removeItem(lastKey);
    } catch {}
    size();
  });
  // The pager can wrap when a page adds the "locate" button. Resizing
  // the observed list during delivery would invalidate the feed again.
  let frame: number | undefined;
  function scheduleSize() {
    if (frame !== undefined) return;
    frame = requestAnimationFrame(() => {
      frame = undefined;
      size();
    });
  }
  const observer = new ResizeObserver(scheduleSize);
  observer.observe(feed);
  if (branches) observer.observe(branches);
  observer.observe(list);
  window.addEventListener('resize', scheduleSize);
  size();
}
