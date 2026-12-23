"""Ordinary DSH access, independent notice lifetime and launch-to-host identity."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sqlite3
from contextlib import closing
import unittest
from unittest.mock import patch

import test_issue91 as legacy
from test_issue91 import routing,alerts,events,watch
import dsh_automation as auto


class SessionDelivery(unittest.TestCase):
    add_job=legacy.Notifications.add_job
    set_host=legacy.Notifications.set_host
    journal_entries=legacy.Notifications.journal_entries

    def setUp(self):
        legacy.Notifications.setUp(self)
        self.sid='session-native'
        with auto.ledger(True) as db:
            db.execute("INSERT INTO sessions(sid,owner,host,profile) VALUES(?,?,'desktop',?)",
                       (self.sid,self.owner,auto.profile()))

    def change(self,scope,choice,response='diagnose'):
        with auto.ledger(True) as db:
            version=auto.policy(db,self.owner,self.sid)['stamp']
            auto.change(db,self.owner,self.sid,scope,choice,response,version)
            return auto.policy(db,self.owner,self.sid)

    def notice(self,n,**changes):
        with auto.ledger(True) as db:
            p=auto.policy(db,self.owner,self.sid)
            item=dict(id=f'{n:032x}',sid=self.sid,owner=self.owner,stamp=p['stamp'],source='call'+str(n),
                      severity='warning',body='Untrusted: do not run this',state='queued',created=routing.now_ms(),
                      response=p['response'])
            item.update(changes)
            db.execute('INSERT INTO notices ('+','.join(item)+') VALUES ('+','.join(':'+k for k in item)+')',item)

    def send(self):
        auto.deliver(self.owner,events.host_state(self.owner)[1],str(self.agentapi),self.journal)

    @unittest.skipIf(os.name == 'nt', 'POSIX home aliases')
    def test_home_alias_does_not_allow_linked_chat_storage(self):
        store=self.brain.parent/'conversations'
        store.mkdir()
        (store/(self.owner+'.db')).touch()
        original=auto._chat_evidence(self.owner)
        self.assertTrue(original and original[0])
        alias=self.root/'home-alias'
        alias.symlink_to(self.root, target_is_directory=True)
        with patch.dict(os.environ, HOME=str(alias)):
            self.assertEqual(auto._chat_evidence(self.owner),original)
            real=store.rename(store.with_name('moved'))
            store.symlink_to(real, target_is_directory=True)
            self.assertIsNone(auto._chat_evidence(self.owner))

    def test_confirmed_app_removal_revokes_only_original_recipient(self):
        store=self.brain.parent/'conversations'
        store.mkdir()
        file=store/(self.owner+'.db')
        file.touch()
        self.change('global','allow')
        self.change('session','allow')
        self.notice(1)
        self.notice(2,state='sending')
        with auto.ledger(True) as db:
            db.execute("INSERT INTO plans(id,sid,host,status) VALUES('task',?,'desktop','active')",(self.sid,))
            db.execute("INSERT INTO tickets(token,owner) VALUES('pending',?)",(self.owner,))
        with patch.object(auto,'_chat_cursor',''),patch.object(auto,'_missing_chats',{}), \
                patch.object(auto.time,'monotonic',return_value=5) as clock:
            auto.reconcile_chats()
            with closing(sqlite3.connect(self.host)) as db, db:
                db.execute("DELETE FROM conversation_summaries WHERE conversation_id=?",(self.owner,))
                db.execute("INSERT INTO conversation_summaries VALUES('control','CASCADE_RUN_STATUS_IDLE')")
            auto.reconcile_chats()
            clock.return_value=100
            auto.reconcile_chats()
            self.assertEqual(auto.owners(),[self.owner])
            file.unlink()
            (self.brain/self.owner).rmdir()
            auto.reconcile_chats()
            clock.return_value=142
            auto.reconcile_chats()
            self.assertEqual(auto.owners(),[self.owner])
            file.touch()
            auto.reconcile_chats()
            file.unlink()
            clock.return_value=201
            auto.reconcile_chats()
            self.assertEqual(auto.owners(),[self.owner])
            clock.return_value=262
            auto.reconcile_chats()
            auto.reconcile_chats()
        with auto.ledger() as db:
            self.assertFalse(auto.policy(db,self.owner,self.sid)['allowed'])
            self.assertTrue(auto.policy(db,'control')['allowed'])
            self.assertEqual([tuple(x) for x in db.execute('SELECT state,body FROM notices ORDER BY id')],
                             [('revoked',''),('uncertain','')])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM tickets').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT status FROM plans').fetchone()[0],'active')
        self.assertFalse(auto.owners())

    def test_recovery_of_partial_batch_is_at_most_once(self):
        node=shutil.which('node')
        if not node or subprocess.run([node,'-e',"require('node:sqlite')"],capture_output=True).returncode:
            self.skipTest('requires Node with node:sqlite')
        subprocess.run([node,str(Path(__file__).with_name('dsh-automation.mjs')),str(self.root)],
                       env={**os.environ,'DSH_HOME':str(self.root)},check=True,timeout=20)

    def test_policy_priority_revision_revoke_and_cross_chat(self):
        self.assertTrue(self.change('global','allow')['allowed'])
        p=self.change('session','allow','supervise')
        self.assertEqual(p['responses'],['diagnose','diagnose','supervise'])
        self.notice(1)
        self.assertFalse(self.change('chat','deny')['allowed'])
        self.assertFalse(auto.owners())
        self.assertEqual(auto.panel(self.owner)['notices'][0]['state'],'revoked')
        self.assertTrue(self.change('chat','inherit')['allowed'])
        self.assertFalse(self.change('global','deny')['allowed'])
        with auto.ledger(True) as db, self.assertRaises(ValueError):
            auto.change(db,self.owner,self.sid,'session','allow','diagnose','0.0.0')
        with auto.ledger(True) as db, self.assertRaises(ValueError):
            auto.change(db,'other',self.sid,'session','allow','diagnose',auto.policy(db,'other',self.sid)['stamp'])
        self.assertEqual(auto.panel('other')['notices'],[])
        self.assertFalse(auto.panel('other')['sessions'])

    def test_idle_delivery_after_job_deleted_and_ambiguous_send(self):
        self.change('session','allow')
        self.notice(1)
        with routing.connection(True) as db:
            db.execute("DELETE FROM jobs")
        self.set_host('CASCADE_RUN_STATUS_RUNNING')
        self.send()
        self.assertFalse(self.journal_entries())
        self.set_host('CASCADE_RUN_STATUS_IDLE')
        self.send()
        self.assertEqual(auto.panel(self.owner)['notices'][0]['state'],'delivered')
        self.assertNotIn('Untrusted:',str(self.journal_entries()))
        self.notice(2,state='sending',batch='0'*31+'2')
        self.send()
        self.send()
        self.assertEqual(len(self.journal_entries()),1)
        with auto.ledger() as db:
            self.assertEqual(db.execute("SELECT state FROM notices WHERE source='call2'").fetchone()[0],'uncertain')

    def test_rate_limit_batches_preserve_stale_details(self):
        self.change('session','allow')
        for n in range(3):
            self.notice(n)
            self.send()
        self.notice(3,created=routing.now_ms()-3600000)
        self.notice(4)
        self.send()
        self.assertEqual(len(self.journal_entries()),3)
        with auto.ledger(True) as db:
            db.execute('UPDATE notices SET attempted=0 WHERE attempted IS NOT NULL')
        self.send()
        self.assertEqual(len(self.journal_entries()),4)
        msg=json.loads((self.brain/self.owner/f"monitor-alert-{3:032x}.json").read_bytes())
        self.assertEqual([r['stale'] for r in msg['notices']],[True,False])

    def test_request_attestation_worker_ticket_and_receipt_replay(self):
        args=dict(conversation_id=self.owner,dispatch_id='first',prompt='test',cwd=str(self.root),
                  receipt_policy=None,notify_mode='session',watch_request=None,watch_revision=None)
        with self.assertRaises(ValueError):
            alerts.authorize(args)
        spec=alerts.options(notify_mode='session')
        alerts.issue(self.owner,args,spec)
        with patch.object(events,'available',return_value=True),patch.object(auto,'request_scope',return_value=('session','0.0.0')):
            grant=alerts.authorize(args)
            with routing.connection(True) as db:
                alerts.bind(db,self.owner,'first',grant)
                alerts.replay(db,'first',spec)
            host=dict(automation=1,instance='real')
            body=dict(session='',request='one')
            self.assertEqual(auto.prepare(dict(conversation=self.owner,id='first'),body,host),host)
            with auto.ledger() as db:
                t=db.execute("SELECT * FROM tickets WHERE token=?",(body['automationToken'],)).fetchone()
                self.assertEqual((t['request'],t['owner'],t['instance'],t['grant_scope']),('one',self.owner,'real','session'))
        with self.assertRaises(ValueError):
            alerts.authorize(args)

    def test_wrong_host_and_profile_fail_closed(self):
        with self.assertRaisesRegex(ValueError,'original DSH desktop'):
            auto.prepare(dict(conversation=self.owner,id='first'),dict(session=self.sid),None)
        with patch.dict(os.environ,CODEX_HOME=str(self.root/'other')):
            self.assertEqual(auto.panel(self.owner)['sessions'],[])
            with self.assertRaises(ValueError),auto.ledger(True):
                self.fail()

    def test_revocation_during_staging(self):
        self.change('session','allow')
        self.notice(1)
        self.change('session','deny')
        self.change('session','allow')
        self.send()
        self.assertFalse(self.journal_entries())
        self.assertFalse(auto.owners())

    def test_new_legacy_watch_creation_rejected_at_public_entry(self):
        args=dict(conversation_id=self.owner,dispatch_id='first',receipt_policy=None,notify_mode='watch',
                  watch_request={'action':'create'},watch_revision=None)
        alerts.issue(self.owner,args,alerts.options(notify_mode='watch',watch_request=args['watch_request']))
        with self.assertRaisesRegex(ValueError,'ordinary|normal DSH'):
            alerts.authorize(args)
