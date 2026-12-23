// Keep DSH's native sidebar and remote subscriptions. Only contribute badges.
window.__ModuleLoader__.load({
  id: 'dsh-antigravity-monitor',
  factory: (require) => {
    const React = require('react');
    const h = React.createElement;
    const t = (zh, en) =>
      (document.documentElement.lang || navigator.language).toLowerCase().startsWith('zh') ? zh : en;
    function apply(ctx) {
      let plan, stopped = false, timer;
      const listeners = new Set();
      const notify = () => listeners.forEach((f) => f());
      const listen = (cb) => {
        listeners.add(cb);
        return () => listeners.delete(cb);
      };
      const getPlan = () => plan;
      function Badge({ sessionId, full = false }) {
        const record = React.useSyncExternalStore(listen, getPlan)?.sources?.[sessionId];
        if (!record || record.imported) return null;
        const label = t('来自 Antigravity 派单', 'From Antigravity');
        const detail = [label, record.chat || record.conversation, record.dispatch]
          .filter(Boolean)
          .join(' · ');
        return h(
          'span',
          {
            'data-monitor-origin': sessionId,
            title: detail,
            'aria-label': detail,
            style: {
              fontSize: full ? 11 : 10,
              fontWeight: 600,
              whiteSpace: 'nowrap',
              borderRadius: 4,
              marginInline: 4,
              padding: '2px 4px',
              background: 'rgba(75,130,220,.13)',
              color: 'inherit',
            },
          },
          full ? label : 'AG',
        );
      }
      for (const [name, full] of [
        ['sidebar.session.row.trailing', false],
        ['sidebar.session.row.hover', true],
        ['conversation.session.header.actions', true],
      ]) {
        ctx.slots.inject(name, () =>
          ctx.slots.register({ name, id: 'antigravity-monitor.origin', order: -20 }, (props) =>
            h(Badge, { sessionId: props.sessionId, full }),
          ),
        );
      }
      async function poll() {
        try {
          if (document.hidden) return;
          const r = await fetch('/monitor/origin-badges-v2', {
            cache: 'no-store',
            credentials: 'same-origin',
          });
          if (!r.ok) throw Error('view unavailable ' + r.status);
          const next = await r.json();
          if (stopped) return;
          if (JSON.stringify(next) !== JSON.stringify(plan)) {
            plan = next;
            notify();
          }
        } catch (e) {
          if (!stopped && plan) {
            plan = undefined;
            notify();
          }
        } finally {
          if (!stopped) timer = setTimeout(poll, 3000);
        }
      }
      ctx.effect(() => () => {
        stopped = true;
        clearTimeout(timer);
      });
      void poll();
    }
    return { inject: ['slots'], apply };
  },
});
