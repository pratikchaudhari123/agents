import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import btc_ai_tools
import btc_learning
import btc_autonomy
from btc_storage import restore_verify, verify_backup


class BtcLearningSchemaMigrationTests(unittest.TestCase):
    def _startup_db(self, database):
        with closing(sqlite3.connect(database)) as conn:
            btc_learning.journal(conn)
            btc_autonomy.initialize(conn, now=100)
            conn.execute("UPDATE btc_autonomy_config SET value='2' WHERE key='controller_version'")
            conn.execute("INSERT INTO btc_learning_runs VALUES('training-run',100,0,0,'training','','{}')")
            task = btc_autonomy.enqueue(conn, kind="training", title="pending recovery",
                hypothesis="Recover an interrupted candidate", experiment=None,
                evidence_ids=[], params={}, now=100)
            conn.execute("UPDATE btc_improvement_queue SET state='running' WHERE id=?", (task["queue_id"],))
            conn.commit()
        return task["queue_id"]

    def test_learner_startup_retries_sqlite_busy_and_recovers_durable_work(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "specialists.db"
            task_id = self._startup_db(database)
            blocker = sqlite3.connect(database, timeout=.01)
            blocker.execute("BEGIN IMMEDIATE")
            conn = sqlite3.connect(database, timeout=.01)
            sleeps = []

            def clear_lock(delay):
                sleeps.append(delay)
                blocker.rollback()

            try:
                result = btc_learning.initialize_runtime_state(conn, attempts=3, sleep=clear_lock)
                self.assertEqual(result, {"attempts": 2})
                self.assertEqual(len(sleeps), 1)
                self.assertEqual(conn.execute("SELECT value FROM btc_autonomy_config WHERE key='controller_version'").fetchone()[0], "3")
                self.assertEqual(conn.execute("SELECT state FROM btc_improvement_queue WHERE id=?", (task_id,)).fetchone()[0], "queued")
                self.assertEqual(conn.execute("SELECT state FROM btc_learning_runs WHERE id='training-run'").fetchone()[0], "interrupted")
            finally:
                conn.close()
                blocker.close()

    def test_learner_startup_busy_retry_is_bounded(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "specialists.db"
            self._startup_db(database)
            blocker = sqlite3.connect(database, timeout=.01)
            blocker.execute("BEGIN IMMEDIATE")
            conn = sqlite3.connect(database, timeout=.01)
            sleeps = []
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    btc_learning.initialize_runtime_state(conn, attempts=3, sleep=sleeps.append)
                self.assertEqual(len(sleeps), 2)
                self.assertFalse(conn.in_transaction)
            finally:
                blocker.rollback()
                conn.close()
                blocker.close()

    def test_legacy_predictions_are_preserved_without_inventing_missing_fields(self):
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript("""
                CREATE TABLE btc_learning_predictions(
                    run TEXT,candle INTEGER,horizon INTEGER,probability REAL,benchmark REAL,
                    actual INTEGER,realized_bps REAL,PRIMARY KEY(run,candle,horizon)
                );
                INSERT INTO btc_learning_predictions VALUES('old-run',1000,5,0.72,0.51,1,8.0);
            """)
            btc_learning.journal(conn)
            btc_ai_tools.initialize(conn)
            row = conn.execute("""SELECT run,candle,horizon,probability,actual,realized_bps,
                issued_at,features_json,action,model_version FROM btc_learning_predictions""").fetchone()
            self.assertEqual(row[:6], ("old-run", 1000, 5, .72, 1, 8.0))
            self.assertEqual(row[6:], (None, None, None, None))
            self.assertEqual(conn.execute("SELECT version FROM btc_learning_schema_migrations ORDER BY version").fetchall(),
                             [(1,), (2,), (3,), (4,), (5,)])
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_learning_memory_idx'").fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_agent_decision_events'").fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_direction_reviews'").fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_learning_champion_pointer'").fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_learning_champion_events'").fetchone())
            self.assertEqual(conn.execute("SELECT count(*) FROM btc_prediction_outcomes").fetchone()[0], 0)
            memory, _ = btc_ai_tools.execute(conn, "search_personal_memory",
                {"kind": "all", "horizon": 5})
            self.assertIsNone(memory["records"][0]["action"])
            self.assertIsNone(memory["records"][0]["evidence_sha256"])
        finally:
            conn.close()

    def test_ai_startup_migrates_learning_memory_before_research_tools_use_it(self):
        import btc_ai

        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript("""
                CREATE TABLE btc_learning_predictions(
                    run TEXT,candle INTEGER,horizon INTEGER,probability REAL,benchmark REAL,
                    actual INTEGER,realized_bps REAL,PRIMARY KEY(run,candle,horizon)
                );
                INSERT INTO btc_learning_predictions VALUES('legacy',500,1,.4,.5,0,-2);
            """)
            btc_ai.initialize(conn)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(btc_learning_predictions)")}
            self.assertTrue({"action", "model_version", "features_json"} <= cols)
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_prediction_outcomes'").fetchone())
            self.assertEqual(conn.execute("SELECT count(*) FROM btc_learning_predictions").fetchone()[0], 1)
        finally:
            conn.close()

    def test_file_migration_takes_verifiable_backup_before_altering_schema(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "specialists.db"
            with closing(sqlite3.connect(database)) as conn:
                conn.execute("""CREATE TABLE btc_learning_predictions(
                    run TEXT,candle INTEGER,horizon INTEGER,probability REAL,benchmark REAL,
                    actual INTEGER,realized_bps REAL,PRIMARY KEY(run,candle,horizon))""")
                conn.execute("INSERT INTO btc_learning_predictions VALUES('before',700,5,.3,.5,0,-4)")
                conn.commit()
                backup = btc_learning.migrate(conn)
                migrated_count = conn.execute("SELECT count(*) FROM btc_learning_predictions").fetchone()[0]
                self.assertEqual(migrated_count, 1)
                self.assertEqual(verify_backup(backup["path"])["table_counts"]["btc_learning_predictions"], 1)
            with closing(sqlite3.connect(backup["path"])) as copy:
                columns = {row[1] for row in copy.execute("PRAGMA table_info(btc_learning_predictions)")}
                self.assertNotIn("action", columns)
            restored = restore_verify(backup["path"], Path(folder) / "restore-test")
            self.assertTrue(restored["verified"])
            self.assertGreater(restored["tables_verified"], 0)


if __name__ == "__main__":
    unittest.main()
