"""Score saved BTC probabilities and delayed paper fills on fixed chronological holdouts."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from statistics import mean, median
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from btc_strategy_trials import funding_overlap

VERSION = "btc-forward-calibration-cost-v1"
CUTOFF = int(datetime(2026, 11, 28, 22, 37, tzinfo=timezone.utc).timestamp())


def nonoverlap(rows, horizon):
    end = 0
    for row in rows:
        if row[0] >= end:
            yield row
            end = row[0] + horizon * 60


def summarize(rows, probability, horizon, bars, conflicts):
    labels = [row[2] for row in rows]
    predictions = [probability(row[1]) for row in rows]
    net, stress = [], []
    if horizon >= 2:
        for row, p in zip(rows, predictions):
            if .45 < p < .55:
                continue
            entry, exit_candle = row[0] + 120, row[0] + horizon * 60
            if funding_overlap(entry, exit_candle + 60):
                continue
            window = range(row[0], exit_candle + 60, 60)
            if any(t not in bars or t in conflicts for t in window):
                continue
            gross = (1 if p >= .55 else -1) * (bars[exit_candle][1] / bars[entry][0] - 1) * 10000
            net.append(gross - 16)
            stress.append(gross - 24)
    return {"accuracy": mean((p >= .5) == y for p, y in zip(predictions, labels)),
            "brier": mean((p-y)**2 for p,y in zip(predictions, labels)),
            "mean_probability": mean(predictions), "actual_up": mean(labels),
            "paper_performance": {"overall": {"trades": len(net),
                "net_bps": sum(net) if net else None,
                "stress_24bps_net_bps": sum(stress) if stress else None}}}


def evaluate(rows, horizon, bars, conflicts):
    selected = list(nonoverlap(rows, horizon))
    if not selected:
        return {"reason": "No eligible outcomes", "holdout_n": 0}
    split = selected[int(len(selected)*.65)][0]
    train = [row for row in selected if row[0]+horizon*60 < split]
    test = [row for row in selected if row[0] >= split]
    if len(train) < 10 or len(test) < 5:
        return {"reason": "Insufficient chronological non-overlapping observations", "holdout_n": len(test)}
    shrink = lambda p: .5 + .5*(p-.5)
    shift = mean(y - shrink(p) for _, p, y, _ in train)
    calibrate = lambda p: max(0., min(1., shrink(p) + shift))
    incumbent = summarize(test, lambda p: p, horizon, bars, conflicts)
    candidate = summarize(test, calibrate, horizon, bars, conflicts)
    fixed_shrink = summarize(test, shrink, horizon, bars, conflicts)
    reference_range = median(row[3] for row in train)
    regimes = defaultdict(list)
    for row in test:
        regimes["wide" if row[3] > reference_range else "narrow"].append(row)
    errors = {key: {"n": len(group),
                    "wrong_up": sum(p >= .5 and not y for _,p,y,_ in group),
                    "wrong_down": sum(p < .5 and y for _,p,y,_ in group)}
              for key, group in regimes.items()}
    return {"train_n": len(train), "holdout_n": len(test), "holdout_start": test[0][0],
            "holdout_end": test[-1][0], "baseline": incumbent, "candidate": candidate,
            "fixed_shrink": fixed_shrink, "shift": shift,
            "training_median_range_feature": reference_range, "holdout_errors_by_range": errors,
            "brier_improvement": incumbent["brier"] - candidate["brier"],
            "reason": "Exploratory chronological comparison; prospective replication required"}


def run(database):
    with closing(sqlite3.connect(database.as_uri()+"?mode=ro",uri=True)) as conn:
        conn.execute("BEGIN")
        bars = {t: (o, c) for t,o,c in conn.execute("SELECT t,o,c FROM btc_minute_bars WHERE t<=?", (CUTOFF,))}
        conflicts = {t for t, in conn.execute("SELECT t FROM btc_minute_conflicts WHERE t<=?", (CUTOFF,))}
        minute = conn.execute("""SELECT t,probability,observed>baseline,features FROM btc_minute_paper
            WHERE model='362960690165b6f1' AND state='scored' AND target=t+300 AND target<=?
            ORDER BY t""", (CUTOFF,)).fetchall()
        learner = conn.execute("""SELECT candle,horizon,probability,actual,features_json
            FROM btc_learning_predictions WHERE run='6487420a8b327ef3' AND actual IN (0,1)
            AND issued_at>=candle+60 AND issued_at<candle+120 AND candle+horizon*60<=?
            ORDER BY candle""", (CUTOFF,)).fetchall()
        ledger = [json.loads(raw) for raw, in conn.execute(
            "SELECT evidence FROM btc_paper_ledger WHERE signal<=? ORDER BY signal,id", (CUTOFF,))]
    rows = {"5m minute worker": [(t,p,y,json.loads(x)[3]) for t,p,y,x in minute]}
    for t,h,p,y,x in learner:
        rows.setdefault(f"{h}m learner", []).append((t,p,y,json.loads(x)[3]))
    report = {key: evaluate(data, int(key.split("m")[0]), bars, conflicts) for key,data in rows.items()}
    one_minute = rows.get("1m learner", [])
    def block_metrics(block):
        return {"n": len(block), "correct": sum((p >= .5) == y for _, p, y, _ in block),
                "actual_up": sum(y for _, _, y, _ in block),
                "called_up": sum(p >= .5 for _, p, _, _ in block),
                "missed_up": sum(p < .5 and y for _, p, y, _ in block),
                "brier": mean((p-y)**2 for _, p, y, _ in block) if block else None}
    exit_groups = {
        reason: {"n": len(items), "gross_bps": sum(row["gross_bps"] for row in items),
                 "net_bps": sum(row["net_bps"][0] for row in items)}
        for reason in sorted({row["reason"] for row in ledger})
        for items in [[row for row in ledger if row["reason"] == reason]]
    }
    digest = hashlib.sha256(json.dumps([rows, sorted(bars.items()), sorted(conflicts), ledger],
                                       separators=(",",":")).encode()).hexdigest()
    return {"version": VERSION, "cutoff_utc": datetime.fromtimestamp(CUTOFF,timezone.utc).isoformat(),
            "data_sha256": digest, "horizon_results": report, "api_requests": 0, "api_cost_usd": 0,
            "accuracy_blocks": {"first_127": block_metrics(one_minute[:127]),
                                "next_38": block_metrics(one_minute[127:165])},
            "historical_paper": {"n": len(ledger), "exits": exit_groups,
                "losses_16bps": sum(row["net_bps"][0] < 0 for row in ledger),
                "cost_flips": sum(row["gross_bps"] > 0 > row["net_bps"][0] for row in ledger),
                "net_16bps": sum(row["net_bps"][0] for row in ledger),
                "net_24bps": sum(row["net_bps"][1] for row in ledger)},
            "next_objective": {"hypothesis": "Fixed 50% shrink toward 0.5 improves one-minute Brier out of sample",
                "baseline_run": "6487420a8b327ef3", "eligible_issued_after_utc_epoch": CUTOFF + 120,
                "min_new_nonoverlapping_outcomes": 200, "success_metric": "paired Brier reduction >= 0.002",
                "retest_policy": "Do not refit or retest recentering on this dataset"},
            "reason": "Later holdout unseen during calibration fitting; existing outcomes were previously monitored. "
                      "No promotion. Delayed open-to-close paper simulation uses fixed modeled costs."}


def persist(database, report):
    ident = str(uuid.uuid5(uuid.NAMESPACE_URL, VERSION + ":" + report["data_sha256"]))
    now = time.time()
    evidence = ["btc_minute_paper:model:362960690165b6f1",
                "btc_learning_predictions:run:6487420a8b327ef3", "btc_minute_bars:Delta-BTCUSD",
                "btc_paper_ledger:historical-19"]
    with closing(sqlite3.connect(database,timeout=15)) as conn, conn:
        conn.execute("""INSERT OR IGNORE INTO btc_improvement_queue
            (id,created_at_utc,updated_at_utc,state,kind,title,hypothesis,experiment,
             evidence_json,params_json,result_json,dedupe_key)
            VALUES (?,?,?,'completed','offline_research',?,?,?,?,?,?,?)""",
            (ident,now,now,"Saved BTC forecast calibration and delayed cost audit",
             "Shrinking and recentering probabilities may improve calibration after regime drift; delayed fills must clear modeled costs.",
             VERSION,json.dumps(evidence),json.dumps({"fixed_cutoff":report["cutoff_utc"]}),
             json.dumps(report,allow_nan=False),VERSION+":"+report["data_sha256"]))
    return ident


if __name__ == "__main__":
    database = ROOT / ".jarvis/specialists.db"
    report = run(database)
    if "--save" in sys.argv[1:]:
        report["journal_id"] = persist(database, report)
    print(json.dumps(report, indent=2))
