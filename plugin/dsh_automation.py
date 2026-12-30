"""Ordinary DSH sessions. Local to one canonical DSH home, independent of job retention."""
from contextlib import closing, contextmanager
import hashlib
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

import dsh_groups
import dsh_native
import dsh_notices
from dsh_notices import deliver, reconcile_delivery
import routing

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(sid TEXT PRIMARY KEY, owner TEXT NOT NULL, host TEXT NOT NULL,
  preset TEXT, cwd TEXT, ceiling TEXT, generation TEXT, updated INTEGER, tools TEXT, issue TEXT, profile TEXT);
CREATE TABLE IF NOT EXISTS tickets(token TEXT PRIMARY KEY, request TEXT, resume TEXT, owner TEXT, host TEXT,
  expires INTEGER, mode TEXT, grant_scope TEXT, version TEXT, profile TEXT, instance TEXT);
CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY, sid TEXT, host TEXT, title TEXT, prompt TEXT,
  rule TEXT, status TEXT, due TEXT, modified TEXT, last TEXT, issue TEXT);
CREATE TABLE IF NOT EXISTS creations(key TEXT PRIMARY KEY, sid TEXT, host TEXT, before_ids TEXT,
  task TEXT, created INTEGER, fingerprint TEXT);
CREATE TABLE IF NOT EXISTS runs(plan TEXT, slot INTEGER, sid TEXT, message TEXT, state TEXT,
  started INTEGER, ended INTEGER, instance TEXT, PRIMARY KEY(plan,slot));
CREATE INDEX IF NOT EXISTS plan_session ON plans(sid,host);
CREATE INDEX IF NOT EXISTS runs_message ON runs(sid,message);
CREATE TABLE IF NOT EXISTS run_inputs(sid TEXT, message TEXT, consumed TEXT, PRIMARY KEY(sid,message));
CREATE TABLE IF NOT EXISTS deliveries(plan TEXT,slot INTEGER,sid TEXT,message TEXT,created INTEGER,
  PRIMARY KEY(plan,message));
