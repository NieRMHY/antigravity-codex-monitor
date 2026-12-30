"""Never publish the v2 scheduler or migrate positional columns under a v1 writer."""
from contextlib import closing
import json
import os
import sqlite3
import unittest
from unittest.mock import Mock, patch

import test_issue91 as legacy
from test_issue91 import events, routing
import dsh_automation as auto
import dsh_upgrade as upgrade


class LegacyCutover(unittest.TestCase):
    setUp = legacy.Notifications.setUp
    add_job = legacy.Notifications.add_job

    def old_store(self):
        auto.root().mkdir(exist_ok=True)
        with closing(sqlite3.connect(auto.root() / 'automation.sqlite')) as db, db:
            db.executescript("""
                CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT);
                CREATE TABLE settings(scope TEXT PRIMARY KEY,choice TEXT,response TEXT,rev INTEGER);
                CREATE TABLE notices(id TEXT PRIMARY KEY,sid TEXT,owner TEXT,stamp TEXT,source TEXT UNIQUE,
                  severity TEXT,body TEXT,fault TEXT,state TEXT,created INTEGER,repeats INTEGER DEFAULT 0,
                  attempted INTEGER,delivered INTEGER,batch TEXT,response TEXT,resolved INTEGER DEFAULT 0);
                INSERT INTO settings VALUES('global','inherit','diagnose',1);""")
            db.executemany('INSERT INTO metadata VALUES(?,?)',
                           [('instance',auto.profile()), ('home',str(auto.root().parent))])
        item = dict(id='a'*32, session='sid', body='legacy turn', fault='observed',
                    state='queued', created=123, repeats=0, attempted=None, delivered=None)
        with routing.connection(True) as db:
            db.execute("CREATE TABLE monitor_notice_imports(source PRIMARY KEY,owner,entry,applied)")
            db.execute("INSERT INTO monitor_notice_imports VALUES('turn',?,?,0)",
                       (self.owner, json.dumps(item)))

    def writer(self, name):
        path = auto.root() / name
        path.write_text(json.dumps(dict(automation=1)),encoding='utf8')
        os.utime(path, (1,1))

    def live(self, descriptor):
        # The reachability check must not be holding a SQLite writer lock.
        with closing(sqlite3.connect(auto.root() / 'automation.sqlite', timeout=0)) as db:
            db.execute('BEGIN IMMEDIATE')
        return Mock(), None, None

    def check_old(self):
        with auto.ledger() as db:
            self.assertFalse(auto._has_scheduler(db))
            self.assertIn('severity',[r[1] for r in db.execute('PRAGMA table_info(notices)')])
        with routing.connection() as db:
            self.assertEqual(db.execute('SELECT applied FROM monitor_notice_imports').fetchone()[0],0)

    def test_import_and_all_writers_defer_for_both_live_endpoints(self):
        self.old_store()
        for name in ('bridge.json','sdk-bridge.json'):
            self.writer(name)
            with self.subTest(name=name), patch.object(auto,'_restart_after',0), \
                    patch.object(auto.dsh_native,'connect',side_effect=self.live):
                auto.tick()
                self.check_old()
                with self.assertRaises(auto.LegacyWriterActive):
                    upgrade.tick()
                with self.assertRaises(auto.LegacyWriterActive), auto.ledger(True):
                    self.fail('old schema exposed to a v2 writer')
                self.check_old()
            (auto.root()/name).unlink()
        self.writer('sdk-bridge.json')
        with patch.object(auto.dsh_native,'connect',side_effect=ConnectionRefusedError), \
                patch.object(auto,'_restart_after',0):
            auto.tick()
            upgrade.tick()
        with auto.ledger() as db:
            self.assertTrue(auto._has_scheduler(db))
            self.assertEqual([tuple(r) for r in db.execute('SELECT source,state FROM notices')],
                             [('turn','queued')])

    def test_slow_writer_is_not_a_released_or_reassigned_port(self):
        self.old_store()
        self.writer('bridge.json')
        self.writer('sdk-bridge.json')
        for failures in ([TimeoutError()], [ConnectionRefusedError(), TimeoutError()]):
            with patch.object(auto.dsh_native,'connect',side_effect=failures), patch.object(auto,'_restart_after',0):
                auto.tick()
            self.check_old()
        with patch.object(auto.dsh_native,'connect',side_effect=[
                ConnectionRefusedError(), ValueError('DSH host identity changed')]), patch.object(auto,'_restart_after',0):
            auto.tick()
        with auto.ledger() as db:
            self.assertTrue(auto._has_scheduler(db))
            self.assertEqual(db.execute('SELECT count(*) FROM notices').fetchone()[0],1)

    def test_failed_schema_change_does_not_publish_native_readiness(self):
        self.old_store()
        with patch.object(auto.dsh_notices,'install',side_effect=RuntimeError('stop')):
            with self.assertRaisesRegex(RuntimeError,'stop'), auto.ledger(True):
                self.fail('incomplete migration')
        self.check_old()

    def test_preexisting_live_sidecar_must_reload(self):
        self.old_store()
        record = routing.database().parent / '.monitor-listener.json'
        with patch.object(events,'listener_ready',return_value=True):
            record.write_text('{"dsh_alerts":1}',encoding='utf8')
            with self.assertRaises(auto.LegacyWriterActive):
                upgrade.tick()
            self.check_old()
            record.write_text('{"dsh_alerts":2}',encoding='utf8')
            upgrade.tick()
        self.assertEqual(len(auto.panel(self.owner)['notices']),1)

    def test_downgrade_cannot_be_reenabled_under_old_writer(self):
        with auto.ledger(True) as db:
            db.execute("INSERT INTO metadata VALUES('rollback','1')")
            auto.dsh_notices.prepare_rollback(db)
        self.writer('sdk-bridge.json')
        with patch.object(auto.dsh_native,'connect',side_effect=self.live):
            with self.assertRaises(auto.LegacyWriterActive), auto.ledger(True) as db:
                db.execute("DELETE FROM metadata WHERE key='rollback'")
                auto.dsh_notices.install(db)
        self.assertTrue(auto.rollback_status()['paused'])
        with auto.ledger() as db:
            self.assertIn('severity',[r[1] for r in db.execute('PRAGMA table_info(notices)')])
