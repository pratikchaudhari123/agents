from contextlib import closing
import sqlite3
from types import SimpleNamespace
import unittest

from btc_conversation import select_answer
from btc_feedback import autonomous_reports, autonomous_step, review


class FeedbackTests(unittest.TestCase):
    def test_experiment_freezes_its_result(self):
        with closing(sqlite3.connect(":memory:")) as conn, conn:
            conn.execute("""CREATE TABLE btc_learning_predictions
                (run TEXT,horizon INTEGER,candle INTEGER,probability REAL,benchmark REAL,actual INTEGER)""")
            conn.executemany("INSERT INTO btc_learning_predictions VALUES ('r',1,?,.7,.5,?)",
                             [(60*i,i%2) for i in range(24)])
            first = review(conn,"r")
            conn.execute("UPDATE btc_learning_predictions SET actual=1")
            self.assertEqual(review(conn,"r"),first)
            self.assertEqual(first["verified_facts"]["test"],8)

    def test_autonomous_trial_resumes_and_never_reuses_evaluation(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "feedback.db"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("""CREATE TABLE btc_learning_predictions
                    (run,horizon,candle,probability,benchmark,actual,issued_at)""")
                db.executemany("INSERT INTO btc_learning_predictions VALUES ('r',1,?,.8,.5,0,0)",
                               [(i*60,) for i in range(24)])
                review(db,"r")
                autonomous_step(db,"r")
            with closing(sqlite3.connect(path)) as db, db:
                autonomous_step(db,"r")
                first = autonomous_reports(db,"r")[0]
                self.assertEqual(first["available"],0)
                db.executemany("INSERT INTO btc_learning_predictions VALUES ('r',1,?,.8,.5,0,?)",
                               [(i*60,first["registered_at"]+1) for i in range(24,30)])
                autonomous_step(db,"r")
                first = autonomous_reports(db,"r")[0]
                self.assertEqual((first["state"],first["decision"]),("verified","rejected"))
                # Later trials have their own persistent registration boundary.
                autonomous_step(db,"r")
                autonomous_step(db,"r")
                reports = autonomous_reports(db,"r")
                self.assertEqual(len(reports),2)
                self.assertEqual(reports[1]["available"],0)

    def test_unrecognized_evidence_is_rejected(self):
        desk = {"at":60,"state":"running","analysts":[{"name":"Trend","evidence":{"return":1}}]}
        gateway = lambda **_: SimpleNamespace(status="completed",output_text='{"evidence_ids":["invented"]}')
        with self.assertRaises(ValueError):
            select_answer(gateway,"trend",[],desk,{},60)

    def test_evidence_schema_contains_only_available_cards(self):
        desk = {"at":60,"state":"running","analysts":[{"name":"Trend","evidence":{"return":1}}]}

        def gateway(**kwargs):
            allowed = kwargs["text_format"]["schema"]["properties"]["evidence_ids"]["items"]["enum"]
            self.assertEqual(allowed, ["desk-0", "autonomy-status"])
            return SimpleNamespace(status="completed", output_text='{"evidence_ids":["autonomy-status"],"delegate":false}')

        answer, delegated = select_answer(gateway, "Next review?", [], desk, {}, 60,
                                          allow_delegate=True, autonomy={"enabled": True})
        self.assertIn("Supervised BTC improvement", answer)
        self.assertFalse(delegated)
