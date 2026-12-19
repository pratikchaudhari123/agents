
from datetime import datetime
import unittest
from nifty_intraday_analysis import IST, premium_observations, analyze

def chain(expiry='08DEC2026',state='LIVE',volume=100,ltp=20,wide=False):
    return dict(spot=25700,expiry=expiry,data_state=state,strikes=[
      dict(strike=25000,call_ltp=ltp,call_volume=volume,call_bid=ltp-.2,call_ask=ltp+.2,call_oi=55+volume,
           put_ltp=ltp,put_volume=volume,put_bid=ltp-(5 if wide else .2),put_ask=ltp+.2,put_oi=120)
    ])

class PaperPremiumAlertsTest(unittest.TestCase):
    before=int(datetime(2026,12,7,9,20,tzinfo=IST).timestamp())
    later=before+300

    def test_same_expiry_and_new_volume_yields_both_sides_from_full_chain(self):
      flags=premium_observations(self.before,chain(),self.later,chain(volume=119,ltp=26))
      self.assertEqual((flags['checked'],flags['matched']),(2,2))
      self.assertEqual({r['side'] for r in flags['moves']},{'CE','PE'})
      self.assertTrue(all(r['strike']==25000 and r['volume_delta']==19 for r in flags['moves']))
      self.assertEqual(analyze([(self.before,chain()),(self.later,chain(volume=119,ltp=26))])['option_alerts'],flags)

    def test_saved_duplicate_large_gap_or_different_expiry_never_alert(self):
      for later,after in (
        (self.later,chain(state='STALE',volume=120,ltp=26)),
        (self.before,chain(volume=120,ltp=26)),
        (self.before+720,chain(volume=120,ltp=26)),
        (self.later,chain(expiry='15DEC2026',volume=120,ltp=26)),
        (self.before+86400,chain(volume=120,ltp=26)),
        (self.later,chain(volume=100,ltp=26)),
      ):
        with self.subTest(later=later,state=after['data_state']):
          self.assertFalse(premium_observations(self.before,chain(),later,after)['moves'])

    def test_wide_spread_and_below_threshold_filtered(self):
      review=premium_observations(self.before,chain(),self.later,chain(volume=119,ltp=26,wide=True))
      self.assertEqual([r['side'] for r in review['moves']],['CE'])
      self.assertFalse(premium_observations(self.before,chain(),self.later,chain(volume=119,ltp=23))['moves'])
