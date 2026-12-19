"""Candle and market-structure research with chronological, cost-aware scoring."""
from collections import defaultdict
from datetime import datetime, timezone
import math
from contextlib import closing
import sqlite3

import btc_historical


TIMEFRAMES = ("1m", "3m", "5m", "10m", "15m", "30m", "1h", "4h", "1d")
INTERVAL_SECONDS = dict(zip(TIMEFRAMES, (60, 180, 300, 600, 900, 1800, 3600, 14400, 86400)))
DEFAULT_COST_BPS = 16.0
MAX_ARCHIVE_ROWS = 100_000


def _valid(candle):
    try:
        values = tuple(float(candle[key]) for key in ("open", "high", "low", "close", "volume"))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    o, h, low, c, volume = values
    return (all(math.isfinite(value) for value in values) and
            0 < low <= min(o, c) <= max(o, c) <= h and volume >= 0)


def _normalise(candles):
    result = []
    previous = None
    for item in candles:
        if not _valid(item):
            continue
        row = dict(item)
        try:
            row["timestamp"] = int(row.get("timestamp", row.get("t")))
            row.update({key: float(row[key]) for key in ("open", "high", "low", "close", "volume")})
        except (TypeError, ValueError, OverflowError):
            continue
        if previous is not None and row["timestamp"] <= previous:
            continue
        previous = row["timestamp"]
        result.append(row)
    return result


def _candle_shape(row):
    spread = row["high"] - row["low"]
    body = abs(row["close"] - row["open"])
    upper = row["high"] - max(row["open"], row["close"])
    lower = min(row["open"], row["close"]) - row["low"]
    return spread, body, upper, lower


