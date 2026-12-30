"""One-way conversion of pre-2.8.11 notifications and dedicated checks.

The installer requests a stop through the *old* revision protocol. Never run a
second scheduler to perform the conversion. Unacknowledged stops block cutover.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def prepare(home, timeout=24):
    """Prepare the old primary database before taking the installer's writer gate."""
    file = home/'antigravity-monitor.sqlite'
    if not file.exists() or not file.stat().st_size:
        return
    with closing(sqlite3.connect(file,timeout=4)) as db:
        db.row_factory=sqlite3.Row
        names=_tables(db)
        if not names.intersection({'monitor_watch','monitor_alert','monitor_watch_preferences'}):
            return
        now=time.time_ns()//1_000_000
        with db:
            db.execute('BEGIN IMMEDIATE')
            if 'monitor_watch_preferences' in names and 'monitor_receipt_preferences' not in names:
                db.execute("""CREATE TABLE monitor_receipt_preferences(
                    owner TEXT PRIMARY KEY,policy TEXT NOT NULL,revision INTEGER NOT NULL)""")
                db.execute('INSERT INTO monitor_receipt_preferences SELECT owner,policy,revision FROM monitor_watch_preferences')
            db.execute("""CREATE TABLE IF NOT EXISTS monitor_conversions(
                id TEXT PRIMARY KEY,owner TEXT,revision INTEGER,state TEXT,source TEXT,
                sid TEXT UNIQUE,task TEXT,issue TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS monitor_notice_imports(
                source TEXT PRIMARY KEY, owner TEXT, entry TEXT, applied INTEGER DEFAULT 0)""")
            if 'monitor_alert' in names:
                for row in db.execute("""SELECT a.*, j.conversation AS owner,j.native_session_id AS bound,
                      j.attempt_id AS current_attempt FROM monitor_alert a JOIN jobs j ON a.dispatch=j.id
                      WHERE a.state IN ('queued','sending')""").fetchall():
                    data=dict(row)
                    allowed=row['session']==row['bound'] and row['attempt']==row['current_attempt']
                    if row['watch']:
                        allowed=allowed and 'monitor_watch' in names and db.execute(
                            """SELECT 1 FROM monitor_watch WHERE id=? AND owner=? AND revision=?
                               AND state='active' AND expires>?""",(row['watch'],row['owner'],row['generation'],now)).fetchone()
                    if row['state']=='sending':
                        data['state']='uncertain'
                    elif not allowed:
                        data['state']='revoked'
                        data['body']=''
                    db.execute('INSERT OR IGNORE INTO monitor_notice_imports(source,owner,entry) VALUES(?,?,?)',
                               (row['source'],row['owner'],json.dumps(data)))
                    db.execute("UPDATE monitor_alert SET state='migrated' WHERE id=?",(row['id'],))
            if 'monitor_watch' in names:
                for row in db.execute("SELECT * FROM monitor_watch").fetchall():
                    wid=row['id']
                    if db.execute('SELECT 1 FROM monitor_conversions WHERE id=?',(wid,)).fetchone():
                        continue
                    state='archived'
                    if row['state'] not in ('stopped','failed','expired') and row['expires']>now:
                        if row['state']=='paused' and not row['started'] and not row['session'] and not row['task']:
                            state='draft'
                        else:
                            if (not row['session'] or not row['task'] or not row['started'] or
                                    not re.fullmatch('[0-9a-f]{32}',wid) or row['applied']!=row['revision']):
                                raise ValueError('Verify the original DSH scheduler before converting this legacy check.')
                            state='stopping'
                            db.execute("""UPDATE monitor_watch SET command='stop',state='changing',
                                revision=revision+1,next=NULL WHERE id=? AND revision=?""",(wid,row['revision']))
                    db.execute("INSERT INTO monitor_conversions(id,owner,revision,state,source,sid) VALUES(?,?,?,?,?,?)",
                               (wid,row['owner'],row['revision'],state,json.dumps(dict(row)),'session-'+str(uuid.uuid4())))
        deadline=time.monotonic()+timeout
        while True:
            waiting=db.execute("SELECT id,revision FROM monitor_conversions WHERE state='stopping'").fetchall()
            if not waiting:
                break
            for wid,rev in waiting:
                ack=db.execute("""SELECT 1 FROM monitor_watch WHERE id=? AND command='stop' AND state='stopped'
                     AND revision=? AND applied=revision""",(wid,rev+1)).fetchone()
                # Old _serve unlinks its lease only after the host stream has closed.
                folder=home/'monitor-watches'/wid
                if ack and folder.resolve()==folder and not (folder/'lease.json').exists():
                    with db:
                        db.execute("UPDATE monitor_conversions SET state='draft' WHERE id=? AND state='stopping'",(wid,))
            if time.monotonic()>=deadline:
                raise ValueError('Waiting for the original DSH host to acknowledge stopping. Reconnect it before upgrading.')
            time.sleep(.15)


