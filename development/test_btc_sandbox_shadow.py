import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from btc_sandbox_shadow import observe, review


def bar(t, close):
    return (t, close, close + .5, close - .5, close, 10.0)


class SandboxShadowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.conn = sqlite3.connect(":memory:")
        self.candidate = "a" * 20
        self.parent = "b" * 20
        self._model(self.parent, None, intercept=-.1)
        self._model(self.candidate, self.parent, intercept=.2)

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def _model(self, ident, parent, *, intercept):
        model = {"kind": "logistic", "coef": [0.0] * 8, "center": [0.0] * 8,
                 "scale": [1.0] * 8, "intercept": intercept}
        doc = {"id": ident, "parent": parent, "locked_at": 60, "last_training_target": 0,
               "analysis_only": True, "production": False, "training_n": 100,
               "prior": .5, "model": model}
        (self.folder / f"model-{ident}.json").write_text(json.dumps(doc))

    def test_live_prediction_is_frozen_forward_only_and_deduplicated(self):
        rows = [bar(i * 60, 100 + i) for i in range(31)]
        now = rows[-1][0] + 70
        first = observe(self.conn, rows, now=now, folder=self.folder)
        self.assertEqual(first["state"], "issued")
        self.assertEqual(first["candidate_id"], self.candidate)
        saved = self.conn.execute("""SELECT candle,probability,parent_probability,actual
            FROM btc_sandbox_shadow_predictions""").fetchone()
        self.assertEqual(saved[0], rows[-1][0])
        self.assertGreater(saved[1], .5)
        self.assertLess(saved[2], .5)
        self.assertIsNone(saved[3])
        duplicate = observe(self.conn, rows, now=now + 10, folder=self.folder)
        self.assertEqual(duplicate["state"], "already_recorded_for_latest_close")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM btc_sandbox_shadow_predictions").fetchone()[0], 1)

    def test_outcome_is_scored_only_after_fifteen_minute_target_closes(self):
        initial = [bar(i * 60, 100 + i) for i in range(31)]
        observe(self.conn, initial, now=initial[-1][0] + 70, folder=self.folder)
        before_close = initial + [bar(i * 60, 100 + i) for i in range(31, 46)]
        early = observe(self.conn, before_close, now=46 * 60 - 1, folder=self.folder)
        self.assertEqual(early["scored"], 0)
        at_close = observe(self.conn, before_close, now=46 * 60 + 5, folder=self.folder)
        self.assertEqual(at_close["scored"], 1)
        old = self.conn.execute("""SELECT actual,verified_at_utc,outcome_evidence_sha256
            FROM btc_sandbox_shadow_predictions WHERE candle=?""", (initial[-1][0],)).fetchone()
        self.assertEqual(old[0], 1)
        self.assertIsNotNone(old[1])
        self.assertEqual(len(old[2]), 64)
        summary = review(self.conn, self.candidate, now=46 * 60 + 5)
        self.assertEqual(summary["paired"], 1)
        self.assertEqual(summary["state"], "collecting_live_shadow_evidence")
        self.assertFalse(summary["automatic_promotion"])

    def test_stale_close_does_not_create_a_backfilled_prediction(self):
        rows = [bar(i * 60, 100 + i) for i in range(31)]
        result = observe(self.conn, rows, now=rows[-1][0] + 120, folder=self.folder)
        self.assertEqual(result["state"], "latest_close_outside_issue_window")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM btc_sandbox_shadow_predictions").fetchone()[0], 0)

    def test_non_analysis_only_model_is_never_used(self):
        path = self.folder / f"model-{self.candidate}.json"
        doc = json.loads(path.read_text())
        doc["production"] = True
        path.write_text(json.dumps(doc))
        rows = [bar(i * 60, 100 + i) for i in range(31)]
        result = observe(self.conn, rows, now=rows[-1][0] + 70, folder=self.folder)
        self.assertEqual(result["state"], "issued")
        self.assertEqual(result["candidate_id"], self.parent)
        self.assertEqual(self.conn.execute("""SELECT DISTINCT candidate_id
            FROM btc_sandbox_shadow_predictions""").fetchone()[0], self.parent)


if __name__ == "__main__":
    unittest.main()
