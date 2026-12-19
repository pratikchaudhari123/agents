"""Bounded read-only access to verified local BTC history sources."""
from contextlib import closing
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3


TIMEFRAMES = {"1m", "3m", "5m", "10m", "15m", "30m", "1h", "4h", "1d"}
MAX_LIMIT = 50
DELTA_DB = Path.home() / "Desktop/BTC_TRADING_DATA/data/btc_market.db"
BTC_AI_DB = Path.home() / "Desktop/BTC_AI_SYSTEM/data/btc_market.db"
MEMORY_DB = Path.home() / "krishna-jarvis-sandbox/data/krishna_jarvis.db"
GEMINI_MEMORY_DB = Path.home() / ".gemini/antigravity/scratch/krishna-jarvis/data/krishna_jarvis.db"
ARENA_CSV = Path.home() / "Desktop/pratik last hope/agent-dashboard/trading/backups/all_arena_trades_20261016_162700.csv"
JARVEJ_ARCHIVE_DATA = Path.home() / "Downloads/jarvej-ai-trading-platform/data"
PG_DATABASES = {"pratik_trading", "agentdashboard", "krishna_ai_trader", "trading_platform"}
MAX_ARCHIVE_FILE_BYTES = 64 * 1024 * 1024


def _pg_connect(database=None):
    import psycopg

    database = database or os.getenv("JARVIS_BTC_HISTORY_PGDATABASE", "pratik_trading")
    if database not in PG_DATABASES:
        raise ValueError("Historical database is not allowlisted")
    return psycopg.connect(
        host=os.getenv("JARVIS_BTC_HISTORY_PGHOST", "127.0.0.1"),
        port=int(os.getenv("JARVIS_BTC_HISTORY_PGPORT", "5432")),
        dbname=database,
        connect_timeout=2,
        options="-c default_transaction_read_only=on -c statement_timeout=2500",
    )


def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else value


def _value(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _redact(text):
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{20,}\b", "[REDACTED_API_KEY]", str(text or ""))
    return re.sub(r"(?i)\b(api[_ -]?key|secret|token|password)\s*[:=]\s*[\"']?[^\s,;\"']{8,}",
                  r"\1=[REDACTED]", text)


def _stored_exit_level_check(row):
    status = str(row.get("status") or "").upper()
    direction = str(row.get("direction") or row.get("source_direction") or "").upper()
    levels = {
        "SL": ("stop_loss", "stop_loss"),
        "CLOSED_SL": ("stop_loss", "stop_loss"),
        "CLOSED_STOP_LOSS": ("stop_loss", "stop_loss"),
        "TP1": ("take_profit_1", "take_profit_1"),
        "CLOSED_TP1": ("take_profit_1", "take_profit_1"),
        "TP2": ("take_profit_2", "take_profit_2"),
        "CLOSED_TP2": ("take_profit_2", "take_profit_2"),
        "CLOSED_TP2_FULL_TARGET": ("take_profit_2", "take_profit_2"),
    }
    selected = levels.get(status)
    row["stored_exit_level_check"] = selected[0] if selected else None
    row["stored_exit_level_consistent"] = None
    if not selected or direction not in ("LONG", "SHORT", "BUY", "SELL"):
        return
    exit_price, level = row.get("exit_price"), row.get(selected[1])
    try:
        exit_price, level = float(exit_price), float(level)
    except (TypeError, ValueError, OverflowError):
        return
    is_long = direction in ("LONG", "BUY")
    if selected[0] == "stop_loss":
        row["stored_exit_level_consistent"] = exit_price <= level if is_long else exit_price >= level
    else:
        row["stored_exit_level_consistent"] = exit_price >= level if is_long else exit_price <= level


def _dict_rows(cursor, rows):
    names = [column.name for column in cursor.description]
    return [{name: _value(value) for name, value in zip(names, row)} for row in rows]


def _failure(source, error):
    return {"available": False, "source": source,
            "reason": "Historical source unavailable: " + type(error).__name__}, []


def _archive_rows(filename):
    path = JARVEJ_ARCHIVE_DATA / filename
    if not path.is_file():
        return None, "not found"
    if path.stat().st_size > MAX_ARCHIVE_FILE_BYTES:
        return None, "file exceeds the bounded read size"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        return None, type(error).__name__
    if isinstance(value, list):
        rows = value
    elif isinstance(value, dict) and isinstance(value.get("records"), list):
        rows = value["records"]
    else:
        return None, "unsupported JSON archive shape"
    return [row for row in rows if isinstance(row, dict)], None


def _epoch(value):
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value / 1000 if value > 100_000_000_000 else value
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc).timestamp()
    except ValueError:
        return None


def _archive_jsonl_summary(filename, *, time_keys, symbol_keys=()):
    path = JARVEJ_ARCHIVE_DATA / filename
    if not path.is_file():
        return {"status": "not found"}
    if path.stat().st_size > MAX_ARCHIVE_FILE_BYTES:
        return {"status": "file exceeds the bounded scan size"}
    count = malformed = 0
    symbols = Counter()
    times = []
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    malformed += 1
                    continue
                if not isinstance(row, dict):
                    malformed += 1
                    continue
                count += 1
                for key in symbol_keys:
                    if row.get(key):
                        symbols[str(row[key])] += 1
                        break
                for key in time_keys:
                    if key in row and (stamp := _epoch(row[key])) is not None:
                        times.append(stamp)
                        break
    except (OSError, UnicodeError) as error:
        return {"status": "unavailable", "error_type": type(error).__name__}
    return {"status": "read-only archive", "records": count, "malformed_lines": malformed,
            "symbols": dict(sorted(symbols.items())),
            "first_utc": datetime.fromtimestamp(min(times), timezone.utc).isoformat() if times else None,
            "last_utc": datetime.fromtimestamp(max(times), timezone.utc).isoformat() if times else None}


