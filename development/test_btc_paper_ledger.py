from contextlib import closing
import json
import sqlite3
import unittest

from btc_paper_ledger import consolidate
from btc_strategy_trials import experiment


class PaperLedgerTests(unittest.TestCase):
    def test_legacy_import_is_idempotent_and_preserves_unknown_values(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE btc_feedback(run,version,report)")
            report = {"name":"test","windows":[{"signal":100,"trade":{
                "entry":500,"exit":501,"side":1,"gross_bps":10,"outcome":"expiry"}}]}
            for run in ("one","two"):
                conn.execute("INSERT INTO btc_feedback VALUES (?,?,?)",
                             (run,"prospective-strategy-v1:0",json.dumps(report)))
            self.assertEqual(consolidate(conn),2)
            self.assertEqual(consolidate(conn),0)
            row=json.loads(conn.execute("SELECT evidence FROM btc_paper_ledger LIMIT 1").fetchone()[0])
            self.assertEqual(row["net_bps"],[-6,-14])
            self.assertIsNone(row["stop_loss"])
            self.assertIsNone(row["exit_timestamp"])

    def test_funding_aware_trial_import_keeps_history_but_skips_unpriced_windows(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE btc_feedback(run,version,report)")
            legacy = {"name":"legacy","windows":[{"signal":60,"trade":{
                "entry":100,"exit":101,"side":1,"gross_bps":100,"outcome":"target"}}]}
            current = {"name":"funding-aware","windows":[
                {"signal":120,"trade":{"entry":100,"exit":102,"side":1,
                    "gross_bps":200,"outcome":"target"}},
                {"signal":180,"trade":None,"funding_excluded":True}]}
            conn.executemany("INSERT INTO btc_feedback VALUES (?,?,?)",[
                ("run","prospective-strategy-v1:0",json.dumps(legacy)),
                ("run","prospective-strategy-v2:0",json.dumps(current))])
            self.assertEqual(consolidate(conn),2)
            rows=conn.execute("SELECT source_version,signal FROM btc_paper_ledger ORDER BY signal").fetchall()
            self.assertEqual(rows,[
                ("prospective-strategy-v1:0",60),
                ("prospective-strategy-v2:0",120)])

    def test_stop_wins_when_one_candle_hits_both_levels(self):
        candles=[(60*i,100,101,99,100,1) for i in range(20)]
        candles.extend([(1200,102,103,101,102,1),(1260,102,108,98,103,1)])
        trade=experiment(candles,("test",1,"breakout","open",1,2))
        self.assertEqual((trade["outcome"],trade["exit"],trade["exit_candle"]),("stop",100,1260))
        self.assertEqual((trade["stop"],trade["target"]),(100,106))

    def test_breakout_direction_and_bracket_returns_match_both_sides(self):
        cases = ((1,"target",400),(-1,"target",400),(1,"stop",-200),(-1,"stop",-200))
        for side, expected_outcome, expected_bps in cases:
            with self.subTest(side=side, outcome=expected_outcome):
                if side > 0:
                    history=[(60*i,98,99,97,98,1) for i in range(20)]
                    history.append((1200,100,101,99,100.5,1))
                else:
                    history=[(60*i,102,103,101,102,1) for i in range(20)]
                    history.append((1200,100,101,99,99.5,1))
                first=(1260,100,101,99,100,1)
                second=((1320,100,105,99,104,1) if expected_outcome=="target" and side>0 else
                        (1320,100,101,95,96,1) if expected_outcome=="target" else
                        (1320,100,101,97,98,1) if side>0 else
                        (1320,100,103,99,102,1))
                trade=experiment(history+[first,second],("test",1,"breakout","open",1,2))
                self.assertEqual((trade["side"],trade["outcome"]),(side,expected_outcome))
                self.assertAlmostEqual(trade["gross_bps"],expected_bps)
