"""Opt-in DSH delivery. No host credentials or model-selected recipients."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time

import routing


def exists(db):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitor_receipt_policy'").fetchone() is not None


def install(db):
    # Additive tables only. No ALTER, changes to jobs, or migrations on a normal launch.
    db.execute("""CREATE TABLE IF NOT EXISTS monitor_receipt_policy(
        dispatch TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
        policy TEXT NOT NULL, notify TEXT NOT NULL, request TEXT NOT NULL,
        suppressed TEXT)""")


def policy(db, dispatch):
    if dispatch and exists(db):
        return db.execute("SELECT * FROM monitor_receipt_policy WHERE dispatch=?", (dispatch,)).fetchone()


def notification_mode(p):
    """Receipt-only rows also store 'off'. Only an explicit opt-out silences the dispatch."""
    if not p:
        return 'inherit'
    if p['notify'] == 'off' and p['request'] not in (
            digest(options(notify_mode='off')), digest(options(p['policy'], 'off'))):
        return 'inherit'
    return p['notify']


def public(db, dispatch):
    p = policy(db, dispatch)
    if not p:
        return {}
    mode = notification_mode(p) if p["notify"] in ("off", "session") else "off"
    return dict(receipt_policy=p["policy"], notify_mode=mode)


def options(receipt_policy=None, notify_mode=None):
    if receipt_policy is None and notify_mode is None:
        return None
    if receipt_policy not in (None, 'normal', 'silent') or notify_mode not in (None, 'off', 'session'):
        raise ValueError('Use normal DSH or Goal with notify_mode="session" (choose This turn for one use) or "off".')
    return dict(receipt=receipt_policy, notify=notify_mode)


def digest(value):
    if isinstance(value,dict) and '_grant' in value:
        value={k:v for k,v in value.items() if k!='_grant'}
    # Preserve the v2.8.10 replay key for unchanged requests.
    if isinstance(value,dict) and set(value)=={'receipt','notify'}:
        value=dict(value,watch=None,revision=None)
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()).hexdigest()


def ticket(owner, args, spec):
    values = [owner, args.get('dispatch_id') or '', args.get('parent_dispatch_id') or '',
              args.get('prompt') or args.get('reply'), args.get('mode'), args.get('cwd') or '', spec,
              args.get('resume_session_id') or '', args.get('dsh_permission'), args.get('dsh_mode'),
              args.get('dsh_agent'), args.get('dsh_model'), args.get('dsh_allow_subagents'),
              args.get('expected_parent_revision') or '', args.get('followup_mode') or '']
    if args.get('ownership') is not None or args.get('expected_owner_revision') is not None:
        values.extend([args.get('ownership'),args.get('expected_owner_revision')])
    return routing.database().parent / 'monitor-grants' / digest(values)


def attest(event, args):
    """PreToolUse binds a single explicit request to a live App chat, not CLI arguments."""
    if not any(args.get(k) is not None for k in ('receipt_policy', 'notify_mode')):
        return
    import event_followup
    import followup_hook
    followup_hook.use_server_home()
    owner = routing.identity(event['conversationId'])
    status, folder = event_followup.host_state(owner)
    if not status or not event.get('artifactDirectoryPath') or Path(event['artifactDirectoryPath']).resolve() != folder.resolve():
        return
    spec = options(*(args.get(k) for k in ('receipt_policy','notify_mode')))
    issue(owner, args, spec)


def issue(owner, args, spec, *, recipient=""):
    import followup_hook
    path = ticket(owner, args, spec)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.parent.resolve()!=path.parent.absolute():
        return
    for old in path.parent.iterdir():
        if re.fullmatch('[a-f0-9]{64}', old.name) and old.stat().st_mtime < time.time() - 180:
            old.unlink(missing_ok=True)
    proof = {'issued': routing.now_ms(), 'challenge': secrets.token_hex(16)}
    if recipient:
        proof["recipient"] = recipient
    followup_hook.save(path, proof)


def authorize(args):
    spec = options(*(args[k] for k in ('receipt_policy','notify_mode')))
    if spec is None:
        return None
    import event_followup
    owner = routing.identity(args['conversation_id'])
    path = ticket(owner, args, spec)
    claimed = path.with_suffix('.' + secrets.token_hex(12))
    try:
        if path.parent.resolve()!=path.parent.absolute() or path.is_symlink():
            raise ValueError("Unsafe Monitor approval path.")
        path.rename(claimed)
        proof = json.loads(claimed.read_bytes())
        if not 0 <= routing.now_ms() - proof['issued'] <= 120000:
            raise ValueError("The Monitor request expired. Resubmit in the original App conversation.")
    except (OSError, KeyError, TypeError) as exc:
        raise ValueError("This option needs the updated Antigravity App hook and original conversation.") from exc
    finally:
        claimed.unlink(missing_ok=True)
    # Only the locally confirmed panel grant can supply a third-party
    # destination. Include it in the replay digest, never in the model schema.
    if proof.get("recipient"):
        if args.get("origin") != "panel" or args.get("ownership") != "switch" or not args.get("parent_dispatch_id"):
            raise ValueError("Invalid panel receipt destination.")
        spec["recipient"] = routing.identity(proof["recipient"])
    if spec['notify']=='session':
        with routing.connection() as db:
            old = policy(db, args.get('dispatch_id'))
            if old and old['request'] == digest(spec):
                return spec
            if not event_followup.available(db, owner):
                raise ValueError("Start the App sidecar before enabling DSH notifications.")
        import dsh_automation
        spec['_grant']=dsh_automation.request_scope(owner,args)
    return spec


def replay(db, dispatch, requested):
    p = policy(db, dispatch)
    if (p['request'] if p else digest(None)) != digest(requested):
        raise ValueError("Dispatch ID already has another receipt or alert policy.")


def bind(db, owner, dispatch, requested, *, parent=None, followup_mode=''):
    import event_followup
    inherited = policy(db, parent)
    if not requested and (not inherited or inherited['policy']=='normal'):
        return
    opts = requested or {}
    mode = opts.get('receipt') or (inherited['policy'] if inherited else 'normal')
    notify = opts.get('notify') or 'off'
    if notify=='session':
        if '_grant' not in opts:
            raise ValueError('Confirm session access in the original App conversation.')
        db.execute("""CREATE TABLE IF NOT EXISTS monitor_session_requests(
             dispatch TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,scope TEXT,stamp TEXT)""")
        db.execute('INSERT INTO monitor_session_requests VALUES(?,?,?)',(dispatch,*opts['_grant']))
    if notify not in ('session','off'):
        raise ValueError('Use notify_mode="session" or "off".')
    if mode == 'silent' or notify != 'off':
        if event_followup.requested_mode(followup_mode) == 'timer' or not event_followup.register_in_transaction(db, owner, dispatch):
            raise ValueError("Silent receipts and alerts require a live App sidecar. Timer mode cannot stay silent.")
    install(db)
    db.execute("INSERT INTO monitor_receipt_policy(dispatch,policy,notify,request) VALUES(?,?,?,?)",
               (dispatch, mode, notify, digest(requested)))


def requires_events(db, dispatch):
    p = policy(db, dispatch)
    return bool(p and (p['policy'] == 'silent' or p['notify'] != 'off'))


def explicit_receipt(p):
    if not p:
        return None
    # A notification-only request leaves receipt selection to the launch.
    if p['notify'] in ('off','session') and p['request'] == digest(options(notify_mode=p['notify'])):
        return None
    return p['policy']


def freeze_receipt(db, job, p, panel_receipt):
    import dsh_receipts
    import event_followup
    owner, did = job['conversation'], job['id']
    prefs = dsh_receipts.preferences(db, owner)
    explicit = explicit_receipt(p)
    if panel_receipt and explicit and panel_receipt != explicit:
        raise ValueError('This dispatch already specifies a DSH receipt policy.')
    once = prefs['next_policy']
    mode = explicit or panel_receipt or once or prefs['policy']
    if once:
        dsh_receipts.consume_next(db, owner)
    # Timer-only dispatches retain their existing follow-up behavior for
    # defaults. Never silently downgrade an explicit one-shot request.
    if mode == 'silent' and not event_followup.watched(db, did):
        if explicit or panel_receipt or once:
            raise ValueError('Silent receipts require App events. Choose normal or enable the sidecar.')
        mode = 'normal'
    if p:
        if mode != p['policy']:
            db.execute('UPDATE monitor_receipt_policy SET policy=? WHERE dispatch=?', (mode, did))
    elif mode == 'silent' or panel_receipt or once:
        install(db)
        db.execute("""INSERT INTO monitor_receipt_policy(dispatch,policy,notify,request)
                      VALUES(?,?,'off',?)""", (did, mode, digest(None)))
    else:
        return None
    return policy(db, did)


def check_start(db, job, executor, options=None, *, retry=False, panel_receipt=None):
    p = policy(db, job['id'])
    if executor=='dsh' and not retry and not job['parent_dispatch_id']:
        p = freeze_receipt(db, job, p, panel_receipt)
    if not p:
        return
    # Codex supports per-reply delivery only. DSH defaults and session grants stay DSH-only.
    panel_reply = (executor == 'codex' and p['notify'] == 'off'
                   and 'parent_dispatch_id' in job.keys() and job['parent_dispatch_id']
                   and (job['origin'] == 'panel' or p['request'] == digest(None)))
    if executor != 'dsh' and not panel_reply:
        raise ValueError("Monitor receipt and notification options require DSH.")
    import event_followup
    if p['notify'] not in ('session','off'):
        raise ValueError('Replace the old notification request with notify_mode="session".')
    if p['notify']=='session':
        import dsh_native
        host = dsh_native.descriptor()
        if (host and (host.get('monitorAlerts') != 2 or dsh_native.needs_restart(host))) or (
                not host and not dsh_native.available() and (options or {}).get('mode')!='goal'):
            raise ValueError("Start a compatible native DSH host first.")
    if requires_events(db, job['id']):
        if not event_followup.available(db, job['conversation']) or not event_followup.watched(db, job['id']):
            raise ValueError("App events unavailable. Dispatch was not started.")
        try:
            record = event_followup.read_listener_record()
        except (OSError, ValueError):
            record = {}
        if record.get('dsh_alerts') != 2:
            raise ValueError("Reload the Monitor sidecar before using DSH alerts.")


def suppress(db, receipt, token):
    if receipt.get('executor') == 'codex':
        if not db.execute("SELECT 1 FROM jobs WHERE id=? AND executor='codex' AND parent_dispatch_id IS NOT NULL",
                          (receipt['dispatch_id'],)).fetchone():
            return False
    elif receipt.get('executor') != 'dsh':
        return False
    if (receipt['status'] != 'completed'
            or receipt['interaction_state'] != 'completed' or receipt.get('pending_questions') or receipt.get('goal')
            or receipt.get('truncated') and not receipt.get('final_message')
            or (receipt.get('final_message') or '').rstrip().endswith(('?', '？'))):
        return False
    p = policy(db, receipt['dispatch_id'])
    if not p:
        return False
    if p['policy'] != 'silent':
        return False
    db.execute("UPDATE monitor_receipt_policy SET suppressed=? WHERE dispatch=?", (token, receipt['dispatch_id']))
    return True


def scan(value):
    if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]|'
                 r'bearer[\s\ufeff]|sk-[a-z0-9_-]{8}|AIza[a-z0-9_-]{10}|-----BEGIN |'
                 r'(?:token|secret|password|api[_-]?key|密码|密钥)[\s\ufeff]*[:=：]|https?://[^\s\ufeff]+\?',value,re.I):
        raise ValueError('Remove credentials and sensitive data from the notification.')


def clean(value):
    if not isinstance(value,str):
        raise ValueError('Invalid DSH notification.')
    value=value.replace('\r\n','\n').replace('\r','\n')
    scan(value)
    value=value.strip(' \t\n\r\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff')
    if not value:
        raise ValueError('Empty DSH notification.')
    return value