def _legacy_project_archive_catalog():
    source = "Downloads/jarvej-ai-trading-platform/data"
    signals, signal_error = _archive_rows("signals.json")
    outcomes, outcome_error = _archive_rows("outcomes.json")
    feedback, feedback_error = _archive_rows("feedback.json")
    reports, report_error = _archive_rows("learning_reports.json")
    result = {"source": source, "status": "read-only legacy project archive; not a current-agent ledger"}
    if signals is not None:
        ids = [str(row.get("id")) for row in signals if row.get("id") is not None]
        stamps = [stamp for row in signals if (stamp := _epoch(row.get("timestamp"))) is not None]
        result["signals"] = {"rows": len(signals), "unique_ids": len(set(ids)),
            "evaluated_true": sum(row.get("evaluated") is True for row in signals),
            "evaluated_false": sum(row.get("evaluated") is False for row in signals),
            "symbols": dict(sorted(Counter(str(row.get("symbol")) for row in signals if row.get("symbol")).items())),
            "sides": dict(sorted(Counter(str(row.get("side")) for row in signals if row.get("side")).items())),
            "first_utc": datetime.fromtimestamp(min(stamps), timezone.utc).isoformat() if stamps else None,
            "last_utc": datetime.fromtimestamp(max(stamps), timezone.utc).isoformat() if stamps else None}
    else:
        result["signals"] = {"status": signal_error}
    if outcomes is not None:
        ids = [str(row.get("id")) for row in outcomes if row.get("id") is not None]
        references = [str(row.get("signalId")) for row in outcomes if row.get("signalId") is not None]
        signal_ids = {str(row.get("id")) for row in (signals or []) if row.get("id") is not None}
        result["outcomes"] = {"rows": len(outcomes), "unique_ids": len(set(ids)),
            "linked_to_signal": sum(ref in signal_ids for ref in references),
            "orphan_signal_refs": sum(ref not in signal_ids for ref in references),
            "direction_correct_labels": dict(sorted(Counter(str(row.get("directionCorrect"))
                for row in outcomes if "directionCorrect" in row).items())),
            "prediction_sides": dict(sorted(Counter(str(row.get("predictionSide"))
                for row in outcomes if row.get("predictionSide")).items())),
            "label_quality": "QUARANTINED: archived validator uses Math.random() and synthetic prices for BUY/SELL; HOLD is assigned an unchanged synthetic outcome",
            "eligible_for_training_or_pnl": False}
    else:
        result["outcomes"] = {"status": outcome_error, "eligible_for_training_or_pnl": False}
    if feedback is not None:
        result["feedback"] = {"rows": len(feedback),
            "statuses": dict(sorted(Counter(str(row.get("status")) for row in feedback if row.get("status")).items())),
            "target_hit_types": dict(sorted(Counter(str(row.get("targetHitType")) for row in feedback
                if row.get("targetHitType")).items())),
            "label_quality": "inherits the synthetic, randomized legacy outcome validator; not verified trade P&L"}
    else:
        result["feedback"] = {"status": feedback_error}
    if reports is not None:
        result["learning_reports"] = {"rows": len(reports), "eligible_for_model_promotion": False,
            "limitation": "Legacy recommendations are hypotheses, not independent validation."}
    else:
        result["learning_reports"] = {"status": report_error}
    result["ticks"] = _archive_jsonl_summary("ticks.jsonl", time_keys=("timestamp",), symbol_keys=("symbol",))
    result["candles"] = _archive_jsonl_summary("candles.jsonl", time_keys=("time",), symbol_keys=("symbol",))
    if result["candles"].get("records") is not None:
        result["candles"].update({"instrument_provenance": "instrument absent from candle rows",
            "quality": "QUARANTINED: legacy collector derives candle OHLCV/CVD/OI from latest tick values; do not treat as observed OHLCV"})
    if result["ticks"].get("records") is not None:
        result["ticks"].update({"source_provenance": "row has no exchange field; project collector source declares Binance Spot aggTrade",
            "quality": "filtered archive: persistence drops duplicate and sub-0.05% price changes; not a complete tick tape"})
    result["order_books"] = _archive_jsonl_summary("order_books.jsonl", time_keys=("timestamp", "time"),
        symbol_keys=("symbol", "instrument"))
    return result


def _memory_source_summary(path):
    if not path.is_file():
        return {"path": str(path), "status": "not found"}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
            conn.execute("PRAGMA query_only=ON")
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            result = {"path": str(path), "status": "read-only"}
            if "chatgpt_knowledge" in tables:
                digest = hashlib.sha256()
                count = 0
                for row in conn.execute("SELECT memory_id,title,content,importance FROM chatgpt_knowledge ORDER BY memory_id"):
                    digest.update(json.dumps(row, ensure_ascii=False, default=str,
                                             separators=(",", ":")).encode("utf-8"))
                    digest.update(b"\n")
                    count += 1
                result["chatgpt_knowledge"] = {"rows": count, "content_sha256": digest.hexdigest()}
            if "paper_trades_tracker" in tables:
                rows = conn.execute("SELECT count(*),count(distinct trade_id) FROM paper_trades_tracker").fetchone()
                delta = conn.execute("SELECT count(*) FROM paper_trades_tracker WHERE instrument='BTC/USD (Delta)'").fetchone()[0]
                ids = {row[0] for row in conn.execute("SELECT trade_id FROM paper_trades_tracker WHERE trade_id IS NOT NULL")}
                result["paper_trades_tracker"] = {"rows": rows[0], "unique_ids": rows[1],
                    "explicit_delta_labels": delta, "trade_ids": ids}
            if "market_candles" in tables:
                groups = conn.execute("""SELECT symbol,timeframe,count(*),count(distinct timestamp),
                    min(timestamp),max(timestamp) FROM market_candles GROUP BY symbol,timeframe ORDER BY symbol,timeframe""").fetchall()
                result["market_candles"] = [{"symbol": row[0], "timeframe": row[1], "rows": row[2],
                    "unique_timestamps": row[3], "first_timestamp": row[4], "last_timestamp": row[5],
                    "eligible_for_training": False,
                    "reason": "historical source does not establish venue; stored density/interval requires verification"}
                    for row in groups]
            return result
    except (OSError, sqlite3.Error) as error:
        return {"path": str(path), "status": "unavailable", "error_type": type(error).__name__}


