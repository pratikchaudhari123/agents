from datetime import datetime,timezone,timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from market_analysis_archive import persist,view,BYTES
from market_history_review import improvement_plan

NOW=datetime(2026,12,5,22,30,tzinfo=timezone.utc)

class TestFullAnalysisArchive(unittest.TestCase):
    def task(self,at,text,partial=False):
        return {"id":"scheduled_test_01","title":"NIFTY BTC","markets":["nifty","btc"],
                "result":{"at":at.isoformat(),"text":text,"truncated":partial,"failure":False}}

    def test_preserves_old_and_new_full_versions_without_dedup_leak(self):
        with TemporaryDirectory() as t:
            db=Path(t)/"test.db"
            old=self.task(NOW-timedelta(days=1),"older")
            reply=self.task(NOW,"a"*10000)
            preview=self.task(NOW,"a"*8000,True)
            self.assertEqual(persist({"tasks":[old]},{"tasks":[preview]},[reply],NOW,db),2)
            self.assertEqual(persist({"tasks":[old]},{"tasks":[preview]},[],NOW,db),0)
            rows=view("nifty",path=db)
            self.assertEqual(len(rows),2)
            self.assertEqual(len(view("btc",rows[0]["id"],db)["text"]),10000)
            self.assertIsNone(view("sensex",rows[0]["id"],db))

    def test_truncation_and_future_returns_no_fake_full_record(self):
        with TemporaryDirectory() as t:
            db=Path(t)/"test.db"
            row=self.task(NOW,"x"*(BYTES+1))
            future=self.task(NOW+timedelta(days=1),"fake")
            self.assertEqual(persist({"tasks":[]},{"tasks":[row]},[future],NOW,db),1)
            version=view("btc",path=db)[0]
            self.assertTrue(version["partial"])
            self.assertEqual(len(view("btc",version["id"],db)["text"]),BYTES)

    def test_improvements_name_weak_horizons_but_dont_promote(self):
        h={"paired":[dict(minutes=5,n=20,floor=200,model_accuracy=.4,baseline_accuracy=.6)]}
        self.assertTrue(any('5 min' in p for p in improvement_plan(h,"btc")))
        self.assertTrue(any('WAIT' in p for p in improvement_plan({"scored":0},"sensex")))


class TestTimedWebhookEvidence(unittest.TestCase):
    def test_same_exact_snapshot_and_timely_reply_only(self):
        import json,sqlite3
        from market_analysis_archive import paired_webhook_forecasts
        from market_manager import open_db
        from contextlib import closing
        with TemporaryDirectory() as d:
            path=Path(d)/"reviews.db"
            exchange=int(datetime(2026,12,7,5,tzinfo=timezone.utc).timestamp()*1000)
            iso=lambda seconds:datetime.fromtimestamp(exchange/1000+seconds,timezone.utc).isoformat()
            contract={"token":"1","expiry":"08DEC2026","strike":25700,"side":"CE"}
            outcome={**contract,"market":"nifty","entry_ms":exchange,"id":"local","due_ms":exchange+300000,
                "exit_ms":exchange+301000,"forecast_version":"momentum-shadow-v1","state":"win","forecast_mid":102,
                "actual_mid":106,"unchanged_mid":100}
            event={**contract,"snapshot_id":"test-id","exchange_ms":exchange}
            evidence={"premium_leader_events":{"nifty:CE":event},"request_attempted_at":iso(3)}
            focus={"paper_observation":{"snapshot_id":"test-id","predicted_midpoint":105},"received_at":iso(20),"stale":False}
            with closing(open_db(path)) as c,c:
                c.execute("INSERT INTO market_manager_reviews VALUES(?,?,?,?,?,?,?)",
                          ("one",iso(1),json.dumps(evidence),"review saved","1",json.dumps(focus),iso(2)))
            score=paired_webhook_forecasts(path,[outcome],"nifty","2026-12-07")
            self.assertEqual([score[k] for k in ("matched","jarvis_mae","chatgpt_mae","unchanged_mae")],[1,4,1,6])
            self.assertEqual(paired_webhook_forecasts(path,[dict(outcome,token="wrong")],"nifty","2026-12-07")["matched"],0)
            self.assertEqual(paired_webhook_forecasts(path,[outcome],"sensex","2026-12-07")["matched"],0)
            focus["received_at"]=iso(61)
            with sqlite3.connect(path) as c:
                c.execute("UPDATE market_manager_reviews SET focus=?",(json.dumps(focus),))
            self.assertEqual(paired_webhook_forecasts(path,[outcome],"nifty","2026-12-07")["matched"],0)
