from unittest import TestCase
from market_history_review import summarize_paired,index_history

class TestHistoricalMarketProof(TestCase):
    def test_discard_hindsight_overlap_conflict_and_cross_horizon(self):
        rows=[
            (5,0,60,370,.9,.4,1,10,11),
            (5,60,120,500,.9,.4,1,10,11),
            (5,300,660,670,.9,.4,1,10,11),
            (5,600,661,950,.9,.4,1,10,9),
            (5,900,961,1200,.9,.4,1,10,11),
            (5,1200,1261,1560,.9,.4,1,10,11),
            (15,0,60,960,.2,.6,0,10,9),
        ]
        scores=summarize_paired(rows,1600)
        self.assertEqual([r["n"] for r in scores],[2,1])
        self.assertEqual([r["model_accuracy"] for r in scores],[1,1])
        self.assertEqual([r["baseline_accuracy"] for r in scores],[0,0])
        self.assertIn("Insufficient",scores[0]["state"])

    def test_flat_btc_close_is_not_down_or_counted_in_brier(self):
        rows=[(1,0,60,120,.1,.6,0,10,10),(1,60,120,180,.9,.4,1,10,11)]
        score=summarize_paired(rows,180)[0]
        self.assertEqual(score["n"],1)
        self.assertEqual(score["model_brier"],.01)
        self.assertEqual(score["baseline_brier"],.36)

    def test_empty_is_not_zero_accuracy(self):
        self.assertIsNone(index_history({"scored":0,"momentum_brier":0})["momentum_brier"])