def _memory_mirror_catalog():
    mirror = _memory_source_summary(GEMINI_MEMORY_DB)
    current = _memory_source_summary(MEMORY_DB)
    result = {"source": "Gemini Antigravity scratch Jarvis database", **mirror}
    mirror_memory = mirror.get("chatgpt_knowledge", {})
    current_memory = current.get("chatgpt_knowledge", {})
    mirror_trades = mirror.get("paper_trades_tracker", {})
    current_trades = current.get("paper_trades_tracker", {})
    if mirror_memory and current_memory:
        result["knowledge_mirror"] = {"identical_to_sandbox": mirror_memory.get("content_sha256") ==
            current_memory.get("content_sha256"), "rows_in_both": min(mirror_memory["rows"], current_memory["rows"])}
        result["chatgpt_knowledge"].pop("content_sha256", None)
    if mirror_trades and current_trades:
        shared = mirror_trades.pop("trade_ids") & current_trades.pop("trade_ids")
        result["paper_trades_tracker"]["trade_ids_shared_with_sandbox"] = len(shared)
        result["paper_trades_tracker"]["trade_ids_unique_to_gemini"] = result["paper_trades_tracker"]["unique_ids"] - len(shared)
        result["paper_trades_tracker"]["limitation"] = "Mirror comparison only; do not count overlapping trade IDs twice. Stored outcomes remain historical simulated records."
    return result


def search_legacy_project_predictions(side, limit):
    if side not in ("ALL", "BUY", "SELL", "HOLD"):
        raise ValueError("Unsupported legacy Jarvej prediction side")
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("Legacy prediction limit must be 1..10")
    signals, error = _archive_rows("signals.json")
    if signals is None:
        return {"available": False, "source": "Downloads/jarvej-ai-trading-platform/data/signals.json",
                "reason": error}, []
    outcomes, outcome_error = _archive_rows("outcomes.json")
    by_signal = {str(row.get("signalId")): row for row in (outcomes or []) if row.get("signalId") is not None}
    selected = [row for row in signals if side == "ALL" or row.get("side") == side]
    selected.sort(key=lambda row: _epoch(row.get("timestamp")) or 0, reverse=True)
    records = []
    refs = []
    for row in selected[:limit]:
        ident = str(row.get("id", ""))
        outcome = by_signal.get(ident)
        records.append({"id": ident, "symbol": row.get("symbol"), "timestamp": row.get("timestamp"),
            "side": row.get("side"), "expected_direction": row.get("expectedDirection"),
            "confidence": row.get("confidence"), "probability": row.get("probability"),
            "entry_price": row.get("entryPrice"), "stop_loss": row.get("stopLoss"),
            "take_profit": row.get("takeProfit"), "evaluated": row.get("evaluated"),
            "recorded_outcome": ({"direction_correct": outcome.get("directionCorrect"),
                "actual_close": outcome.get("actualClose"), "risk_reward_outcome": outcome.get("riskRewardOutcome"),
                "timestamp": outcome.get("timestamp")} if outcome else None)})
        refs.append(f"jarvej_archive.signals:{ident}")
        if outcome:
            refs.append(f"jarvej_archive.outcomes:{outcome.get('id', ident)}")
    return {"available": True, "source": "Downloads/jarvej-ai-trading-platform/data",
        "instrument": "BTC/USDT", "records": records, "rows_returned": len(records),
        "outcomes_source_status": "available" if outcomes is not None else outcome_error,
        "limitation": "Archived prediction records only. The legacy outcome validator uses Math.random() and synthetic prices; outcomes, feedback and derived candle OHLCV are unverified and must never be used as training labels or reported P&L."}, refs


