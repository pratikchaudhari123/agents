from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from btc_strategy_trials import IST, funding_overlap, morning_report, results, step


class StrategyTrials(unittest.TestCase):
    def test_funding_window_is_conservatively_unpriced_at_boundaries(self):
        self.assertTrue(funding_overlap(28_740,28_800))
        self.assertTrue(funding_overlap(28_800,28_800))
        self.assertFalse(funding_overlap(28_801,28_920))
        with self.assertRaises(ValueError):
            funding_overlap(200,100)

    def test_funding_aware_trials_preserve_legacy_report_and_exclude_unpriced_window(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"journal.db"
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("CREATE TABLE btc_feedback(run,version,report,PRIMARY KEY(run,version))")
                conn.execute("INSERT INTO btc_feedback VALUES('run','prospective-strategy-v1:0','{}')")
                before_boundary = [(60*i,100,100.5,99.5,100,1) for i in range(457,478)]
                step(conn,"run",before_boundary,28680)
                report = json.loads(conn.execute("""SELECT report FROM btc_feedback
                    WHERE version='prospective-strategy-v2:0'""").fetchone()[0])
                self.assertEqual(report["funding_policy"].split()[0],"exclude")
                through_horizon = [(60*i,100,100.5,99.5,100,1) for i in range(457,495)]
                step(conn,"run",through_horizon,29700)
                saved = results(conn,"run")
                self.assertEqual(len(saved),2)
                funding_aware = next(item for item in saved
                                     if item["journal_version"].startswith("prospective-strategy-v2:"))
                self.assertTrue(funding_aware["windows"][0]["funding_excluded"])

    def test_reserved_windows_resume_and_do_not_overlap(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"journal.db"
            rows = [(60*i,i+100,i+100.5,i+99.5,i+100,1) for i in range(120)]
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("CREATE TABLE btc_feedback(run,version,report,PRIMARY KEY(run,version))")
                step(conn,"run",rows[:25],1500)
                step(conn,"run",rows[:45],2700)
                self.assertEqual(len(results(conn,"run")[0]["windows"]),3)
            with closing(sqlite3.connect(path)) as conn, conn:
                step(conn,"run",rows,7200)
                first = results(conn,"run")[0]
                self.assertEqual(first["state"],"verified")
                self.assertEqual(len(first["windows"]),12)
                self.assertEqual(first["windows"][1]["signal"]-first["windows"][0]["signal"],300)
                step(conn,"run",rows,7200)
                self.assertGreater(results(conn,"run")[1]["cursor"],first["cursor"])

    def test_report_only_written_after_threshold(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            now = datetime(2026,11,27,7,59,tzinfo=IST).timestamp()
            self.assertIsNone(morning_report(path,{},{"recorded_usd":0},{},now))
            report = morning_report(path,{},{"recorded_usd":0},{"last_at":"test"},now+60)
            self.assertIn("NO TRADE",report.read_text())
            self.assertIsNone(morning_report(path,{},{"recorded_usd":0},{},now+120))
