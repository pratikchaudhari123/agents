import contextlib
import sqlite3
import unittest
from quality import Quality


class IpcQualityEventsTest(unittest.TestCase):
    def test_delivery_contains_only_metadata_and_ack_survives_repeat(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        now=lambda:'2026-12-05T18:00:00Z'
        q=Quality(lambda:contextlib.nullcontext(db),now)
        q.record('owner dashboard',[{'state':'pass','detail':'private fixture'}])
        q.record('scheduled local check',[{'state':'fail','detail':'another private fixture'}])
        q.record('not a supported trigger',[{'state':'fail'}])
        self.assertEqual([r["id"] for r in q.ipc_pending()],[2,1])
        self.assertNotIn('private',str(q.ipc_pending()))
        self.assertEqual(q.ipc_pending()[0]['failed'],1)
        self.assertIsNone(q.ipc_acknowledge(3))
        with self.assertRaises(ValueError):q.ipc_acknowledge(True)
        self.assertTrue(q.ipc_acknowledge(2)['new_receipt'])
        next_consumer=Quality(lambda:contextlib.nullcontext(db),now)
        self.assertFalse(next_consumer.ipc_acknowledge(2)['new_receipt'])
        self.assertEqual([r["id"] for r in next_consumer.ipc_pending()],[1])

    def test_sandbox_verification_is_idempotent_and_metadata_only(self):
        @contextlib.contextmanager
        def storage():
            with db:
                yield db
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        q = Quality(storage, lambda:'2026-12-05T18:00:00Z')
        key='0123456789abcdef'
        with self.assertRaises(ValueError):
            q.record_sandbox_verification('invalid-job', [{'state':'pass'}])
        with self.assertRaises(ValueError):
            q.record_sandbox_verification(key, [{'state':'fail'}])
        first=q.record_sandbox_verification(key,[{'state':'pass','evidence':'private candidate detail'}])
        self.assertEqual(first,q.record_sandbox_verification(key,[{'state':'pass'}]))
        events=q.ipc_pending()
        self.assertEqual(len(events),1)
        self.assertEqual(events[0]['kind'],'sandbox-plan:'+key)
        self.assertEqual(events[0]['passed'],1)
        self.assertNotIn('private',str(events))
        self.assertTrue(q.ipc_acknowledge(first)['new_receipt'])
        self.assertFalse(q.ipc_acknowledge(first)['new_receipt'])
        self.assertEqual(q.ipc_pending(),[])
