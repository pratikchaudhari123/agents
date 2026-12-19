import unittest
from datetime import datetime
from nifty_daily_learning import make_review, IST
from improvement_intake import nifty_review_regression


class NiftyDailyLearningTest(unittest.TestCase):
    def test_independent_review_probe(self):
        self.assertTrue(nifty_review_regression())

    def test_malformed_scored_quotes_are_missing_not_scored(self):
        date = "2026-12-14"
        rows = [(date, "scored", x, .5, 1)
                for x in (None, float("nan"), float("inf"), -1, 2, "bad")]
        rows += [(date, "scored", .8, .2, 1)]
        day, = make_review(rows, [(date, len(rows))],
                           datetime(2026, 12, 14, 16, tzinfo=IST))["sessions"]
        self.assertEqual((day["scored"], day["missing"], day["correct"]), (1, 6, 1))

    def test_existing_pending_and_missing_rules_preserved(self):
        date = "2026-12-14"
        rows = [(date, "pending", None, None, None), (date, "missing", None, None, None)]
        for hour, pending, missing in [(15, 1, 1), (16, 0, 2)]:
            day, = make_review(rows, [(date, 2)], datetime(2026,12,14,hour,tzinfo=IST))["sessions"]
            self.assertEqual((day["pending"], day["missing"]), (pending, missing))
