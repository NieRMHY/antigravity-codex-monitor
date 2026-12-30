"""Single-question delegation. File permits never enter the answer path."""
import json
from pathlib import Path
import sqlite3
import uuid

import dsh_approvals as grants
import event_followup
import routing

ANSWER_WINDOW_MS = 60_000


def ordinary(q):
    return q['executor']=='dsh' and (
        (q['kind']=='user_input' and q['source']=='dsh_question' and q['reply_route']=='dsh_bridge') or
        (q['kind']=='text_question' and q['source']=='text' and q['reply_route']=='continue_session'))


def available(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='dsh_decisions'").fetchone() is not None


def current(db, row):
    if row['native']!='ordinary' or not row['nonce'] or row['deadline']<=routing.now_ms():
        return False
    grant = grants.match(db,row)
    if not grant or (grant['id'],grant['revision'])!=(row['grant_id'],row['grant_revision']):
        return False
    job = db.execute("""SELECT j.* FROM jobs j JOIN event_watches w ON w.dispatch=j.id AND w.owner=j.conversation
        WHERE j.id=? AND j.conversation=? AND j.attempt_id=? AND j.executor='dsh' AND j.native_session_id=?
        AND j.cancel_requested=0 AND NOT EXISTS (SELECT 1 FROM dsh_tasks t WHERE t.id=j.id AND t.control IS NOT NULL)""",
        (row['dispatch'],row['owner'],row['attempt'],row['sid'])).fetchone()
    if not job or grants.workspace(job)!=row['cwd']:
        return False
    q = db.execute("""SELECT * FROM questions WHERE dispatch_id=? AND question_id=? AND attempt_id=?
        AND conversation_id=? AND native_session_id=? AND state='open' AND revision=1""",
        (row['dispatch'],row['qid'],row['attempt'],row['owner'],row['sid'])).fetchone()
    if not q or not ordinary(q) or job['status'] not in ('running','completed'):
        return False
    if q['kind']=='user_input' and job['status']!='running':
        return False
    trace = json.loads(job['trace'])
    if trace.get('owner_revision',1)!=json.loads(row['action'])['owner_revision']:
        return False
    # The dispatch row may outlive a subsequent change of the native owner.
    import dsh_automation
    try:
        with dsh_automation.ledger() as ledger:
            owner,revision = routing.session_routes.binding(ledger,row['sid'])
    except (ValueError,OSError,sqlite3.Error):
        return False
    if owner and (owner!=row['owner'] or revision!=trace.get('owner_revision',revision)):
        return False
    latest = routing.session_routes.latest(db,'dsh',row['sid'])
    return not latest or latest['id']==job['id'] or latest['started']<(job['started'] or 0)


def offer(db, job, q):
    if (not ordinary(q) or not q['native_session_id'] or not available(db)
            or not event_followup.watched(db,job['id']) or q['state']!='open'):
        return
    payload = json.loads(q['payload_json'])
    if isinstance(payload,dict) and (payload.get('approval') or payload.get('native')):
        return
    if any(item.get('intent') for item in routing._question_items(q)):
        return
    now = routing.now_ms()
    action = dict(operation='answer_question',owner_revision=json.loads(job['trace']).get('owner_revision',1))
    row = dict(qid=q['question_id'],dispatch=job['id'],attempt=job['attempt_id'],sid=q['native_session_id'],
               owner=job['conversation'],profile=grants.profile(),cwd=grants.workspace(job),
               action=json.dumps(action),native='ordinary',asked=now,nonce=uuid.uuid4().hex)
    grant = grants.match(db,row)
    if not grant:
        return
    # An idle chat may be minutes away. Until the host confirms delivery,
    # the grant itself is the only time limit on a pending delegation.
    row.update(grant_id=grant['id'],grant_revision=grant['revision'],expires=grant['expires'],
               deadline=grant['expires'])
    if not current(db,row):
        return
    if db.execute("""INSERT OR IGNORE INTO dsh_decisions(qid,dispatch,attempt,sid,owner,profile,cwd,action,
             native,asked,nonce,grant_id,grant_revision,expires,deadline)
             VALUES(:qid,:dispatch,:attempt,:sid,:owner,:profile,:cwd,:action,:native,:asked,:nonce,
                    :grant_id,:grant_revision,:expires,:deadline)""",row).rowcount:
        grants.audit(db,row,"question",job['id'])


def delivered(db, event_id):
    """Start the reply window in the same transaction as the first host receipt."""
    if not available(db):
        return
    updated = db.execute("""UPDATE dsh_decisions SET deadline=min(deadline,expires,?)
        WHERE native='ordinary' AND event_id=? AND nonce IS NOT NULL AND choice IS NULL
        AND EXISTS (SELECT 1 FROM event_outbox o WHERE o.id=dsh_decisions.event_id
                    AND o.dispatch=dsh_decisions.dispatch AND o.prompt=dsh_decisions.prompt)""",
        (routing.now_ms() + ANSWER_WINDOW_MS, event_id))
    if updated.rowcount:
        return db.execute("""SELECT owner,dispatch,attempt,qid,deadline FROM dsh_decisions
            WHERE native='ordinary' AND event_id=? AND nonce IS NOT NULL AND choice IS NULL""",
            (event_id,)).fetchone()


def expire(db):
    for row in db.execute("""SELECT * FROM dsh_decisions
            WHERE native='ordinary' AND nonce IS NOT NULL AND profile=?""",
            (grants.profile(),)).fetchall():
        if not current(db,row):
            grants.fallback(db,row,"Answer delegation expired or changed")


def tick():
    with routing.connection() as db:
        if not db or not available(db) or not db.execute("""SELECT 1 FROM dsh_decisions
                WHERE native='ordinary' AND nonce IS NOT NULL AND profile=? LIMIT 1""",
                (grants.profile(),)).fetchone():
            return
    with routing.connection(True) as db:
        expire(db)


def _offer(db, owner, dispatch, qid, nonce):
    if not available(db) or not event_followup.watched(db,dispatch):
        return None
    row = db.execute("""SELECT d.* FROM dsh_decisions d JOIN event_confirmations e
              ON e.id=d.event_id AND e.dispatch=d.dispatch WHERE d.owner=? AND d.dispatch=?
              AND d.qid=? AND d.nonce=? AND d.native='ordinary' AND d.choice IS NULL""",
              (owner,dispatch,qid,nonce)).fetchone()
    return row if row and current(db,row) else None


def attest(event, args):
    """Bind the exact answer to the original App's PreToolUse hook."""
    import followup_hook
    followup_hook.use_server_home()
    owner = routing.identity(event['conversationId'])
    status,folder = event_followup.host_state(owner)
    if not status or not folder or Path(event.get('artifactDirectoryPath') or '').resolve()!=folder.resolve():
        return False
    call = event['toolCall']
    if call.get('name') != 'call_mcp_tool' and 'Arguments' not in call.get('args', {}):
        # Direct native calls may encode each argument separately as JSON.
        args = {key: json.loads(v) if isinstance(v,str) and (v.startswith('"') or
                key in ('answers','expected_question_revision')) else v for key,v in args.items()}
    with routing.connection(True) as db:
        if args.get('expected_question_revision')!=1 or not available(db):
            return False
        nonce = args['delegation_nonce']
        vote = grants.vote_key([nonce,args['reply_id'],args['answers']])
        row = _offer(db,owner,args['dispatch_id'],args['question_id'],nonce)
        if not row:
            # A lost MCP response may be retried after the offer was consumed.
            # Only an exact replay can reach the existing receipt in routing.
            return bool(db.execute("""SELECT 1 FROM question_replies r JOIN dsh_proposals p ON p.qid=r.question_id
                        WHERE r.origin='delegate' AND r.conversation_id=? AND r.dispatch_id=? AND r.attempt_id=?
                        AND r.question_id=? AND r.reply_id=? AND p.vote=?""",
                        (owner,args['dispatch_id'],args['attempt_id'],args['question_id'],args['reply_id'],vote)).fetchone())
        if args.get('attempt_id')!=row['attempt']:
            return False
        db.execute("INSERT OR REPLACE INTO dsh_proposals VALUES(?,?,?)",(row['qid'],vote,routing.now_ms()))
        return True


def consume(db, q, nonce, reply_id, answers):
    row = _offer(db,q['conversation_id'],q['dispatch_id'],q['question_id'],nonce) if ordinary(q) else None
    if not row or not db.execute("SELECT 1 FROM dsh_proposals WHERE qid=? AND vote=?",
            (row['qid'],grants.vote_key([nonce,reply_id,answers]))).fetchone():
        raise ValueError("No current delegation for this question and answer. Ask the user.")
    if not db.execute("""UPDATE dsh_grants SET remaining=CASE WHEN remaining=-1 THEN -1 ELSE remaining-1 END
            WHERE id=? AND revision=? AND status='active' AND (remaining=-1 OR remaining>0) AND expires>?""",
            (row['grant_id'],row['grant_revision'],routing.now_ms())).rowcount:
        raise ValueError("Answer delegation expired.")
    db.execute("UPDATE dsh_decisions SET nonce=NULL,actor='agent',choice='answered' WHERE qid=?",(row['qid'],))
    grants.audit(db,row,"agent answer",row['dispatch'])


def personal(db, q):
    if ordinary(q) and available(db):
        row = db.execute("""SELECT * FROM dsh_decisions WHERE qid=? AND dispatch=? AND attempt=?
                         AND native='ordinary' AND nonce IS NOT NULL""",
                         (q['question_id'],q['dispatch_id'],q['attempt_id'])).fetchone()
        if row:
            db.execute("UPDATE dsh_decisions SET nonce=NULL,actor='user',choice='answered' WHERE qid=?",(row['qid'],))
            grants.audit(db,row,"user answer",row['dispatch'])
