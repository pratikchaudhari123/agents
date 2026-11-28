"""Read-only BTC data audit, chronological evaluations and scored paper forecasts."""
from collections import defaultdict
from contextlib import closing
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
import os
import time
from pathlib import Path
import sqlite3
from statistics import mean, median
import tempfile

from btc_strategy_review import STRATEGIES, read_candles, signals, SOURCE

ASSETS = Path(__file__).resolve().parent / "static"
DESKTOP = Path.home() / "Desktop"
HOLDOUT_START = "2026-11-15T00:00:00+00:00"
HOLDOUT_END = "2026-11-21T00:00:00+00:00"
PARAMS = {"fast_bars": 9, "slow_bars": 30, "regime_bars": 48, "volume_bars": 24,
          "max_range_fraction": .008, "oi_min_change": 0,
          "fee_bps": 5, "slippage_bps": 5, "stress_slippage_bps": 20,
          "funding_hours": 8}


def stamp(value, naive_utc=False):
    try:
        return int(value)
    except (ValueError, TypeError):
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            if not naive_utc:
                raise ValueError("Timestamp lacks a timezone")
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def coverage(label, source, symbol, interval, timestamps, timezone_basis):
    unique = sorted(set(timestamps))
    return {"dataset": label, "source": source, "instrument": symbol, "interval_seconds": interval,
            "timestamp_basis": timezone_basis, "rows": len(timestamps), "duplicates": len(timestamps)-len(unique),
            "missing": sum(max(0, (b-a)//interval-1) for a,b in zip(unique, unique[1:])),
            "off_grid": sum(value % interval != 0 for value in unique),
            "start": iso(unique[0]) if unique else None, "end": iso(unique[-1]) if unique else None}


def inventory():
    rows = []
    intervals = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "1d": 86400}
    for path in sorted((DESKTOP/"BTC_AI_SYSTEM/data").glob("btc_market*.db")):
        try:
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as conn:
                tables = {name for name, in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for table in ("candles", "candles_new"):
                    if table not in tables:
                        continue
                    grouped = defaultdict(list)
                    symbol = "symbol" if "symbol" in {item[1] for item in conn.execute(f"PRAGMA table_info({table})")} else "'Unlabeled'"
                    for product, timeframe, time in conn.execute(f"SELECT {symbol},timeframe,timestamp FROM {table}"):
                        if timeframe in intervals:
                            grouped[product,timeframe].append(stamp(time))
                    for (product,timeframe), timestamps in grouped.items():
                        rows.append(coverage(f"BTC_AI_SYSTEM / {path.name} / {table}", "Local SQLite, venue not established for every series",
                                             product, intervals[timeframe], timestamps, "Unix UTC"))
        except (OSError, ValueError, sqlite3.Error) as error:
            rows.append({"dataset":path.name,"error":type(error).__name__})
    with closing(sqlite3.connect(SOURCE.as_uri()+"?mode=ro",uri=True)) as conn:
        grouped = defaultdict(list)
        for product, timeframe, time in conn.execute("SELECT symbol,resolution,datetime_utc FROM candles"):
            if timeframe in intervals:
                grouped[product,timeframe].append(stamp(time))
        for (product,timeframe), timestamps in grouped.items():
            rows.append(coverage("BTC_TRADING_DATA / candles","Delta India collector",product,intervals[timeframe],timestamps,"Explicit UTC"))
        observations = {table:conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                        for table in ("oi","ticker","orderbook")}
        prices = conn.execute("""SELECT ask,bid,mark_price,typeof(ask) FROM ticker
                                  WHERE symbol='BTCUSD'""").fetchall()
    spreads = []
    for ask,bid,mark,_ in prices:
        try:
            a,b,m = map(float,(ask,bid,mark))
        except (TypeError,ValueError):
            continue
        if a>=b>0 and m>0:
            spreads.append((a-b)/m*10000)
    for timeframe in ("1m","5m","15m"):
        for path in (DESKTOP/"scalpmind-ai/data").glob("BTCUSDT_"+timeframe+"_*.csv"):
            with path.open(newline="") as stream:
                times = [stamp(row["timestamp"], naive_utc=True) for row in csv.DictReader(stream)]
            rows.append(coverage("ScalpMind AI / "+path.name,"Project CSV; timestamps have no offset, UTC assumed for audit only",
                                 "BTCUSDT",intervals[timeframe],times,"Naive CSV; venue/timezone not verified"))
    project = DESKTOP/"BTC_V1/BTC_V1"
    rows.append({"dataset":"BTC_V1","source":"Delta adapter present" if (project/"src/delta_api.py").is_file() else "Adapter not found",
                 "note":"No candle database found in the inspected project data directory; collector was not started."})
    return {"series":rows,"microstructure_rows":observations,"usable_spreads":len(spreads),
            "median_spread_bps":median(spreads) if spreads else None}


def series(fetch, symbol, interval, start, end):
    return fetch(f"/history/candles?resolution={interval}&symbol={symbol}&start={start}&end={end}")


def regime_replay(candles, volume, funding, oi, name, slippage):
    results = []
    equity = peak = 1.0
    drawdown = 0.0
    entry = None
    funding_fraction = 0
    previous = None
    streak = 0
    cost = (PARAMS["fee_bps"]+slippage)/10000
    for i in range(len(candles)-1):
        bar,nextbar = candles[i],candles[i+1]
        t,ending = bar[0],nextbar[0]
        streak = streak + 1 if previous is not None and t-previous==300 else 1
        previous = t
        closed_hour = t//3600*3600-3600
        continuous = ending-t == 300
        if not continuous and entry is not None:
            results.append((bar[4]*(1-cost)/entry-1-funding_fraction, "gap exit"))
            entry = None
        if not continuous or streak < PARAMS["regime_bars"]:
            continue
        window = candles[i-47:i+1]
        close = bar[4]
        vol_mean = mean(volume.get(x[0],0) for x in window[-25:-1])
        oi_prior = oi.get(closed_hour-3600)
        oi_now = oi.get(closed_hour)
        fund = funding.get(closed_hour)
        if entry is not None and fund is not None:
            # Conservative estimate, allocating an observed eight-hour rate across elapsed time.
            funding_fraction += abs(fund)/100 * 300/(3600*PARAMS["funding_hours"])
        hold = signals(name,window[-30:],entry is not None)
        if entry is None:
            trend_ok = mean(x[4] for x in window[-12:]) > mean(x[4] for x in window)
            range_ok = (bar[2]-bar[3])/close <= PARAMS["max_range_fraction"]
            if (i+2<len(candles) and hold and trend_ok and range_ok and vol_mean > 0 and volume.get(t,0)>=vol_mean
                and oi_prior is not None and oi_now is not None and oi_now >= oi_prior and fund is not None):
                entry = nextbar[1]*(1+cost)
                funding_fraction = 0
        elif not hold or i+2 == len(candles):
            results.append((nextbar[1]*(1-cost)/entry-1-funding_fraction, "rule exit"))
            entry = None
    gains = sum(p for p,_ in results if p>0)
    losses = -sum(p for p,_ in results if p<0)
    for p,_ in results:
        equity *= 1+p
        peak = max(peak,equity)
        drawdown = max(drawdown,1-equity/peak)
    return {"net_pct":round((equity-1)*100,3),"trades":len(results),"wins":sum(p>0 for p,_ in results),
            "win_rate":round(sum(p>0 for p,_ in results)/len(results)*100,2) if results else None,
            "profit_factor":round(gains/losses,3) if losses else None,"drawdown_pct":round(drawdown*100,3)}


def initialize(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_research_runs (
        id TEXT PRIMARY KEY, created TEXT NOT NULL, payload TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_forecasts (
        issued INTEGER PRIMARY KEY, target INTEGER NOT NULL, issue_price REAL NOT NULL, model TEXT NOT NULL,
        forecast_price REAL NOT NULL, observed_at INTEGER, observed_price REAL, state TEXT NOT NULL)""")


def observe(conn, spot):
    initialize(conn)
    timestamp = stamp(spot["trade_at"])
    price = float(spot["price_usd"])
    if not math.isfinite(price) or price <= 0:
        return
    conn.execute("""UPDATE btc_forecasts SET observed_at=?,observed_price=?,state='scored'
        WHERE state='pending' AND target<=? AND target>=?""",(timestamp,price,timestamp,timestamp-420))
    conn.execute("UPDATE btc_forecasts SET state='missing outcome' WHERE state='pending' AND target<?",(timestamp-420,))
    prior = conn.execute("SELECT max(issued) FROM btc_forecasts").fetchone()[0]
    if prior is None or timestamp-prior>=900:
        conn.execute("INSERT OR IGNORE INTO btc_forecasts VALUES (?,?,?,?,?,NULL,NULL,'pending')",
                     (timestamp,timestamp+900,price,"15-minute no-change baseline",price))


def atomic_json(target, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, delete=False) as stream:
        json.dump(value,stream,indent=2,allow_nan=False)
        path = Path(stream.name)
    path.replace(target)


def publish(conn):
    run = conn.execute("SELECT payload FROM btc_research_runs ORDER BY created DESC LIMIT 1").fetchone()
    if not run:
        return
    result = json.loads(run[0])
    rows = conn.execute("SELECT issued,target,issue_price,observed_at,observed_price,state FROM btc_forecasts ORDER BY issued DESC LIMIT 12").fetchall()
    count, mae = conn.execute("""SELECT count(*),avg(abs(observed_price-forecast_price)/issue_price*10000)
                                  FROM btc_forecasts WHERE state='scored'""").fetchone()
    result["paper_baseline"] = {"scored":count,"mae_bps":mae,"latest":[
        {"issued":iso(i),"target":iso(t),"predicted":p,"observed_at":iso(a) if a else None,
         "observed":o,"state":s} for i,t,p,a,o,s in rows]}
    atomic_json(ASSETS/"btc-quant-summary.json",result)


def run_research(conn, fetch):
    from btc_strategy_review import replay
    source = read_candles()
    start, end = stamp(HOLDOUT_START), stamp(HOLDOUT_END)
    identity = {"implementation":"regime-v1","holdout":[HOLDOUT_START,HOLDOUT_END],"parameters":PARAMS,
                "funding_model":"absolute completed hourly rate, prorated over its eight-hour interval"}
    digest = hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:16]
    initialize(conn)
    existing = conn.execute("SELECT payload FROM btc_research_runs WHERE id=?", (digest,)).fetchone()
    if existing:
        return json.loads(existing[0])
    audit = inventory()
    def normalize(data):
        candles, volumes = {}, {}
        for row in data:
            t = int(row["time"])
            prices = tuple(float(row[col]) for col in ("open","high","low","close"))
            if all(math.isfinite(x) and x>0 for x in prices) and t%300==0:
                candles[t] = (t,*prices)
                volumes[t] = float(row["volume"] or 0)
        return sorted(candles.values()), volumes
    def auxiliary(start, end):
        return tuple({int(row["time"]):float(row["close"]) for row in series(fetch,symbol,"1h",start-7200,end)
                      if row.get("close") is not None and math.isfinite(float(row["close"]))}
                     for symbol in ("FUNDING:BTCUSD","OI:BTCUSD"))
    # Read historical volume from the existing collector instead of downloading candles again.
    with closing(sqlite3.connect(SOURCE.as_uri()+"?mode=ro",uri=True)) as db:
        volume = {stamp(t): float(v) for t,v in db.execute(
            "SELECT datetime_utc,volume FROM candles WHERE symbol='BTCUSD' AND resolution='5m'") if v is not None}
    funding,oi = auxiliary(source[0][0],source[-1][0])
    split = len(source)*7//10
    train = source[:split]
    # Each forward fold is disjoint and scored after the training period, with frozen rules.
    later = source[split:]
    folds = [later[i*len(later)//3:(i+1)*len(later)//3] for i in range(3)]
    candidates = []
    for name in STRATEGIES:
        candidates.append({"strategy":name+" with regime filters","base":name,
           "training":regime_replay(train,volume,funding,oi,name,PARAMS["slippage_bps"]),
           "forward":[regime_replay(fold,volume,funding,oi,name,PARAMS["slippage_bps"]) for fold in folds]})
    selection = max(candidates,key=lambda candidate:candidate["training"]["net_pct"])["strategy"]
    hold,hold_volume = normalize(series(fetch,"BTCUSD","5m",start,end))
    hold = [row for row in hold if start <= row[0] < end]
    if len(hold)!= (end-start)//300 or any(b[0]-a[0]!=300 for a,b in zip(hold,hold[1:])):
        raise ValueError("Delta holdout is incomplete")
    hold_funding,hold_oi = auxiliary(start,end)
    for candidate in candidates:
        name = candidate["base"]
        candidate["holdout"] = regime_replay(hold,hold_volume,hold_funding,hold_oi,name,PARAMS["slippage_bps"])
        candidate["stress"] = regime_replay(hold,hold_volume,hold_funding,hold_oi,name,PARAMS["stress_slippage_bps"])
        candidate["qualification"] = "disabled pending independent paper evidence"
    diagnosis = [{"rule":name, "without_cost_pct":replay(later,name,0)["net_pct"],
                  "with_cost_pct":replay(later,name,10)["net_pct"], "trades":replay(later,name,10)["trades"]}
                 for name in STRATEGIES]
    result = {"run_id":digest,"created":datetime.now(timezone.utc).isoformat(),"parameters":PARAMS,
      "audit":audit,"diagnosis":diagnosis,"candidates":candidates,"training_pick":selection,
      "holdout":{"start":HOLDOUT_START,"end":HOLDOUT_END,"candles":len(hold)},
      "aligned_auxiliary":{"local_funding_hours":len(funding),"local_oi_hours":len(oi),
                           "holdout_funding_hours":len(hold_funding),"holdout_oi_hours":len(hold_oi)},
      "qualified":False,"limitations":"The 0.05% taker assumption uses Delta's published fee; slippage is modeled, not a measured fill. Funding is a conservative prorated cost estimate, not a reconstructed settlement ledger. Drawdown is based on closed trades. No automatic strategy activation or orders."}
    conn.execute("INSERT INTO btc_research_runs VALUES(?,?,?)",(digest,result["created"],json.dumps(result,allow_nan=False)))
    return result


def record_observation(database, spot):
    timestamp = stamp(spot["trade_at"])
    if not -15 <= time.time()-timestamp <= 180:
        return
    with closing(sqlite3.connect(database, timeout=10)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        observe(conn, spot)
        conn.commit()
        publish(conn)


def follow_existing_monitor(database, pid):
    """Bridge the running monitor until its next ordinary restart."""
    last = None
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        try:
            with closing(sqlite3.connect(database, timeout=3)) as conn:
                row = conn.execute("SELECT evidence FROM btc_specialist WHERE id=1").fetchone()
            if row and row[0]:
                spot = json.loads(row[0]).get("spot")
                if spot and spot.get("trade_at") != last:
                    record_observation(database, spot)
                    last = spot["trade_at"]
        except (OSError, sqlite3.Error, ValueError, KeyError):
            pass
        time.sleep(10)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--follow", type=int, metavar="JARVIS_PID")
    args = parser.parse_args()
    state = Path(__file__).resolve().parent / ".jarvis" / "specialists.db"
    if args.follow:
        import fcntl
        with (state.parent / "btc-quant-follow.lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            follow_existing_monitor(state, args.follow)
    else:
        from specialists import public_market
        with closing(sqlite3.connect(state,timeout=15)) as conn, conn:
            run = run_research(conn,public_market)
            print(json.dumps({key:run[key] for key in ("run_id","diagnosis","candidates","holdout","aligned_auxiliary")}))
            publish(conn)