def detect(candles):
    """Return completed-candle events; a pivot is emitted only when confirmed."""
    bars = _normalise(candles)
    events = []

    def emit(i, name, direction, category="candlestick", strength=1.0, details=None):
        events.append({"index": i, "timestamp": bars[i]["timestamp"], "name": name,
                       "direction": direction, "category": category,
                       "strength": round(float(strength), 4), "details": details or {}})

    for i, bar in enumerate(bars):
        spread, body, upper, lower = _candle_shape(bar)
        if spread <= 0:
            continue
        bullish = bar["close"] > bar["open"]
        bearish = bar["close"] < bar["open"]
        body_ratio = body / spread
        if body_ratio <= .1:
            emit(i, "doji", "NEUTRAL", strength=1-body_ratio)
        elif body_ratio <= .28 and upper / spread > .25 and lower / spread > .25:
            emit(i, "spinning_top", "NEUTRAL", strength=1-body_ratio)
        if body_ratio >= .9:
            emit(i, "marubozu_bullish" if bullish else "marubozu_bearish" if bearish else "marubozu_neutral",
                 "BULLISH" if bullish else "BEARISH" if bearish else "NEUTRAL", strength=body_ratio)
        if lower >= 2*max(body, spread*.05) and upper <= spread*.2:
            emit(i, "hammer_or_hanging_man", "BULLISH" if bullish else "NEUTRAL",
                 strength=min(1, lower/max(spread, 1e-12)), details={"context_required": "preceding trend"})
        if upper >= 2*max(body, spread*.05) and lower <= spread*.2:
            emit(i, "inverted_hammer_or_shooting_star", "BEARISH" if bearish else "NEUTRAL",
                 strength=min(1, upper/max(spread, 1e-12)), details={"context_required": "preceding trend"})
        if body_ratio <= .35 and max(upper, lower) >= spread*.55:
            direction = "BULLISH" if lower > upper else "BEARISH" if upper > lower else "NEUTRAL"
            emit(i, "pin_or_rejection_candle", direction, strength=max(upper, lower)/spread)
        if i < 1:
            continue
        prior = bars[i-1]
        pspread, pbody, pupper, plower = _candle_shape(prior)
        if bar["high"] < prior["high"] and bar["low"] > prior["low"]:
            emit(i, "inside_bar", "NEUTRAL", strength=1-(spread/pspread if pspread else 1))
        elif bar["high"] > prior["high"] and bar["low"] < prior["low"]:
            emit(i, "outside_bar", "BULLISH" if bullish else "BEARISH" if bearish else "NEUTRAL")
        prev_bull, prev_bear = prior["close"] > prior["open"], prior["close"] < prior["open"]
        if bullish and prev_bear and bar["open"] <= prior["close"] and bar["close"] >= prior["open"]:
            emit(i, "bullish_engulfing", "BULLISH")
        if bearish and prev_bull and bar["open"] >= prior["close"] and bar["close"] <= prior["open"]:
            emit(i, "bearish_engulfing", "BEARISH")
        if i >= 2:
            first, middle = bars[i-2], prior
            fbody = abs(first["close"]-first["open"])
            mbody = abs(middle["close"]-middle["open"])
            midpoint = (first["open"]+first["close"])/2
            if first["close"] < first["open"] and mbody <= fbody*.5 and bullish and bar["close"] > midpoint:
                emit(i, "morning_star", "BULLISH")
            if first["close"] > first["open"] and mbody <= fbody*.5 and bearish and bar["close"] < midpoint:
                emit(i, "evening_star", "BEARISH")
            if first["high"] < bar["low"]:
                emit(i, "bullish_fair_value_gap", "BULLISH", "market_structure",
                     details={"gap_low": first["high"], "gap_high": bar["low"]})
            if first["low"] > bar["high"]:
                emit(i, "bearish_fair_value_gap", "BEARISH", "market_structure",
                     details={"gap_low": bar["high"], "gap_high": first["low"]})
            if i >= 2:
                pair = bars[i-2:i+1]
                if all(x["close"] > x["open"] for x in pair) and pair[0]["close"] < pair[1]["close"] < pair[2]["close"]:
                    emit(i, "three_white_soldiers", "BULLISH")
                if all(x["close"] < x["open"] for x in pair) and pair[0]["close"] > pair[1]["close"] > pair[2]["close"]:
                    emit(i, "three_black_crows", "BEARISH")
                a, b, c = pair
                if a["close"] < a["open"] and b["high"] < a["high"] and b["low"] > a["low"] and c["close"] > a["high"]:
                    emit(i, "three_inside_up", "BULLISH")
                if a["close"] > a["open"] and b["high"] < a["high"] and b["low"] > a["low"] and c["close"] < a["low"]:
                    emit(i, "three_inside_down", "BEARISH")

    # Confirm pivots at the current bar, never at the historical bar before its right-side candles existed.
    highs, lows = [], []
    active_high = active_low = None
    breakout = None
    for i in range(4, len(bars)):
        pivot = i-2
        segment = bars[pivot-2:pivot+3]
        ph, pl = bars[pivot]["high"], bars[pivot]["low"]
        if ph == max(row["high"] for row in segment) and sum(row["high"] == ph for row in segment) == 1:
            highs.append(ph)
            if len(highs) > 1:
                name = "higher_high" if ph > highs[-2] else "lower_high" if ph < highs[-2] else None
                if name:
                    emit(i, name, "BULLISH" if name == "higher_high" else "BEARISH", "market_structure",
                         details={"pivot_index": pivot, "confirmed_at_index": i})
            active_high = ph
        if pl == min(row["low"] for row in segment) and sum(row["low"] == pl for row in segment) == 1:
            lows.append(pl)
            if len(lows) > 1:
                name = "higher_low" if pl > lows[-2] else "lower_low" if pl < lows[-2] else None
                if name:
                    emit(i, name, "BULLISH" if name == "higher_low" else "BEARISH", "market_structure",
                         details={"pivot_index": pivot, "confirmed_at_index": i})
            active_low = pl
        close = bars[i]["close"]
        if active_high is not None and close > active_high:
            emit(i, "break_of_structure_up", "BULLISH", "market_structure", details={"level": active_high})
            breakout = ("up", active_high, i)
            active_high = None
        elif active_low is not None and close < active_low:
            emit(i, "break_of_structure_down", "BEARISH", "market_structure", details={"level": active_low})
            breakout = ("down", active_low, i)
            active_low = None
        if active_high is not None and bars[i]["high"] > active_high >= close:
            emit(i, "buy_side_liquidity_sweep", "BEARISH", "market_structure", details={"level": active_high})
        if active_low is not None and bars[i]["low"] < active_low <= close:
            emit(i, "sell_side_liquidity_sweep", "BULLISH", "market_structure", details={"level": active_low})
        if breakout and i-breakout[2] <= 3:
            failed = close < breakout[1] if breakout[0] == "up" else close > breakout[1]
            if failed:
                emit(i, "false_breakout", "BEARISH" if breakout[0] == "up" else "BULLISH",
                     "market_structure", details={"level": breakout[1]})
                breakout = None
        if i >= 19:
            window = bars[i-19:i+1]
            ceiling = max(row["high"] for row in window)
            floor = min(row["low"] for row in window)
            mean_range = sum(row["high"]-row["low"] for row in window)/len(window)
            if mean_range > 0 and ceiling-floor <= mean_range*3.5:
                emit(i, "consolidation_or_accumulation_proxy", "NEUTRAL", "market_structure",
                     strength=max(0, 1-(ceiling-floor)/(mean_range*3.5)),
                     details={"classification": "range-compression proxy; accumulation is not identifiable from OHLCV alone"})

    events.sort(key=lambda row: (row["index"], row["category"], row["name"]))
    return {"candles": len(bars), "events": events,
            "support": lows[-3:], "resistance": highs[-3:],
            "provenance": "Completed OHLCV only; swing points appear at confirmation time."}


