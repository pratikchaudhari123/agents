"""Shadow-only UP/SIDEWAYS/DOWN BTC validation across complete candle frames."""
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import time

from btc_learning import DB, bars

FRAMES = (("1m", 1), ("3m", 3), ("5m", 5), ("10m", 10), ("15m", 15),
          ("30m", 30), ("1h", 60), ("4h", 240), ("1d", 1440))
LABELS = ("DOWN", "SIDEWAYS", "UP")
ROUND_TRIP_COST_BPS = 16.0
MIN_TRAIN = 200
MIN_HOLDOUT = 40
REVIEW_INTERVAL_SECONDS = 86400


def aggregate(rows, frame_minutes):
    """Build only complete UTC-aligned candles from verified contiguous 1m rows."""
    if frame_minutes < 1:
        raise ValueError("Frame size must be positive")
    frame_seconds = frame_minutes * 60
    grouped = {}
    for row in rows:
        stamp = int(row[0])
        if stamp % 60:
            continue
        grouped.setdefault(stamp // frame_seconds * frame_seconds, []).append(row)
    result = []
    for start, candles in sorted(grouped.items()):
        indexed = {int(row[0]): row for row in candles}
        expected = range(start, start + frame_seconds, 60)
        if any(stamp not in indexed for stamp in expected):
            continue
        span = [indexed[stamp] for stamp in expected]
        result.append((start, span[0][1], max(row[2] for row in span),
                       min(row[3] for row in span), span[-1][4],
                       sum(row[5] for row in span)))
    return result


def feature_vector(window, frame_seconds):
    if len(window) != 16 or any(b[0] - a[0] != frame_seconds for a, b in zip(window, window[1:])):
        return None
    closes = [row[4] for row in window]
    current = window[-1]
    if any(not math.isfinite(value) or value <= 0 for value in closes):
        return None
    previous = window[:-1]
    avg_volume = sum(row[5] for row in previous) / len(previous)
    high, low = max(row[2] for row in previous), min(row[3] for row in previous)
    atr_percent = 100 * sum(row[2] - row[3] for row in window) / len(window) / current[4]
    return [100 * (closes[-1] / closes[-lag - 1] - 1) for lag in (1, 5, 15)] + [
        100 * (current[2] - current[3]) / current[4],
        min(20.0, current[5] / avg_volume) if avg_volume > 0 else 0.0,
        100 * (current[4] / high - 1),
        100 * (current[4] / low - 1),
        atr_percent,
    ]


def examples(candles, frame_minutes, cost_bps=ROUND_TRIP_COST_BPS):
    """Label next-frame return using only a cost/volatility band known at issue time."""
    seconds = frame_minutes * 60
    output = []
    for index in range(15, len(candles) - 1):
        window = candles[index - 15:index + 1]
        current, future = candles[index], candles[index + 1]
        if future[0] - current[0] != seconds:
            continue
        features = feature_vector(window, seconds)
        if features is None or not all(math.isfinite(value) for value in features):
            continue
        band = max(float(cost_bps), max(0.0, features[7]) * 100 * 0.5)
        observed_bps = 10000 * (future[4] / current[4] - 1)
        label = 2 if observed_bps > band else 0 if observed_bps < -band else 1
        output.append({"issued_at": current[0] + seconds, "outcome_at": future[0],
                       "label_available_at": future[0] + seconds, "features": features,
                       "label": label, "observed_bps": observed_bps, "sideways_band_bps": band})
    return output


def _model(rows):
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    x = np.asarray([row["features"] for row in rows], dtype=float)
    y = np.asarray([row["label"] for row in rows], dtype=int)
    if set(y) != {0, 1, 2}:
        raise ValueError("Training window does not contain all three market states")
    return make_pipeline(StandardScaler(), LogisticRegression(max_iter=500)).fit(x, y)


def _probabilities(model, rows):
    import numpy as np

    raw = model.predict_proba(np.asarray([row["features"] for row in rows], dtype=float))
    classes = model[-1].classes_
    output = np.zeros((len(rows), 3), dtype=float)
    for source_index, label in enumerate(classes):
        output[:, int(label)] = raw[:, source_index]
    return output


def _metrics(model, rows, baseline_prior):
    import numpy as np
    from sklearn.metrics import balanced_accuracy_score, confusion_matrix, log_loss

    probabilities = _probabilities(model, rows)
    truth = np.asarray([row["label"] for row in rows], dtype=int)
    baseline = np.tile(np.asarray(baseline_prior, dtype=float), (len(rows), 1))
    matrix = confusion_matrix(truth, probabilities.argmax(axis=1), labels=[0, 1, 2])
    return {
        "samples": len(rows),
        "class_counts": {label: int((truth == index).sum()) for index, label in enumerate(LABELS)},
        "predicted_class_counts": {label: int((probabilities.argmax(axis=1) == index).sum())
                                   for index, label in enumerate(LABELS)},
        "balanced_accuracy": float(balanced_accuracy_score(truth, probabilities.argmax(axis=1))),
        "multiclass_brier": float(np.mean(np.sum((probabilities - np.eye(3)[truth]) ** 2, axis=1))),
        "baseline_brier": float(np.mean(np.sum((baseline - np.eye(3)[truth]) ** 2, axis=1))),
        "log_loss": float(log_loss(truth, probabilities, labels=[0, 1, 2])),
        "baseline_log_loss": float(log_loss(truth, baseline, labels=[0, 1, 2])),
        "confusion_matrix_rows_actual_down_sideways_up": matrix.tolist(),
        "mean_probability": {label: float(probabilities[:, index].mean())
                             for index, label in enumerate(LABELS)},
    }


def _purged_folds(development):
    folds = []
    for start_fraction, end_fraction in ((0.50, 0.67), (0.67, 0.84), (0.84, 1.0)):
        start_index = max(1, int(len(development) * start_fraction))
        end_index = min(len(development), int(len(development) * end_fraction))
        if end_index <= start_index:
            continue
        validation = development[start_index:end_index]
        boundary = validation[0]["issued_at"]
        training = [row for row in development if row["label_available_at"] < boundary]
        if len(training) >= MIN_TRAIN and len(validation) >= 20 and all(
                row["label_available_at"] < boundary for row in training):
            folds.append((training, validation, boundary))
    return folds


def evaluate_frame(rows, frame):
    data = examples(rows, frame)
    if len(data) < MIN_TRAIN + MIN_HOLDOUT:
        return {"state": "insufficient", "examples": len(data),
                "minimum_required": MIN_TRAIN + MIN_HOLDOUT,
                "reason": "Not enough complete cost-aware three-state outcomes."}
    holdout_start = data[int(len(data) * 0.8)]["issued_at"]
    development = [row for row in data if row["label_available_at"] < holdout_start]
    holdout = [row for row in data if row["issued_at"] >= holdout_start]
    if len(development) < MIN_TRAIN or len(holdout) < MIN_HOLDOUT:
        return {"state": "insufficient", "examples": len(data),
                "reason": "Chronological split is too small after purging."}
    folds = _purged_folds(development)
    fold_reports = []
    for index, (training, validation, boundary) in enumerate(folds, 1):
        if len({row["label"] for row in training}) != 3:
            continue
        prior = [sum(row["label"] == label for row in training) / len(training) for label in range(3)]
        model = _model(training)
        fold_reports.append({"fold": index, "training_samples": len(training),
            "validation_samples": len(validation), "validation_start": boundary,
            "training_outcomes_end_before_validation": True,
            "metrics": _metrics(model, validation, prior)})
    if len(fold_reports) < 2 or len({row["label"] for row in development}) != 3:
        return {"state": "insufficient", "examples": len(data), "folds": fold_reports,
                "reason": "Insufficient three-class support for purged walk-forward validation."}
    prior = [sum(row["label"] == label for row in development) / len(development) for label in range(3)]
    final_model = _model(development)
    holdout_metrics = _metrics(final_model, holdout, prior)
    live_model = _model(data)
    current_features = feature_vector(rows[-16:], frame * 60) if len(rows) >= 16 else None
    current_forecast = None
    if current_features is not None:
        current_probabilities = _probabilities(live_model, [{"features": current_features}])[0]
        current_forecast = {
            "available_after_utc": rows[-1][0] + frame * 60,
            "probabilities": {label: float(current_probabilities[index])
                              for index, label in enumerate(LABELS)},
            "model_scope": "shadow-only; not a trading signal",
        }
    return {
        "state": "shadow evaluation only",
        "frame": frame,
        "class_order": list(LABELS),
        "examples": len(data),
        "training_examples": len(development),
        "holdout_start": holdout_start,
        "holdout_metrics": holdout_metrics,
        "walk_forward_folds": fold_reports,
        "current_forecast": current_forecast,
        "candidate_model": "scikit-learn multinomial logistic regression",
        "sideways_definition": "Absolute next-candle return does not exceed max(16 bps round-trip cost, half the current 16-candle ATR in bps).",
        "promotion": "disabled; no probabilities are deployed as trade signals",
    }


def review(rows, as_of=None):
    as_of = int(time.time()) if as_of is None else int(as_of)
    rows = [row for row in rows if int(row[0]) + 60 <= as_of]
    reports = {}
    for name, minutes in FRAMES:
        candles = aggregate(rows, minutes)
        reports[name] = {"complete_candles": len(candles), **evaluate_frame(candles, minutes)}
    return {"state": "shadow evaluation", "symbol": "BTCUSD", "as_of_utc": as_of,
            "source": "verified one-minute BTCUSD archive and recovered bars",
            "frames": reports,
            "limitation": "Classification calibration is not expected net profitability. Holdout metrics use development-only fits; only after scoring, the separate current shadow forecast is refit on all outcomes observable as of this report. No holdout-based model or threshold selection occurs. Costs are fixed assumptions, not confirmed account fees."}


def initialize(conn):
    from btc_learning import journal
    journal(conn)


def persist(conn, learning_run, rows, now=None):
    now = time.time() if now is None else float(now)
    initialize(conn)
    previous = conn.execute("""SELECT created_at_utc,report FROM btc_direction_reviews
        ORDER BY review_id DESC LIMIT 1""").fetchone()
    if previous and 0 <= now - previous[0] < REVIEW_INTERVAL_SECONDS:
        return json.loads(previous[1])
    complete_rows = [row for row in rows if int(row[0]) + 60 <= int(now)]
    digest = hashlib.sha256(json.dumps(complete_rows, separators=(",", ":"),
                             allow_nan=False).encode()).hexdigest()
    report = review(complete_rows, as_of=int(now))
    report["learning_run"] = learning_run
    report["dataset_sha256"] = digest
    latest_candle = max((int(row[0]) for row in complete_rows), default=None)
    conn.execute("""INSERT INTO btc_direction_reviews
        (learning_run,created_at_utc,as_of_utc,latest_candle_utc,dataset_sha256,report)
        VALUES (?,?,?,?,?,?)""",
        (learning_run, now, int(now), latest_candle, digest,
         json.dumps(report, separators=(",", ":"), allow_nan=False)))
    return report


def main():
    path = Path(DB).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
        report = review(bars(conn))
    print(json.dumps(report, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main()
