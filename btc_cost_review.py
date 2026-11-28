"""Bounded, reproducible comparison of cost filters for BTC paper research."""
from contextlib import closing
import json
import math
import sqlite3
from statistics import mean, median
import time

from btc_paper_ledger import DB
from btc_quant import ASSETS, atomic_json
from btc_strategy_review import SOURCE
from btc_strategy_trials import experiment, funding_overlap, TRIALS

VERSION = "delta-india-cost-filter-v1"
TAKER_BPS, MAKER_BPS, GST = 5.0, 2.0, .18
EXECUTION_BPS, STRESS_EXECUTION_BPS = 4.2, 12.2
FILTERS = (1.0, 1.5, 2.0)


def paper_costs(entry, exit_price, side, execution_bps=EXECUTION_BPS):
    """Assume two taker fees. Use one spread-plus-slippage allowance without double counting."""
    ratio = exit_price / entry
    gross = 10000 * side * (ratio - 1)
    fee = TAKER_BPS * (1 + ratio)
    tax = fee * GST
    return {"gross_bps":gross,"fee_bps":fee,"tax_bps":tax,"execution_bps":execution_bps,
            "net_bps":gross-fee-tax-execution_bps}


def opportunities(rows, params):
    horizon = params[1]
    for i in range(20,len(rows)-horizon,horizon):
        window = rows[i-20:i+horizon+1]
        if window[-1][0]-window[0][0]!=(20+horizon)*60:
            continue
        signal = window[20][0]
        if funding_overlap(signal+60,window[-1][0]+60):
            continue
        close = window[20][4]
        span = max(close*.0005,median(r[2]-r[3] for r in window[:21]))
        target_bps = 10000*span*params[-1]/close
        if trade := experiment(window,params):
            yield {"signal":signal,"end":window[-1][0],"target_bps":target_bps,"side":trade["side"],
                   **paper_costs(trade["entry"],trade["exit"],trade["side"]),
                   "stress_net_bps":paper_costs(trade["entry"],trade["exit"],trade["side"],
                                               STRESS_EXECUTION_BPS)["net_bps"]}


def summarize(rows):
    net = [row["net_bps"] for row in rows]
    wins = sum(x>0 for x in net)
    losses = sum(-x for x in net if x<0)
    equity = peak = drawdown = 0
    for x in net:
        equity += x
        peak = max(peak,equity)
        drawdown = max(drawdown,peak-equity)
    return {"fills":len(rows),"wins":wins,"win_rate":wins/len(rows) if rows else None,
            "gross_bps":sum(r["gross_bps"] for r in rows),"net_bps":equity,
            "net_per_fill_bps":mean(net) if net else None,"stress_net_bps":sum(r["stress_net_bps"] for r in rows),
            "profit_factor":sum(x for x in net if x>0)/losses if losses else None,
            "drawdown_bps":drawdown}


def select_and_test(rows, params):
    validation_start,test_start = (rows[len(rows)*i//5][0] for i in (3,4))
    all_fills = list(opportunities(rows,params))
    validation = [r for r in all_fills if r["signal"]>=validation_start and r["end"]<test_start]
    test = [r for r in all_fills if r["signal"]>=test_start]
    floor = 2*TAKER_BPS*(1+GST)+EXECUTION_BPS
    keep = lambda row,multiplier: row["target_bps"]>=floor*multiplier
    candidates = [(m,summarize([r for r in validation if keep(r,m)])) for m in FILTERS]
    eligible = [(m,s) for m,s in candidates if s["fills"]>=10]
    chosen = max(eligible,key=lambda pair:pair[1]["net_bps"])[0] if eligible else None
    accepted = [r for r in test if chosen is not None and keep(r,chosen)]
    skipped = [r for r in test if chosen is not None and not keep(r,chosen)]
    current,new=summarize(test),summarize(accepted)
    return {"name":params[0],"validation":candidates,"validation_start":validation_start,
            "test_start":test_start,"selected":chosen,"current":current,"candidate":new,
            "prevented_losses":sum(r["net_bps"]<0 for r in skipped),
            "missed_winners":sum(r["net_bps"]>0 for r in skipped),
            "long":summarize([r for r in accepted if r["side"]==1]),
            "short":summarize([r for r in accepted if r["side"]==-1]),
            "decision":"Needs prospective verification" if (chosen and new["fills"]>=10
                        and new["net_bps"]>max(0,current["net_bps"]) and new["stress_net_bps"]>0) else "Rejected"}


def run(conn):
    saved=conn.execute("SELECT report FROM btc_feedback WHERE run='delta-btcusd-archive' AND version=?",
                       (VERSION,)).fetchone()
    if saved:
        return json.loads(saved[0])
    with closing(sqlite3.connect(SOURCE.as_uri()+"?mode=ro",uri=True,timeout=5)) as source:
        raw=source.execute("""SELECT time,open,high,low,close,volume FROM candles
            WHERE symbol='BTCUSD' AND resolution='1m' ORDER BY time""").fetchall()
    rows=[]
    for t,*values in raw:
        if t%60 or not all(isinstance(v,(float,int)) and math.isfinite(v) for v in values):
            continue
        o,h,l,c,v=values
        if 0<l<=min(o,c)<=max(o,c)<=h and v>=0:
            rows.append((t,*values))
    ledger=[json.loads(raw) for raw, in conn.execute("SELECT evidence FROM btc_paper_ledger")]
    losses=[{"id":r["id"],"strategy":r["strategy"],"side":r["side"],"signal":r["signal"],
             "exit_reason":r["reason"],"gross_bps":r["gross_bps"],"legacy_net_bps":r["net_bps"][0],
             "verified_evidence":r["loss_evidence"],"other_causes":"Unknown from archived fill evidence"}
            for r in ledger if r["net_bps"][0]<0]
    report={"version":VERSION,"at":time.time(),"bars":len(rows),"legacy_fills":len(ledger),
            "legacy_losses":losses,"tests":[select_and_test(rows,params) for params in TRIALS],
            "costs":{"maker_bps":MAKER_BPS,"taker_bps":TAKER_BPS,"gst":GST,
                     "estimate_bps":EXECUTION_BPS,"stress_estimate_bps":STRESS_EXECUTION_BPS},
            "limitation":"Archived candles were used in earlier research. Separate validation and comparison here do not establish untouched or prospective evidence. No strategy activated."}
    conn.execute("INSERT INTO btc_feedback VALUES ('delta-btcusd-archive',?,?)",(VERSION,json.dumps(report)))
    return report


if __name__=="__main__":
    with closing(sqlite3.connect(DB,timeout=10)) as conn, conn:
        report=run(conn)
    atomic_json(ASSETS/"btc-cost-review.json",report)
    print(json.dumps({"bars":report["bars"],"losses":len(report["legacy_losses"]),
        "tests":[{"name":r["name"],"selected":r["selected"],"current":r["current"],
                  "candidate":r["candidate"],"prevented":r["prevented_losses"],"missed":r["missed_winners"],
                  "decision":r["decision"]} for r in report["tests"]]}))
