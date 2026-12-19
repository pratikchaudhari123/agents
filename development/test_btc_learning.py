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
                          paper_performance, publish, qualify_model, register_champion,
                          champion, rollback_champion, training_due,
                          non_overlapping, samples, score, walk_forward_folds)
from btc_strategy_trials import funding_overlap


def candle(t, close=100.0):
    return t, close, close+.5, close-.5, close, 1.0


class LearningTests(unittest.TestCase):
    def test_champion_versions_are_immutable_and_rollback_preserves_history(self):
        db = sqlite3.connect(":memory:")
        journal(db)
        first = register_champion(db, horizon=1, run_id="r1", model_name="logistic",
            model={"kind":"logistic","coef":[1]}, feature_config={"fallbacks":{}},
            validation={"holdout_n":250}, now=1)
        second = register_champion(db, horizon=1, run_id="r2", model_name="logistic",
            model={"kind":"logistic","coef":[2]}, feature_config={"fallbacks":{}},
            validation={"holdout_n":300}, now=2)
        self.assertNotEqual(first["version_id"], second["version_id"])
        self.assertEqual(champion(db, 1)["version_id"], second["version_id"])
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE btc_learning_champion_versions SET model_name='changed' WHERE version_id=?",
                       (first["version_id"],))
        rollback = rollback_champion(db, 1, now=3, expected_version_id=second["version_id"])
        self.assertTrue(rollback["rolled_back"])
        self.assertEqual(champion(db, 1)["version_id"], first["version_id"])
        self.assertEqual(db.execute("SELECT count(*) FROM btc_learning_champion_events").fetchone()[0], 3)
        db.close()

    def test_rollback_requires_expected_active_version_and_refuses_stale_request(self):
        db = sqlite3.connect(":memory:")
        journal(db)
        config = {"fallbacks": {}}
        first = register_champion(db, horizon=1, run_id="r1", model_name="logistic",
            model={"coef": [1]}, feature_config=config, validation={"holdout_n":250}, now=1)
        second = register_champion(db, horizon=1, run_id="r2", model_name="logistic",
            model={"coef": [2]}, feature_config=config, validation={"holdout_n":300}, now=2)
        third = register_champion(db, horizon=1, run_id="r3", model_name="logistic",
            model={"coef": [3]}, feature_config=config, validation={"holdout_n":350}, now=3)

        missing = rollback_champion(db, 1, now=4)
        stale = rollback_champion(db, 1, now=5, expected_version_id=second["version_id"])
        self.assertFalse(missing["rolled_back"])
        self.assertFalse(stale["rolled_back"])
        self.assertEqual(champion(db, 1)["version_id"], third["version_id"])
        self.assertEqual(db.execute("SELECT count(*) FROM btc_learning_champion_events").fetchone()[0], 3)

        current = rollback_champion(db, 1, now=6, expected_version_id=third["version_id"])
        self.assertTrue(current["rolled_back"])
        self.assertEqual(champion(db, 1)["version_id"], second["version_id"])
        self.assertEqual(db.execute("SELECT count(*) FROM btc_learning_champion_events").fetchone()[0], 4)

        previous = rollback_champion(db, 1, now=7, expected_version_id=second["version_id"])
        self.assertTrue(previous["rolled_back"])
        self.assertEqual(champion(db, 1)["version_id"], first["version_id"])
        self.assertEqual(db.execute("SELECT count(*) FROM btc_learning_champion_events").fetchone()[0], 5)

        reactivated = register_champion(db, horizon=1, run_id="r2", model_name="logistic",
            model={"coef": [2]}, feature_config=config, validation={"holdout_n":300}, now=8)
        self.assertTrue(reactivated["changed"])
        self.assertEqual(reactivated["version_id"], second["version_id"])
        self.assertEqual(reactivated["prior_version"], first["version_id"])
        reactivation_rollback = rollback_champion(db, 1, now=9,
            expected_version_id=reactivated["version_id"])
        self.assertTrue(reactivation_rollback["rolled_back"])
        self.assertEqual(champion(db, 1)["version_id"], first["version_id"])
        self.assertEqual(db.execute("SELECT count(*) FROM btc_learning_champion_events").fetchone()[0], 7)
        db.close()

    def test_automatic_model_qualification_requires_cost_stressed_paper_edge(self):
        candidate = {"brier":.20,"paper_performance":{"overall":{"trades":80,
            "stress_24bps_net_bps":120,"profit_factor":1.2}}}
        result = {"holdout_non_overlapping":True,"n_test":250,"direction_gate":True,
            "candidate":"logistic","models":{"logistic":candidate},
            "incumbent":{"brier":.205},"baseline":{"brier":.21}}
        self.assertTrue(qualify_model(result)["qualified"])
        candidate["paper_performance"]["overall"]["stress_24bps_net_bps"] = -1
        self.assertFalse(qualify_model(result)["qualified"])

    def test_explicit_training_request_bypasses_daily_incremental_bar_threshold(self):
        self.assertTrue(training_due(True, False, ("ready", 100), 0))
        self.assertTrue(training_due(False, True, None, 0))
        self.assertFalse(training_due(False, True, ("ready", 100), 1439))
        self.assertTrue(training_due(False, True, ("ready", 100), 1440))

    def test_persistent_training_request_runs_and_saves_worker_result(self):
        db = sqlite3.connect(":memory:")
        journal(db)
        import btc_autonomy
        btc_autonomy.initialize(db, now=900)
        db.execute("INSERT INTO btc_learning_runs(id,at,cutoff,latest,state,report,models) "
                   "VALUES('prior',900,0,0,'shadow testing','{}','{}')")
        request = btc_autonomy.enqueue(db, kind="training", title="test candidate",
            hypothesis="test durable handoff", experiment=None, evidence_ids=[],
            params={"horizon":5,"incumbent_run":"prior"}, now=1000)

        def train(connection, force=False):
            self.assertTrue(force)
            self.assertEqual(connection.execute("SELECT state FROM btc_improvement_queue WHERE id=?",
                                                (request["queue_id"],)).fetchone()[0], "running")
            connection.execute("INSERT INTO btc_learning_runs(id,at,cutoff,latest,state,report,models) "
                "VALUES('candidate',1001,1,2,'shadow testing','{\"training\":true}','{}')")
            connection.commit()

        with patch("btc_learning.cycle", side_effect=train) as run:
            self.assertTrue(btc_learning.run_training_request(db))
        run.assert_called_once_with(db, force=True)
        state, result = db.execute("SELECT state,result_json FROM btc_improvement_queue WHERE id=?",
                                   (request["queue_id"],)).fetchone()
        self.assertEqual(state, "completed")
        self.assertEqual(json.loads(result)["run_id"], "candidate")
        db.close()

    def test_promoted_volatility_feature_is_applied_and_versioned_on_forecast(self):
        db = sqlite3.connect(":memory:")
        journal(db)
        model = {"kind":"logistic","center":[0]*8,"scale":[1]*8,
                 "coef":[0]*8,"intercept":1.0}
        registered = register_champion(db, horizon=1, run_id="train-1", model_name="logistic",
            model=model, feature_config={"version":"features-v1",
                "fallbacks":{"wide_range_fallback":True},"baseline_probability":.5},
            validation={"holdout_n":240}, now=10)
        end = (int(__import__("time").time()) // 60) * 60 - 60
        candles = [candle(end - 15*60 + i*60) for i in range(16)]
        candles[-1] = (end, 100, 104, 96, 100, 1)
        forward(db, candles, "run-live", {"1":{"model":model,"baseline":.6}}, now=end+80)
        saved = db.execute("SELECT probability,action,model_version FROM btc_learning_predictions").fetchone()
        self.assertEqual(saved[0], .5)
        self.assertEqual(saved[1], "NO TRADE")
        self.assertEqual(saved[2], registered["version_id"])
        event = json.loads(db.execute("SELECT payload FROM btc_agent_decision_events WHERE event_type='PREDICTION_ISSUED'").fetchone()[0])
        self.assertEqual(event["feature_version"], __import__("hashlib").sha256(
            json.dumps(champion(db,1)["feature_config"],sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()[:16])
        db.close()

    def test_learning_cycle_commits_between_write_stages(self):
        class Connection:
            def __init__(self):
                self.raw = sqlite3.connect(":memory:")
                self.commits = 0
                self.raw.executescript("""
                    CREATE TABLE btc_learning_runs(id TEXT,latest INTEGER,models TEXT,at INTEGER,state TEXT);
                    CREATE TABLE btc_direction_reviews(review_id INTEGER PRIMARY KEY,created_at_utc REAL);
                    CREATE TABLE stage_checkpoints(name TEXT);
                """)
                now = int(__import__("time").time())
                latest = (now // 60) * 60 - 120
                self.raw.execute("INSERT INTO btc_learning_runs VALUES ('ready',?,?,?,'shadow testing')",
                                 (latest, "{}", now - 10))
                self.raw.commit()

            @property
            def in_transaction(self):
                return self.raw.in_transaction

            def execute(self, *args, **kwargs):
                return self.raw.execute(*args, **kwargs)

            def commit(self):
                self.commits += 1
                self.raw.commit()

        conn = Connection()
        t = (int(__import__("time").time()) // 60) * 60 - 60
        live = [candle(t)]

        def stage(name, result=None):
            self.assertFalse(conn.in_transaction, name + " inherited a previous write transaction")
            conn.execute("INSERT INTO stage_checkpoints VALUES (?)", (name,))
            return result

        with patch("btc_learning.bars", return_value=live), \
             patch("btc_learning.score", side_effect=lambda *_: stage("score")), \
             patch("btc_learning.forward", side_effect=lambda *_: stage("forward")), \
             patch("btc_learning.review_feedback", side_effect=lambda *_: stage("feedback")), \
             patch("btc_learning.autonomous_step", side_effect=lambda *_: stage("autonomous")), \
             patch("btc_learning.strategy_step", side_effect=lambda *_: stage("strategy")), \
             patch("btc_direction_review.persist", side_effect=lambda *_: stage("direction review")), \
             patch("btc_learning.paper_ledger.consolidate", side_effect=lambda *_: stage("ledger", 1)), \
             patch("btc_learning.paper_ledger.publish"), \
             patch("btc_learning.lead.execute_next", side_effect=lambda *_: stage("lead research")), \
             patch("btc_learning.lead.forward_followup", side_effect=lambda *_: stage("follow-up")), \
             patch("btc_learning.lead.abstention_step", side_effect=lambda *_: stage("abstention")), \
             patch("btc_learning.publish"):
            btc_learning.cycle(conn)

        names = [row[0] for row in conn.execute("SELECT name FROM stage_checkpoints")]
        self.assertEqual(names, ["score", "forward", "feedback", "direction review"])
        self.assertGreaterEqual(conn.commits, len(names))
        conn.raw.close()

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

    def test_legacy_direction_is_scored_without_simulated_fill(self):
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
                             "analysis_only_no_simulated_fill")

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
