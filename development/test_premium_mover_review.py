import unittest
from copy import deepcopy
from datetime import datetime, timezone
from premium_mover_review import select, meaningful

AT=int(datetime(2026,12,7,4,tzinfo=timezone.utc).timestamp()*1000)
R=dict(expiry='08DEC2026',strike=25000,bid=5,ask=6,exchange_ms=AT,side='CE',stale=False,
       qualified=True,windows={'5':dict(change=1,percent=22,volume_change=100)},
       token='PRIVATE',unknown={'credential':'PRIVATE'})
S=dict(state='receiving',updated_ms=AT,markets={'nifty':dict(state='receiving',premium=dict(leaders={'CE':R}))})

class ReviewTests(unittest.TestCase):
    def test_only_allowlisted_current_leaders_and_material_changes(self):
        c=select(S,AT)
        self.assertEqual(list(c),['nifty:CE'])
        self.assertNotIn('PRIVATE',str(c))
        self.assertEqual(meaningful(c,c),{})
        self.assertTrue(meaningful({},c))
        changed=deepcopy(c)
        changed['nifty:CE']['midpoint_pct_5m']+=10
        self.assertTrue(meaningful(c,changed))
    def test_replay_stale_future_closed_and_missing_are_not_sent(self):
        self.assertEqual(select(dict(S,mode='REPLAY'),AT),{})
        self.assertEqual(select(S,AT+2501),{})
        self.assertEqual(select(S,AT-1),{})
        self.assertEqual(select(S,AT-86400000),{})
        self.assertEqual(select({},AT),{})
    def test_missing_bid_and_volume_fail_closed(self):
        for k in ('bid','windows','qualified','stale'):
            data=deepcopy(S)
            data['markets']['nifty']['premium']['leaders']['CE'].pop(k)
            self.assertEqual(select(data,AT),{})
