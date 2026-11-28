from contextlib import closing
import json
import math
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import btc_learning
from btc_ai import assessment_findings, quota_wait
from btc_learning import (COST_BPS, compare, data_coverage, execution, execution_details, forward, journal,
                          paper_performance, publish,
                          non_overlapping, samples, score, walk_forward_folds)
from btc_strategy_trials import funding_overlap


def candle(t, close=100.0):
    return t, close, close+.5, close-.5, close, 1.0


class LearningTests(unittest.TestCase):
    def test_training_examples_require_contiguous_causal_windows(self):
        rows = [candle(60*i) for i in range(30) if i != 17]
        self.assertEqual(list(samples(rows,5)), [])
        complete = [candle(60*i) for i in range(30)]
        first = next(samples(complete,5))
        self.assertEqual((first[0],first[1]), (900,1200))
        self.assertEqual(first[2][:3],[0.0,0.0,0.0])

    def test_walk_forward_validation_purges_labels_crossing_each_boundary(self):
        rows=[]
        for i in range(2600):
            close=100+math.sin(i/7)
            rows.append((60*i,close,close+.3,close-.3,close,1+(i%9)))
        cutoff=rows[1800][0]
        development=[sample for sample in samples(rows,1) if sample[1]<cutoff]
        folds=walk_forward_folds(development)
        self.assertEqual(len(folds),3)
        for fold in folds:
            self.assertLess(max(row[1] for row in fold["training"]),fold["validation_start"])
            self.assertTrue(all(fold["validation_start"]<=row[0]<fold["validation_end"]
                                for row in fold["validation"]))
            self.assertTrue(all(b[0]>=a[1] for a,b in zip(fold["scored_validation"],
                                                         fold["scored_validation"][1:])))

    def test_data_coverage_distinguishes_missing_minutes_from_gap_segments(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            db.execute("CREATE TABLE btc_minute_conflicts(t INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO btc_minute_conflicts VALUES(180)")
            coverage=data_coverage([candle(0),candle(60),candle(240)],db)
        self.assertEqual(coverage["expected_grid_minutes"],5)
        self.assertEqual(coverage["missing_grid_minutes"],2)
        self.assertEqual(coverage["contiguous_segments"],2)
        self.assertEqual(coverage["conflicted_minutes_excluded"],1)
        self.assertAlmostEqual(coverage["completeness_fraction"],.6)

    def test_paper_summary_reports_gross_costs_net_profit_factor_and_drawdown_by_side(self):
        report=paper_performance([
            {"side":"LONG","net_bps":10.0},
            {"side":"SHORT","net_bps":-20.0},
            {"side":"LONG","net_bps":5.0},
        ])
        self.assertEqual(report["overall"]["gross_bps"],43.0)
        self.assertEqual(report["overall"]["net_bps"],-5.0)
        self.assertEqual(report["overall"]["stress_24bps_net_bps"],-29.0)
        self.assertEqual(report["overall"]["profit_factor"],.75)
        self.assertEqual(report["overall"]["max_drawdown_bps"],20.0)
        self.assertEqual(report["LONG"]["trades"],2)
        self.assertEqual(report["SHORT"]["losses"],1)

    def test_model_selection_uses_walk_forward_folds_then_separate_final_holdout(self):
        rows=[]
        for i in range(2600):
            close=100+math.sin(i/7)
            rows.append((60*i,close,close+.3,close-.3,close,1+(i%9)))
        with patch("btc_learning.fit_models",side_effect=lambda *_: iter([("fixture",{"version":1})])) as fit, \
             patch("btc_learning.predict",side_effect=lambda model,xs:[.5]*len(xs)):
            result,_=compare(rows,1,rows[1800][0],{},None)
        self.assertEqual(fit.call_count,4)
        self.assertEqual(result["validation_method"],
            "three expanding folds with purged training labels and non-overlapping scores")
        self.assertEqual(len(result["validation_folds"]),3)
        self.assertEqual(result["candidate"],"fixture")
        self.assertGreater(result["n_test"],0)
        scored=non_overlapping([item for item in samples(rows,1) if item[0]>=rows[1800][0]])
        self.assertEqual(result["n_test"],len(scored))
        self.assertTrue(all(b[0]>=a[1] for a,b in zip(scored,scored[1:])))

    def test_stop_wins_ambiguous_bar_after_costs(self):
        rows = [candle(60*i) for i in range(16)]
        rows.append((960,100,104,97,102,1))
        net, event = execution(rows,1)
        self.assertEqual(event,"stop")
        self.assertAlmostEqual(net,-100-COST_BPS)

    def test_long_and_short_brackets_have_correct_signed_pnl(self):
        context = [candle(60*i) for i in range(16)]
        cases = (
            (1, (960,100,100.5,98,99,1), "stop", -100-COST_BPS),
            (-1, (960,100,102,99.5,101,1), "stop", -100-COST_BPS),
            (1, (960,100,103,99.5,102,1), "target", 200-COST_BPS),
            (-1, (960,100,100.5,97,98,1), "target", 200-COST_BPS),
        )
        for side, bar, expected_event, expected_net in cases:
            with self.subTest(side=side, expected_event=expected_event):
                actual, event = execution(context+[bar],side)
                self.assertEqual(event,expected_event)
                self.assertAlmostEqual(actual,expected_net)

    def test_execution_exposes_exact_candle_time_bounds_for_funding_review(self):
        context = [candle(60*i) for i in range(16)]
        result = execution_details(context+[candle(960,101)],1)
        self.assertEqual(result[2:],(960,960))
        self.assertFalse(funding_overlap(*result[2:]))
        self.assertTrue(funding_overlap(28800,28800))
        self.assertTrue(funding_overlap(28760,28800))
        self.assertFalse(funding_overlap(28860,28920))

    def test_net_return_is_unpriced_when_a_funding_boundary_is_crossed(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            journal(db)
            start, decision = 27840, 28740
            rows = [candle(t,100) for t in range(start,28801,60)]
            db.execute("""INSERT INTO btc_learning_predictions
                (run,candle,horizon,probability,benchmark,issued_at,features_json,action,model_version)
                VALUES('funding',?,1,.9,.5,?,'[]','LONG','test-v1')""",(decision,decision+60))
            score(db,rows)
            realized = db.execute("SELECT realized_bps FROM btc_learning_predictions").fetchone()[0]
            self.assertIsNone(realized)
            event = db.execute("""SELECT payload FROM btc_agent_decision_events
                WHERE event_type='OUTCOME_VERIFIED'""").fetchone()[0]
            self.assertEqual(json.loads(event)["realized_net_status"],
                             "funding_boundary_without_verified_rate")

    def test_restart_deduplicates_prediction_and_waits_for_outcome(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            journal(db)
            live = [candle(60*i) for i in range(16)]
            model = {"kind":"logistic","intercept":0.0,"coef":[0.0]*8,"center":[0.0]*8,"scale":[1.0]*8}
            config = {"1":{"model":model,"baseline":.49}}
            forward(db,live,"test",config,961)
            forward(db,live,"test",config,962)
            prediction = db.execute("SELECT action,features_json,model_version FROM btc_learning_predictions").fetchone()
            self.assertEqual(prediction[0],"NO TRADE")
            self.assertIsNotNone(prediction[1])
            self.assertTrue(prediction[2])
            issue = db.execute("""SELECT event_type,payload FROM btc_agent_decision_events
                ORDER BY event_id""").fetchall()
            self.assertEqual(len(issue),1)
            self.assertEqual(issue[0][0],"PREDICTION_ISSUED")
            self.assertFalse(json.loads(issue[0][1])["outcome_available_at_decision"])
            score(db,live)
            self.assertEqual(db.execute("SELECT count(*),count(actual) FROM btc_learning_predictions").fetchone(),(1,0))
            self.assertEqual(db.execute("SELECT count(*) FROM btc_agent_decision_events").fetchone()[0],1)
            score(db,live+[candle(960,101)])
            self.assertEqual(db.execute("SELECT actual FROM btc_learning_predictions").fetchone(),(1,))
            outcome = db.execute("SELECT actual,realized_bps,market_evidence_sha256 FROM btc_prediction_outcomes").fetchone()
            self.assertEqual(outcome[0],1)
            self.assertIsNone(outcome[1])
            self.assertEqual(len(outcome[2]),64)
            self.assertIsNotNone(db.execute("SELECT features_json FROM btc_learning_predictions").fetchone()[0])
            events = db.execute("SELECT event_type FROM btc_agent_decision_events ORDER BY event_id").fetchall()
            self.assertEqual(events,[('PREDICTION_ISSUED',),('OUTCOME_VERIFIED',)])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE btc_agent_decision_events SET payload='{}'")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM btc_agent_decision_events")

    def test_legacy_prediction_without_saved_action_never_gets_invented_pnl(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            journal(db)
            live = [candle(60*i) for i in range(17)]
            db.execute("""INSERT INTO btc_learning_predictions
                (run,candle,horizon,probability,benchmark,issued_at,action,model_version)
                VALUES('legacy',900,1,.9,.5,900,NULL,NULL)""")
            score(db,live)
            actual, pnl = db.execute("SELECT actual,realized_bps FROM btc_learning_predictions").fetchone()
            outcome = db.execute("SELECT actual,realized_bps,market_evidence_sha256 FROM btc_prediction_outcomes").fetchone()
            self.assertEqual(actual,0)
            self.assertIsNone(pnl)
            self.assertEqual(outcome[0],0)
            self.assertIsNone(outcome[1])
            self.assertEqual(len(outcome[2]),64)
            journal_event = db.execute("SELECT payload FROM btc_agent_decision_events").fetchone()[0]
            self.assertFalse(json.loads(journal_event)["original_decision_available"])

    def test_dashboard_report_counts_only_persisted_append_only_decision_events(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            journal(db)
            live = [candle(60*i) for i in range(16)]
            model = {"kind":"logistic","intercept":0.0,"coef":[0.0]*8,
                     "center":[0.0]*8,"scale":[1.0]*8}
            forward(db,live,"dashboard-run",{"1":{"model":model,"baseline":.49}},961)
            score(db,live+[candle(960,101)])
            with tempfile.TemporaryDirectory() as folder:
                output = Path(folder)/"learning.json"
                with patch.object(btc_learning,"OUTPUT",output):
                    publish(db,state="test")
                report=json.loads(output.read_text())
            self.assertEqual(report["decision_journal"]["issued"],1)
            self.assertEqual(report["decision_journal"]["outcome_events"],1)
            self.assertEqual(report["decision_journal"]["legacy_outcomes_without_original_decision"],0)

    def test_grounding_review_preserves_unsupported_claims_for_audit(self):
        output = {"interpretation": "Near the last trade price with balanced supply and demand."}
        self.assertEqual(len(assessment_findings(output)),2)
        self.assertEqual(assessment_findings({"interpretation":"The observed bid and ask are close."}),[])

    def test_quota_backoff(self):
        self.assertTrue(quota_wait("OpenAI quota exhausted",1,100000))
        self.assertTrue(quota_wait("OpenAI rate limited",1,1000))
        self.assertFalse(quota_wait("OpenAI rate limited",1,4000))
        self.assertFalse(quota_wait("Jarvis budget exhausted",0,86400))