# SHA-256 of v2.8.10's four fixed alert prompts with the batch ID replaced
# by "#id#". Verify the original host journal without retaining legacy instructions.
_PROMPTS = {
    'c4c123da831ed32f7691f72da4cc2e162232aec2cd3b9e0e3c2c45a0e0524505',
    '2c317ae4c72ec267bc40f152cb58c690a8756262ad6573a65de9dd4afc861737',
    '87eaa0978ec13f3c473ace5ccf910154f22605e4b5dc3cf75ddd09e4ab35bb49',
    '8a55a669748c160ba323889f1cc23a6ebf89806c9219b21eae323db9ae239671',
}


def confirmations(owner,events_dir):
    import dsh_automation as auto
    import routing
    with auto.ledger() as db:
        rows=db.execute("""SELECT id,coalesce(batch,id) FROM notices WHERE owner=?
                         AND state='uncertain' AND problem='legacy_confirmation'""",(owner,)).fetchall()
    if not rows:
        return
    accepted=set()
    for path in events_dir.glob('*.json'):
        try:
            entry=json.loads(path.read_bytes())
            msg=entry['payload']['sendMessage']
            if entry.get('error') or msg['recipientId']!=owner:
                continue
            text=msg['content']
            match=re.match(r'Monitor DSH (?:session notice|alert) ([a-f0-9]{32})\.',text)
            if match and hashlib.sha256(text.replace(match[1],'#id#').encode()).hexdigest() in _PROMPTS:
                accepted.add(match[1])
        except (ValueError,TypeError,OSError,KeyError):
            continue
    with auto.ledger(True) as db:
        for nid,batch in rows:
            db.execute("""UPDATE notices SET state=?,delivered=?,problem=NULL
                       WHERE id=? AND owner=? AND state='uncertain' AND problem='legacy_confirmation'""",
                       ('delivered' if batch in accepted else 'uncertain',
                        routing.now_ms() if batch in accepted else None,nid,owner))


def _transfer():
    import dsh_automation as auto
    import routing
    with routing.connection() as db:
        if not db or 'monitor_notice_imports' not in _tables(db):
            return
        entries=db.execute("SELECT source,owner,entry FROM monitor_notice_imports WHERE applied=0 LIMIT 100").fetchall()
    if not entries:
        return
    with auto.ledger(True) as db:
        for source,owner,raw in entries:
            row=json.loads(raw)
            stamp=auto.policy(db,owner,row['session'])['stamp']
            db.execute("""INSERT INTO notices(id,sid,owner,stamp,source,body,fault,state,created,repeats,
                        attempted,delivered,permit,length,outcome) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'queued')
                        ON CONFLICT(source) DO NOTHING""",
                       (row['id'],row['session'],owner,stamp,source,row['body'],row['fault'],row['state'],
                        row['created'],row['repeats'],row['attempted'],row['delivered'],'legacy/'+source,len(row['body'])))
            if row['state']=='uncertain':
                db.execute("""UPDATE notices SET problem='legacy_confirmation' WHERE source=?
                              AND state='uncertain' AND problem IS NULL""",(source,))
            saved=db.execute("SELECT id,owner FROM notices WHERE source=?",(source,)).fetchone()
            if not saved or tuple(saved)!=(row['id'],owner):
                raise ValueError('Conflicting alert source.')
    with routing.connection(True) as db:
        db.executemany("UPDATE monitor_notice_imports SET applied=1,entry=NULL WHERE source=?",[(x[0],) for x in entries])


