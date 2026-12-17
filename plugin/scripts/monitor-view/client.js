// Project grouping via the DSH sidebar slot. No disk or session writes by the view.
window.__ModuleLoader__.load({
  id: 'dsh-antigravity-monitor',
  factory: (require) => {
    const React = require('react');
    const h = React.createElement;
    const { useState } = React;
    const t = (zh, en) =>
      (document.documentElement.lang || navigator.language).toLowerCase().startsWith('zh') ? zh : en;
    const key = 'monitor.project.enabled';
    function groupRows(visible, list, plan) {
      const archive = new Set(visible.archivedSessionIds);
      const targets = new Map(plan?.assignments);

      const native = new Map();
      const groups = new Map(
        visible.items.map((w) => {
          for (const id of w.sessionIds) native.set(id, w.workspaceId);
          return [w.workspaceId, { id: w.workspaceId, name: w.title, rows: [], path: w.path }];
        }),
      );
      for (const { target, label } of Object.values(plan?.sources || {})) {
        if (target && label && !groups.has(target))
          groups.set(target, { id: target, name: label, rows: [] });
      }
      const none = { id: 'other', name: t('未分组', 'Ungrouped'), rows: [] };
      for (const id of new Set(list.ids)) {
        const s = list.byId[id];
        if (!s || archive.has(id) || s.blank || s.origin === 'side' || s.origin === 'subagent') continue;
        const group = groups.get(targets.get(id)) || groups.get(native.get(id)) || none;
        group.rows.push(s);
      }
      return [...groups.values(), none]
        .filter((g) => g.rows.length)
        .sort((a, b) => b.rows.length - a.rows.length);
    }
    function apply(ctx) {
      let enabled = true;
      try {
        enabled = localStorage.getItem(key) !== 'off';
      } catch {}
      let remove,
        plan,
        stopped = false,
        timer;
      const listeners = new Set();
      const notify = () => listeners.forEach((f) => f());
      const listen = (cb) => {
        listeners.add(cb);
        return () => listeners.delete(cb);
      };
      const getPlan = () => plan;
      const button = {
        display: 'block',
        font: 'inherit',
        color: 'inherit',
        border: 0,
        background: 'transparent',
        cursor: 'pointer',
        textAlign: 'left',
        width: '100%',
        borderRadius: 7,
        padding: '7px 10px',
        whiteSpace: 'nowrap',
        overflow: 'hidden',
        textOverflow: 'ellipsis',
      };
      const icon = (open) =>
        h(
          'svg',
          {
            width: 16,
            height: 16,
            viewBox: '0 0 24 24',
            fill: 'none',
            stroke: 'currentColor',
            strokeWidth: 1.6,
            strokeLinejoin: 'round',
            style: { flexShrink: 0, opacity: 0.7 },
            'aria-hidden': true,
          },
          h('path', {
            d: open
              ? 'M3 18V6Q3 4 5 4H10L13 7H19Q21 7 21 9V10M3 19 6 10H23L20 19Z'
              : 'M3 19V5H10L13 8H21V19Z',
          }),
        );
      const openSession = (id) => ctx.uiWorkspace.openSession(id);
      function Badge({ sessionId, full = false }) {
        const record = React.useSyncExternalStore(listen, getPlan)?.sources?.[sessionId];
        if (!record) return null;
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
      function Browser(p) {
        const sessions = p.useSessions((state) => state);
        const ws = p.useWorkspaces((state) => state);
        const map = React.useSyncExternalStore(listen, getPlan);
        const { bindScrollerRef } = p.useSectionScroller();
        const [closed, toggle] = useState({});
        const groups = groupRows(ws, sessions, map);
        const counts = new Map();
        for (const g of groups) counts.set(g.name, (counts.get(g.name) || 0) + 1);
        const active = Object.values(sessions.byId).find((s) => s?.retainedBy?.mainView > 0);
        return h(
          'section',
          {
            'data-monitor-projects': '',
            ref: bindScrollerRef,
            style: {
              height: '100%',
              minHeight: 0,
              boxSizing: 'border-box',
              overflowY: 'auto',
              padding: '5px 8px',
              fontSize: 13,
            },
          },
          h(
            'div',
            { style: { margin: '8px 10px', fontSize: 12, opacity: 0.7 } },
            t('项目视图', 'Projects'),
          ),
          groups.map((g) =>
            h(
              'section',
              { key: g.id, 'data-project': g.id },
              h(
                'button',
                {
                  style: {
                    ...button,
                    fontWeight: 550,
                    display: 'flex',
                    alignItems: 'center',
                    gap: 7,
                    marginTop: 4,
                  },
                  title: g.path,
                  'aria-expanded': !closed[g.id],
                  onClick: () => toggle((prev) => ({ ...prev, [g.id]: !prev[g.id] })),
                },
                icon(!closed[g.id]),
                h('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis' } }, g.name),
                counts.get(g.name) > 1
                  ? h(
                      'small',
                      { style: { opacity: 0.6 } },
                      g.path?.split(/[\\/]/).at(-2) || g.id.slice(0, 6),
                    )
                  : null,
                h('span', { style: { marginLeft: 'auto', fontSize: 12, opacity: 0.55 } }, g.rows.length),
              ),
              !closed[g.id] &&
                g.rows.map((s) =>
                  h(
                    'button',
                    {
                      key: s.id,
                      'data-session': s.id,
                      'aria-current': active?.id === s.id ? 'true' : 'false',
                      title: s.cwd,
                      style: {
                        ...button,
                        paddingLeft: 33,
                        background: s.id === active?.id ? 'rgba(90,130,200,.14)' : 'transparent',
                      },
                      onClick: () => {
                        p.expandSidebar();
                        openSession(s.id);
                      },
                    },
                    s.running ? t('运行中  ', 'Running  ') : '',
                    h(Badge, { sessionId: s.id }),
                    s.title || s.displayTitle || s.id,
                  ),
                ),
            ),
          ),
        );
      }
      function switchView(next) {
        enabled = next;
        if (remove && (!enabled || !plan?.assignments.length)) {
          remove();
          remove = undefined;
        }
        if (!remove && plan?.assignments.length && enabled && ctx.slots.spec('sidebar.workspaces')) {
          const other = ctx.slots.entriesOfSlot('sidebar.workspaces')[0];
          if (other && (other.options.priority ?? 0) < 0) return;
          remove = ctx.slots.register({ name: 'sidebar.workspaces', priority: -20 }, Browser);
        }
        notify();
      }
      function Toggle() {
        const isOn = React.useSyncExternalStore(listen, () => !!remove);
        const data = React.useSyncExternalStore(listen, getPlan);
        if (!data?.assignments.length) return null;
        return h(
          'button',
          {
            'data-monitor-toggle': '',
            style: { ...button, fontSize: 12 },
            onClick: () => {
              try {
                localStorage.setItem(key, isOn ? 'off' : 'on');
              } catch {}
              switchView(!isOn);
            },
          },
          isOn ? t('切回原始工作区', 'Original workspaces') : t('按项目查看', 'Group by project'),
        );
      }
      ctx.slots.inject('sidebar.footer.action', () =>
        ctx.slots.register(
          {
            name: 'sidebar.footer.action',
            id: 'monitor.project-view',
            order: 200,
          },
          Toggle,
        ),
      );
      async function poll() {
        try {
          if (document.hidden) return;
          const r = await fetch('/monitor/project-view-v1', {
            cache: 'no-store',
            credentials: 'same-origin',
          });
          if (!r.ok) throw Error('view unavailable ' + r.status);
          const next = await r.json();
          if (stopped) return;
          if (JSON.stringify(next) !== JSON.stringify(plan)) {
            plan = next;
            switchView(enabled);
          } else if (enabled && !remove) switchView(true);
        } catch (e) {
          if (!stopped && plan) {
            plan = undefined;
            switchView(enabled);
          }
        } finally {
          if (!stopped) timer = setTimeout(poll, 3000);
        }
      }
      ctx.effect(() => () => {
        stopped = true;
        clearTimeout(timer);
        remove?.();
      });
      void poll();
    }
    return { inject: ['slots', 'sessions', 'workspaces', 'uiWorkspace', 'uiSession'], apply };
  },
});
