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
import time

from btc_minute import point, sigmoid
from btc_strategy_trials import (funding_overlap, morning_report,
                                 results as strategy_results, step as strategy_step)
import btc_ai_research as lead
import btc_paper_ledger as paper_ledger
from btc_feedback import autonomous_reports, autonomous_step, review as review_feedback
from btc_quant import atomic_json
from btc_strategy_review import SOURCE

ROOT = Path(__file__).resolve().parent
DB = ROOT / ".jarvis/specialists.db"
OUTPUT = ROOT / "static/btc-learning-summary.json"
HORIZONS = (1, 5, 15, 30, 60)
COST_BPS = 16
VERSION = "direction-v2-validation-selection"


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
            not outcome_table or not events_table or not direction_table or version != 4)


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


def bars(conn, include_history=True):
    live = conn.execute("SELECT * FROM btc_minute_bars ORDER BY t").fetchall()
    archived = []
    if include_history:
        with closing(sqlite3.connect(SOURCE.as_uri()+"?mode=ro", uri=True, timeout=5)) as source:
            archived = source.execute("""SELECT time,open,high,low,close,volume FROM candles
                WHERE symbol='BTCUSD' AND resolution='1m' ORDER BY time""").fetchall()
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
            "coef":model.coef_[0].tolist(),"intercept":float(model.intercept_[0])}
    if "lightgbm" in modules:
        import numpy as np
        lgb = modules["lightgbm"]
        model = lgb.train({"objective":"binary","num_leaves":7,"min_data_in_leaf":120,
            "learning_rate":.05,"num_threads":2,"verbosity":-1}, lgb.Dataset(np.asarray(xs),label=ys), num_boost_round=60)
        yield "LightGBM", {"kind":"lightgbm","model":model.model_to_string()}
    if "xgboost" in modules:
        xgb = modules["xgboost"]
        model = xgb.train({"objective":"binary:logistic","max_depth":3,"eta":.05,"nthread":2,
            "tree_method":"hist"},xgb.DMatrix(xs,label=ys),num_boost_round=60)
        yield "XGBoost", {"kind":"xgboost","model":bytes(model.save_raw(raw_format="json")).decode()}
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
    active = metrics([prediction(incumbent,v[:5]) for v in x],y) if incumbent and horizon==5 else None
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
        overlap = conn.execute("""SELECT 1 FROM btc_learning_predictions WHERE run=? AND horizon=?
            AND realized_bps IS NOT NULL AND candle>? AND candle<?""", (run,horizon,t-horizon*60,t)).fetchone()
        direction = 1 if action == "LONG" else -1 if action == "SHORT" else None
        net, net_status = None, "no_trade_decision" if direction is None else "overlapping_paper_forecast"
        if direction is not None and not overlap:
            net, _, entry_at, exit_at = execution_details(window,direction)
            if funding_overlap(entry_at,exit_at):
                net, net_status = None, "funding_boundary_without_verified_rate"
            else:
                net_status = "modeled_costs_only_funding_not_crossed"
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


def forward(conn, live, run, models, now):
    if not live or not 0 <= now-(live[-1][0]+60) < 60:
        return
    x = features(live[-16:])
    if x is None:
        return
    if conflicting_times(conn,live[-16][0],live[-1][0]):
        return
    for horizon, candidate in models.items():
        t = live[-1][0]
        if conn.execute("SELECT 1 FROM btc_learning_predictions WHERE run=? AND candle=? AND horizon=?",
                        (run,t,horizon)).fetchone():
            continue
        p = float(predict(candidate["model"],[x])[0])
        action = "NO TRADE" if .45 < p < .55 else "LONG" if p >= .55 else "SHORT"
        model_version = hashlib.sha256(json.dumps(candidate["model"],sort_keys=True,
                                                     separators=(",",":"),allow_nan=False).encode()).hexdigest()[:16]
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
                     "action":action,"strategy_version":VERSION,"model_version":model_version,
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


