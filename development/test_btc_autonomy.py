from contextlib import closing
import json
import math
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import btc_autonomy as autonomy


def _response(items, text="", ident="response"):
    usage = SimpleNamespace(input_tokens=20, output_tokens=10,
                            input_tokens_details=SimpleNamespace(cached_tokens=0))
    return SimpleNamespace(output=items, output_text=text, status="completed", usage=usage,
                           id=ident, model="test-model")


class BtcAutonomyTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        autonomy.initialize(self.db, now=1000)

    def tearDown(self):
        self.db.close()

    def test_mission_is_persisted_and_not_overwritten_on_restart(self):
        original = self.db.execute("SELECT value FROM btc_autonomy_config WHERE key='mission'").fetchone()[0]
        self.assertIn("Continue researching, learning and improving", original)
        self.db.execute("UPDATE btc_autonomy_config SET value='owner revision' WHERE key='mission'")
        autonomy.initialize(self.db, now=2000)
        self.assertEqual(self.db.execute("SELECT value FROM btc_autonomy_config WHERE key='mission'").fetchone()[0],
                         "owner revision")

    def test_current_controller_initialization_is_read_only(self):
        self.db.commit()
        before = self.db.execute("SELECT due_at_utc,reason FROM btc_autonomy_schedule WHERE id=1").fetchone()
        autonomy.initialize(self.db, now=2000)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT due_at_utc,reason FROM btc_autonomy_schedule WHERE id=1").fetchone(),
                         before)

    def test_status_is_read_only_and_does_not_hold_a_writer_transaction(self):
        self.db.commit()
        result = autonomy.status(self.db)
        self.assertTrue(result["enabled"])
        self.assertFalse(self.db.in_transaction)

    def test_status_on_uninitialized_database_does_not_create_schema(self):
        with closing(sqlite3.connect(":memory:")) as db:
            result = autonomy.status(db)
            self.assertFalse(result["enabled"])
            self.assertFalse(db.in_transaction)
            self.assertEqual(db.execute("select count(*) from sqlite_master where type='table'").fetchone()[0], 0)

    def test_not_due_monitor_step_does_not_hold_writer_transaction(self):
        now = 10000
        autonomy.initialize(self.db, now=now)
        self.db.executescript("""
            CREATE TABLE btc_learning_runs(id TEXT,state TEXT,at REAL,report TEXT);
            CREATE TABLE btc_learning_predictions(horizon INTEGER,candle INTEGER,probability REAL,
                benchmark REAL,actual INTEGER,action TEXT,realized_bps REAL);
            CREATE TABLE btc_minute_bars(t INTEGER);
        """)
        self.db.execute("INSERT INTO btc_autonomy_runs(started_at_utc,completed_at_utc,trigger,state,audit_json) "
                        "VALUES(?,?,?,'completed','{}')", (now, now, "prior review"))
        self.db.execute("UPDATE btc_autonomy_schedule SET due_at_utc=? WHERE id=1", (now + 3600,))
        self.db.commit()

        result = autonomy.step(self.db, gateway=None, now=now + 1)

        self.assertFalse(result["consulted"])
        self.assertFalse(self.db.in_transaction)

    def test_schema_initialization_does_not_interrupt_other_worker_and_recovery_is_explicit(self):
        run_id = self.db.execute("""INSERT INTO btc_autonomy_runs(started_at_utc,trigger,state,audit_json)
            VALUES (1000,'test','running','{}')""").lastrowid
        task = autonomy.enqueue(self.db, kind="experiment", title="Recovery test", hypothesis="test",
            experiment="one-minute-volatility", evidence_ids=[], now=1000)["queue_id"]
        self.db.execute("UPDATE btc_improvement_queue SET state='running' WHERE id=?", (task,))
        autonomy.initialize(self.db, now=1100)
        self.assertEqual(self.db.execute("SELECT state FROM btc_autonomy_runs WHERE id=?", (run_id,)).fetchone()[0], "running")
        self.assertEqual(self.db.execute("SELECT state FROM btc_improvement_queue WHERE id=?", (task,)).fetchone()[0], "running")
        autonomy.recover(self.db, now=1200)
        self.assertEqual(self.db.execute("SELECT state FROM btc_autonomy_runs WHERE id=?", (run_id,)).fetchone()[0], "interrupted")
        self.assertEqual(self.db.execute("SELECT state FROM btc_improvement_queue WHERE id=?", (task,)).fetchone()[0], "queued")

    def test_controller_upgrade_schedules_one_immediate_review(self):
        self.db.execute("UPDATE btc_autonomy_schedule SET due_at_utc=9000,reason='periodic review' WHERE id=1")
        self.db.execute("UPDATE btc_autonomy_config SET value='2' WHERE key='controller_version'")
        autonomy.initialize(self.db, now=2500)
        self.assertEqual(self.db.execute("SELECT due_at_utc,reason FROM btc_autonomy_schedule WHERE id=1").fetchone(),
                         (2500.0, "autonomy controller upgrade audit"))

    def test_queue_deduplicates_same_evidence_hypothesis(self):
        first = autonomy.enqueue(self.db, kind="experiment", title="Range test", hypothesis="Fallback may calibrate.",
            experiment="one-minute-volatility", evidence_ids=["e1"], now=1000)
        second = autonomy.enqueue(self.db, kind="experiment", title="Range test", hypothesis="Fallback may calibrate.",
            experiment="one-minute-volatility", evidence_ids=["e1"], now=1100)
        self.assertEqual(first["queue_id"], second["queue_id"])
        self.assertFalse(first["duplicate_suppressed"])
        self.assertTrue(second["duplicate_suppressed"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM btc_improvement_queue").fetchone()[0], 1)

    def test_rejected_experiment_retry_requires_200_new_matured_outcomes(self):
        self.db.execute("CREATE TABLE btc_learning_runs(id TEXT,state TEXT,at INTEGER)")
        self.db.execute("INSERT INTO btc_learning_runs VALUES ('run-a','shadow testing',1000)")
        self.db.execute("""CREATE TABLE btc_learning_predictions(
            run TEXT,candle INTEGER,horizon INTEGER,actual INTEGER)""")
        prior = autonomy.enqueue(self.db, kind="experiment", title="First range test", hypothesis="Test fallback.",
            experiment="one-minute-volatility", evidence_ids=["btc_learning_predictions:matured_through:60"], now=1000)
        self.db.execute("UPDATE btc_improvement_queue SET state='rejected',result_json=? WHERE id=?",
            (json.dumps({"model_run": "run-a"}), prior["queue_id"]))
        self.db.executemany("INSERT INTO btc_learning_predictions VALUES ('run-a',?,1,?)",
            [(120 + index * 60, index % 2) for index in range(199)])
        self.db.commit()
        args = {"title": "Reworded range test", "hypothesis": "Recheck fallback after new observations.",
            "experiment": "one-minute-volatility", "evidence_ids": ["btc_learning_predictions:forward_scored"]}
        blocked = autonomy._execute_tool(self.db, "propose_improvement", args, 1, 2000)
        self.assertTrue(blocked["duplicate_suppressed"])
        self.assertEqual(blocked["new_matured_outcomes"], 199)
        self.assertEqual(self.db.execute("SELECT count(*) FROM btc_improvement_queue").fetchone()[0], 1)

        self.db.execute("INSERT INTO btc_learning_predictions VALUES ('run-a',12060,1,1)")
        self.db.commit()
        retried = autonomy._execute_tool(self.db, "propose_improvement", args, 1, 2100)
        self.assertFalse(retried["duplicate_suppressed"])
        self.assertEqual(retried["state"], "queued")
        self.assertEqual(self.db.execute("SELECT count(*) FROM btc_improvement_queue").fetchone()[0], 2)

    def test_rejected_experiment_may_retry_after_model_run_changes(self):
        self.db.execute("CREATE TABLE btc_learning_runs(id TEXT,state TEXT,at INTEGER)")
        self.db.execute("INSERT INTO btc_learning_runs VALUES ('run-b','shadow testing',2000)")
        self.db.execute("CREATE TABLE btc_learning_predictions(run TEXT,candle INTEGER,horizon INTEGER,actual INTEGER)")
        prior = autonomy.enqueue(self.db, kind="experiment", title="Old range test", hypothesis="Test fallback.",
            experiment="one-minute-volatility", evidence_ids=["btc_learning_predictions:matured_through:60"], now=1000)
        self.db.execute("UPDATE btc_improvement_queue SET state='rejected',result_json=? WHERE id=?",
            (json.dumps({"model_run": "run-a"}), prior["queue_id"]))
        self.db.commit()
        result = autonomy._execute_tool(self.db, "propose_improvement", {
            "title": "New model range test", "hypothesis": "Recheck with a changed model.",
            "experiment": "one-minute-volatility", "evidence_ids": []}, 1, 2100)
        self.assertFalse(result["duplicate_suppressed"])
        self.assertEqual(result["state"], "queued")

    def test_replay_is_chronological_and_never_promotes(self):
        self.db.execute("CREATE TABLE btc_learning_runs(id TEXT,state TEXT,cutoff INTEGER,latest INTEGER,at INTEGER)")
        self.db.execute("INSERT INTO btc_learning_runs VALUES ('run-a','shadow testing',0,999999,1000)")
        self.db.execute("CREATE TABLE btc_learning_predictions(run TEXT,horizon INTEGER,candle INTEGER,actual INTEGER)")
        self.db.execute("INSERT INTO btc_learning_predictions VALUES ('run-a',1,200,0)")
        task = autonomy.enqueue(self.db, kind="experiment", title="Range test", hypothesis="test",
            experiment="one-minute-volatility", evidence_ids=[], now=1000)["queue_id"]
        rows = [{"candle": i * 60, "group": "wide range" if i % 2 == 0 else "normal range",
                 "p": .7, "b": .5, "actual": 0} for i in range(100)]
        with patch.object(autonomy.local_research, "research_rows", return_value=rows) as replay:
            result = autonomy._execute_experiment(self.db, task, now=5000)
        replay.assert_called_once_with(self.db, "run-a", 1, 0, 261, limit=1200)
        self.assertEqual(result["holdout_n"], 30)
        self.assertEqual(result["discovery_n"], 70)
        self.assertFalse(result["promoted"])
        self.assertEqual(self.db.execute("SELECT state FROM btc_improvement_queue WHERE id=?", (task,)).fetchone()[0],
                         "promising_unconfirmed")

    def test_feature_update_auto_promotes_only_after_independent_evidence_gate(self):
        import btc_learning
        btc_learning.journal(self.db)
        btc_learning.register_champion(self.db, horizon=1, run_id="old-run", model_name="logistic",
            model={"kind":"logistic","center":[0]*8,"scale":[1]*8,"coef":[0]*8,"intercept":1},
            feature_config={"version":"features-v1","fallbacks":{},"baseline_probability":.5},
            validation={"holdout_n":300}, now=1000)
        self.db.execute("INSERT INTO btc_learning_runs(id,at,cutoff,latest,state,report,models) "
                        "VALUES('run-a',1000,0,1000000,'shadow testing','{}','{}')")
        self.db.execute("INSERT INTO btc_learning_predictions(run,candle,horizon,actual) "
                        "VALUES('run-a',1000000,1,0)")
        self.db.commit()
        task = autonomy.enqueue(self.db, kind="experiment", title="Range fallback",
            hypothesis="Check the wide-range fallback", experiment="one-minute-volatility",
            evidence_ids=[], now=1000)["queue_id"]
        rows = [{"candle": i*60, "group":"wide range", "p":.9, "b":.5, "actual":0}
                for i in range(1,1001)]
        with patch.object(autonomy.local_research, "research_rows", return_value=rows):
            result = autonomy._execute_experiment(self.db, task, now=2000000)
        self.assertTrue(result["promoted"])
        current = btc_learning.champion(self.db, 1)
        self.assertTrue(current["feature_config"]["fallbacks"]["wide_range_fallback"])
        self.assertEqual(current["validation"]["holdout_n"], 300)
        self.assertEqual(self.db.execute("SELECT action FROM btc_learning_champion_events ORDER BY event_id DESC LIMIT 1").fetchone()[0],
                         "PROMOTE_FEATURE")

    def test_rollback_tool_refuses_stale_task_and_only_reverts_its_active_version(self):
        import btc_learning
        btc_learning.journal(self.db)
        feature_config = {"fallbacks": {}}
        base = btc_learning.register_champion(self.db, horizon=1, run_id="base", model_name="logistic",
            model={"coef": [0]}, feature_config=feature_config, validation={"holdout_n": 250}, now=1)
        old_promotion = btc_learning.register_champion(self.db, horizon=1, run_id="old", model_name="logistic",
            model={"coef": [1]}, feature_config=feature_config, validation={"holdout_n": 300}, now=2)
        stale_task = autonomy.enqueue(self.db, kind="experiment", title="Older promoted task",
            hypothesis="Rollback must be version-specific", experiment="one-minute-volatility",
            evidence_ids=["old-promotion"], now=3)["queue_id"]
        self.db.execute("UPDATE btc_improvement_queue SET state='promoted',result_json=? WHERE id=?",
            (autonomy._json({"horizon_minutes": 1, "promotion": {
                "promoted": True, "version_id": old_promotion["version_id"]}}), stale_task))
        newer = btc_learning.register_champion(self.db, horizon=1, run_id="newer", model_name="logistic",
            model={"coef": [2]}, feature_config=feature_config, validation={"holdout_n": 350}, now=4)

        refused = autonomy._execute_tool(self.db, "rollback_candidate", {"queue_id": stale_task}, 1, 5)
        self.assertFalse(refused["rolled_back"])
        self.assertIn("newer champion", refused["results"][1]["reason"])
        self.assertEqual(btc_learning.champion(self.db, 1)["version_id"], newer["version_id"])

        current_task = autonomy.enqueue(self.db, kind="experiment", title="Current promoted task",
            hypothesis="Current version may be safely rolled back", experiment="one-minute-volatility",
            evidence_ids=["new-promotion"], now=6)["queue_id"]
        self.db.execute("UPDATE btc_improvement_queue SET state='promoted',result_json=? WHERE id=?",
            (autonomy._json({"horizon_minutes": 1, "promotion": {
                "promoted": True, "version_id": newer["version_id"]}}), current_task))
        rolled = autonomy._execute_tool(self.db, "rollback_candidate", {"queue_id": current_task}, 2, 7)
        self.assertTrue(rolled["rolled_back"])
        self.assertEqual(btc_learning.champion(self.db, 1)["version_id"], old_promotion["version_id"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM btc_learning_champion_events").fetchone()[0], 4)

    def test_tool_validation_is_strict_and_bounded(self):
        with self.assertRaises(ValueError):
            autonomy._validate("train_candidate_model", {"horizon": True})
        with self.assertRaises(ValueError):
            autonomy._validate("run_backtest", {"queue_id": "x", "shell": "true"})
        with self.assertRaises(ValueError):
            autonomy._validate("inspect_trade_losses", {"source": "other", "side": "ALL", "limit": 1})
        self.assertIn("get_historical_data_catalog", autonomy.TOOL_MAP)
        self.assertIn("search_legacy_project_predictions", autonomy.TOOL_MAP)

    def test_autonomous_controller_can_inspect_catalog_and_quarantined_legacy_predictions(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            (data / "signals.json").write_text(json.dumps([{"id":"old-1","symbol":"BTC/USDT",
                "timestamp":"2026-06-27T00:00:00Z","side":"SELL","expectedDirection":"DOWN"}]))
            (data / "outcomes.json").write_text("[]")
            with patch("btc_historical.JARVEJ_ARCHIVE_DATA", data):
                legacy = autonomy._execute_tool(self.db,"search_legacy_project_predictions",
                    {"side":"ALL","limit":1},1,1000)
        with patch("btc_historical.catalog", return_value={"sources":[{"source":"verified test source"}]}):
            catalog = autonomy._execute_tool(self.db,"get_historical_data_catalog",{},1,1000)
        self.assertEqual(legacy["rows_returned"],1)
        self.assertIn("Math.random()",legacy["limitation"])
        self.assertEqual(catalog["sources"][0]["source"],"verified test source")

    def test_research_history_tool_returns_compact_provenance_and_measured_outcomes(self):
        result = {"horizon_results": {"1": {"holdout_n": 1205, "model_version": "candidate-v1",
            "candidate_model_artifact": {"path": ".jarvis/candidate-models/candidate-v1.json.gz"},
            "candidate": {"model": "LightGBM", "accuracy": .546, "brier": .2484,
                "paper_performance": {"overall": {"net_bps": -911.79,
                    "stress_24bps_net_bps": -1359.79, "max_drawdown_bps": 911.79, "trades": 56}}},
            "baseline": {"model": "LightGBM", "accuracy": .539, "brier": .2490,
                "paper_performance": {"overall": {"net_bps": -1356.36}}}}},
            "promotion": {"promoted": False, "reason": "Candidate failed cost gates."}}
        self.db.execute("""INSERT INTO btc_improvement_queue
            (id,created_at_utc,updated_at_utc,state,kind,title,hypothesis,experiment,evidence_json,
             params_json,result_json,dedupe_key)
            VALUES ('mtf-1',1000,1100,'completed','offline_research','MTF context','Compare context',
                'btc-mtf-context-v1','[\"dataset:sha256\"]','{}',?,'dedupe-mtf')""", (json.dumps(result),))
        self.db.execute("INSERT INTO btc_autonomy_config VALUES ('research_history_enabled','1',1200)")
        history = autonomy._execute_tool(self.db, "get_research_history", {"limit": 5, "kind": "ALL"}, 1, 1200)
        item = history["records"][0]
        self.assertEqual(item["source_ref"], "btc_improvement_queue:mtf-1")
        self.assertEqual(item["evidence_refs"], ["dataset:sha256"])
        self.assertEqual(item["horizons"]["1"]["candidate"]["net_bps"], -911.79)
        self.assertEqual(item["horizons"]["1"]["candidate"]["brier"], .2484)
        self.assertEqual(item["horizons"]["1"]["model_version"], "candidate-v1")
        self.assertEqual(item["horizons"]["1"]["reason"], "Candidate failed cost gates.")
        self.assertFalse(item["horizons"]["1"]["promoted"])
        self.assertIn("get_research_history", autonomy.TOOL_MAP)
        with self.assertRaises(ValueError):
            autonomy._validate("get_research_history", {"limit": 6, "kind": "ALL"})

    def test_model_selected_tool_call_is_journaled_and_persisted(self):
        call = SimpleNamespace(type="function_call", call_id="call-1", name="inspect_capabilities",
            arguments="{}", model_dump=lambda **_: {"type": "function_call", "call_id": "call-1",
                "name": "inspect_capabilities", "arguments": "{}"})
        message = SimpleNamespace(type="message", model_dump=lambda **_: {"type": "message", "content": []})
        report = {key: "verified" for key in autonomy.PLAN_SCHEMA["schema"]["required"]}
        report["required_research_tools"] = ["inspect_capabilities"]
        saved_research = {"horizon_results": {"1": {"holdout_n": 250,
            "candidate": {"model": "candidate", "accuracy": .54, "brier": .24},
            "baseline": {"model": "baseline", "accuracy": .52, "brier": .25}}}}
        self.db.execute("""INSERT INTO btc_improvement_queue
            (id,created_at_utc,updated_at_utc,state,kind,title,hypothesis,experiment,evidence_json,
             params_json,result_json,dedupe_key)
            VALUES ('prior-research',1000,1500,'completed','offline_research','Prior MTF test',
                'Compare multi timeframe features','btc-mtf-context-v1','[\"prior:dataset\"]','{}',?,'prior-key')""",
            (json.dumps(saved_research),))
        self.db.execute("INSERT INTO btc_autonomy_config VALUES ('research_history_enabled','1',1500)")
        self.db.commit()

        class Gateway:
            def __init__(gateway_self):
                gateway_self.calls = []
            def model_request(gateway_self, **kwargs):
                gateway_self.calls.append(kwargs)
                if len(gateway_self.calls) == 1:
                    return _response([call], ident="first")
                return _response([message], json.dumps(report), ident="final")
            def rates(gateway_self):
                return 1, 2, .5

        gateway = Gateway()
        result = autonomy.run_controller(self.db, gateway, "test audit", autonomy.audit(self.db, 2000), now=2000)
        self.assertEqual(result["state"], "completed", result)
        self.assertEqual(self.db.execute("SELECT name FROM btc_autonomy_tool_calls").fetchone()[0], "inspect_capabilities")
        self.assertIn("function_call_output", json.dumps(gateway.calls[1]["payload"]))
        self.assertIn(autonomy.MISSION, gateway.calls[1]["instructions"])
        payload = json.loads(gateway.calls[0]["payload"][0]["content"])
        self.assertEqual(payload["recent_research"][0]["horizons"]["1"]["candidate"]["brier"], .24)
        self.assertIn("get_research_history", gateway.calls[0]["instructions"])

    def test_new_research_history_tool_is_opt_in_and_keeps_deployed_version_by_default(self):
        self.assertFalse(autonomy._research_history_enabled(self.db))
        self.assertNotIn("get_research_history", [tool["name"] for tool in autonomy._available_tools(self.db)])
        self.assertEqual(self.db.execute("SELECT value FROM btc_autonomy_config WHERE key='controller_version'").fetchone()[0], "3")
        result = autonomy._execute_tool(self.db, "get_research_history", {"limit": 5, "kind": "ALL"}, 1, 1200)
        self.assertFalse(result["available"])
        self.db.execute("INSERT INTO btc_autonomy_config VALUES ('research_history_enabled','1',1200)")
        self.assertIn("get_research_history", [tool["name"] for tool in autonomy._available_tools(self.db)])
        autonomy.initialize(self.db, now=1300)
        self.assertEqual(self.db.execute("SELECT value FROM btc_autonomy_config WHERE key='controller_version'").fetchone()[0], "4")

    def test_dashboard_research_history_includes_saved_horizon_comparison_and_versions(self):
        report = {"horizon_results": {"1": {"holdout_n": 1205, "model_version": "mtf-v1",
            "baseline": {"model": "LightGBM", "accuracy": .5386, "brier": .24899,
                "paper_performance": {"overall": {"net_bps": -1356.36}}},
            "candidate": {"model": "LightGBM", "accuracy": .5461, "brier": .24845,
                "balanced_accuracy": .546, "log_loss": .245, "class_recalls": {"UP": .4},
                "directional_prediction_fraction": .12,
                "paper_performance": {"overall": {"net_bps": -911.79}}},
            "promotion": {"promoted": False, "reason": "Negative modeled P&L."}}}}
        for ident, title in (("history-a", "MTF result A"), ("history-b", "MTF result B")):
            self.db.execute("""INSERT INTO btc_improvement_queue
                (id,created_at_utc,updated_at_utc,state,kind,title,hypothesis,experiment,evidence_json,
                 params_json,result_json,dedupe_key)
                VALUES (?,1000,1100,'completed','offline_research',?,'causal MTF test',
                    'btc-mtf-context-v1','[\"dataset:hash\"]','{}',?,?)""",
                (ident, title, json.dumps(report), ident+"-dedupe"))
        self.db.commit()
        status = autonomy.status(self.db)
        records = status["research_history"]["records"]
        self.assertEqual({row["id"] for row in records}, {"history-a", "history-b"})
        result = next(row for row in records if row["id"] == "history-a")["horizons"]["1"]
        self.assertEqual(result["holdout_n"], 1205)
        self.assertEqual(result["model_version"], "mtf-v1")
        self.assertEqual(result["baseline"]["accuracy"], .5386)
        self.assertEqual(result["candidate"]["accuracy"], .5461)
        self.assertEqual(result["candidate"]["balanced_accuracy"], .546)
        self.assertEqual(result["candidate"]["log_loss"], .245)
        self.assertEqual(result["candidate"]["class_recalls"], {"UP": .4})
        self.assertEqual(result["candidate"]["directional_prediction_fraction"], .12)
        self.assertEqual(result["reason"], "Negative modeled P&L.")
        self.assertEqual(result["baseline"]["net_bps"], -1356.36)
        self.assertEqual(result["candidate"]["net_bps"], -911.79)
        self.assertFalse(result["promoted"])

    def test_modeled_net_deterioration_triggers_research_only_with_two_sufficient_windows(self):
        self.db.execute("""CREATE TABLE btc_learning_predictions(
            run TEXT,candle INTEGER,horizon INTEGER,probability REAL,benchmark REAL,
            actual INTEGER,realized_bps REAL,action TEXT)""")
        for index in range(220):
            net = 5.0 if index < 120 else -30.0
            self.db.execute("INSERT INTO btc_learning_predictions VALUES (?,?,?,?,?,?,?,?)",
                ("run-a", (index + 1) * 60, 1, .6, .5, 1, net, "LONG"))
        now = 100000
        self.db.execute("""INSERT INTO btc_autonomy_runs
            (started_at_utc,completed_at_utc,trigger,state,audit_json)
            VALUES (?,?,'prior review','completed','{}')""", (now - 7200, now - 7190))
        self.db.execute("UPDATE btc_autonomy_schedule SET due_at_utc=? WHERE id=1", (now + 86400,))
        self.db.commit()

        with patch.object(autonomy, "run_controller", return_value={"state": "completed"}) as run:
            result = autonomy.step(self.db, gateway=object(), now=now)

        self.assertTrue(result["consulted"])
        run.assert_called_once()
        payload = run.call_args.args[3]
        self.assertTrue(any("cost-modeled forecast net expectancy deteriorated" in item
            for item in payload["automatic_triggers"]))
        self.assertEqual(payload["prediction_performance"]["1"]["recent"]["net_scored"], 100)
        self.assertEqual(payload["prediction_performance"]["1"]["preceding"]["net_scored"], 100)

    def test_modeled_net_deterioration_does_not_trigger_with_insufficient_preceding_window(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("""CREATE TABLE btc_learning_predictions(
                run TEXT,candle INTEGER,horizon INTEGER,probability REAL,benchmark REAL,
                actual INTEGER,realized_bps REAL,action TEXT)""")
            for index in range(80):
                db.execute("INSERT INTO btc_learning_predictions VALUES (?,?,?,?,?,?,?,?)",
                    ("run-a", (index + 1) * 60, 1, .6, .5, 1, -30.0, "LONG"))
            db.commit()
            metric = autonomy._prediction_errors(db, 1)
        self.assertEqual(metric["recent"]["net_scored"], 80)
        self.assertEqual(metric["preceding"]["net_scored"], 0)

    def test_closed_paper_performance_keeps_only_persisted_closed_positions_and_separate_source(self):
        self.db.execute("""CREATE TABLE btc_paper_positions(
            position_id TEXT,state TEXT,side TEXT,net_return_bps REAL,exit_at_utc REAL)""")
        for index in range(100):
            self.db.execute("INSERT INTO btc_paper_positions VALUES (?,?,?,?,?)",
                (f"p-{index:03d}", "POSITION_CLOSED", "LONG", 8.0 if index < 50 else -24.0, index+1))
        self.db.execute("INSERT INTO btc_paper_positions VALUES ('open','POSITION_OPEN','SHORT',NULL,NULL)")
        self.db.commit()
        result = autonomy._closed_paper_performance(self.db)
        self.assertEqual(result["source"], "btc_paper_positions")
        self.assertEqual(result["recent"]["closed_positions"], 50)
        self.assertEqual(result["preceding"]["closed_positions"], 50)
        self.assertEqual(result["recent"]["mean_net_bps"], -24.0)
        self.assertEqual(result["preceding"]["mean_net_bps"], 8.0)
        self.assertIn("not exchange fills", result["limitation"])

    def test_closed_paper_loss_deterioration_is_an_autonomous_review_trigger(self):
        self.db.execute("""CREATE TABLE btc_paper_positions(
            position_id TEXT,state TEXT,side TEXT,net_return_bps REAL,exit_at_utc REAL)""")
        self.db.execute("""CREATE TABLE btc_learning_predictions(
            run TEXT,candle INTEGER,horizon INTEGER,probability REAL,benchmark REAL,
            actual INTEGER,realized_bps REAL,action TEXT)""")
        for index in range(100):
            net = 8.0 if index < 50 else -24.0
            self.db.execute("INSERT INTO btc_paper_positions VALUES (?,?,?,?,?)",
                (f"closed-{index:03d}", "POSITION_CLOSED", "SHORT", net, index+1))
        now = 100000
        self.db.execute("""INSERT INTO btc_autonomy_runs
            (started_at_utc,completed_at_utc,trigger,state,audit_json)
            VALUES (?,?,'prior review','completed','{}')""", (now - 7200, now - 7190))
        self.db.execute("UPDATE btc_autonomy_schedule SET due_at_utc=? WHERE id=1", (now + 86400,))
        self.db.commit()

        with patch.object(autonomy, "run_controller", return_value={"state": "completed"}) as run:
            result = autonomy.step(self.db, gateway=object(), now=now)

        self.assertTrue(result["consulted"])
        payload = run.call_args.args[3]
        self.assertEqual(payload["closed_paper_performance"]["recent"]["closed_positions"], 50)
        self.assertTrue(any("Closed simulated paper-position net expectancy deteriorated" in item
            for item in payload["automatic_triggers"]))

    def test_rising_forecast_uncertainty_triggers_review_and_reports_reference_disagreement(self):
        self.db.execute("""CREATE TABLE btc_learning_predictions(
            run TEXT,candle INTEGER,horizon INTEGER,probability REAL,benchmark REAL,
            actual INTEGER,realized_bps REAL,action TEXT)""")
        for index in range(220):
            probability = .65 if index < 120 else .51
            self.db.execute("INSERT INTO btc_learning_predictions VALUES (?,?,?,?,?,?,?,?)",
                ("run-u", (index+1)*60, 1, probability, .4, 0, None, "LONG"))
        now = 100000
        self.db.execute("""INSERT INTO btc_autonomy_runs
            (started_at_utc,completed_at_utc,trigger,state,audit_json)
            VALUES (?,?,'prior review','completed','{}')""", (now - 7200, now - 7190))
        self.db.execute("UPDATE btc_autonomy_schedule SET due_at_utc=? WHERE id=1", (now + 86400,))
        self.db.commit()

        with patch.object(autonomy, "run_controller", return_value={"state": "completed"}) as run:
            result = autonomy.step(self.db, gateway=object(), now=now)

        payload = run.call_args.args[3]
        self.assertTrue(result["consulted"])
        self.assertTrue(any("forecast uncertainty increased" in item
            for item in payload["automatic_triggers"]))
        recent = payload["prediction_performance"]["1"]["recent"]
        self.assertAlmostEqual(recent["mean_uncertainty"], .98)
        self.assertEqual(recent["reference_direction_disagreement"], 1.0)

    def test_capability_report_does_not_claim_live_ensemble_disagreement(self):
        result = autonomy._execute_tool(self.db, "identify_missing_features", {}, 1, 1000)
        self.assertTrue(any("live per-model ensemble probabilities" in item
            for item in result["unavailable_or_unverified"]))
        self.assertIn("no synthetic values are substituted", result["policy"])

    def test_market_regime_detector_requires_fresh_contiguous_candles_and_flags_material_shift(self):
        self.db.execute("CREATE TABLE btc_minute_bars(t INTEGER PRIMARY KEY,c REAL)")
        now = 100000
        close = 100.0
        for index in range(241):
            self.db.execute("INSERT INTO btc_minute_bars VALUES (?,?)", (now - (240-index)*60, close))
            if index < 225:
                close *= math.exp(.001)
            else:
                close *= math.exp(.003)
        self.db.commit()
        result = autonomy._market_regime(self.db, now=now)
        self.assertTrue(result["available"], result)
        self.assertTrue(result["material_shift"], result)
        self.assertGreaterEqual(result["volatility_ratio"], 2.5)
        self.assertEqual(result["instrument"], "BTCUSD")

    def test_market_regime_detector_withholds_on_gaps_stale_data_and_short_history(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE btc_minute_bars(t INTEGER PRIMARY KEY,c REAL)")
            self.assertFalse(autonomy._market_regime(db, now=100000)["available"])
            for index in range(241):
                stamp = 100000 - (240-index)*60
                if index >= 120:
                    stamp += 60
                db.execute("INSERT INTO btc_minute_bars VALUES (?,?)", (stamp, 100+index))
            db.commit()
            gapped = autonomy._market_regime(db, now=100000)
            self.assertFalse(gapped["available"])
            db.execute("DELETE FROM btc_minute_bars")
            for index in range(241):
                db.execute("INSERT INTO btc_minute_bars VALUES (?,?)", (100000-3600-(240-index)*60, 100+index))
            db.commit()
            stale = autonomy._market_regime(db, now=100000)
        self.assertFalse(stale["available"])
        self.assertIn("stale", stale["reason"])

    def test_model_report_is_followed_by_a_forced_allowlisted_experiment_proposal(self):
        self.db.execute("CREATE TABLE btc_learning_runs(id TEXT,at INTEGER,cutoff INTEGER,latest INTEGER,state TEXT,report TEXT,models TEXT)")
        self.db.execute("INSERT INTO btc_learning_runs VALUES ('r',1000,0,9000,'shadow testing','{}','{}')")
        self.db.execute("""CREATE TABLE btc_learning_predictions(
            run TEXT,candle INTEGER,horizon INTEGER,probability REAL,benchmark REAL,actual INTEGER,
            issued_at REAL)""")
        report = {key: "A measurable forecast weakness is present." for key in autonomy.PLAN_SCHEMA["schema"]["required"]}
        report["required_research_tools"] = ["inspect_model_performance", "propose_improvement", "run_historical_replay"]
        inspect = SimpleNamespace(type="function_call", call_id="inspect-1", name="inspect_capabilities",
            arguments="{}", model_dump=lambda **_: {"type": "function_call", "call_id": "inspect-1",
                "name": "inspect_capabilities", "arguments": "{}"})
        proposal = SimpleNamespace(type="function_call", call_id="proposal-1", name="propose_improvement",
            arguments=json.dumps({"title": "Range fallback diagnostic", "hypothesis": "Test a fixed baseline fallback in wide ranges.",
                "experiment": "one-minute-volatility", "evidence_ids": ["btc_learning_predictions:forward_scored"]}))

        class Gateway:
            def __init__(gateway_self):
                gateway_self.calls = []
            def model_request(gateway_self, **kwargs):
                gateway_self.calls.append(kwargs)
                if len(gateway_self.calls) == 1:
                    return _response([inspect], ident="inspect")
                if len(gateway_self.calls) == 2:
                    return _response([SimpleNamespace(type="message")], json.dumps(report), ident="report")
                return _response([proposal], ident="proposal")
            def rates(gateway_self):
                return 1, 2, .5

        gateway = Gateway()
        result = autonomy.run_controller(self.db, gateway, "initial", {"prediction_records": {"scored": 40}}, now=2000)
        self.assertEqual(len(gateway.calls), 3)
        self.assertEqual(gateway.calls[2]["tool_choice"], {"type": "function", "name": "propose_improvement"})
        self.assertEqual(result["receipt"]["requests"], 3, result)
        self.assertEqual(result["report"]["autonomous_execution"]["state"], "withheld")
        self.assertEqual(self.db.execute("select count(*) from btc_improvement_queue where kind='experiment'").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT state FROM btc_autonomy_runs").fetchone()[0], "completed")

    def test_training_request_is_durable_until_completed(self):
        item = autonomy.enqueue(self.db, kind="training", title="Train 5m", hypothesis="Walk-forward candidate",
            evidence_ids=[], params={"horizon": 5}, now=1000)
        self.assertEqual(autonomy.training_request(self.db)["id"], item["queue_id"])
        autonomy.complete_training_request(self.db, item["queue_id"], {"run_id": "r1"}, now=1200)
        self.assertIsNone(autonomy.training_request(self.db))
        self.assertEqual(self.db.execute("SELECT state FROM btc_improvement_queue").fetchone()[0], "completed")

    def test_feature_ablation_only_changes_candidate_and_is_used_in_replay(self):
        self.db.execute("CREATE TABLE btc_learning_runs(id TEXT,state TEXT,cutoff INTEGER,latest INTEGER,at INTEGER)")
        self.db.execute("INSERT INTO btc_learning_runs VALUES ('run-a','shadow testing',0,999999,1000)")
        self.db.execute("CREATE TABLE btc_learning_predictions(run TEXT,horizon INTEGER,candle INTEGER,actual INTEGER)")
        self.db.execute("INSERT INTO btc_learning_predictions VALUES ('run-a',1,200,0)")
        task = autonomy.enqueue(self.db, kind="experiment", title="Range test", hypothesis="test",
            experiment="one-minute-volatility", evidence_ids=[], now=1000)["queue_id"]
        changed = autonomy._execute_tool(self.db, "disable_candidate_feature",
            {"queue_id": task, "feature": "wide_range_fallback"}, 1, 1100)
        self.assertFalse(changed["enabled"])
        self.assertFalse(changed["champion_changed"])
        rows = [{"candle": i * 60, "group": "wide range" if i % 2 == 0 else "normal range",
                 "p": .7, "b": .5, "actual": 0} for i in range(100)]
        with patch.object(autonomy.local_research, "research_rows", return_value=rows):
            result = autonomy._execute_experiment(self.db, task, now=5000)
        self.assertFalse(result["candidate_feature_enabled"])
        self.assertAlmostEqual(result["candidate"]["model_brier"], result["incumbent"]["model_brier"])

    def test_training_queue_dispatches_only_through_local_learner(self):
        import btc_learning
        self.db.execute("CREATE TABLE btc_learning_runs(id TEXT,at INTEGER,state TEXT,report TEXT)")
        self.db.execute("INSERT INTO btc_learning_runs VALUES ('old',900,'shadow testing','{}')")
        task = autonomy.enqueue(self.db, kind="training", title="Train 5m", hypothesis="Walk-forward candidate",
            evidence_ids=[], params={"horizon": 5, "incumbent_run": "old"}, now=1000)["queue_id"]

        def train(conn, force=False):
            self.assertTrue(force)
            conn.execute("INSERT INTO btc_learning_runs VALUES ('new',1001,'shadow testing','{}')")
            conn.commit()

        with patch.object(btc_learning, "cycle", side_effect=train):
            self.assertTrue(btc_learning.run_training_request(self.db))
        state, report = self.db.execute("SELECT state,result_json FROM btc_improvement_queue WHERE id=?", (task,)).fetchone()
        self.assertEqual(state, "completed")
        self.assertEqual(json.loads(report)["run_id"], "new")


if __name__ == "__main__":
    unittest.main()
