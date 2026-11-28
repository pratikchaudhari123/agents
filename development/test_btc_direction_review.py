import unittest
import sqlite3
from unittest.mock import patch

import btc_learning
from btc_direction_review import aggregate, examples, _purged_folds, evaluate_frame, persist


def candle(index, close=100.0, volume=10.0):
    return (index * 60, close, close + 0.1, close - 0.1, close, volume)


class ThreeStateDirectionReviewTests(unittest.TestCase):
    def test_aggregate_omits_incomplete_timeframe_candles(self):
        rows = [candle(index) for index in range(8) if index != 1]
        grouped = aggregate(rows, 3)
        self.assertEqual([row[0] for row in grouped], [180])
        self.assertEqual(grouped[0][1], 100)
        self.assertEqual(grouped[0][4], 100)

    def test_labels_are_cost_aware_down_sideways_and_up(self):
        def sample(future_close):
            rows = [candle(index) for index in range(16)] + [candle(16, future_close)]
            return examples(rows, 1)[0]

        self.assertEqual(sample(99.0)["label"], 0)
        self.assertEqual(sample(100.05)["label"], 1)
        self.assertEqual(sample(101.0)["label"], 2)
        self.assertEqual(sample(100.05)["sideways_band_bps"], 16.0)

    def test_decision_and_label_availability_timestamps_are_after_candle_close(self):
        rows = [candle(index) for index in range(17)]
        record = examples(rows, 1)[0]
        self.assertEqual(record["issued_at"], rows[15][0] + 60)
        self.assertEqual(record["outcome_at"], rows[16][0])
        self.assertEqual(record["label_available_at"], rows[16][0] + 60)

    def test_evaluation_emits_shadow_probabilities_only_after_holdout_scoring(self):
        rows = []
        price = 100.0
        changes = (0.003, -0.003, 0.0, 0.0)
        for index in range(1200):
            if index:
                price *= 1 + changes[index % len(changes)]
            rows.append((index * 60, price, price * 1.001, price * .999, price, 10.0))

        fake_metrics = lambda model, block, prior: {"samples":len(block), "balanced_accuracy":.4,
            "multiclass_brier":.7,"baseline_brier":.8}
        with patch("btc_direction_review._model", return_value=object()), \
                patch("btc_direction_review._metrics", side_effect=fake_metrics), \
                patch("btc_direction_review._probabilities", return_value=[[.2,.5,.3]]):
            report = evaluate_frame(rows, 1)
        self.assertEqual(report["state"], "shadow evaluation only")
        self.assertEqual(report["current_forecast"]["probabilities"],
                         {"DOWN":.2,"SIDEWAYS":.5,"UP":.3})
        self.assertIn("not a trading signal", report["current_forecast"]["model_scope"])
        self.assertTrue(all(fold["training_outcomes_end_before_validation"]
                            for fold in report["walk_forward_folds"]))

    def test_walk_forward_folds_purge_labels_not_yet_observable(self):
        rows = []
        for index in range(1000):
            issued = index * 60
            rows.append({"issued_at": issued, "outcome_at": issued + 60,
                         "label_available_at": issued + 120,
                         "features": [float(index % 7)] * 8, "label": index % 3})
        folds = _purged_folds(rows)
        self.assertGreaterEqual(len(folds), 2)
        for training, _, boundary in folds:
            self.assertLess(max(row["label_available_at"] for row in training), boundary)

    def test_persisted_daily_review_is_idempotent_and_append_only(self):
        conn = sqlite3.connect(":memory:")
        rows = [candle(index) for index in range(20)]
        try:
            with patch("btc_direction_review.review", return_value={"state":"shadow evaluation"}) as review:
                first = persist(conn, "run-a", rows, now=5000)
                again = persist(conn, "run-b", rows, now=5001)
            self.assertEqual(first["learning_run"], "run-a")
            self.assertEqual(again, first)
            self.assertEqual(review.call_count, 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM btc_direction_reviews").fetchone()[0], 1)
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE btc_direction_reviews SET report='{}'")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM btc_direction_reviews")
        finally:
            conn.close()

    def test_learning_dashboard_report_includes_latest_persisted_direction_review(self):
        conn = sqlite3.connect(":memory:")
        try:
            btc_learning.journal(conn)
            conn.execute("""INSERT INTO btc_direction_reviews
                (learning_run,created_at_utc,as_of_utc,dataset_sha256,report)
                VALUES ('run-x',1,1,'digest',?)""", ('{"state":"shadow evaluation"}',))
            captured = {}
            with patch("btc_learning.atomic_json", side_effect=lambda path, value: captured.update(value)):
                btc_learning.publish(conn, state="test")
            self.assertEqual(captured["direction_review"]["state"], "shadow evaluation")
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
