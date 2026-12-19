
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime,timezone
from local_chat_tools import market_lines,select_reads

class LocalChatTests(unittest.TestCase):
 def test_natural_checks(self):
    self.assertEqual(select_reads('check btc agent'),('btc',))
    self.assertEqual(select_reads('check nifty fifty'),('nifty',))
    self.assertEqual(select_reads('cehck entire runnning code'),('audit',))
    self.assertEqual(select_reads('read the code'),('audit',))

 def test_mutation_is_not_a_local_read(self):
    for s in ('check BTC and trade', 'check nifty and deploy', 'send a BTC report', 'read and delete code','hi'):
        self.assertEqual(select_reads(s),())

 def test_stale_quote_and_unscored_stay_separate(self):
    with TemporaryDirectory() as d:
      result=market_lines(('nifty',),root=Path(d),index_status=lambda:[{'code':'nifty','evidence':{'data_state':'LIVE','exchange_time':'2026-12-01T09:15:00+05:30'}}],index_evaluation=lambda _:{'scored':0},now=datetime(2026,12,5,tzinfo=timezone.utc))
    detail=' '.join(result)
    self.assertIn('saved, not live',detail)
    self.assertIn('0 scored',detail)
    self.assertIn('no scored directional accuracy',detail)
