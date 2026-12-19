"""Local BTC analyst desk, coordinated by the existing BTC monitor."""
import json
import math
import sqlite3
from statistics import median, pstdev
import time

from btc_quant import ASSETS, atomic_json


def report(name, task, evidence):
    return {"name": name, "task": task, "state": "working evidence" if evidence else "waiting for evidence",
            "evidence": evidence or {}}


def review(conn, market, historical, now):
    rows = conn.execute("SELECT t,h,l,c,v FROM btc_minute_bars ORDER BY t DESC LIMIT 61").fetchall()[::-1]
    fresh = bool(rows) and 0 <= now - (rows[-1][0]+60) <= 120
    contiguous = []
    for row in rows:
        if contiguous and row[0] != contiguous[-1][0]+60:
            contiguous.clear()
        contiguous.append(row)
    live = contiguous if fresh else []
    close = live[-1][3] if live else None
    returns = {f"{n} min %":round((close/live[-n-1][3]-1)*100,4)
               for n in (1,5,15,30,60) if len(live)>n}
    vol = {"Realized 1-min volatility (bps)":round(pstdev(
        10000*math.log(b[3]/a[3]) for a,b in zip(live,live[1:])),3),
        "Return observations":len(live)-1} if len(live)>2 else None
    prior = live[-21:-1]
    levels = {"Prior high":max(r[1] for r in prior),"Prior low":min(r[2] for r in prior)} if len(prior)==20 else {}
    breakout = {"20-minute close state":"above prior high" if close>levels["Prior high"] else
                "below prior low" if close<levels["Prior low"] else "inside prior range"} if levels else None
    volume = median(r[4] for r in prior) if len(prior)==20 else 0
    liquidity = {}
    if market:
        for key in ("funding","open_interest"):
            if market.get(key) is not None:
                liquidity[key] = market[key]
        if market.get("bid") and market.get("ask"):
            liquidity["Bid/ask spread (bps)"] = round(20000*(market["ask"]-market["bid"])/(market["ask"]+market["bid"]),3)
    try:
        scored, hits, brier = conn.execute("""SELECT count(actual),sum((probability>=.5)=actual),
            avg((probability-actual)*(probability-actual)) FROM btc_learning_predictions""").fetchone()
    except sqlite3.OperationalError:
        scored, hits, brier = 0, None, None
    logic = {}
    try:
        with (ASSETS/"btc-logic-review.json").open() as stream:
            audit = json.load(stream)
        scores = [fold["mean_net_bps"] for rules in audit["replay"].values() for folds in rules.values()
                  for fold in folds if fold["mean_net_bps"] is not None]
        if scores:
            logic = {"Best historical net bps/trade":round(max(scores),3),
                     "Round-trip assumption (bps)":audit["assumed_cost_bps"]}
    except (OSError, ValueError, KeyError):
        pass
    return [
        report("Trend analyst","Measure direction across horizons",returns),
        report("Volatility analyst","Measure dispersion of completed candle returns",vol),
        report("Range analyst","Find recent reference boundaries",levels),
        report("Breakout analyst","Compare the newest close with the preceding range",breakout),
        report("Volume analyst","Compare completed-candle volume with recent median",
               {"Volume / median":round(live[-1][4]/volume,3)} if volume else None),
        report("Liquidity analyst","Inspect Delta top of book, funding and open interest",liquidity),
        report("Historical analyst","Compare analogous earlier conditions",
               {"Matches":historical["matches"],**{f"{n} min median %":x for n,x in
                historical["median_return_pct"].items()}} if historical else None),
        report("Forecast auditor","Check realized direction and calibration",
               {"Scored forecasts":scored,"Correct":hits,"Brier":round(brier,4)} if scored and brier is not None else None),
        report("Cost analyst","Check past paper execution economics",logic),
        report("Feed auditor","Check freshness and candle continuity",
               {"Fresh minute bars":fresh,"Contiguous recent bars":len(contiguous),"Delta ticker verified":bool(market)}),
    ]


def persisted_market(conn, now):
    # Reuse the existing authorized Delta stream; no network request or stale REST fallback.
    try:
        # The compact Delta ticker carries its documented ticker publish timestamp in ts,
        # stored as server_time_us. Do not borrow other channels' server timestamps.
        row=conn.execute("""WITH ticks AS (
            SELECT bid_price,ask_price,funding_rate,open_interest,received_at_utc_us,
                COALESCE(exchange_time_us,CASE WHEN channel='ticker' THEN server_time_us END) AS venue
            FROM btc_market_events INDEXED BY btc_market_events_received
            WHERE instrument='BTCUSD' AND channel IN ('ticker','ob_l1')
            AND received_at_utc_us BETWEEN ? AND ? AND bid_price>0 AND ask_price>=bid_price
            )
            SELECT bid_price,ask_price,funding_rate,open_interest,received_at_utc_us,venue FROM ticks
            WHERE venue BETWEEN ? AND ? AND received_at_utc_us-venue BETWEEN 0 AND 15000000
            ORDER BY received_at_utc_us DESC LIMIT 1""",
            (int((now-60)*1e6),int(now*1e6),int((now-60)*1e6),int(now*1e6))).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(zip(("bid","ask","funding","open_interest","received_us","exchange_us"),row)) if row else None


def run_local(conn):
    return run(conn, persisted_market(conn,time.time()), local=True)


def run(conn, market=None, historical=None, local=False):
    now = time.time()
    analysts = review(conn,market,historical,now)
    feed = analysts[-1]["evidence"]
    result = {"lead":"BTC Research Lead","at":now,"decision":"NO TRADE","local_only":local,
              "state":"running" if feed["Fresh minute bars"] and market else "limited",
              "observations":sum(bool(a["evidence"]) for a in analysts),"analysts":analysts}
    atomic_json(ASSETS/"btc-desk-summary.json",result)
    return result