def forward_audit(conn, run):
    """Compare candidate and frozen baseline on the same non-overlapping outcomes."""
    groups = {}
    last_target = {}
    for h,t,p,benchmark,actual in conn.execute("""SELECT horizon,candle,probability,benchmark,actual
        FROM btc_learning_predictions WHERE run=? AND actual IS NOT NULL ORDER BY horizon,candle""", (run,)):
        if t < last_target.get(h, 0):
            continue
        groups.setdefault(h, []).append((p,benchmark,actual))
        last_target[h] = t + 60*h
    return [{"horizon":h,"scored":len(rows),"up":sum(y for _,_,y in rows),
             "accuracy_interval":accuracy_interval(sum((p>=.5)==bool(y) for p,_,y in rows),len(rows)),
             "model":metrics([p for p,_,_ in rows],[y for _,_,y in rows]),
             "baseline":metrics([b for _,b,_ in rows],[y for _,_,y in rows])}
            for h,rows in groups.items()]


def publish(conn, state=None):
    latest = conn.execute("SELECT id,report,state,at FROM btc_learning_runs ORDER BY at DESC LIMIT 1").fetchone()
    report = json.loads(latest[1]) if latest else {}
    if latest:
        report["run"], report["started_at"] = latest[0], latest[3]
    report.update({"state":state or (latest[2] if latest else "waiting"),"updated_at":time.time(),
                   "qualified":False})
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
    ready = conn.execute("""SELECT id,latest,models FROM btc_learning_runs
                            WHERE state='shadow testing' ORDER BY at DESC LIMIT 1""").fetchone()
    attempt = conn.execute("SELECT at,latest,state FROM btc_learning_runs ORDER BY at DESC LIMIT 1").fetchone()
    now = int(time.time())
    new = sum(t>ready[1] for t,*_ in live) if ready else 0
    retry_due = not attempt or attempt[2] in ("shadow testing","interrupted") or now-attempt[0]>=3600
    if (force or retry_due) and (not ready or new>=1440):
        rows = bars(conn)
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
            incumbent = json.loads(stored[0]) if stored else None
            for horizon in HORIZONS:
                try:
                    result, model = compare(rows,horizon,cutoff,modules,
                        incumbent if incumbent and cutoff>parse_time(incumbent["last_training_label"]) else None)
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
            conn.execute("UPDATE btc_learning_runs SET state='shadow testing',report=?,models=? WHERE id=?",
                         (json.dumps(report),json.dumps(models),identity))
            ready = (identity,rows[-1][0],json.dumps(models))
        conn.commit()
    ledger_changes = 0
    if ready:
        forward(conn,live,ready[0],json.loads(ready[2]),time.time())
        review_feedback(conn, ready[0])
        autonomous_step(conn, ready[0])
        strategy_step(conn, ready[0], live)
        direction_table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_direction_reviews'").fetchone()
        latest_direction = (conn.execute("""SELECT created_at_utc FROM btc_direction_reviews
            ORDER BY review_id DESC LIMIT 1""").fetchone() if direction_table else None)
        if not latest_direction or time.time() - latest_direction[0] >= 86400:
            import btc_direction_review
            conn.commit()
            btc_direction_review.persist(conn, ready[0], bars(conn))
        ledger_changes = paper_ledger.consolidate(conn)
        lead.execute_next(conn)
        lead.forward_followup(conn)
        lead.abstention_step(conn,ready[0])
    conn.commit()
    publish(conn)
    if ledger_changes or (ready and not paper_ledger.OUTPUT.exists()):
        paper_ledger.publish(conn)


def parse_time(value):
    from datetime import datetime
    return datetime.fromisoformat(value).timestamp()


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
            conn.execute("UPDATE btc_learning_runs SET state='interrupted' WHERE state='training'")
            conn.commit()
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
                        cycle(conn,force=not options.follow)
                    except (sqlite3.Error,OSError,ValueError,ImportError,RuntimeError) as error:
                        conn.rollback()
                        publish(conn,"degraded: "+type(error).__name__)
                        if not options.follow:
                            raise
                if not options.follow:
                    return
                time.sleep(25)


if __name__ == "__main__":
    main()
