"""Read-only, evidence-linked tools for bounded BTC research assessments."""
from datetime import datetime, timezone
import json
import hashlib
import math
import sqlite3
import time


TIMEFRAMES = {"1m": 1, "3m": 3, "5m": 5, "10m": 10, "15m": 15,
              "30m": 30, "1h": 60, "4h": 240, "1d": 1440}
MAX_TOOL_CALLS = 4
MAX_TOOL_RESULT = 12000


def _schema(name, description, properties):
    return {"type": "function", "name": name, "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(properties), "additionalProperties": False},
            "strict": True}


TOOLS = [
    _schema("get_live_btc_price", "Read the latest persisted BTC trade and ticker prices with source timestamps and freshness.", {}),
    _schema("get_market_snapshot", "Read the latest persisted Delta BTCUSD ticker and stream freshness.", {}),
    _schema("get_market_trades", "Read a bounded sample of recently persisted Delta BTCUSD public trades.", {
        "limit": {"type": "integer", "minimum": 1, "maximum": 50}}),
    _schema("get_order_book", "Read the persisted BTCUSD order book only when its sequence and checksum validation state is available.", {}),
    _schema("get_funding_rate", "Read the latest persisted Delta BTCUSD perpetual funding-rate event and freshness.", {}),
    _schema("get_open_interest", "Read the latest persisted BTCUSD open-interest observation and freshness.", {}),
    _schema("get_multi_timeframe_candles", "Read complete, contiguous candles aggregated from persisted Delta BTCUSD one-minute bars.", {
        "timeframe": {"type": "string", "enum": list(TIMEFRAMES)},
        "limit": {"type": "integer", "minimum": 5, "maximum": 48}}),
    _schema("get_technical_indicators", "Calculate EMA, RSI, ATR, VWAP and volume context from complete persisted BTC candles.", {
        "timeframe": {"type": "string", "enum": list(TIMEFRAMES)}}),
    _schema("search_personal_memory", "Search saved BTC direction forecasts and verified outcomes by horizon and outcome class.", {
        "kind": {"type": "string", "enum": ["all", "mistakes", "profitable", "losing"]},
        "horizon": {"type": "integer", "enum": [1, 5, 15, 30, 60]}}),
    _schema("get_previous_mistakes", "Read previously misclassified directional BTC forecasts, excluding NO TRADE decisions.", {
        "horizon": {"type": "integer", "enum": [1, 5, 15, 30, 60]}}),
    _schema("get_profitable_experiences", "Read BTC paper forecasts with positive modeled net results; not live fills.", {
        "horizon": {"type": "integer", "enum": [1, 5, 15, 30, 60]}}),
    _schema("get_losing_experiences", "Read BTC paper forecasts with negative modeled net results; not live fills.", {
        "horizon": {"type": "integer", "enum": [1, 5, 15, 30, 60]}}),
    _schema("get_open_paper_position", "Check for a durable open BTC paper position; reports unavailable if no lifecycle journal exists.", {}),
    _schema("get_data_quality", "Read current market storage freshness, missing-minute and conflict counts.", {}),
    _schema("get_agent_health", "Read BTC monitor and market-stream worker state without exposing internal error details.", {}),
    _schema("get_strategy_performance", "Read closed historical replay and persisted paper-position results with their limitations.", {}),
    _schema("search_historical_candles", "Search bounded archived BTC candles. BTCUSD Delta is collector-labelled; BTCUSDT candle venue is not recorded. Keep instruments separate.", {
        "instrument": {"type": "string", "enum": ["BTCUSD", "BTCUSDT"]},
        "timeframe": {"type": "string", "enum": sorted(TIMEFRAMES)},
        "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        "before_utc": {"type": "string"}}),
    _schema("search_historical_paper_trades", "Search one historical BTC ledger at a time; each source keeps its instrument and P&L meaning separate.", {
        "source": {"type": "string", "enum": ["pratik_trading", "agentdashboard", "gemini_delta"]},
        "side": {"type": "string", "enum": ["ALL", "LONG", "SHORT"]},
        "outcome": {"type": "string", "enum": ["ALL", "PROFIT", "LOSS"]},
        "limit": {"type": "integer", "minimum": 1, "maximum": 15}}),
    _schema("search_historical_predictions", "Search historical BTC signal and prediction records without treating them as verified trade outcomes.", {
        "source": {"type": "string", "enum": ["krishna_ai_trader", "agentdashboard"]},
        "side": {"type": "string", "enum": ["ALL", "LONG", "SHORT"]},
        "limit": {"type": "integer", "minimum": 1, "maximum": 10}}),
    _schema("search_legacy_project_predictions", "Inspect bounded BTC/USDT predictions from a previous Jarvej project. Its old outcomes were randomized/synthetic and are never verified labels or P&L.", {
        "side": {"type": "string", "enum": ["ALL", "BUY", "SELL", "HOLD"]},
        "limit": {"type": "integer", "minimum": 1, "maximum": 10}}),
    _schema("search_trade_postmortems", "Read bounded historical BTC trade post-mortems; narratives are not verified causal labels.", {
        "limit": {"type": "integer", "minimum": 1, "maximum": 10}}),
    _schema("search_failure_patterns", "Read recorded BTC failure patterns with sample-size limitations; stored patterns are not proof a strategy was rejected or improved.", {
        "limit": {"type": "integer", "minimum": 1, "maximum": 25}}),
    _schema("search_rejected_strategies", "Check the historical source for a dedicated rejected-strategy registry; return unavailable rather than treating failure notes as strategy trials.", {
        "limit": {"type": "integer", "minimum": 1, "maximum": 25}}),
    _schema("search_historical_market_data", "Search recorded BTCUSDT Binance market series or separate BTCUSD Delta ticker, funding, open-interest, and order-book archives; unavailable data is explicit.", {
        "series": {"type": "string", "enum": ["funding_rate", "open_interest", "liquidations", "delta_open_interest", "delta_funding_rate", "delta_ticker", "delta_orderbook"]},
        "limit": {"type": "integer", "minimum": 1, "maximum": 30}}),
    _schema("search_historical_memory", "Retrieve a few relevant BTC lessons from the existing local Jarvis archive; not a source of verified market labels.", {
        "query": {"type": "string"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 5}}),
    _schema("get_historical_data_catalog", "Inspect counts, time ranges, provenance and quarantine status across existing BTC knowledge sources; does not copy data.", {}),
]
_TOOL_MAP = {item["name"]: item for item in TOOLS}


def initialize(conn):
    import btc_paper_positions

    conn.execute("""CREATE TABLE IF NOT EXISTS btc_ai_tool_calls(
        id INTEGER PRIMARY KEY, assessment_candle INTEGER NOT NULL, call_id TEXT NOT NULL UNIQUE,
        tool_name TEXT NOT NULL, arguments TEXT NOT NULL, result TEXT NOT NULL,
        evidence_refs TEXT NOT NULL, created_at_utc REAL NOT NULL
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS btc_ai_tool_calls_candle ON btc_ai_tool_calls(assessment_candle,id)")
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_ai_assessment_requests(
        request_id TEXT PRIMARY KEY, assessment_candle INTEGER NOT NULL, model TEXT,
        input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL, cached_tokens INTEGER NOT NULL,
        usd REAL NOT NULL, created_at_utc REAL NOT NULL
    )""")
    btc_paper_positions.initialize(conn)


def _table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _bars(conn, minutes, limit, now):
    if not _table(conn, "btc_minute_bars"):
        return [], []
    end = int(now // (minutes * 60)) * minutes * 60
    start = end - minutes * 60 * (limit + 2)
    conflicts = set()
    if _table(conn, "btc_minute_conflicts"):
        conflicts = {r[0] for r in conn.execute("SELECT t FROM btc_minute_conflicts WHERE t>=? AND t<?", (start, end))}
    rows = conn.execute("SELECT t,o,h,l,c,v FROM btc_minute_bars WHERE t>=? AND t<? ORDER BY t", (start, end)).fetchall()
    minute = {}
    for row in rows:
        try:
            stamp = int(row[0])
            values = tuple(float(x) for x in row[1:])
        except (TypeError, ValueError, OverflowError):
            continue
        o, high, low, close, volume = values
        if (stamp % 60 == 0 and all(math.isfinite(x) for x in values) and
                0 < low <= min(o, close) <= max(o, close) <= high and volume >= 0):
            minute[stamp] = values
    output, excluded = [], 0
    first = end - minutes * 60 * (limit + 1)
    for bucket in range(first, end, minutes * 60):
        stamps = range(bucket, bucket + minutes * 60, 60)
        if any(t not in minute or t in conflicts for t in stamps):
            excluded += 1
            continue
        values = [minute[t] for t in stamps]
        output.append({"timestamp_utc": datetime.fromtimestamp(bucket, timezone.utc).isoformat(),
                       "open": values[0][0], "high": max(v[1] for v in values),
                       "low": min(v[2] for v in values), "close": values[-1][3],
                       "volume": sum(v[4] for v in values)})
    selected = output[-limit:]
    latest_start = int(datetime.fromisoformat(selected[-1]["timestamp_utc"]).timestamp()) if selected else None
    age = max(0, now - (latest_start + minutes * 60)) if latest_start is not None else None
    return selected, [{"excluded_incomplete_or_conflicted_buckets": excluded,
                       "source_start_utc": start, "closed_through_utc": end,
                       "latest_closed_at_utc": latest_start + minutes * 60 if latest_start is not None else None,
                       "age_seconds": age,
                       "freshness": "fresh" if age is not None and age <= max(120, minutes * 120) else "stale"}]


def _indicators(candles):
    if len(candles) < 15:
        return {"available": False, "reason": "Fewer than 15 contiguous completed candles."}
    closes = [r["close"] for r in candles]
    def ema(period):
        alpha = 2 / (period + 1)
        value = closes[0]
        for close in closes[1:]:
            value = alpha * close + (1 - alpha) * value
        return value
    changes = [closes[i] - closes[i-1] for i in range(1, len(closes))]
    gains = [max(x, 0) for x in changes[-14:]]
    losses = [max(-x, 0) for x in changes[-14:]]
    avg_gain, avg_loss = sum(gains) / 14, sum(losses) / 14
    rsi = 100 if avg_loss == 0 and avg_gain else 50 if avg_loss == avg_gain == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    true_ranges = []
    for i in range(1, len(candles)):
        current, prior = candles[i], closes[i-1]
        true_ranges.append(max(current["high"] - current["low"], abs(current["high"] - prior), abs(current["low"] - prior)))
    recent = candles[-20:]
    volume = sum(r["volume"] for r in recent)
    vwap = sum((r["high"] + r["low"] + r["close"]) / 3 * r["volume"] for r in recent) / volume if volume else None
    return {"available": True, "sample": len(candles), "close": closes[-1],
            "ema_12": ema(12), "ema_26": ema(26), "rsi_14": rsi,
            "atr_14": sum(true_ranges[-14:]) / min(14, len(true_ranges)),
            "vwap_20": vwap, "volume_20": volume,
            "method": "EMA initialized at first sample; simple 14-period RSI and ATR; typical-price volume VWAP."}


def _latest_event(conn, channel, field, instrument="BTCUSD"):
    if not _table(conn, "btc_market_events"):
        return None
    return conn.execute(f"""SELECT event_id,exchange_time_us,received_at_utc_us,{field}
        FROM btc_market_events WHERE channel=? AND instrument=? AND {field} IS NOT NULL
        ORDER BY received_at_utc_us DESC LIMIT 1""", (channel, instrument)).fetchone()


def _age(received_us, now):
    seconds = now - received_us / 1e6
    return {"age_seconds": max(0, seconds), "freshness": "fresh" if 0 <= seconds <= 30 else "stale"}


def _memory(conn, kind, horizon):
    if not _table(conn, "btc_learning_predictions"):
        return {"available": False, "reason": "No saved prediction memory."}, []
    cols = {r[1] for r in conn.execute("PRAGMA table_info(btc_learning_predictions)")}
    if not {"action", "model_version"} <= cols:
        return {"available": False, "reason": "Prediction journal lacks decision version fields."}, []
    if not _table(conn, "btc_prediction_outcomes"):
        outcome_hash = "NULL"
        join = ""
    else:
        outcome_hash = "o.market_evidence_sha256"
        join = "LEFT JOIN btc_prediction_outcomes o ON o.run=p.run AND o.candle=p.candle AND o.horizon=p.horizon"
    filters = ["p.horizon=?", "p.actual IS NOT NULL"]
    params = [horizon]
    if kind == "mistakes":
        filters.append("((p.action='LONG' AND p.actual=0) OR (p.action='SHORT' AND p.actual=1))")
    elif kind == "profitable":
        filters.append("p.action IN ('LONG','SHORT') AND p.realized_bps>0")
    elif kind == "losing":
        filters.append("p.action IN ('LONG','SHORT') AND p.realized_bps<0")
    elif kind != "all":
        raise ValueError("Unknown personal-memory category")
    rows = conn.execute(f"""SELECT p.run,p.candle,p.horizon,p.probability,p.actual,p.realized_bps,
        p.action,p.model_version,{outcome_hash},count(*) OVER()
        FROM btc_learning_predictions p {join}
        WHERE {' AND '.join(filters)} ORDER BY p.candle DESC LIMIT 200""", params).fetchall()
    selected = []
    for r in rows:
        action = r[6]
        selected.append({"run": r[0], "candle_utc": datetime.fromtimestamp(r[1], timezone.utc).isoformat(),
                         "horizon_minutes": r[2], "probability_up": r[3], "observed_up": bool(r[4]),
                         "net_bps": r[5], "action": action, "model_version": r[7],
                         "evidence_sha256": r[8]})
        if len(selected) == 10:
            break
    total = rows[0][9] if rows else 0
    return {"kind": kind, "horizon": horizon, "matching_records": total, "records": selected,
            "limitation": "Historical simulated labels and modeled costs, not live fills."}, [
                r["evidence_sha256"] for r in selected if r["evidence_sha256"]]


def execute(conn, name, args, now=None):
    now = time.time() if now is None else now
    if name not in _TOOL_MAP or not isinstance(args, dict):
        raise ValueError("Unknown research tool or invalid arguments")
    if name in {"search_historical_candles", "search_historical_paper_trades",
                "search_historical_predictions",
                "search_legacy_project_predictions",
                "search_trade_postmortems", "search_failure_patterns", "search_rejected_strategies",
                "search_historical_market_data", "search_historical_memory",
                "get_historical_data_catalog"}:
        import btc_historical

        if name == "search_historical_candles":
            return btc_historical.search_candles(**args)
        if name == "search_historical_paper_trades":
            return btc_historical.search_paper_trades(**args)
        if name == "search_historical_predictions":
            return btc_historical.search_predictions(**args)
        if name == "search_legacy_project_predictions":
            return btc_historical.search_legacy_project_predictions(**args)
        if name == "search_trade_postmortems":
            return btc_historical.search_postmortems(**args)
        if name == "search_failure_patterns":
            return btc_historical.search_failure_patterns(**args)
        if name == "search_rejected_strategies":
            return btc_historical.search_rejected_strategies(**args)
        if name == "search_historical_market_data":
            return btc_historical.search_market_series(**args)
        if name == "get_historical_data_catalog":
            catalog = btc_historical.catalog(conn)
            return catalog, [f"historical_source:{item['source']}" for item in catalog["sources"]]
        return btc_historical.search_memory(**args)
    if name == "get_market_snapshot":
        if not _table(conn, "btc_market_events"):
            return {"available": False, "reason": "Persistent market stream has not initialized."}, []
        row = conn.execute("""SELECT event_id,channel,instrument,exchange_time_us,received_at_utc_us,
            last_price,mark_price,index_price,bid_price,ask_price,spread,funding_rate,open_interest
            FROM btc_market_events WHERE channel='ticker' AND instrument='BTCUSD'
            ORDER BY received_at_utc_us DESC LIMIT 1""").fetchone()
        if not row:
            return {"available": False, "reason": "No persisted BTCUSD ticker event."}, []
        result = dict(zip(("event_id", "channel", "instrument", "exchange_time_us", "received_at_utc_us",
                          "last_price", "mark_price", "index_price", "bid_price", "ask_price", "spread",
                          "funding_rate", "open_interest"), row))
        mark = _latest_event(conn, "mark_price", "mark_price", "MARK:BTCUSD")
        if mark:
            result["mark_price"] = mark[3]
            result["mark_event_id"] = mark[0]
            result["mark_exchange_time_us"] = mark[1]
            result["mark"] = _age(mark[2], now)
        else:
            result["mark"] = _age(result["received_at_utc_us"], now)
        age = now - result["received_at_utc_us"] / 1e6
        result.update(age_seconds=max(0, age), freshness="fresh" if 0 <= age <= 30 else "stale")
        return result, [row[0], *([mark[0]] if mark else [])]
    if name == "get_live_btc_price":
        trade = _latest_event(conn, "trades", "last_price")
        mark = _latest_event(conn, "mark_price", "mark_price", "MARK:BTCUSD")
        ticker = _latest_event(conn, "ticker", "mark_price")
        reference = mark or ticker
        if not trade and not reference:
            return {"available": False, "reason": "No persisted BTC trade or ticker event."}, []
        result = {"trade_price": trade[3] if trade else None,
                  "trade_exchange_time_us": trade[1] if trade else None,
                  "trade_event_id": trade[0] if trade else None,
                  "trade": _age(trade[2], now) if trade else None,
                  "mark_price": reference[3] if reference else None,
                  "mark_exchange_time_us": reference[1] if reference else None,
                  "mark_event_id": reference[0] if reference else None,
                  "mark": _age(reference[2], now) if reference else None}
        return result, [row[0] for row in (trade, reference) if row]
    if name == "get_market_trades":
        if not _table(conn, "btc_market_events"):
            return {"available": False, "reason": "Persistent market stream has not initialized."}, []
        rows = conn.execute("""SELECT event_id,exchange_time_us,received_at_utc_us,last_price,trade_size,buyer_role
            FROM btc_market_events WHERE channel='trades' AND instrument='BTCUSD'
            ORDER BY received_at_utc_us DESC LIMIT ?""", (args["limit"],)).fetchall()
        return {"trades": [{"event_id": r[0], "exchange_time_us": r[1],
                             "received_at_utc_us": r[2], "price": r[3], "size": r[4], "buyer_role": r[5],
                             **_age(r[2], now)} for r in rows]}, [r[0] for r in rows]
    if name == "get_order_book":
        if not _table(conn, "btc_market_orderbook_state"):
            return {"available": False, "reason": "No persisted order-book state."}, []
        row = conn.execute("""SELECT sequence,asks_json,bids_json,checksum,valid,reason,updated_at_utc
            FROM btc_market_orderbook_state WHERE instrument='BTCUSD'""").fetchone()
        if not row:
            return {"available": False, "reason": "No BTCUSD order-book snapshot has been persisted."}, []
        age = max(0, now-row[6])
        asks = sorted(json.loads(row[1]).items(), key=lambda item: float(item[0]))[:10]
        bids = sorted(json.loads(row[2]).items(), key=lambda item: float(item[0]), reverse=True)[:10]
        return {"sequence": row[0], "asks": asks, "bids": bids, "checksum": row[3],
                "valid": bool(row[4]), "reason": row[5], "age_seconds": age,
                "freshness": "fresh" if age <= 30 else "stale"}, [f"BTCUSD:ob_updates:{row[0]}"]
    if name in ("get_funding_rate", "get_open_interest"):
        channel, field = ("funding_rate", "funding_rate") if name == "get_funding_rate" else ("ticker", "open_interest")
        row = _latest_event(conn, channel, field)
        if not row:
            return {"available": False, "reason": f"No persisted {field.replace('_', ' ')} observation."}, []
        result = {"value": row[3], "exchange_time_us": row[1], "event_id": row[0], **_age(row[2], now)}
        if name == "get_funding_rate" and _table(conn, "btc_market_events"):
            payload = conn.execute("SELECT payload FROM btc_market_events WHERE event_id=?", (row[0],)).fetchone()
            if payload:
                raw = json.loads(payload[0])
                result.update(funding_interval_seconds=raw.get("fi"), next_funding_realization_us=raw.get("nfr"))
        return result, [row[0]]
    if name in ("get_multi_timeframe_candles", "get_technical_indicators"):
        timeframe = args["timeframe"]
        if timeframe not in TIMEFRAMES:
            raise ValueError("Unsupported timeframe")
        limit = args.get("limit", 30)
        if name == "get_technical_indicators":
            limit = 40
        if type(limit) is not int or not 5 <= limit <= 48:
            raise ValueError("Candle limit must be 5..48")
        candles, quality = _bars(conn, TIMEFRAMES[timeframe], limit, now)
        if name == "get_technical_indicators":
            return {"timeframe": timeframe, **_indicators(candles), "quality": quality}, [r["timestamp_utc"] for r in candles[-15:]]
        return {"timeframe": timeframe, "candles": candles, "quality": quality}, [r["timestamp_utc"] for r in candles]
    if name in ("search_personal_memory", "get_previous_mistakes", "get_profitable_experiences", "get_losing_experiences"):
        kind = args.get("kind") if name == "search_personal_memory" else {
            "get_previous_mistakes": "mistakes", "get_profitable_experiences": "profitable",
            "get_losing_experiences": "losing"}[name]
        return _memory(conn, kind, args["horizon"])
    if name == "get_open_paper_position":
        if not _table(conn, "btc_paper_positions"):
            return {"available": False, "state": "unavailable",
                    "reason": "The durable paper-position journal is not initialized."}, []
        import btc_paper_positions
        position = btc_paper_positions.current(conn)
        health = conn.execute("SELECT state,last_success_utc,last_error_utc,error FROM btc_paper_position_health WHERE id=1").fetchone()
        health_summary = (dict(zip(("state", "last_success_utc", "last_error_utc", "error_type"),
                                   (health[0], health[1], health[2], "present" if health[3] else None)))
                          if health else {"state": "unavailable"})
        monitoring = btc_paper_positions.monitoring_status(conn, now)
        if position is None:
            return {"available": True, "state": "no_open_position", "position": None,
                    "journal_health": health_summary, "monitoring": monitoring}, (
                        [monitoring["latest_trade"]["event_id"]] if monitoring.get("latest_trade") else [])
        references = [position["position_id"], *[event["market_event_id"] for event in position["events"]
                                                 if event["market_event_id"]],
                      *([monitoring["latest_trade"]["event_id"]] if monitoring.get("latest_trade") else [])]
        return {"available": True, "state": position["state"], "position": position,
                "journal_health": health_summary,
                "monitoring": monitoring,
                "limitation": "Modeled paper state only; never an exchange position or fill."}, list(dict.fromkeys(references))
    if name == "get_agent_health":
        result = {"checked_at_utc": datetime.fromtimestamp(now, timezone.utc).isoformat()}
        if _table(conn, "btc_specialist"):
            row = conn.execute("SELECT state,monitoring,updated,due,error FROM btc_specialist WHERE id=1").fetchone()
            if row:
                result["btc_specialist"] = {"state": row[0], "monitoring": bool(row[1]),
                    "updated_at_utc": row[2], "due_utc": row[3], "error_type": "present" if row[4] else None,
                    "age_seconds": max(0, now-row[2])}
        if _table(conn, "btc_market_stream_health"):
            row = conn.execute("SELECT state,updated_at_utc,last_event_received_utc,error FROM btc_market_stream_health WHERE id=1").fetchone()
            if row:
                result["market_stream"] = {"state": row[0], "updated_at_utc": row[1],
                    "last_event_received_utc": row[2], "error_type": "present" if row[3] else None,
                    "age_seconds": max(0, now-row[1])}
        if _table(conn, "btc_paper_position_health"):
            row = conn.execute("SELECT state,last_success_utc,last_error_utc,error FROM btc_paper_position_health WHERE id=1").fetchone()
            if row:
                result["paper_position_journal"] = {"state": row[0], "last_success_utc": row[1],
                    "last_error_utc": row[2], "error_type": "present" if row[3] else None}
        return result, []
    if name == "get_data_quality":
        result = {"available": True, "now_utc": datetime.fromtimestamp(now, timezone.utc).isoformat()}
        if _table(conn, "btc_market_stream_health"):
            health = conn.execute("SELECT state,last_event_received_utc,persisted_events,duplicate_events,reconnects,queue_depth,error FROM btc_market_stream_health WHERE id=1").fetchone()
            if health:
                result["stream"] = dict(zip(("state", "last_event_received_utc", "persisted_events", "duplicate_events", "reconnects", "queue_depth", "error"), health))
        if _table(conn, "btc_minute_bars"):
            latest = conn.execute("SELECT max(t) FROM btc_minute_bars").fetchone()[0]
            result["latest_minute"] = latest
            age = max(0, now - (latest + 60)) if latest is not None else None
            result["minute_freshness"] = {"age_seconds": age,
                                          "state": "fresh" if age is not None and age <= 120 else "stale"}
            if _table(conn, "btc_minute_missing"):
                result["unresolved_missing_minutes"] = conn.execute("SELECT count(*) FROM btc_minute_missing WHERE resolved_at_utc IS NULL").fetchone()[0]
            if _table(conn, "btc_minute_conflicts"):
                result["conflicted_minutes"] = conn.execute("SELECT count(*) FROM btc_minute_conflicts").fetchone()[0]
        return result, []
    if name == "get_strategy_performance":
        has_ledger = _table(conn, "btc_paper_ledger")
        has_positions = _table(conn, "btc_paper_positions")
        if not has_ledger and not has_positions:
            return {"available": False, "reason": "No closed paper ledger."}, []
        all_records = ([json.loads(row[0]) for row in conn.execute("SELECT evidence FROM btc_paper_ledger")]
                       if has_ledger else [])
        replay_recent = []
        if has_ledger:
            for raw, in conn.execute("SELECT evidence FROM btc_paper_ledger ORDER BY signal DESC LIMIT 100"):
                item = json.loads(raw)
                replay_recent.append({"strategy": item.get("strategy"), "side": item.get("side"),
                    "gross_bps": item.get("gross_bps"), "modeled_net_bps": item.get("net_bps"),
                    "reason": item.get("reason"), "source_version": item.get("source_version")})
        lifecycle_rows = (conn.execute("""SELECT decision_id,side,strategy_version,model_version,exit_at_utc,
            exit_reason,gross_return_bps,net_return_bps FROM btc_paper_positions
            WHERE state='POSITION_CLOSED' ORDER BY exit_at_utc DESC LIMIT 100""").fetchall()
            if has_positions else [])
        lifecycle_totals = (conn.execute("""SELECT count(*),sum(net_return_bps) FROM btc_paper_positions
            WHERE state='POSITION_CLOSED'""").fetchone() if has_positions else (0, None))
        lifecycle = [{"decision_id": row[0], "side": row[1], "strategy_version": row[2],
            "model_version": row[3], "exit_at_utc": row[4], "reason": row[5],
            "gross_bps": row[6], "modeled_net_bps": row[7]} for row in lifecycle_rows]
        result = {"replay_closed_trades": len(all_records),
            "replay_net_bps_by_cost_case": [sum(r["net_bps"][i] for r in all_records if len(r.get("net_bps", [])) > i)
                for i in range(max((len(r.get("net_bps", [])) for r in all_records), default=0))],
            "replay_recent": replay_recent, "lifecycle_closed_trades": lifecycle_totals[0],
            "lifecycle_net_bps": lifecycle_totals[1] or 0,
            "lifecycle_recent": lifecycle,
            "limitation": "Replay and lifecycle results use modeled costs and observed public prices, not exchange fills or cash P&L; no strategy is qualified."}
        refs = [r.get("id") for r in all_records[-100:] if r.get("id")]
        refs.extend(r[0] for r in lifecycle_rows)
        return result, refs
    raise ValueError("Tool is not available")


def validate_args(name, args):
    if name not in _TOOL_MAP or not isinstance(args, dict):
        raise ValueError("Unknown tool or invalid arguments")
    schema = _TOOL_MAP[name]["parameters"]["properties"]
    if set(args) != set(schema):
        raise ValueError("Tool arguments do not match the declared schema")
    for key, rule in schema.items():
        value = args[key]
        if "enum" in rule and value not in rule["enum"]:
            raise ValueError("Tool argument outside its allowed values")
        if rule.get("type") == "integer":
            if type(value) is not int or value < rule.get("minimum", value) or value > rule.get("maximum", value):
                raise ValueError("Tool integer argument outside its allowed range")
    return args


def run_advisory(conn, gateway, instructions, initial_payload, text_format, assessment_candle):
    """Bound model-selected read-only calls; persist each evidence result before continuing."""
    initialize(conn)
    payload = initial_payload if isinstance(initial_payload, list) else [{"role": "user", "content": initial_payload}]
    response = gateway.model_request(instructions=instructions, payload=payload,
                                     tools=TOOLS, text_format=text_format)
    conversation = list(payload)
    def collect_usage(item):
        tokens = getattr(item, "usage", None)
        if not tokens:
            return
        cached = getattr(getattr(tokens, "input_tokens_details", None), "cached_tokens", 0) or 0
        input_rate, output_rate, cached_rate = gateway.rates()
        request_id = getattr(item, "id", None)
        if request_id:
            cost = ((tokens.input_tokens-cached)*input_rate + tokens.output_tokens*output_rate + cached*cached_rate)/1e6
            conn.execute("""INSERT OR IGNORE INTO btc_ai_assessment_requests
                VALUES (?,?,?,?,?,?,?,?)""", (request_id, assessment_candle, getattr(item, "model", None),
                    tokens.input_tokens, tokens.output_tokens, cached, cost, time.time()))
            conn.commit()
    collect_usage(response)
    calls_used = 0
    while True:
        calls = [item for item in response.output if item.type == "function_call"]
        if not calls:
            return response, usage_for(conn, assessment_candle)
        next_input = [item.model_dump(exclude_none=True) for item in response.output]
        conversation.extend(next_input)
        for call in calls:
            if calls_used >= MAX_TOOL_CALLS:
                result = {"error": "Per-assessment read-only tool-call limit reached."}
                name, args = str(call.name), {}
                refs = []
            else:
                name = call.name
                args = {}
                try:
                    args = validate_args(name, json.loads(call.arguments))
                    result, refs = execute(conn, name, args)
                except (KeyError, TypeError, ValueError, sqlite3.Error) as error:
                    result, refs = {"error": type(error).__name__}, []
                calls_used += 1
            serialized = json.dumps(result, separators=(",", ":"), allow_nan=False)[:MAX_TOOL_RESULT]
            if len(serialized) >= MAX_TOOL_RESULT:
                serialized = json.dumps({"truncated": True, "sha256": hashlib.sha256(serialized.encode()).hexdigest(),
                                         "reason": "Tool result exceeded the per-call output limit."})
            conn.execute("""INSERT OR IGNORE INTO btc_ai_tool_calls
                (assessment_candle,call_id,tool_name,arguments,result,evidence_refs,created_at_utc)
                VALUES (?,?,?,?,?,?,?)""",
                         (assessment_candle, call.call_id, name[:80], json.dumps(args, separators=(",", ":")),
                          serialized, json.dumps(refs, separators=(",", ":")), time.time()))
            conn.commit()
            conversation.append({"type": "function_call_output", "call_id": call.call_id, "output": serialized})
        response = gateway.model_request(instructions=instructions, payload=conversation,
                                         tools=None if calls_used >= MAX_TOOL_CALLS else TOOLS,
                                         text_format=text_format)
        collect_usage(response)


def usage_for(conn, assessment_candle):
    rows = conn.execute("""SELECT request_id,model,input_tokens,output_tokens,cached_tokens,usd
        FROM btc_ai_assessment_requests WHERE assessment_candle=? ORDER BY created_at_utc""",
                        (assessment_candle,)).fetchall()
    return {"requests": len(rows), "input": sum(r[2] for r in rows), "output": sum(r[3] for r in rows),
            "cached": sum(r[4] for r in rows), "usd": sum(r[5] for r in rows),
            "model": rows[-1][1] if rows else None, "request_ids": [r[0] for r in rows]}