def _aggregate_minutes(rows, minutes):
    grouped = defaultdict(list)
    for row in rows:
        stamp = row["timestamp"]
        bucket = stamp // (minutes*60) * (minutes*60)
        grouped[bucket].append(row)
    result = []
    for bucket in sorted(grouped):
        items = sorted(grouped[bucket], key=lambda x: x["timestamp"])
        expected = list(range(bucket, bucket+minutes*60, 60))
        if [row["timestamp"] for row in items] != expected:
            continue
        result.append({"timestamp": bucket, "open": items[0]["open"],
                       "high": max(row["high"] for row in items),
                       "low": min(row["low"] for row in items), "close": items[-1]["close"],
                       "volume": sum(row["volume"] for row in items)})
    return result


def load_verified_delta(timeframe):
    """Read the collector-labelled Delta archive; never merge with another venue/segment."""
    if timeframe not in TIMEFRAMES:
        raise ValueError("Unsupported timeframe")
    if not btc_historical.DELTA_DB.is_file():
        return [], {"available": False, "source": str(btc_historical.DELTA_DB), "reason": "archive unavailable"}
    try:
        uri = btc_historical.DELTA_DB.resolve().as_uri()+"?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as conn:
            conn.execute("PRAGMA query_only=ON")
            schema = {row[1] for row in conn.execute("PRAGMA table_info(candles)")}
            required = {"symbol", "resolution", "time", "open", "high", "low", "close", "volume"}
            if not required <= schema:
                return [], {"available": False, "reason": "archive schema mismatch"}
            if timeframe == "10m":
                raw = conn.execute("SELECT time,open,high,low,close,volume FROM candles WHERE symbol='BTCUSD' AND resolution='1m' ORDER BY time LIMIT ?", (MAX_ARCHIVE_ROWS,)).fetchall()
                rows = _normalise([dict(timestamp=int(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in raw])
                data = _aggregate_minutes(rows, 10)
                source_timeframe = "1m aggregated into 10m; complete UTC buckets only"
            else:
                raw = conn.execute("SELECT time,open,high,low,close,volume FROM candles WHERE symbol='BTCUSD' AND resolution=? ORDER BY time LIMIT ?", (timeframe, MAX_ARCHIVE_ROWS)).fetchall()
                data = _normalise([dict(timestamp=int(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in raw])
                source_timeframe = timeframe
    except (OSError, sqlite3.Error, ValueError, TypeError) as error:
        return [], {"available": False, "reason": type(error).__name__}
    unique_times = {row["timestamp"] for row in data}
    interval = INTERVAL_SECONDS[timeframe]
    gaps = sum(1 for left, right in zip(data, data[1:]) if right["timestamp"]-left["timestamp"] != interval)
    quality = {"available": bool(data), "source": str(btc_historical.DELTA_DB), "instrument": "BTCUSD",
               "venue": "Delta India collector label", "timeframe": timeframe,
               "source_timeframe": source_timeframe, "records": len(data), "unique_timestamps": len(unique_times),
               "duplicate_records_dropped": len(raw) - len({row[0] for row in raw}), "missing_intervals": gaps,
               "first_utc": datetime.fromtimestamp(data[0]["timestamp"], timezone.utc).isoformat() if data else None,
               "last_utc": datetime.fromtimestamp(data[-1]["timestamp"], timezone.utc).isoformat() if data else None}
    return data, quality


def _score(events, bars, costs_bps, interval, split=.7):
    directional = [event for event in events if event["direction"] in ("BULLISH", "BEARISH")]
    cutoff = int(len(bars)*split)
    train_outcomes = defaultdict(list)
    for event in directional:
        i = event["index"]
        if i + 1 < cutoff and bars[i+1]["timestamp"] - bars[i]["timestamp"] == interval:
            sign = 1 if event["direction"] == "BULLISH" else -1
            gross = sign*(bars[i+1]["close"]/bars[i+1]["open"]-1)*10000
            train_outcomes[event["name"]].append(gross > 0)
    rows = defaultdict(list)
    for event in directional:
        i = event["index"]
        if (i < cutoff or i+1 >= len(bars) or
                bars[i+1]["timestamp"] - bars[i]["timestamp"] != interval):
            continue
        sign = 1 if event["direction"] == "BULLISH" else -1
        gross = sign*(bars[i+1]["close"]/bars[i+1]["open"]-1)*10000
        rows[event["name"]].append({"gross_bps": gross, "net_bps": gross-costs_bps,
                                     "win": gross > 0, "trained_n": len(train_outcomes[event["name"]])})
    result = []
    for name, samples in sorted(rows.items()):
        nets = [row["net_bps"] for row in samples]
        gains, losses = sum(max(0, value) for value in nets), abs(sum(min(0, value) for value in nets))
        equity, peak, drawdown = 0.0, 0.0, 0.0
        for value in nets:
            equity += value
            peak = max(peak, equity)
            drawdown = max(drawdown, peak-equity)
        prior = train_outcomes[name]
        calibration = None
        if len(prior) >= 20:
            probability = sum(prior)/len(prior)
            observed = sum(row["win"] for row in samples)/len(samples)
            calibration = {"train_probability": probability, "holdout_observed": observed,
                           "brier": sum((probability-float(row["win"]))**2 for row in samples)/len(samples)}
        result.append({"pattern": name, "train_n": len(prior), "holdout_n": len(samples),
                       "win_rate": sum(row["win"] for row in samples)/len(samples),
                       "mean_gross_bps": sum(row["gross_bps"] for row in samples)/len(samples),
                       "mean_net_bps": sum(nets)/len(nets),
                       "profit_factor": gains/losses if losses else None,
                       "max_drawdown_bps": drawdown, "calibration": calibration,
                       "state": "insufficient_sample" if len(samples) < 30 else "exploratory_only"})
    return result


def evaluate(timeframe, costs_bps=DEFAULT_COST_BPS):
    bars, quality = load_verified_delta(timeframe)
    if not bars:
        return {"available": False, "timeframe": timeframe, "quality": quality,
                "patterns": [], "limitation": "No compatible verified archive records."}
    interval = INTERVAL_SECONDS[timeframe]
    boundaries = [0] + [i for i in range(1, len(bars))
                        if bars[i]["timestamp"] - bars[i-1]["timestamp"] != interval] + [len(bars)]
    events = [
        {**event, "index": start + event["index"]}
        for start, end in zip(boundaries, boundaries[1:])
        for event in detect(bars[start:end])["events"]
    ]
    patterns = _score(events, bars, float(costs_bps), interval)
    return {"available": True, "timeframe": timeframe, "quality": quality,
            "holdout_fraction": .3, "costs_bps_round_trip": float(costs_bps),
            "events_detected": len(events), "patterns": patterns,
            "limitations": "Exploratory next-candle open-to-close event study. Fixed 70/30 chronological split, no overlapping-position simulation, calibrated only from training events, and not a strategy qualification or trade recommendation."}


def current(conn, now=None, timeframes=TIMEFRAMES):
    import btc_ai_tools
    now = __import__("time").time() if now is None else now
    output = {}
    for timeframe, minutes in ((name, btc_ai_tools.TIMEFRAMES[name]) for name in timeframes):
        candles, quality = btc_ai_tools._bars(conn, minutes, 48, now)
        if candles:
            # Convert only complete UTC candle starts to the analyzer's normalized form.
            bars = [dict(timestamp=int(datetime.fromisoformat(row["timestamp_utc"]).timestamp()), **{k:row[k] for k in ("open","high","low","close","volume")}) for row in candles]
            start = next((i for i in range(len(bars)-1, 0, -1)
                          if bars[i]["timestamp"] - bars[i-1]["timestamp"] != minutes * 60), 0)
            result = detect(bars[start:])
            output[timeframe] = {"available": True, "candles": result["candles"],
                "patterns": result["events"][-30:], "support": result["support"], "resistance": result["resistance"],
                "quality": quality[0] if quality else {}, "provenance": result["provenance"]}
        else:
            output[timeframe] = {"available": False, "patterns": [], "reason": "Insufficient complete persisted candles"}
    return output


def flat_candle_diagnostic():
    """Return a reproducible observation using synthetic input and local compute."""
    bars = [dict(timestamp=i * 60, open=100, high=100, low=100, close=100, volume=0)
            for i in range(20)]
    try:
        detect(bars)
    except ZeroDivisionError:
        return "Twenty valid flat 1m candles raise ZeroDivisionError in pattern detection."
    return None
