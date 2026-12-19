"""BTCUSD candidate training and forward-only paper evaluation."""
import argparse
from contextlib import closing
import fcntl
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import sys
import time

from btc_minute import point, prediction as minute_prediction, sigmoid
from btc_strategy_trials import (funding_overlap, morning_report,
                                 results as strategy_results, step as strategy_step)
import btc_ai_research as lead
import btc_autonomy
import btc_paper_ledger as paper_ledger
from btc_feedback import autonomous_reports, autonomous_step, review as review_feedback
from btc_quant import atomic_json
from btc_strategy_review import SOURCE

ROOT = Path(__file__).resolve().parent
DB = ROOT / ".jarvis/specialists.db"
OUTPUT = ROOT / "static/btc-learning-summary.json"
LOCAL_HISTORY = ROOT / ".jarvis/btc-history/market.sqlite3"
HORIZONS = (1, 5, 15, 30, 60)
COST_BPS = 16
VERSION = "direction-v2-validation-selection"
FEATURE_VERSION = "btc-feature-rules-v1"
MIN_PROMOTION_SAMPLES = 200
MIN_PROMOTION_TRADES = 50


def journal(conn):
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS btc_learning_runs (
        id TEXT PRIMARY KEY, at INTEGER, cutoff INTEGER, latest INTEGER,
        state TEXT, report TEXT, models TEXT
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS btc_learning_predictions (
        run TEXT, candle INTEGER, horizon INTEGER, probability REAL, benchmark REAL,
        actual INTEGER, realized_bps REAL, PRIMARY KEY(run,candle,horizon)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS btc_prediction_outcomes (
        run TEXT NOT NULL, candle INTEGER NOT NULL, horizon INTEGER NOT NULL,
        verified_at_utc REAL NOT NULL, actual INTEGER NOT NULL, realized_bps REAL,
        market_evidence_sha256 TEXT NOT NULL,
        PRIMARY KEY(run,candle,horizon)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS btc_learning_schema_migrations (
        version INTEGER PRIMARY KEY, applied_at_utc REAL NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS btc_agent_decision_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            idempotency_key TEXT NOT NULL UNIQUE,
            decision_id TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            event_type TEXT NOT NULL CHECK(event_type IN ('PREDICTION_ISSUED','OUTCOME_VERIFIED')),
            at_utc REAL NOT NULL,
            candle_utc INTEGER NOT NULL,
            horizon_minutes INTEGER NOT NULL,
            payload TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS btc_direction_reviews(
            review_id INTEGER PRIMARY KEY AUTOINCREMENT,
            learning_run TEXT NOT NULL,
            created_at_utc REAL NOT NULL,
            as_of_utc INTEGER NOT NULL,
            latest_candle_utc INTEGER,
            dataset_sha256 TEXT NOT NULL,
            report TEXT NOT NULL
        )""")
        conn.execute("""CREATE INDEX IF NOT EXISTS btc_decision_events_time
            ON btc_agent_decision_events(decision_id,event_id)""")
        conn.execute("""CREATE INDEX IF NOT EXISTS btc_direction_reviews_time
            ON btc_direction_reviews(created_at_utc DESC)""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS btc_decision_events_no_update
            BEFORE UPDATE ON btc_agent_decision_events
            BEGIN SELECT RAISE(ABORT,'BTC decision events are append-only'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS btc_decision_events_no_delete
            BEFORE DELETE ON btc_agent_decision_events
            BEGIN SELECT RAISE(ABORT,'BTC decision events are append-only'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS btc_direction_reviews_no_update
            BEFORE UPDATE ON btc_direction_reviews
            BEGIN SELECT RAISE(ABORT,'BTC direction reviews are append-only'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS btc_direction_reviews_no_delete
            BEFORE DELETE ON btc_direction_reviews
            BEGIN SELECT RAISE(ABORT,'BTC direction reviews are append-only'); END""")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(btc_learning_predictions)")}
        for name, declaration in (("issued_at", "REAL"), ("features_json", "TEXT"),
                                  ("action", "TEXT"), ("model_version", "TEXT")):
            if name not in columns:
                conn.execute(f"ALTER TABLE btc_learning_predictions ADD COLUMN {name} {declaration}")
        conn.execute("INSERT OR IGNORE INTO btc_learning_schema_migrations VALUES (1,?)", (time.time(),))
        conn.execute("""CREATE INDEX IF NOT EXISTS btc_learning_memory_idx
            ON btc_learning_predictions(horizon,action,candle DESC)""")
        conn.execute("INSERT OR IGNORE INTO btc_learning_schema_migrations VALUES (2,?)", (time.time(),))
        conn.execute("INSERT OR IGNORE INTO btc_learning_schema_migrations VALUES (3,?)", (time.time(),))
        conn.execute("INSERT OR IGNORE INTO btc_learning_schema_migrations VALUES (4,?)", (time.time(),))
        conn.execute("""CREATE TABLE IF NOT EXISTS btc_learning_champion_versions(
            version_id TEXT PRIMARY KEY, horizon INTEGER NOT NULL, run_id TEXT NOT NULL,
            model_name TEXT NOT NULL, model_json TEXT NOT NULL, feature_config_json TEXT NOT NULL,
            validation_json TEXT NOT NULL, parent_version TEXT, created_at_utc REAL NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS btc_learning_champion_pointer(
            horizon INTEGER PRIMARY KEY, version_id TEXT NOT NULL,
            updated_at_utc REAL NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS btc_learning_champion_events(
            event_id INTEGER PRIMARY KEY AUTOINCREMENT, at_utc REAL NOT NULL,
            horizon INTEGER NOT NULL, action TEXT NOT NULL,
            from_version TEXT, to_version TEXT, evidence_json TEXT NOT NULL)""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS btc_champion_versions_no_update
            BEFORE UPDATE ON btc_learning_champion_versions
            BEGIN SELECT RAISE(ABORT,'BTC champion versions are immutable'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS btc_champion_versions_no_delete
            BEFORE DELETE ON btc_learning_champion_versions
            BEGIN SELECT RAISE(ABORT,'BTC champion versions are immutable'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS btc_champion_events_no_update
            BEFORE UPDATE ON btc_learning_champion_events
            BEGIN SELECT RAISE(ABORT,'BTC champion events are append-only'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS btc_champion_events_no_delete
            BEFORE DELETE ON btc_learning_champion_events
            BEGIN SELECT RAISE(ABORT,'BTC champion events are append-only'); END""")
        conn.execute("INSERT OR IGNORE INTO btc_learning_schema_migrations VALUES (5,?)", (time.time(),))
        if owns_transaction:
            conn.commit()
    except Exception:
        if owns_transaction:
            conn.rollback()
        raise


def migration_needed(conn):
    table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_learning_predictions'").fetchone()
    columns = ({row[1] for row in conn.execute("PRAGMA table_info(btc_learning_predictions)")} if table else set())
    version_table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_learning_schema_migrations'").fetchone()
    version = (conn.execute("SELECT max(version) FROM btc_learning_schema_migrations").fetchone()[0]
               if version_table else None)
    outcome_table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_prediction_outcomes'").fetchone()
    events_table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_agent_decision_events'").fetchone()
    direction_table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_direction_reviews'").fetchone()
    return (not {"issued_at", "features_json", "action", "model_version"} <= columns or
            not outcome_table or not events_table or not direction_table or version != 5)


def migrate(conn):
    database = next((row[2] for row in conn.execute("PRAGMA database_list")
                     if row[1] == "main" and row[2]), None)
    if not database:
        journal(conn)
        return None
    lock_path = Path(database).parent / "btc-learning-migration.lock"
    with lock_path.open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not migration_needed(conn):
            return None
        from btc_storage import backup_database
        backup = backup_database(database, Path(database).parent / "backups")
        journal(conn)
        return backup


def conflicting_times(conn, start=None, end=None):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_minute_conflicts'").fetchone():
        return set()
    clauses, args = [], []
    if start is not None:
        clauses.append("t>=?")
        args.append(start)
    if end is not None:
        clauses.append("t<=?")
        args.append(end)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    return {row[0] for row in conn.execute("SELECT t FROM btc_minute_conflicts"+where,args)}


def _decision_event(conn, *, decision_id, event_type, at, candle, horizon, payload, idempotency_key):
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(serialized.encode()).hexdigest()
    prior = conn.execute("""SELECT decision_id,event_type,at_utc,candle_utc,horizon_minutes,
        payload_sha256 FROM btc_agent_decision_events WHERE idempotency_key=?""", (idempotency_key,)).fetchone()
    identity = (decision_id,event_type,at,candle,horizon,digest)
    if prior:
        if tuple(prior) != identity:
            raise ValueError("BTC decision event idempotency key conflicts with saved evidence")
        return False
    conn.execute("""INSERT INTO btc_agent_decision_events
        (idempotency_key,decision_id,agent_id,event_type,at_utc,candle_utc,horizon_minutes,payload,payload_sha256)
        VALUES (?,?, 'jarvej-btc-intelligence', ?,?,?,?,?,?)""",
        (idempotency_key,decision_id,event_type,at,candle,horizon,serialized,digest))
    return True


class HistoricalArchiveUnavailable(OSError):
    """Training cannot proceed without the reference archive."""

    def __init__(self, reason, *, sqlite_code=None, sqlite_name=None, attempts=0):
        super().__init__(reason)
        self.report = {"state": "blocked", "operation": "read historical BTC candles",
                       "reason": reason, "sqlite_code": sqlite_code,
                       "sqlite_name": sqlite_name, "attempts": attempts}


def archive_locality(source, platform=None):
    """Do not synchronously read macOS File Provider placeholders."""
    platform = sys.platform if platform is None else platform
    for suffix in ("", "-wal", "-shm"):
        try:
            metadata = Path(str(source) + suffix).stat()
        except FileNotFoundError:
            if not suffix:
                return "Historical archive is missing"
            continue
        except OSError:
            return "Historical archive metadata is unavailable"
        # Darwin's SF_DATALESS is not exposed by all Python builds.
        if platform == "darwin" and getattr(metadata, "st_flags", 0) & getattr(stat, "SF_DATALESS", 0x40000000):
            return "Historical archive or SQLite sidecar is not downloaded to this Mac"
    return None


def archive_source():
    if LOCAL_HISTORY.parent.exists():
        return LOCAL_HISTORY
    return SOURCE


def archive_manifest(source):
    if Path(source) != LOCAL_HISTORY:
        return None
    try:
        metadata = json.loads(LOCAL_HISTORY.with_name("manifest.json").read_text())
        if (metadata["schema"], metadata["instrument"], metadata["resolution"]) != (1, "BTCUSD", "1m"):
            raise ValueError("unexpected archive identity")
        if not 0 < LOCAL_HISTORY.stat().st_size <= 64 * 1024 * 1024:
            raise ValueError("unexpected archive size")
        with LOCAL_HISTORY.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != metadata["sha256"]:
                raise ValueError("archive checksum mismatch")
        return metadata
    except (OSError, ValueError, KeyError, TypeError):
        raise HistoricalArchiveUnavailable("Local historical snapshot did not verify") from None


def read_archive(source, *, connect=None, sleep=None):
    unavailable = archive_locality(source)
    if unavailable:
        raise HistoricalArchiveUnavailable(unavailable)
    manifest = archive_manifest(source)
    connect = sqlite3.connect if connect is None else connect
    sleep = time.sleep if sleep is None else sleep
    for attempt in range(1, 4):
        try:
            with closing(connect(Path(source).absolute().as_uri() + "?mode=ro", uri=True, timeout=2)) as archive:
                rows = archive.execute("""SELECT time,open,high,low,close,volume FROM candles
                    WHERE symbol='BTCUSD' AND resolution='1m' ORDER BY time""").fetchall()
                if manifest:
                    content = hashlib.sha256(json.dumps(rows, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
                    if (not rows or len(rows) != manifest.get("rows") or content != manifest.get("contents_sha256")
                        or rows[0][0] != manifest.get("first_epoch_utc") or rows[-1][0] != manifest.get("last_epoch_utc")):
                        raise HistoricalArchiveUnavailable("Local historical snapshot contents did not verify", attempts=attempt)
                return rows
        except sqlite3.Error as error:
            code = getattr(error, "sqlite_errorcode", None)
            retry = isinstance(code, int) and code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_IOERR)
            if not retry or attempt == 3:
                raise HistoricalArchiveUnavailable("Historical archive could not be read",
                    sqlite_code=code, sqlite_name=getattr(error, "sqlite_errorname", None),
                    attempts=attempt) from None
            sleep(.25 * 2 ** (attempt - 1))


def bars(conn, include_history=True):
    live = conn.execute("SELECT * FROM btc_minute_bars ORDER BY t").fetchall()
    archived = read_archive(archive_source()) if include_history else []
    merged = {}
    conflicts = set()
    for raw in archived + live:
        try:
            timestamp = int(raw[0])
            o,h,l,c,v = (float(x) for x in raw[1:])
        except (TypeError, ValueError, OverflowError):
            continue
        if timestamp % 60 or not all(map(math.isfinite, (o,h,l,c,v))) or not 0 < l <= min(o,c) <= max(o,c) <= h or v < 0:
            continue
        value = (timestamp,o,h,l,c,v)
        if timestamp in merged and merged[timestamp] != value:
            conflicts.add(timestamp)
        merged[timestamp] = value
    conflicts.update(conflicting_times(conn))
    return [merged[t] for t in sorted(merged) if t not in conflicts]


def data_coverage(rows, conn):
    if not rows:
        return {"observed_minutes":0,"expected_grid_minutes":0,"missing_grid_minutes":0,
                "completeness_fraction":0.0,"contiguous_segments":0,"off_grid_minutes":0,
                "conflicted_minutes_excluded":0}
    stamps=[int(row[0]) for row in rows]
    expected=(stamps[-1]-stamps[0])//60+1
    missing=sum(max(0,(later-earlier)//60-1) for earlier,later in zip(stamps,stamps[1:]))
    gaps=sum(later-earlier>60 for earlier,later in zip(stamps,stamps[1:]))
    conflicts=conflicting_times(conn,stamps[0],stamps[-1])
    return {"observed_minutes":len(stamps),"expected_grid_minutes":expected,
            "missing_grid_minutes":max(0,expected-len(stamps)),
            "completeness_fraction":len(stamps)/expected if expected else 0.0,
            "contiguous_segments":1+gaps,"off_grid_minutes":sum(t%60!=0 for t in stamps),
            "conflicted_minutes_excluded":len(conflicts),
            "source_components":["Delta BTCUSD historical archive","Delta BTCUSD recovered minute bars"]}


def features(rows):
    basic = point(rows)
    if basic is None:
        return None
    last = rows[-1]
    high, low = max(r[2] for r in rows[:-1]), min(r[3] for r in rows[:-1])
    atr = sum(r[2]-r[3] for r in rows)/16
    return basic + [100*(last[4]/high-1), 100*(last[4]/low-1), 100*atr/last[4]]


def champion(conn, horizon):
    row = conn.execute("""SELECT v.version_id,v.run_id,v.model_name,v.model_json,
        v.feature_config_json,v.validation_json,v.parent_version,v.created_at_utc
        FROM btc_learning_champion_pointer p JOIN btc_learning_champion_versions v
          ON v.version_id=p.version_id WHERE p.horizon=?""", (horizon,)).fetchone()
    if not row:
        return None
    return {"version_id": row[0], "run_id": row[1], "model_name": row[2],
        "model": json.loads(row[3]), "feature_config": json.loads(row[4]),
        "validation": json.loads(row[5]), "parent_version": row[6],
        "created_at_utc": row[7]}


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def register_champion(conn, *, horizon, run_id, model_name, model, feature_config,
                      validation, action="PROMOTE", now=None):
    now = time.time() if now is None else now
    prior = champion(conn, horizon)
    prior_id = prior["version_id"] if prior else None
    material = {"horizon": horizon, "run_id": run_id, "model_name": model_name,
                "model": model, "features": feature_config}
    version_id = hashlib.sha256(_canonical(material).encode()).hexdigest()[:20]
    if prior_id == version_id:
        return {"changed": False, "version_id": version_id, "prior_version": prior_id}
    conn.execute("""INSERT OR IGNORE INTO btc_learning_champion_versions
        (version_id,horizon,run_id,model_name,model_json,feature_config_json,
         validation_json,parent_version,created_at_utc) VALUES (?,?,?,?,?,?,?,?,?)""",
        (version_id, horizon, run_id, model_name, _canonical(model),
         _canonical(feature_config), _canonical(validation), prior_id, now))
    conn.execute("""INSERT INTO btc_learning_champion_pointer VALUES (?,?,?)
        ON CONFLICT(horizon) DO UPDATE SET version_id=excluded.version_id,
        updated_at_utc=excluded.updated_at_utc""", (horizon, version_id, now))
    conn.execute("""INSERT INTO btc_learning_champion_events
        (at_utc,horizon,action,from_version,to_version,evidence_json)
        VALUES (?,?,?,?,?,?)""", (now, horizon, action, prior_id, version_id, _canonical(validation)))
    return {"changed": True, "version_id": version_id, "prior_version": prior_id}


def rollback_champion(conn, horizon, now=None, *, expected_version_id=None):
    now = time.time() if now is None else now
    current = champion(conn, horizon)
    if not expected_version_id:
        return {"rolled_back": False, "reason": "Expected promoted version is required for rollback."}
    if current and current["version_id"] != expected_version_id:
        return {"rolled_back": False, "version_id": current["version_id"],
                "reason": "Promoted version is no longer active; refusing to roll back a newer champion."}
    if not current:
        return {"rolled_back": False, "reason": "No active champion version is available."}
    activation = conn.execute("""SELECT from_version FROM btc_learning_champion_events
        WHERE horizon=? AND to_version=? AND action!='ROLLBACK'
        ORDER BY event_id DESC LIMIT 1""", (horizon, current["version_id"])).fetchone()
    previous = activation[0] if activation else None
    if not previous:
        return {"rolled_back": False, "reason": "No prior active champion is recorded for this activation."}
    changed = conn.execute("""UPDATE btc_learning_champion_pointer SET version_id=?,updated_at_utc=?
        WHERE horizon=? AND version_id=?""", (previous, now, horizon, expected_version_id)).rowcount
    if changed != 1:
        return {"rolled_back": False,
                "reason": "Champion pointer changed during rollback; no version was modified."}
    conn.execute("""INSERT INTO btc_learning_champion_events
        (at_utc,horizon,action,from_version,to_version,evidence_json)
        VALUES (?,?, 'ROLLBACK', ?, ?, ?)""",
        (now, horizon, current["version_id"], previous,
         _canonical({"reason": "operator or autonomous validation rollback"})))
    return {"rolled_back": True, "version_id": previous, "reverted_version": current["version_id"]}


def feature_rule_context(rows, horizon, probability):
    if horizon == 1 and len(rows) >= 16:
        prior_range = sum(row[2] - row[3] for row in rows[-16:-1]) / 15
        return "wide_range_fallback" if rows[-1][2] - rows[-1][3] > prior_range else None
    if horizon == 5 and len(rows) >= 16:
        recent_trend = rows[-1][4] > rows[-16][4]
        return "trend_agreement" if (probability >= .5) != recent_trend else None
    return None


def qualify_model(result):
    """Promotion gate uses a genuinely unseen holdout plus cost-stressed paper replay."""
    model_name = result.get("candidate")
    candidate = result.get("models", {}).get(model_name, {})
    incumbent = result.get("incumbent")
    baseline = result.get("baseline", {})
    performance = candidate.get("paper_performance", {}).get("overall", {})
    reasons = []
    if not result.get("holdout_non_overlapping"):
        reasons.append("holdout is not non-overlapping")
    if result.get("n_test", 0) < MIN_PROMOTION_SAMPLES:
        reasons.append(f"holdout has fewer than {MIN_PROMOTION_SAMPLES} outcomes")
    if not result.get("direction_gate"):
        reasons.append("candidate does not beat the baseline and available incumbent on Brier score")
    if incumbent and candidate.get("brier", 1) > incumbent.get("brier", 1) - .002:
        reasons.append("Brier improvement over incumbent is below 0.002")
    if candidate.get("brier", 1) > baseline.get("brier", 1) - .002:
        reasons.append("Brier improvement over baseline is below 0.002")
    if performance.get("trades", 0) < MIN_PROMOTION_TRADES:
        reasons.append(f"paper replay has fewer than {MIN_PROMOTION_TRADES} trades")
    if performance.get("stress_24bps_net_bps", -1) <= 0:
        reasons.append("paper replay is not profitable after 24 bps stress costs")
    if (performance.get("profit_factor") is None or performance.get("profit_factor", 0) <= 1.05):
        reasons.append("paper profit factor does not exceed 1.05")
    return {"qualified": not reasons, "reasons": reasons,
            "holdout_n": result.get("n_test", 0), "model": model_name,
            "candidate_brier": candidate.get("brier"), "incumbent_brier": incumbent.get("brier") if incumbent else None,
            "baseline_brier": baseline.get("brier"),
            "candidate_accuracy": candidate.get("accuracy"),
            "incumbent_accuracy": incumbent.get("accuracy") if incumbent else None,
            "baseline_accuracy": baseline.get("accuracy"),
            "brier_gain_vs_incumbent": ((incumbent.get("brier")-candidate.get("brier"))
                if incumbent and candidate.get("brier") is not None else None),
            "brier_gain_vs_baseline": ((baseline.get("brier")-candidate.get("brier"))
                if baseline.get("brier") is not None and candidate.get("brier") is not None else None),
            "paper": performance}


def promote_qualified_models(conn, run_id, report, models, now=None):
    now = time.time() if now is None else now
    outcomes = {}
    for horizon, result in report.get("horizons", {}).items():
        if "error" in result or horizon not in models:
            continue
        gate = qualify_model(result)
        if not gate["qualified"]:
            outcomes[horizon] = {**gate, "promoted": False}
            continue
        payload = models[horizon]
        registered = register_champion(conn, horizon=int(horizon), run_id=run_id,
            model_name=result["candidate"], model=payload["model"],
            feature_config={"version": FEATURE_VERSION, "fallbacks": {},
                            "baseline_probability": payload.get("baseline", .5)},
            validation=gate, now=now)
        outcomes[horizon] = {**gate, "promoted": registered["changed"],
                             "version_id": registered["version_id"],
                             "prior_version": registered["prior_version"]}
    return outcomes


def promote_feature_candidate(conn, *, run_id, horizon, feature, enabled, validation, now=None):
    allowed = {1: "wide_range_fallback", 5: "trend_agreement"}
    if allowed.get(horizon) != feature:
        return {"promoted": False, "reason": "Feature is not allowlisted for this horizon."}
    current = champion(conn, horizon)
    if not current:
        return {"promoted": False, "reason": "No validated model champion exists for this horizon."}
    config = dict(current["feature_config"])
    config["fallbacks"] = dict(config.get("fallbacks", {}))
    config["fallbacks"][feature] = bool(enabled)
    config["version"] = FEATURE_VERSION
    gate = {**validation, "feature": feature, "enabled": bool(enabled),
            "base_model_version": current["version_id"]}
    registered = register_champion(conn, horizon=horizon, run_id=run_id,
        model_name=current["model_name"], model=current["model"], feature_config=config,
        validation=gate, action="PROMOTE_FEATURE", now=now)
    return {"promoted": registered["changed"], "version_id": registered["version_id"],
            "prior_version": registered["prior_version"], "feature": feature,
            "enabled": bool(enabled), "validation": gate}


def champion_report(conn):
    active = []
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_learning_champion_pointer'").fetchone():
        active = [{"horizon": row[0], "version_id": row[1], "run_id": row[2],
                   "model_name": row[3], "feature_config": json.loads(row[4]),
                   "validation": json.loads(row[5]), "parent_version": row[6],
                   "created_at_utc": row[7]}
            for row in conn.execute("""SELECT v.horizon,v.version_id,v.run_id,v.model_name,
                v.feature_config_json,v.validation_json,v.parent_version,v.created_at_utc
                FROM btc_learning_champion_pointer p JOIN btc_learning_champion_versions v
                ON v.version_id=p.version_id ORDER BY v.horizon""")]
    events = []
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_learning_champion_events'").fetchone():
        events = [{"at_utc": row[0], "horizon": row[1], "action": row[2],
                   "from_version": row[3], "to_version": row[4], "evidence": json.loads(row[5])}
            for row in conn.execute("""SELECT at_utc,horizon,action,from_version,to_version,evidence_json
                FROM btc_learning_champion_events ORDER BY event_id DESC LIMIT 20""")]
    return {"active": active, "events": events,
            "policy": "Analysis only. Forecasts and outcomes are recorded; candidates are not automatically promoted and no paper entries are generated."}


def execution_details(rows, side):
    """Return a cost-modeled ATR bracket with its observed candle-time bounds."""
    if side not in (-1, 1) or len(rows) < 17:
        raise ValueError("Execution needs a LONG/SHORT side and at least 17 candles")
    entry = rows[16][1]
    atr = max(entry*.0005, sum(r[2]-r[3] for r in rows[:16])/16)
    stop, target = entry-side*atr, entry+side*2*atr
    outcome = "time expiry"
    exit_price = rows[-1][4]
    exit_time = rows[-1][0]
    for candle_time, op, high, low, *_ in rows[16:]:
        stop_hit = low <= stop if side > 0 else high >= stop
        target_hit = high >= target if side > 0 else low <= target
        if stop_hit:
            exit_price = min(op,stop) if side > 0 else max(op,stop)
            outcome = "stop"
            exit_time = candle_time
            break
        if target_hit:
            exit_price, outcome = target, "target"
            exit_time = candle_time
            break
    net_bps = 10000*side*(exit_price/entry-1)-COST_BPS
    return net_bps, outcome, rows[16][0], exit_time


def execution(rows, side):
    """Compatibility wrapper for the modeled return and bracket outcome."""
    return execution_details(rows, side)[:2]


def samples(rows, horizon):
    for i in range(15,len(rows)-horizon):
        window = rows[i-15:i+horizon+1]
        if any(b[0]-a[0]!=60 for a,b in zip(window,window[1:])):
            continue
        x = features(window[:16])
        end = window[-1]
        start = window[15]
        yield start[0], end[0], x, int(end[4]>start[4]), window


def libraries():
    modules = {}
    status = {}
    for name in ("sklearn.linear_model","lightgbm","xgboost"):
        try:
            modules[name] = importlib.import_module(name)
            status[name] = "available"
        except (ImportError, OSError, ValueError) as error:
            status[name] = type(error).__name__
    return modules, status


def fit_models(modules, xs, ys):
    if "sklearn.linear_model" in modules:
        import numpy as np
        x = np.asarray(xs)
        center = x.mean(axis=0)
        scale = np.maximum(x.std(axis=0), 1e-6)
        model = modules["sklearn.linear_model"].LogisticRegression(max_iter=250)
        model.fit((x-center)/scale, ys)
        yield "scikit-learn logistic", {"kind":"logistic","center":center.tolist(),"scale":scale.tolist(),
            "coef":model.coef_[0].tolist(),"intercept":float(model.intercept_[0]),
            "fit_iterations":int(max(model.n_iter_))}
    if "lightgbm" in modules:
        import numpy as np
        lgb = modules["lightgbm"]
        model = lgb.train({"objective":"binary","num_leaves":7,"min_data_in_leaf":120,
            "learning_rate":.05,"num_threads":2,"verbosity":-1}, lgb.Dataset(np.asarray(xs),label=ys), num_boost_round=60)
        yield "LightGBM", {"kind":"lightgbm","model":model.model_to_string(),"fit_iterations":int(model.current_iteration())}
    if "xgboost" in modules:
        xgb = modules["xgboost"]
        model = xgb.train({"objective":"binary:logistic","max_depth":3,"eta":.05,"nthread":2,
            "tree_method":"hist"},xgb.DMatrix(xs,label=ys),num_boost_round=60)
        yield "XGBoost", {"kind":"xgboost","model":bytes(model.save_raw(raw_format="json")).decode(),"fit_iterations":int(model.num_boosted_rounds())}
    if not modules:
        raise RuntimeError("No candidate libraries available; existing local logistic remains active")


def predict(model, xs):
    if model["kind"] == "logistic":
        return [sigmoid(model["intercept"]+sum(w*(v-m)/s for w,v,m,s in
            zip(model["coef"],x,model["center"],model["scale"]))) for x in xs]
    if model["kind"] == "lightgbm":
        import lightgbm
        import numpy as np
        return lightgbm.Booster(model_str=model["model"]).predict(np.asarray(xs), num_threads=2)
    import xgboost
    booster = xgboost.Booster()
    booster.load_model(bytearray(model["model"], "utf-8"))
    return booster.predict(xgboost.DMatrix(xs))


def metrics(probabilities, ys):
    return {"accuracy":sum((p>=.5)==bool(y) for p,y in zip(probabilities,ys))/len(ys),
            "brier":sum((float(p)-y)**2 for p,y in zip(probabilities,ys))/len(ys)}


def non_overlapping(rows):
    """Keep at most one outcome per horizon interval, in chronological order."""
    selected=[]
    next_available=0
    for row in sorted(rows,key=lambda item:item[0]):
        if row[0]>=next_available:
            selected.append(row)
            next_available=row[1]
    return selected


def paper_performance(trades):
    def summarize(items):
        values=[float(item["net_bps"]) for item in items]
        wins=sum(value>0 for value in values)
        losses=sum(value<0 for value in values)
        gain=sum(value for value in values if value>0)
        loss=sum(value for value in values if value<0)
        equity=peak=drawdown=0.0
        for value in values:
            equity+=value
            peak=max(peak,equity)
            drawdown=max(drawdown,peak-equity)
        gross_bps=sum(values)+len(values)*COST_BPS
        return {"trades":len(values),"wins":wins,"losses":losses,
                "breakeven":len(values)-wins-losses,
                "gross_bps":round(gross_bps,2),
                "net_bps":round(sum(values),2),
                "stress_24bps_net_bps":round(gross_bps-len(values)*24,2),
                "profit_factor":round(gain/abs(loss),4) if loss else None,
                "profit_factor_state":"calculated" if loss else "no net losses to divide by",
                "max_drawdown_bps":round(drawdown,2)}
    return {"overall":summarize(trades),"LONG":summarize([x for x in trades if x["side"]=="LONG"]),
            "SHORT":summarize([x for x in trades if x["side"]=="SHORT"])}


def walk_forward_folds(development, fractions=(.55,.70,.85,1.0)):
    """Expanding validation windows; purge training labels that cross each boundary."""
    if len(fractions)<3 or fractions[0]<=0 or fractions[-1]!=1.0 or any(
            right<=left for left,right in zip(fractions,fractions[1:])):
        raise ValueError("Invalid walk-forward fold boundaries")
    folds=[]
    total=len(development)
    for index,(start_fraction,end_fraction) in enumerate(zip(fractions,fractions[1:]),1):
        start_index=max(1,int(total*start_fraction))
        end_index=min(total,int(total*end_fraction))
        if end_index<=start_index:
            raise ValueError("Insufficient data for walk-forward folds")
        validation_start=development[start_index][0]
        validation_end=(development[end_index][0] if end_index<total
                        else development[-1][0]+1)
        training=[row for row in development if row[1]<validation_start]
        validation=[row for row in development if validation_start<=row[0]<validation_end]
        scored_validation=non_overlapping(validation)
        if len(training)<400 or len({row[3] for row in training})<2 or len(scored_validation)<5:
            raise ValueError("Insufficient purged walk-forward training or validation observations")
        folds.append({"index":index,"training":training,"validation":validation,
                      "scored_validation":scored_validation,
                      "validation_start":validation_start,"validation_end":validation_end})
    return folds


def compare(rows, horizon, cutoff, modules, incumbent):
    from btc_minute import prediction
    data = list(samples(rows,horizon))
    development = [r for r in data if r[1]<cutoff]
    test_candidates = [r for r in data if r[0]>=cutoff]
    test = non_overlapping(test_candidates)
    minimum_test=max(20,math.ceil(200/horizon))
    if len(development)<500 or len(test)<minimum_test:
        raise ValueError("Insufficient contiguous unseen observations")
    folds=walk_forward_folds(development)
    fold_scores={}
    fold_report=[]
    for fold in folds:
        scores={}
        for name,model in fit_models(modules,[r[2] for r in fold["training"]],
                                     [r[3] for r in fold["training"]]):
            score=metrics(predict(model,[r[2] for r in fold["scored_validation"]]),
                          [r[3] for r in fold["scored_validation"]])["brier"]
            fold_scores.setdefault(name,[]).append(score)
            scores[name]=score
        fold_report.append({"fold":fold["index"],"train_samples":len(fold["training"]),
            "validation_candidates":len(fold["validation"]),
            "validation_samples":len(fold["scored_validation"]),"validation_start":fold["validation_start"],
            "validation_end_exclusive":fold["validation_end"],
            "training_labels_end_before":fold["validation_start"],"brier_by_model":scores})
    if not fold_scores:
        raise ValueError("No candidates completed purged walk-forward validation")
    selection={name:sum(scores)/len(scores) for name,scores in fold_scores.items()}
    best=min(selection,key=selection.get)
    final_models=dict(fit_models(modules,[r[2] for r in development],[r[3] for r in development]))
    if best not in final_models:
        raise ValueError("Walk-forward winner was unavailable for final pre-holdout fit")
    chance = sum(r[3] for r in development)/len(development)
    y = [r[3] for r in test]
    x = [r[2] for r in test]
    baseline = metrics([chance]*len(test),y)
    if incumbent:
        if incumbent.get("kind") in ("logistic", "lightgbm", "xgboost"):
            active_probabilities = predict(incumbent, x)
        elif (horizon == 5 and all(key in incumbent for key in
                ("mean", "scale", "weights")) and
              all(len(incumbent[key]) == 5 for key in ("mean", "scale")) and
              len(incumbent["weights"]) == 6):
            active_probabilities = [minute_prediction(incumbent, value[:5]) for value in x]
        else:
            # Old champion pointers can contain metadata-only payloads. They are
            # not models, so exclude them from scoring and let candidates train.
            active_probabilities = None
        active = metrics(active_probabilities, y) if active_probabilities is not None else None
    else:
        active = None
    comparisons, models = {}, {}
    for name, model in final_models.items():
        probabilities = predict(model,x)
        stats = metrics(probabilities,y)
        paper = []
        regimes = {}
        after = 0
        funding_excluded = 0
        for row, p in zip(test,probabilities):
            if row[0]<after:
                continue
            regime = "breakout" if row[2][5]>0 or row[2][6]<0 else (
                "reversal" if row[2][0]*row[2][2]<0 else "range or trend")
            bucket = regimes.setdefault(regime,{"count":0,"correct":0})
            bucket["count"] += 1
            bucket["correct"] += int((p>=.5)==bool(row[3]))
            if not .45 < p < .55:
                side=1 if p>=.55 else -1
                net,event,entry_at,exit_at=execution_details(row[4],side)
                after = row[1]
                if funding_overlap(entry_at,exit_at):
                    funding_excluded += 1
                    continue
                paper.append({"net_bps":net,"exit":event,"side":"LONG" if side>0 else "SHORT",
                              "candle":row[0]})
        performance=paper_performance(paper)
        stats.update({"bracket_trades":len(paper),"bracket_net_bps":performance["overall"]["net_bps"],
                      "funding_boundary_excluded":funding_excluded,
                      "paper_performance":performance,
                      "stops":sum(r["exit"]=="stop" for r in paper),"targets":sum(r["exit"]=="target" for r in paper),
                      "regimes":regimes})
        comparisons[name], models[name] = stats, model
    chosen = comparisons[best]
    return {"n_train":len(development),"n_validation":sum(len(f["scored_validation"]) for f in folds),
            "validation_method":"three expanding folds with purged training labels and non-overlapping scores",
            "validation_folds":fold_report,"validation_brier":selection,
            "n_test":len(test),"holdout_non_overlapping":True,"baseline":baseline,"incumbent":active,
            "models":comparisons,"candidate":best,"direction_gate":chosen["brier"]<baseline["brier"]
            and (active is None or chosen["brier"]<active["brier"])}, {"model":models[best],"baseline":chance}


def score(conn, live):
    mapping = {r[0]:r for r in live}
    pending = conn.execute("""SELECT run,candle,horizon,probability,action,benchmark,
        features_json,model_version,issued_at FROM btc_learning_predictions
                                WHERE actual IS NULL AND candle>? ORDER BY candle,horizon""", (min(mapping,default=0)-60,)).fetchall()
    for run, t, horizon, p, action, benchmark, features_json, model_version, issued_at in pending:
        if not all(t+60*i in mapping for i in range(-15,horizon+1)):
            continue
        window = [mapping[t+60*i] for i in range(-15,horizon+1)]
        if conflicting_times(conn,t-15*60,t+horizon*60):
            continue
        direction = 1 if action == "LONG" else -1 if action == "SHORT" else None
        net, net_status = None, "no_trade_decision" if direction is None else "overlapping_paper_forecast"
        if direction is not None:
            net_status = "analysis_only_no_simulated_fill"
        actual = int(window[-1][4]>window[15][4])
        evidence = json.dumps([[row[0],row[1],row[2],row[3],row[4],row[5]] for row in window],
                              separators=(",",":"),allow_nan=False)
        digest = hashlib.sha256(evidence.encode()).hexdigest()
        decision_id = hashlib.sha256(f"{run}:{t}:{horizon}".encode()).hexdigest()
        decision_recorded = bool(issued_at is not None and features_json and model_version and
                                 action in ("LONG", "SHORT", "NO TRADE"))
        conn.execute("""INSERT OR IGNORE INTO btc_prediction_outcomes
            VALUES (?,?,?,?,?,?,?)""",(run,t,horizon,time.time(),actual,net,digest))
        _decision_event(conn,decision_id=decision_id,event_type="OUTCOME_VERIFIED",at=time.time(),
            candle=t,horizon=horizon,idempotency_key=f"{decision_id}:outcome:{digest}",
            payload={"actual_up":actual,"realized_net_bps":net,"realized_net_status":net_status,
                     "market_evidence_sha256":digest,
                     "prediction_run":run,
                     "original_decision_available":decision_recorded,"action":action,
                     "probability_up":p,"benchmark_probability_up":benchmark,
                     "model_version":model_version,"features_json":features_json})
        conn.execute("""UPDATE btc_learning_predictions SET actual=?,realized_bps=?
                         WHERE run=? AND candle=? AND horizon=?""",
                     (actual,net,run,t,horizon))


def select_forward_model(conn, horizon, fallback_candidate):
    """Read-only choice; never alters a champion pointer or promotes a shadow model."""
    def usable(record):
        if not isinstance(record, dict):
            return False
        model = record.get("model")
        if not isinstance(model, dict):
            return False
        kind = model.get("kind")
        if kind == "logistic":
            return (all(isinstance(model.get(k), list) and model[k] for k in ("coef","center","scale"))
                    and type(model.get("intercept")) in (int, float)
                    and len(model["coef"]) == len(model["center"]) == len(model["scale"])
                    and all(type(v) in (int,float) and math.isfinite(v) and v>0 for v in model["scale"]))
        return kind in ("lightgbm","xgboost") and isinstance(model.get("model"),str) and bool(model["model"])
    try:
        incumbent = champion(conn, horizon)
    except (TypeError, ValueError, KeyError):
        incumbent = None
    if usable(incumbent) and isinstance(incumbent.get("feature_config"),dict):
        fallback_baseline = fallback_candidate.get("baseline", .5) if isinstance(fallback_candidate,dict) else .5
        return {"model":incumbent["model"],
                "baseline":incumbent["feature_config"].get("baseline_probability",fallback_baseline),
                "feature_config":incumbent["feature_config"],
                "algorithm_version":incumbent["version_id"]}, "verified_format_champion"
    if usable(fallback_candidate):
        return {**fallback_candidate,"feature_config":{"fallbacks":{}}}, "shadow_only_model_pointer_unusable"
    return None, "no_compatible_model"


def forward(conn, live, run, models, now):
    if not live or not 0 <= now-(live[-1][0]+60) < 60:
        return
    x = features(live[-16:])
    if x is None:
        return
    if conflicting_times(conn,live[-16][0],live[-1][0]):
        return
    for horizon, fallback_candidate in models.items():
        t = live[-1][0]
        if conn.execute("SELECT 1 FROM btc_learning_predictions WHERE run=? AND candle=? AND horizon=?",
                        (run,t,horizon)).fetchone():
            continue
        candidate, model_source = select_forward_model(conn, int(horizon), fallback_candidate)
        if not candidate:
            continue
        try:
            p = float(predict(candidate["model"], [x])[0])
        except (KeyError, ValueError, TypeError, IndexError, ImportError, RuntimeError, OSError):
            continue  # malformed model cannot interrupt scoring at other horizons
        if not math.isfinite(p) or not 0 <= p <= 1:
            continue
        fallback_name = feature_rule_context(live[-16:], int(horizon), p)
        fallback_rules = candidate["feature_config"].get("fallbacks", {})
        if fallback_name and fallback_rules.get(fallback_name, False):
            p = float(candidate["baseline"])
        action = "NO TRADE"  # research forecasts carry probability, not an executable action
        model_version = candidate.get("algorithm_version") or hashlib.sha256(_canonical({
            "model": candidate["model"], "features": candidate["feature_config"]}).encode()).hexdigest()[:20]
        feature_version = hashlib.sha256(_canonical(candidate["feature_config"]).encode()).hexdigest()[:16]
        decision_id = hashlib.sha256(f"{run}:{t}:{horizon}".encode()).hexdigest()
        market_evidence = json.dumps(live[-16:],separators=(",",":"),allow_nan=False)
        market_digest = hashlib.sha256(market_evidence.encode()).hexdigest()
        conn.execute("""INSERT INTO btc_learning_predictions
            (run,candle,horizon,probability,benchmark,issued_at,features_json,action,model_version)
            VALUES (?,?,?,?,?,?,?,?,?)""",
                     (run,t,horizon,p,candidate["baseline"],now,
                      json.dumps(x,separators=(",",":"),allow_nan=False),action,model_version))
        _decision_event(conn,decision_id=decision_id,event_type="PREDICTION_ISSUED",at=now,
            candle=t,horizon=horizon,idempotency_key=f"{decision_id}:issued",
            payload={"prediction_run":run,"agent_id":"jarvej-btc-intelligence",
                     "decision_at_utc":now,"candle_utc":t,"horizon_minutes":horizon,
                     "probability_up":p,"benchmark_probability_up":candidate["baseline"],
                     "model_source":model_source,
                     "action":action,"strategy_version":VERSION,"model_version":model_version,
                     "algorithm_version":model_version,"feature_version":feature_version,
                     "feature_fallback_applied":fallback_name if fallback_name and fallback_rules.get(fallback_name, False) else None,
                     "features":x,"market_evidence_sha256":market_digest,
                     "market_evidence_window_start_utc":live[-16][0],
                     "market_evidence_window_end_utc":live[-1][0],
                     "outcome_available_at_decision":False})


def accuracy_interval(correct, total):
    """Approximate 95% Wilson interval; market dependence can widen uncertainty."""
    z = 1.96
    p = correct / total
    denominator = 1 + z*z/total
    center = (p + z*z/(2*total))/denominator
    margin = z*math.sqrt(p*(1-p)/total + z*z/(4*total*total))/denominator
    return [max(0,center-margin),min(1,center+margin)]


def training_due(force, retry_due, ready, new_bars):
    return bool(force or (retry_due and (not ready or new_bars >= 1440)))


def paired_forward_review(rows):
    """A conservative descriptive review of paired paper outcomes; never promotes."""
    n=len(rows)
    y=[outcome for _,_,outcome in rows]
    candidate=metrics([p for p,_,_ in rows],y)
    frozen=metrics([b for _,b,_ in rows],y)
    wins=losses=0
    for p,b,actual in rows:
        left,right=(p>=.5)==bool(actual),(b>=.5)==bool(actual)
        wins+=left and not right
        losses+=right and not left
    if n<MIN_PROMOTION_SAMPLES:
        state="Insufficient forward evidence"
    elif wins>losses and candidate["brier"]<frozen["brier"]:
        state="Observed paired lead · not a promotion"
    else:
        state="No consistent paired lead"
    return {"state":state,"review_floor":MIN_PROMOTION_SAMPLES,"model_only_correct":wins,
            "baseline_only_correct":losses,"same_result":n-wins-losses,
            "model":candidate,"baseline":frozen}


def forward_audit(conn, run):
    """Compare candidate and frozen baseline on the same non-overlapping outcomes."""
    groups = {}
    last_target = {}
    for h,t,p,benchmark,actual in conn.execute("""SELECT horizon,candle,probability,benchmark,actual
        FROM btc_learning_predictions WHERE run=? AND actual IS NOT NULL ORDER BY horizon,candle""", (run,)):
        if (h not in HORIZONS or type(t) is not int or type(actual) is not int or actual not in (0,1)
                or type(p) not in (int,float) or not 0<=p<=1
                or type(benchmark) not in (int,float) or not 0<=benchmark<=1
                or t < last_target.get(h, 0)):
            continue
        groups.setdefault(h, []).append((p,benchmark,actual))
        last_target[h] = t + 60*h
    result=[]
    for h,rows in groups.items():
        review=paired_forward_review(rows)
        result.append({"horizon":h,"scored":len(rows),"up":sum(y for _,_,y in rows),
            "accuracy_interval":accuracy_interval(sum((p>=.5)==bool(y) for p,_,y in rows),len(rows)),
            "model":review.pop("model"), "baseline":review.pop("baseline"), "review":review})
    return result


def publish(conn, state=None, *, storage=None):
    latest = conn.execute("SELECT id,report,state,at FROM btc_learning_runs ORDER BY at DESC LIMIT 1").fetchone()
    report = json.loads(latest[1]) if latest else {}
    if latest:
        report["run"], report["started_at"] = latest[0], latest[3]
    report.update({"state":state or (latest[2] if latest else "waiting"),"updated_at":time.time(),
                   "qualified":False})
    if storage:
        report["storage"] = storage
    report["live"] = []
    report["forward_audit"] = forward_audit(conn, latest[0]) if latest else []
    journal = conn.execute("""SELECT
        sum(event_type='PREDICTION_ISSUED'),
        sum(event_type='OUTCOME_VERIFIED'),
        sum(event_type='OUTCOME_VERIFIED' AND json_extract(payload,'$.original_decision_available')=0),
        sum(event_type='OUTCOME_VERIFIED' AND json_extract(payload,'$.realized_net_status')='funding_boundary_without_verified_rate'),
        max(at_utc) FROM btc_agent_decision_events""").fetchone()
    report["decision_journal"] = {"issued":journal[0] or 0,"outcome_events":journal[1] or 0,
        "legacy_outcomes_without_original_decision":journal[2] or 0,
        "funding_boundary_unpriced":journal[3] or 0,
        "last_event_at_utc":journal[4],"append_only":True}
    report["champions"] = champion_report(conn)
    if latest:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_feedback'").fetchone():
            feedback = conn.execute("SELECT report FROM btc_feedback WHERE run=? AND version='shrink-to-frozen-baseline-v1'",(latest[0],)).fetchone()
            report["feedback"] = json.loads(feedback[0]) if feedback else None
            verification = conn.execute("SELECT report FROM btc_feedback WHERE run=? AND version=?",
                                        (latest[0],"fixed-half-shrink-verification-v1")).fetchone()
            report["verified_feedback"] = json.loads(verification[0]) if verification else None
            abstention=conn.execute("SELECT report FROM btc_feedback WHERE run=? AND version=?",
                                    (latest[0],lead.ABSTENTION)).fetchone()
            report["abstention"] = json.loads(abstention[0]) if abstention else None
            report["autonomous_research"] = autonomous_reports(conn, latest[0])
            report["strategy_trials"] = strategy_results(conn, latest[0])
        funding_excluded = {row[0]:row[1] for row in conn.execute("""SELECT
              json_extract(payload,'$.horizon_minutes'),count(*)
              FROM btc_agent_decision_events WHERE event_type='OUTCOME_VERIFIED'
                AND json_extract(payload,'$.realized_net_status')='funding_boundary_without_verified_rate'
                AND json_extract(payload,'$.prediction_run')=?
              GROUP BY json_extract(payload,'$.horizon_minutes')""",(latest[0],))}
        for h,n,acc,brier,base,net,net_scored in conn.execute("""SELECT horizon,count(actual),
              avg((probability>=.5)=actual),avg((probability-actual)*(probability-actual)),
              avg((benchmark-actual)*(benchmark-actual)),sum(realized_bps),count(realized_bps)
              FROM btc_learning_predictions WHERE run=? GROUP BY horizon ORDER BY horizon""",(latest[0],)):
            report["live"].append({"horizon":h,"scored":n,"accuracy":acc,"brier":brier,
                                   "baseline_brier":base,"hypothetical_net_bps":net,
                                   "net_return_scored":net_scored,
                                   "funding_boundary_unpriced":funding_excluded.get(h,0)})
        report["outcomes"] = [dict(zip(("candle","horizon","probability","actual","hypothetical_net_bps",
                                        "action","model_version"),row))
            for row in conn.execute("""SELECT candle,horizon,probability,actual,realized_bps,action,model_version
                FROM btc_learning_predictions WHERE run=? AND actual IS NOT NULL
                ORDER BY candle DESC,horizon LIMIT 15""",(latest[0],))]
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_direction_reviews'").fetchone():
        direction = conn.execute("SELECT report FROM btc_direction_reviews ORDER BY review_id DESC LIMIT 1").fetchone()
        report["direction_review"] = json.loads(direction[0]) if direction else None
    atomic_json(OUTPUT, report)
    if state is None:
        try:
            ai = json.loads((ROOT/"static/btc-ai-summary.json").read_text())
            minute = json.loads((ROOT/"static/btc-minute-summary.json").read_text())
            morning_report(DB.parent, report, ai, minute)
        except (OSError, ValueError, KeyError):
            pass


def cycle(conn, force=False):
    live = bars(conn,False)
    score(conn,live)
    conn.commit()
    ready = conn.execute("""SELECT id,latest,models FROM btc_learning_runs
                            WHERE state='shadow testing' ORDER BY at DESC LIMIT 1""").fetchone()
    attempt = conn.execute("SELECT at,latest,state FROM btc_learning_runs ORDER BY at DESC LIMIT 1").fetchone()
    now = int(time.time())
    new = sum(t>ready[1] for t,*_ in live) if ready else 0
    retry_due = not attempt or attempt[2] in ("shadow testing","interrupted") or now-attempt[0]>=3600
    training_archive_issue = archive_issue = None
    rows = None
    if training_due(force, retry_due, ready, new):
        try:
            rows = bars(conn)
        except HistoricalArchiveUnavailable as error:
            training_archive_issue = archive_issue = error.report
    if rows is not None:
        if len(rows)<2500:
            raise ValueError("Insufficient verified BTCUSD bars")
        cutoff = ready[1]+60 if ready else rows[len(rows)*7//10][0]
        identity = hashlib.sha256(json.dumps([VERSION,cutoff,rows[-1][0],now]).encode()).hexdigest()[:16]
        report = {"cutoff":cutoff,"bars":len(rows),"from":rows[0][0],"through":rows[-1][0],
                  "data_coverage":data_coverage(rows,conn),
                  "assumed_round_trip_bps":COST_BPS,"horizons":{}}
        conn.execute("INSERT INTO btc_learning_runs VALUES (?,?,?,?,?,?,NULL)",
                     (identity,now,cutoff,rows[-1][0],"training",json.dumps(report)))
        conn.commit()
        publish(conn)
        models = {}
        try:
            modules, report["libraries"] = libraries()
            stored = conn.execute("SELECT payload FROM btc_minute_models ORDER BY created DESC LIMIT 1").fetchone()
            legacy_incumbent = json.loads(stored[0]) if stored else None
            for horizon in HORIZONS:
                try:
                    current = champion(conn, horizon)
                    incumbent = current["model"] if current else (
                        legacy_incumbent if horizon == 5 else None)
                    label_end = incumbent.get("last_training_label") if incumbent else None
                    result, model = compare(rows,horizon,cutoff,modules,
                        incumbent if incumbent and (not label_end or cutoff>parse_time(label_end)) else None)
                except ValueError as error:
                    report["horizons"][str(horizon)] = {"error":str(error)}
                else:
                    report["horizons"][str(horizon)] = result
                    models[str(horizon)] = model
                conn.execute("UPDATE btc_learning_runs SET report=? WHERE id=?",(json.dumps(report),identity))
                conn.commit()
                publish(conn)
            if not models:
                raise ValueError("No evaluable candidate horizons")
        except (RuntimeError,ValueError,ImportError,OSError) as error:
            report["error"] = str(error)
            conn.execute("UPDATE btc_learning_runs SET state='blocked',report=? WHERE id=?",
                         (json.dumps(report),identity))
        else:
            report["champion_updates"] = {"state":"shadow only; no automatic promotion"}
            conn.execute("UPDATE btc_learning_runs SET state='shadow testing',report=?,models=? WHERE id=?",
                         (json.dumps(report),json.dumps(models),identity))
            ready = (identity,rows[-1][0],json.dumps(models))
        conn.commit()
    if ready:
        forward(conn,live,ready[0],json.loads(ready[2]),time.time())
        conn.commit()
        # Keep the separate analysis-only Sandbox challenger on the same live
        # candles without adding it to the production forecast or champion path.
        try:
            from btc_sandbox_shadow import observe as observe_sandbox_shadow
            observe_sandbox_shadow(conn,live,time.time())
            conn.commit()
        except (sqlite3.Error,ImportError,OSError,ValueError,KeyError,TypeError,RuntimeError) as error:
            conn.rollback()
            print("BTC Sandbox shadow check unavailable: "+type(error).__name__,flush=True)
        review_feedback(conn, ready[0])
        conn.commit()
        direction_table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_direction_reviews'").fetchone()
        latest_direction = (conn.execute("""SELECT created_at_utc FROM btc_direction_reviews
            ORDER BY review_id DESC LIMIT 1""").fetchone() if direction_table else None)
        if not latest_direction or time.time() - latest_direction[0] >= 86400:
            import btc_direction_review
            conn.commit()
            try:
                if not archive_issue:
                    history = rows if rows is not None else bars(conn)
                    btc_direction_review.persist(conn, ready[0], history)
                    conn.commit()
            except HistoricalArchiveUnavailable as error:
                archive_issue = error.report
    conn.commit()
    if archive_issue:
        publish(conn, "live paper scoring; historical archive blocked", storage=archive_issue)
    else:
        publish(conn)
    return training_archive_issue


def run_training_request(conn, task=None):
    task = task or btc_autonomy.training_request(conn)
    if not task:
        return False
    claimed = conn.execute("UPDATE btc_improvement_queue SET state='running',updated_at_utc=? "
                           "WHERE id=? AND kind='training' AND state='queued'", (time.time(), task["id"]))
    conn.commit()
    if not claimed.rowcount:
        return False
    latest = conn.execute("SELECT id,at,state,report FROM btc_learning_runs ORDER BY at DESC LIMIT 1").fetchone()
    incumbent_run = task["params"].get("incumbent_run")
    if latest and latest[0] != incumbent_run and latest[1] >= int(task["created_at"]) - 1 and latest[2] != "training":
        result = {"run_id": latest[0], "state": latest[2], "report": json.loads(latest[3] or "{}")}
        btc_autonomy.complete_training_request(conn, task["id"], result,
            error="Candidate validation was blocked; no promotion occurred." if latest[2] == "blocked" else None)
        return True
    try:
        storage = cycle(conn, force=True)
    except (sqlite3.Error, OSError, ValueError, ImportError, RuntimeError) as error:
        conn.rollback()
        btc_autonomy.complete_training_request(conn, task["id"], {}, type(error).__name__)
        raise
    if storage:
        btc_autonomy.complete_training_request(conn, task["id"], {"historical_archive": storage}, storage["reason"])
        return True
    latest = conn.execute("SELECT id,at,state,report FROM btc_learning_runs ORDER BY at DESC LIMIT 1").fetchone()
    if latest and latest[0] != incumbent_run and latest[1] >= int(task["created_at"]) - 1 and latest[2] != "training":
        result = {"run_id": latest[0], "state": latest[2], "report": json.loads(latest[3] or "{}")}
        btc_autonomy.complete_training_request(conn, task["id"], result,
            error="Candidate validation was blocked; no promotion occurred." if latest[2] == "blocked" else None)
    return True


def parse_time(value):
    from datetime import datetime
    return datetime.fromisoformat(value).timestamp()


def _sqlite_busy(error):
    if not isinstance(error, sqlite3.OperationalError):
        return False
    code = getattr(error, "sqlite_errorcode", None)
    if code is not None and code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return True
    message = str(error).lower()
    return "database is locked" in message or "database is busy" in message


def initialize_runtime_state(conn, *, attempts=5, sleep=None):
    if type(attempts) is not int or not 1 <= attempts <= 10:
        raise ValueError("Learner startup retries are outside their bounds")
    sleep = time.sleep if sleep is None else sleep
    for attempt in range(attempts):
        try:
            btc_autonomy.initialize(conn)
            conn.execute("UPDATE btc_improvement_queue SET state='queued',updated_at_utc=?,error=NULL "
                         "WHERE kind='training' AND state='running'", (time.time(),))
            conn.execute("UPDATE btc_learning_runs SET state='interrupted' WHERE state='training'")
            conn.commit()
            return {"attempts": attempt + 1}
        except sqlite3.OperationalError as error:
            conn.rollback()
            if not _sqlite_busy(error) or attempt + 1 == attempts:
                raise
            delay = min(.25 * (2 ** attempt), 4.0)
            print(f"BTC learner startup database busy; retry {attempt + 1}/{attempts - 1} in {delay:.2f}s",
                  flush=True)
            sleep(delay)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--follow",type=int)
    options = parser.parse_args()
    with (DB.parent/"btc-learning.lock").open("ab") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with closing(sqlite3.connect(DB,timeout=15)) as conn:
            migrate(conn)
            lead.initialize(conn)
            initialize_runtime_state(conn)
            while True:
                if options.follow:
                    try:
                        os.kill(options.follow,0)
                    except ProcessLookupError:
                        return
                    except PermissionError:
                        pass  # An existing process denied signal delivery.
                enabled = conn.execute("SELECT monitoring FROM btc_specialist WHERE id=1").fetchone()
                if not enabled or not enabled[0]:
                    publish(conn,"paused")
                else:
                    try:
                        if conn.in_transaction:
                            conn.rollback()
                        task = btc_autonomy.training_request(conn)
                        # Leave pending durable tasks queued while the archive is a placeholder.
                        if not task or archive_locality(archive_source()) or not run_training_request(conn, task):
                            cycle(conn,force=not options.follow)
                    except (sqlite3.Error,OSError,ValueError,ImportError,RuntimeError) as error:
                        conn.rollback()
                        code = getattr(error, "sqlite_errorcode", None)
                        name = getattr(error, "sqlite_errorname", None)
                        diagnostic = {"state": "degraded", "operation": "learner cycle",
                                      "sqlite_code": code, "sqlite_name": name,
                                      "reason": type(error).__name__}
                        print(f"BTC learner failed during cycle: {name or type(error).__name__} ({code})", flush=True)
                        publish(conn, "degraded: " + (name or type(error).__name__), storage=diagnostic)
                        if not options.follow:
                            raise
                if not options.follow:
                    return
                time.sleep(25)


if __name__ == "__main__":
    main()
