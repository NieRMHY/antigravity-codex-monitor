"""Temporary App index and receipt transport for native DSH integrations."""
from contextlib import closing
import json
import sqlite3
import subprocess
from unittest.mock import patch
import uuid

import dsh_automation as auto
import event_followup
import run_models


def permit_peer(root, owner):
    index = root / 'conversation_summaries.db'
    project = str(uuid.uuid4())
    peer = str(uuid.uuid4())
    with closing(sqlite3.connect(index)) as db, db:
        db.execute("CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY,project_id TEXT)")
        db.executemany("INSERT INTO conversation_summaries VALUES(?,?)",[(owner,project),(peer,project)])
    with auto.ledger(True) as db:
        db.execute("INSERT INTO message_policy VALUES(?,1,1)",('project/'+project,))
        db.execute("INSERT INTO metadata VALUES('app-index',?)",(str(index),))
    return peer


def receive(root, owner, peer, expected):
    brain=root/'brain'
    folder=brain/peer
    folder.mkdir(parents=True)
    def accept(_, recipient, message, timeout):
        assert recipient==peer and expected not in message
        return subprocess.CompletedProcess([],0,json.dumps(dict(
            response=dict(sendMessage=dict(recipientId=peer,content=message)))))
    with patch.object(run_models,'brain_roots',return_value=[brain]), \
            patch.object(event_followup,'host_state',return_value=('CASCADE_RUN_STATUS_IDLE',folder)) as host, \
            patch.object(event_followup,'send_agentapi',side_effect=accept) as send:
        with auto.ledger() as db:
            rows=db.execute("SELECT * FROM notices WHERE state IN ('queued','addressed')").fetchall()
            assert rows and all(auto.dsh_notices.valid(db,row) for row in rows)
        host.return_value=('BUSY',folder)
        auto.deliver(peer,folder,None,root)
        assert not send.called and not list(folder.iterdir())
        host.return_value=('CASCADE_RUN_STATUS_IDLE',folder)
        auto.deliver(peer,folder,None,root)
        auto.deliver(peer,folder,None,root)
        assert send.call_count==1
        file,=folder.glob('monitor-alert-*.json')
        notice,=json.loads(file.read_bytes())['notices']
        assert notice['message']==expected and notice['sender']==owner and notice['recipient']==peer
        assert notice['management_owner']==owner and notice['source']=='dsh'
        with auto.ledger() as db:
            assert db.execute('SELECT state FROM notices WHERE id=?',(notice['id'],)).fetchone()[0]=='delivered'
        print('PASS native DSH to simulated busy App peer, one receipt and one target attachment')
