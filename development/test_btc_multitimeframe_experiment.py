import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

import btc_learning
from development import btc_multitimeframe_experiment as experiment


def candles(count=100):
    result = []
    price = 100.0
    for index in range(count):
        price *= 1 + ((index % 9) - 4) * .0001
        result.append((index * 60, price, price + .2, price - .2, price, 10 + index % 7))
    return result


class MultiTimeframeExperimentTests(unittest.TestCase):
    def test_context_features_are_finite_and_include_multiple_completed_horizons(self):
        values = experiment.multi_timeframe_features(candles()[:61])
        self.assertGreater(len(values), len(btc_learning.features(candles()[:16])))
        self.assertTrue(all(map(lambda value: value == value and abs(value) < float("inf"), values)))

    def test_candidate_samples_match_baseline_timestamps_and_use_decision_time_context(self):
        rows = candles()
        baseline = {row[0]: row for row in btc_learning.samples(rows, 2)}
        candidate = {row[0]: row for row in experiment._candidate_samples(rows, 2)}
        self.assertEqual(set(candidate), set(baseline) - set(list(baseline)[:45]))
        stamp = min(candidate)
        item = candidate[stamp]
        self.assertEqual(item[0], rows[60][0])
        self.assertEqual(item[3], int(rows[62][4] > rows[60][4]))
        self.assertEqual(item[4][15][0], stamp)

    def test_future_prices_cannot_change_features_at_the_decision_timestamp(self):
        rows = candles()
        before = list(experiment._candidate_samples(rows, 1))[0]
        decision_close = rows[60][4]
        rows[61] = (rows[61][0], decision_close * .49, decision_close * .51,
                    decision_close * .48, decision_close * .5, 1)
        after = list(experiment._candidate_samples(rows, 1))[0]
        self.assertEqual(before[2], after[2])
        self.assertNotEqual(before[3], after[3])

    def test_gapped_minute_history_is_not_used_for_multitimeframe_features(self):
        rows = candles(180)
        rows.pop(70)
        samples = list(experiment._candidate_samples(rows, 1))
        starts = {row[0] for row in samples}
        self.assertNotIn(rows[70][0], starts)
        self.assertNotIn(rows[100][0], starts)
        self.assertIn(rows[130][0], starts)

    def test_experiment_result_is_persisted_idempotently_in_existing_research_queue(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "jarvej.db"
            with closing(sqlite3.connect(database)) as conn, conn:
                conn.execute("""CREATE TABLE btc_improvement_queue(
                    id text primary key, created_at_utc real, updated_at_utc real,
                    state text, kind text, title text, hypothesis text, experiment text,
                    evidence_json text, params_json text, result_json text, error text,
                    dedupe_key text unique)""")
            report = {"state": "completed", "cutoff_utc": "2026-01-01T00:00:00+00:00",
                      "horizon_results": {"1": {"brier_improvement": .001}}}
            experiment._persist(database, report, "abc123", 1767225600)
            experiment._persist(database, report, "abc123", 1767225600)
            with closing(sqlite3.connect(database)) as conn, conn:
                row = conn.execute("SELECT kind,state,result_json FROM btc_improvement_queue").fetchone()
            self.assertEqual(row[:2], ("offline_research", "completed"))
            self.assertEqual(json.loads(row[2]), report)

    def test_dashboard_summary_exposes_accuracy_brier_and_costed_paper_result(self):
        paper = {"overall": {"net_bps": -12.5, "max_drawdown_bps": 12.5}}
        report = {"state": "completed", "horizon_results": {"1": {
            "state": "completed", "holdout_n": 250, "model_version": "candidate-v1",
            "baseline": {"model": "base", "accuracy": .52, "brier": .25,
                         "paper_performance": paper},
            "candidate": {"model": "multi", "accuracy": .54, "brier": .24,
                          "paper_performance": paper}}}}
        summary = experiment._dashboard_summary(report)
        self.assertEqual(summary["holdout_n"], 250)
        self.assertEqual(summary["candidate"]["model_brier"], .24)
        self.assertIn("accuracy 52.00%->54.00%", summary["promotion"]["reason"])
        self.assertIn("modeled net -12.50->-12.50 bps", summary["promotion"]["reason"])
        self.assertFalse(summary["promotion"]["promoted"])


if __name__ == "__main__":
    unittest.main()