def _before(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError("before_utc must be an ISO-8601 UTC timestamp") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("before_utc must include a timezone")
    return parsed.astimezone(timezone.utc)


def search_candles(instrument, timeframe, limit, before_utc=""):
    if instrument not in ("BTCUSD", "BTCUSDT") or timeframe not in TIMEFRAMES:
        raise ValueError("Unsupported historical instrument or timeframe")
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError("Historical candle limit must be 1..50")
    before = _before(before_utc)
    if instrument == "BTCUSD":
        source = "BTC_TRADING_DATA:data/btc_market.db:BTCUSD/Delta India collector"
        if not DELTA_DB.is_file():
            return {"available": False, "source": source, "reason": "Local Delta candle database not found."}, []
        before_epoch = int(before.timestamp()) if before else None
        try:
            with closing(sqlite3.connect(DELTA_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                conn.execute("PRAGMA query_only=ON")
                query = """SELECT symbol,resolution,datetime_utc,open,high,low,close,volume
                    FROM candles WHERE symbol='BTCUSD' AND resolution=?"""
                params = [timeframe]
                if before_epoch is not None:
                    query += " AND time<?"
                    params.append(before_epoch)
                query += " ORDER BY time DESC LIMIT ?"
                params.append(limit)
                rows = conn.execute(query, params).fetchall()
        except (OSError, sqlite3.Error) as error:
            return _failure(source, error)
        records = [dict(zip(("instrument", "timeframe", "timestamp_utc", "open", "high", "low", "close", "volume"), row))
                   for row in reversed(rows)]
        venue = "Delta India, as identified by the source collector"
        refs = []
    else:
        source = "PostgreSQL pratik_trading.public.candles:BTCUSDT"
        try:
            with _pg_connect() as conn:
                query = """SELECT symbol,timeframe,timestamp,open,high,low,close,volume
                    FROM public.candles WHERE symbol='BTCUSDT' AND timeframe=%s"""
                params = [timeframe]
                if before is not None:
                    query += " AND timestamp < %s"
                    params.append(before)
                query += " ORDER BY timestamp DESC LIMIT %s"
                params.append(limit)
                cursor = conn.execute(query, params)
                records = _dict_rows(cursor, cursor.fetchall())[::-1]
        except Exception as error:
            return _failure(source, error)
        venue = "Not recorded in this table; keep separate from Delta BTCUSD"
        refs = [f"pratik_trading.candles:BTCUSDT:{timeframe}:{row['timestamp']}" for row in records]
    valid, invalid = [], 0
    for row in records:
        try:
            o, h, low, c, volume = (float(row[key]) for key in ("open", "high", "low", "close", "volume"))
            good = all(math.isfinite(x) for x in (o, h, low, c, volume)) and 0 < low <= min(o, c) <= max(o, c) <= h and volume >= 0
        except (TypeError, ValueError, KeyError, OverflowError):
            good = False
        if good:
            valid.append(row)
        else:
            invalid += 1
    evidence_source = "BTC_TRADING_DATA.candles" if instrument == "BTCUSD" else "pratik_trading.candles"
    refs = [f"{evidence_source}:{instrument}:{timeframe}:{row.get('timestamp_utc', row.get('timestamp'))}"
            for row in valid]
    return {"available": True, "source": source, "instrument": instrument, "timeframe": timeframe,
            "exchange_or_venue": venue, "records": valid, "rows_returned": len(valid),
            "invalid_rows_excluded": invalid,
            "limitation": "Historical observed candles only; BTCUSD and BTCUSDT are not interchangeable."}, refs


def search_paper_trades(source, side, outcome, limit):
    if source not in ("pratik_trading", "agentdashboard", "gemini_delta"):
        raise ValueError("Unsupported historical trade source")
    if side not in ("ALL", "LONG", "SHORT") or outcome not in ("ALL", "PROFIT", "LOSS"):
        raise ValueError("Unsupported historical trade filter")
    if type(limit) is not int or not 1 <= limit <= 15:
        raise ValueError("Historical trade limit must be 1..15")
    source_label = {
        "pratik_trading": "PostgreSQL pratik_trading.public.paper_trades, BTCUSDT paper ledger",
        "agentdashboard": "PostgreSQL agentdashboard.public.btc_signals, legacy BTC signal lifecycle",
        "gemini_delta": "SQLite krishna-jarvis-sandbox.data.krishna_jarvis.db paper_trades_tracker, Delta-labelled BTC/USD only",
    }[source]
    if source == "gemini_delta":
        if not MEMORY_DB.is_file():
            return {"available": False, "source": source_label, "reason": "Historical Jarvis memory database not found."}, []
        try:
            with closing(sqlite3.connect(MEMORY_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                conn.execute("PRAGMA query_only=ON")
                query = """SELECT trade_id,instrument,direction,entry_price,exit_price,stop_loss,tp1,tp2,
                    outcome,pnl_percent,pnl_amount,fee_deducted,slippage_deducted,status,opened_at,closed_at
                    FROM paper_trades_tracker WHERE instrument='BTC/USD (Delta)'"""
                params = []
                if side != "ALL":
                    query += " AND direction=?"
                    params.append("BUY" if side == "LONG" else "SELL")
                if outcome == "PROFIT":
                    query += " AND pnl_percent>0"
                elif outcome == "LOSS":
                    query += " AND pnl_percent<0"
                query += " ORDER BY closed_at DESC,trade_id DESC LIMIT ?"
                params.append(limit)
                rows = conn.execute(query, params).fetchall()
                names = ("id", "instrument", "source_direction", "entry_price", "exit_price", "stop_loss",
                         "take_profit_1", "take_profit_2", "outcome", "realized_pnl_pct", "realized_pnl_amount",
                         "fee_deducted", "slippage_deducted", "status", "opened_at", "closed_at")
                records = [dict(zip(names, row)) for row in rows]
        except (OSError, sqlite3.Error) as error:
            return _failure(source_label, error)
        refs = [f"krishna_jarvis.paper_trades_tracker:{row['id']}" for row in records]
        return {"available": True, "source": source_label, "instrument": "BTC/USD (Delta-labelled)",
                "records": records, "rows_returned": len(records),
                "limitation": "Historical simulated archive; provider label and recorded P&L are not exchange-fill evidence."}, refs
    try:
        database = source
        with _pg_connect(database) as conn:
            if source == "pratik_trading":
                query = """SELECT id,signal_id,symbol,timeframe,direction,quality_grade,confidence,
                    entry_price,exit_price,stop_loss,take_profit_1,take_profit_2,realized_pnl,
                    realized_pnl_pct,r_multiple,status,exit_reason,opened_at,closed_at
                    FROM public.paper_trades WHERE symbol='BTCUSDT' AND closed_at IS NOT NULL"""
            else:
                query = """SELECT id,'BTC'::text AS signal_id,'BTCUSD'::text AS symbol,timeframe,direction,
                    NULL::text AS quality_grade,score AS confidence,
                    entry_price,exit_price,sl_price,tp1_price,tp2_price,NULL::numeric,pnl_pct,r_achieved,
                    status,exit_reason,opened_at,closed_at FROM public.btc_signals WHERE true"""
            params = []
            if side != "ALL":
                query += " AND direction=%s" if source == "pratik_trading" else " AND direction=%s"
                params.append(side)
            if outcome == "PROFIT":
                query += " AND " + ("realized_pnl" if source == "pratik_trading" else "pnl_pct") + " > 0"
            elif outcome == "LOSS":
                query += " AND " + ("realized_pnl" if source == "pratik_trading" else "pnl_pct") + " < 0"
            if source == "agentdashboard":
                query += " AND status NOT IN ('OPEN','EXPIRED')"
            query += " ORDER BY closed_at DESC,id DESC LIMIT %s"
            params.append(limit)
            cursor = conn.execute(query, params)
            rows = _dict_rows(cursor, cursor.fetchall())
    except Exception as error:
        return _failure(source, error)
    for row in rows:
        _stored_exit_level_check(row)
    refs = [f"{source}.paper_trades:{row['id']}" if source == "pratik_trading"
            else f"{source}.btc_signals:{row['id']}" for row in rows]
    return {"available": True, "source": source_label, "instrument": "BTCUSDT" if source == "pratik_trading" else "BTC (legacy signal table)", "exchange": "not recorded",
            "records": rows, "rows_returned": len(rows),
            "limitation": "Historical simulated records, not exchange fills. The sources have different schemas and are not a combined performance sample; stored P&L units/costs require source-level confirmation."}, refs


def search_predictions(source, side, limit):
    if source not in ("krishna_ai_trader", "agentdashboard"):
        raise ValueError("Unsupported historical prediction source")
    if side not in ("ALL", "LONG", "SHORT"):
        raise ValueError("Unsupported prediction direction")
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("Prediction limit must be 1..10")
    if source == "krishna_ai_trader":
        table = "signals"
        source_label = "PostgreSQL krishna_ai_trader.public.signals, BTCUSDT predictions"
        query = """SELECT id,symbol,timeframe,side AS source_direction,entry,stop_loss,take_profit,confidence,risk_reward,ai_reasoning,created_at
            FROM public.signals WHERE symbol='BTCUSDT'"""
    else:
        table = "btc_signals"
        source_label = "PostgreSQL agentdashboard.public.btc_signals, legacy BTC signals"
        query = """SELECT id,'BTC' AS symbol,timeframe,direction,entry_price,sl_price,tp1_price,score,rr_ratio,
            reasons,coalesce(opened_at,checked_at) FROM public.btc_signals WHERE true"""
    try:
        with _pg_connect(source) as conn:
            params = []
            if side != "ALL":
                query += " AND " + ("side" if source == "krishna_ai_trader" else "direction") + "=%s"
                params.append(({"LONG": "buy", "SHORT": "sell"}.get(side, side)
                               if source == "krishna_ai_trader" else side))
            query += " ORDER BY " + ("created_at" if source == "krishna_ai_trader" else "coalesce(opened_at,checked_at)") + " DESC,id DESC LIMIT %s"
            params.append(limit)
            cursor = conn.execute(query, params)
            rows = _dict_rows(cursor, cursor.fetchall())
    except Exception as error:
        return _failure(source_label, error)
    if source == "krishna_ai_trader":
        for row in rows:
            raw = str(row.get("source_direction") or "").lower()
            row["direction"] = "LONG" if raw == "buy" else "SHORT" if raw == "sell" else "UNKNOWN"
            if row.get("ai_reasoning") is not None:
                row["ai_reasoning"] = _redact(row["ai_reasoning"])[:700]
    else:
        for row in rows:
            if row.get("reasons") is not None:
                row["reasons"] = _redact(row["reasons"])[:700]
    for row in rows:
        for key in ("ai_reasoning", "reasons"):
            if row.get(key) is not None:
                row[key] = _redact(row[key])[:700]
    refs = [f"{source}.{table}:{row['id']}" for row in rows]
    return {"available": True, "source": source_label, "records": rows, "rows_returned": len(rows),
            "timestamp_timezone": "not recorded for krishna_ai_trader timestamps" if source == "krishna_ai_trader" else "source timestamps include timezone",
            "limitation": "Predictions are not verified outcomes; krishna_ai_trader has no linked trade outcomes in its trade table."}, refs


def search_postmortems(limit):
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("Post-mortem limit must be 1..10")
    source = "PostgreSQL pratik_trading.public.trade_postmortems joined to BTCUSDT paper trades"
    try:
        with _pg_connect() as conn:
            cursor = conn.execute("""SELECT m.trade_id,m.outcome,m.why_trade_taken,m.rules_passed,
                m.rules_that_failed,m.regime_correct,m.should_have_been_notrade,
                m.correct_indicators,m.misleading_indicators,m.created_at
                FROM public.trade_postmortems m JOIN public.paper_trades p ON p.id=m.trade_id
                WHERE p.symbol='BTCUSDT' ORDER BY m.created_at DESC,m.trade_id DESC LIMIT %s""", (limit,))
            rows = _dict_rows(cursor, cursor.fetchall())
    except Exception as error:
        return _failure(source, error)
    for row in rows:
        row["why_trade_taken"] = _redact(row.get("why_trade_taken"))[:700]
        for key in ("rules_passed", "rules_that_failed", "correct_indicators", "misleading_indicators"):
            if isinstance(row.get(key), list):
                row[key] = [_redact(item)[:160] for item in row[key][:10]]
    refs = [f"pratik_trading.trade_postmortems:{row['trade_id']}" for row in rows]
    return {"available": True, "source": source, "records": rows, "rows_returned": len(rows),
            "limitation": "Post-mortem explanations are historical human/model annotations, not independently verified causal labels."}, refs


def search_failure_patterns(limit):
    if type(limit) is not int or not 1 <= limit <= 25:
        raise ValueError("Failure-pattern limit must be 1..25")
    source = "PostgreSQL pratik_trading.public.failure_patterns"
    try:
        with _pg_connect() as conn:
            cursor = conn.execute("""SELECT pattern_key,pattern_desc,pattern_type,sample_size,win_rate,
                loss_rate,avg_r,expectancy,avg_mae,conditions,status,date_range_start,date_range_end,updated_at
                FROM public.failure_patterns ORDER BY sample_size DESC,updated_at DESC LIMIT %s""", (limit,))
            rows = _dict_rows(cursor, cursor.fetchall())
    except Exception as error:
        return _failure(source, error)
    for row in rows:
        row["pattern_desc"] = _redact(row.get("pattern_desc"))[:500]
        if isinstance(row.get("conditions"), list):
            row["conditions"] = [_redact(item)[:160] for item in row["conditions"][:10]]
        elif isinstance(row.get("conditions"), dict):
            row["conditions"] = {key: _redact(value)[:160]
                                  for key, value in list(row["conditions"].items())[:10]}
    refs = [f"pratik_trading.failure_patterns:{row['pattern_key']}" for row in rows]
    return {"available": True, "source": source, "records": rows, "rows_returned": len(rows),
            "limitation": "Stored pattern summaries are hypotheses; sample-size and out-of-sample validation must be checked before use."}, refs


def search_rejected_strategies(limit):
    if type(limit) is not int or not 1 <= limit <= 25:
        raise ValueError("Rejected-strategy limit must be 1..25")
    try:
        with _pg_connect("pratik_trading") as conn:
            exists = conn.execute("SELECT to_regclass('public.rejected_strategies')").fetchone()[0]
    except Exception as error:
        return _failure("PostgreSQL pratik_trading.public.rejected_strategies", error)
    if exists is None:
        return {"available": False, "source": "PostgreSQL pratik_trading",
                "reason": "No dedicated rejected-strategy registry exists. Five failure-pattern summaries are available separately; they are not proof of a tested rejection."}, []
    return {"available": False, "source": "PostgreSQL pratik_trading.public.rejected_strategies",
            "reason": "A registry table exists but its schema has not been approved for retrieval."}, []


def search_market_series(series, limit):
    if series not in ("funding_rate", "open_interest", "liquidations", "delta_open_interest",
                      "delta_funding_rate", "delta_ticker", "delta_orderbook"):
        raise ValueError("Unsupported historical market series")
    if type(limit) is not int or not 1 <= limit <= 30:
        raise ValueError("Market-history limit must be 1..30")
    delta_queries = {
        "delta_open_interest": ("oi", """SELECT symbol,time,datetime_utc,open,high,low,close,volume
            FROM oi WHERE symbol='OI:BTCUSD' ORDER BY time DESC LIMIT ?"""),
        "delta_funding_rate": ("ticker", """SELECT id,fetched_at,symbol,funding_rate
            FROM ticker WHERE symbol='BTCUSD' AND funding_rate IS NOT NULL ORDER BY fetched_at DESC LIMIT ?"""),
        "delta_ticker": ("ticker", """SELECT id,fetched_at,symbol,mark_price,last_price,bid,ask,
            volume,turnover,open_interest,funding_rate FROM ticker WHERE symbol='BTCUSD'
            ORDER BY fetched_at DESC LIMIT ?"""),
        "delta_orderbook": ("orderbook", """SELECT id,fetched_at,symbol,side,price,size,depth
            FROM orderbook WHERE symbol='BTCUSD' ORDER BY fetched_at DESC,depth ASC LIMIT ?"""),
    }
    if series in delta_queries:
        table, query = delta_queries[series]
        source = f"BTC_TRADING_DATA/data/btc_market.db:{table}; Delta India collector-labelled"
        if not DELTA_DB.is_file():
            return {"available": False, "source": source, "reason": "Local Delta market-history database not found."}, []
        try:
            with closing(sqlite3.connect(DELTA_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                conn.execute("PRAGMA query_only=ON")
                cursor = conn.execute(query, (limit,))
                names = [column[0] for column in cursor.description]
                rows = [dict(zip(names, row)) for row in cursor.fetchall()]
        except (OSError, sqlite3.Error) as error:
            return _failure(source, error)
        if series == "delta_ticker":
            for row in rows:
                try:
                    ask, bid = float(row["ask"]), float(row["bid"])
                    row["spread"] = ask - bid if ask >= bid > 0 else None
                except (TypeError, ValueError, OverflowError):
                    row["spread"] = None
        refs = [f"BTC_TRADING_DATA.{table}:{row.get('id', row.get('time'))}" for row in rows]
        return {"available": bool(rows), "source": source, "instrument": "BTCUSD",
                "exchange": "Delta India, as identified by the source collector",
                "series": "5m open-interest candles" if series == "delta_open_interest" else series,
                "records": rows, "rows_returned": len(rows),
                "reason": None if rows else "No stored observations for this Delta BTCUSD series.",
                "limitation": "Historical observations only; open-interest values are a separate series, not BTC price OHLC."}, refs
    if series == "funding_rate":
        table, time_col, columns = "btc_funding_rates", "funding_time", "id,symbol,exchange,funding_rate,funding_time,mark_price,index_price"
    elif series == "open_interest":
        table, time_col, columns = "btc_open_interest", "timestamp", "id,symbol,exchange,open_interest,open_interest_usd,timestamp"
    else:
        table, time_col, columns = "btc_liquidations", "timestamp", "id,symbol,exchange,side,price,quantity,usd_value,timestamp"
    source = f"PostgreSQL pratik_trading.public.{table}; BTCUSDT only"
    try:
        with _pg_connect() as conn:
            cursor = conn.execute(f"SELECT {columns} FROM public.{table} WHERE symbol='BTCUSDT' ORDER BY {time_col} DESC LIMIT %s", (limit,))
            rows = _dict_rows(cursor, cursor.fetchall())
    except Exception as error:
        return _failure(source, error)
    refs = [f"pratik_trading.{table}:{row.get('id')}" for row in rows]
    exchanges = sorted({str(row.get("exchange")) for row in rows if row.get("exchange")})
    return {"available": bool(rows), "source": source, "instrument": "BTCUSDT",
            "exchange": ", ".join(exchanges) if exchanges else "not established; no records",
            "records": rows, "rows_returned": len(rows),
            "reason": None if rows else "No stored observations for this BTCUSDT series.",
            "limitation": "Historical observations only; source rows do not provide order-book or liquidation coverage unless records exist."}, refs


def search_memory(query, limit):
    if not isinstance(query, str) or not 3 <= len(query.strip()) <= 120:
        raise ValueError("Memory search must contain 3..120 characters")
    if "%" in query or "_" in query:
        raise ValueError("Memory search does not accept wildcard characters")
    if type(limit) is not int or not 1 <= limit <= 5:
        raise ValueError("Memory result limit must be 1..5")
    source = "krishna-jarvis-sandbox/data/krishna_jarvis.db"
    if not MEMORY_DB.is_file():
        return {"available": False, "source": source, "reason": "Historical Jarvis memory database not found."}, []
    needle = "%" + query.strip().lower() + "%"
    found = []
    try:
        with closing(sqlite3.connect(MEMORY_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
            conn.execute("PRAGMA query_only=ON")
            for table, id_col, title_col, body_col, sort_col in (
                ("memories", "memory_id", "title", "content", "importance"),
                ("chatgpt_knowledge", "memory_id", "title", "content", "importance"),
            ):
                present = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                if not present:
                    continue
                rows = conn.execute(f"SELECT {id_col},{title_col},{body_col} FROM {table} "
                    f"WHERE lower(coalesce({title_col},'')||' '||coalesce({body_col},'')) LIKE ? "
                    f"ORDER BY {sort_col} DESC LIMIT ?", (needle, limit)).fetchall()
                found.extend({"source": f"krishna_jarvis.{table}", "id": row[0], "title": _redact(row[1])[:180],
                              "excerpt": _redact(row[2])[:700]} for row in rows)
    except (OSError, sqlite3.Error) as error:
        return _failure(source, error)
    found = found[:limit]
    refs = [f"{row['source']}:{row['id']}" for row in found]
    return {"available": True, "source": source, "query": query.strip(), "records": found,
            "rows_returned": len(found),
            "limitation": "Historical memory is contextual evidence only; it is not a verified market label."}, refs


def catalog(agent_conn):
    """Return compact source counts and provenance without copying archive data."""
    sources = []
    active_tables = ("btc_market_events", "btc_minute_bars", "btc_learning_predictions",
                     "btc_prediction_outcomes", "btc_paper_ledger", "btc_paper_positions")
    active = {}
    for table in active_tables:
        exists = agent_conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if exists:
            active[table] = agent_conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    sources.append({"source": "Jarvej active specialists.db", "status": "current local evidence",
                    "counts": active})

    if DELTA_DB.is_file():
        try:
            with closing(sqlite3.connect(DELTA_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                conn.execute("PRAGMA query_only=ON")
                series = [{"instrument": row[0], "timeframe": row[1], "rows": row[2],
                           "unique_timestamps": row[3], "first_utc": row[4], "last_utc": row[5]}
                          for row in conn.execute("""SELECT symbol,resolution,count(*),count(distinct time),
                              min(datetime_utc),max(datetime_utc) FROM candles GROUP BY symbol,resolution
                              ORDER BY symbol,resolution""")]
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                other_tables = {table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                                for table in ("oi", "orderbook", "ticker", "signal_history", "memory_signals")
                                if table in tables}
                oi_quality = conn.execute("""SELECT count(*),count(distinct time),min(datetime_utc),max(datetime_utc)
                    FROM oi WHERE symbol='OI:BTCUSD'""").fetchone()
                ticker_quality = conn.execute("""SELECT count(*),count(distinct fetched_at),
                    count(*) FILTER(WHERE funding_rate IS NOT NULL),
                    count(*) FILTER(WHERE open_interest IS NOT NULL),min(fetched_at),max(fetched_at)
                    FROM ticker WHERE symbol='BTCUSD'""").fetchone()
                book_quality = conn.execute("""SELECT count(*),count(distinct fetched_at),min(fetched_at),max(fetched_at)
                    FROM orderbook WHERE symbol='BTCUSD'""").fetchone()
            sources.append({"source": "BTC_TRADING_DATA/data/btc_market.db", "status": "Delta India collector-labelled",
                            "series": series, "other_tables": other_tables,
                            "open_interest_5m": {"rows": oi_quality[0], "unique_times": oi_quality[1],
                                                  "first_utc": oi_quality[2], "last_utc": oi_quality[3],
                                                  "instrument_label": "OI:BTCUSD; not price candles"},
                            "ticker_observations": {"rows": ticker_quality[0], "unique_times": ticker_quality[1],
                                "funding_records": ticker_quality[2], "open_interest_records": ticker_quality[3],
                                "first": ticker_quality[4], "last": ticker_quality[5]},
                            "orderbook_snapshots": {"rows": book_quality[0], "unique_times": book_quality[1],
                                "first": book_quality[2], "last": book_quality[3]}})
        except (OSError, sqlite3.Error) as error:
            sources.append({"source": str(DELTA_DB), "status": "unavailable", "error_type": type(error).__name__})
    else:
        sources.append({"source": str(DELTA_DB), "status": "not found"})

    try:
        with _pg_connect("pratik_trading") as conn:
            candle = conn.execute("""SELECT count(*),count(distinct (symbol,timeframe,timestamp)),
                min(timestamp),max(timestamp),count(distinct symbol),count(distinct timeframe)
                FROM public.candles""").fetchone()
            trades = conn.execute("""SELECT count(*),count(distinct id),count(*) FILTER(WHERE closed_at IS NOT NULL),
                min(opened_at),max(closed_at) FROM public.paper_trades WHERE symbol='BTCUSDT'""").fetchone()
            trade_mortems = conn.execute("""SELECT outcome,count(*),count(distinct m.trade_id) FROM public.trade_postmortems m
                JOIN public.paper_trades p ON p.id=m.trade_id WHERE p.symbol='BTCUSDT'
                GROUP BY outcome ORDER BY outcome""").fetchall()
            series_counts = {name: conn.execute(f"SELECT count(*) FROM public.{table}").fetchone()[0]
                             for name, table in (("funding", "btc_funding_rates"), ("open_interest", "btc_open_interest"),
                                                 ("liquidations", "btc_liquidations"), ("failure_patterns", "failure_patterns"))}
        sources.append({"source": "PostgreSQL pratik_trading", "status": "read-only; candles venue not stored",
                        "candles": {"rows": candle[0], "unique_keys": candle[1], "first": _value(candle[2]),
                                    "last": _value(candle[3]), "instruments": candle[4], "timeframes": candle[5]},
                        "BTCUSDT_paper_trades": {"rows": trades[0], "unique_ids": trades[1], "closed": trades[2],
                                                 "first": _value(trades[3]), "last": _value(trades[4])},
                        "BTCUSDT_postmortem_outcomes": {row[0]: {"rows": row[1], "unique_trade_ids": row[2]}
                                                        for row in trade_mortems},
                        "other_rows": series_counts})
    except Exception as error:
        sources.append({"source": "PostgreSQL pratik_trading", "status": "unavailable", "error_type": type(error).__name__})

    try:
        with _pg_connect("agentdashboard") as conn:
            signals = conn.execute("""SELECT status,count(*) FROM public.btc_signals
                GROUP BY status ORDER BY status""").fetchall()
        sources.append({"source": "PostgreSQL agentdashboard.public.btc_signals",
                        "status": "legacy BTC signals; recorded outcome labels, no exchange venue in table",
                        "counts_by_status": {row[0]: row[1] for row in signals}})
    except Exception as error:
        sources.append({"source": "PostgreSQL agentdashboard", "status": "unavailable", "error_type": type(error).__name__})

    try:
        with _pg_connect("krishna_ai_trader") as conn:
            predictions = conn.execute("SELECT count(*),min(created_at),max(created_at) FROM public.signals WHERE symbol='BTCUSDT'").fetchone()
            linked_trades = conn.execute("SELECT count(*) FROM public.trades WHERE symbol='BTCUSDT'").fetchone()[0]
            backtests = conn.execute("SELECT count(*) FROM public.backtest_results WHERE symbol='BTCUSDT'").fetchone()[0]
        sources.append({"source": "PostgreSQL krishna_ai_trader", "status": "historical predictions; no BTC trade rows",
                        "BTCUSDT_predictions": {"rows": predictions[0], "first": _value(predictions[1]),
                                                "last": _value(predictions[2])},
                        "BTCUSDT_trade_rows": linked_trades, "BTCUSDT_backtest_reports": backtests})
    except Exception as error:
        sources.append({"source": "PostgreSQL krishna_ai_trader", "status": "unavailable", "error_type": type(error).__name__})

    if BTC_AI_DB.is_file():
        try:
            with closing(sqlite3.connect(BTC_AI_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                conn.execute("PRAGMA query_only=ON")
                rows = conn.execute("""SELECT 'candles_new',symbol,timeframe,count(*),count(distinct timestamp),
                    min(timestamp),max(timestamp) FROM candles_new GROUP BY symbol,timeframe ORDER BY timeframe""").fetchall()
                legacy = conn.execute("""SELECT 'candles','Unlabelled',timeframe,count(*),
                    count(distinct timestamp),min(timestamp),max(timestamp) FROM candles GROUP BY timeframe""").fetchall()
                rows.extend(legacy)
            sources.append({"source": "BTC_AI_SYSTEM/data/btc_market.db:candles_new",
                            "status": "candles_new venue not established; legacy candles with duplicate timestamps are quarantined",
                            "series": [{"table": r[0], "instrument": r[1], "timeframe": r[2], "rows": r[3],
                                        "unique_timestamps": r[4], "duplicate_timestamp_rows": r[3]-r[4],
                                        "first_unix": r[5], "last_unix": r[6],
                                        "usable_for_training": False,
                                        "reason": "venue not verified" if r[0] == "candles_new" else "duplicate timestamps and missing instrument label"}
                                       for r in rows]})
        except (OSError, sqlite3.Error) as error:
            sources.append({"source": str(BTC_AI_DB), "status": "unavailable", "error_type": type(error).__name__})

    if MEMORY_DB.is_file():
        try:
            with closing(sqlite3.connect(MEMORY_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                conn.execute("PRAGMA query_only=ON")
                trades = conn.execute("SELECT count(*),count(distinct trade_id) FROM paper_trades_tracker").fetchone()
                delta_trades = conn.execute("SELECT count(*) FROM paper_trades_tracker WHERE instrument='BTC/USD (Delta)'").fetchone()[0]
                memories = conn.execute("SELECT count(*) FROM chatgpt_knowledge").fetchone()[0]
                delta_candles = conn.execute("""SELECT count(*),count(distinct timestamp),min(timestamp),max(timestamp)
                    FROM market_candles WHERE symbol='BTC/USD (Delta)' AND timeframe='15m'""").fetchone()
            sources.append({"source": "krishna-jarvis-sandbox/data/krishna_jarvis.db",
                            "status": f"{delta_trades} explicitly Delta-labelled BTC trade(s); remaining BTC entries have unverified venue",
                            "BTC_trade_tracker": {"rows": trades[0], "unique_ids": trades[1],
                                                  "Delta_labelled_rows": delta_trades},
                            "chatgpt_knowledge_rows": memories,
                            "BTCUSD_Delta_15m_candles": {"rows": delta_candles[0],
                                "unique_timestamps": delta_candles[1], "first_unix_ms": delta_candles[2],
                                "last_unix_ms": delta_candles[3],
                                "quality": "quarantined: observed record density is inconsistent with 15-minute candles"}})
        except (OSError, sqlite3.Error) as error:
            sources.append({"source": str(MEMORY_DB), "status": "unavailable", "error_type": type(error).__name__})

    if ARENA_CSV.is_file():
        try:
            total = btc_rows = 0
            btc_ids = set()
            with ARENA_CSV.open(newline="", encoding="utf-8-sig") as handle:
                for row in csv.DictReader(handle):
                    total += 1
                    if "BTC" in (row.get("symbol") or "").upper():
                        btc_rows += 1
                        if row.get("trade_id"):
                            btc_ids.add(row["trade_id"])
            sources.append({"source": ARENA_CSV.name, "status": "snapshot export; do not add to overlapping database counts",
                            "rows_all_instruments": total, "BTCUSDT_rows": btc_rows,
                            "BTC_unique_trade_ids": len(btc_ids)})
        except (OSError, csv.Error) as error:
            sources.append({"source": ARENA_CSV.name, "status": "unavailable", "error_type": type(error).__name__})

    sources.append(_legacy_project_archive_catalog())
    sources.append(_memory_mirror_catalog())

    return {"available": True, "sources": sources,
            "policy": "Sources are queried in place. No historical database is copied or modified. Incompatible instruments and venues are kept separate; predictions and narrative post-mortems are not verified outcomes."}
