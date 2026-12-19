import unittest
from market_reminder_audit import typed,compare
from market_reminder_sync import stamp
class ReminderAuditTest(unittest.TestCase):
 def setUp(self):
  import json
  self.f=dict(market="nifty",symbol="NIFTY",expiry="08DEC2026",strike=25800,side="CE",
   reference=12,reference_at="2026-12-07T04:30:00Z",issued_at="2026-12-07T04:30:15Z",
   target_at="2026-12-07T04:35:15Z",direction="UP")
  self.published=stamp("2026-12-07T04:30:30Z")
 def parse(self,f=None,p=None):
  import json
  return typed("```jarvis-forecast-v1\n"+json.dumps([f or self.f])+"\n```","nifty",p or self.published)
 def test_requires_known_publication_and_exact_contract(self):
  self.assertEqual(len(self.parse()),1)
  self.assertEqual(self.parse(dict(self.f,side="unknown")),[])
  self.assertEqual(self.parse(dict(self.f,direction="WAIT")),[])
  self.assertEqual(self.parse(p=stamp("2026-12-07T04:36:00Z")),[])
  self.assertEqual(typed("The PE was a winner","nifty",self.published),[])
 def test_missing_or_wrong_baseline_is_not_a_loss(self):
  f=self.parse()[0];t=f["target_at"]
  self.assertEqual(compare(f,lambda _:(None,13),t)["state"],"unverified")
  self.assertEqual(compare(f,lambda _:(11,13),t)["state"],"unverified")
  self.assertEqual(compare(f,lambda _:(12,13),t-1)["state"],"pending")
  self.assertEqual(compare(f,lambda _:(12,12),t)["state"],"flat")
  self.assertEqual(compare(f,lambda _:(12,13),t),{"state":"hit","actual_change":1,"actual_percent":8.3333})
