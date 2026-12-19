from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest

from index_intelligence import explain, inspect


class IndexIntelligenceTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 1, 4, tzinfo=timezone.utc)
        self.snapshot = {"data_state": "LIVE", "exchange_time": self.now.isoformat(),
                         "expiry": "01DEC2026", "spot": 100, "strikes": [
            {"strike": 100, "call_bid": 10, "call_ask": 12, "call_ltp_change": 2,
             "put_bid": 11, "put_ask": 11.5, "put_oi_change": 50},
            {"strike": 101, "call_bid": 0, "call_ask": 3, "put_bid": 12, "put_ask": 10},
        ]}

    def test_ranks_both_sides_without_changing_decision(self):
        report = inspect(self.snapshot, self.now)
        self.assertEqual(report["contracts_checked"], 4)
        self.assertEqual(report["usable_quotes"], 2)
        self.assertEqual([row["side"] for row in report["watchlist"]], ["PE", "CE"])
        self.assertEqual(report["watchlist"][0]["oi_change"], 50)
        self.assertEqual(report["decision"], "NO TRADE")

    def test_future_stale_and_closed_suppress_oi_change(self):
        for now, state in ((self.now-timedelta(seconds=1), "LIVE"),
                           (self.now+timedelta(seconds=121), "LIVE"), (self.now, "MARKET_CLOSED")):
            with self.subTest(now=now, state=state):
                report = inspect(dict(self.snapshot, data_state=state), now)
                self.assertFalse(report["fresh"])
                self.assertIsNone(report["watchlist"][0]["oi_change"])

    def test_unavailable_chain_skips_provider(self):
        result = explain(lambda **_: self.fail("Called provider with no evidence"), "sensex", "Why?", inspect(None))
        self.assertIn("No verified option chain", result)

    def test_incomplete_model_output_is_rejected(self):
        gateway = lambda **_: SimpleNamespace(status="incomplete", output_text="truncated")
        with self.assertRaisesRegex(ValueError, "did not complete"):
            explain(gateway, "nifty", "Why?", inspect(self.snapshot, self.now))


class IndexOutcomeTest(unittest.TestCase):
    def test_observations_issue_then_score_once_without_using_stale_or_closed_quotes(self):
        from contextlib import contextmanager
        import sqlite3
        from index_options import IndexOptions

        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)

        @contextmanager
        def database():
            with conn:
                yield conn

        agent = IndexOptions(database)
        agent.install()
        start = datetime(2026,12,1,4,tzinfo=timezone.utc)

        def observe(minutes, spot, delay=5, state="LIVE"):
            at = start + timedelta(minutes=minutes)
            agent.record_observation(conn, "nifty", {
                "data_state": state, "exchange_time": at.isoformat(),
                "retrieved_at": (at+timedelta(seconds=delay)).isoformat(),
                "expiry": "01DEC2026", "spot": spot,
            })

        observe(0, 10000)
        observe(5, 10020)
        self.assertEqual(agent.evaluation("nifty")["pending"], 1)
        self.assertEqual(agent.evaluation("nifty")["scored"], 0)
        observe(20, 10060)
        observe(22, 5000, delay=150)
        observe(23, 5000, state="MARKET_CLOSED")
        self.assertEqual(agent.evaluation("nifty")["scored"], 0)
        observe(25, 10080)
        observe(25, 999)
        result = agent.evaluation("nifty")
        self.assertEqual(result["scored"], 1)
        self.assertEqual(result["momentum_accuracy"], 1)
        self.assertAlmostEqual(result["momentum_brier"], .2025)
        self.assertAlmostEqual(result["reversal_brier"], .3025)
        self.assertEqual(result["baseline_brier"], .25)


class PremiumSampleTest(unittest.TestCase):
    def test_pair_locks_at_issue_and_does_not_invent_a_missing_quote(self):
        from contextlib import contextmanager
        import sqlite3
        from index_options import IndexOptions
        with sqlite3.connect(":memory:") as conn:
            @contextmanager
            def db():
                yield conn
            agent=IndexOptions(db)
            agent.install()
            base=datetime(2026,12,4,4,tzinfo=timezone.utc)
            def observe(minute,spot,ce,pe,state="LIVE"):
                at=base+timedelta(minutes=minute)
                agent.record_observation(conn,"nifty",dict(data_state=state,
                    expiry="08DEC2026",spot=spot,exchange_time=at.isoformat(),retrieved_at=at.isoformat(),
                    strikes=[dict(strike=10000,call_volume=5,put_volume=5,call_ltp=ce,put_ltp=pe),
                             dict(strike=10100,call_volume=5,put_volume=5,call_ltp=5,put_ltp=5)]))
            observe(0,9999,10,12)
            observe(5,10001,10,12)
            self.assertEqual(agent.evaluation("nifty")["premium_sample"]["state"],"pending")
            observe(20,10101,80,80,"MARKET_CLOSED")
            observe(25,10101,15,None)
            observe(22,10001,2,2)
            pair=agent.evaluation("nifty")["premium_sample"]
            self.assertEqual((pair["state"],pair["strike"],pair["change_pct"]),
                             ("quotes incomplete",10000,[50,None]))
            self.assertEqual(conn.execute("SELECT count(*) FROM index_option_observations").fetchone()[0],3)
