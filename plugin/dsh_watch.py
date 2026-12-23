"""Leased native DSH watches. The sidecar owns the transport, never a job worker."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time

import dsh_alerts
import dsh_native
import followup_hook
import routing


def exists(db):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='monitor_watch'").fetchone() is not None


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS monitor_watch(
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, root TEXT UNIQUE NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL, applied INTEGER DEFAULT 0, state TEXT NOT NULL, host TEXT NOT NULL,
        targets TEXT NOT NULL, minutes INTEGER NOT NULL, expires INTEGER NOT NULL,
        session TEXT, task TEXT, touched INTEGER, triggered INTEGER, completed INTEGER, next INTEGER,
        failure TEXT, command TEXT NOT NULL, current_job TEXT NOT NULL, started INTEGER,
        failures TEXT, recovery INTEGER DEFAULT 0)""")
    if 'stale_minutes' not in {col[1] for col in db.execute("PRAGMA table_info(monitor_watch)")}:
        db.execute('ALTER TABLE monitor_watch ADD COLUMN stale_minutes INTEGER NOT NULL DEFAULT 0')
    if 'scope' not in {col[1] for col in db.execute("PRAGMA table_info(monitor_watch)")}:
        db.execute("ALTER TABLE monitor_watch ADD COLUMN scope TEXT")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS monitor_active_watch ON monitor_watch(owner)
                  WHERE state NOT IN ('stopped','expired','failed')""")
    db.execute("""CREATE TABLE IF NOT EXISTS monitor_watch_run(
        watch TEXT REFERENCES monitor_watch(id) ON DELETE CASCADE, message TEXT NOT NULL,
        generation INTEGER NOT NULL, started INTEGER NOT NULL, finished INTEGER, PRIMARY KEY(watch,message))""")


def threshold(req, row=None):
    fallback = row['stale_minutes'] if row and 'stale_minutes' in row.keys() else 0
    value = req.get('stale_minutes', fallback)
    if type(value) is not int or (value != 0 and not 5 <= value <= 1440):
        raise ValueError("Use 5–1440 minutes for stale running tasks, or 0 to disable.")
    return value


_OPTIONS = dict(include_progress=False, review='', logs=[], response='diagnose', extended=False)


def _stored(row):
    return json.loads(row['scope'] or '{}') if row and 'scope' in row.keys() else {}


def _scope(req, row=None):
    old = _stored(row)
    old['logs'] = [entry['path'] for entry in old.get('logs', [])]
    fields = {k: req.get(k, old.get(k, v)) for k, v in _OPTIONS.items()}
    if (type(fields['include_progress']) is not bool or type(fields['extended']) is not bool
            or fields['response'] not in ('diagnose', 'supervise')):
        raise ValueError('Invalid watch options.')
    review = fields['review']
    if not isinstance(review, str) or len(review) > 400:
        raise ValueError('Use a review rule of at most 400 characters.')
    fields['review'] = dsh_alerts.clean(review) if review else ''
    logs = fields['logs']
    if (not isinstance(logs, list) or len(logs)>3 or any(not isinstance(p,str) for p in logs)
            or len({os.path.normcase(p) for p in logs}) != len(logs)):
        raise ValueError('Choose up to three distinct log files.')
    for name in logs:
        _log_path(name)
    return fields


def _log_path(name):
    p = Path(name)
    if (not p.is_absolute() or len(name)>384 or name.startswith(('\\\\','//'))
            or ':' in name[len(p.drive):] or re.search(r'[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]',name)
            or p.suffix.lower() not in ('.log','.txt','.csv','.json','.jsonl')
            or any(part.startswith('.') or part.endswith((' ','.')) for part in p.parts[1:])
            or re.search(r'(?i)credential|secret|token|password|cookie|auth|api[_-]?key|config|private|history',p.name)):
        raise ValueError('Use a local, non-sensitive absolute log, text, CSV, JSON or JSONL path.')
    return p


def _identity(p):
    import stat
    meta = p.lstat()
    if (not stat.S_ISREG(meta.st_mode) or not meta.st_ino or meta.st_nlink != 1
            or p.resolve(strict=True) != p or getattr(meta, 'st_file_attributes', 0) & 1024):
        raise ValueError('Log must be a regular local file without links.')
    return [meta.st_dev, meta.st_ino]


def _pin(name):
    try:
        return dict(path=name, identity=_identity(_log_path(name)))
    except (OSError, RuntimeError) as err:
        raise ValueError('Cannot access the approved local log.') from err


def _save_scope(db, wid, req, row):
    if req['action'] not in ('create', 'update'):
        return
    options = _scope(req, row)
    options['logs'] = [_pin(name) for name in options['logs']]
    if row and 'scope' not in row.keys():
        install(db)
    db.execute("UPDATE monitor_watch SET scope=? WHERE id=?", (json.dumps(options),wid))


def _excerpt(value, size=300):
    # Do not forward raw command lines, rich tool payloads, environment dumps or secrets.
    if not isinstance(value,str) or not value.strip():
        return ''
    if re.search(r'(?i)authorization|password|passwd|secret|token|cookie|api[_ -]?key|private.key|'
                 r'://[^/ ]+@|-----BEGIN|[A-Za-z0-9_+/=-]{36,}', value):
        return '[redacted]'
    try:
        return dsh_alerts.clean(value[:size])
    except ValueError:
        return '[redacted]'


def _tail(entry, number):
    import stat
    item = dict(id='log-'+str(number), status='failed', updated=0, log='Source unavailable or replaced. Reauthorize.')
    try:
        p = _log_path(entry['path'])
        if _identity(p) != entry['identity']:
            return item
        fd = os.open(p, os.O_RDONLY | getattr(os,'O_NOFOLLOW',0) | getattr(os,'O_NONBLOCK',0) | getattr(os,'O_BINARY',0))
        with os.fdopen(fd, 'rb') as stream:
            st = os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or [st.st_dev,st.st_ino]!=entry['identity']):
                return item
            offset=max(0,st.st_size-4096)
            stream.seek(offset)
            data=stream.read(4096)
        if b'\x00' in data:
            return item
        if offset:
            # Do not transmit a partial line whose key or redaction prefix was cut off.
            data=data.partition(b'\n')[2]
        lines=data.decode('utf-8-sig').splitlines()[-12:]
        item.update(status='observed',updated=st.st_mtime_ns//1000000,
                    log='\n'.join(_excerpt(x,400) for x in lines)[-1200:] or '[empty]')
    except (OSError, ValueError, RuntimeError):
        pass
    return item


def _progress(db, did, owner):
    # Only material already recorded for this dispatch, no provider sessions or chain of thought.
    row = db.execute("""SELECT substr(prompt,1,420),substr(json_extract(trace,'$.final_message'),1,600),
        json_extract(trace,'$.event_store') FROM jobs WHERE id=? AND conversation=?""",(did,owner)).fetchone()
    if row[2] and db.execute("SELECT 1 FROM sqlite_master WHERE name='job_events'").fetchone():
        records=db.execute("""SELECT event FROM job_events WHERE job_id=? ORDER BY seq DESC LIMIT 24""",(did,))
    else:
        records=db.execute("""SELECT value FROM jobs,json_each(jobs.trace,'$.events') AS e
               WHERE jobs.id=? AND jobs.conversation=? ORDER BY e.key DESC LIMIT 24""",(did,owner))
    notes=[]
    for (record,) in records:
        event=json.loads(record)
        if isinstance(event,dict) and event.get('kind') in ('commentary','error','progress'):
            line=_excerpt(event.get('text'),240)
            if line:
                notes.append(line)
        if len(notes)>=5:
            break
    return dict(objective=_excerpt(row[0],420),recent=notes[::-1],result=_excerpt(row[1],600))


def criteria(req, row=None):
    n = threshold(req, row)
    opt = _scope(req, row)
    labels=[]
    if n:
        labels.append(f"执行中无更新提醒 / Running without updates: {n} min")
    if opt['include_progress']:
        labels.append("向 DSH 发送目标、最近进展和结果片段 / Share objective, recent progress and result excerpts with DSH.")
    if opt['logs']:
        labels.append("向 DSH 发送以下文件末尾片段 / Send log tails to DSH. Do not select sensitive data.")
        labels.extend(f"log-{i}: {name}" for i,name in enumerate(opt['logs'],1))
    if opt['response']=='supervise':
        labels.append("允许原聊天核查后按已有授权纠偏或续派，保留审批 / Allow verified, in-scope correction or redispatch. Keep approvals.")
    if opt['extended']:
        labels.append('扩展范围 / Extended limits: 12 tasks, 7 days')
    if opt['review']:
        labels.append('判断条件 / Review rule: '+opt['review'])
    return ''.join('\n'+label for label in labels)


def validate(req, current=None):
    allowed = {'action','dispatches','interval_minutes','duration_minutes','response','stale_minutes'}
    threshold(req, current)
    if set(req)-allowed-set(_OPTIONS):
        raise ValueError("Unsupported watch option.")
    opt = _scope(req, current)
    maximum, limit = (12,10080) if opt['extended'] else (5,1440)
    action = req.get('action')
    if current is None:
        if action != 'create':
            raise ValueError("Start a dedicated DSH watch first.")
    elif action not in ('pause','resume','stop','update') or 'duration_minutes' in req:
        raise ValueError("Start a new watch to extend authorization.")
    if action in ('pause','resume','stop') and len(req)!=1:
        raise ValueError("Use update to change the inspection scope.")
    ids = req.get('dispatches', json.loads(current['targets']) if current else [])
    minutes = req.get('interval_minutes',current['minutes'] if current else 5)
    duration = req.get('duration_minutes',120)
    if (not isinstance(ids,list) or not (0 if opt['logs'] else 1)<=len(ids)<=maximum or not all(routing.is_identity(x) for x in ids)
            or len(set(ids))!=len(ids) or type(minutes)!=int or type(duration)!=int
            or not 5<=minutes<=1440 or (current is None and not minutes<duration<=limit)):
        raise ValueError("Select unique tasks or logs. Extended mode supports 12 tasks and 7 days. Use 5–1440 minute intervals.")
    return ids, minutes, duration


def _managed_sdk():
    return (not os.environ.get('DEEPSEEK_API_KEY')
            and os.environ.get('ANTIGRAVITY_MONITOR_DSH_STORED_AUTH') == '1')


def choose_host(db=None, owner=''):
    host = dsh_native.descriptor()
    flag = os.environ.get('ANTIGRAVITY_MONITOR_WATCH_DESKTOP')
    if host and (flag=='1' or (flag is None and owner and preferences(db,owner)['desktop'])):
        if host.get("monitorSchedule") != 1 or dsh_native.needs_restart(host):
            raise ValueError("The DSH desktop bridge lacks native watch support. Reload DSH first.")
        return 'desktop'
    if os.environ.get('ANTIGRAVITY_MONITOR_WATCH_SDK') == '1' and dsh_native.available():
        if not os.environ.get('DEEPSEEK_API_KEY') and not _managed_sdk():
            raise ValueError("Configure a DeepSeek key or enable the DSH managed credentials provider.")
        return 'sdk'
    raise ValueError("Native watches are disabled. Enable the isolated SDK preview or a verified desktop host.")


def review(db, owner, args, spec):
    if spec['notify']=='turn':
        return f"允许本轮 DSH 向原聊天发送异常提醒？\nAllow DSH alerts during this turn only?\n\n{owner}\n{args.get('dispatch_id') or args.get('parent_dispatch_id')}"
    req = spec['watch']
    if req.get('action') != 'create':
        if not exists(db) or not args.get('parent_dispatch_id'):
            raise ValueError("Continue the dedicated watch dispatch.")
        row = db.execute("""SELECT w.* FROM monitor_watch w JOIN monitor_receipt_policy p ON p.watch=w.id
                            WHERE w.owner=? AND p.dispatch=?""",(owner,args['parent_dispatch_id'])).fetchone()
        if not row or row['revision'] != spec['revision']:
            raise ValueError("Refresh the current watch revision.")
        ids, minutes, _ = validate(req,row)
        if req['action']=='update' and routing.now_ms()+minutes*60000+1000 >= row['expires']:
            raise ValueError("The interval exceeds the remaining authorization.")
        if req['action'] in ('pause','stop'):
            return ''
        end = time.strftime('%Y-%m-%d %H:%M',time.localtime(row['expires']/1000))
        return (f"确认修改或恢复只读巡检？ / Confirm read-only watch changes?\n{owner}\n"
                + '\n'.join(ids) + f"\n{minutes} min · {end}\n使用 DSH 额度 / Uses DSH quota." + criteria(req, row))
    if args.get('mode')!='read-only' or args.get('resume_session_id') or args.get('parent_dispatch_id'):
        raise ValueError("Start watches in a new read-only DSH session.")
    ids, minutes, duration = validate(req)
    if not db or any(not db.execute('SELECT 1 FROM jobs WHERE conversation=? AND id=?',(owner,did)).fetchone() for did in ids):
        raise ValueError('Watch targets must belong to this conversation.')
    host = choose_host(db,owner)
    return (f"只读巡检 / Read-only watch · {host}\n{owner}\n\n" + '\n'.join(ids) +
            f"\n\n每 {minutes} 分钟，持续 {duration} 分钟。任务编号、状态和更新时间将交给 DSH。"
            "\n仅通知原聊天，不允许自动审批。会使用模型额度。"
            f"\nEvery {minutes} min for {duration} min. DSH receives task IDs, state and timestamps. "
            "Alerts to this chat only. Uses model quota. No automatic approval." + criteria(req))


def confirm(message):
    # Independent of LLM-supplied origin, panel visibility and the HTTP preview.
    # Tk must live on a main thread. Keep its lifecycle separate from the MCP worker pool.
    helper = """
