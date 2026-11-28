import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import btc_ai_tools
import btc_learning
from btc_storage import restore_verify, verify_backup


class BtcLearningSchemaMigrationTests(unittest.TestCase):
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
                             [(1,), (2,), (3,), (4,)])
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_learning_memory_idx'").fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_agent_decision_events'").fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_direction_reviews'").fetchone())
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
