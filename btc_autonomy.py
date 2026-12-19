"""Persistent, bounded OpenAI research controller for the Jarvej BTC agent."""
from datetime import datetime, timezone
import hashlib
import json
import math
import sqlite3
import time
import uuid

import btc_ai_research as local_research
import btc_ai_tools as evidence_tools
import btc_candle_intelligence as candle_intelligence


MISSION = """You are Jarvej, a personal quantitative BTC researcher and continuously improving AI.

Your responsibility is to independently understand the BTC market and improve your own analytical and predictive capabilities.

Continuously inspect your weaknesses.

Use all compatible historical knowledge and verified real-time market evidence.

When your predictions fail, investigate why.

When your strategies lose money, investigate whether the losses could have been reduced.

When you identify missing knowledge, retrieve it from available authorized sources.

When you identify missing capabilities, propose and test improvements.

When a feature is ineffective, evaluate whether disabling it improves independent performance.

Use OpenAI whenever complex reasoning, research or improvement planning is required.

Never blindly trust your own previous answers.

Learn from actual verified market outcomes.

Never force trades.

Protect capital and optimize independently validated risk-adjusted net paper performance.

Continue researching, learning and improving without requiring daily human instructions."""

EXPERIMENTS = {
    "one-minute-volatility": (1, "wide range", "Compare baseline fallback during unusually wide one-minute ranges."),
    "five-minute-trend": (5, "disagrees with trend", "Compare baseline fallback when a five-minute forecast conflicts with recent trend."),
}
MAX_TOOL_CALLS = 6
MAX_TOOL_OUTPUT = 7000
NORMAL_INTERVAL = 6 * 3600
MIN_API_INTERVAL = 3600
AUTONOMY_VERSION = "4"
DEPLOYED_AUTONOMY_VERSION = "3"