import sys, tkinter as tk
from tkinter import messagebox
root = tk.Tk()
root.withdraw()
try:
    root.attributes('-topmost', True)
    ok = messagebox.askyesno('Monitor · DSH', sys.stdin.buffer.read().decode('utf-8'),
                             default='no', parent=root)
finally:
    root.destroy()
print('yes' if ok else 'no')
"""
    try:
        proc = subprocess.run([sys.executable, '-I', '-c', helper], input=message.encode('utf-8'),
                              capture_output=True, timeout=240, creationflags=dsh_native.FLAGS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("A local interactive confirmation is required. No authorization issued.") from exc
    if proc.returncode or proc.stdout.strip() != b'yes':
        raise ValueError("DSH notification authorization declined.")


def bind(db, owner, did, wid, opts):
    install(db)
    req = opts['watch']
    current = db.execute("SELECT * FROM monitor_watch WHERE id=? AND owner=?", (wid,owner)).fetchone()
    if wid and (not current or type(opts['revision'])!=int or current['revision']!=opts['revision']):
        raise ValueError("Watch changed. Refresh its revision.")
    ids, minutes, duration = validate(req,current)
    job = db.execute("SELECT mode,resume FROM jobs WHERE id=?", (did,)).fetchone()
    if job['mode']!='read-only' or (not wid and job['resume']):
        raise ValueError("The watch session must stay read-only.")
    for task in ids:
        if req['action'] not in ('pause','stop') and (task in (did, current['root'] if current else None) or not db.execute(
                "SELECT 1 FROM jobs WHERE id=? AND conversation=?",(task,owner)).fetchone()):
            raise ValueError("Watch targets must belong to this conversation.")
    if current and req['action']=='update' and routing.now_ms()+minutes*60000+1000 >= current['expires']:
        raise ValueError("The interval exceeds the remaining authorization.")
    if not current:
        if opts['revision'] is not None or db.execute("""SELECT 1 FROM monitor_watch WHERE owner=?
                    AND state NOT IN ('failed','expired','stopped')""",(owner,)).fetchone():
            raise ValueError("Only one active watch per chat. Edit the current plan.")
        wid = secrets.token_hex(16)
        db.execute("""INSERT INTO monitor_watch(id,owner,root,revision,state,host,targets,minutes,
                 expires,command,current_job) VALUES(?,?,?,1,'pending',?,?,?,?,'create',?)""",
                 (wid,owner,did,choose_host(db,owner),json.dumps(ids),minutes,routing.now_ms()+duration*60000,did))
    else:
        if job['resume']!=current['session']:
            raise ValueError("The watch session changed.")
        change(db,current,req['action'],did,ids,minutes)
    if 'stale_minutes' in req:
        db.execute("UPDATE monitor_watch SET stale_minutes=? WHERE id=?", (threshold(req), wid))
    _save_scope(db, wid, req, current)
    return wid


def change(db, row, action, did, targets=None, minutes=None):
    if row['state'] in ('failed','expired','stopped') or row['expires']<=routing.now_ms():
        raise ValueError("Watch has ended.")
    if action!='stop' and (row['revision']!=row['applied'] or
            (action=='resume') != (row['state']=='paused')):
        raise ValueError("Refresh the watch state before editing.")
    db.execute("""UPDATE monitor_watch SET command=?,current_job=?,targets=?,minutes=?,revision=revision+1,
                  state='changing',next=NULL WHERE id=?""",
               (action,did,json.dumps(targets) if targets else row['targets'],minutes or row['minutes'],row['id']))
    db.execute("UPDATE monitor_alert SET state='revoked' WHERE watch=? AND state='queued'",(row['id'],))


def control(owner, wid, revision, action):
    if action not in ('pause','resume','stop') or not owner or type(revision) is not int:
        raise ValueError("Invalid watch operation.")

    def current(db):
        if exists(db):
            row = db.execute("SELECT * FROM monitor_watch WHERE id=? AND owner=? AND revision=?",
                             (wid,owner,revision)).fetchone()
            if row:
                return row
        raise ValueError("Watch changed. Refresh first.")

    with routing.connection() as db:
        row = current(db)
    label = {'pause':'暂停','resume':'恢复','stop':'停止'}[action]
    confirm(f"{label}只读巡检？ / {action} DSH watch?\n{owner}\n{row['targets']}\n"
            f"{row['minutes']} min · {time.strftime('%Y-%m-%d %H:%M',time.localtime(row['expires']/1000))}" + criteria({}, row))
    with routing.connection(True) as db:
        row = current(db)
        change(db,row,action,row['current_job'])
        return status(db,wid)


def active(db, wid, generation, session):
    return bool(exists(db) and db.execute("""SELECT 1 FROM monitor_watch WHERE id=? AND session=?
        AND revision=? AND applied=revision AND state='active' AND expires>?""",
        (wid,session,generation,routing.now_ms())).fetchone())


def status(db, wid):
    row = db.execute("""SELECT * FROM monitor_watch WHERE id=?""",(wid,)).fetchone()
    if not row:
        return {'state':'stopped'}
    result = {key: row[key] for key in ('id','root','revision','state','host','targets','minutes','expires',
                                       'triggered','completed','next','touched','failure')}
    result['stale_minutes'] = threshold({}, row)
    result['targets'] = json.loads(row['targets'])
    scope = _scope({}, row)
    # Paths stay local. The UI retains existing files when the field is omitted.
    result['log_count'] = len(scope.pop('logs'))
    result.update(scope)
    if result['state'] not in ('stopped','failed','expired') and result['expires']<=routing.now_ms():
        result.update(state='expired',next=None)
    if result['state'] in ('active','changing','paused') and (row['touched'] or 0)<routing.now_ms()-45000:
        result['state']='offline'
    return result


def panel(owner):
    if not owner:
        return {}
    with routing.connection() as db:
        pref = preferences(db,owner)
        saved = {'preferences':pref,'watch':None,'alerts':[]} if pref['revision'] or pref['global_revision'] else None
        if not dsh_alerts.exists(db):
            return {'dsh_inspection':saved} if saved else {}
        w = db.execute("SELECT id FROM monitor_watch WHERE owner=? ORDER BY rowid DESC LIMIT 1",
                       (owner,)).fetchone() if exists(db) else None
        items = [dict(r) for r in db.execute("""SELECT a.dispatch,a.severity,a.body,a.state,a.created,a.repeats
                 FROM monitor_alert a JOIN jobs j ON j.id=a.dispatch WHERE j.conversation=?
                 ORDER BY a.rowid DESC LIMIT 8""",(owner,))]
        if not w and not items and not saved:
            return {}
        return {'dsh_inspection':dict(preferences=pref,watch=status(db,w[0]) if w else None,alerts=items)}


def await_setup(job, trace):
    with routing.connection() as db:
        p = dsh_alerts.policy(db,job['id'])
    if not p:
        return False
    if p['notify']=='turn':
        job['notify_turn']=True
        return False
    if not p['watch']:
        return False
    deadline = time.monotonic()+45
    while time.monotonic()<deadline:
        if routing.attempt_cancelled(job['id'],job['attempt_id']):
            raise ValueError("Watch cancelled.")
        with routing.connection() as db:
            row=db.execute("SELECT * FROM monitor_watch WHERE id=?", (p['watch'],)).fetchone()
        if not row or row['state']=='failed':
            raise ValueError((row and row['failure']) or "Could not verify the native DSH watch.")
        if row['applied']==row['revision'] and row['session']:
            trace.update(session_id=row['session'],transport_kind='dsh_watch',reason='completed',
                         final_message=f"DSH watch: {row['state']} · revision {row['revision']}")
            return True
        time.sleep(.18)
    raise ValueError("DSH watch acknowledgement timed out. Check the native task before retrying.")


def receive(wid, event):
    """Only called by the authenticated desktop stream or the private SDK pipe."""
    with routing.connection(True) as db:
        w = db.execute("SELECT * FROM monitor_watch WHERE id=?", (wid,)).fetchone()
        if not w or w['revision']!=event.get('revision') or w['state'] in ('stopped','expired','failed'):
            return
        now = routing.now_ms()
        sid, task = event.get('sessionId'), event.get('task')
        if (not isinstance(sid,str) or not re.fullmatch('session-[a-zA-Z0-9_-]{1,128}',sid)
                or not isinstance(task,str) or not re.fullmatch('schedule-[a-zA-Z0-9_-]{1,128}',task)
                or w['session'] not in (None,sid) or w['task'] not in (None,task)):
            raise ValueError("Native schedule binding mismatch.")
        kind = event['type']
        if kind=='watch_ack':
            state = {'stop':'stopped','pause':'paused'}.get(w['command'],'active')
            if state != event.get('state'):
                raise ValueError("Native schedule state mismatch.")
            db.execute("""UPDATE monitor_watch SET session=?,task=?,applied=revision,state=?,touched=?,
                next=?,failure=NULL WHERE id=?""",(sid,task,state,now,event.get('next'),wid))
            return
        if kind=='watch_heartbeat' and w['state']=='paused':
            db.execute('UPDATE monitor_watch SET touched=? WHERE id=?',(now,wid))
            return
        if not active(db,wid,event['revision'],sid):
            return
        db.execute("UPDATE monitor_watch SET touched=? WHERE id=?", (now,wid))
        if kind=='watch_heartbeat':
            db.execute('UPDATE monitor_watch SET next=? WHERE id=?',(event.get('next'),wid))
            return
        mid = routing.identity(event['messageId'])
        if kind=='watch_start':
            # Re-arm a resolved fault only after an observed transition out of a failed state.
            targets = _snapshot(db,w)
            if not targets:
                return
            failures = [t['id'] for t in targets if t['status'] in ('failed','aborted') or t.get('stale')]
            if w['failures'] and set(json.loads(w['failures'])) - set(failures):
                db.execute("UPDATE monitor_watch SET recovery=recovery+1 WHERE id=?", (wid,))
            db.execute("UPDATE monitor_watch SET failures=? WHERE id=?", (json.dumps(failures),wid))
            db.execute("""INSERT OR IGNORE INTO monitor_watch_run(watch,message,generation,started)
                          VALUES (?,?,?,?)""",(wid,mid,w['revision'],now))
            db.execute("UPDATE monitor_watch SET triggered=?,next=? WHERE id=?", (now,event.get('next'),wid))
            return
        run = db.execute("""SELECT 1 FROM monitor_watch_run WHERE watch=? AND message=? AND generation=?
                            AND finished IS NULL""",(wid,mid,w['revision'])).fetchone()
        if not run:
            return
        if kind=='watch_end':
            db.execute("UPDATE monitor_watch_run SET finished=? WHERE watch=? AND message=?", (now,wid,mid))
            if event.get('ok'):
                db.execute("UPDATE monitor_watch SET completed=? WHERE id=?", (now,wid))
            return
        if kind=='watch_alert':
            job=db.execute("SELECT * FROM jobs WHERE id=? AND status='completed'",(w['root'],)).fetchone()
            if job:
                dsh_alerts.enqueue(db,w['root'],job['attempt_id'],sid,[mid,event['callId']],event['data'],
                                   watch=wid,generation=w['revision'])


def fail(wid, reason):
    with routing.connection(True) as db:
        # DSH may notice the deadline before the sidecar's next three-second tick.
        now = routing.now_ms()
        db.execute("""UPDATE monitor_watch SET state=CASE WHEN expires<=? THEN 'expired' ELSE 'failed' END,
          failure=CASE WHEN expires<=? THEN NULL ELSE ? END, next=NULL WHERE id=?
          AND state NOT IN ('stopped','expired','failed')""",(now,now,reason,wid))
        db.execute("UPDATE monitor_alert SET state='revoked' WHERE watch=? AND state='queued'",(wid,))


def location(wid):
    if not re.fullmatch('[a-f0-9]{32}',wid):
        raise ValueError("Invalid watch.")
    return routing.database().parent / 'monitor-watches' / wid


def _sdk_events(body, folder):
    # Each watch has a fresh profile and no desktop credentials or shared schedule store.
    from dispatch_worker import dsh_command
    if not os.environ.get('DEEPSEEK_API_KEY') and not _managed_sdk():
        raise ValueError('Missing DSH credentials in the watch host.')
    allowed = {'PATH','PATHEXT','SYSTEMROOT','COMSPEC','WINDIR','HOME','USERPROFILE','LANG','LC_ALL',
               'LOCALAPPDATA','APPDATA','TMP','TEMP','TMPDIR','PROGRAMFILES','PROGRAMFILES(X86)',
               'DEEPSEEK_API_KEY','DEEPSEEK_BASE_URL','HTTPS_PROXY','HTTP_PROXY','NO_PROXY',
               'NODE_EXTRA_CA_CERTS','SSL_CERT_FILE','SSL_CERT_DIR'}
    env = {k:v for k,v in os.environ.items() if k.upper() in allowed}
    sdk_home = folder / 'sdk'
    sdk_home.mkdir(mode=0o700,exist_ok=False)
    env.update(DSH_HOME=str(sdk_home), MONITOR_WATCH_PARENT=str(os.getpid()))
    args = [*dsh_command(folder,env),'sdk-preset','--patch',str(routing.ROOT/'dsh-watch.yml')]
    if _managed_sdk():
        # Let only DSH's provider resolve credentials. Schedules and sessions stay isolated.
        from codex_paths import dsh_home
        env.pop('DEEPSEEK_BASE_URL', None)
        provider = folder / 'provider.yml'
        original = str(dsh_home())
        if '$' in original or chr(10) in original:
            raise ValueError('Unsupported DSH home.')
        provider.write_text(json.dumps([dict(id='credentials', disabled=False,
                            config=dict(dshHome=original, watch=False))]), encoding='utf-8')
        args += ['--patch', str(provider)]
    with subprocess.Popen(args,cwd=folder,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL,creationflags=dsh_native.FLAGS) as proc:
        try:
            proc.stdin.write(json.dumps(body).encode())
            proc.stdin.close()
            # A partially installed SDK might never activate its startup plugin.
            startup = threading.Timer(38, lambda: proc.kill() if proc.poll() is None else None)
            startup.daemon = True
            startup.start()
            try:
                for line in proc.stdout:
                    event = json.loads(line)
                    if event.get('type')=='watch_ack':
                        startup.cancel()
                    yield event
            finally:
                startup.cancel()
        finally:
            if proc.poll() is None:
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()


def _serve(wid, host, folder, model, effort):
    reason = "DSH watch disconnected. Check the native schedule before restarting."
    try:
        body = dict(action='monitor_watch',watchId=wid,cwd=str(folder),request='monitor-'+wid,
                    sandbox='read-only',permission='read-only',model=model,effort=effort,noSubagents=True)
        if host=='desktop':
            desc = dsh_native.descriptor()
            if not desc or desc.get('monitorSchedule')!=1 or dsh_native.needs_restart(desc):
                raise ValueError("Host changed.")
            stream = dsh_native.desktop_rows(dict(body,host=desc))
        else:
            stream = _sdk_events(body,folder)
        with closing(stream):
            for event in stream:
                kind = event.get('type')
                if kind in ('closed','error'):
                    if kind=='error':
                        # Expose only known diagnostic codes, never a provider error or a path.
                        detail = str(event.get('message','')).removeprefix('Error: ')
                        if detail in ('Cannot isolate DSH preset', 'Unsupported DSH watch', 'Invalid watch scope',
                                      'Invalid dedicated watch','Expired watch','Incomplete watch run',
                                      'Schedule inactive','Schedule ownership changed','Unexpected native schedule timing',
                                      'DSH preset does not expose the scoped alert tool','Schedule revision changed',
                                      'Invalid setup','Native change was not applied','No authorized occurrence') or re.fullmatch(
                                      r'Watch stage: [a-z-]{1,24}', detail):
                            reason = 'DSH: '+detail
                    break
                if isinstance(kind,str) and kind.startswith('watch_'):
                    receive(wid,event)
    except (ValueError,KeyError,TypeError,OSError,RuntimeError,sqlite3.Error,subprocess.SubprocessError):
        pass
    finally:
        (folder/'lease.json').unlink(missing_ok=True)
        fail(wid,reason)


def _snapshot(db, w):
    targets = []
    if w['state']=='paused' or w['command'] in ('pause','stop'):
        # Native control still requires a live lease. Remove data immediately.
        return [dict(id='suspended', status='paused', updated=0)]
    scope = _stored(w)
    for did in json.loads(w['targets']):
        row=db.execute("""SELECT id,status,updated FROM jobs WHERE id=? AND conversation=?""",
                       (did,w['owner'])).fetchone()
        if not row:
            return None
        item = dict(row)
        minutes = threshold({}, w)
        if minutes and row['status']=='running' and row['updated'] and routing.now_ms()-row['updated'] >= minutes*60000:
            item['stale'] = True
        if scope.get('include_progress'):
            item['progress'] = _progress(db,did,w['owner'])
        targets.append(item)
    targets.extend(_tail(entry,i) for i,entry in enumerate(scope.get('logs',[]),1))
    return targets


def tick():
    """Renew only while the owning sidecar generation is alive."""
    now = routing.now_ms()
    with routing.connection() as db:
        if not exists(db):
            return
        watches = db.execute("""SELECT w.*,j.status AS job_state,j.cancel_requested FROM monitor_watch w
                            LEFT JOIN jobs j ON j.id=w.current_job WHERE w.state NOT IN ('stopped','failed','expired')""").fetchall()
    for w in watches:
        wid=w['id']
        folder=location(wid)
        try:
            if w['expires']<=now or w['job_state'] in (None,'failed','aborted') or w['cancel_requested']:
                with routing.connection(True) as db:
                    db.execute("UPDATE monitor_watch SET state=?,next=NULL WHERE id=?",
                               ('expired' if w['expires']<=now else 'failed',wid))
                (folder/'lease.json').unlink(missing_ok=True)
                continue
            with routing.connection() as db:
                targets = _snapshot(db,w)
                if not db.execute("SELECT 1 FROM monitor_watch WHERE id=? AND revision=? AND state=?",
                                  (wid,w['revision'],w['state'])).fetchone():
                    continue
            if not targets or (w['started'] and now - (w['touched'] or w['started'])>75000):
                fail(wid,"Watch target or DSH host unavailable. Check the native schedule.")
                (folder/'lease.json').unlink(missing_ok=True)
                continue
            if not w['started']:
                folder.mkdir(mode=0o700,parents=True,exist_ok=False)
            if folder.resolve()!=folder.absolute():
                raise ValueError("Unsafe watch directory")
            lease = dict(watch=wid,revision=w['revision'],action=w['command'],expires=w['expires'],
                         until=min(now+30000,w['expires']),minutes=w['minutes'],targets=targets)
            if w['command'] not in ('pause','stop') and _stored(w).get('review'):
                lease['review'] = _stored(w)['review']
            followup_hook.save(folder/'lease.json',lease)
            if not w['started']:
                with routing.connection(True) as db:
                    if not db.execute("UPDATE monitor_watch SET started=? WHERE id=? AND started IS NULL",
                                      (now,wid)).rowcount:
                        continue
                    job = db.execute("SELECT model,effort FROM dsh_launch_settings WHERE id=?", (w['root'],)).fetchone()
                model,effort = tuple(job) if job else (None,None)
                threading.Thread(target=_serve,args=(wid,w['host'],folder,model,effort or 'low'),daemon=True).start()
        except (ValueError,OSError,RuntimeError,sqlite3.Error):
            fail(wid,"DSH watch lease unavailable.")


def preferences(db, owner):
    # Empty owner is the installation default. A pre-2.8.10 chat row is an
    # explicit choice, including normal. Reads never install or migrate tables.
    rows, next_policy = {}, None
    if db is not None:
        tables = {r[0] for r in db.execute("""SELECT name FROM sqlite_master WHERE type='table'
                  AND name IN ('monitor_watch_preferences','monitor_next_receipt')""")}
        if 'monitor_watch_preferences' in tables:
            rows = {r[0]: tuple(r[1:]) for r in db.execute("""SELECT owner,policy,desktop,revision
                    FROM monitor_watch_preferences WHERE owner IN ('',?)""", (owner,))}
        if owner and 'monitor_next_receipt' in tables:
            row = db.execute("SELECT policy FROM monitor_next_receipt WHERE owner=?", (owner,)).fetchone()
            next_policy = row[0] if row else None
    default, _, global_revision = rows.get('', ('normal', 0, 0))
    choice, desktop, revision = rows.get(owner, ('inherit', 0, 0))
    return dict(policy=default if choice=='inherit' else choice, choice=choice,
                desktop=bool(desktop), revision=revision, next_policy=next_policy,
                global_policy=default, global_revision=global_revision)


def _store(db, owner, choice, desktop, revision):
    db.execute("""CREATE TABLE IF NOT EXISTS monitor_watch_preferences(
         owner TEXT PRIMARY KEY, policy TEXT NOT NULL, desktop INTEGER NOT NULL, revision INTEGER NOT NULL)""")
    db.execute("INSERT OR REPLACE INTO monitor_watch_preferences VALUES(?,?,?,?)",
               (owner, choice, desktop, revision+1))


def set_global_receipt(db, value, revision):
    if value not in ('normal','silent') or type(revision) is not int or preferences(db,'')['global_revision'] != revision:
        raise ValueError('Refresh receipt settings.')
    _store(db, '', value, False, revision)


def consume_next(db, owner):
    # Called in the launch transaction. Invalidate a draft opened before launch.
    db.execute("DELETE FROM monitor_next_receipt WHERE owner=?", (owner,))
    db.execute("UPDATE monitor_watch_preferences SET revision=revision+1 WHERE owner=?", (owner,))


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
        live = live and json.loads((routing.database().parent/'.monitor-listener.json').read_bytes()).get('dsh_alerts')==1
    except (OSError,ValueError):
        live = False
    desktop = dsh_native.descriptor()
    ready = bool(desktop and desktop.get('monitorSchedule')==1 and not dsh_native.needs_restart(desktop))
    flag = os.environ.get('ANTIGRAVITY_MONITOR_WATCH_DESKTOP')
    try:
        host = choose_host(db,owner)
    except ValueError:
        host = ''
    return dict(**prefs,events=live,ready=ready,host=host,locked=flag is not None,
                selected=dsh_selected(db,owner))


def save_preferences(owner, version, changes):
    import event_followup
    if not owner or set(changes) not in ({'policy'}, {'next_policy'}, {'desktop'}):
        raise ValueError("Invalid preference.")
    with routing.connection() as db:
        info = panel_capabilities(db,owner)
    if info['revision']!=version:
        raise ValueError('Refresh settings.')
    if 'desktop' not in changes:
        single = 'next_policy' in changes
        value = changes['next_policy' if single else 'policy']
        if value not in ('normal','silent','inherit') or (value=='silent' and not info['events']):
            raise ValueError('App events unavailable.')
        label = {'normal':'正常通知 / Normal receipts', 'silent':'静默完成 / Silent success',
                 'inherit':'跟随默认 / Inherit'}[value]
        label += ('\n仅当前对话下一笔新 DSH 派单 / Next new DSH task in this chat only.' if single else
                  '\n当前对话的新 DSH 派单 / New DSH tasks in this chat.')
    else:
        enabled=changes['desktop']
        if type(enabled) is not bool or info['locked'] or (enabled and not (info['ready'] and info['events'])):
            raise ValueError("Desktop host unavailable or managed by environment.")
        label = ('允许创建桌面只读巡检 / Enable read-only desktop watches' if enabled else
                 '关闭桌面只读巡检入口 / Disable desktop watches')
        label += '\n仅当前对话。每个计划仍需确认。 / This chat only. Each plan requires confirmation.'
    confirm(f"DSH 回执与巡检 / DSH settings\n{owner}\n{label}")
    with routing.connection(True) as db:
        if not event_followup.host_state(owner)[0] or preferences(db,owner)['revision']!=version:
            raise ValueError('Refresh settings.')
        if changes.get('desktop') is False and exists(db) and db.execute(
                "SELECT 1 FROM monitor_watch WHERE owner=? AND state NOT IN ('expired','stopped','failed')",(owner,)).fetchone():
            raise ValueError("Stop the active watch first.")
        _store(db, owner, changes.get('policy',info['choice']), changes.get('desktop',info['desktop']), version)
        if 'next_policy' in changes:
            db.execute("""CREATE TABLE IF NOT EXISTS monitor_next_receipt(
                        owner TEXT PRIMARY KEY, policy TEXT NOT NULL CHECK(policy IN ('normal','silent')))""")
            if value=='inherit':
                db.execute("DELETE FROM monitor_next_receipt WHERE owner=?", (owner,))
            else:
                db.execute("INSERT OR REPLACE INTO monitor_next_receipt VALUES(?,?)", (owner,value))
        return preferences(db,owner)


def panel_action(owner, wid, revision, action, data):
    import event_followup
    routing.identity(owner)
    if type(revision) is not int or not isinstance(data,dict) or not event_followup.host_state(owner)[0]:
        raise ValueError("Open the original App conversation.")
    if action=='override':
        # Issue a one-use receipt choice for this exact panel continuation. Never grant execution.
        if set(data)!={'dispatch_id','parent_dispatch_id','expected_parent_revision','reply','receipt_policy'}:
            raise ValueError('Invalid reply settings.')
        parent=routing.identity(data['parent_dispatch_id'])
        routing.identity(data['dispatch_id'])
        policy=data['receipt_policy']
        if policy not in ('normal','silent') or not data['expected_parent_revision'] or not isinstance(data['reply'],str):
            raise ValueError('Invalid receipt policy.')
        with routing.connection() as db:
            if not db or not event_followup.available(db,owner) or not db.execute(
                    "SELECT 1 FROM jobs WHERE conversation=? AND id=? AND executor='dsh'",(owner,parent)).fetchone():
                raise ValueError('DSH task unavailable.')
        confirm(f"本次 DSH 续派回执 / DSH reply receipt\n{owner}\n{parent}\n{policy}")
        dsh_alerts.issue(owner,data,dsh_alerts.options(policy))
        return {'confirmed':True}
    if action=='inspect':
        with routing.connection() as db:
            info=panel_capabilities(db,owner)
            # Return only short task labels for the current local picker. Never publish them to DSH.
            term=data.get('search','')
            offset=data.get('offset',0)
            if not isinstance(term,str) or len(term)>120 or type(offset) is not int or offset<0:
                raise ValueError('Invalid task filter.')
            rows=[] if db is None else db.execute("""SELECT id,executor,status,substr(prompt,1,96) AS label
                 FROM jobs WHERE conversation=? AND status!='pending'
                 AND (instr(lower(id),lower(?)) OR instr(lower(substr(prompt,1,96)),lower(?)))
                 ORDER BY created DESC,id LIMIT 51 OFFSET ?""",(owner,term,term,offset)).fetchall()
            return dict(info,items=[dict(r) for r in rows[:50]],more=len(rows)>50)
    if action=='settings':
        return save_preferences(owner,revision,data)
    if action in ('pause','resume','stop'):
        return control(owner,wid,revision,action)
    if action not in ('create','update'):
        raise ValueError('Invalid operation.')
    req=dict(data,action=action)
    token=req.pop('request_id','')
    if not re.fullmatch('[a-f0-9]{32}',str(token)):
        raise ValueError("Invalid request id.")
    did='watch-'+token
    with routing.connection() as db:
        if not db or not event_followup.available(db,owner) or event_followup.requested_mode()=='timer':
            raise ValueError("Start the App sidecar.")
        if action=='create':
            if wid or revision or not dsh_selected(db,owner):
                raise ValueError("Choose DSH in this conversation first.")
            ids,_,_=validate(req)
            check_targets(db,owner,ids,did)
            prior=dsh_alerts.policy(db,did)
            spec=dsh_alerts.options('silent','watch',req)
            if prior:
                if prior['request']!=dsh_alerts.digest(spec) or not db.execute(
                        'SELECT 1 FROM jobs WHERE id=? AND conversation=?',(did,owner)).fetchone():
                    raise ValueError("Request mismatch.")
                return status(db,prior['watch'])
            approved_host=choose_host(db,owner)
            message=review(db,owner,dict(mode='read-only'),spec)
            cwd=db.execute('SELECT cwd FROM jobs WHERE id=? AND conversation=?',(ids[0],owner)).fetchone()[0] if ids else str(Path.home())
        else:
            row=db.execute("SELECT * FROM monitor_watch WHERE owner=? AND id=? AND revision=?",(owner,wid,revision)).fetchone()
            if not row or row['state']!='active':
                raise ValueError("Refresh the watch.")
            ids,minutes,_=validate(req,row)
            check_targets(db,owner,ids,row['root'])
            if routing.now_ms()+minutes*60000+1000 >= row['expires']:
                raise ValueError("The interval exceeds the remaining authorization.")
            message=review(db,owner,dict(parent_dispatch_id=row['root']),dsh_alerts.options(None,'watch',req,revision))
    confirm(message)
    if not event_followup.host_state(owner)[0]:
        raise ValueError('Chat unavailable.')
    if action=='update':
        with routing.connection(True) as db:
            row=db.execute("SELECT * FROM monitor_watch WHERE owner=? AND id=? AND revision=?",(owner,wid,revision)).fetchone()
            if not row or row['state']!='active' or routing.now_ms()+minutes*60000+1000 >= row['expires']:
                raise ValueError("Refresh the watch.")
            check_targets(db,owner,ids,row['root'])
            change(db,row,'update',row['current_job'],ids,minutes)
            db.execute("UPDATE monitor_watch SET stale_minutes=? WHERE id=?",(threshold(req,row),wid))
            _save_scope(db, wid, req, row)
            return status(db,wid)
    with routing.connection() as db:
        if not dsh_selected(db,owner) or choose_host(db,owner)!=approved_host:
            raise ValueError("DSH selection changed. Check the current host.")
    # Fixed read-only setup. No prompt, workspace, executor or session supplied by the panel.
    result=routing.prepare(owner,did,'DSH · 只读巡检 / Read-only watch',cwd if cwd and Path(cwd).is_dir() else '',
                           'read-only',dsh_mode='normal',followup_mode='event',alerts=spec)
    return result['watch']


def check_targets(db, owner, ids, root):
    for task in ids:
        if task==root or not db.execute("SELECT 1 FROM jobs WHERE id=? AND conversation=? AND status!='pending'",
                                       (task,owner)).fetchone():
            raise ValueError('Choose tasks from this conversation.')
