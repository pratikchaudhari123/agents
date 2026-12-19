"""Isolated, chronological BTC multi-timeframe feature experiment."""
from contextlib import closing
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from statistics import pstdev
import time
import uuid

import btc_learning


ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / ".jarvis/specialists.db"
HORIZONS = (1, 5)
LOOKBACK = 61
FEATURE_VERSION = "btc-mtf-context-v1"


def multi_timeframe_features(history):
    if len(history) < LOOKBACK:
        raise ValueError("Multi-timeframe features require 61 completed one-minute candles")
    history = history[-LOOKBACK:]
    if any(right[0] - left[0] != 60 for left, right in zip(history, history[1:])):
        raise ValueError("Multi-timeframe history must be consecutive completed candles")
    values = list(btc_learning.features(history[-16:]))
    close = [row[4] for row in history]
    extras = []
    returns = {}
    for minutes in (5, 15, 60):
        segment = close[-minutes-1:]
        change = [right / left - 1 for left, right in zip(segment, segment[1:])]
        returns[minutes] = close[-1] / close[-minutes-1] - 1
        extras.extend((100 * returns[minutes], 10000 * pstdev(change),
                       100 * (max(row[2] for row in history[-minutes:]) /
                              min(row[3] for row in history[-minutes:]) - 1)))
    signs = [1 if value > 0 else -1 if value < 0 else 0 for value in returns.values()]
    extras.append(sum(signs) / len(signs))
    recent_volume = sum(row[5] for row in history[-5:])
    prior_buckets = [sum(row[5] for row in history[-60 + offset:-55 + offset])
                     for offset in range(0, 55, 5)]
    average_prior_volume = sum(prior_buckets) / len(prior_buckets)
    extras.append(math.log((recent_volume + 1e-9) / (average_prior_volume + 1e-9)))
    result = values + extras
    if not all(math.isfinite(float(value)) for value in result):
        raise ValueError("Multi-timeframe features contain a non-finite value")
    return result


def _candidate_samples(rows, horizon):
    for index in range(LOOKBACK - 1, len(rows) - horizon):
        window = rows[index - LOOKBACK + 1:index + horizon + 1]
        if any(right[0] - left[0] != 60 for left, right in zip(window, window[1:])):
            continue
        decision = window[LOOKBACK - 1]
        end = window[-1]
        features = multi_timeframe_features(window[:LOOKBACK])
        bracket_window = window[LOOKBACK - 16:]
        yield (decision[0], end[0], features, int(end[4] > decision[4]), bracket_window)


def _select_model(rows, libraries):
    folds = btc_learning.walk_forward_folds(rows)
    scores = {}
    for fold in folds:
        for name, model in btc_learning.fit_models(
                libraries, [row[2] for row in fold["training"]],
                [row[3] for row in fold["training"]]):
            probability = btc_learning.predict(model, [row[2] for row in fold["scored_validation"]])
            actual = [row[3] for row in fold["scored_validation"]]
            scores.setdefault(name, []).append(btc_learning.metrics(probability, actual)["brier"])
    if not scores:
        raise ValueError("No models completed walk-forward validation")
    selected = min(scores, key=lambda name: sum(scores[name]) / len(scores[name]))
    model = dict(btc_learning.fit_models(libraries, [row[2] for row in rows],
                                         [row[3] for row in rows])).get(selected)
    if model is None:
        raise ValueError("Selected candidate could not be fit on the development segment")
    return selected, model, {name: sum(values) / len(values) for name, values in scores.items()}


def _paper(probabilities, rows):
    from btc_strategy_trials import funding_overlap

    trades = []
    next_entry = 0
    for probability, row in zip(probabilities, rows):
        if row[0] < next_entry or .45 < probability < .55:
            continue
        side = 1 if probability >= .55 else -1
        net, exit_reason, entry_at, exit_at = btc_learning.execution_details(row[4], side)
        if funding_overlap(entry_at, exit_at):
            continue
        trades.append({"net_bps": net, "side": "LONG" if side > 0 else "SHORT",
                       "exit": exit_reason, "candle": row[0]})
        next_entry = row[1]
    return btc_learning.paper_performance(trades)


