from datetime import datetime
import sqlite3
import unittest
from unittest.mock import patch, Mock
from btc_learning import paired_forward_review, forward_audit
from index_options import IndexOptions, IST, expiry_date, require_current_expiry


class PaperGuardTest(unittest.TestCase):
 def test_expiry_gate_accepts_same_day_and_rejects_old_or_invalid(self):
    now=datetime(2026,12,6,1,30,tzinfo=IST)
    self.assertEqual(str(require_current_expiry('06DEC2026', now)),'2026-12-06')
    self.assertEqual(str(require_current_expiry('08DEC2026', now)),'2026-12-08')
    for value in ('01DEC2026','31NOV2026','06XYZ2026'):
      with self.subTest(value=value),self.assertRaises(ValueError):require_current_expiry(value,now)

 def test_old_explicit_expiry_does_not_call_broker(self):
    with patch('index_options.LOCAL_ANGEL') as local, patch('index_options.broker_get') as broker:
      with self.assertRaisesRegex(ValueError,'historical'):
        IndexOptions(Mock()).fetch('nifty',expiry='01JAN2000')
      local.call.assert_not_called();broker.assert_not_called()

 def test_live_flag_cannot_score_expired_chain(self):
    conn=Mock()
    IndexOptions.record_observation(conn,'nifty',{'data_state':'LIVE','expiry':'01DEC2026',
       'spot':26150,'exchange_time':'2026-12-07T10:00:00+05:30','retrieved_at':'2026-12-07T10:00:10+05:30'})
    conn.execute.assert_not_called()

 def test_tiny_measured_lead_is_not_qualification(self):
    q=paired_forward_review([(.8,.2,1),(.7,.1,1),(.3,.2,0)])
    self.assertEqual(q["state"],"Insufficient forward evidence")
    self.assertEqual((q["model_only_correct"],q["baseline_only_correct"],q["same_result"]),(2,0,1))

 def test_brier_and_direction_have_to_agree(self):
    q=paired_forward_review([(.55,.99,1)]*199+[(.51,.49,1)])
    self.assertEqual(q["state"],"No consistent paired lead")
    r=paired_forward_review([(.7,.4,1)]*200)
    self.assertEqual(r["state"],"Observed paired lead · not a promotion")

 def test_forward_ignores_bad_rows_and_overlapping_windows(self):
    with sqlite3.connect(':memory:') as c:
      c.execute('create table btc_learning_predictions(run,horizon,candle,probability,benchmark,actual)')
      rows=[('r',5,1000,.8,.2,1),('r',5,1050,.7,.4,1),('r',5,1350,.7,None,1),
            ('r',5,1600,.7,.8,0),('r',5,1900,.2,.2,8),('r',5,2000,.2,.2,0)]
      c.executemany('insert into btc_learning_predictions values(?,?,?,?,?,?)',rows)
      result=forward_audit(c,'r')[0]
    self.assertEqual(result['scored'],3)
    self.assertEqual(result['review']['model_only_correct'],1)
