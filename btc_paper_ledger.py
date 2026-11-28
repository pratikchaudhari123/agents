"""Append-only consolidation of paper fills from existing strategy journals."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from btc_quant import ASSETS, atomic_json

OUTPUT = ASSETS / "btc-paper-ledger.json"
DB = Path(__file__).resolve().parent / ".jarvis/specialists.db"


def consolidate(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_paper_ledger (
        id TEXT PRIMARY KEY, run TEXT NOT NULL, source_version TEXT NOT NULL,
        signal INTEGER NOT NULL, evidence TEXT NOT NULL)""")
    source = conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_feedback'").fetchone()
    if not source:
        return 0
    inserted = 0
    for run, version, raw in conn.execute("""SELECT run,version,report FROM btc_feedback
        WHERE version LIKE 'prospective-strategy-v1:%'
           OR version LIKE 'prospective-strategy-v2:%'"""):
        report = json.loads(raw)
        for window in report.get("windows",[]):
            if not (trade := window.get("trade")):
                continue
            signal = window["signal"]
            identity = hashlib.sha256(f"{run}:{version}:{signal}".encode()).hexdigest()[:24]
            reason = trade["outcome"]
            gross = trade["gross_bps"]
            costs = report.get("cost_assumptions_bps",[16,24])
            evidence = {"id":identity,"run":run,"source_version":version,"signal":signal,
                "agent":"BTC strategy learner","strategy":report["name"],"regime":report.get("regime"),
                "model_version":None,"side":"Long" if trade["side"]==1 else "Short",
                "entry":trade["entry"],"exit":trade["exit"],"reason":reason,
                "gross_bps":gross,"modeled_costs_bps":costs,
                "net_bps":[gross-cost for cost in costs],
                "stop_loss":trade.get("stop"),"take_profit":trade.get("target"),
                "exit_timestamp":trade.get("exit_timestamp"),"exit_candle":trade.get("exit_candle"),"mfe_bps":None,"mae_bps":None,
                "loss_evidence":"Modeled costs exceeded gross return." if 0<=gross<costs[0]
                    else "Price loss before modeled costs." if gross<0 else None}
            inserted += conn.execute("INSERT OR IGNORE INTO btc_paper_ledger VALUES (?,?,?,?,?)",
                                     (identity,run,version,signal,json.dumps(evidence))).rowcount
    return inserted


def publish(conn):
    records = [json.loads(row[0]) for row in conn.execute(
        "SELECT evidence FROM btc_paper_ledger ORDER BY signal DESC,id")]
    marked = [row for row in records if row["net_bps"]]
    result = {"records":records,"count":len(records),
              "wins":sum(row["net_bps"][0]>0 for row in marked),
              "losses":sum(row["net_bps"][0]<0 for row in marked),
              "cost_flips":sum(row["gross_bps"]>=0>row["net_bps"][0] for row in marked)}
    atomic_json(OUTPUT,result)
    return result


if __name__ == "__main__":
    with closing(sqlite3.connect(DB,timeout=10)) as conn, conn:
        count = consolidate(conn)
        summary = publish(conn)
    print(json.dumps({"inserted":count,**{key:value for key,value in summary.items() if key!="records"}}))