def _evaluate(rows, development, holdout):
    libraries, available = btc_learning.libraries()
    selected, model, validation = _select_model(development, libraries)
    probabilities = btc_learning.predict(model, [row[2] for row in holdout])
    actual = [row[3] for row in holdout]
    metrics = btc_learning.metrics(probabilities, actual)
    performance = _paper(probabilities, holdout)
    return {"model": selected, "validation_brier": validation, "accuracy": metrics["accuracy"],
            "brier": metrics["brier"], "paper_performance": performance,
            "libraries": available, "model_sha256": hashlib.sha256(
                json.dumps(model, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}, model


def _store_model(model, version):
    directory = ROOT / ".jarvis/candidate-models"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{version}.json.gz"
    content = gzip.compress(json.dumps(model, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode(), mtime=0)
    digest = hashlib.sha256(content).hexdigest()
    if path.exists():
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("Candidate model artifact version collision")
    else:
        with path.open("xb") as artifact:
            artifact.write(content)
    return {"path": str(path.relative_to(ROOT)), "sha256": digest,
            "compressed_bytes": len(content)}


def _dashboard_summary(report):
    horizons = report.get("horizon_results", {})
    primary = horizons.get("1") or next(iter(horizons.values()), {})
    if primary.get("state") != "completed":
        report.update(holdout_n=primary.get("holdout_n"),
                      promotion={"promoted": False, "reason": primary.get("reason", report["state"])})
        return report
    baseline, candidate = primary["baseline"], primary["candidate"]
    result_lines = []
    for horizon, item in sorted(horizons.items(), key=lambda pair: int(pair[0])):
        if item.get("state") != "completed":
            result_lines.append(f"{horizon}m: withheld ({item.get('reason', 'insufficient evidence')})")
            continue
        before = item["baseline"]
        after = item["candidate"]
        before_pnl = before["paper_performance"]["overall"]["net_bps"]
        after_pnl = after["paper_performance"]["overall"]["net_bps"]
        result_lines.append(
            f"{horizon}m n={item['holdout_n']}: accuracy {before['accuracy']:.2%}->{after['accuracy']:.2%}; "
            f"Brier {before['brier']:.5f}->{after['brier']:.5f}; "
            f"modeled net {before_pnl:.2f}->{after_pnl:.2f} bps; "
            f"candidate version {item['model_version']} not promoted")
    report.update(holdout_n=primary["holdout_n"],
        candidate={"model_name": candidate["model"], "model_brier": candidate["brier"],
            "accuracy": candidate["accuracy"], "paper_performance": candidate["paper_performance"],
            "model_version": primary["model_version"]},
        incumbent={"model_name": baseline["model"], "model_brier": baseline["brier"],
            "accuracy": baseline["accuracy"], "paper_performance": baseline["paper_performance"]},
        promotion={"promoted": False, "reason": " | ".join(result_lines)})
    return report


def run(database=DATABASE):
    database = Path(database).resolve()
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5)) as conn:
        rows = btc_learning.bars(conn)
        latest = conn.execute("SELECT id,cutoff FROM btc_learning_runs ORDER BY at DESC LIMIT 1").fetchone()
    if len(rows) < 2500:
        raise ValueError("Insufficient verified BTCUSD history for bounded comparison")
    cutoff = int(latest[1]) if latest and latest[1] else rows[len(rows) * 7 // 10][0]
    digest = hashlib.sha256()
    for row in rows:
        digest.update(json.dumps(row, separators=(",", ":")).encode())
        digest.update(b"\n")
    dataset_sha = digest.hexdigest()
    report = {"experiment": FEATURE_VERSION, "state": "withheld", "horizon_results": {},
              "dataset_sha256": dataset_sha, "bars": len(rows), "cutoff_utc": cutoff,
              "source": "verified Delta BTCUSD 1m candles; 5m/15m/60m context aggregated causally from completed prior 1m bars",
              "api_requests": 0, "model_promotion": False}
    all_samples = {horizon: list(btc_learning.samples(rows, horizon)) for horizon in HORIZONS}
    for horizon in HORIZONS:
        baseline_by_time = {row[0]: row for row in all_samples[horizon]}
        candidate_by_time = {row[0]: row for row in _candidate_samples(rows, horizon)}
        shared = sorted(set(baseline_by_time) & set(candidate_by_time))
        baseline = [baseline_by_time[stamp] for stamp in shared]
        candidate = [candidate_by_time[stamp] for stamp in shared]
        base_development = [row for row in baseline if row[1] < cutoff]
        candidate_development = [row for row in candidate if row[1] < cutoff]
        base_test = btc_learning.non_overlapping([row for row in baseline if row[0] >= cutoff])
        candidate_test = btc_learning.non_overlapping([row for row in candidate if row[0] >= cutoff])
        if ([row[0] for row in base_test] != [row[0] for row in candidate_test] or
                len(base_development) != len(candidate_development)):
            raise AssertionError("Baseline and candidate must use the same chronological samples")
        minimum = max(20, math.ceil(200 / horizon))
        if len(base_development) < 500 or len(base_test) < minimum:
            report["horizon_results"][str(horizon)] = {"state": "withheld",
                "development_n": len(base_development), "holdout_n": len(base_test),
                "reason": "Insufficient chronological holdout for paired evaluation."}
            continue
        base_result, _ = _evaluate(rows, base_development, base_test)
        candidate_result, model = _evaluate(rows, candidate_development, candidate_test)
        version = hashlib.sha256((FEATURE_VERSION + str(horizon) +
            candidate_result["model_sha256"]).encode()).hexdigest()[:20]
        result = {"state": "completed", "horizon_minutes": horizon,
            "development_n": len(base_development), "holdout_n": len(base_test),
            "baseline": base_result, "candidate": candidate_result,
            "delta_accuracy": candidate_result["accuracy"] - base_result["accuracy"],
            "brier_improvement": base_result["brier"] - candidate_result["brier"],
            "model_version": version, "candidate_model_artifact": _store_model(model, version),
            "promotion": {"promoted": False,
                "reason": "Offline multitimeframe candidate requires production-code review and independent replication before paper-champion integration."}}
        report["horizon_results"][str(horizon)] = result
    report["state"] = "completed" if any(value.get("state") == "completed"
        for value in report["horizon_results"].values()) else "withheld"
    report["created_at_utc"] = datetime.fromtimestamp(time.time(), timezone.utc).isoformat()
    report["cutoff_utc"] = datetime.fromtimestamp(cutoff, timezone.utc).isoformat()
    report = _dashboard_summary(report)
    _persist(database, report, dataset_sha, cutoff)
    return report


def _persist(database, report, dataset_sha, cutoff):
    created = time.time()
    ident = str(uuid.uuid5(uuid.NAMESPACE_URL, FEATURE_VERSION + dataset_sha + str(cutoff)))
    evidence = ["BTC_TRADING_DATA:data/btc_market.db:candles:BTCUSD/1m",
                "btc_learning_runs:latest_chronological_cutoff"]
    params = {"feature_version": FEATURE_VERSION, "dataset_sha256": dataset_sha,
              "cutoff_utc": report["cutoff_utc"], "api_requests": 0}
    key = "offline-multitimeframe:" + dataset_sha + ":" + str(cutoff)
    payload = json.dumps(report, separators=(",", ":"), allow_nan=False)
    with closing(sqlite3.connect(database, timeout=15)) as conn:
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""INSERT INTO btc_improvement_queue
            (id,created_at_utc,updated_at_utc,state,kind,title,hypothesis,experiment,
             evidence_json,params_json,result_json,error,dedupe_key)
            VALUES (?,?,?,'completed','offline_research',?,?,?,?,?,?,NULL,?)
            ON CONFLICT(dedupe_key) DO UPDATE SET updated_at_utc=excluded.updated_at_utc,
                result_json=excluded.result_json,error=NULL""",
            (ident, created, created, "Multi-timeframe BTC context candidate",
             "Evaluate causal 5m/15m/60m features against the current one-minute feature baseline on identical chronological holdouts.",
             FEATURE_VERSION, json.dumps(evidence), json.dumps(params), payload, key))
        conn.commit()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