def _function(name, description, properties):
    return {"type": "function", "name": name, "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(properties), "additionalProperties": False}, "strict": True}


_experiment_enum = list(EXPERIMENTS)
_source_enum = ["pratik_trading", "agentdashboard", "gemini_delta"]
TOOLS = [
    _function("inspect_capabilities", "Inspect verified BTC runtime, storage, research tools and their boundaries.", {}),
    _function("get_live_market_data", "Read the latest persisted BTCUSD Delta market evidence and freshness.", {}),
    _function("get_historical_data", "Retrieve a small verified historical candle sample from one instrument/source.", {
        "instrument": {"type": "string", "enum": ["BTCUSD", "BTCUSDT"]},
        "timeframe": {"type": "string", "enum": sorted(evidence_tools.TIMEFRAMES)},
        "limit": {"type": "integer", "minimum": 1, "maximum": 30},
        "before_utc": {"type": "string"}}),
    _function("get_historical_data_catalog", "Inspect verified counts, provenance and quarantine status for recovered BTC history; no records are copied.", {}),
    _function("search_legacy_project_predictions", "Inspect bounded old BTC/USDT predictions; legacy outcomes are randomized/synthetic and must not be learned as verified results.", {
        "side": {"type": "string", "enum": ["ALL", "BUY", "SELL", "HOLD"]},
        "limit": {"type": "integer", "minimum": 1, "maximum": 10}}),
    _function("search_personal_memory", "Search a bounded set of historical BTC lessons; narratives are not verified labels.", {
        "query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 5}}),
    _function("inspect_prediction_errors", "Measure recent verified BTC forecast errors by horizon.", {
        "horizon": {"type": "integer", "enum": [1, 5, 15, 30, 60]}}),
    _function("inspect_trade_losses", "Inspect one historical ledger at a time; source units and instruments remain separate.", {
        "source": {"type": "string", "enum": _source_enum},
        "side": {"type": "string", "enum": ["ALL", "LONG", "SHORT"]},
        "limit": {"type": "integer", "minimum": 1, "maximum": 15}}),
    _function("inspect_candle_patterns", "Compare completed live Delta candle patterns with an exploratory chronological archive study. No trade qualification.", {
        "timeframe": {"type": "string", "enum": list(candle_intelligence.TIMEFRAMES)}}),
    _function("inspect_data_quality", "Read live market storage freshness and gap/conflict information.", {}),
    _function("inspect_model_performance", "Read actual forward-scored model performance and validation state.", {}),
    _function("inspect_strategy_performance", "Read saved BTC strategy validation and paper results with limitations.", {}),
    _function("get_research_history", "Retrieve bounded results from prior completed model and feature experiments to avoid repeating rejected work.", {
        "limit": {"type": "integer", "minimum": 1, "maximum": 5},
        "kind": {"type": "string", "enum": ["ALL", "offline_research", "experiment", "training"]}}),
    _function("identify_missing_features", "Compare available verified BTC inputs with currently evaluated capability groups.", {}),
    _function("propose_improvement", "Save a bounded historical diagnostic in Jarvej’s persistent research queue.", {
        "title": {"type": "string"}, "hypothesis": {"type": "string"},
        "experiment": {"type": "string", "enum": _experiment_enum},
        "evidence_ids": {"type": "array", "items": {"type": "string"}}}),
    _function("run_historical_replay", "Queue or execute an already-approved bounded local diagnostic by queue ID.", {
        "queue_id": {"type": "string"}}),
    _function("run_backtest", "Run the same bounded, chronological BTC forecast replay; this cannot place orders.", {
        "queue_id": {"type": "string"}}),
    _function("train_candidate_model", "Request an isolated local candidate training run through the learner worker.", {
        "horizon": {"type": "integer", "enum": [1, 5, 15, 30, 60]}}),
    _function("evaluate_candidate", "Read evaluation evidence for a queued experiment or candidate training request.", {
        "queue_id": {"type": "string"}}),
    _function("disable_candidate_feature", "Disable a feature only in an isolated candidate configuration; live champion is unchanged.", {
        "queue_id": {"type": "string"}, "feature": {"type": "string", "enum": ["trend_agreement", "wide_range_fallback"]}}),
    _function("enable_candidate_feature", "Enable a feature only in an isolated candidate configuration; live champion is unchanged.", {
        "queue_id": {"type": "string"}, "feature": {"type": "string", "enum": ["trend_agreement", "wide_range_fallback"]}}),
    _function("promote_validated_candidate", "Request paper-model promotion; promotion is refused unless independent gates are met.", {
        "queue_id": {"type": "string"}}),
    _function("rollback_candidate", "Roll back a paper candidate pointer if one has actually been promoted.", {
        "queue_id": {"type": "string"}}),
    _function("schedule_next_research", "Persist the next autonomous research time, between one hour and seven days.", {
        "delay_hours": {"type": "integer", "minimum": 1, "maximum": 168},
        "reason": {"type": "string"}}),
]
TOOL_MAP = {tool["name"]: tool for tool in TOOLS}

PLAN_SCHEMA = {"type": "json_schema", "name": "jarvej_improvement_report", "strict": True,
    "schema": {"type": "object", "properties": {
        "identified_problem": {"type": "string"},
        "supporting_evidence": {"type": "string"},
        "proposed_correction": {"type": "string"},
        "required_research_tools": {"type": "array", "items": {"type": "string"}},
        "expected_measurable_benefit": {"type": "string"},
        "validation_method": {"type": "string"}, "risks": {"type": "string"},
        "estimated_api_and_compute_cost": {"type": "string"}, "rollback_method": {"type": "string"}},
        "required": ["identified_problem", "supporting_evidence", "proposed_correction",
            "required_research_tools", "expected_measurable_benefit", "validation_method",
            "risks", "estimated_api_and_compute_cost", "rollback_method"],
        "additionalProperties": False}}


def initialize(conn, now=None):
    now = time.time() if now is None else now
    required = ("btc_autonomy_config", "btc_improvement_queue", "btc_autonomy_runs",
                "btc_autonomy_schedule", "btc_autonomy_tool_calls")
    existing = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?,?,?,?,?)", required)}
    target_version = AUTONOMY_VERSION if _research_history_enabled(conn) else DEPLOYED_AUTONOMY_VERSION
    if len(existing) == len(required):
        version = conn.execute("SELECT value FROM btc_autonomy_config WHERE key='controller_version'").fetchone()
        mission = conn.execute("SELECT value FROM btc_autonomy_config WHERE key='mission'").fetchone()
        schedule = conn.execute("SELECT 1 FROM btc_autonomy_schedule WHERE id=1").fetchone()
        if version and version[0] == target_version and mission and schedule:
            return
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_autonomy_config(
        key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at_utc REAL NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_improvement_queue(
        id TEXT PRIMARY KEY, created_at_utc REAL NOT NULL, updated_at_utc REAL NOT NULL,
        state TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, hypothesis TEXT NOT NULL,
        experiment TEXT, evidence_json TEXT NOT NULL, params_json TEXT NOT NULL,
        result_json TEXT, error TEXT, dedupe_key TEXT NOT NULL UNIQUE)""")
    conn.execute("CREATE INDEX IF NOT EXISTS btc_improvement_queue_due ON btc_improvement_queue(state,created_at_utc)")
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_autonomy_runs(
        id INTEGER PRIMARY KEY, started_at_utc REAL NOT NULL, completed_at_utc REAL,
        trigger TEXT NOT NULL, state TEXT NOT NULL, audit_json TEXT NOT NULL,
        report_json TEXT, receipt_json TEXT, error TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_autonomy_tool_calls(
        id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, call_id TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL, arguments_json TEXT NOT NULL, result_json TEXT NOT NULL,
        created_at_utc REAL NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_autonomy_schedule(
        id INTEGER PRIMARY KEY CHECK(id=1), due_at_utc REAL NOT NULL, reason TEXT NOT NULL,
        updated_at_utc REAL NOT NULL)""")
    conn.execute("INSERT OR IGNORE INTO btc_autonomy_config VALUES ('mission',?,?)", (MISSION, now))
    conn.execute("INSERT OR IGNORE INTO btc_autonomy_schedule VALUES (1,?,'initial autonomous audit',?)", (now, now))
    version = conn.execute("SELECT value FROM btc_autonomy_config WHERE key='controller_version'").fetchone()
    if not version or version[0] != target_version:
        conn.execute("INSERT OR REPLACE INTO btc_autonomy_config VALUES ('controller_version',?,?)",
                     (target_version, now))
        conn.execute("UPDATE btc_autonomy_schedule SET due_at_utc=?,reason=?,updated_at_utc=? WHERE id=1",
                     (now, "autonomy controller upgrade audit", now))


def recover(conn, now=None):
    """Recover only when the exclusive OpenAI monitor starts, never on learner reads."""
    now = time.time() if now is None else now
    conn.execute("UPDATE btc_autonomy_runs SET state='interrupted',completed_at_utc=?,error='Worker restarted during research' WHERE state='running'",
                 (now,))
    conn.execute("UPDATE btc_improvement_queue SET state='queued',updated_at_utc=?,error=NULL WHERE state='running'",
                 (now,))


def _json(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def _table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _research_history_enabled(conn):
    if not _table(conn, "btc_autonomy_config"):
        return False
    row = conn.execute("SELECT value FROM btc_autonomy_config WHERE key='research_history_enabled'").fetchone()
    return bool(row and row[0] == "1")


def _available_tools(conn):
    if _research_history_enabled(conn):
        return TOOLS
    return [tool for tool in TOOLS if tool["name"] != "get_research_history"]


def audit(conn, now=None):
    now = time.time() if now is None else now
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    result = {"agent_id": "jarvej-btc-intelligence", "as_of_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "supported_experiments": list(EXPERIMENTS), "available_tool_count": len(_available_tools(conn)),
        "live_real_orders": False, "code_deployment": False,
        "storage_tables": sorted(t for t in tables if t.startswith(("btc_market", "btc_learning", "btc_prediction", "btc_paper", "btc_agent", "btc_ai", "btc_improvement")))}
    if _table(conn, "btc_market_events"):
        row = conn.execute("SELECT count(*),max(received_at_utc_us) FROM btc_market_events").fetchone()
        result["persisted_market_events"] = {"count": row[0], "latest_receive_us": row[1]}
    if _table(conn, "btc_minute_bars"):
        row = conn.execute("SELECT count(*),min(t),max(t) FROM btc_minute_bars").fetchone()
        result["minute_bars"] = {"count": row[0], "first_utc": row[1], "latest_utc": row[2]}
    if _table(conn, "btc_learning_predictions"):
        row = conn.execute("""SELECT count(*),sum(actual IS NOT NULL),max(candle)
            FROM btc_learning_predictions""").fetchone()
        result["prediction_records"] = {"count": row[0] or 0, "scored": row[1] or 0, "latest_candle": row[2]}
    if _table(conn, "btc_learning_runs"):
        row = conn.execute("SELECT id,state,at,report FROM btc_learning_runs ORDER BY at DESC LIMIT 1").fetchone()
        if row:
            report = json.loads(row[3] or "{}")
            result["latest_model_run"] = {"id": row[0], "state": row[1], "at": row[2],
                "horizons": {key: {"n_test": value.get("n_test"), "direction_gate": value.get("direction_gate")}
                    for key, value in report.get("horizons", {}).items()}}
    if _table(conn, "btc_ai_assessments"):
        row = conn.execute("SELECT count(*),max(started),sum(state='failed') FROM btc_ai_assessments").fetchone()
        result["openai_assessments"] = {"count": row[0] or 0, "latest": row[1], "failed": row[2] or 0}
    queue = conn.execute("SELECT state,count(*) FROM btc_improvement_queue GROUP BY state").fetchall()
    result["improvement_queue"] = {state: count for state, count in queue}
    result["limitations"] = ["historical paper ledgers keep source provenance and are not combined",
        "unsupported news, liquidation and macro feeds are unavailable unless an authorized source appears",
        "paper champion changes are deterministic, versioned and restricted to independently qualified model or feature candidates; production source is never changed"]
    return result


def _prediction_errors(conn, horizon):
    if not _table(conn, "btc_learning_predictions"):
        return {"available": False, "horizon_minutes": horizon,
            "reason": "The forward-scored prediction ledger is not initialized."}
    rows = conn.execute("""SELECT candle,probability,benchmark,actual,action,realized_bps
        FROM btc_learning_predictions WHERE horizon=? AND actual IS NOT NULL
        ORDER BY candle DESC LIMIT 400""", (horizon,)).fetchall()
    if not rows:
        return {"available": False, "horizon_minutes": horizon, "reason": "No matured verified predictions."}
    rows.reverse()
    nonoverlap, last = [], -1
    for row in rows:
        if row[0] >= last:
            nonoverlap.append(row)
            last = row[0] + horizon * 60
    def metrics(group):
        n = len(group)
        if not n:
            return {"n": 0, "modeled_net_bps": 0.0, "net_scored": 0,
                "mean_modeled_net_bps": None, "negative_net_count": 0,
                "mean_uncertainty": None, "reference_direction_disagreement": None}
        net = [r[5] for r in group if r[5] is not None]
        uncertainty = [1 - 2 * abs(float(r[1]) - .5) for r in group]
        return {"n": n, "accuracy": sum((r[1] >= .5) == bool(r[3]) for r in group) / n,
            "brier": sum((r[1]-r[3])**2 for r in group) / n,
            "baseline_brier": sum((r[2]-r[3])**2 for r in group) / n,
            "direction_errors": sum((r[1] >= .5) != bool(r[3]) for r in group),
            "modeled_net_bps": sum(net), "net_scored": len(net),
            "mean_modeled_net_bps": sum(net) / len(net) if net else None,
            "negative_net_count": sum(value < 0 for value in net),
            "mean_uncertainty": sum(uncertainty) / len(uncertainty),
            "reference_direction_disagreement": sum((r[1] >= .5) != (r[2] >= .5)
                for r in group) / n}
    return {"available": True, "horizon_minutes": horizon, "recent": metrics(nonoverlap[-100:]),
        "preceding": metrics(nonoverlap[-200:-100]), "latest_candle": nonoverlap[-1][0],
        "limitation": "Forward-scored local paper forecasts with modeled costs, not exchange fills."}


def _model_performance(conn):
    if not _table(conn, "btc_learning_runs"):
        return {"available": False, "reason": "Local learner has not initialized."}
    row = conn.execute("SELECT id,state,report FROM btc_learning_runs ORDER BY at DESC LIMIT 1").fetchone()
    return {"available": bool(row), "run_id": row[0] if row else None, "state": row[1] if row else None,
        "report": json.loads(row[2] or "{}") if row else {},
        "promotion": "Candidates remain in shadow evaluation; no real-money deployment."}


def _closed_paper_performance(conn):
    if not _table(conn, "btc_paper_positions"):
        return {"available": False, "source": "btc_paper_positions",
            "reason": "The append-only paper-position ledger is not initialized."}
    rows = conn.execute("""SELECT side,net_return_bps,exit_at_utc FROM btc_paper_positions
        WHERE state='POSITION_CLOSED' AND net_return_bps IS NOT NULL
        ORDER BY exit_at_utc DESC,position_id DESC LIMIT 200""").fetchall()
    rows.reverse()
    def summarize(group):
        values = [float(row[1]) for row in group if row[1] is not None and math.isfinite(float(row[1]))]
        return {"closed_positions": len(values), "net_bps": sum(values),
            "mean_net_bps": sum(values) / len(values) if values else None,
            "losing_positions": sum(value < 0 for value in values)}
    return {"available": True, "source": "btc_paper_positions",
        "recent": summarize(rows[-50:]), "preceding": summarize(rows[-100:-50]),
        "limitation": "Closed simulated paper positions only; not exchange fills or cash P&L."}


def _market_regime(conn, now=None):
    now = time.time() if now is None else float(now)
    if not _table(conn, "btc_minute_bars"):
        return {"available": False, "reason": "Persisted completed BTC minute candles are unavailable."}
    columns = {row[1] for row in conn.execute("PRAGMA table_info(btc_minute_bars)")}
    if not {"t", "c"}.issubset(columns):
        return {"available": False, "reason": "Persisted minute-candle schema is incomplete."}
    rows = conn.execute("SELECT t,c FROM btc_minute_bars ORDER BY t DESC LIMIT 241").fetchall()
    if len(rows) < 241:
        return {"available": False, "rows": len(rows), "required": 241,
            "reason": "Insufficient minute history for a volatility-regime comparison."}
    rows.reverse()
    if any(right[0] - left[0] != 60 for left, right in zip(rows, rows[1:])):
        return {"available": False, "rows": len(rows), "reason": "Minute history contains gaps; volatility comparison withheld."}
    age = now - rows[-1][0]
    if not 0 <= age <= 120:
        return {"available": False, "rows": len(rows), "latest_age_seconds": age,
            "reason": "Latest minute candle is stale or from the future."}
    if any(row[1] is None or not math.isfinite(float(row[1])) or float(row[1]) <= 0 for row in rows):
        return {"available": False, "rows": len(rows), "reason": "Invalid close price in the volatility window."}
    returns = [math.log(float(right[1]) / float(left[1])) for left, right in zip(rows, rows[1:])]
    recent, reference = returns[-15:], returns[:-15]
    recent_rms = math.sqrt(sum(value * value for value in recent) / len(recent))
    reference_rms = math.sqrt(sum(value * value for value in reference) / len(reference))
    if reference_rms <= 0:
        return {"available": False, "rows": len(rows), "reason": "Reference-window volatility is zero."}
    ratio = recent_rms / reference_rms
    return {"available": True, "instrument": "BTCUSD", "source": "persisted Delta completed 1m candles",
        "recent_minutes": 15, "reference_minutes": 225,
        "recent_rms_bps_per_minute": recent_rms * 10000,
        "reference_rms_bps_per_minute": reference_rms * 10000,
        "volatility_ratio": ratio, "material_shift": ratio >= 2.5 or ratio <= 0.4,
        "latest_candle_utc": rows[-1][0], "latest_age_seconds": age,
        "limitation": "Volatility regime diagnostic only; not a directional forecast or trade signal."}


def _capabilities(conn):
    return {"agent": "jarvej-btc-intelligence", "worker": "supervised launchd BTC worker supervisor",
        "market": "persisted Delta BTCUSD stream and complete-minute aggregation",
        "local_learning": "chronological candidate training and forward scoring",
        "historical_sources": "allowlisted, read-only historical adapters",
        "openai_tool_calling": True, "paper_risk_controls": True,
        "available_tools": [tool["name"] for tool in _available_tools(conn)], "tool_call_limit": MAX_TOOL_CALLS,
        "api_budget": "existing Jarvis daily/monthly caps only", "live_orders": False,
        "source_code_changes": "proposal-only; runtime cannot write or deploy code"}


def enqueue(conn, *, kind, title, hypothesis, experiment=None, evidence_ids=(), params=None, now=None):
    now = time.time() if now is None else now
    if kind not in ("experiment", "training", "scheduled_audit"):
        raise ValueError("Unsupported autonomous task kind")
    if experiment is not None and experiment not in EXPERIMENTS:
        raise ValueError("Experiment is not allowlisted")
    title, hypothesis = str(title).strip()[:160], str(hypothesis).strip()[:1200]
    if not title or not hypothesis or len(evidence_ids) > 12 or any(len(str(ref)) > 240 for ref in evidence_ids):
        raise ValueError("Task text or evidence references outside bounds")
    payload = {"kind": kind, "title": title, "hypothesis": hypothesis,
               "experiment": experiment, "evidence": sorted(set(map(str, evidence_ids))), "params": params or {}}
    key = hashlib.sha256(_json(payload).encode()).hexdigest()
    ident = str(uuid.uuid4())
    conn.execute("""INSERT OR IGNORE INTO btc_improvement_queue
        (id,created_at_utc,updated_at_utc,state,kind,title,hypothesis,experiment,evidence_json,params_json,dedupe_key)
        VALUES (?,?,?,'queued',?,?,?,?,?,?,?)""",
        (ident, now, now, kind, title, hypothesis, experiment, _json(payload["evidence"]), _json(payload["params"]), key))
    row = conn.execute("SELECT id,state FROM btc_improvement_queue WHERE dedupe_key=?", (key,)).fetchone()
    conn.commit()
    return {"queue_id": row[0], "state": row[1], "duplicate_suppressed": row[0] != ident}


def _queue_item(conn, ident):
    row = conn.execute("""SELECT id,state,kind,title,hypothesis,experiment,evidence_json,params_json,result_json,error
        FROM btc_improvement_queue WHERE id=?""", (ident,)).fetchone()
    if not row:
        return None
    return dict(zip(("id", "state", "kind", "title", "hypothesis", "experiment", "evidence_ids", "params", "result", "error"),
        (row[0], row[1], row[2], row[3], row[4], row[5], json.loads(row[6]), json.loads(row[7]),
         json.loads(row[8]) if row[8] else None, row[9])))


def _research_history_records(conn, limit, kind):
    if (limit is not None and (type(limit) is not int or not 1 <= limit <= 1000)) or kind not in (
            "ALL", "offline_research", "experiment", "training"):
        raise ValueError("Research-history query is outside its bounds")
    if not _table(conn, "btc_improvement_queue"):
        return {"available": False, "records": [], "reason": "Research queue is not initialized."}
    query = """SELECT id,state,kind,title,experiment,evidence_json,result_json,error,updated_at_utc
        FROM btc_improvement_queue WHERE state NOT IN ('queued','running')"""
    params = []
    if kind != "ALL":
        query += " AND kind=?"
        params.append(kind)
    query += " ORDER BY updated_at_utc DESC,created_at_utc DESC"
    if limit is not None:
        query += " LIMIT ?"
        params.append(limit)
    records = []
    for row in conn.execute(query, params):
        result = json.loads(row[6]) if row[6] else {}
        report = result.get("report") if isinstance(result.get("report"), dict) else result
        overall_promotion = result.get("promotion") or report.get("promotion") or {}
        horizons = report.get("horizon_results") or report.get("horizons") or {}
        summarized = {}
        for horizon, value in list(horizons.items())[:5]:
            if not isinstance(value, dict):
                continue
            candidate = value.get("candidate")
            if isinstance(candidate, str):
                candidate = (value.get("models") or {}).get(candidate)
            baseline = value.get("baseline") or value.get("incumbent")
            candidate_performance = (candidate or {}).get("paper_performance") or {}
            baseline_performance = (baseline or {}).get("paper_performance") or {}
            candidate_overall = candidate_performance.get("overall") or {}
            baseline_overall = baseline_performance.get("overall") or {}
            promotion_result = value.get("promotion") or overall_promotion
            summarized[str(horizon)] = {"holdout_n": value.get("holdout_n", value.get("n_test")),
                "candidate": {"model": (candidate or {}).get("model_name") or
                    (candidate or {}).get("model") or (candidate or {}).get("candidate"),
                    "accuracy": (candidate or {}).get("accuracy", (candidate or {}).get("candidate_accuracy")),
                    "balanced_accuracy": (candidate or {}).get("balanced_accuracy"),
                    "brier": (candidate or {}).get("brier", (candidate or {}).get("model_brier")),
                    "log_loss": (candidate or {}).get("log_loss"),
                    "class_recalls": (candidate or {}).get("class_recalls"),
                    "directional_prediction_fraction": (candidate or {}).get("directional_prediction_fraction"),
                    "net_bps": candidate_overall.get("net_bps", (candidate or {}).get("bracket_net_bps")),
                    "stress_24bps_net_bps": candidate_overall.get("stress_24bps_net_bps"),
                    "max_drawdown_bps": candidate_overall.get("max_drawdown_bps"),
                    "trades": candidate_overall.get("trades")},
                "baseline": {"model": (baseline or {}).get("model_name") or (baseline or {}).get("model"),
                    "accuracy": (baseline or {}).get("accuracy", (baseline or {}).get("baseline_accuracy")),
                    "balanced_accuracy": (baseline or {}).get("balanced_accuracy"),
                    "brier": (baseline or {}).get("brier", (baseline or {}).get("model_brier")),
                    "log_loss": (baseline or {}).get("log_loss"),
                    "class_recalls": (baseline or {}).get("class_recalls"),
                    "directional_prediction_fraction": (baseline or {}).get("directional_prediction_fraction"),
                    "net_bps": baseline_overall.get("net_bps", (baseline or {}).get("bracket_net_bps")),
                    "stress_24bps_net_bps": baseline_overall.get("stress_24bps_net_bps"),
                    "max_drawdown_bps": baseline_overall.get("max_drawdown_bps"),
                    "trades": baseline_overall.get("trades")},
                "brier_improvement": value.get("brier_improvement"),
                "promoted": bool(value.get("promoted") or
                    (value.get("promotion") or {}).get("promoted")),
                "model_version": value.get("model_version") or value.get("algorithm_version"),
                "reason": promotion_result.get("reason") or value.get("reason") or value.get("state"),
                "artifact": value.get("candidate_model_artifact")}
        records.append({"id": row[0], "source_ref": f"btc_improvement_queue:{row[0]}",
            "state": row[1], "kind": row[2], "title": row[3][:160], "experiment": row[4],
            "evidence_refs": json.loads(row[5])[:12], "updated_at_utc": row[8],
            "horizons": summarized, "reason": overall_promotion.get("reason") or result.get("reason") or row[7]})
    return {"available": True, "records": records,
        "limitation": "Prior research guides hypothesis selection only; it is not new holdout evidence."}


def _research_history(conn, limit=5, kind="ALL"):
    if type(limit) is not int or not 1 <= limit <= 5:
        raise ValueError("Model-facing research-history limit must be 1..5")
    return _research_history_records(conn, limit, kind)


def _dashboard_research_history(conn):
    return _research_history_records(conn, None, "ALL")


MIN_NEW_RETRY_OUTCOMES = 200


def _evidence_candle(evidence_ids):
    candles = []
    for evidence in evidence_ids:
        prefix = "btc_learning_predictions:matured_through:"
        if isinstance(evidence, str) and evidence.startswith(prefix):
            try:
                candles.append(int(evidence[len(prefix):]))
            except ValueError:
                continue
    return max(candles) if candles else None


def _rejected_experiment_retry(conn, experiment, evidence_ids):
    prior = conn.execute("""SELECT id,state,updated_at_utc,evidence_json,result_json
        FROM btc_improvement_queue WHERE kind='experiment' AND experiment=?
        AND state IN ('rejected','withheld','promising_unconfirmed')
        ORDER BY updated_at_utc DESC LIMIT 1""", (experiment,)).fetchone()
    if not prior:
        return None
    latest = conn.execute("""SELECT id FROM btc_learning_runs
        WHERE state IN ('shadow testing','completed') ORDER BY at DESC LIMIT 1""").fetchone() \
        if _table(conn, "btc_learning_runs") else None
    prior_result = json.loads(prior[4]) if prior[4] else {}
    prior_run = prior_result.get("model_run")
    if latest and prior_run and latest[0] != prior_run:
        return None
    prior_evidence = json.loads(prior[3]) if prior[3] else []
    prior_candle = _evidence_candle(prior_evidence)
    horizon = EXPERIMENTS[experiment][0]
    if latest and prior_candle is not None and _table(conn, "btc_learning_predictions"):
        new_count = conn.execute("""SELECT count(DISTINCT candle) FROM btc_learning_predictions
            WHERE run=? AND horizon=? AND actual IS NOT NULL AND candle>?""",
            (latest[0], horizon, prior_candle)).fetchone()[0]
    else:
        new_count = 0
    if new_count >= MIN_NEW_RETRY_OUTCOMES:
        return None
    return {"queue_id": prior[0], "state": "withheld", "duplicate_suppressed": True,
        "reason": "This experiment was recently " + prior[1] + "; retry requires at least " +
            str(MIN_NEW_RETRY_OUTCOMES) + " newly matured outcomes for the same horizon or a new model run.",
        "new_matured_outcomes": new_count, "required_new_outcomes": MIN_NEW_RETRY_OUTCOMES,
        "previous_result_id": prior[0]}


def _execute_experiment(conn, ident, now=None):
    now = time.time() if now is None else now
    item = _queue_item(conn, ident)
    if not item or item["state"] not in ("queued", "running") or item["kind"] != "experiment":
        return {"available": False, "reason": "No queued allowlisted experiment with that ID."}
    if item["experiment"] not in EXPERIMENTS:
        raise ValueError("Unknown experiment")
    conn.execute("UPDATE btc_improvement_queue SET state='running',updated_at_utc=? WHERE id=?", (now, ident))
    conn.commit()
    run = (conn.execute("SELECT id,cutoff,latest FROM btc_learning_runs WHERE state IN ('shadow testing','completed') ORDER BY at DESC LIMIT 1").fetchone()
           if _table(conn, "btc_learning_runs") else None)
    if not run:
        result = {"state": "withheld", "reason": "No completed local model run is available."}
    elif not _table(conn, "btc_learning_predictions"):
        result = {"state": "withheld", "reason": "The learner prediction ledger is unavailable."}
    else:
        experiment = item["experiment"]
        horizon, target, description = EXPERIMENTS[experiment]
        feature = "wide_range_fallback" if experiment == "one-minute-volatility" else "trend_agreement"
        feature_enabled = item["params"].get("candidate_features", {}).get(feature, True)
        last_scored = conn.execute("""SELECT max(candle) FROM btc_learning_predictions
            WHERE run=? AND horizon=? AND actual IS NOT NULL""", (run[0], horizon)).fetchone()[0]
        if last_scored is None:
            result = {"state": "withheld", "experiment": experiment, "description": description,
                "model_run": run[0], "reason": "No matured outcomes exist for this run and horizon."}
        else:
            end = min(int(now), int(last_scored) + horizon * 60 + 1)
            rows = local_research.research_rows(conn, run[0], horizon, int(run[1]), end, limit=1200)
            rows = [row for row in rows if row["group"] in (target, "normal range", "agrees with trend", "disagrees with trend")]
            rows.sort(key=lambda row: row["candle"])
            split = max(1, int(len(rows) * .7))
            discovery, holdout = rows[:split], rows[split:]
            relevant = sum(row["group"] == target for row in holdout)
            if len(holdout) < 20 or relevant < 8:
                result = {"state": "withheld", "experiment": experiment, "description": description,
                    "model_run": run[0], "discovery_n": len(discovery), "holdout_n": len(holdout),
                    "target_holdout_n": relevant, "reason": "Chronological independent segment has insufficient observations."}
            else:
                candidate_rows = [{**row, "p": row["b"] if feature_enabled and row["group"] == target else row["p"]}
                                  for row in holdout]
                incumbent = local_research.verify_groups(conn, [{**row, "group": "all"} for row in holdout])["all"]
                candidate = local_research.verify_groups(conn, [{**row, "group": "all"} for row in candidate_rows])["all"]
                baseline = local_research.verify_groups(conn, [{**row, "group": "all", "p": row["b"]} for row in holdout])["all"]
                improvement = incumbent["model_brier"] - candidate["model_brier"]
                paired = [((old["p"]-old["actual"])**2 - (new["p"]-new["actual"])**2)
                          for old, new in zip(holdout, candidate_rows)]
                paired_mean = sum(paired)/len(paired)
                paired_se = (sum((value-paired_mean)**2 for value in paired)/max(1,len(paired)-1))**.5 / len(paired)**.5
                improvement_ci = [paired_mean-1.96*paired_se, paired_mean+1.96*paired_se]
                result = {"state": "rejected" if improvement <= 0 else "promising_unconfirmed",
                    "experiment": experiment, "description": description, "model_run": run[0],
                    "horizon_minutes": horizon,
                    "candidate_feature": feature, "candidate_feature_enabled": feature_enabled,
                    "discovery_n": len(discovery), "holdout_n": len(holdout), "target_holdout_n": relevant,
                    "incumbent": incumbent, "candidate": candidate, "baseline": baseline,
                    "brier_improvement": improvement, "promoted": False,
                    "paired_brier_improvement_ci_95": improvement_ci,
                    "limitation": "Single retrospective holdout diagnostic; no causal claim, net-profit qualification or model promotion."}
                qualifies = (len(holdout) >= 200 and relevant >= 50 and improvement >= .002 and
                    improvement_ci[0] > 0 and candidate["accuracy"] >= incumbent["accuracy"]-.01)
                if qualifies:
                    import btc_learning
                    feature_promotion = btc_learning.promote_feature_candidate(conn,
                        run_id=run[0], horizon=horizon, feature=feature,
                        enabled=feature_enabled, validation={"holdout_n": len(holdout),
                            "target_holdout_n": relevant, "candidate_brier": candidate["model_brier"],
                            "incumbent_brier": incumbent["model_brier"], "baseline_brier": baseline["model_brier"],
                            "paired_brier_improvement_ci_95": improvement_ci,
                            "scope": "forecast calibration only; paper position risk controls unchanged"}, now=now)
                    result["promotion"] = feature_promotion
                    if feature_promotion.get("promoted"):
                        result["state"] = "promoted"
                        result["promoted"] = True
                        result["limitation"] = "Promoted as a versioned forecast-calibration feature after a bounded independent holdout; no profitability claim."
                else:
                    result["promotion"] = {"promoted": False,
                        "reason": "Requires >=200 holdout outcomes, >=50 target-regime outcomes, >=0.002 Brier improvement, positive paired 95% lower bound, and accuracy within 1 percentage point."}
    conn.execute("UPDATE btc_improvement_queue SET state=?,updated_at_utc=?,result_json=?,error=NULL WHERE id=?",
        (result["state"], now, _json(result), ident))
    conn.commit()
    return {"queue_id": ident, **result}


def _execute_tool(conn, name, args, run_id, now):
    if name == "inspect_capabilities":
        return _capabilities(conn)
    if name == "get_live_market_data":
        result, _ = evidence_tools.execute(conn, "get_market_snapshot", {}, now=now)
        return result
    if name == "inspect_candle_patterns":
        timeframe = args["timeframe"]
        return {"current": candle_intelligence.current(conn, now, (timeframe,))[timeframe],
                "historical": candle_intelligence.evaluate(timeframe)}
    if name == "get_historical_data":
        import btc_historical
        result, _ = btc_historical.search_candles(**args)
        return result
    if name == "get_historical_data_catalog":
        import btc_historical
        return btc_historical.catalog(conn)
    if name == "search_legacy_project_predictions":
        import btc_historical
        result, _ = btc_historical.search_legacy_project_predictions(**args)
        return result
    if name == "search_personal_memory":
        import btc_historical
        result, _ = btc_historical.search_memory(**args)
        return result
    if name == "inspect_prediction_errors":
        return _prediction_errors(conn, args["horizon"])
    if name == "inspect_trade_losses":
        import btc_historical
        result, _ = btc_historical.search_paper_trades(args["source"], args["side"], "LOSS", args["limit"])
        return result
    if name == "inspect_data_quality":
        result, _ = evidence_tools.execute(conn, "get_data_quality", {}, now=now)
        return result
    if name == "inspect_model_performance":
        return _model_performance(conn)
    if name == "inspect_strategy_performance":
        result, _ = evidence_tools.execute(conn, "get_strategy_performance", {}, now=now)
        return result
    if name == "get_research_history":
        if not _research_history_enabled(conn):
            return {"available": False, "reason": "Research-history access is not enabled in the existing runtime configuration."}
        return _research_history(conn, args["limit"], args["kind"])
    if name == "identify_missing_features":
        return {"supported": ["OHLCV", "EMA/RSI/ATR/VWAP", "Delta ticker/trades/order book/funding/open interest when persisted",
            "historical candle and paper-ledger retrieval", "local model forward scoring"],
            "unavailable_or_unverified": ["live per-model ensemble probabilities for direct model-disagreement measurement",
                "liquidation feed", "verified market news/macroeconomic feed", "venue identity for legacy BTCUSDT records"],
            "policy": "Missing inputs remain unavailable; no synthetic values are substituted."}
    if name == "propose_improvement":
        if not args["title"].strip() or not args["hypothesis"].strip() or len(args["evidence_ids"]) > 12:
            raise ValueError("Invalid proposal bounds")
        evidence_ids = list(args["evidence_ids"])
        if _table(conn, "btc_learning_predictions"):
            horizon = EXPERIMENTS[args["experiment"]][0]
            latest_run = conn.execute("""SELECT id FROM btc_learning_runs
                WHERE state IN ('shadow testing','completed') ORDER BY at DESC LIMIT 1""").fetchone() \
                if _table(conn, "btc_learning_runs") else None
            latest = conn.execute("SELECT max(candle) FROM btc_learning_predictions WHERE run=? AND horizon=? AND actual IS NOT NULL",
                (latest_run[0], horizon)).fetchone()[0] if latest_run else None
            if latest is not None:
                evidence_ids.append(f"btc_learning_predictions:matured_through:{latest}")
        retry = _rejected_experiment_retry(conn, args["experiment"], evidence_ids)
        if retry:
            return retry
        return enqueue(conn, kind="experiment", title=args["title"], hypothesis=args["hypothesis"],
            experiment=args["experiment"], evidence_ids=evidence_ids, now=now)
    if name in ("run_historical_replay", "run_backtest"):
        item = _queue_item(conn, args["queue_id"])
        if not item:
            return {"available": False, "reason": "Unknown queue ID."}
        if item["kind"] != "experiment" or item["experiment"] not in EXPERIMENTS:
            return {"available": False, "reason": "Only allowlisted BTC research experiments can run."}
        return _execute_experiment(conn, item["id"], now)
    if name == "train_candidate_model":
        existing = conn.execute("""SELECT id,state FROM btc_improvement_queue
            WHERE kind='training' AND state IN ('queued','running') ORDER BY created_at_utc LIMIT 1""").fetchone()
        if existing:
            return {"queue_id": existing[0], "state": existing[1], "duplicate_suppressed": True}
        latest_bar = conn.execute("SELECT max(t) FROM btc_minute_bars").fetchone()[0] if _table(conn, "btc_minute_bars") else None
        latest_run = conn.execute("SELECT id FROM btc_learning_runs ORDER BY at DESC LIMIT 1").fetchone()[0] if _table(conn, "btc_learning_runs") else None
        return enqueue(conn, kind="training", title=f"Candidate model training, {args['horizon']}m",
            hypothesis="Run the existing chronological, purged walk-forward local candidate pipeline; keep unqualified outputs in shadow mode.",
            evidence_ids=[], params={"horizon": args["horizon"], "data_through": latest_bar,
                                     "incumbent_run": latest_run}, now=now)
    if name == "evaluate_candidate":
        item = _queue_item(conn, args["queue_id"])
        return item or {"available": False, "reason": "Unknown queue ID."}
    if name in ("disable_candidate_feature", "enable_candidate_feature"):
        item = _queue_item(conn, args["queue_id"])
        if not item or item["kind"] != "experiment" or item["state"] != "queued":
            return {"available": False, "reason": "Feature toggles require an existing isolated candidate experiment."}
        required = "wide_range_fallback" if item["experiment"] == "one-minute-volatility" else "trend_agreement"
        if args["feature"] != required:
            return {"available": False, "reason": "Feature does not belong to this experiment."}
        params = item["params"]
        features = params.setdefault("candidate_features", {})
        features[args["feature"]] = name == "enable_candidate_feature"
        conn.execute("UPDATE btc_improvement_queue SET params_json=?,updated_at_utc=? WHERE id=?",
                     (_json(params), now, item["id"]))
        conn.commit()
        return {"queue_id": item["id"], "candidate_feature": args["feature"],
            "enabled": features[args["feature"]], "champion_changed": False,
            "note": "Stored on the isolated candidate and consumed by its next bounded replay; the champion is unchanged."}
    if name == "promote_validated_candidate":
        item = _queue_item(conn, args["queue_id"])
        if not item or item["kind"] != "training" or not item.get("result"):
            return {"queue_id": args["queue_id"], "promoted": False,
                "reason": "A completed local model training result is required."}
        details = item["result"]
        run_id = details.get("run_id")
        training_report = details.get("report") or {}
        run = conn.execute("SELECT report,models FROM btc_learning_runs WHERE id=?", (run_id,)).fetchone()
        if not run or not run[1]:
            return {"queue_id": args["queue_id"], "promoted": False,
                "reason": "Candidate model artifacts are unavailable."}
        import btc_learning
        updates = btc_learning.promote_qualified_models(conn, run_id,
            json.loads(run[0]) if run[0] else training_report, json.loads(run[1]), now)
        conn.commit()
        return {"queue_id": args["queue_id"], "promoted": any(x.get("promoted") for x in updates.values()),
                "updates": updates, "reason": "Versioned paper champion gates were evaluated."}
    if name == "rollback_candidate":
        item = _queue_item(conn, args["queue_id"])
        result = item.get("result") if item else None
        if not result:
            return {"queue_id": args["queue_id"], "rolled_back": False,
                "reason": "No completed promotion record is associated with this queue item."}
        import btc_learning
        targets = {}
        promotion = result.get("promotion")
        if promotion and promotion.get("promoted") and promotion.get("version_id"):
            horizon = result.get("horizon_minutes")
            if horizon is None:
                horizon = 1 if result.get("experiment") == "one-minute-volatility" else 5
            targets[int(horizon)] = promotion["version_id"]
        for horizon, update in (result.get("report") or result).get("champion_updates", {}).items():
            if update.get("promoted") and update.get("version_id"):
                targets[int(horizon)] = update["version_id"]
        if not targets:
            return {"queue_id": args["queue_id"], "rolled_back": False,
                "reason": "No promoted version ID is recorded for this task."}
        rolled = {h: btc_learning.rollback_champion(conn, h, now,
            expected_version_id=targets[h]) for h in sorted(targets)}
        conn.commit()
        return {"queue_id": args["queue_id"], "rolled_back": any(v.get("rolled_back") for v in rolled.values()),
                "results": rolled, "reason": "Only the exact promoted version from this task may be reverted; newer champions are preserved."}
    if name == "schedule_next_research":
        due = now + args["delay_hours"] * 3600
        reason = str(args["reason"]).strip()[:500] or "scheduled autonomous review"
        conn.execute("UPDATE btc_autonomy_schedule SET due_at_utc=?,reason=?,updated_at_utc=? WHERE id=1",
                     (due, reason, now))
        conn.commit()
        return {"scheduled_for_utc": datetime.fromtimestamp(due, timezone.utc).isoformat(), "reason": reason}
    raise ValueError("Tool is not available")


def _validate(name, args):
    if name not in TOOL_MAP or not isinstance(args, dict):
        raise ValueError("Unknown autonomous tool")
    props = TOOL_MAP[name]["parameters"]["properties"]
    if set(args) != set(props):
        raise ValueError("Tool arguments differ from schema")
    for key, rule in props.items():
        value = args[key]
        if "enum" in rule and value not in rule["enum"]:
            raise ValueError("Tool argument outside allowlist")
        if rule.get("type") == "integer" and (type(value) is not int or
                value < rule.get("minimum", value) or value > rule.get("maximum", value)):
            raise ValueError("Tool integer outside bounds")
        if rule.get("type") == "string" and (not isinstance(value, str) or len(value) > 2000):
            raise ValueError("Tool string outside bounds")
        if rule.get("type") == "array" and (not isinstance(value, list) or len(value) > 12 or
                any(not isinstance(item, str) or len(item) > 240 for item in value)):
            raise ValueError("Tool array outside bounds")
    return args


def _receipt(response, gateway):
    usage = getattr(response, "usage", None)
    if not usage:
        return None
    cached = getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", 0) or 0
    a, b, c = gateway.rates()
    usd = ((usage.input_tokens - cached) * a + usage.output_tokens * b + cached * c) / 1e6
    return {"request_id": getattr(response, "id", None), "model": getattr(response, "model", None),
        "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens, "cached_tokens": cached, "usd": usd}


def _force_one_controlled_experiment(conn, gateway, run_id, report, audit_data, now):
    proposal_tool = TOOL_MAP["propose_improvement"]
    instructions = MISSION + "\n\nYour audit has identified a measurable weakness. Select one allowlisted retrospective diagnostic " \
        "that tests an existing candidate configuration. Do not invent a new source-code feature or promise a benefit. " \
        "Use only evidence IDs present in the supplied audit. Save one concise hypothesis with propose_improvement. " \
        "This tool creates a paper/research-only task; it cannot directly change the champion or trade. A separate deterministic gate may promote only independently qualified candidates."
    payload = [{"role": "user", "content": _json({"audit": audit_data, "openai_report": report,
        "eligible_experiments": {key: value[2] for key, value in EXPERIMENTS.items()},
        "evidence_ids": ["btc_learning_predictions:forward_scored", "btc_learning_runs:latest_shadow_validation"]})}]
    response = gateway.model_request(instructions=instructions, payload=payload, tools=[proposal_tool],
        tool_choice={"type": "function", "name": "propose_improvement"})
    receipt = _receipt(response, gateway)
    calls = [item for item in response.output if item.type == "function_call"]
    if response.status != "completed" or len(calls) != 1 or calls[0].name != "propose_improvement":
        return {"state": "withheld", "reason": "OpenAI did not return one validated experiment proposal."}, receipt
    call = calls[0]
    args = _validate(call.name, json.loads(call.arguments))
    result = _execute_tool(conn, call.name, args, run_id, now)
    serialized = _json(result)
    conn.execute("""INSERT OR IGNORE INTO btc_autonomy_tool_calls
        (run_id,call_id,name,arguments_json,result_json,created_at_utc) VALUES (?,?,?,?,?,?)""",
        (run_id, call.call_id, call.name, _json(args), serialized[:MAX_TOOL_OUTPUT], now))
    conn.commit()
    task_id = result.get("queue_id")
    item = _queue_item(conn, task_id) if task_id else None
    if item and item["state"] == "queued":
        replay = _execute_experiment(conn, task_id, now)
    else:
        replay = item.get("result") if item else {"state": "withheld", "reason": "Proposal was deduplicated or not queued."}
    return {"state": replay.get("state", "withheld"), "proposal": result, "experiment": replay,
            "promoted": False}, receipt


def run_controller(conn, gateway, trigger, audit_data, now=None):
    now = time.time() if now is None else now
    available_tools = _available_tools(conn)
    research_enabled = _research_history_enabled(conn)
    run_id = conn.execute("""INSERT INTO btc_autonomy_runs(started_at_utc,trigger,state,audit_json)
        VALUES (?,?,'running',?)""", (now, trigger[:200], _json(audit_data))).lastrowid
    conn.commit()
    instructions = MISSION + "\n\n" + (
        "You must independently inspect evidence using the available tools. Select only the tools needed. "
        "Distinguish verified observations from hypotheses. If evidence supports a bounded test, propose it and run the allowlisted replay. "
        "Never trade, alter risk limits, directly change the champion, write files, execute shell commands, access credentials or exceed the existing API budget. "
        "A deterministic local gate may automatically promote a candidate only after untouched holdout, minimum sample and cost-stressed paper qualification; otherwise it remains shadow-only. "
        "Do not invent accuracy targets, API charges, data sources or causal explanations. Estimate API cost only from recorded receipts and compute cost as unmeasured when unavailable. "
        + ("Before proposing a new or related experiment, retrieve get_research_history and do not repeat a rejected approach without materially new evidence or a changed hypothesis. " if research_enabled else "")
        + "Promotion is not allowed unless the controlled gate says so. Finish with every required structured field, including a concrete rollback method.")
    payload = [{"role": "user", "content": _json({"trigger": trigger, "audit": audit_data,
        "pending_queue": [_queue_item(conn, row[0]) for row in conn.execute(
            "SELECT id FROM btc_improvement_queue WHERE state IN ('queued','running') ORDER BY created_at_utc LIMIT 5")],
        "recent_experiments": [_queue_item(conn, row[0]) for row in conn.execute(
            "SELECT id FROM btc_improvement_queue WHERE kind='experiment' AND state NOT IN ('queued','running') ORDER BY updated_at_utc DESC LIMIT 5")],
        "recent_research": _research_history(conn, limit=3, kind="ALL")["records"] if research_enabled else [],
        "previous_reports": [json.loads(row[0]) for row in conn.execute(
            "SELECT report_json FROM btc_autonomy_runs WHERE state IN ('completed','failed') AND report_json IS NOT NULL ORDER BY id DESC LIMIT 2")]})}]
    receipts = []
    calls_used = 0
    proposal_result = None
    scheduled_by_model = False
    conversation = list(payload)
    try:
        response = gateway.model_request(instructions=instructions, payload=payload, tools=available_tools,
                                         text_format=PLAN_SCHEMA)
        receipt = _receipt(response, gateway)
        if receipt:
            receipts.append(receipt)
        while True:
            calls = [item for item in response.output if item.type == "function_call"]
            if not calls:
                break
            conversation.extend(item.model_dump(exclude_none=True) for item in response.output)
            for call in calls:
                if calls_used >= MAX_TOOL_CALLS:
                    name, args, result = str(call.name), {}, {"error": "Autonomous tool-call limit reached."}
                else:
                    name = call.name
                    args = {}
                    try:
                        args = _validate(name, json.loads(call.arguments))
                        result = _execute_tool(conn, name, args, run_id, now)
                        scheduled_by_model = scheduled_by_model or name == "schedule_next_research"
                        if name == "propose_improvement":
                            proposal_result = result
                    except (ValueError, TypeError, KeyError, sqlite3.Error) as error:
                        result = {"error": type(error).__name__}
                    calls_used += 1
                serialized = _json(result)
                if len(serialized) > MAX_TOOL_OUTPUT:
                    serialized = _json({"truncated": True, "sha256": hashlib.sha256(serialized.encode()).hexdigest(),
                                        "reason": "Tool output exceeded bounded result size."})
                conn.execute("""INSERT OR IGNORE INTO btc_autonomy_tool_calls
                    (run_id,call_id,name,arguments_json,result_json,created_at_utc) VALUES (?,?,?,?,?,?)""",
                    (run_id, call.call_id, name[:80], _json(args), serialized, now))
                conn.commit()
                conversation.append({"type": "function_call_output", "call_id": call.call_id, "output": serialized})
            response = gateway.model_request(instructions=instructions, payload=conversation,
                tools=None if calls_used >= MAX_TOOL_CALLS else available_tools, text_format=PLAN_SCHEMA)
            receipt = _receipt(response, gateway)
            if receipt:
                receipts.append(receipt)
        if response.status != "completed":
            raise ValueError("OpenAI did not complete the structured improvement report")
        report = json.loads(response.output_text)
        if set(report) != set(PLAN_SCHEMA["schema"]["required"]) or any(
                not isinstance(value, (str, list)) for value in report.values()):
            raise ValueError("OpenAI improvement report failed schema validation")
        if any(not isinstance(value, str) or len(value) > 2000 for key, value in report.items() if key != "required_research_tools"):
            raise ValueError("OpenAI report text outside limits")
        if len(report["required_research_tools"]) > MAX_TOOL_CALLS or any(
                not isinstance(value, str) or value not in TOOL_MAP for value in report["required_research_tools"]):
            raise ValueError("OpenAI report referenced an unsupported tool")
        created_experiment = conn.execute("""SELECT id,state FROM btc_improvement_queue
            WHERE kind='experiment' AND created_at_utc=? ORDER BY rowid DESC LIMIT 1""", (now,)).fetchone()
        scored = audit_data.get("prediction_records", {}).get("scored", 0)
        if created_experiment:
            if created_experiment[1] == "queued":
                execution = _execute_experiment(conn, created_experiment[0], now)
            else:
                queued_item = _queue_item(conn, created_experiment[0])
                execution = queued_item.get("result") if queued_item else None
            report["autonomous_execution"] = {"state": execution.get("state", "withheld"),
                "proposal": {"queue_id": created_experiment[0]}, "experiment": execution,
                "promoted": False}
        elif proposal_result:
            report["autonomous_execution"] = {"state": proposal_result.get("state", "withheld"),
                "proposal": proposal_result, "reason": proposal_result.get("reason"), "promoted": False}
        elif scored >= 40 and report["identified_problem"].strip():
            try:
                execution, execution_receipt = _force_one_controlled_experiment(
                    conn, gateway, run_id, report, audit_data, now)
                report["autonomous_execution"] = execution
                if execution_receipt:
                    receipts.append(execution_receipt)
            except Exception as experiment_error:
                report["autonomous_execution"] = {"state": "failed", "reason": type(experiment_error).__name__,
                    "promoted": False}
        state, error = "completed", None
    except Exception as exception:
        code = getattr(exception, "code", None)
        if str(exception) == "Estimated API budget exhausted":
            error = "Jarvis budget exhausted"
        elif code in ("insufficient_quota", "billing_hard_limit_reached"):
            error = "OpenAI quota exhausted"
        elif getattr(exception, "status_code", None) == 429:
            error = "OpenAI rate limited"
        else:
            error = type(exception).__name__
        report, state = None, "failed"
    total = {"requests": len(receipts), "input_tokens": sum(row["input_tokens"] for row in receipts),
        "output_tokens": sum(row["output_tokens"] for row in receipts), "usd": sum(row["usd"] for row in receipts),
        "receipts": receipts}
    conn.execute("""UPDATE btc_autonomy_runs SET completed_at_utc=?,state=?,report_json=?,receipt_json=?,error=? WHERE id=?""",
        (time.time(), state, _json(report) if report else None, _json(total), error, run_id))
    if not scheduled_by_model:
        wait = 86400 if error in ("Jarvis budget exhausted", "OpenAI quota exhausted") else NORMAL_INTERVAL
        conn.execute("UPDATE btc_autonomy_schedule SET due_at_utc=?,reason=?,updated_at_utc=? WHERE id=1",
            (now + wait, "budget/quota backoff" if wait > NORMAL_INTERVAL else "periodic autonomous review", now))
    conn.commit()
    return {"run_id": run_id, "state": state, "report": report, "receipt": total, "error": error}


def step(conn, gateway, snapshot=None, now=None):
    now = time.time() if now is None else now
    required_schema = ("btc_autonomy_runs", "btc_improvement_queue", "btc_autonomy_schedule",
                       "btc_autonomy_config")
    if not all(_table(conn, name) for name in required_schema):
        initialize(conn, now)
        conn.commit()
    due = conn.execute("SELECT due_at_utc,reason FROM btc_autonomy_schedule WHERE id=1").fetchone()
    queue_task = conn.execute("SELECT id FROM btc_improvement_queue WHERE kind='experiment' AND state='queued' ORDER BY created_at_utc LIMIT 1").fetchone()
    executed = _execute_experiment(conn, queue_task[0], now) if queue_task else None
    last = conn.execute("SELECT started_at_utc,state FROM btc_autonomy_runs ORDER BY id DESC LIMIT 1").fetchone()
    issues = []
    summary = audit(conn, now)
    if snapshot:
        summary["current_market"] = {key: snapshot.get(key) for key in ("close_at", "close", "return_pct_by_minute", "paper_accuracy", "paper_brier")}
        summary["live_evidence_refs"] = ["BTCUSD:completed-minute-candle", "Delta:verified-ticker"]
    try:
        summary["data_quality"], _ = evidence_tools.execute(conn, "get_data_quality", {}, now=now)
    except (ValueError, TypeError, sqlite3.Error) as error:
        summary["data_quality"] = {"available": False, "error": type(error).__name__}
    freshness = (summary.get("data_quality", {}).get("minute_freshness") or {}).get("state")
    if freshness == "stale":
        issues.append("Persisted BTC minute data is stale; new paper entries must remain guarded.")
    performance = {}
    try:
        import btc_learning
        modeled_round_trip_cost = float(btc_learning.COST_BPS)
    except (ImportError, AttributeError, TypeError, ValueError):
        modeled_round_trip_cost = None
    for horizon in (1, 5):
        metric = _prediction_errors(conn, horizon)
        performance[str(horizon)] = metric
        if metric.get("available") and metric["recent"].get("n", 0) >= 40:
            if metric["recent"]["brier"] > metric["preceding"].get("brier", 1) + .03:
                issues.append(f"{horizon}m forecast Brier deterioration exceeds 0.03 on recent non-overlapping outcomes")
            recent, preceding = metric["recent"], metric["preceding"]
            if (preceding.get("n", 0) >= 40 and recent.get("mean_uncertainty") is not None and
                    preceding.get("mean_uncertainty") is not None and
                    recent["mean_uncertainty"] >= preceding["mean_uncertainty"] + .05):
                issues.append(f"{horizon}m forecast uncertainty increased by at least 0.05 on recent non-overlapping outcomes")
            if (modeled_round_trip_cost is not None and recent.get("net_scored", 0) >= 40 and
                    preceding.get("net_scored", 0) >= 40):
                recent_mean = recent.get("mean_modeled_net_bps")
                preceding_mean = preceding.get("mean_modeled_net_bps")
                if (recent_mean is not None and preceding_mean is not None and recent_mean < 0 and
                        (preceding_mean >= 0 or recent_mean <= preceding_mean - modeled_round_trip_cost)):
                    issues.append(f"{horizon}m cost-modeled forecast net expectancy deteriorated by at least one configured round-trip cost; these are simulated outcomes, not exchange fills")
    summary["prediction_performance"] = performance
    market_regime = _market_regime(conn, now)
    summary["market_regime"] = market_regime
    if market_regime.get("available") and market_regime.get("material_shift"):
        issues.append(f"Delta BTCUSD 15m realized volatility changed materially versus the preceding 225m reference window; ratio={market_regime['volatility_ratio']:.3f}")
    closed_paper = _closed_paper_performance(conn)
    summary["closed_paper_performance"] = closed_paper
    if closed_paper.get("available") and modeled_round_trip_cost is not None:
        recent, preceding = closed_paper["recent"], closed_paper["preceding"]
        if (recent["closed_positions"] >= 40 and preceding["closed_positions"] >= 40 and
                recent["mean_net_bps"] is not None and preceding["mean_net_bps"] is not None and
                recent["mean_net_bps"] < 0 and
                (preceding["mean_net_bps"] >= 0 or
                 recent["mean_net_bps"] <= preceding["mean_net_bps"] - modeled_round_trip_cost)):
            issues.append("Closed simulated paper-position net expectancy deteriorated by at least one configured round-trip cost; this is not cash P&L")
    if issues:
        summary["automatic_triggers"] = issues
    due_now = not last or (last[1] == "failed" and now - last[0] >= MIN_API_INTERVAL)
    due_now = due_now or bool(issues and now - last[0] >= MIN_API_INTERVAL) if last else True
    due_now = due_now or (due and now >= due[0])
    if not due_now:
        return {"consulted": False, "audit": summary, "executed": executed}
    trigger = "; ".join(issues) if issues else (due[1] if due else "initial autonomous capability audit")
    return {"consulted": True, "audit": summary, "executed": executed,
            "research": run_controller(conn, gateway, trigger, summary, now)}


def training_request(conn):
    row = conn.execute("SELECT id,created_at_utc,params_json FROM btc_improvement_queue WHERE kind='training' AND state='queued' ORDER BY created_at_utc LIMIT 1").fetchone()
    return {"id": row[0], "created_at": row[1], "params": json.loads(row[2])} if row else None


def complete_training_request(conn, task_id, result, error=None, now=None):
    now = time.time() if now is None else now
    state = "completed" if not error else "failed"
    conn.execute("UPDATE btc_improvement_queue SET state=?,updated_at_utc=?,result_json=?,error=? WHERE id=? AND kind='training'",
        (state, now, _json(result), error, task_id))
    conn.commit()


def status(conn):
    required = ("btc_autonomy_runs", "btc_improvement_queue", "btc_autonomy_schedule", "btc_autonomy_config")
    if not all(_table(conn, name) for name in required):
        return {"enabled": False, "mission_saved": False, "queue": [], "runs": [],
            "next_research_at_utc": None, "next_research_reason": None,
            "tool_count": len(TOOLS), "recorded_usd": 0.0, "last_heartbeat_utc": time.time(),
            "policy": {"live_orders": False, "production_code_changes": False,
                       "candidate_promotion": "automatic deterministic gate only; no qualifying version reported yet"}}
    runs = [{"id": row[0], "started_at_utc": row[1], "state": row[2],
             "trigger": row[3], "report": json.loads(row[4]) if row[4] else None,
             "receipt": json.loads(row[5]) if row[5] else None, "error": row[6]}
            for row in conn.execute("SELECT id,started_at_utc,state,trigger,report_json,receipt_json,error FROM btc_autonomy_runs ORDER BY id DESC LIMIT 5")]
    tasks = [{"id": row[0], "created_at_utc": row[1], "state": row[2], "kind": row[3],
              "title": row[4], "experiment": row[5], "result": json.loads(row[6]) if row[6] else None,
              "error": row[7]} for row in conn.execute("SELECT id,created_at_utc,state,kind,title,experiment,result_json,error FROM btc_improvement_queue ORDER BY created_at_utc DESC LIMIT 12")]
    schedule = conn.execute("SELECT due_at_utc,reason FROM btc_autonomy_schedule WHERE id=1").fetchone()
    mission = conn.execute("SELECT value FROM btc_autonomy_config WHERE key='mission'").fetchone()
    spend = conn.execute("SELECT coalesce(sum(json_extract(receipt_json,'$.usd')),0) FROM btc_autonomy_runs").fetchone()[0]
    return {"enabled": True, "mission_saved": bool(mission), "queue": tasks, "runs": runs,
        "research_history": _dashboard_research_history(conn),
        "next_research_at_utc": schedule[0] if schedule else None,
        "next_research_reason": schedule[1] if schedule else None,
        "tool_count": len(_available_tools(conn)), "recorded_usd": spend, "last_heartbeat_utc": time.time(),
        "policy": {"live_orders": False, "production_code_changes": False,
                   "candidate_promotion": "automatic deterministic gate only; no qualifying version reported yet"}}
