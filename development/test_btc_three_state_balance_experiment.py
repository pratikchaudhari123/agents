from contextlib import closing
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import btc_autonomy
from development import btc_three_state_balance_experiment as experiment


def example(index, label=None):
    return {"issued_at": index * 600, "label_available_at": index * 600 + 600,
        "label": index % 3 if label is None else label, "features": [float(index % 5)] * 8}


def metrics(accuracy=.5, predicted=None):
    predicted = predicted or {"DOWN": 100, "SIDEWAYS": 800, "UP": 100}
    return {"samples": 1000, "balanced_accuracy": accuracy, "multiclass_brier": .4,
        "log_loss": .8, "class_counts": {"DOWN": 100, "SIDEWAYS": 800, "UP": 100},
        "predicted_class_counts": predicted,
        "confusion_matrix_rows_actual_down_sideways_up": [[50, 50, 0], [250, 550, 0], [50, 50, 0]]}


class ThreeStateBalanceExperimentTests(unittest.TestCase):
    def test_split_purges_labels_that_mature_at_holdout_boundary(self):
        rows = [example(index) for index in range(300)]
        development, holdout, boundary = experiment.split_examples(rows)
        self.assertTrue(development)
        self.assertTrue(holdout)
        self.assertEqual(boundary, rows[240]["issued_at"])
        self.assertLess(max(row["label_available_at"] for row in development), boundary)
        self.assertGreaterEqual(min(row["issued_at"] for row in holdout), boundary)

    def test_metrics_report_class_recall_and_directional_alert_coverage(self):
        result = experiment._summary(metrics(predicted={"DOWN": 350, "SIDEWAYS": 650, "UP": 0}))
        self.assertEqual(result["class_recalls"], {"DOWN": .5, "SIDEWAYS": .6875, "UP": 0.0})
        self.assertEqual(result["directional_prediction_fraction"], .35)
        self.assertEqual(result["actual_directional_fraction"], .2)

    def test_frame_comparison_uses_same_purged_folds_and_keeps_candidate_shadow_only(self):
        rows = [example(index) for index in range(300)]
        folds = [(rows[:199], rows[200:220], rows[200]["issued_at"]),
                 (rows[:219], rows[220:239], rows[220]["issued_at"])]
        fit_weights = []

        def fit(_rows, weight):
            fit_weights.append(weight)
            return weight

        def metric(model, block, _prior):
            baseline_accuracy = .40 if model is None else .60
            return {**metrics(baseline_accuracy), "samples": len(block),
                "multiclass_brier": .2 if model is None else .5,
                "log_loss": .4 if model is None else 1.0}

        with patch.object(experiment, "examples", return_value=rows), \
             patch.object(experiment, "_purged_folds", return_value=folds), \
             patch.object(experiment, "_fit", side_effect=fit), \
             patch.object(experiment, "_metrics", side_effect=metric):
            report = experiment.evaluate_frame([], "1m", 1)

        self.assertEqual(report["state"], "completed")
        self.assertEqual([fold["training_labels_end_before_validation"] for fold in report["walk_forward_folds"]],
                         [True, True])
        self.assertEqual(fit_weights, [None, "balanced", None, "balanced", None, "balanced"])
        self.assertGreater(report["candidate"]["balanced_accuracy"], report["baseline"]["balanced_accuracy"])
        self.assertGreater(report["candidate"]["brier"], report["baseline"]["brier"])
        self.assertFalse(report["promotion"]["promoted"])

    def test_research_result_persists_idempotently_in_existing_queue(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "jarvej.db"
            with closing(sqlite3.connect(database)) as conn:
                btc_autonomy.initialize(conn, now=1000)
            report = {"dataset_sha256": "abc123", "as_of_utc": 1760000000,
                "experiment": experiment.EXPERIMENT, "state": "completed"}
            experiment._persist(database, report)
            experiment._persist(database, report)
            with closing(sqlite3.connect(database)) as conn:
                rows = conn.execute("""SELECT kind,state,experiment,result_json FROM btc_improvement_queue
                    WHERE experiment=?""", (experiment.EXPERIMENT,)).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][:3], ("offline_research", "completed", experiment.EXPERIMENT))
            self.assertEqual(json.loads(rows[0][3]), report)


if __name__ == "__main__":
    unittest.main()