def panel(owner):
    import routing
    result=[]
    with routing.connection() as db:
        if not db or 'monitor_conversions' not in _tables(db):
            return result
        for row in db.execute('SELECT * FROM monitor_conversions WHERE owner=?',(owner,)):
            src=json.loads(row['source'])
            state=row['state'] if src['expires']>routing.now_ms() else 'archived'
            result.append(dict(id=row['id'],revision=row['revision'],state=state,host=src['host'],
                minutes=src['minutes'],expires=src['expires'],targets=json.loads(src['targets']),
                review=json.loads(src.get('scope') or '{}').get('review',''),
                logs=[entry['path'] for entry in json.loads(src.get('scope') or '{}').get('logs',[])],
                issue=row['issue'],sid=row['sid'],task=row['task']))
    return result


def _folder(sid):
    import dsh_automation as auto
    if not re.fullmatch('session-[0-9a-f-]{36}',sid):
        raise ValueError('Invalid conversion session')
    path=auto.root()/'converted'/sid
    if path.is_symlink() or path.resolve()!=path:
        raise ValueError('Unsafe conversion directory')
    return path


def _export(row, first=False):
    import followup_hook
    import routing
    src=json.loads(row['source'])
    scope=json.loads(src.get('scope') or '{}')
    with routing.connection() as db:
        targets=[]
        for did in json.loads(src['targets']):
            job=db.execute('SELECT id,status,updated FROM jobs WHERE id=? AND conversation=?',(did,row['owner'])).fetchone()
            if not job:
                raise ValueError('A check target is missing from this chat.')
            info=dict(job)
            stale=src.get('stale_minutes',0)
            if stale and job['status']=='running' and routing.now_ms()-job['updated']>=stale*60000:
                info['stale']=True
            if scope.get('include_progress'):
                info['progress']=_progress(db,did,row['owner'])
            targets.append(info)
    for n,entry in enumerate(scope.get('logs',[]),1):
        item=_tail(entry,n)
        if first and item['status']!='observed':
            raise ValueError('Verify the original log path and identity.')
        targets.append(item)
    if not targets:
        raise ValueError('No readable targets.')
    directory=_folder(row['sid'])
    directory.mkdir(parents=True,mode=0o700,exist_ok=True)
    followup_hook.save(directory/'status.json',dict(untrusted=True,updated=routing.now_ms(),
        targets=targets,review=scope.get('review',''),expires=src['expires']))
    return directory


def _recover(row):
    """Link a committed creation after a lost RPC result. Never mint a new task."""
    import dsh_automation as auto
    import routing
    sid=row['sid']
    key=hashlib.sha256(('converted/'+sid).encode()).hexdigest()
    with auto.ledger(True) as db:
        result=db.execute("""SELECT c.task FROM creations c JOIN sessions s ON c.sid=s.sid
            JOIN plans p ON p.id=c.task AND p.sid=s.sid JOIN converted_checks x ON x.sid=s.sid
            WHERE c.key=? AND s.sid=? AND s.owner=? AND s.owner=x.owner AND s.ceiling='read-only'
            AND (x.task IS NULL OR x.task=p.id)""",(key,sid,row['owner'])).fetchone()
        if not result:
            return
        db.execute("UPDATE converted_checks SET task=? WHERE sid=? AND task IS NULL",(result[0],sid))
    with routing.connection(True) as db:
        db.execute("""UPDATE monitor_conversions SET task=?,state='linked',revision=revision+1
                     WHERE id=? AND sid=? AND state='registered'""",(result[0],row['id'],sid))


