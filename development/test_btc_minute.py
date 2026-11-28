from contextlib import closing
import sqlite3
import unittest

from btc_minute import advance, history_start, initialize


class MinuteResearchTest(unittest.TestCase):
    def test_forecasts_precede_outcomes_and_incomplete_candles_are_excluded(self):
        model = {"weights": [1, 0, 0, 0, 0, 0], "mean": [0] * 5, "scale": [1] * 5}
        with closing(sqlite3.connect(":memory:")) as conn, conn:
            initialize(conn)

            def bar(t):
                p = 60000 + t / 60
                return {"time": t, "open": p, "high": p+1, "low": p-1, "close": p, "volume": 25}

            first = advance(conn, [bar(t) for t in range(60, 1021, 60)], 1020, "fixture", model)
            self.assertEqual(first["paper_scored"], 0)
            self.assertIsNone(first["paper_accuracy"])
            self.assertIsNone(conn.execute("SELECT t FROM btc_minute_bars WHERE t=1020").fetchone())
            advance(conn, [bar(t) for t in range(60, 1021, 60)], 1020, "fixture", model)
            self.assertEqual(conn.execute("SELECT count(*) FROM btc_minute_paper").fetchone()[0], 1)
            actual = advance(conn, [bar(t) for t in range(1020, 1321, 60)], 1320, "fixture", model)
            self.assertEqual(actual["paper_scored"], 1)
            self.assertEqual(actual["paper_accuracy"], 1)
            self.assertFalse(actual["qualified"])
            self.assertEqual(conn.execute("SELECT count(*) FROM btc_minute_market_events").fetchone()[0], 21)

    def test_missing_candles_are_journaled_and_resolved_idempotently(self):
        model = {"weights": [1, 0, 0, 0, 0, 0], "mean": [0] * 5, "scale": [1] * 5}
        def bar(t):
            return {"time": t, "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1}
        with closing(sqlite3.connect(":memory:")) as conn, conn:
            initialize(conn)
            advance(conn, [bar(60), bar(180), bar(240)], 300, "fixture", model, 60)
            self.assertEqual(conn.execute("SELECT t FROM btc_minute_missing WHERE resolved_at_utc IS NULL").fetchall(), [(120,)])
            recovered = advance(conn, [bar(60), bar(120), bar(180), bar(240)], 300, "fixture", model, 60)
            self.assertEqual(recovered["data_quality"]["unresolved_missing_minutes"], 0)
            self.assertIsNotNone(conn.execute("SELECT resolved_at_utc FROM btc_minute_missing WHERE t=120").fetchone()[0])
            self.assertEqual(conn.execute("SELECT count(*) FROM btc_minute_market_events").fetchone()[0], 4)

    def test_recovery_fetch_window_is_bounded_by_exchange_limit(self):
        with closing(sqlite3.connect(":memory:")) as conn, conn:
            initialize(conn)
            conn.execute("INSERT INTO btc_minute_bars VALUES (60,100,101,99,100,1)")
            start = history_start(conn, 200000)
            self.assertEqual((200000-start)//60, 1800)

    def test_revised_candle_is_preserved_as_conflict_and_blocks_new_forecast(self):
        model = {"weights": [1, 0, 0, 0, 0, 0], "mean": [0] * 5, "scale": [1] * 5}
        def bar(t, close=None):
            price = 100 if close is None else close
            return {"time": t, "open": price, "high": price+1, "low": price-1, "close": price, "volume": 1}
        with closing(sqlite3.connect(":memory:")) as conn, conn:
            initialize(conn)
            advance(conn, [bar(t) for t in range(60, 1021, 60)], 1020, "fixture", model)
            revised = advance(conn, [bar(t) for t in range(60, 1021, 60) if t != 960]+[bar(960, 101)],
                              1020, "fixture", model)
            self.assertEqual(revised["state"], "conflicted")
            self.assertEqual(revised["data_quality"]["conflicting_recent_minutes"], 1)
            self.assertEqual(conn.execute("SELECT c FROM btc_minute_bars WHERE t=960").fetchone()[0], 100)
            self.assertEqual(conn.execute("SELECT count(*) FROM btc_minute_paper").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
