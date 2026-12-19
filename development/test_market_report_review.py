from datetime import datetime,timezone
import json,sqlite3,tempfile,unittest
from pathlib import Path
import market_report_review as m
from market_analysis_archive import persist
AT=datetime.fromisoformat("2026-12-07T09:35:00+05:30")
T=int(AT.timestamp()*1000)
D=AT.isoformat()
ID="6b0dda67b59481919a268d69c2c81e05"
PAST=datetime.fromtimestamp((T-60000)/1000,timezone.utc)
WHEN=PAST.isoformat()
def frame(t,ce=10):
 q={"token":"123","expiry":"08DEC2026","strike":25700,"side":"CE","exchange_ms":t,"stale":False,"bid":ce,"ask":ce+.2}
 return {"protocol":"dual-v1","summary_version":1,"state":"receiving","updated_ms":t,"markets":{"nifty":{"state":"receiving","premium":{"rows":[q]}},"sensex":{"state":"receiving","premium":{"rows":[]}}}}
def opening(t):
 return {"nifty":{"decision_evidence":{"spot":25720,"spot_at":t/1000,"state":"UP"}}}
def input_at(when=WHEN, partial=False):
 data={"nifty":{"prior":"WAIT","candidate":{"expiry":"2026-12-08","strike":25700,"side":"CE","valid_until":"2026-12-07T09:44:00+05:30"}},
       "sensex":{"prior":"WAIT","candidate":None}}
 return {"id":ID,"title":"NIFTY SENSEX Intraday","markets":["nifty","sensex"],
         "result":{"text":"```jarvis-paper-v1\n"+json.dumps(data)+"\n```","at":when,"truncated":partial}}
class ReceiptTest(unittest.TestCase):
 def seed(self,p,row):
  persist({"tasks":[]},{"tasks":[row]},[row],AT,path=p)
 def test_one_read_and_paired_outcome(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp)/"a.db"; o=Path(tmp)/"r.json"; row=input_at()
   self.seed(p,row)
   self.assertEqual(m.ingest([row],T,T,frame(T),opening(T),p),2)
   self.assertEqual(m.ingest([row],T+5000,T+5000,frame(T+5000),opening(T+5000),p),0)
   self.assertEqual(m.advance(frame(T-1),T,p),0)
   self.assertEqual(m.advance(frame(T+5000),T+5000,p),1)
   self.assertEqual(m.advance(frame(T+305000,12),T+305000,p),1)
   self.assertEqual(m.advance(frame(T+306000,99),T+306000,p),0)
   m.publish_receipts(p,o)
   v={q["market"]:q for q in json.loads(o.read_text())["reviews"]}
   self.assertEqual(v["nifty"]["prior"],"WAIT")
   self.assertEqual(v["nifty"]["decision"],"CE")
   self.assertEqual(v["nifty"]["outcome"]["gross_rupees"],1.8)
   self.assertEqual(v["sensex"]["decision"],"WAIT")
   self.assertEqual(v["nifty"]["delay_ms"],60000)
   with sqlite3.connect(p) as db:
    with self.assertRaises(sqlite3.IntegrityError):db.execute("UPDATE market_report_reviews SET imported_ms=1")
 def test_late_partial_stale_and_wrong_contract(self):
  for reason,row,tick,read in (
   ("older",input_at(),frame(T+360000),T+360000),
   ("Exact",input_at(),frame(T-6000),T),
   ("Exact",input_at(),frame(T),T)):
   with tempfile.TemporaryDirectory() as tmp:
    p=Path(tmp)/"a.db";self.seed(p,row)
    if read==T and tick["updated_ms"]==T:tick["markets"]["nifty"]["premium"]["rows"][0]["expiry"]="15DEC2026"
    self.assertEqual(m.ingest([row],T,read,tick,opening(read),p),2)
    with sqlite3.connect(p) as db:
     payload=json.loads(db.execute("select payload from market_report_reviews where market='nifty'").fetchone()[0])
    self.assertEqual(payload["decision"],"WAIT");self.assertIn(reason,payload["reason"])
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp)/"x.db";row=input_at(partial=True);self.seed(p,row)
   self.assertEqual(m.ingest([row],T,T,frame(T),opening(T),p),0)
 def test_target_missing_does_not_invent_exit(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp)/"a.db";row=input_at();self.seed(p,row)
   m.ingest([row],T,T,frame(T),opening(T),p);m.advance(frame(T+1000),T+1000,p)
   self.assertEqual(m.advance({},T+317000,p),1)
   with sqlite3.connect(p) as db:
    q=json.loads(db.execute("select evidence from market_report_followup where stage='outcome'").fetchone()[0])
   self.assertEqual(q["state"],"UNSCORED")
   self.assertNotIn("exit",q)
if __name__=="__main__":unittest.main()
