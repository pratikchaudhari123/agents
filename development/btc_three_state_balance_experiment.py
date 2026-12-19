"""Chronological shadow test for cost-aware BTC three-state class balancing."""
from contextlib import closing
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import time
import uuid

import btc_learning
from btc_direction_review import (
    FRAMES, MIN_HOLDOUT, MIN_TRAIN, _metrics, _purged_folds, aggregate, examples,
)

ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / ".jarvis/specialists.db"
EXPERIMENT = "btc-three-state-class-weight-v1"


def _fit(rows, class_weight):
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    x = np.asarray([row["features"] for row in rows], dtype=float)
    y = np.asarray([row["label"] for row in rows], dtype=int)
    return make_pipeline(StandardScaler(), LogisticRegression(
        max_iter=500, class_weight=class_weight)).fit(x, y)


def _class_prior(rows):
    return [sum(row["label"] == label for row in rows) / len(rows) for label in range(3)]


def _summary(metrics):
    matrix = metrics["confusion_matrix_rows_actual_down_sideways_up"]
    labels = ("DOWN", "SIDEWAYS", "UP")
    recalls = {}
    for index, label in enumerate(labels):
        support = sum(matrix[index])
        recalls[label] = matrix[index][index] / support if support else None
    predicted = metrics["predicted_class_counts"]
    actual_directional = sum(metrics["class_counts"][label] for label in ("DOWN", "UP"))
    return {
        "accuracy": sum(matrix[index][index] for index in range(3)) / metrics["samples"],
        "balanced_accuracy": metrics["balanced_accuracy"],
        "brier": metrics["multiclass_brier"],
        "log_loss": metrics["log_loss"],
        "class_counts": metrics["class_counts"],
        "predicted_class_counts": predicted,
        "class_recalls": recalls,
        "directional_prediction_fraction": (predicted["DOWN"] + predicted["UP"]) / metrics["samples"],
        "actual_directional_fraction": actual_directional / metrics["samples"],
    }


def split_examples(data):
    if len(data) < MIN_TRAIN + MIN_HOLDOUT:
        return None
    holdout_start = data[int(len(data) * .8)]["issued_at"]
    development = [row for row in data if row["label_available_at"] < holdout_start]
    holdout = [row for row in data if row["issued_at"] >= holdout_start]
    if len(development) < MIN_TRAIN or len(holdout) < MIN_HOLDOUT:
        return None
    if any(row["label_available_at"] >= holdout_start for row in development):
        raise AssertionError("A training label crosses into the untouched holdout")
    return development, holdout, holdout_start


def evaluate_frame(candles, frame_name, minutes):
    data = examples(candles, minutes)
    split = split_examples(data)
    if split is None:
        return {"state": "insufficient", "examples": len(data),
                "reason": "Insufficient purged chronological support for class-balance comparison."}
    development, holdout, holdout_start = split
    folds = []
    for training, validation, boundary in _purged_folds(development):
        if len({row["label"] for row in training}) != 3:
            continue
        prior = _class_prior(training)
        baseline = _summary(_metrics(_fit(training, None), validation, prior))
        balanced = _summary(_metrics(_fit(training, "balanced"), validation, prior))
        folds.append({"validation_start": boundary, "training_n": len(training),
            "validation_n": len(validation), "baseline": baseline, "candidate": balanced,
            "training_labels_end_before_validation": max(
                row["label_available_at"] for row in training) < boundary})
    if len(folds) < 2:
        return {"state": "insufficient", "examples": len(data), "folds": folds,
                "reason": "At least two purged walk-forward folds are required."}
    prior = _class_prior(development)
    baseline = _summary(_metrics(_fit(development, None), holdout, prior))
    candidate = _summary(_metrics(_fit(development, "balanced"), holdout, prior))
    model_version = hashlib.sha256(
        f"{EXPERIMENT}:{frame_name}:{holdout_start}".encode()).hexdigest()[:20]
    return {
        "state": "completed", "horizon_minutes": minutes,
        "development_n": len(development), "holdout_n": len(holdout),
        "holdout_start": holdout_start, "model_version": model_version,
        "baseline": baseline, "candidate": candidate, "walk_forward_folds": folds,
        "promotion": {"promoted": False,
            "reason": "Class-weighting is a shadow diagnostic only; probability calibration and cost-net profitability gates are not satisfied."},
    }


def _dataset_digest(rows):
    digest = hashlib.sha256()
    for row in rows:
        digest.update(json.dumps(row, separators=(",", ":"), allow_nan=False).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def _persist(database, report):
    created = time.time()
    digest = report["dataset_sha256"]
    cutoff = report["as_of_utc"]
    ident = str(uuid.uuid5(uuid.NAMESPACE_URL, EXPERIMENT + digest + str(cutoff)))
    dedupe_key = f"{EXPERIMENT}:{digest}:{cutoff}"
    evidence = ["BTC_TRADING_DATA:data/btc_market.db:candles:BTCUSD/1m",
                "btc_direction_reviews:latest_cost_aware_three_state_review"]
    params = {"experiment": EXPERIMENT, "dataset_sha256": digest,
              "as_of_utc": cutoff, "api_requests": 0, "promotion_enabled": False}
    payload = json.dumps(report, separators=(",", ":"), allow_nan=False)
    with closing(sqlite3.connect(database, timeout=15)) as conn, conn:
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""INSERT INTO btc_improvement_queue
            (id,created_at_utc,updated_at_utc,state,kind,title,hypothesis,experiment,
             evidence_json,params_json,result_json,error,dedupe_key)
            VALUES (?,?,?,'completed','offline_research',?,?,?,?,?,?,NULL,?)
            ON CONFLICT(dedupe_key) DO UPDATE SET updated_at_utc=excluded.updated_at_utc,
                result_json=excluded.result_json,error=NULL""",
            (ident, created, created, "Three-state BTC class-weighting audit",
             "Test whether balanced class weights recover rare UP/DOWN cases without unacceptable calibration loss under the unchanged cost-aware labels.",
             EXPERIMENT, json.dumps(evidence), json.dumps(params), payload, dedupe_key))


def run(database=DATABASE, rows=None, as_of=None):
    if rows is None:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            rows = btc_learning.bars(conn)
    as_of = int(time.time()) if as_of is None else int(as_of)
    rows = [row for row in rows if int(row[0]) + 60 <= as_of]
    digest = _dataset_digest(rows)
    results = {}
    for name, minutes in FRAMES:
        candles = aggregate(rows, minutes)
        results[str(minutes)] = {"frame": name, "complete_candles": len(candles),
            **evaluate_frame(candles, name, minutes)}
    report = {
        "state": "completed" if any(r.get("state") == "completed" for r in results.values()) else "withheld",
        "experiment": EXPERIMENT, "source": "verified BTCUSD one-minute historical merge",
        "dataset_sha256": digest, "as_of_utc": as_of,
        "label_definition": "Unchanged: DOWN/UP beyond max(16 bps, half 16-candle ATR); otherwise SIDEWAYS.",
        "comparison": "Unweighted multinomial logistic regression versus class_weight=balanced, identical chronological purged folds and untouched 20% holdout.",
        "horizon_results": results,
        "limitations": ["Shadow-only diagnostic; no trading signal or promotion.",
            "Balanced weighting intentionally changes probability priors; Brier/log-loss and directional alert coverage must be considered with balanced accuracy.",
            "No paper P&L is calculated because this experiment compares labels, not an entry/exit strategy."],
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    _persist(database, report)
    return report


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, allow_nan=False))
