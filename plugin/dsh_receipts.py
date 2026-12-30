"""Local confirmation, dispatch receipt preferences and panel actions."""
import subprocess
import sys

import dsh_alerts
import dsh_native
import routing


def confirm(message, *, workspace=False):
    # Independent of LLM-supplied origin, panel visibility and the HTTP preview.
    # Tk must live on a main thread. Keep its lifecycle separate from the MCP worker pool.
    helper = """
import sys, tkinter as tk
from tkinter import messagebox
root = tk.Tk()
root.withdraw()
try:
    root.attributes('-topmost', True)
    ok = messagebox.askyesno(sys.argv[1], sys.stdin.buffer.read().decode('utf-8'),
                             default='no', parent=root)
finally:
    root.destroy()
print('yes' if ok else 'no')
"""
    try:
        title = "Monitor · Workspace" if workspace else "Monitor"
        proc = subprocess.run([sys.executable, '-I', '-c', helper, title], input=message.encode('utf-8'),
                              capture_output=True, timeout=240, creationflags=dsh_native.FLAGS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("A local interactive confirmation is required. No authorization issued.") from exc
    if proc.returncode or proc.stdout.strip() != b'yes':
        raise ValueError(routing.localize("未确认工作区更改。") if workspace else "Monitor confirmation declined.")


def panel(owner):
    if owner:
        with routing.connection() as db:
            pref = preferences(db,owner)
            if pref['revision'] or pref['global_revision']:
                return {'dsh_inspection':dict(preferences=pref)}
    return {}


def preferences(db, owner):
    rows, next_policy = {}, None
    if db is not None:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        table = 'monitor_receipt_preferences' if 'monitor_receipt_preferences' in tables else 'monitor_watch_preferences'
        if table in tables:
            rows = {r[0]:tuple(r[1:]) for r in db.execute(
                f"SELECT owner,policy,revision FROM {table} WHERE owner IN ('',?)",(owner,))}
        if owner and 'monitor_next_receipt' in tables:
            row = db.execute("SELECT policy FROM monitor_next_receipt WHERE owner=?",(owner,)).fetchone()
            next_policy = row[0] if row else None
    default, global_revision = rows.get('',('normal',0))
    choice, revision = rows.get(owner,('inherit',0))
    return dict(policy=default if choice=='inherit' else choice, choice=choice,
                revision=revision, next_policy=next_policy,
                global_policy=default, global_revision=global_revision)


def migrate_preferences(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='monitor_receipt_preferences'").fetchone():
        return
    db.execute("""CREATE TABLE monitor_receipt_preferences(
          owner TEXT PRIMARY KEY,policy TEXT NOT NULL,revision INTEGER NOT NULL)""")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='monitor_watch_preferences'").fetchone():
        db.execute("""INSERT INTO monitor_receipt_preferences SELECT owner,policy,revision
                      FROM monitor_watch_preferences""")


def _store(db, owner, choice, revision):
    migrate_preferences(db)
    db.execute("INSERT OR REPLACE INTO monitor_receipt_preferences VALUES(?,?,?)", (owner,choice,revision+1))


def set_global_receipt(db, value, revision):
    if value not in ('normal','silent') or type(revision) is not int or preferences(db,'')['global_revision'] != revision:
        raise ValueError('Refresh receipt settings.')
    _store(db, '', value, revision)


def consume_next(db, owner):
    # Called in the launch transaction. Invalidate a draft opened before launch.
    migrate_preferences(db)
    db.execute("DELETE FROM monitor_next_receipt WHERE owner=?", (owner,))
    db.execute("UPDATE monitor_receipt_preferences SET revision=revision+1 WHERE owner=?", (owner,))


def dsh_selected(db, owner):
    if db is None:
        return False
    request = routing.executor_request(db,owner)
    if request:
        return bool(request['confirmed'] and request['executor']=='dsh')
    return routing.previous_executor(db,owner)=='dsh'


def panel_capabilities(db, owner):
    import event_followup
    prefs = preferences(db,owner)
    live = event_followup.available(db,owner) and event_followup.requested_mode() != 'timer'
    try:
        live = live and event_followup.read_listener_record().get('dsh_alerts')==2
    except (OSError,ValueError):
        live = False
    return dict(**prefs,events=live,selected=dsh_selected(db,owner))


def save_preferences(owner, version, changes):
    import event_followup
    if not owner or set(changes) not in ({'policy'}, {'next_policy'}):
        raise ValueError("Invalid preference.")
    with routing.connection() as db:
        info = panel_capabilities(db,owner)
    if info['revision']!=version:
        raise ValueError('Refresh settings.')
    single = 'next_policy' in changes
    value = changes['next_policy' if single else 'policy']
    if value not in ('normal','silent','inherit') or (value=='silent' and not info['events']):
        raise ValueError('App events unavailable.')
    label = {'normal':'正常通知 / Normal receipts', 'silent':'静默完成 / Silent success',
             'inherit':'跟随默认 / Inherit'}[value]
    label += ('\n仅当前对话下一笔新 DSH 派单 / Next new DSH task in this chat only.' if single else
              '\n当前对话的新 DSH 派单 / New DSH tasks in this chat.')
    confirm(f"DSH 回执与定时 / DSH settings\n{owner}\n{label}")
    with routing.connection(True) as db:
        if not event_followup.host_state(owner)[0] or preferences(db,owner)['revision']!=version:
            raise ValueError('Refresh settings.')
        _store(db, owner, changes.get('policy',info['choice']), version)
        if 'next_policy' in changes:
            db.execute("""CREATE TABLE IF NOT EXISTS monitor_next_receipt(
                        owner TEXT PRIMARY KEY, policy TEXT NOT NULL CHECK(policy IN ('normal','silent')))""")
            if value=='inherit':
                db.execute("DELETE FROM monitor_next_receipt WHERE owner=?", (owner,))
            else:
                db.execute("INSERT OR REPLACE INTO monitor_next_receipt VALUES(?,?)", (owner,value))
        return preferences(db,owner)


def reply_recipients(owner):
    """Resolve titles only on explicit user selection, never on a dashboard poll."""
    chats = routing.session_routes._project_chats()
    if owner not in chats:
        return []
    project = chats[owner][1].lower()
    ids = [key for key, (_, pid) in chats.items() if key != owner
           and routing.is_identity(key) and pid.lower() == project]
    titles = routing.session_routes.chat_titles({"chat_tokens": ids})
    return [dict(id=key, title=titles.get(key, "")[:120]) for key in ids]


def confirm_reply(sender, data):
    """Confirm exactly one continuation. The App binds this to a one-use ticket."""
    allowed = {'ownership', 'expected_owner_revision', 'recipient'}
    if set(data) - allowed != {'dispatch_id','parent_dispatch_id','expected_parent_revision','reply','receipt_policy'}:
        raise ValueError('Invalid reply settings.')
    parent = routing.identity(data['parent_dispatch_id'])
    routing.identity(data['dispatch_id'])
    policy = data['receipt_policy']
    if policy not in ('normal','silent') or not data['expected_parent_revision'] or not isinstance(data['reply'], str):
        raise ValueError('Invalid receipt policy.')
    with routing.connection() as db:
        row = db and db.execute("SELECT conversation,executor FROM jobs WHERE id=?", (parent,)).fetchone()
        if not row or row['executor'] not in ('dsh', 'codex'):
            raise ValueError('Task unavailable.')
        owner = row['conversation']
    if sender != owner and (data.get('ownership') not in ('keep','switch')
                            or type(data.get('expected_owner_revision')) is not int):
        raise ValueError('Refresh the session and choose a recipient.')
    spec = dsh_alerts.options(policy)
    if 'recipient' in data:
        target = routing.identity(data['recipient'])
        if (target == owner or data.get('ownership') != 'switch'
                or type(data.get('expected_owner_revision')) is not int
                or (target != sender and not routing.session_routes._shared_project(sender, target))):
            raise ValueError("Refresh and select a different chat in this project.")
        spec['recipient'] = target
    elif data.get('ownership') == 'switch' and sender != owner:
        raise ValueError('Choose the destination chat.')
    message = f"本次续派回执 / Reply receipt ({row['executor']})\n{sender}\n{parent}\n{policy}"
    if 'recipient' in spec:
        message += f"\n转交会话、本次回执和后续通知 / Transfer session, receipt and future notices to\n{target}"
    else:
        message += f"\n继承父单 / Parent chat\n{owner}"
    confirm(message)
    return spec


def panel_action(owner, revision, action, data):
    import event_followup
    routing.identity(owner)
    if type(revision) is not int or not isinstance(data,dict) or not event_followup.host_state(owner)[0]:
        raise ValueError("Open the original App conversation.")
    if action=='recipients':
        return dict(recipients=reply_recipients(owner))
    if action=='override':
        spec = confirm_reply(owner, data)
        target = spec.pop('recipient', '')
        dsh_alerts.issue(owner, data, spec, recipient=target)
        return {'confirmed':True}
    if action=='inspect':
        with routing.connection() as db:
            return panel_capabilities(db,owner)
    if action=='settings':
        return save_preferences(owner,revision,data)
    raise ValueError('Unknown receipt operation.')
