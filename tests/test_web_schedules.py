"""Schedule-only loopback access, including stale actions and pending confirmations."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_project_messages
import dashboard_server
import dsh_automation as auto
import dsh_context
import dsh_native
import dsh_receipts
import event_followup
import routing
import session_routes


class WebSchedules(unittest.TestCase):
    def setUp(self):
        self.c = c = test_project_messages.ProjectMessages()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.owner = c.owner
        self.auth = dict(conversation_id=c.owner, chat_token=session_routes.web_token(c.owner))
        self.target = dict(sid=c.sid, id='one', modified='v1')
        self.confirm = dsh_receipts.confirm
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET started=1,status='completed',executor='dsh',native_session_id=?", (c.sid,))
        with auto.ledger(True) as db:
            db.execute("INSERT INTO sessions(sid,owner,host,profile) VALUES('other',?,'sdk',?)",
                       (c.target,auto.profile()))
            db.executemany("""INSERT INTO plans(id,sid,host,title,prompt,rule,status,modified)
                           VALUES(?,?,?,'test','check','FREQ=DAILY','active','v1')""",
                           [('one',c.sid,'desktop'), ('two','other','sdk')])
        self.httpd = ThreadingHTTPServer(('127.0.0.1',0),dashboard_server.DashboardHandler)
        self.addCleanup(self.httpd.server_close)
        threading.Thread(target=self.httpd.serve_forever,args=(.02,),daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.host = f'127.0.0.1:{self.httpd.server_port}'
        self.headers = {'Origin':'http://'+self.host,'X-Monitor-Action':'schedules','Content-Type':'application/json'}
        def install(mock):
            self.addCleanup(mock.stop)
            return mock.start()

        self.desktop = install(patch.object(dsh_native,'descriptor',return_value=dict(automation=2,role='desktop')))
        install(patch.object(auto,'sdk_descriptor',return_value=None))
        install(patch.object(auto,'resident',side_effect=AssertionError('unexpected scheduler launch')))
        self.rpc = install(patch.object(dsh_native,'desktop_rows',return_value=[dict(ok=True)]))

    def post(self, data, status=400, auth=None, headers=None):
        connection = HTTPConnection(self.host,timeout=8)
        try:
            payload = dict(self.auth if auth is None else auth, data=data)
            connection.request('POST','/api/dsh/schedules',json.dumps(payload),{**self.headers, **(headers or {})})
            response = connection.getresponse()
            result = response.read()
            self.assertEqual(response.status,status,result[:240])
            self.assertEqual(response.getheader('Cache-Control'),'no-store')
            return json.loads(result) if result.startswith(b'{') else result
        finally:
            connection.close()

    def test_same_origin_action_size_and_payload(self):
        for headers in [{'Host':'outside.invalid'}, {'Origin':'http://outside.invalid'},
                        {'X-Monitor-Action':'stop'}, {'Content-Type':'text/plain'}]:
            self.post(dict(operation='inspect'),403,headers=headers)
        self.post(dict(operation='update',prompt='x'*262144),413)
        for data in [None, {}, [], {'operation':[]}, {'operation':'inspect','sid':'other'},
                     {'operation':'policy'}, {'operation':'messaging'}, {'operation':'notice_page'},
                     {'operation':'settings'}, {'operation':'cancel'}, {'operation':'schedule_create'},
                     dict(operation='update',**self.target,prompt='x',rule='y',target='outside'),
                     dict(operation='pause_and_stop',**self.target,turn_key={}),
                     dict(operation='report',**self.target,enabled=True,revision=False,stamp='0.0.0'),
                     dict(operation='convert',id='one',revision=2**80),
                     dict(operation='edit_draft',id='one',revision=1,minutes=8,review='',keep=[True]),
                     dict(operation='update',**self.target,prompt='a\0b',rule='x')]:
            self.post(data)
        self.post({'operation':'inspect'},auth=dict(self.auth,action='policy'))
        self.confirm.assert_not_called()
        self.rpc.assert_not_called()

    def test_chat_token_project_peer_removed_chat_and_unstarted_job(self):
        inspect = dict(operation='inspect')
        peer = self.c.target
        token = session_routes.web_token(peer,self.c.project)
        self.assertEqual(session_routes.web_owner(dict(conversation_id=peer,chat_token=token)),peer)
        for auth in [{},dict(self.auth,chat_token='wrong'),dict(self.auth,conversation_id=peer),
                     dict(conversation_id=peer,chat_token=token),
                     dict(conversation_id=peer,chat_token=session_routes.web_token(peer))]:
            self.post(inspect,auth=auth)
        with patch.object(event_followup,'host_state',return_value=(None,None)):
            self.post(inspect)
        with routing.connection(True) as db:
            db.execute('UPDATE jobs SET started=NULL')
        self.post(inspect)
        self.confirm.assert_not_called()

    def test_owner_only_read_and_stale_or_foreign_requests(self):
        result = self.post(dict(operation='inspect'),200)
        self.assertNotIn('messaging',result)
        self.assertNotIn('failures',result)
        self.assertFalse(result.get('notices'))
        session, = result['sessions']
        plan, = session['plans']
        self.assertEqual((session['sid'],plan['id']),(self.c.sid,'one'))
        for target in [dict(self.target,modified='stale'),dict(self.target,sid='other',id='two')]:
            for action in ('pause','resume','delete'):
                self.post(dict(operation=action,**target))
            self.post(dict(operation='report',**target,stamp=session['policy']['stamp'],revision=0,enabled=True))
        self.post(dict(operation='review',sid='other',key='unknown'))
        self.post(dict(operation='pause_and_stop',**self.target,turn_key='stale'))
        self.rpc.assert_not_called()
        self.confirm.assert_not_called()

    def test_report_grant_revoke_and_race_during_confirmation(self):
        session, = self.post(dict(operation='inspect'),200)['sessions']
        data = dict(operation='report',**self.target,enabled=True,stamp=session['policy']['stamp'],revision=0)
        def change(*args):
            with auto.ledger(True) as db:
                db.execute("UPDATE plans SET modified='v2' WHERE id='one'")
        self.confirm.side_effect = change
        self.post(data)
        self.confirm.side_effect = None
        data['modified'] = 'v2'
        self.assertTrue(self.post(data,200)['sessions'][0]['plans'][0]['report'])
        self.post(data)
        self.post(dict(data,revision=1,stamp='stale'))
        result = self.post(dict(data,revision=1,enabled=False),200)
        self.assertFalse(result['sessions'][0]['plans'][0]['report'])
        self.assertEqual(self.confirm.call_count,3)

    def test_double_submit_denied_refresh_and_original_scheduler_only(self):
        entered, release = threading.Event(), threading.Event()
        def decline(message):
            entered.set()
            self.assertTrue(release.wait(6))
            raise ValueError('declined')
        self.confirm.side_effect = decline
        data = dict(operation='pause',**self.target)
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.post,data)
            try:
                self.assertTrue(entered.wait(4))
                self.assertIn('pending',self.post(data)['error'])
                self.post(dict(operation='inspect'),200)
            finally:
                release.set()
            self.assertIn('declined',pending.result()['error'])
        self.confirm.assert_called_once()
        self.confirm.side_effect = None
        self.desktop.return_value = None
        self.post(data)
        with auto.ledger(True) as db:
            db.execute("UPDATE plans SET host='sdk' WHERE id='one'")
        self.post(data)
        self.rpc.assert_not_called()

    def test_review_and_edit_are_bound_to_original_ids(self):
        with auto.ledger(True) as db:
            db.execute("INSERT INTO creations(key,sid,host) VALUES('pending',?,'desktop')",(self.c.sid,))
        result = dict(type='result',data=dict(task='one',status='active',modified='v1',title='test'))
        self.rpc.return_value = [result,dict(ok=True)]
        self.post(dict(operation='review',sid=self.c.sid,key='pending'),200)
        self.assertEqual(self.rpc.call_count,2)
        req = self.rpc.call_args.args[0]
        self.assertTrue(req['confirm'])
        self.assertEqual((req['task'],req['sid'],req['owner'],req['key']),('one',self.c.sid,self.owner,'pending'))
        self.post(dict(operation='update',**self.target,target='new',prompt='x'*6000,rule='FREQ=WEEKLY'),200)
        req = self.rpc.call_args.args[0]
        self.assertEqual((req['task'],req['modified'],req['target'],req['owner']),('one','v1','new',self.owner))
        self.assertEqual(len(req['prompt']),6000)

    def test_shared_turn_never_offers_an_individual_stop(self):
        self.desktop.return_value = dict(role='desktop',instance='same',automation=2,scheduleControl=1)
        with auto.ledger(True) as db:
            db.execute("INSERT INTO runs(plan,sid,state) VALUES('one',?,'running')",(self.c.sid,))
        tail = dict(source='schedule',status='running',plan_count=2)
        live = dict(turns=[tail],scheduleControl=dict(instance='same',key='turn'))
        with patch.object(dsh_context,'live',return_value=live):
            def get():
                return self.post(dict(operation='inspect'),200)['sessions'][0]['plans'][0]
            self.assertTrue(get()['shared_run'])
            self.assertNotIn('turn_key',get())
            tail['plan_count'] = 1
            self.assertEqual(get()['turn_key'],'turn')
            tail['source'] = 'user'
            self.assertNotIn('turn_key',get())
            tail['source'] = 'schedule'
            live['scheduleControl']['instance'] = 'old'
            self.assertNotIn('turn_key',get())

    def test_combo_requires_matching_single_turn_and_rechecks_revision(self):
        data = dict(operation='pause_and_stop',**self.target,turn_key='this-turn')
        snapshot = dict(plans=[dict(id='one',title='test',modified='v1',status='active')],control_revision='b'*64)
        with patch.object(dsh_context,'schedule_control') as rpc:
            for run in [None,dict(key='other-turn',plans=['one']),dict(key='this-turn',plans=['one','two'])]:
                rpc.return_value = dict(snapshot,run=run)
                self.post(data)
            self.confirm.assert_not_called()
            rpc.side_effect = [dict(snapshot,run=dict(key='this-turn',plans=['one'])),dict(state='partial')]
            self.assertIn('not fully confirmed',self.post(data)['error'])
            self.assertEqual(rpc.call_args.kwargs['revision'],snapshot['control_revision'])
            self.assertEqual(rpc.call_args.kwargs['ids'],['one'])
            self.confirm.assert_called_once()

    def test_legacy_draft_scope_revision_and_cancelled_conversion(self):
        with routing.connection(True) as db:
            db.execute("""CREATE TABLE monitor_conversions(id TEXT PRIMARY KEY,owner TEXT,revision INTEGER,
                       state TEXT,source TEXT,sid TEXT UNIQUE,task TEXT,issue TEXT)""")
            source = dict(targets='["first","second"]',expires=routing.now_ms()+3600000,minutes=5,host='sdk')
            db.execute("INSERT INTO monitor_conversions VALUES('old',?,1,'draft',?,?,NULL,NULL)",
                       (self.owner,json.dumps(source),'session-'+str(uuid4())))
        edit = dict(operation='edit_draft',id='old',revision=1,minutes=10,review='check',keep=[0])
        self.post(dict(edit,minutes=3))
        self.post(dict(edit,keep=[3]))
        item, = self.post(edit,200)['migrations']
        self.assertEqual((item['targets'],item['minutes'],item['revision']),(['first'],10,2))
        self.post(edit)
        self.post(dict(operation='convert',id='old',revision=1))
        self.confirm.side_effect = ValueError('declined')
        self.assertIn('declined',self.post(dict(operation='convert',id='old',revision=2))['error'])
        self.assertEqual(self.post(dict(operation='inspect'),200)['migrations'][0]['state'],'draft')