def tick():
    """Export live task status for the converted *ordinary* read-only sessions."""
    import dsh_automation as auto
    import routing
    with auto.ledger() as db:
        if db and db.execute("SELECT 1 FROM metadata WHERE key='rollback'").fetchone():
            return
    _transfer()
    with routing.connection() as db:
        if not db or 'monitor_conversions' not in _tables(db):
            return
        rows=db.execute("SELECT * FROM monitor_conversions WHERE state IN ('registered','linked')").fetchall()
    for row in rows:
        if row['state']=='registered':
            _recover(row)
            continue
        with auto.ledger() as db:
            retired = not db or db.execute("SELECT 1 FROM metadata WHERE key=?",('retired/'+row['owner'],)).fetchone()
            plan = db and db.execute('SELECT status FROM plans WHERE id=? AND sid=?',(row['task'],row['sid'])).fetchone()
        if retired or not plan or plan[0] in ('ended','deleted') or json.loads(row['source'])['expires']<=routing.now_ms():
            (_folder(row['sid'])/'status.json').unlink(missing_ok=True)
            with routing.connection(True) as db:
                db.execute("UPDATE monitor_conversions SET state='archived' WHERE id=?",(row['id'],))
            continue
        try:
            if plan[0]!='active':
                (_folder(row['sid'])/'status.json').unlink(missing_ok=True)
                continue
            _export(row)
        except (OSError,ValueError):
            (_folder(row['sid'])/'status.json').unlink(missing_ok=True)


