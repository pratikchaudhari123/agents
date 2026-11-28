import unittest

from btc_cost_review import funding_overlap, paper_costs, summarize


class CostReviewTest(unittest.TestCase):
    def test_charges_both_notionals_and_single_execution_allowance(self):
        result = paper_costs(100,101,1)
        self.assertAlmostEqual(result["gross_bps"],100)
        self.assertAlmostEqual(result["fee_bps"],10.05)
        self.assertAlmostEqual(result["net_bps"],100-10.05*1.18-4.2)
        self.assertAlmostEqual(paper_costs(100,99,-1)["gross_bps"],100)
        self.assertAlmostEqual(paper_costs(100,101,-1)["gross_bps"],-100)

    def test_funding_boundary_is_not_assumed_free(self):
        self.assertTrue(funding_overlap(28740,28800))
        self.assertTrue(funding_overlap(28800,28860))
        self.assertFalse(funding_overlap(28801,28920))

    def test_drawdown_uses_chronological_paper_returns(self):
        rows=[{"net_bps":v,"gross_bps":v+16,"stress_net_bps":v-8} for v in (-2,5,-4)]
        self.assertEqual(summarize(rows)["drawdown_bps"],4)
        self.assertEqual(summarize(rows)["net_bps"],-1)
