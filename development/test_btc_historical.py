import sqlite3
import sys
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import btc_historical as history
import btc_ai_tools as tools


class Cursor:
    def __init__(self, names, rows):
        self.description = [SimpleNamespace(name=name) for name in names]
        self.rows = rows

    def fetchall(self):
        return self.rows


class FakePostgres:
    def __init__(self, names, rows):
        self.cursor = Cursor(names, rows)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, query, params=()):
        self.calls.append((query, params))
        return self.cursor


class BtcHistoricalSourceTests(unittest.TestCase):
    def test_delta_candle_search_is_bounded_ordered_and_read_only(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "market.db"
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("""CREATE TABLE candles(symbol,resolution,time,datetime_utc,
                    open,high,low,close,volume)""")
                conn.executemany("INSERT INTO candles VALUES('BTCUSD','1m',?,?,100,102,99,101,3)", [
                    (stamp, f"1970-01-01T00:00:{stamp:02d}+00:00") for stamp in range(5)])
            with patch.object(history, "DELTA_DB", path):
                result, refs = history.search_candles("BTCUSD", "1m", 3, "1970-01-01T00:00:04+00:00")
            self.assertEqual([row["timestamp_utc"] for row in result["records"]], [
                "1970-01-01T00:00:01+00:00", "1970-01-01T00:00:02+00:00", "1970-01-01T00:00:03+00:00"])
            self.assertEqual(len(refs), 3)
            with closing(sqlite3.connect(path)) as conn, conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM candles").fetchone()[0], 5)

    def test_postgres_trade_search_is_instrument_scoped_and_forced_read_only(self):
        fake = FakePostgres(
            ("id", "symbol", "direction", "realized_pnl", "closed_at"),
            [(42, "BTCUSDT", "SHORT", 12.5, "2026-10-01T00:00:00+00:00")],
        )
        connect = SimpleNamespace(connect=lambda **kwargs: self._connect(fake, kwargs))
        with patch.dict(sys.modules, {"psycopg": connect}):
            result, refs = history.search_paper_trades("pratik_trading", "SHORT", "PROFIT", 3)
        self.assertTrue(result["available"])
        self.assertEqual(result["records"][0]["id"], 42)
        self.assertEqual(refs, ["pratik_trading.paper_trades:42"])
        query, params = fake.calls[0]
        self.assertIn("symbol='BTCUSDT'", query)
        self.assertIn("direction=%s", query)
        self.assertEqual(params, ["SHORT", 3])
        options = BtcHistoricalSourceTests.last_connect_options["options"]
        self.assertIn("default_transaction_read_only=on", options)
        self.assertIn("statement_timeout=2500", options)

    def test_postmortems_are_labelled_as_annotations_not_verified_causes(self):
        fake = FakePostgres(("trade_id", "outcome", "created_at"), [(42, "LOSS_SL", "2026-10-01")])
        with patch.dict(sys.modules, {"psycopg": SimpleNamespace(connect=lambda **_: fake)}):
            result, refs = history.search_postmortems(2)
        self.assertIn("not independently verified", result["limitation"])
        self.assertEqual(refs, ["pratik_trading.trade_postmortems:42"])
        self.assertIn("JOIN public.paper_trades", fake.calls[0][0])

    def test_empty_liquidation_source_is_reported_unavailable(self):
        fake = FakePostgres(("id", "symbol", "exchange"), [])
        with patch.dict(sys.modules, {"psycopg": SimpleNamespace(connect=lambda **_: fake)}):
            result, refs = history.search_market_series("liquidations", 5)
        self.assertFalse(result["available"])
        self.assertEqual(result["rows_returned"], 0)
        self.assertEqual(refs, [])

    def test_delta_open_interest_is_a_separate_time_series_not_price_data(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "market.db"
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("""CREATE TABLE oi(symbol TEXT,time INTEGER,datetime_utc TEXT,
                    open REAL,high REAL,low REAL,close REAL,volume REAL)""")
                conn.execute("INSERT INTO oi VALUES('OI:BTCUSD',300,'1970-01-01T00:05:00Z',9,10,8,9.5,0)")
            with patch.object(history, "DELTA_DB", path):
                result, refs = history.search_market_series("delta_open_interest", 5)
        self.assertEqual(result["series"], "5m open-interest candles")
        self.assertEqual(result["records"][0]["symbol"], "OI:BTCUSD")
        self.assertIn("not BTC price OHLC", result["limitation"])
        self.assertEqual(refs, ["BTC_TRADING_DATA.oi:300"])

    def test_binance_buy_prediction_is_normalized_to_long_not_mislabeled(self):
        names = ("id", "symbol", "timeframe", "source_direction", "entry", "stop_loss", "take_profit",
                 "confidence", "risk_reward", "ai_reasoning", "created_at")
        fake = FakePostgres(names, [(9, "BTCUSDT", "5m", "buy", 100, 99, 102, 0.7, 2, "test", None)])
        with patch.dict(sys.modules, {"psycopg": SimpleNamespace(connect=lambda **_: fake)}):
            result, refs = history.search_predictions("krishna_ai_trader", "LONG", 3)
        self.assertEqual(fake.calls[0][1], ["buy", 3])
        self.assertEqual(result["records"][0]["direction"], "LONG")
        self.assertEqual(refs, ["krishna_ai_trader.signals:9"])

    def test_memory_search_uses_allowlisted_local_tables_and_returns_bounded_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "memory.db"
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("CREATE TABLE memories(memory_id TEXT,title TEXT,content TEXT,importance INTEGER)")
                conn.execute("CREATE TABLE chatgpt_knowledge(memory_id TEXT,title TEXT,content TEXT,importance INTEGER)")
                conn.execute("INSERT INTO memories VALUES('m1','BTC stop lesson','Avoid late BTC entries sk-1234567890123456789012345678',5)")
                conn.execute("INSERT INTO chatgpt_knowledge VALUES('k1','Other','Unrelated',1)")
            with patch.object(history, "MEMORY_DB", path):
                result, refs = history.search_memory("BTC stop", 3)
        self.assertEqual(result["rows_returned"], 1)
        self.assertEqual(result["records"][0]["excerpt"], "Avoid late BTC entries [REDACTED_API_KEY]")
        self.assertEqual(refs, ["krishna_jarvis.memories:m1"])

    def test_legacy_project_predictions_keep_randomized_outcomes_out_of_training_and_pnl(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "signals.json").write_text(json.dumps([
                {"id":"s1","symbol":"BTC/USDT","timestamp":"2026-06-27T00:00:00Z",
                 "side":"SELL","expectedDirection":"DOWN","entryPrice":100,"stopLoss":105,
                 "takeProfit":90,"evaluated":True,"aiExplanation":"must not be returned"},
                {"id":"s2","symbol":"BTC/USDT","timestamp":"2026-06-27T00:01:00Z",
                 "side":"HOLD","expectedDirection":"SIDEWAYS","evaluated":True}]), encoding="utf-8")
            (path / "outcomes.json").write_text(json.dumps([
                {"id":"o1","signalId":"s1","directionCorrect":True,"actualClose":90,
                 "riskRewardOutcome":"PROFIT_TARGET_HIT","timestamp":"2026-06-27T00:00:01Z"}]), encoding="utf-8")
            with patch.object(history, "JARVEJ_ARCHIVE_DATA", path):
                result, refs = history.search_legacy_project_predictions("SELL", 5)
                catalog = history._legacy_project_archive_catalog()
        self.assertEqual(result["rows_returned"], 1)
        self.assertEqual(result["records"][0]["recorded_outcome"]["direction_correct"], True)
        self.assertNotIn("aiExplanation", result["records"][0])
        self.assertIn("Math.random()", result["limitation"])
        self.assertEqual(refs, ["jarvej_archive.signals:s1", "jarvej_archive.outcomes:o1"])
        self.assertFalse(catalog["outcomes"]["eligible_for_training_or_pnl"])
        self.assertEqual(catalog["outcomes"]["linked_to_signal"], 1)

    def test_legacy_archive_catalog_reports_candle_quarantine_and_filtered_ticks(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "signals.json").write_text("[]", encoding="utf-8")
            (path / "outcomes.json").write_text("[]", encoding="utf-8")
            (path / "feedback.json").write_text("[]", encoding="utf-8")
            (path / "learning_reports.json").write_text("[]", encoding="utf-8")
            (path / "candles.jsonl").write_text(json.dumps({"time":"2026-06-27T00:00:00Z","close":100})+"\n", encoding="utf-8")
            (path / "ticks.jsonl").write_text(json.dumps({"timestamp":1782518400000,"symbol":"BTC/USDT","price":100})+"\n", encoding="utf-8")
            with patch.object(history, "JARVEJ_ARCHIVE_DATA", path):
                result = history._legacy_project_archive_catalog()
        self.assertIn("QUARANTINED", result["candles"]["quality"])
        self.assertIn("filtered archive", result["ticks"]["quality"])
        self.assertEqual(result["ticks"]["symbols"], {"BTC/USDT":1})

    def test_gemini_knowledge_mirror_is_hash_verified_and_trade_ids_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as folder:
            gemini = Path(folder) / "gemini.db"
            sandbox = Path(folder) / "sandbox.db"
            for path, trade_ids in ((gemini, ("t1", "t2")), (sandbox, ("t1", "t2", "t3"))):
                with closing(sqlite3.connect(path)) as conn, conn:
                    conn.execute("CREATE TABLE chatgpt_knowledge(memory_id TEXT,title TEXT,content TEXT,importance INTEGER)")
                    conn.execute("INSERT INTO chatgpt_knowledge VALUES('m1','BTC lesson','content stays private',5)")
                    conn.execute("CREATE TABLE paper_trades_tracker(trade_id TEXT,instrument TEXT)")
                    conn.executemany("INSERT INTO paper_trades_tracker VALUES(?,?)",
                                     [(ident, "BTC/USD (Delta)") for ident in trade_ids])
                    conn.execute("CREATE TABLE market_candles(symbol TEXT,timeframe TEXT,timestamp INTEGER)")
                    conn.execute("INSERT INTO market_candles VALUES('BTC/USDT','1m',1)")
            with patch.object(history, "GEMINI_MEMORY_DB", gemini), patch.object(history, "MEMORY_DB", sandbox):
                result = history._memory_mirror_catalog()
        self.assertTrue(result["knowledge_mirror"]["identical_to_sandbox"])
        self.assertEqual(result["paper_trades_tracker"]["trade_ids_shared_with_sandbox"], 2)
        self.assertEqual(result["paper_trades_tracker"]["trade_ids_unique_to_gemini"], 0)
        self.assertNotIn("content stays private", json.dumps(result))
        self.assertFalse(result["market_candles"][0]["eligible_for_training"])

    def test_archived_prediction_tool_is_schema_validated_and_bounded(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "signals.json").write_text(json.dumps([{"id":"one","side":"HOLD","timestamp":"2026-06-27T00:00:00Z"}]), encoding="utf-8")
            (path / "outcomes.json").write_text("[]", encoding="utf-8")
            with patch.object(history, "JARVEJ_ARCHIVE_DATA", path):
                conn = sqlite3.connect(":memory:")
                try:
                    result, _ = tools.execute(conn, "search_legacy_project_predictions",
                        {"side":"ALL","limit":1})
                finally:
                    conn.close()
        self.assertEqual(result["rows_returned"], 1)
        with self.assertRaises(ValueError):
            tools.validate_args("search_legacy_project_predictions", {"side":"ALL","limit":99})

    def test_iso_cutoff_requires_timezone(self):
        with self.assertRaises(ValueError):
            history.search_candles("BTCUSDT", "1m", 5, "2026-10-01T00:00:00")
        with self.assertRaises(ValueError):
            tools.validate_args("search_historical_paper_trades", {"side": "LONG", "outcome": "WIN", "limit": 2})

    @staticmethod
    def _connect(fake, kwargs):
        BtcHistoricalSourceTests.last_connect_options = kwargs
        return fake


if __name__ == "__main__":
    unittest.main()