def edit_draft(owner,data):
    """Only reduce the original scope. Preserve the original source for review."""
    import dsh_alerts
    import dsh_receipts
    import routing
    with routing.connection() as db:
        row=db and 'monitor_conversions' in _tables(db) and db.execute("""SELECT * FROM monitor_conversions
               WHERE owner=? AND id=? AND revision=? AND state='draft'""",
               (owner,data.get('id'),data.get('revision'))).fetchone()
    if not row:
        raise ValueError('Refresh legacy schedules.')
    src=json.loads(row['source'])
    scope=json.loads(src.get('scope') or '{}')
    minutes=data.get('minutes')
    review=data.get('review','')
    if (type(minutes) is not int or not max(5,src['minutes'])<=minutes<=1440
            or src['expires']<=routing.now_ms() or not isinstance(review,str) or len(review)>400):
        raise ValueError('Keep the original interval or make it longer. Limit the review to 400 characters.')
    review=dsh_alerts.clean(review) if review.strip() else ''
    targets=json.loads(src['targets'])
    logs=scope.get('logs',[])
    keep=data.get('keep')
    if (not isinstance(keep,list) or not keep or
            any(type(x) is not int or not 0<=x<len(targets)+len(logs) for x in keep)):
        raise ValueError('Select at least one original target.')
    selected=[t for idx,t in enumerate(targets) if idx in keep]
    scope['logs']=[t for idx,t in enumerate(logs,len(targets)) if idx in keep]
    scope['review']=review
    src.update(minutes=minutes,targets=json.dumps(selected),scope=json.dumps(scope))
    dsh_receipts.confirm(f"保存暂停的草稿 / Save paused draft\n{owner}\n{minutes} min\n{review}\n"
                         f"{selected}\n{[x['path'] for x in scope['logs']]}")
    with routing.connection(True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS monitor_conversion_edits(
            id TEXT,revision INTEGER,source TEXT,PRIMARY KEY(id,revision))""")
        if not db.execute("""UPDATE monitor_conversions SET source=?,revision=revision+1
                   WHERE id=? AND revision=? AND owner=? AND state='draft'""",
                   (json.dumps(src),row['id'],row['revision'],owner)).rowcount:
            raise ValueError('Refresh legacy schedules.')
        db.execute('INSERT INTO monitor_conversion_edits VALUES(?,?,?)',(row['id'],row['revision'],row['source']))


def convert(owner,data):
    import dsh_automation as auto
    import dsh_native
    import dsh_receipts
    import event_followup
    import routing
    with routing.connection() as db:
        row=db and 'monitor_conversions' in _tables(db) and db.execute("""SELECT * FROM monitor_conversions
            WHERE owner=? AND id=? AND revision=? AND state IN ('draft','registered')""",
            (owner,data.get('id'),data.get('revision'))).fetchone()
        if not row or not event_followup.available(db,owner):
            raise ValueError('Refresh legacy checks and verify the Monitor sidecar.')
    source=json.loads(row['source'])
    minutes=source['minutes']
    if type(minutes) is not int or not 5<=minutes<=1440 or source['expires']<=routing.now_ms():
        raise ValueError('This legacy check has expired or its interval is invalid.')
    scope=json.loads(source.get('scope') or '{}')
    paths=[x['path'] for x in scope.get('logs',[])]
    dsh_receipts.confirm(
        f"启用普通只读 DSH 计划 / Enable a read-only DSH schedule\n{owner}\n{source['targets']}\n"
        f"{chr(10).join(paths)}\n{scope.get('review','')}\n{minutes} min · "
        f"{time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(source['expires']/1000))}\n"
        "在独立目录中检查原任务状态及已授权日志摘录，异常时通知此聊天。\n"
        "Use a private folder for scoped status and approved log excerpts. Report exceptions to this chat.")
    cwd=_export(row,first=True)
    sid=row['sid']
    with routing.connection(True) as db:
        if not db.execute("""UPDATE monitor_conversions SET state='registered' WHERE id=? AND revision=? AND owner=?
              AND state IN ('draft','registered')""",(row['id'],row['revision'],owner)).rowcount:
            raise ValueError('Refresh legacy check.')
    when=source.get('next') or (source.get('completed') or routing.now_ms())+minutes*60000
    if when<routing.now_ms()+10000:
        when+=((routing.now_ms()+10000-when)//(minutes*60000)+1)*minutes*60000
    until=source['expires']//1000
    start=(when+999)//1000
    if start>until:
        raise ValueError('No future occurrence within the original authorization.')
    stamp=lambda t:time.strftime('%Y%m%dT%H%M%SZ',time.gmtime(t))
    rule=f'DTSTART:{stamp(start)}\nRRULE:FREQ=MINUTELY;INTERVAL={minutes};UNTIL={stamp(until)}'
    with auto.ledger(True) as db:
        p=auto.policy(db,owner,sid)
        if ('deny' in p['choices'] or db.execute("SELECT 1 FROM metadata WHERE key IN ('rollback',?)",('retired/'+owner,)).fetchone()):
            raise ValueError('Notifications are disabled in this chat.')
        db.execute("""INSERT INTO converted_checks(sid,owner,expires,stamp,rule,folder)
                     VALUES(?,?,?,?,?,?)
                     ON CONFLICT(sid) DO UPDATE SET rule=excluded.rule,stamp=excluded.stamp
                     WHERE converted_checks.task IS NULL AND converted_checks.owner=excluded.owner
                     AND converted_checks.expires=excluded.expires AND converted_checks.folder=excluded.folder
                     AND NOT EXISTS(SELECT 1 FROM creations WHERE sid=excluded.sid AND (task IS NULL OR task<>''))
                     AND NOT EXISTS(SELECT 1 FROM plans WHERE sid=excluded.sid)""",
                   (sid,owner,source['expires'],p['stamp'],rule,str(cwd)))
    host=auto.resident()
    token=uuid.uuid4().hex+uuid.uuid4().hex
    with auto.ledger(True) as db:
        db.execute('INSERT INTO tickets VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (token,'monitor-'+uuid.uuid4().hex,sid,owner,'sdk',routing.now_ms()+120000,'off','inherit','',
             auto.profile(),host['instance']))
    stream=dsh_native.desktop_rows(dict(host=host,action='convertSchedule',sid=sid,owner=owner,token=token),timeout=30)
    result=list(stream)
    if not result or not result[-1].get('ok') or result[0].get('type')!='result' or not result[0].get('data'):
        raise ValueError('Check the original schedule before resuming this conversion.')
    with routing.connection(True) as db:
        db.execute("""UPDATE monitor_conversions SET state='linked',task=?,revision=revision+1
                      WHERE id=? AND state='registered'""",(result[0]['data'],row['id']))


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


def _excerpt(value, size=300):
    import dsh_alerts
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
