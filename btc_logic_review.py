"""Exploratory review of whether BTC market movement covers paper costs."""
from contextlib import closing
import json
import math
import sqlite3
import time

from btc_learning import COST_BPS, DB, HORIZONS, bars, execution, samples
from btc_quant import atomic_json, ASSETS

RULES = ("trend", "reversal", "trend with range filter", "reversal with range filter")


def replay(examples, rule):
    correct, trades, gross = 0, 0, 0.0
    active_until = 0
    for start, end, features, up, window in examples:
        if start < active_until:
            continue
        move = features[2]
        if not move or ("range filter" in rule and 200 * features[7] < COST_BPS):
            continue
        side = 1 if (move > 0) == rule.startswith("trend") else -1
        net, _ = execution(window, side)
        gross += net + COST_BPS
        correct += int((side > 0) == bool(up))
        trades += 1
        active_until = end
    return {"trades": trades, "accuracy": correct / trades if trades else None,
            "mean_gross_bps": gross / trades if trades else None,
            "mean_net_bps": (gross / trades - COST_BPS) if trades else None}


def evaluate(rows):
    result = {}
    for horizon in HORIZONS:
        examples = list(samples(rows, horizon))
        boundaries = [examples[len(examples)*i//4][0] for i in (1, 2, 3)]
        folds = []
        for i, start in enumerate(boundaries):
            stop = boundaries[i+1] if i+1 < len(boundaries) else math.inf
            fold = [row for row in examples if start <= row[0] and row[1] < stop]
            folds.append({rule: replay(fold, rule) for rule in RULES})
        result[horizon] = {rule: [fold[rule] for fold in folds] for rule in RULES}
    return result


def run():
    with closing(sqlite3.connect(DB, timeout=10)) as conn:
        rows = bars(conn)
        history = json.loads((ASSETS/"btc-learning-summary.json").read_text())
        previous = {}
        for h, report in history.get("horizons", {}).items():
            previous[h] = {
                name: {"paper_trades": stats["bracket_trades"],
                       "net_bps": stats["bracket_net_bps"],
                       "gross_bps": round(stats["bracket_net_bps"] + COST_BPS*stats["bracket_trades"], 2)}
                for name, stats in report.get("models", {}).items()
            }
        outcomes = conn.execute("""SELECT horizon,count(actual),sum((probability>=.5)=actual),
            count(realized_bps),sum(realized_bps) FROM btc_learning_predictions GROUP BY horizon""").fetchall()
    result = {"at": time.time(), "bars": len(rows), "assumed_cost_bps": COST_BPS,
              "previous": previous, "replay": evaluate(rows), "live": outcomes,
              "limitation": "Exploratory replay on previously inspected dates. Funding and fills are unverified.",
              "qualified": False}
    atomic_json(ASSETS/"btc-logic-review.json", result)


if __name__ == "__main__":
    run()