CREATE TABLE IF NOT EXISTS scheduler_hosts(host TEXT PRIMARY KEY, instance TEXT, pid INTEGER, heartbeat INTEGER, storage TEXT);
CREATE TABLE IF NOT EXISTS creation_evidence(key TEXT PRIMARY KEY, instance TEXT, storage TEXT, target TEXT,
  phase TEXT, native TEXT, code TEXT, checked INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS plan_targets(id TEXT PRIMARY KEY, kind TEXT, reserved TEXT, original TEXT, revision INTEGER);
CREATE TABLE IF NOT EXISTS replicas(plan TEXT, host TEXT, native TEXT, generation TEXT, state TEXT, modified TEXT,
  PRIMARY KEY(plan,host,generation));
CREATE TABLE IF NOT EXISTS handoffs(sid TEXT PRIMARY KEY, source TEXT, destination TEXT, previous TEXT, instance TEXT,
  phase TEXT, started INTEGER, finished INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS environments(sid TEXT, revision INTEGER, operation TEXT, cwd TEXT, preset TEXT, ceiling TEXT,
  changed INTEGER, PRIMARY KEY(sid,revision));
CREATE TABLE IF NOT EXISTS dispatch_requests(request TEXT PRIMARY KEY, sid TEXT, instance TEXT, state TEXT, updated INTEGER);
CREATE TABLE IF NOT EXISTS plan_edits(key TEXT PRIMARY KEY, sid TEXT, plan TEXT, expected TEXT, state TEXT, updated INTEGER);
CREATE TABLE IF NOT EXISTS converted_checks(sid TEXT PRIMARY KEY,owner TEXT,expires INTEGER,
  stamp TEXT,rule TEXT,folder TEXT,task TEXT);
CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS plan_reports(plan TEXT PRIMARY KEY, sid TEXT, owner TEXT, stamp TEXT,
  enabled INTEGER, revision INTEGER);
CREATE TABLE IF NOT EXISTS notice_runs(id TEXT PRIMARY KEY, plan TEXT, slot INTEGER, message TEXT,
  instance TEXT, revision INTEGER, expires INTEGER);
CREATE TABLE IF NOT EXISTS queued_plan_reports(id TEXT PRIMARY KEY, plan TEXT, revision INTEGER);
CREATE TRIGGER IF NOT EXISTS invalidate_queued_reports AFTER UPDATE OF enabled ON plan_reports
    WHEN NEW.enabled=0 BEGIN DELETE FROM queued_plan_reports WHERE plan=NEW.plan; END;
CREATE TABLE IF NOT EXISTS message_policy(scope TEXT PRIMARY KEY, enabled INTEGER, revision INTEGER);
CREATE TABLE IF NOT EXISTS message_routes(id TEXT PRIMARY KEY, kind TEXT, sender TEXT, target TEXT,
    project TEXT, version TEXT, related TEXT);
CREATE INDEX IF NOT EXISTS routed_target ON message_routes(target);
CREATE TABLE IF NOT EXISTS message_proofs(token TEXT PRIMARY KEY, sender TEXT, server TEXT, request TEXT,
    fingerprint TEXT, issued INTEGER, consumed INTEGER, UNIQUE(sender,server,request));
CREATE TABLE IF NOT EXISTS goal_bindings(sid TEXT PRIMARY KEY, owner TEXT, request TEXT, attempt TEXT, goal TEXT);
CREATE TRIGGER IF NOT EXISTS remove_report AFTER DELETE ON plans
    BEGIN UPDATE plan_reports SET enabled=0,revision=revision+1 WHERE plan=OLD.id AND enabled=1; END;
CREATE TRIGGER IF NOT EXISTS pause_report AFTER UPDATE ON plans WHEN
    NEW.status NOT IN ('active','ended') OR NEW.prompt IS NOT OLD.prompt OR NEW.rule IS NOT OLD.rule
    OR NEW.sid IS NOT OLD.sid
    BEGIN UPDATE plan_reports SET enabled=0,revision=revision+1 WHERE plan=OLD.id AND enabled=1; END;
CREATE TRIGGER IF NOT EXISTS unbind_report AFTER UPDATE OF kind ON plan_targets WHEN NEW.kind!='this_session'
    BEGIN UPDATE plan_reports SET enabled=0,revision=revision+1 WHERE plan=OLD.id AND enabled=1; END;
"""


def root():
    return dsh_groups.home().resolve() / 'antigravity-monitor'


def profile():
    return hashlib.sha256(os.path.normcase(str(routing.database().resolve())).encode()).hexdigest()


class LegacyWriterActive(ValueError):
    """A v1 writer still needs the previous positional schema."""


def _check_cutover(folder):
    # Do not rely on the descriptor freshness window. Probe both legacy
    # endpoints before acquiring SQLite's writer lock, including on re-enable.
    for name in ('bridge.json','sdk-bridge.json'):
        path=folder/name
        if not path.exists() or path.is_symlink() or path.resolve()!=path:
            continue
        try:
            prior=json.loads(path.read_bytes())
            if prior.get('automation')!=1:
                continue
            dsh_native.connect(prior)[0].close()
        except TimeoutError as exc:
            # A busy host may resume using the old positional columns.
            raise LegacyWriterActive('Verify the original Monitor DSH host after a timeout before upgrading notifications.') from exc
        except (ValueError,KeyError,TypeError,AttributeError,OSError):
            continue
        raise LegacyWriterActive('Reload the original Monitor DSH host before upgrading notifications.')
    record=routing.database().parent/'.monitor-listener.json'
    if record.is_file():
        import event_followup
        with routing.connection(timeout=.15) as primary:
            if event_followup.listener_ready(primary):
                status=event_followup.read_listener_record()
                if status.get('dsh_alerts')!=2:
                    raise LegacyWriterActive('Reload the Monitor sidecar before upgrading notifications.')


@contextmanager
def ledger(write=False, *, reserve=False):
    folder = root()
    path = folder / 'automation.sqlite'
    if not write and not path.exists():
        yield None
        return
    if write:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or path.resolve() != path:
        raise ValueError('Unsafe DSH automation storage.')
    if write and not path.exists():
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
    db = sqlite3.connect(path, timeout=.25 if reserve else 4)
    db.row_factory = sqlite3.Row
    try:
        if write:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='metadata'").fetchone() or not db.execute(
                    "SELECT 1 FROM metadata WHERE key='notice_version' AND value='2'").fetchone():
                _check_cutover(folder)
            # scheduler_hosts also signals readiness to the native bridge.
            # Publish it atomically with the new inbox, even after a crash.
            db.execute("BEGIN IMMEDIATE")
            schema = db.execute("PRAGMA schema_version").fetchone()[0]
            installed = (db.execute("SELECT 1 FROM sqlite_master WHERE name='metadata'").fetchone()
                         and db.execute("SELECT 1 FROM metadata WHERE key='dispatch_schema' AND value=?",
                                        (f"1/{schema}",)).fetchone())
            if not installed:
                # executescript would commit first and release the writer lock.
                statement = ""
                for line in SCHEMA.splitlines(keepends=True):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        db.execute(statement)
                        statement = ""
                if statement.strip():
                    raise ValueError("Incomplete DSH automation schema.")
            db.execute("INSERT OR IGNORE INTO metadata VALUES('instance',?)", (profile(),))
            db.execute("INSERT OR IGNORE INTO metadata VALUES('home',?)", (str(folder.parent),))
        elif not db.execute("SELECT 1 FROM sqlite_master WHERE name='metadata'").fetchone():
            yield None
            return
        else:
            # Keep new schedules from binding a checkout during its final removal.
            db.execute('BEGIN IMMEDIATE' if reserve else 'BEGIN')
        meta = dict(db.execute('SELECT * FROM metadata'))
        if meta.get('instance') != profile() or Path(meta.get('home','')) != folder.parent:
            if write:
                raise ValueError('DSH automation belongs to a different profile. Verify its original data directory.')
            yield None
            return
        if write:
            dsh_notices.install(db)
            if not installed:
                schema = db.execute("PRAGMA schema_version").fetchone()[0]
                db.execute("INSERT OR REPLACE INTO metadata VALUES('dispatch_schema',?)", (f"1/{schema}",))
        yield db
        db.commit()
    finally:
        db.close()


def workspace_in_use(db, directory, retiring):
    """DSH plans can survive deletion of their originating dispatch history."""
    if db is None:
        return (root()/'automation.sqlite').exists()
    if db.execute("SELECT 1 FROM metadata WHERE key='rollback'").fetchone():
        return True
    def inside(path):
        return bool(path and Path(path).resolve().is_relative_to(directory))
    for sid, cwd in db.execute("SELECT sid,json_extract(cwd,'$.dir') FROM sessions"):
        if sid not in retiring and inside(cwd):
            return True
    for sid in retiring:
        if (db.execute("SELECT 1 FROM plans WHERE sid=? AND status NOT IN ('deleted','ended')",(sid,)).fetchone()
                or db.execute("SELECT 1 FROM creations WHERE sid=? AND task IS NULL",(sid,)).fetchone()
                or db.execute("SELECT 1 FROM runs WHERE sid=? AND ended IS NULL",(sid,)).fetchone()):
            return True
    return any(inside(row[0]) for row in db.execute("""SELECT json_extract(m.value,'$.create.cwd')
        FROM plans p JOIN metadata m ON m.key='schedule-target/'||p.id
        WHERE p.status NOT IN ('deleted','ended')"""))


def policy(db, owner, sid=''):
    scopes = ['global','chat/'+owner,'session/'+sid]
    rows = {r['scope']:r for r in db.execute('SELECT * FROM settings WHERE scope IN (?,?,?)', scopes)} if db else {}
    selected = [rows[s] for s in scopes if s in rows]
    source = next((r for r in selected if r['choice']=='deny'), None)
    if not source:
        source = next((r for r in reversed(selected) if r['choice']=='allow'), None)
    return dict(allowed=bool(source and source['choice']=='allow'),
                source=source['scope'].split('/')[0] if source else '',
                stamp='.'.join(str(rows[s]['rev']) if s in rows else '0' for s in scopes),
                choices=[rows[s]['choice'] if s in rows else 'inherit' for s in scopes])


def change(db, owner, sid, scope, choice, stamp):
    if db and db.execute("SELECT 1 FROM metadata WHERE key=?", ('retired/'+owner,)).fetchone():
        raise ValueError('Original Monitor conversation removed.')
    p = policy(db, owner, sid)
    if stamp != p['stamp']:
        raise ValueError('Refresh notification settings.')
    if scope not in ('session','chat','global') or choice not in ('inherit','allow','deny'):
        raise ValueError('Unknown DSH policy.')
    if sid and routing.session_routes.binding(db,sid)[0] != owner:
        raise ValueError('Select the original conversation.')
    if scope=='session' and not sid:
        raise ValueError('Select a bound session.')
    key = {'session':'session/'+sid,'chat':'chat/'+owner,'global':'global'}[scope]
    if choice=='allow' and p['choices'][('global','chat','session').index(scope)]=='allow':
        return
    db.execute("""INSERT INTO settings VALUES(?,?,1) ON CONFLICT(scope) DO UPDATE SET
                  choice=excluded.choice,rev=rev+1""",(key,choice))
    if choice=='allow':
        return  # Adding a permission never cancels an earlier delivery.
    constraint, args = {'session':('sid=?',(sid,)), 'chat':('owner=?',(owner,)), 'global':('1',())}[scope]
    db.execute("UPDATE notices SET state='revoked' WHERE state IN ('queued','addressed') AND "+constraint, args)


def request_scope(owner, args):
    """Offer only local, explicit scopes. A denial never changes the existing policy."""
    sid = args.get('resume_session_id') or ''
    parent = args.get('parent_dispatch_id')
    if parent:
        with routing.connection() as db:
            row = db and db.execute("SELECT native_session_id FROM jobs WHERE id=? AND executor='dsh'",
                                    (parent,)).fetchone()
            sid = row[0] if row and row[0] else ''
    with ledger() as db:
        p = policy(db,owner,sid)
        if sid and db and args.get('ownership')=='keep':
            bound, _ = routing.session_routes.binding(db,sid)
            if bound and bound != owner:
                raise ValueError('Only the recipient may grant access. Omit notify_mode to inherit.')
        if 'deny' in p['choices']:
            raise ValueError('Notifications disabled. Review the local panel or continue with notify_mode="off".')
        if p['allowed']:
            return 'inherit', p['stamp']
    label = (f"原聊天 / Chat   {owner}\n会话或派单 / Session or task   {sid or args.get('dispatch_id','')}"
             f"\n项目 / Project   {args.get('cwd') or '原会话 / parent session'}\n\n"
             "持续授权包含定时回合。可在面板的「通知与定时」撤销。\n"
             "Persistent access includes scheduled turns. Revoke in Notifications & schedules.\n"
             "通知不授予审批权。Notification access does not grant approval rights.")
    helper = """
import sys, tkinter as tk
root=tk.Tk()
root.title('Monitor · DSH')
root.attributes('-topmost',True)
tk.Label(root,text=sys.stdin.buffer.read().decode('utf8'),justify='left',wraplength=560).pack(padx=20,pady=14)
v=tk.StringVar(value='session')
for key,label in [('turn','仅本次 / This turn'),('session','此会话 / This session'),('chat','此聊天 / This chat'),('global','所有已绑定聊天 / All bound chats')]:
    tk.Radiobutton(root,text=label,variable=v,value=key).pack(anchor='w',padx=20)
def finish():
    print(v.get())
    root.destroy()
tk.Button(root,text='拒绝 / Deny',command=root.destroy).pack(side='right',padx=15,pady=14)
tk.Button(root,text='允许 / Allow',command=finish).pack(side='right',padx=12)
root.bind('<Escape>',lambda e:root.destroy())
root.mainloop()
"""
    # Match routing.prepare and dsh_options.freeze, including saved defaults.
    # A plain reply to a Goal runs one turn unless it explicitly resumes it.
    if parent:
        goal = (args.get("reply") or "").strip() == "/goal resume"
    elif args.get("dsh_mode") is not None:
        goal = args["dsh_mode"] == "goal"
    elif (args.get("prompt") or "").lstrip().startswith("/goal "):
        goal = True
    else:
        with routing.connection() as db:
            goal = routing.dsh_options.preferences(db, owner)["mode"] == "goal"
    if goal:
        helper = helper.replace('仅本次 / This turn','仅本次 Goal 执行 / This Goal run')
        label += "\n本次 Goal 执行包含全部自动轮次。This Goal run includes all automatic rounds."
    try:
        result = subprocess.run([sys.executable,'-I','-c',helper],input=label.encode(),capture_output=True,
                                timeout=240,creationflags=dsh_native.FLAGS)
        scope = result.stdout.strip().decode('ascii')
        if not result.returncode and scope in ('turn','session','chat','global'):
            return scope, p['stamp']
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    raise ValueError('Authorization declined. Keep the task and resubmit with notify_mode="off".')


_SDK_START_TIMEOUT = 60
_sdk_locks = {}
_sdk_locks_guard = threading.Lock()


def _sdk_descriptor():
    """Read a descriptor atomically published by the SDK or a retained bridge."""
    f = root() / 'sdk-bridge.json'
    for attempt in range(3):
        try:
            if f.is_symlink() or f.resolve() != f:
                return None, False
            stat = f.stat()
            if (os.name != 'nt' and stat.st_mode & 0o077) or stat.st_size > 65536:
                return None, False
            row = json.loads(f.read_bytes())
            if (isinstance(row, dict) and row.get('automation') == 2 and row.get('role') == 'sdk'
                    and row.get('version') == 1 and isinstance(row.get('instance'), str) and row['instance']
                    and type(row.get('port')) is int and 0 < row['port'] <= 65535
                    and re.fullmatch('[0-9a-f]{64}', row.get('key', ''))):
                return row, time.time() - stat.st_mtime > 15
        except FileNotFoundError:
            return None, False
        except (OSError, ValueError, TypeError):
            pass
        if attempt < 2:
            time.sleep(.025)
    return None, False


def sdk_descriptor():
    row, stale = _sdk_descriptor()
    if stale:
        try:
            dsh_native.connect(row, timeout=.3)[0].close()
        except (OSError, ValueError):
            return None
    return row


def _sdk_owner():
    """A live registration guards a temporarily stale or missing descriptor."""
    path = root() / 'automation.sqlite'
    if not path.exists():
        return None
    if path.is_symlink() or path.resolve() != path:
        raise ValueError('Unsafe DSH automation storage.')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.2)) as db:
        if not _has_scheduler(db):
            return None
        row = db.execute("SELECT instance,pid FROM scheduler_hosts WHERE host='sdk'").fetchone()
    if row and type(row[1]) is int and 0 < row[1] <= 2**31-1 and routing.worker_alive(row[1]):
        return row
    return None


def _sdk_probe(deadline):
    host, _ = _sdk_descriptor()
    while True:
        try:
            owner = _sdk_owner()
            break
        except sqlite3.OperationalError as exc:
            # SQLite can be briefly busy while the winning process registers.
            # Lack of a readable row is not permission to launch another SDK.
            if not any(word in str(exc).lower() for word in ('locked', 'busy')):
                raise
            if time.monotonic() >= deadline:
                raise ValueError('DSH SDK timeout checking scheduler registration. No prompt submitted.') from exc
            time.sleep(.05)
    if host:
        try:
            dsh_native.connect(host, timeout=max(.01, min(2, deadline-time.monotonic())))[0].close()
        except ValueError as exc:
            raise ValueError('DSH SDK host identity changed. No prompt submitted.') from exc
        except OSError:
            pass
        else:
            if owner and (host['instance'] != owner[0] or host.get('pid', owner[1]) != owner[1]):
                raise ValueError('DSH SDK scheduler and bridge identities differ. No prompt submitted.')
            return host, owner
    return None, owner


def _start_sdk(folder, start_id):
    from dispatch_worker import dsh_command
    env = {k:v for k,v in os.environ.items() if not k.startswith('AGCM_')}
    env.update(DSH_HOME=str(folder.parent), AGCM_SDK_START=start_id)
    args = [*dsh_command(folder, env), 'sdk-preset', '--patch', str(routing.ROOT/'dsh-resident.yml')]
    if env.get('ANTIGRAVITY_MONITOR_DSH_STORED_AUTH') == '1':
        args += ['--patch', str(routing.ROOT/'dsh-stored-auth.yml')]
    try:
        proc = subprocess.Popen(args, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=os.name != 'nt', creationflags=dsh_native.FLAGS)
    except OSError as exc:
        raise ValueError(f'Could not start DSH SDK (OS error {exc.errno}). No prompt submitted.') from exc
    return proc


def _reap_sdk(proc, keep):
    if not keep and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
        except ProcessLookupError:
            pass
    if proc.poll() is None:
        threading.Thread(target=proc.wait, daemon=True).start()


def _resident_locked(folder, began, deadline, began_ns):
    # The OS lock has no stale-file failure mode. The separate record shares
    # a failed generation with callers already waiting, and survives the
    # launcher's death between spawning a child and bridge registration.
    marker = folder / '.sdk-resident-state.json'
    if marker.is_symlink() or marker.resolve() != marker:
        raise ValueError('Unsafe DSH SDK startup state.')
    try:
        prior = json.loads(marker.read_bytes())
        if not isinstance(prior, dict):
            prior = {}
    except (FileNotFoundError, ValueError):
        prior = {}
    # On Windows before Python 3.13 monotonic() can stay constant for a
    # whole retry. Use the cross-process performance counter for ordering,
    # keeping the old timestamp for workers still running the previous build.
    failed_ns = prior.get('failed_ns')
    if type(failed_ns) is int:
        shared_failure = began_ns < failed_ns <= time.perf_counter_ns()
    else:
        failed = prior.get('failed')
        shared_failure = type(failed) in (int, float) and began < failed <= time.monotonic()
    if shared_failure and isinstance(prior.get('reason'), str):
        raise ValueError(prior['reason'][:180])
    proc = None
    keep = False
    start_id = secrets.token_hex(16)
    pid = prior.get('pid')
    try:
        while time.monotonic() < deadline:
            host, owner = _sdk_probe(deadline)
            if host:
                if proc:
                    # A CLI wrapper and the actual registered process can
                    # have different PIDs. Never signal an unowned PID.
                    keep = (host.get('startId') == start_id or host.get('pid') == proc.pid
                            or not host.get('startId') and not host.get('pid'))
                return host
            if proc is None:
                pending = (type(pid) is int and 0 < pid <= 2**31-1 and routing.worker_alive(pid)
                           and type(prior.get('started')) in (float, int)
                           and 0 <= time.monotonic() - prior['started'] < _SDK_START_TIMEOUT)
                if not owner and not pending:
                    proc = _start_sdk(folder, start_id)
                    dsh_groups.atomic_write(marker, json.dumps(dict(pid=proc.pid, started=time.monotonic(),
                                                                  start=start_id)).encode())
            elif proc.poll() is not None and not owner:
                # An independent launcher may have won the storage lock.
                host, owner = _sdk_probe(deadline)
                if host:
                    return host
                if not owner:
                    raise ValueError(f'DSH SDK exited before startup (exit code {proc.returncode}). No prompt submitted.')
            time.sleep(min(.1, max(0, deadline-time.monotonic())))
        phase = 'cold start' if proc else 'waiting for existing scheduler'
        raise ValueError(f'DSH SDK timeout during {phase}. No prompt submitted.')
    except (OSError, ValueError, sqlite3.Error) as exc:
        if isinstance(exc, ValueError):
            reason = str(exc)
        elif isinstance(exc, sqlite3.Error):
            code = getattr(exc, 'sqlite_errorname', 'SQLite error')
            reason = f'DSH SDK scheduler registration unavailable ({code}). No prompt submitted.'
        else:
            code = getattr(exc, 'winerror', None) or exc.errno
            reason = f'DSH SDK startup I/O failed (OS error {code}). No prompt submitted.'
        failure = dict(failed=time.monotonic(), failed_ns=time.perf_counter_ns(), reason=reason[:180])
        dsh_groups.atomic_write(marker, json.dumps(failure).encode())
        raise
    finally:
        if proc is not None:
            if not keep and proc.poll() is None:
                # A registered scheduler may own live schedules even while
                # its bridge is unavailable. A transient DB failure is not
                # sufficient evidence that the process is safe to terminate.
                try:
                    owner = _sdk_owner()
                    keep = bool(owner and owner[1] == proc.pid)
                except (OSError, sqlite3.Error, ValueError):
                    keep = True
            _reap_sdk(proc, keep)


def resident():
    import dispatch_log
    began_ns = time.perf_counter_ns()
    began = time.monotonic()
    deadline = began + _SDK_START_TIMEOUT
    folder = root()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = folder / '.sdk-resident.lock'
    if folder.resolve() != folder or lock.is_symlink() or lock.resolve() != lock:
        raise ValueError('Unsafe DSH SDK startup lock.')
    host, _ = _sdk_probe(deadline)
    if host:
        return host
    with _sdk_locks_guard:
        mutex = _sdk_locks.setdefault(folder, threading.Lock())
    if not mutex.acquire(timeout=max(0, deadline-time.monotonic())):
        raise ValueError('Timed out waiting for DSH SDK startup. No prompt submitted.')
    try:
        with dispatch_log.locked(lock, timeout=max(0, deadline-time.monotonic())):
            return _resident_locked(folder, began, deadline, began_ns)
    except dispatch_log.LockBusy as exc:
        raise ValueError('Timed out waiting for DSH SDK startup. No prompt submitted.') from exc
    finally:
        mutex.release()


def _notification_mode(db, dispatch):
    import dsh_alerts
    return dsh_alerts.notification_mode(dsh_alerts.policy(db, dispatch))


def goal_route(job,trace):
    """Bind a single Goal attempt at its native creation or resume event."""
    import event_followup
    route=trace.get('session_route')
    sid=job.get('resume') or (route or {}).get('route_session','')
    owner=job.get('conversation')
    if not owner or not job.get('id'):
        return None
    with routing.connection() as db:
        mode=_notification_mode(db,job['id'])
        approved=db.execute("SELECT * FROM monitor_session_requests WHERE dispatch=?",(job['id'],)).fetchone() if mode=='session' else None
        active=bool(db and event_followup.watched(db,job['id']) and event_followup.available(db,owner))
    if mode=='session' and (not approved or not active):
        raise ValueError('Goal notifications require the active Monitor event service.')
    if not active:
        mode='off'
    if not (route and route.get('bound_version')) and (mode=='off' or (not approved and not root().exists())):
        return None
    with ledger(True) as db:
        before,version=routing.session_routes.binding(db,sid)
        if (route and (before,version)!=(route['bound_owner'],route['bound_version'])
                or (before and before!=owner and (route or {}).get('ownership')!='switch')
                or db.execute("SELECT 1 FROM metadata WHERE key IN ('rollback',?)",('retired/'+owner,)).fetchone()):
            raise ValueError('DSH session ownership changed. Refresh before starting the goal.')
        access=policy(db,owner,sid)
        if not approved and not before and (not access['allowed'] or mode=='off'):
            return None
        route = route or dict(bound_owner=before,bound_version=version,recipient=owner,owner_revision=version or 1)
        token=secrets.token_hex(32)
        request=trace.setdefault('dsh_request','monitor-'+secrets.token_hex(16))
        scope=approved['scope'] if approved else 'inherit'
        if scope=='turn' and not db.execute(
                'INSERT OR IGNORE INTO notice_turns VALUES(?,?,?,?,?,NULL)',
                (owner,job['id'],job['attempt_id'],request,token)).rowcount:
            mode,scope='off','inherit'
        db.execute('INSERT INTO tickets VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (token,request,sid,owner,'goal',routing.now_ms()+120000,mode,
                    scope,approved['stamp'] if approved else access['stamp'],profile(),job['attempt_id']))
        db.execute('INSERT INTO metadata VALUES(?,?)',('route-ticket/'+token,json.dumps(route)))
    return dict(token=token,file=str(root()/'automation.sqlite'),request=request,attempt=job['attempt_id'],
                enabled=mode!='off' and (mode=='session' or access['allowed']))


def prepare(job, body, desktop):
    """One-use capability, only over authenticated native RPC. Prefer the verified current owner, then resume through the surviving host."""
    import event_followup
    owner=job.get('conversation')
    if not owner or not job.get('id') or body.get('goal'):
        return desktop
    sid=body['session']
    with routing.connection() as db:
        mode=_notification_mode(db,job['id'])
        explicit=mode=='session'
        known=db and db.execute("SELECT 1 FROM sqlite_master WHERE name='monitor_session_requests'").fetchone()
        approved=db.execute("SELECT * FROM monitor_session_requests WHERE dispatch=?",(job['id'],)).fetchone() if known else None
        active=bool(db and event_followup.watched(db,job['id']))
        route = json.loads(job.get('trace') or '{}').get('session_route')
        if route and (route.get('recipient')!=owner or route.get('route_session')!=sid or
                      route.get('route_executor')!='dsh'):
            raise ValueError('Invalid DSH session route.')
    with ledger() as db:
        prior=db.execute("SELECT * FROM sessions WHERE sid=?",(sid,)).fetchone() if db and sid else None
        blocked=db and db.execute("SELECT 1 FROM metadata WHERE key='rollback'").fetchone()
        bound,version = routing.session_routes.binding(db,sid) if sid else ('',0)
    if blocked and (explicit or prior or bound):
        raise ValueError('Automation is paused for rollback.')
    if blocked:
        return desktop
    if route and (bound,version)!=(route['bound_owner'],route['bound_version']):
        raise ValueError('DSH session ownership changed. Refresh the session.')
    if (prior and not bound) or (bound and bound != owner and (not route or route['ownership']!='switch')):
        raise ValueError('DSH session ownership changed. Refresh the session.')
    if desktop and desktop.get('automation')!=2:
        raise ValueError('Reload the Monitor v2.8.11 desktop bridge before continuing.')
    role='desktop' if desktop else 'sdk'
    if prior:
        preferred=desktop if prior['host']=='desktop' else sdk_descriptor()
        if preferred:
            try:
                dsh_native.connect(preferred)[0].close()
                role=prior['host']
            except (OSError,ValueError):
                if prior['host']=='desktop':
                    role='sdk'
        if desktop and role=='sdk':
            # A desktop that opened an SDK session can retain its native writer
            # after the visible turn ends. Route input there, keeping the plan owner.
            try:
                attached=next((r.get('data') for r in dsh_native.desktop_rows(
                    dict(host=desktop,action='sessionWriter',sid=sid),timeout=5) if r.get('type')=='result'),None)
                if attached and attached.get('instance')==desktop['instance'] and attached.get('attached'):
                    role='desktop'
            except (OSError,ValueError,RuntimeError):
                pass
    # Without a persistent host or an existing binding, a plain SDK
    # continuation is tracked by its accepted job. Do not start an idle
    # scheduler just to resume a CLI session.
    if not (bound or active or explicit or (desktop and desktop.get('automation')==2) or event_followup.host_state(owner)[0]):
        return desktop
    with ledger(True) as db:
        if role=='sdk':
            db.execute("INSERT OR IGNORE INTO metadata VALUES('sdk', '1')")
    host=desktop if role=='desktop' else resident()
    if route and host.get('sessionOwnership')!=1:
        raise ValueError('Reload the Monitor desktop bridge or resident SDK to enable session routing.')
    token=secrets.token_hex(32)
    evidence = _chat_evidence(owner)
    with ledger(True) as db:
        if db.execute("SELECT 1 FROM metadata WHERE key=?", ('retired/'+owner,)).fetchone():
            raise ValueError('Original Monitor conversation removed.')
        if evidence and evidence[0]:
            db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)", ('observed/'+owner,evidence[1]))
        db.execute("DELETE FROM metadata WHERE key IN (SELECT 'route-ticket/'||token FROM tickets WHERE expires<?)",(routing.now_ms(),))
        db.execute('DELETE FROM tickets WHERE expires<?',(routing.now_ms(),))
        if route:
            if routing.session_routes.binding(db,sid)!=(bound,version):
                raise ValueError('Session recipient changed.')
            db.execute('INSERT INTO metadata VALUES(?,?)',('route-ticket/'+token,json.dumps(route)))
        scope = approved['scope'] if approved else 'inherit'
        if scope=='turn':
            attempt = job.get('attempt_id')
            if (not attempt or attempt!=body.get('attempt') or not db.execute(
                    'INSERT OR IGNORE INTO notice_turns VALUES(?,?,?,?,?,NULL)',
                    (owner,job['id'],attempt,body['request'],token)).rowcount):
                # A retry or replacement attempt cannot inherit a one-turn grant.
                mode,scope='off','inherit'
        lifetime = 180000 if sid and host.get('resumeWait') == 120 else 120000
        expires = routing.now_ms() + lifetime
        if sid and host.get('resumeWait') == 120:
            body['ticketExpires'] = expires
        db.execute('INSERT INTO tickets VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (token,body['request'],sid,owner,role,expires,mode,
                    scope,approved['stamp'] if approved else '',profile(),host['instance']))
    body['automationToken']=token
    return host


def owners():
    with ledger() as db:
        if db is None or not db.execute("SELECT 1 FROM metadata WHERE key='notice_version' AND value='2'").fetchone():
            return []
        targets=dsh_notices.routed_owners(db)
        return targets + [r[0] for r in db.execute("""SELECT DISTINCT owner FROM notices
            WHERE state='sending' OR (state='queued' AND retry<=?) OR problem='legacy_confirmation'""",(routing.now_ms(),))]


def panel(owner, *, schedules_only=False):
    import dsh_upgrade
    migrations=dsh_upgrade.panel(owner)
    with ledger() as db:
        result=dict(policy=policy(db,owner),sessions=[],notices=[],migrations=migrations)
        if not schedules_only:
            result["messaging"]=dsh_notices.preferences(db,owner)
        if not db:
            return result
        hosts={'desktop':dsh_native.descriptor(),'sdk':sdk_descriptor()}
        for s in db.execute('SELECT * FROM sessions WHERE owner=? ORDER BY updated DESC',(owner,)):
            sid=s['sid']
            plans=[dict(r) for r in db.execute("""SELECT p.*,
                (SELECT state FROM runs WHERE plan=p.id ORDER BY started DESC LIMIT 1) AS execution
                FROM plans p WHERE sid=? AND status!='deleted' ORDER BY due""",(sid,))]
            handoff=None
            environment=[]
            if _has_scheduler(db):
                transfer=db.execute('SELECT source,destination,phase,started,finished FROM handoffs WHERE sid=?',(sid,)).fetchone()
                handoff=dict(transfer) if transfer else None
                environment=[dict(row) for row in db.execute(
                    'SELECT revision,json_extract(cwd,\'$.dir\') AS directory,preset,ceiling,changed FROM environments '
                    'WHERE sid=? ORDER BY revision DESC LIMIT 8',(sid,))]
                for plan in plans:
                    report = db.execute("SELECT enabled,revision,stamp,owner FROM plan_reports WHERE plan=?", (plan["id"],)).fetchone() if db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='plan_reports'").fetchone() else None
                    plan.update(report=bool(report and report[0] and report[2]==policy(db,owner,sid)['stamp'] and report[3]==owner),
                                report_revision=report[1] if report else 0,
                                converted=bool(db.execute("SELECT 1 FROM converted_checks WHERE task=?",(plan["id"],)).fetchone()))
                    details=db.execute('SELECT kind,reserved,revision FROM plan_targets WHERE id=?',(plan['id'],)).fetchone()
                    plan.update(dict(details) if details else dict(kind='this_session',reserved=sid))
                    plan['history']=[dict(r) for r in db.execute('SELECT host,native,state,modified FROM replicas '
                        'WHERE plan=? ORDER BY rowid DESC LIMIT 12',(plan['id'],))]
            host=hosts[s['host']]
            if host and host.get("scheduleControl")==1 and any(p["execution"]=="running" for p in plans):
                import dsh_context
                snapshot=dsh_context.live(owner,sid)
                control=snapshot.get("scheduleControl") or {}
                tail=(snapshot.get("turns") or [{}])[-1]
                running=[p for p in plans if p.get("kind")=="this_session" and p["execution"]=="running"]
                if (control.get("instance")==host.get("instance") and control.get("key")
                        and not snapshot.get("sync_issue") and tail.get("status")=="running"
                        and dsh_context.schedule_only(tail)):
                    if tail.get("plan_count")==1 and len(running)==1:
                        running[0]["turn_key"]=control["key"]
                    elif len(running)>1 or (tail.get("plan_count") or 0)>1:
                        for plan in running:
                            plan["shared_run"]=True
            pending=[r[0] for r in db.execute('SELECT key FROM creations WHERE sid=? AND task IS NULL',(sid,))]
            result['sessions'].append(dict(sid=sid,host=s['host'],preset=s['preset'],tools=s['tools'],
                issue=s['issue'],online=bool(host and host.get('automation')==2),plans=plans,
                policy=policy(db,owner,sid),pending=pending,handoff=handoff,environment=environment))
        if schedules_only:
            return result
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='goal_bindings'").fetchone():
            for sid, in db.execute("""SELECT g.sid FROM goal_bindings g WHERE g.owner=?
                    AND NOT EXISTS(SELECT 1 FROM sessions WHERE sid=g.sid)""",(owner,)):
                result['sessions'].append(dict(sid=sid,host='goal',online=False,preset='Goal',
                    tools='',plans=[],policy=policy(db,owner,sid)))
        if db.execute("SELECT 1 FROM metadata WHERE key='notice_version' AND value='2'").fetchone():
            result['notices']=[dict(r) for r in db.execute("""SELECT id,sid,created,substr(body,1,160) AS body,
                coalesce(length,length(body)) AS length,state,repeats,delivered,problem
                FROM notices WHERE owner=? ORDER BY created DESC,rowid DESC LIMIT 40""",(owner,))]
            if dsh_notices.routes_enabled(db):
                for item in result['notices']:
                    route=db.execute("SELECT kind,sender,target,project,related FROM message_routes WHERE id=?",(item['id'],)).fetchone()
                    if route:
                        item.update(dict(route))
                        item['state']={'addressed':'queued','routing':'sending'}.get(item['state'],item['state'])
            result['failures']=[dict(r) for r in db.execute("""SELECT sid,code,count,updated,recovered
                FROM notice_failures WHERE owner=? ORDER BY updated DESC LIMIT 40""",(owner,))]
        return result


_web_pending = set()
_web_lock = threading.Lock()


def web_schedules(owner, data):
    """Expose only schedule actions. Never forward an arbitrary inspection command."""
    action = data.get("operation") if isinstance(data, dict) else None
    plan = {"sid", "id", "modified"}
    fields = {
        "inspect": set(), "review": {"sid", "key"},
        "pause": plan, "resume": plan, "delete": plan,
        "update": plan | {"prompt", "rule"}, "pause_and_stop": plan | {"turn_key"},
        "report": plan | {"revision", "enabled", "stamp"},
        "edit_draft": {"id", "revision", "minutes", "review", "keep"},
        "convert": {"id", "revision"},
    }
    if not isinstance(action, str) or action not in fields:
        raise ValueError("Unknown schedule action.")
    expected = fields[action] | {"operation"}
    if action == "update" and "target" in data:
        expected.add("target")
    if set(data) != expected:
        raise ValueError("Invalid schedule parameters.")
    for key, value in data.items():
        if key in ("revision", "minutes"):
            valid = type(value) is int and 0 <= value < 2**63
        elif key == "enabled":
            valid = isinstance(value, bool)
        elif key == "keep":
            valid = isinstance(value, list) and all(type(i) is int for i in value)
        else:
            valid = (isinstance(value, str) and (key == "review" or value.strip())
                     and "\0" not in value and len(value) <= (8000 if key in ("prompt", "rule") else 512))
            if valid:
                value.encode("utf-8")
        if not valid:
            raise ValueError("Invalid schedule parameter: " + key)
    if action == "inspect":
        return control(owner, data, schedules_only=True)
    # A second tab must not open another local confirmation for the same chat.
    with _web_lock:
        if owner in _web_pending:
            raise ValueError("A schedule change is pending. Refresh after confirmation.")
        _web_pending.add(owner)
    try:
        return control(owner, data, schedules_only=True)
    finally:
        with _web_lock:
            _web_pending.discard(owner)


def control(owner,data,*,schedules_only=False):
    import dsh_receipts
    import event_followup
    routing.identity(owner)
    if not event_followup.host_state(owner)[0]:
        raise ValueError('Open the original App conversation.')
    action=data.get('operation')
    if action=='inspect':
        return panel(owner, schedules_only=schedules_only)
    sid=data.get('sid','')
    if action == "pause_and_stop":
        import dsh_context
        with routing.connection() as main:
            head=main and routing.native_session_head(main,"dsh",sid)
        if not head or head["conversation"]!=owner:
            raise ValueError("Refresh the latest owned dispatch.")
        did=head["id"]
        snapshot=dsh_context.schedule_control(owner,did)
        run=snapshot.get("run") or {}
        task=data.get("id")
        plan=next((p for p in snapshot["plans"] if p["id"]==task),None)
        if (not plan or plan.get("status")!="active" or plan["modified"]!=data.get("modified") or not run.get("key")
                or run.get("key")!=data.get("turn_key") or run.get("plans")!=[task]):
            raise ValueError("Refresh the current turn. For shared turns, pause the selected plan only.")
        remaining=sum(p['id']!=task and p.get('status')=='active' for p in snapshot['plans'])
        dsh_receipts.confirm(
            f"暂停计划并中止当前轮次 / Pause schedule and stop current run\n{owner}\n{sid}\n{task}\n"
            f"本轮仅执行此计划。其余 {remaining} 个已启用的同会话计划不受影响。\n"
            "可恢复后续计划，已中止的轮次不会重跑。\n"
            f"Only this schedule is running in this turn. Other active same-session schedules unaffected: {remaining}.\n"
            f"Resuming restores future runs without replaying this turn.\n{plan['title']}")
        result=dsh_context.schedule_control(owner,did,action,ids=[task],revision=snapshot["control_revision"],
                                           operation=secrets.token_hex(16))
        if result.get("state")!="applied":
            raise ValueError("Check the schedule and current turn separately. The stop was not fully confirmed.")
        return panel(owner, schedules_only=schedules_only)
    if action in ('convert','edit_draft'):
        import dsh_upgrade
        if action=='edit_draft':
            dsh_upgrade.edit_draft(owner,data)
        else:
            dsh_upgrade.convert(owner,data)
        return panel(owner, schedules_only=schedules_only)
    if action == 'messaging':
        dsh_notices.configure(owner,data)
        return panel(owner, schedules_only=schedules_only)
    if action == 'report':
        task = data.get('id')
        enabled = data.get('enabled')
        if not isinstance(enabled,bool) or not isinstance(task,str):
            raise ValueError('Invalid schedule notification choice.')
        def report_version(db):
            if not db:
                raise ValueError('Refresh the plan and its notification policy.')
            p = policy(db,owner,sid)
            row = db.execute("""SELECT p.modified,coalesce(r.revision,0) FROM plans p JOIN sessions s USING(sid)
                 LEFT JOIN plan_reports r ON r.plan=p.id LEFT JOIN plan_targets t ON t.id=p.id
                 WHERE p.id=? AND p.sid=? AND s.owner=? AND p.status='active' AND coalesce(t.kind,'this_session')='this_session'
                 AND NOT EXISTS(SELECT 1 FROM converted_checks WHERE task=p.id)
                 AND NOT EXISTS(SELECT 1 FROM metadata WHERE key IN ('rollback',?))""",
                 (task,sid,owner,'retired/'+owner)).fetchone()
            if (not row or row[0]!=data.get('modified') or row[1]!=data.get('revision')
                    or data.get('stamp')!=p['stamp'] or enabled and 'deny' in p['choices']):
                raise ValueError('Refresh the plan and its notification policy.')
            return p, row[1]

        if schedules_only:
            with ledger() as db:
                report_version(db)
        dsh_receipts.confirm(f"{owner}\n{sid}\n{task}\n" + (
            '仅此计划触发时允许报告 / Allow reports only when this schedule fires' if enabled else
            '撤销此计划的报告许可 / Revoke schedule reports'))
        with ledger(True) as db:
            p, revision = report_version(db)
            # A new owner may enable reports without withdrawing the old owner's
            # already queued alerts. Preserve only verified, pre-handover IDs.
            if enabled:
                db.execute("""INSERT OR IGNORE INTO queued_plan_reports
                    SELECT n.id,g.plan,g.revision FROM plan_reports g
                    JOIN notice_runs r ON r.plan=g.plan AND r.revision=g.revision AND r.expires=0
                    JOIN notices n ON n.id=r.id AND n.owner=g.owner AND n.sid=g.sid AND n.stamp=g.stamp
                    JOIN metadata m ON m.key='notice-route/'||n.id AND m.value=n.owner
                    WHERE g.plan=? AND g.sid=? AND g.owner<>? AND g.enabled=1
                    AND n.state IN ('queued','addressed','sending','routing')""", (task,sid,owner))
            db.execute("""INSERT INTO plan_reports VALUES(?,?,?,?,?,?)
                       ON CONFLICT(plan) DO UPDATE SET sid=excluded.sid,owner=excluded.owner,
                       stamp=excluded.stamp,enabled=excluded.enabled,revision=excluded.revision""",
                       (task,sid,owner,p['stamp'],int(enabled),revision+1))
        return panel(owner, schedules_only=schedules_only)
    if action=='notice_page':
        return dsh_notices.page(owner,data.get('id'),data.get('page'))
    if action=='policy':
        scope,choice=data.get('scope'),data.get('choice')
        if scope not in ('session','chat','global') or choice not in ('deny','allow','inherit'):
            raise ValueError('Invalid notification settings.')
        if sid and not re.fullmatch(r'session-[\w-]{1,128}',sid):
            raise ValueError('Invalid session.')
        dsh_receipts.confirm(f"DSH 主动通知 / Notifications · {scope} · {choice}\n{owner}\n{sid}\n"
                          f"包含定时回合 / Includes scheduled turns\n"
                          "撤销不会停止计划 / Revocation leaves schedules running.")
        with ledger(True) as db:
            if db.execute("SELECT 1 FROM metadata WHERE key='rollback'").fetchone():
                raise ValueError('Automation is paused for rollback.')
            change(db,owner,sid,scope,choice,data.get('stamp'))
    elif action=='cancel':
        with ledger(True) as db:
            db.execute("UPDATE notices SET state='cancelled' WHERE id=? AND owner=? AND state IN ('queued','addressed')",(data.get('id'),owner))
    elif action=='review':
        key=data.get('key')
        with ledger() as db:
            row=db and db.execute("""SELECT c.host FROM sessions s JOIN creations c USING(sid)
                WHERE s.owner=? AND s.sid=? AND c.key=? AND c.task IS NULL""",
                (owner,sid,key)).fetchone()
        if not row:
            raise ValueError('Refresh schedule review.')
        host=dsh_native.descriptor() if row['host']=='desktop' else (sdk_descriptor() if schedules_only else resident())
        if not host or host.get('automation')!=2:
            raise ValueError('Reconnect the original scheduler.')
        def review(**extra):
            req=dict(host=host,action='automationReview',sid=sid,owner=owner,key=key,**extra)
            rows=list(dsh_native.desktop_rows(req,timeout=12))
            if len(rows)!=2 or not rows[-1].get('ok') or rows[0].get('type')!='result':
                raise ValueError('Verify the pending creation on the original DSH host. No task was recreated.')
            return rows[0]['data']
        result=review()
        message=(f"关联已有计划，保留原运行状态 / Link existing schedule without changing its state\n"
                 f"{result['task']} · {result['status']}\n{result['title'][:200]}" if result['task'] else
                 "没有新计划。关闭这条未确认记录？ / No new schedule found. Close this attempt?")
        dsh_receipts.confirm(f"{owner}\n{sid}\n{message}")
        review(confirm=True,task=result['task'],modified=result['modified'])
    elif action in ('pause','resume','delete','update'):
        with ledger() as db:
            row=db and db.execute("""SELECT p.* FROM plans p JOIN sessions s USING(sid)
              WHERE p.sid=? AND s.owner=? AND p.id=?""",(sid,owner,data.get('id'))).fetchone()
        if (not row or row['status']=='deleted' or row['modified']!=data.get('modified')
                or schedules_only and (action=='pause' and row['status']!='active'
                                       or action=='resume' and row['status'] not in ('paused','inactive'))):
            raise ValueError('Refresh schedules.')
        args=dict(action='automationEdit', owner=owner, sid=sid, task=row['id'], operation=action, modified=row['modified'])
        if action=='update':
            if data.get('target') is not None:
                if data['target'] not in ('this_session','new_once','new'):
                    raise ValueError('Invalid schedule target.')
                args['target']=data['target']
            for k in ('prompt','rule'):
                v=data.get(k)
                if not isinstance(v,str) or not 0<len(v.strip())<=8000:
                    raise ValueError('Review schedule prompt and timing.')
                if v!=row[k]:
                    args[k]=v
        dsh_receipts.confirm(f"DSH 定时 / Schedule · {action}\n{owner}\n{sid}\n{row['id']}\n"
                          f"{args.get('target','')}\n{args.get('rule',row['rule'])}\n{args.get('prompt',row['prompt'])}")
        host=dsh_native.descriptor() if row['host']=='desktop' else (sdk_descriptor() if schedules_only else resident())
        if not host or host.get('automation')!=2:
            raise ValueError('Original scheduler offline.')
        result=list(dsh_native.desktop_rows(dict(args,host=host),timeout=12))
        if not result or not result[-1].get('ok'):
            raise ValueError('Schedule changed or unavailable. Refresh before retrying.')
    else:
        raise ValueError('Unknown automation action.')
    return panel(owner, schedules_only=schedules_only)


def _chat_evidence(owner):
    """Require a working App index and the same local storage before inferring removal."""
    import run_models
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', owner):
        return None
    try:
        # macOS may spell HOME through /var -> /private/var. Canonicalize
        # that prefix only, keeping the no-links checks below HOME intact.
        home = Path.home()
        brain = home.resolve(strict=True) / run_models.brain_roots()[0].relative_to(home)
        store = brain.parent / 'conversations'
        index = brain.parent / 'conversation_summaries.db'
        identity = []
        for path in (brain,store,index):
            if path.is_symlink() or path.resolve(strict=True) != path.absolute():
                return None
            info = path.stat()
            identity.append((info.st_dev,info.st_ino))
        with closing(sqlite3.connect(index.as_uri()+'?mode=ro',uri=True,timeout=.1)) as source:
            if not source.execute("SELECT 1 FROM conversation_summaries LIMIT 1").fetchone():
                return None
            indexed = bool(source.execute("SELECT 1 FROM conversation_summaries WHERE conversation_id=?",
                                          (owner,)).fetchone())
        def present(path):
            try:
                path.lstat()
                return True
            except FileNotFoundError:
                return False
        chat = store/(owner+'.db')
        folder = brain/owner
        if indexed and folder.is_dir() and chat.is_file() and not (folder.is_symlink() or chat.is_symlink()):
            return True,json.dumps(identity)
        if not indexed and not present(folder) and not any(present(store/(owner+suffix))
                for suffix in ('.db','.db-wal','.db-shm','.pb')):
            return False,json.dumps(identity)
    except (OSError,RuntimeError,ValueError,sqlite3.Error):
        pass
    return None


_missing_chats = {}
_chat_cursor = ''


def reconcile_chats():
    """Revoke only confirmed missing recipients. Never delete or migrate native tasks."""
    global _chat_cursor
    with ledger() as db:
        if not db:
            return
        rows = db.execute("""WITH bound AS (""" + routing.session_routes.bound_sessions(db) + """)
            SELECT DISTINCT s.owner,m.value FROM
            (SELECT owner FROM bound UNION SELECT owner FROM notices WHERE state IN ('queued','sending')) s
            LEFT JOIN metadata m ON m.key='observed/'||s.owner
            WHERE s.owner>? AND NOT EXISTS(SELECT 1 FROM metadata WHERE key='retired/'||s.owner)
            ORDER BY s.owner LIMIT 16""",(_chat_cursor,)).fetchall()
    _chat_cursor = rows[-1][0] if len(rows)==16 else ''
    for owner,observed in rows:
        key = (root(),owner)
        state = _chat_evidence(owner)
        if not state or state[0] or state[1]!=observed:
            _missing_chats.pop(key,None)
            if state and state[0] and state[1]!=observed:
                with ledger(True) as db:
                    db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)",('observed/'+owner,state[1]))
            continue
        now = time.monotonic()
        if now-_missing_chats.setdefault(key,now)<60:
            continue
        with ledger(True) as db:
            if _chat_evidence(owner)!=state or not db.execute(
                    "SELECT 1 FROM metadata WHERE key=? AND value=?",('observed/'+owner,observed)).fetchone():
                _missing_chats.pop(key,None)
                continue
            db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)",('retired/'+owner,str(routing.now_ms())))
            db.execute("DELETE FROM tickets WHERE owner=?",(owner,))
            db.execute("UPDATE notices SET state='revoked' WHERE state='addressed' AND (owner=? OR id IN "+
                       "(SELECT id FROM message_routes WHERE target=?))",(owner,owner))
            db.execute("""INSERT INTO settings VALUES(?,'deny',1)
                ON CONFLICT(scope) DO UPDATE SET choice='deny',rev=rev+1""",('chat/'+owner,))
            db.execute("""WITH bound AS (""" + routing.session_routes.bound_sessions(db) + """)
                UPDATE settings SET choice='inherit',rev=rev+1
                WHERE scope IN (SELECT 'session/'||sid FROM bound WHERE owner=?)""",(owner,))
            db.execute("""UPDATE notices SET body='',state=CASE WHEN state='sending' THEN 'uncertain'
                WHEN state IN ('queued','merged') THEN 'revoked' ELSE state END
                WHERE owner=? AND state IN ('queued','sending','merged')""",(owner,))
        import dsh_context
        dsh_context.forget_owner(owner)
        import dsh_approvals
        dsh_approvals.revoke_profile(owner)
        _missing_chats.pop(key,None)


def _has_scheduler(db):
    return bool(db and db.execute("SELECT 1 FROM sqlite_master WHERE name='scheduler_hosts'").fetchone())


_restart_after=0
def tick():
    global _restart_after
    if time.monotonic() < _restart_after:
        return
    _restart_after=time.monotonic()+15
    import dsh_upgrade
    with ledger() as db:
        if db and db.execute("SELECT 1 FROM metadata WHERE key='rollback'").fetchone():
            return
        # v2.8.11 already has notice_version=2. An idle upgraded scheduler may
        # run indefinitely without another dispatch to open a writer.
        migrate=db and (not db.execute("SELECT 1 FROM metadata WHERE key='notice_version' AND value='2'").fetchone()
                        or db.execute("""SELECT count(*) FROM sqlite_master WHERE type='table'
                            AND name IN ('notice_runs','goal_bindings','plan_reports','message_routes',
                                         'message_proofs','message_policy','queued_plan_reports')""").fetchone()[0] != 7)
    try:
        if migrate:
            with ledger(True):
                pass
        # Importing a legacy turn can itself be the first ledger write.
        dsh_upgrade.tick()
    except LegacyWriterActive:
        return
    if not (root()/'automation.sqlite').is_file():
        return
    dsh_notices.recover_staging()
    dsh_notices.reconcile_routes()
    reconcile_chats()
    with ledger() as db:
        if not db or db.execute("SELECT 1 FROM metadata WHERE key='rollback'").fetchone():
            return
        desktop=dsh_native.descriptor()
        available=desktop and desktop.get('automation')==2
        restart=db.execute("""SELECT 1 FROM plans p LEFT JOIN plan_targets t ON t.id=p.id
            WHERE p.status='active' AND (p.host='sdk' OR (? AND coalesce(t.kind,'this_session')='this_session'))
            LIMIT 1""",(int(not available),)).fetchone() if _has_scheduler(db) else True
    if restart and not sdk_descriptor():
        def recover():
            try:
                resident()
            except (OSError,ValueError,RuntimeError,sqlite3.Error):
                pass
        threading.Thread(target=recover,daemon=True).start()


def pending_controls(db):
    return [row[0] for row in db.execute("""SELECT DISTINCT json_extract(value,'$.sid') FROM metadata
        WHERE key LIKE 'stop-op/%' AND json_extract(value,'$.result.state')='pending'""")]


def rollback_status():
    """A read-only inventory. Do not include task prompts, notification bodies or keys."""
    import dsh_approvals
    approvals = dsh_approvals.approval_status()
    with ledger() as db:
        if db is None:
            return dict(plans=[],pending=0,unconfirmed=0,paused=False,approvals=approvals)
        inventory = {}
        existing={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name,table,fields,where in (
            ('handoffs','handoffs','sid,source,destination,phase,started',"phase='copying'"),
            ('replicas','replicas','plan,host,native,modified',"state='retired'"),
            ('independent','plan_targets','id,kind,original',"kind!='this_session' AND id IN (SELECT id FROM plans WHERE status NOT IN ('deleted','ended'))"),
            ('occurrences','runs','plan,slot,state',"state IN ('uncertain','running')"),
            ('conversions','converted_checks','sid,expires,task','1'),
            ('attachments','notice_payloads','DISTINCT id',"id IN (SELECT id FROM notices WHERE state IN ('queued','sending','addressed','routing','uncertain'))"),
        ):
            inventory[name]=[dict(r) for r in db.execute(f"SELECT {fields} FROM {table} WHERE {where}")] if table in existing else []
        return dict(**inventory,controls=pending_controls(db),approvals=approvals,plans=[dict(r) for r in db.execute("""SELECT id,sid,host,status,modified,due FROM plans
            WHERE status NOT IN ('deleted','ended')""")],
            pending=db.execute("SELECT count(*) FROM notices WHERE state IN ('queued','sending','addressed','routing')").fetchone()[0],
            unconfirmed=db.execute("SELECT count(*) FROM creations WHERE task IS NULL").fetchone()[0],
            paused=bool(db.execute("SELECT 1 FROM metadata WHERE key='rollback'").fetchone()))


def prepare_rollback():
    """Called only by the explicit local rollback command. Never resume plans on reinstall."""
    import updates
    if updates.active_jobs():
        raise ValueError('Wait for dispatches and pause existing watches first.')
    before=rollback_status()
    if before.get('controls'):
        raise ValueError('Reconcile pending schedule controls before rollback: '+', '.join(before['controls']))
    import dsh_approvals
    dsh_approvals.revoke_profile()
    if before.get('handoffs') or before.get('replicas') or before.get('occurrences') or before['pending'] or before['unconfirmed']:
        raise ValueError('Resolve pending transfers, executions and deliveries before rollback.')
    for task in before['plans']:
        if task['status']=='paused':
            continue
        host=dsh_native.descriptor() if task['host']=='desktop' else resident()
        if not host or host.get('automation')!=2 or task['status']!='active':
            raise ValueError('Unverified schedule. Reconnect and verify '+task['id'])
        rows=list(dsh_native.desktop_rows(dict(host=host,action='automationEdit',sid=task['sid'],
                  task=task['id'],operation='pause',modified=task['modified']),timeout=15))
        if not rows or not rows[-1].get('ok'):
            raise ValueError('Confirm schedule state before rollback: '+task['id'])
    with ledger(True) as db:
        if (pending_controls(db) or db.execute("SELECT 1 FROM plans WHERE status NOT IN ('deleted','ended','paused')").fetchone()
                or db.execute("SELECT 1 FROM creations WHERE task IS NULL").fetchone()
                or db.execute("SELECT 1 FROM runs WHERE state IN ('running','uncertain')").fetchone()
                or db.execute("SELECT 1 FROM handoffs WHERE phase='copying'").fetchone()
                or db.execute("SELECT 1 FROM replicas WHERE state='retired'").fetchone()
                or db.execute("SELECT 1 FROM notices WHERE state IN ('queued','sending','addressed','routing')").fetchone()):
            raise ValueError('Resolve pending execution or delivery before rollback.')
        db.execute("INSERT OR REPLACE INTO metadata VALUES('rollback','1')")
        db.execute("DELETE FROM tickets")
        db.execute("UPDATE plan_reports SET enabled=0,revision=revision+1")
        db.execute("UPDATE message_policy SET enabled=0,revision=revision+1 WHERE scope LIKE 'project/%'")
        db.execute("DELETE FROM message_proofs")
        dsh_notices.prepare_rollback(db)
    for _ in range(45):
        if not sdk_descriptor():
            return rollback_status()
        time.sleep(.5)
    raise ValueError('Verify SDK shutdown before rollback.')


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description='Inspect or prepare a local Monitor downgrade.')
    parser.add_argument('action',choices=['status','pause-and-revoke','enable-host'])
    action=parser.parse_args().action
    if action=='enable-host':
        with ledger(True) as db:
            db.execute("DELETE FROM metadata WHERE key='rollback'")
            dsh_notices.install(db)
    print(json.dumps(prepare_rollback() if action=='pause-and-revoke' else rollback_status(),indent=2))
