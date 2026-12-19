import sqlite3
import time
import unittest
from contextlib import closing

from btc_market_stream import initialize as initialize_market_stream, normalize_message, persist_batch
import btc_paper_positions as paper
import btc_ai_tools


class PaperPositionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        # Use a temporary on-disk database because the stream writer owns its connection.
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.database = self.temp.name + "/market.db"
        self.now = time.time()
        with closing(sqlite3.connect(self.database)) as conn:
            initialize_market_stream(conn)
        seed = normalize_message({"type":"trades", "sy":"BTCUSD", "p":"100", "s":1,
            "t":int(self.now*1_000_000), "trade_id":"setup-snapshot"}, received_at=self.now)
        persist_batch(self.database, [{"_control":"connected", "at":self.now}, seed])
        self.market_event_id = seed["event_id"]

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def trade(self, price, identity, exchange_at=None):
        at = time.time()
        exchange_at = at if exchange_at is None else exchange_at
        event = normalize_message({"type": "trades", "sy": "BTCUSD", "p": str(price),
            "s": 1, "t": int(exchange_at * 1_000_000), "ts": int(at * 1_000_000), "id": identity},
            received_at=at)
        persist_batch(self.database, [event])
        return event["event_id"]

    def setup(self, side, entry, target, stop, decision_id):
        with closing(sqlite3.connect(self.database)) as conn, conn:
            paper.initialize(conn)
            position_id = paper.create_setup(conn, decision_id=decision_id, side=side,
                signal_at_utc=time.time(), planned_entry=entry, take_profit=target,
                stop_loss=stop, size_btc=0.01, modeled_costs_bps=10,
                cost_source="fixed test assumption", strategy_version="test-v1",
                model_version="test-model-v1", decision={"action": side},
                market_event_id=self.market_event_id)
            paper.transition(conn, position_id, "PENDING_ENTRY", idempotency_key=f"pending:{decision_id}",
                             payload={"reason":"test setup accepted"})
            conn.commit()
        return position_id

    def run_trade(self, price, name, position_id=None):
        event_id = self.trade(price, name)
        with closing(sqlite3.connect(self.database)) as conn, conn:
            return paper.current(conn, position_id), event_id

    def test_long_target_has_positive_gross_and_costs_are_applied_once(self):
        position_id = self.setup("LONG", 100, 110, 90, "long-win")
        self.run_trade(99, "long-entry", position_id)
        current, _ = self.run_trade(111, "long-target", position_id)
        self.assertEqual(current["position_id"], position_id)
        with closing(sqlite3.connect(self.database)) as conn, conn:
            closed = paper.current(conn, position_id)
            self.assertEqual(closed["state"], "POSITION_CLOSED")
            self.assertAlmostEqual(closed["gross_return_bps"], 10000 * (111/99 - 1))
            self.assertAlmostEqual(closed["net_return_bps"], closed["gross_return_bps"] - 10)
            self.assertEqual(closed["exit_reason"], "take_profit")
            report, references = btc_ai_tools.execute(conn, "get_strategy_performance", {})
            self.assertEqual(report["lifecycle_closed_trades"], 1)
            self.assertAlmostEqual(report["lifecycle_net_bps"], closed["net_return_bps"])
            self.assertIn("long-win", references)
            self.assertEqual(paper.verify_and_recover(conn)["verified_positions"], 1)

    def test_long_stop_is_a_net_loss_and_requires_market_event(self):
        position_id = self.setup("LONG", 100, 110, 90, "long-loss")
        self.run_trade(99, "long-entry-loss", position_id)
        current, _ = self.run_trade(89, "long-stop", position_id)
        self.assertEqual(current["state"], "POSITION_CLOSED")
        self.assertLess(current["gross_return_bps"], 0)
        self.assertAlmostEqual(current["net_return_bps"], current["gross_return_bps"] - 10)
        with closing(sqlite3.connect(self.database)) as conn, conn:
            with self.assertRaises(paper.PositionError):
                paper.transition(conn, position_id, "POSITION_CLOSED", idempotency_key="fake-close",
                    market_event_id="not-a-market-event", payload={"reason":"strategy_exit"})

    def test_short_target_and_stop_use_reversed_price_direction(self):
        win_id = self.setup("SHORT", 100, 90, 110, "short-win")
        self.run_trade(101, "short-entry", win_id)
        current, _ = self.run_trade(89, "short-target", win_id)
        self.assertEqual(current["state"], "POSITION_CLOSED")
        self.assertGreater(current["gross_return_bps"], 0)
        self.assertAlmostEqual(current["net_return_bps"], current["gross_return_bps"] - 10)

        loss_id = self.setup("SHORT", 100, 90, 110, "short-loss")
        self.run_trade(101, "short-entry-loss", loss_id)
        current, _ = self.run_trade(111, "short-stop", loss_id)
        self.assertEqual(current["state"], "POSITION_CLOSED")
        self.assertLess(current["gross_return_bps"], 0)
        with closing(sqlite3.connect(self.database)) as conn, conn:
            self.assertEqual(paper.current(conn, loss_id)["exit_reason"], "stop_loss")

    def test_invalid_direction_bracket_and_duplicate_decision_are_rejected(self):
        with closing(sqlite3.connect(self.database)) as conn, conn:
            paper.initialize(conn)
            with self.assertRaises(paper.PositionError):
                paper.create_setup(conn, decision_id="bad", side="LONG", signal_at_utc=time.time(),
                    planned_entry=100, take_profit=90, stop_loss=110, size_btc=.01,
                    modeled_costs_bps=10, cost_source="test", strategy_version="s1",
                    model_version="m1", decision={}, market_event_id=self.market_event_id)
            args = dict(decision_id="once", side="LONG", signal_at_utc=time.time(),
                planned_entry=100, take_profit=110, stop_loss=90, size_btc=.01,
                modeled_costs_bps=10, cost_source="test", strategy_version="s1",
                model_version="m1", decision={"action":"LONG"},
                market_event_id=self.market_event_id)
            ident = paper.create_setup(conn, **args)
            self.assertEqual(paper.create_setup(conn, **args), ident)
            with self.assertRaises(paper.PositionError):
                paper.create_setup(conn, **{**args, "decision": {"action":"SHORT"}})

    def test_entry_requires_fresh_persisted_market_evidence_and_respects_limit(self):
        position_id = self.setup("LONG", 100, 110, 90, "limit")
        event_id = self.trade(101, "worse-entry")
        with closing(sqlite3.connect(self.database)) as conn, conn:
            with self.assertRaises(paper.PositionError):
                paper.transition(conn, position_id, "POSITION_OPEN", idempotency_key="bad-entry",
                    market_event_id=event_id)
            self.assertEqual(paper.current(conn, position_id)["state"], "PENDING_ENTRY")

    def test_setup_requires_matching_direction_and_fresh_connected_market_evidence(self):
        with closing(sqlite3.connect(self.database)) as conn, conn:
            kwargs = dict(decision_id="guarded", side="LONG", signal_at_utc=time.time(),
                planned_entry=100, take_profit=110, stop_loss=90, size_btc=.01,
                modeled_costs_bps=10, cost_source="test", strategy_version="s1",
                model_version="m1", decision={"action":"SHORT"}, market_event_id=self.market_event_id)
            with self.assertRaisesRegex(paper.PositionError, "conflicts"):
                paper.create_setup(conn, **kwargs)
            kwargs["decision"] = {"action":"LONG"}
            conn.execute("UPDATE btc_market_stream_health SET state='disconnected'")
            with self.assertRaisesRegex(paper.PositionError, "connected BTC market stream"):
                paper.create_setup(conn, **kwargs)
            conn.execute("UPDATE btc_market_stream_health SET state='connected',last_event_received_utc=?",
                         (time.time()-60,))
            with self.assertRaisesRegex(paper.PositionError, "connected BTC market stream"):
                paper.create_setup(conn, **kwargs)
            conn.execute("UPDATE btc_market_stream_health SET last_event_received_utc=?", (time.time(),))
            conn.commit()
            stale = normalize_message({"type":"trades", "sy":"BTCUSD", "p":"100", "s":1,
                "t":int((time.time()-60)*1_000_000), "id":"stale-immutable-evidence"}, received_at=time.time())
            persist_batch(self.database, [stale])
            kwargs["market_event_id"] = stale["event_id"]
            with self.assertRaisesRegex(paper.PositionError, "fresh market evidence"):
                paper.create_setup(conn, **kwargs)
            self.assertEqual(conn.execute("SELECT count(*) FROM btc_paper_positions").fetchone()[0], 0)

    def test_stale_market_tick_is_persisted_but_cannot_enter_or_exit(self):
        position_id = self.setup("LONG", 100, 110, 90, "stale-tick")
        stale = normalize_message({"type":"trades", "sy":"BTCUSD", "p":"99", "s":1,
            "t":int((time.time()-90)*1_000_000), "id":"old"}, received_at=time.time()-90)
        self.assertEqual(persist_batch(self.database, [stale]), 1)
        with closing(sqlite3.connect(self.database)) as conn:
            self.assertEqual(paper.current(conn, position_id)["state"], "PENDING_ENTRY")
            self.assertEqual(conn.execute("SELECT count(*) FROM btc_market_events").fetchone()[0], 2)

    def test_late_arriving_older_tick_cannot_trigger_a_bracket_exit(self):
        position_id = self.setup("LONG", 100, 110, 90, "out-of-order-tick")
        base = time.time()
        self.trade(99, "ordered-entry", exchange_at=base)
        self.trade(99.5, "newer-observation", exchange_at=base + 2)
        self.trade(89, "late-stop-tick", exchange_at=base + 1)
        with closing(sqlite3.connect(self.database)) as conn:
            current = paper.current(conn, position_id)
            self.assertEqual(current["state"], "POSITION_MONITORING")
            self.assertIsNone(current["exit_price"])
            self.assertEqual(current["last_observed_price"], 99.5)

    def test_original_decision_and_lifecycle_events_are_append_only(self):
        position_id = self.setup("LONG", 100, 110, 90, "immutable")
        with closing(sqlite3.connect(self.database)) as conn:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE btc_paper_positions SET decision_json='{}' WHERE position_id=?",
                             (position_id,))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE btc_paper_position_events SET payload='{}' WHERE position_id=?",
                             (position_id,))

    def test_read_only_ai_tool_reports_durable_paper_position(self):
        position_id = self.setup("SHORT", 100, 90, 110, "tool-position")
        with closing(sqlite3.connect(self.database)) as conn:
            state, references = btc_ai_tools.execute(conn, "get_open_paper_position", {})
            self.assertTrue(state["available"])
            self.assertEqual(state["state"], "PENDING_ENTRY")
            self.assertEqual(state["position"]["position_id"], position_id)
            self.assertIn("never an exchange", state["limitation"])
            self.assertEqual(references, [position_id, self.market_event_id])

    def test_monitoring_reports_cost_adjusted_modeled_mark_and_data_gaps(self):
        position_id = self.setup("LONG", 100, 110, 90, "monitoring-mark")
        entry_event = self.trade(99, "monitoring-entry")
        with closing(sqlite3.connect(self.database)) as conn, conn:
            paper.monitor_trade(conn, entry_event)
            conn.commit()
            observation_event = self.trade(100, "monitoring-observation")
            paper.monitor_trade(conn, observation_event)
            conn.execute("INSERT INTO btc_market_stream_gaps(disconnected_at_utc,reason) VALUES (?,?)",
                         (time.time(), "test gap"))
            conn.commit()
            status = paper.monitoring_status(conn)
            self.assertEqual(status["stream"]["freshness"], "fresh")
            self.assertEqual(status["latest_trade"]["freshness"], "fresh")
            self.assertAlmostEqual(status["mark_to_market"]["gross_bps"], 10000*(100/99-1))
            self.assertAlmostEqual(status["mark_to_market"]["net_bps"], 10000*(100/99-1)-10)
            self.assertEqual(status["mark_to_market"]["freshness"], "fresh")
            self.assertEqual(status["market_gaps_since_entry"], 1)
            self.assertEqual(paper.current(conn, position_id)["state"], "POSITION_MONITORING")
            stale = paper.monitoring_status(conn, now=time.time()+60)
            self.assertEqual(stale["latest_trade"]["freshness"], "stale")
            self.assertEqual(stale["mark_to_market"]["freshness"], "stale")
            conn.commit()
            received = time.time()
            old_exchange_trade = normalize_message({"type":"trades", "sy":"BTCUSD", "p":"100.5", "s":1,
                "t":int((received-60)*1_000_000), "id":"old-exchange-time"}, received_at=received)
            persist_batch(self.database, [old_exchange_trade])
            delayed = paper.monitoring_status(conn)
            self.assertEqual(delayed["stream"]["freshness"], "fresh")
            self.assertEqual(delayed["latest_trade"]["freshness"], "stale")
            self.assertEqual(delayed["mark_to_market"]["freshness"], "stale")

    def test_open_position_tool_includes_mark_freshness_and_current_price_evidence(self):
        position_id = self.setup("SHORT", 100, 90, 110, "tool-monitoring")
        event_id = self.trade(101, "tool-monitoring-entry")
        with closing(sqlite3.connect(self.database)) as conn, conn:
            paper.monitor_trade(conn, event_id)
            conn.commit()
            state, references = btc_ai_tools.execute(conn, "get_open_paper_position", {})
            self.assertEqual(state["position"]["position_id"], position_id)
            self.assertEqual(state["monitoring"]["mark_to_market"]["freshness"], "fresh")
            self.assertIn(event_id, references)

    def test_recovery_clears_only_a_consistent_fail_closed_journal(self):
        self.setup("LONG", 100, 110, 90, "recoverable")
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.execute("UPDATE btc_paper_position_health SET state='blocked',error='fixture'")
            recovered = paper.verify_and_recover(conn)
            self.assertEqual(recovered["state"], "ready")
            self.assertEqual(recovered["verified_positions"], 1)

    def test_recovery_refuses_tampered_append_only_evidence(self):
        position_id = self.setup("LONG", 100, 110, 90, "tamper")
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.execute("DROP TRIGGER btc_paper_events_no_update")
            conn.execute("UPDATE btc_paper_position_events SET payload='{}' WHERE position_id=?",
                         (position_id,))
            conn.execute("UPDATE btc_paper_position_health SET state='blocked'")
            with self.assertRaises(paper.PositionError):
                paper.verify_and_recover(conn)
            self.assertEqual(conn.execute("SELECT state FROM btc_paper_position_health").fetchone()[0],
                             "blocked")


if __name__ == "__main__":
    unittest.main()
