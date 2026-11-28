import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from btc_ai import initialize, reason, run_monitor, settle, ticker_snapshot
from btc_minute import initialize as initialize_minutes


class BtcAssessmentTest(unittest.TestCase):
    def test_fresh_exchange_snapshot_and_old_trade_are_independent(self):
        item = {"symbol": "BTCUSD", "contract_type": "perpetual_futures",
                "timestamp": 1_000_000_000, "time": "2025-01-01", "mark_price": "100",
                "quotes": {"best_bid": "99", "best_ask": "101"}, "oi": "20", "funding_rate": "-.01"}
        result = ticker_snapshot(lambda _: item, 1001)
        self.assertEqual((result["bid"], result["ask"], result["last_trade"]), (99, 101, "2025-01-01"))
        with self.assertRaises(ValueError):
            ticker_snapshot(lambda _: item, 1200)

    def test_material_changes_and_cooldown(self):
        old = (1000, json.dumps({"close": 100, "paper_scored": 10}), "completed")
        self.assertIsNone(reason(old, {"close": 110, "paper_scored": 10}, 3699))
        self.assertIsNone(reason(old, {"close": 100, "paper_scored": 69}, 3700))
        self.assertIsNotNone(reason(old, {"close": 100, "paper_scored": 70}, 3700))
        self.assertIsNotNone(reason(old, {"close": 101, "paper_scored": 10}, 3700))

    def test_outcome_requires_exact_completed_future_bar(self):
        with closing(sqlite3.connect(":memory:")) as conn, conn:
            initialize(conn)
            initialize_minutes(conn)
            conn.execute("""INSERT INTO btc_ai_assessments
                (candle,started,trigger,state,evidence) VALUES (60,61,'test','completed','{"close":100}')""")
            conn.execute("INSERT INTO btc_minute_bars VALUES (840,110,110,110,110,1)")
            settle(conn)
            self.assertIsNone(conn.execute("SELECT outcome FROM btc_ai_assessments").fetchone()[0])
            conn.execute("INSERT INTO btc_minute_bars VALUES (900,104,104,104,104,1)")
            settle(conn)
            self.assertAlmostEqual(conn.execute("SELECT outcome FROM btc_ai_assessments").fetchone()[0], 4)

    def test_externally_supervised_ai_monitor_does_not_spawn_a_second_learner(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder)/"specialists.db"
            with closing(sqlite3.connect(database)) as conn, conn:
                conn.execute("CREATE TABLE btc_specialist(id INTEGER PRIMARY KEY,monitoring INTEGER)")
                conn.execute("INSERT INTO btc_specialist VALUES(1,0)")
            alive_states = iter((True,False))
            with patch("btc_ai.publish"), patch("btc_ai.subprocess.Popen") as spawn:
                run_monitor(database, lambda *_: None, object(),
                            alive=lambda: next(alive_states), manage_learning=False)
            spawn.assert_not_called()
