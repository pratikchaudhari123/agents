import json
import sqlite3
import unittest
from types import SimpleNamespace

import btc_ai_tools as tools


class BtcResearchToolTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        tools.initialize(self.conn)
        self.conn.execute("CREATE TABLE btc_minute_bars(t INTEGER PRIMARY KEY,o REAL,h REAL,l REAL,c REAL,v REAL)")
        self.conn.execute("CREATE TABLE btc_minute_conflicts(t INTEGER PRIMARY KEY)")
        self.conn.execute("""CREATE TABLE btc_learning_predictions(
            run TEXT,candle INTEGER,horizon INTEGER,probability REAL,benchmark REAL,actual INTEGER,
            realized_bps REAL,action TEXT,model_version TEXT)""")
        self.conn.execute("""CREATE TABLE btc_prediction_outcomes(
            run TEXT,candle INTEGER,horizon INTEGER,verified_at_utc REAL,actual INTEGER,
            realized_bps REAL,market_evidence_sha256 TEXT)""")
        self.conn.execute("""CREATE TABLE btc_market_events(
            event_id TEXT,channel TEXT,instrument TEXT,exchange_time_us INTEGER,received_at_utc_us INTEGER,
            last_price REAL,mark_price REAL,index_price REAL,bid_price REAL,ask_price REAL,spread REAL,
            funding_rate REAL,open_interest REAL,trade_size REAL,buyer_role TEXT,payload TEXT)""")
        for t in range(0, 120 * 60, 60):
            p = 100 + t / 60
            self.conn.execute("INSERT INTO btc_minute_bars VALUES (?,?,?,?,?,?)", (t, p, p+2, p-1, p+1, 3))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_aggregates_only_complete_candles_and_checks_schema(self):
        data, _ = tools.execute(self.conn, "get_multi_timeframe_candles",
                                {"timeframe": "5m", "limit": 5}, now=7200)
        self.assertEqual(len(data["candles"]), 5)
        self.assertEqual(data["candles"][-1]["open"], 215)
        with self.assertRaises(ValueError):
            tools.validate_args("get_multi_timeframe_candles", {"timeframe": "5m", "limit": 999})
        self.conn.execute("INSERT INTO btc_minute_conflicts VALUES (6900)")
        data, _ = tools.execute(self.conn, "get_multi_timeframe_candles",
                                {"timeframe": "5m", "limit": 5}, now=7200)
        self.assertEqual(data["candles"][-1]["timestamp_utc"], "1970-01-01T01:50:00+00:00")
        self.assertGreater(data["quality"][0]["excluded_incomplete_or_conflicted_buckets"], 0)

    def test_ten_minute_technical_indicators_are_exposed_and_aggregated(self):
        self.conn.executemany("INSERT INTO btc_minute_bars VALUES (?,?,?,?,?,?)",
            [(t*60, 220+t, 222+t, 219+t, 221+t, 3) for t in range(120,150)])
        data, _ = tools.execute(self.conn, "get_technical_indicators",
                                {"timeframe":"10m"}, now=150*60)
        self.assertTrue(data["available"])
        self.assertEqual(data["sample"], 15)

    def test_memory_distinguishes_directional_mistakes_from_abstentions(self):
        rows = [("r", 100, 1, .8, .5, 0, -12, "LONG", "m1"),
                ("r", 200, 1, .5, .5, 1, None, "NO TRADE", "m1"),
                ("r", 300, 1, .2, .5, 0, 4, "SHORT", "m1")]
        self.conn.executemany("INSERT INTO btc_learning_predictions VALUES (?,?,?,?,?,?,?,?,?)", rows)
        self.conn.commit()
        mistakes, _ = tools.execute(self.conn, "search_personal_memory", {"kind": "mistakes", "horizon": 1})
        profitable, _ = tools.execute(self.conn, "search_personal_memory", {"kind": "profitable", "horizon": 1})
        self.assertEqual([r["action"] for r in mistakes["records"]], ["LONG"])
        self.assertEqual([r["action"] for r in profitable["records"]], ["SHORT"])
        self.assertEqual(mistakes["matching_records"], 1)
        self.assertEqual(profitable["matching_records"], 1)

    def test_rare_profitable_memory_is_searched_beyond_the_newest_200_rows(self):
        rows = [("r", 100, 1, .8, .5, 1, 6, "LONG", "old-model")]
        rows.extend(("r", t, 1, .2, .5, 0, -3, "SHORT", "new-model")
                    for t in range(200, 20200, 100))
        self.conn.executemany("INSERT INTO btc_learning_predictions VALUES (?,?,?,?,?,?,?,?,?)", rows)
        self.conn.commit()
        profitable, _ = tools.execute(self.conn, "get_profitable_experiences",
                                       {"horizon": 1})
        self.assertEqual(profitable["matching_records"], 1)
        self.assertEqual(profitable["records"][0]["candle_utc"], "1970-01-01T00:01:40+00:00")
        self.assertEqual(profitable["records"][0]["action"], "LONG")

    def test_live_market_tools_return_persisted_evidence_and_freshness(self):
        now = 2000
        now_us = now * 1_000_000
        self.conn.executemany("""INSERT INTO btc_market_events VALUES
            (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", [
            ("ticker-1", "ticker", "BTCUSD", None, now_us-1_000_000, None, 101.0, 100.5,
             100.0, 101.0, 1.0, None, 500.0, None, None, "{}"),
            ("mark-1", "mark_price", "MARK:BTCUSD", None, now_us-250_000, None, 102.0, None,
             None, None, None, None, None, None, None, '{"p":"102"}'),
            ("trade-1", "trades", "BTCUSD", now_us-500_000, now_us-400_000, 100.8, None, None,
             None, None, None, None, None, 2.0, "m", "{}"),
            ("fund-1", "funding_rate", "BTCUSD", None, now_us-2_000_000, None, None, None,
             None, None, None, 0.001, None, None, None, json.dumps({"fi": 28800, "nfr": now_us+1}))])
        self.conn.execute("""CREATE TABLE btc_market_orderbook_state(
            instrument TEXT,sequence INTEGER,asks_json TEXT,bids_json TEXT,checksum INTEGER,
            valid INTEGER,reason TEXT,updated_at_utc REAL)""")
        self.conn.execute("INSERT INTO btc_market_orderbook_state VALUES(?,?,?,?,?,?,?,?)",
                          ("BTCUSD", 7, json.dumps({"101":"2"}), json.dumps({"100":"3"}),
                           1234, 1, None, now-3))
        price, refs = tools.execute(self.conn, "get_live_btc_price", {}, now=now)
        self.assertEqual(price["trade_price"], 100.8)
        self.assertEqual(price["trade"]["freshness"], "fresh")
        self.assertEqual(price["mark_price"], 102.0)
        self.assertEqual(price["mark"]["freshness"], "fresh")
        self.assertEqual(refs, ["trade-1", "mark-1"])
        snapshot, snapshot_refs = tools.execute(self.conn, "get_market_snapshot", {}, now=now)
        self.assertEqual(snapshot["mark_price"], 102.0)
        self.assertEqual(snapshot_refs, ["ticker-1", "mark-1"])
        trades, _ = tools.execute(self.conn, "get_market_trades", {"limit": 5}, now=now)
        self.assertEqual(trades["trades"][0]["buyer_role"], "m")
        book, _ = tools.execute(self.conn, "get_order_book", {}, now=now)
        self.assertTrue(book["valid"])
        self.assertEqual(book["sequence"], 7)
        funding, _ = tools.execute(self.conn, "get_funding_rate", {}, now=now)
        self.assertEqual((funding["value"], funding["funding_interval_seconds"]), (0.001, 28800))
        interest, _ = tools.execute(self.conn, "get_open_interest", {}, now=now)
        self.assertEqual(interest["value"], 500)
        position, _ = tools.execute(self.conn, "get_open_paper_position", {}, now=now)
        self.assertTrue(position["available"])
        self.assertEqual(position["state"], "no_open_position")

    def test_memory_aliases_and_health_tools_are_schema_checked(self):
        with self.assertRaises(ValueError):
            tools.validate_args("get_market_trades", {"limit": True})
        missing, _ = tools.execute(self.conn, "get_previous_mistakes", {"horizon": 1})
        self.assertEqual(missing["records"], [])
        health, _ = tools.execute(self.conn, "get_agent_health", {}, now=7200)
        self.assertIn("checked_at_utc", health)
        self.assertEqual(health["paper_position_journal"]["state"], "ready")

    def test_model_selected_tool_call_is_journaled_before_followup(self):
        tools.initialize(self.conn)
        output = SimpleNamespace(type="function_call", call_id="c1", name="get_data_quality",
                                 arguments="{}", model_dump=lambda **_: {
                                     "type": "function_call", "call_id": "c1", "name": "get_data_quality",
                                     "arguments": "{}"})
        final = SimpleNamespace(type="message", model_dump=lambda **_: {"type": "message", "content": []})
        def response(items, ident, input_tokens, output_tokens, cached):
            usage = SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens,
                                    input_tokens_details=SimpleNamespace(cached_tokens=cached))
            return SimpleNamespace(output=items, output_text='{"ok":true}', usage=usage,
                                   id=ident, model="gpt-4.1-mini")
        class Gateway:
            def __init__(self):
                self.calls = []
            def model_request(self, **kwargs):
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    return response([output], "resp1", 10, 2, 1)
                self.assert_journal()
                self_outer.assertIn("function_call_output", json.dumps(kwargs["payload"]))
                return response([final], "resp2", 20, 3, 2)
            def rates(self):
                return 1, 2, .5
            def assert_journal(self):
                self_outer.assertEqual(self_outer.conn.execute(
                    "SELECT tool_name FROM btc_ai_tool_calls").fetchone()[0], "get_data_quality")
        self_outer = self
        gateway = Gateway()
        response, usage = tools.run_advisory(self.conn, gateway, "research only", "{}", {"type": "json_schema"}, 7200)
        self.assertEqual(response.output_text, '{"ok":true}')
        self.assertEqual(len(gateway.calls), 2)
        self.assertEqual((usage["requests"], usage["input"], usage["output"], usage["cached"]), (2, 30, 5, 3))
        self.assertAlmostEqual(usage["usd"], 38.5e-6)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM btc_ai_assessment_requests").fetchone()[0], 2)
        self.assertNotIn("api_key", json.dumps(gateway.calls[0]["tools"]))


if __name__ == "__main__":
    unittest.main()
