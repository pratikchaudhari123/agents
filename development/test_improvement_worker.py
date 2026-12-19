from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

from improvement_worker import DAILY, HEALTH, run


class ImprovementWorkerTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.db = Path(scratch.name) / "chat.db"
        self.db.touch()
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def clock(self):
        return self.now

    def tick(self, state="pass", signature="reachable"):
        return run(self.db, probe=lambda: [{"name": "Sample service", "state": state,
                   "signature": signature, "evidence": signature, "action": "Inspect sample log."}],
                   clock=self.clock)

    def counts(self):
        with sqlite3.connect(self.db) as conn:
            return dict(conn.execute("SELECT trigger,count(*) FROM quality_runs GROUP BY trigger"))

    def finding(self):
        with sqlite3.connect(self.db) as conn:
            return conn.execute("SELECT state,occurrences,evidence FROM quality_findings").fetchone()

    def test_restart_uses_persisted_checkpoint_and_daily_limit(self):
        self.assertEqual(self.tick(), "recorded")
        self.assertEqual(self.tick(), "recent checkpoint")
        self.now += timedelta(minutes=5)
        self.assertEqual(self.tick(), "recorded")
        self.assertEqual(self.counts(), {HEALTH: 2, DAILY: 1})
        self.now += timedelta(days=1)
        self.assertEqual(self.tick(), "recorded")
        self.assertEqual(self.counts(), {HEALTH: 3, DAILY: 2})

    def test_detects_failure_once_and_only_records_verified_recovery(self):
        self.tick("fail", "connection refused")
        self.assertEqual(self.finding()[:2], ("open", 1))
        self.assertIn("Inspect sample log", self.finding()[2])
        self.now += timedelta(minutes=5)
        self.tick("fail", "connection refused")
        self.assertEqual(self.finding()[:2], ("open", 1))
        self.now += timedelta(minutes=5)
        self.tick("fail", "timeout")
        self.assertEqual(self.finding()[:2], ("open", 2))
        self.now += timedelta(minutes=5)
        self.tick()
        self.assertEqual(self.finding()[:2], ("recovered", 2))

    def test_duplicate_process_skips_held_lock(self):
        import fcntl
        with self.db.with_name("scheduled-improvement.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.tick(), "already running")

    def test_failed_cycle_does_not_advance_checkpoint(self):
        def fail():
            raise OSError("simulated failure")
        with self.assertRaises(OSError):
            run(self.db, probe=fail, clock=self.clock)
        self.assertEqual(self.tick(), "recorded")
        self.assertEqual(self.counts(), {HEALTH: 1, DAILY: 1})


if __name__ == "__main__":
    unittest.main()
