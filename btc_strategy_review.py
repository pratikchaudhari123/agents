"""Chronological, long-only BTC strategy replay against existing read-only candles."""
from contextlib import closing
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
from statistics import mean
import tempfile

SOURCE = Path.home() / "Desktop/BTC_TRADING_DATA/data/btc_market.db"
STRATEGIES = ("range breakout", "trend crossover", "mean reversion")
BASE_COST_BPS = 10
STRESS_COST_BPS = 25
INTERVAL = 300


def read_candles(source=SOURCE):
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
        rows = conn.execute("""SELECT datetime_utc,open,high,low,close FROM candles
            WHERE symbol='BTCUSD' AND resolution='5m' ORDER BY datetime_utc""").fetchall()
    candles = {}
    for date, opening, high, low, closing_price in rows:
        try:
            moment = datetime.fromisoformat(date)
            if moment.tzinfo is None:
                continue
            timestamp = int(moment.timestamp())
            values = tuple(float(value) for value in (opening, high, low, closing_price))
        except (TypeError, ValueError, OverflowError):
            continue
        opening, high, low, closing_price = values
        if all(math.isfinite(x) and x > 0 for x in values) and low <= min(opening, closing_price) <= max(opening, closing_price) <= high:
            candles[timestamp] = (timestamp, *values)
    return sorted(candles.values())


def signals(name, window, holding):
    closes = [row[4] for row in window]
    price = closes[-1]
    if name == "range breakout":
        if holding:
            return price >= min(row[3] for row in window[-13:-1])
        return price > max(row[2] for row in window[-25:-1])
    if name == "trend crossover":
        return mean(closes[-9:]) > mean(closes[-30:])
    middle = mean(closes[-21:-1])
    if holding:
        return price < middle
    dispersion = (mean((value - middle) ** 2 for value in closes[-21:-1])) ** .5
    return dispersion > 0 and price < middle - 2 * dispersion


def replay(candles, name, side_bps):
    cost = side_bps / 10000
    equity = peak = 1.0
    drawdown = 0.0
    entry = None
    trades = wins = 0
    continuity = 0
    for i, candle in enumerate(candles):
        if i and candle[0] - candles[i-1][0] == INTERVAL:
            continuity += 1
        else:
            continuity = 0
        if continuity < 29 or i+1 == len(candles) or candles[i+1][0]-candle[0] != INTERVAL:
            if entry is None:
                continue
            holding = False
            execution = candle[4]
        else:
            holding = signals(name, candles[i-29:i+1], entry is not None)
            execution = candles[i+1][1]
        if entry is None and holding:
            entry = execution * (1 + cost)
        elif entry is not None and not holding:
            gross = execution * (1 - cost) / entry
            equity *= gross
            peak = max(peak, equity)
            drawdown = max(drawdown, 1 - equity / peak)
            trades += 1
            wins += gross > 1
            entry = None
    return {"net_pct": round((equity-1)*100, 4), "trades": trades, "wins": wins,
            "closed_trade_drawdown_pct": round(100*drawdown, 4)}


def review(candles):
    if len(candles) < 300:
        raise ValueError("Not enough historical candles for a separated evaluation")
    split = len(candles)*7//10
    calibration, holdout = candles[:split], candles[split:]
    rows = [
        {"strategy": name, "calibration": replay(calibration,name,BASE_COST_BPS),
         "holdout": replay(holdout,name,BASE_COST_BPS),
         "stress": replay(holdout,name,STRESS_COST_BPS)}
        for name in STRATEGIES
    ]
    selected = max(rows,key=lambda row: row["calibration"]["net_pct"])
    # The final segment is conditionally consulted once, after calibration selection.
    passed = (selected["calibration"]["net_pct"] > 0 and selected["holdout"]["trades"] >= 20
              and selected["holdout"]["net_pct"] > 0 and selected["stress"]["net_pct"] > 0)
    utc = lambda t: datetime.fromtimestamp(t,timezone.utc).isoformat()
    return {"source":str(SOURCE), "symbol":"BTCUSD", "candles":len(candles), "calibration_count":split,
            "holdout_count":len(holdout), "first_at":utc(candles[0][0]), "last_at":utc(candles[-1][0]),
            "holdout_from":utc(holdout[0][0]), "calibration_pick":selected["strategy"],
            "qualified_on_historical_tests":passed, "deployment":"paper review only" if passed else "disabled",
            "fees_assumed_bps_per_side":BASE_COST_BPS,"stress_bps_per_side":STRESS_COST_BPS,
            "gaps":sum(b[0]-a[0]!=INTERVAL for a,b in zip(candles,candles[1:])),
            "results":rows,
            "limitations":"Historical BTCUSD 5-minute data, next-bar execution, no leverage. Fixed assumed costs, not account fees. Drawdown is based on closed trades; funding and order-book execution were not modeled. A passing replay is not live validation."}


if __name__ == "__main__":
    report = review(read_candles())
    state = Path(__file__).resolve().parent / ".jarvis"
    with tempfile.NamedTemporaryFile(mode="w", dir=state, delete=False) as stream:
        json.dump(report,stream,indent=2)
        temporary = Path(stream.name)
    temporary.replace(state / "btc_strategy_review.json")
    public_summary = {key: value for key, value in report.items() if key != "source"}
    assets = state.parent / "static"
    with tempfile.NamedTemporaryFile(mode="w", dir=assets, delete=False) as stream:
        json.dump(public_summary, stream, indent=2)
        summary = Path(stream.name)
    summary.replace(assets / "btc-strategy-summary.json")
    print(json.dumps(report))
