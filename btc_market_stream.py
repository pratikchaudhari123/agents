"""Durable, public-only Delta BTCUSD event ingestion."""
import argparse
from contextlib import closing, nullcontext
from decimal import Decimal, InvalidOperation
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
from queue import Empty, Full, Queue
import signal
import sqlite3
import sys
import threading
import time
import shutil
import zlib


URL = "wss://public-socket.india.delta.exchange"
SYMBOL = "BTCUSD"
QUEUE_SIZE = 8192
BATCH_SIZE = 256
FLUSH_SECONDS = 1.0
MIN_FREE_BYTES = 2 * 1024 * 1024 * 1024
# Keep the currently deployed reconnect policy until an operator opts in.
MARKET_BUSY_RETRY_ENABLED = os.getenv("JARVIS_BTC_MARKET_BUSY_RETRY_ENABLED") == "1"
CHANNELS = (
    {"name": "ticker", "symbols": [SYMBOL]},
    {"name": "trades", "symbols": [SYMBOL]},
    {"name": "ob_l1", "symbols": [SYMBOL]},
    {"name": "ob_updates", "symbols": [SYMBOL]},
    {"name": "mark_price", "symbols": ["MARK:BTCUSD"]},
    {"name": "funding_rate", "symbols": [SYMBOL]},
    {"name": "candlestick_1m", "symbols": [SYMBOL, "MARK:BTCUSD"]},
    {"name": "candlestick_3m", "symbols": [SYMBOL]},
    {"name": "candlestick_5m", "symbols": [SYMBOL]},
    {"name": "candlestick_15m", "symbols": [SYMBOL]},
    {"name": "candlestick_30m", "symbols": [SYMBOL]},
    {"name": "candlestick_1h", "symbols": [SYMBOL]},
    {"name": "candlestick_4h", "symbols": [SYMBOL]},
    {"name": "candlestick_1d", "symbols": [SYMBOL]},
)


def subscription():
    return {"type": "subscribe", "payload": {"channels": list(CHANNELS)}}


def _number(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _micros(value):
    number = _number(value)
    if number is None or number <= 0:
        return None
    number = int(number)
    return number if number >= 100_000_000_000_000 else number * 1_000_000


def _ticker_detail(message, symbol):
    rows = message.get("d")
    if isinstance(rows, list):
        return next((row for row in rows if isinstance(row, dict) and row.get("s") == symbol), {})
    return {}


def normalize_message(message, received_at=None):
    original = message if isinstance(message, str) else None
    if isinstance(message, str):
        try:
            message = json.loads(message)
        except (TypeError, ValueError):
            raw = message
            channel, symbol, decoded = "malformed", "unknown", {}
    if isinstance(message, dict):
        decoded = message
        try:
            raw = original if original is not None else json.dumps(
                message, sort_keys=True, separators=(",", ":"), allow_nan=False)
            channel = str(message.get("type", "unknown"))[:80]
            symbol = str(message.get("sy") or message.get("symbol") or "unknown")[:80]
        except (TypeError, ValueError):
            raw = repr(message)
            decoded, channel, symbol = {}, "malformed", "unknown"
    elif not isinstance(message, str):
        raw = json.dumps(message, sort_keys=True, separators=(",", ":"), default=str)
        decoded, channel, symbol = {}, "malformed", "unknown"

    if channel in {"heartbeat", "pong", "subscriptions"}:
        return None
    now_us = int((received_at if received_at is not None else time.time()) * 1_000_000)
    detail = _ticker_detail(decoded, symbol) if channel == "ticker" else {}
    quote = detail.get("q") if isinstance(detail.get("q"), list) else []
    oi = detail.get("oi") if isinstance(detail.get("oi"), list) else []
    candle = channel.startswith("candlestick_")
    exchange_time = _micros(decoded.get("t") or decoded.get("timestamp"))
    server_time = _micros(decoded.get("ts"))
    bid = _number(decoded.get("bp", quote[2] if len(quote) > 2 else None))
    ask = _number(decoded.get("ap", quote[0] if quote else None))
    if channel == "ticker":
        bid, ask = _number(quote[2] if len(quote) > 2 else None), _number(quote[0] if quote else None)
    spread = ask - bid if ask is not None and bid is not None and ask >= bid else None
    fields = {
        "event_id": hashlib.sha256((channel + "\n" + symbol + "\n" + raw).encode()).hexdigest(),
        "channel": channel,
        "instrument": symbol,
        "exchange_time_us": exchange_time,
        "server_time_us": server_time,
        "received_at_utc_us": now_us,
        "sequence": decoded.get("seq"),
        "action": decoded.get("action"),
        "last_price": _number(decoded.get("p")) if channel != "mark_price" else None,
        "mark_price": (_number(decoded.get("p")) if channel == "mark_price"
                       else _number(decoded.get("m", detail.get("m")))),
        "index_price": _number(decoded.get("sp")),
        "bid_price": bid,
        "ask_price": ask,
        "spread": spread,
        "trade_size": _number(decoded.get("s")),
        "volume": _number(decoded.get("v")),
        "funding_rate": _number(decoded.get("fr")),
        "open_interest": _number(oi[0] if oi else decoded.get("oi")),
        "open": _number(decoded.get("o")) if candle else None,
        "high": _number(decoded.get("h")) if candle else None,
        "low": _number(decoded.get("l")) if candle else None,
        "close": _number(decoded.get("c")) if candle else None,
        "resolution": decoded.get("res"),
        "checksum": decoded.get("cs"),
        "buyer_role": decoded.get("r"),
        "payload": raw,
    }
    identity = fields["event_id"]
    fields["event_id"] = identity
    return fields


def _valid_levels(levels):
    result = {}
    if not isinstance(levels, list):
        raise ValueError("Order-book levels are missing")
    for level in levels:
        if not isinstance(level, (list, tuple)) or len(level) != 2:
            raise ValueError("Invalid order-book level")
        price, size = str(level[0]), str(level[1])
        try:
            p, s = Decimal(price), Decimal(size)
        except InvalidOperation as error:
            raise ValueError("Invalid order-book number") from error
        if not p.is_finite() or not s.is_finite() or p <= 0 or s < 0:
            raise ValueError("Invalid order-book price or size")
        result[price] = size
    return result


def _stored_levels(payload):
    levels = json.loads(payload)
    return _valid_levels(list(levels.items())) if isinstance(levels, dict) else _valid_levels(levels)


def orderbook_checksum(asks, bids):
    ask_levels = sorted(asks.items(), key=lambda level: Decimal(level[0]))[:10]
    bid_levels = sorted(bids.items(), key=lambda level: Decimal(level[0]), reverse=True)[:10]
    text = ",".join(f"{price}:{size}" for price, size in ask_levels)
    text += "|" + ",".join(f"{price}:{size}" for price, size in bid_levels)
    return zlib.crc32(text.encode()) & 0xFFFFFFFF


def initialize(conn):
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    import btc_paper_positions

    conn.executescript("""
    CREATE TABLE IF NOT EXISTS btc_market_schema_migrations(
        version INTEGER PRIMARY KEY, applied_at_utc REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS btc_market_events(
        event_id TEXT PRIMARY KEY, channel TEXT NOT NULL, instrument TEXT NOT NULL,
        exchange_time_us INTEGER, server_time_us INTEGER, received_at_utc_us INTEGER NOT NULL,
        persisted_at_utc_us INTEGER NOT NULL, sequence INTEGER, action TEXT,
        last_price REAL, mark_price REAL, index_price REAL, bid_price REAL, ask_price REAL,
        spread REAL, trade_size REAL, volume REAL, funding_rate REAL, open_interest REAL,
        candle_resolution TEXT, open REAL, high REAL, low REAL, close REAL,
        checksum TEXT, buyer_role TEXT, payload TEXT NOT NULL
    );
    CREATE TRIGGER IF NOT EXISTS btc_market_events_no_update
        BEFORE UPDATE ON btc_market_events
        BEGIN SELECT RAISE(ABORT,'BTC raw market events are immutable'); END;
    CREATE TRIGGER IF NOT EXISTS btc_market_events_no_delete
        BEFORE DELETE ON btc_market_events
        BEGIN SELECT RAISE(ABORT,'BTC raw market events are immutable'); END;
    CREATE INDEX IF NOT EXISTS btc_market_events_channel_time
        ON btc_market_events(channel,instrument,exchange_time_us);
    CREATE INDEX IF NOT EXISTS btc_market_events_received
        ON btc_market_events(received_at_utc_us);
    CREATE TABLE IF NOT EXISTS btc_market_stream_health(
        id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL, connected_at_utc REAL,
        last_event_received_utc REAL, last_exchange_time_us INTEGER,
        last_channel TEXT, persisted_events INTEGER NOT NULL DEFAULT 0,
        duplicate_events INTEGER NOT NULL DEFAULT 0, reconnects INTEGER NOT NULL DEFAULT 0,
        queue_depth INTEGER NOT NULL DEFAULT 0, error TEXT, updated_at_utc REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS btc_market_stream_gaps(
        id INTEGER PRIMARY KEY, disconnected_at_utc REAL NOT NULL,
        reconnected_at_utc REAL, reason TEXT, first_event_after_us INTEGER
    );
    CREATE TABLE IF NOT EXISTS btc_market_orderbook_state(
        instrument TEXT PRIMARY KEY, sequence INTEGER, asks_json TEXT NOT NULL,
        bids_json TEXT NOT NULL, checksum INTEGER, valid INTEGER NOT NULL,
        reason TEXT, updated_at_utc REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS btc_market_orderbook_checks(
        event_id TEXT PRIMARY KEY, sequence INTEGER, expected_checksum INTEGER,
        calculated_checksum INTEGER, valid INTEGER NOT NULL, checked_at_utc REAL NOT NULL
    );
    INSERT OR IGNORE INTO btc_market_schema_migrations VALUES (1,strftime('%s','now'));
    """)
    conn.execute("""INSERT OR IGNORE INTO btc_market_stream_health(id,state,updated_at_utc)
        VALUES (1,'starting',?)""", (time.time(),))
    btc_paper_positions.initialize(conn)


def recover_worker(conn):
    now=time.time()
    row=conn.execute("SELECT state,updated_at_utc,last_event_received_utc FROM btc_market_stream_health WHERE id=1").fetchone()
    if row is None:
        return
    open_gap=conn.execute("SELECT 1 FROM btc_market_stream_gaps WHERE reconnected_at_utc IS NULL LIMIT 1").fetchone()
    if not open_gap and row[0] not in ("paused","starting","dependency_missing"):
        gap_start=row[2] or row[1] or now
        conn.execute("""INSERT INTO btc_market_stream_gaps(disconnected_at_utc,reason)
            VALUES (?,?)""",(gap_start,"worker restart recovered without a close event"))
    conn.execute("UPDATE btc_market_stream_health SET state='starting',error=NULL,updated_at_utc=? WHERE id=1",(now,))


def apply_orderbook_event(conn, event):
    symbol, action, sequence = event["instrument"], event["action"], event["sequence"]
    payload = json.loads(event["payload"])
    prior = conn.execute("""SELECT sequence,asks_json,bids_json,valid FROM btc_market_orderbook_state
        WHERE instrument=?""", (symbol,)).fetchone()
    reason = None
    valid = False
    if action == "snapshot":
        try:
            asks, bids = _valid_levels(payload.get("a")), _valid_levels(payload.get("b"))
            calculated = orderbook_checksum(asks, bids)
            expected = int(payload["cs"])
            valid = calculated == expected
            reason = None if valid else "snapshot checksum mismatch"
        except (KeyError, TypeError, ValueError, InvalidOperation):
            asks, bids, calculated, expected = {}, {}, None, None
            reason = "invalid snapshot"
    elif action == "update":
        asks = _stored_levels(prior[1]) if prior else {}
        bids = _stored_levels(prior[2]) if prior else {}
        if not prior or not prior[3]:
            reason = "update received before a valid snapshot"
        elif sequence is None or prior[0] is None or int(sequence) != int(prior[0]) + 1:
            reason = "order-book sequence gap"
        else:
            try:
                for side, levels in ((asks, payload.get("a", [])), (bids, payload.get("b", []))):
                    for price, size in levels:
                        price, size = str(price), str(size)
                        if Decimal(size) == 0:
                            side.pop(price, None)
                        else:
                            side[price] = size
                calculated = orderbook_checksum(asks, bids)
                expected = int(payload["cs"])
                valid = calculated == expected
                reason = None if valid else "update checksum mismatch"
            except (KeyError, TypeError, ValueError, InvalidOperation):
                calculated, expected = None, None
                reason = "invalid order-book update"
    else:
        asks = _stored_levels(prior[1]) if prior else {}
        bids = _stored_levels(prior[2]) if prior else {}
        reason = str(payload.get("msg", "order-book channel error"))[:240]
    calculated = locals().get("calculated")
    expected = locals().get("expected")
    conn.execute("""INSERT OR REPLACE INTO btc_market_orderbook_state
        VALUES (?,?,?,?,?,?,?,?)""",(symbol,sequence,json.dumps(asks,sort_keys=True),json.dumps(bids,sort_keys=True),
                                      expected,int(valid),reason,time.time()))
    conn.execute("""INSERT OR IGNORE INTO btc_market_orderbook_checks
        VALUES (?,?,?,?,?,?)""",(event["event_id"],sequence,expected,calculated,int(valid),time.time()))
    return valid


def persist_batch(database, batch, queue_depth=0, reconnect_requested=None, _connection=None):
    if not batch:
        return 0
    persisted, duplicates, last_event = 0, 0, None
    context = closing(sqlite3.connect(database, timeout=15)) if _connection is None else nullcontext(_connection)
    with context as conn, conn:
        if _connection is None:
            initialize(conn)
        paper_active = conn.execute("""SELECT 1 FROM btc_paper_positions
            WHERE state IN ('PENDING_ENTRY','POSITION_OPEN','POSITION_MONITORING','EXIT_REQUESTED') LIMIT 1""").fetchone()
        paper_ready = conn.execute("SELECT state FROM btc_paper_position_health WHERE id=1").fetchone()[0] == "ready"
        paper_monitor_succeeded = False
        for item in batch:
            if "_control" in item:
                state = item["_control"]
                now = item["at"]
                conn.execute("""UPDATE btc_market_stream_health SET state=?,error=?,
                    connected_at_utc=CASE WHEN ?='connected' THEN ? ELSE connected_at_utc END,
                    reconnects=reconnects+CASE WHEN ?='reconnecting' THEN 1 ELSE 0 END,
                    updated_at_utc=? WHERE id=1""",
                    (state,item.get("error"),state,now,state,now))
                if state == "disconnected":
                    conn.execute("""INSERT INTO btc_market_stream_gaps(disconnected_at_utc,reason)
                        VALUES (?,?)""",(now,item.get("error")))
                elif state == "connected":
                    conn.execute("""UPDATE btc_market_stream_gaps SET reconnected_at_utc=?
                        WHERE id=(SELECT max(id) FROM btc_market_stream_gaps WHERE reconnected_at_utc IS NULL)""",(now,))
                continue
            fields = item
            stored_at = time.time_ns() // 1000
            columns = ("event_id channel instrument exchange_time_us server_time_us received_at_utc_us persisted_at_utc_us "
                       "sequence action last_price mark_price index_price bid_price ask_price spread trade_size volume "
                       "funding_rate open_interest candle_resolution open high low close checksum buyer_role payload").split()
            values = [fields["event_id"],fields["channel"],fields["instrument"],fields["exchange_time_us"],
                      fields["server_time_us"],fields["received_at_utc_us"],stored_at,fields["sequence"],
                      fields["action"],fields["last_price"],fields["mark_price"],fields["index_price"],
                      fields["bid_price"],fields["ask_price"],fields["spread"],fields["trade_size"],
                      fields["volume"],fields["funding_rate"],fields["open_interest"],fields["resolution"],
                      fields["open"],fields["high"],fields["low"],fields["close"],
                      str(fields["checksum"]) if fields["checksum"] is not None else None,
                      fields["buyer_role"],fields["payload"]]
            inserted = conn.execute(f"INSERT OR IGNORE INTO btc_market_events({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",values).rowcount
            if not inserted:
                duplicates += 1
                continue
            persisted += 1
            last_event = fields
            if fields["exchange_time_us"] is not None:
                conn.execute("""UPDATE btc_market_stream_gaps SET first_event_after_us=?
                    WHERE id=(SELECT max(id) FROM btc_market_stream_gaps
                        WHERE reconnected_at_utc IS NOT NULL AND first_event_after_us IS NULL)""",
                    (fields["exchange_time_us"],))
            if fields["channel"] == "ob_updates":
                if not apply_orderbook_event(conn,fields) and reconnect_requested is not None:
                    reconnect_requested.set()
            elif paper_active and paper_ready and fields["channel"] == "trades" and fields["instrument"] == "BTCUSD":
                import btc_paper_positions
                conn.execute("SAVEPOINT btc_paper_monitor")
                try:
                    paper_monitor_succeeded |= bool(btc_paper_positions.monitor_trade(conn, fields["event_id"]))
                    conn.execute("RELEASE btc_paper_monitor")
                except Exception as error:
                    conn.execute("ROLLBACK TO btc_paper_monitor")
                    conn.execute("RELEASE btc_paper_monitor")
                    conn.execute("""UPDATE btc_paper_position_health SET state='blocked',last_error_utc=?,
                        error=? WHERE id=1""", (time.time(), type(error).__name__))
                    print("BTC paper-position monitoring blocked:", type(error).__name__, file=sys.stderr, flush=True)
                    paper_ready = False
        if paper_monitor_succeeded:
            conn.execute("UPDATE btc_paper_position_health SET last_success_utc=?,error=NULL WHERE id=1",
                         (time.time(),))
        if last_event:
            conn.execute("""UPDATE btc_market_stream_health SET last_event_received_utc=?,
                last_exchange_time_us=?,last_channel=?,persisted_events=persisted_events+?,
                duplicate_events=duplicate_events+?,queue_depth=?,updated_at_utc=? WHERE id=1""",
                (last_event["received_at_utc_us"]/1e6,last_event["exchange_time_us"],last_event["channel"],
                 persisted,duplicates,queue_depth,time.time()))
        else:
            conn.execute("""UPDATE btc_market_stream_health SET duplicate_events=duplicate_events+?,
                queue_depth=?,updated_at_utc=? WHERE id=1""",(duplicates,queue_depth,time.time()))
    return persisted


def stream_summary(database):
    path=Path(database).resolve()
    with closing(sqlite3.connect(f"file:{path}?mode=ro",uri=True,timeout=3)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_market_stream_health'").fetchone():
            return {"state":"not initialized","events":0,"gaps":0}
        row=conn.execute("SELECT * FROM btc_market_stream_health WHERE id=1").fetchone()
        if row is None:
            return {"state":"not initialized","events":0,"gaps":0}
        names=[item[1] for item in conn.execute("PRAGMA table_info(btc_market_stream_health)")]
        health=dict(zip(names,row))
        latency=conn.execute("""SELECT (persisted_at_utc_us-received_at_utc_us)/1000.0
            FROM btc_market_events ORDER BY received_at_utc_us DESC LIMIT 1000""").fetchall()
        gaps=conn.execute("SELECT count(*) FROM btc_market_stream_gaps").fetchone()[0]
        books=[dict(zip(("instrument","sequence","valid","reason"),book)) for book in conn.execute(
            "SELECT instrument,sequence,valid,reason FROM btc_market_orderbook_state")]
        supervisor = None
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_worker_supervisor_health'").fetchone():
            row = conn.execute("""SELECT state,updated_at_utc,children_json,restart_counts_json,last_error
                FROM btc_worker_supervisor_health WHERE id=1""").fetchone()
            if row:
                children = json.loads(row[2])
                healthy = row[0] == "running" and bool(children) and all(
                    state == "running" for state in children.values())
                supervisor = {"state":row[0],"updated_at_utc":row[1],
                    "children":children,"restart_counts":json.loads(row[3]),
                    "worker_healthy":healthy,"error_present":not healthy,
                    "last_error_present":bool(row[4]),"last_error":row[4]}
        cutoff=int((time.time()-86400)*1_000_000)
        day_events,day_payload=conn.execute("""SELECT count(*),coalesce(sum(length(payload)),0)
            FROM btc_market_events WHERE received_at_utc_us>=?""",(cutoff,)).fetchone()
    wal=Path(str(path)+"-wal")
    database_bytes=path.stat().st_size if path.exists() else 0
    wal_bytes=wal.stat().st_size if wal.exists() else 0
    free_bytes=shutil.disk_usage(path.parent).free
    values=sorted(max(0,float(item[0])) for item in latency if item[0] is not None and math.isfinite(item[0]))
    percentile=lambda p: values[min(len(values)-1,math.ceil(p*len(values))-1)] if values else None
    return {"state":health["state"],"last_event_received_utc":health["last_event_received_utc"],
        "last_exchange_time_us":health["last_exchange_time_us"],"last_channel":health["last_channel"],
        "persisted_events":health["persisted_events"],"duplicate_events":health["duplicate_events"],
        "reconnects":health["reconnects"],"queue_depth":health["queue_depth"],"error":health["error"],
        "gaps":gaps,"orderbooks":books,"latency_ms":{"samples":len(values),"p50":percentile(.50),
            "p95":percentile(.95),"p99":percentile(.99)},
        "supervisor":supervisor,
        "storage":{"database_bytes":database_bytes,"wal_bytes":wal_bytes,
            "free_disk_bytes":free_bytes,"events_24h":day_events,"raw_payload_bytes_24h":day_payload}}


def _record_storage_error(database, error):
    try:
        with closing(sqlite3.connect(database, timeout=5)) as conn, conn:
            conn.execute("""UPDATE btc_market_stream_health SET state='storage_error',error=?,updated_at_utc=?
                WHERE id=1""", (str(error)[:240],time.time()))
    except sqlite3.Error:
        pass


def _error_label(error):
    if isinstance(error, sqlite3.Error):
        return f"{type(error).__name__}/{getattr(error, 'sqlite_errorname', 'SQLITE_ERROR')}"
    return type(error).__name__


def _is_sqlite_busy(error):
    if not isinstance(error, sqlite3.OperationalError):
        return False
    code = getattr(error, "sqlite_errorcode", None)
    if code is not None and code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return True
    message = str(error).lower()
    return "database is locked" in message or "database is busy" in message


def _writer(database, events, stop, reconnect_requested):
    batch=[]
    writer_conn=None
    busy_delay=.1
    try:
        while not stop.is_set() or not events.empty() or batch:
            if writer_conn is None:
                try:
                    writer_conn=sqlite3.connect(database,timeout=15)
                    writer_conn.execute("PRAGMA synchronous=FULL")
                    writer_conn.execute("PRAGMA foreign_keys=ON")
                    writer_conn.execute("PRAGMA busy_timeout=15000")
                except (OSError,sqlite3.Error) as error:
                    if writer_conn is not None:
                        writer_conn.close()
                        writer_conn=None
                    if _is_sqlite_busy(error):
                        if MARKET_BUSY_RETRY_ENABLED:
                            print("BTC storage connection is busy; retrying without reconnecting market feed:",
                                  _error_label(error),file=sys.stderr,flush=True)
                            time.sleep(busy_delay)
                            busy_delay=min(5.0,busy_delay*2)
                            continue
                    print("BTC market storage unavailable; waiting to reconnect:",_error_label(error),file=sys.stderr,flush=True)
                    if not MARKET_BUSY_RETRY_ENABLED:
                        reconnect_requested.set()
                    _record_storage_error(database,error)
                    time.sleep(1)
                    continue
            if not batch:
                try:
                    batch.append(events.get(timeout=.5))
                except Empty:
                    continue
            deadline=time.monotonic()+FLUSH_SECONDS
            while len(batch)<BATCH_SIZE and time.monotonic()<deadline:
                try:
                    batch.append(events.get(timeout=max(.001,deadline-time.monotonic())))
                except Empty:
                    break
            try:
                if shutil.disk_usage(Path(database).parent).free < MIN_FREE_BYTES:
                    raise OSError("BTC event store paused below the 2 GiB free-space reserve")
                persist_batch(database,batch,events.qsize(),reconnect_requested,_connection=writer_conn)
                busy_delay=.1
            except Exception as error:
                print("BTC market storage unavailable; retaining queued batch:",_error_label(error),file=sys.stderr,flush=True)
                if _is_sqlite_busy(error):
                    if MARKET_BUSY_RETRY_ENABLED:
                        time.sleep(busy_delay)
                        busy_delay=min(5.0,busy_delay*2)
                        continue
                if not MARKET_BUSY_RETRY_ENABLED:
                    reconnect_requested.set()
                try:
                    writer_conn.close()
                except sqlite3.Error:
                    pass
                writer_conn=None
                _record_storage_error(database,error)
                time.sleep(1)
                continue
            for _ in batch:
                events.task_done()
            batch.clear()
    finally:
        if writer_conn is not None:
            writer_conn.close()


def _run_market_stream(database, alive=lambda: True, socket_factory=None, set_active_socket=None):
    """Run one public Delta stream; database writes are batched off the socket thread."""
    path=Path(database).resolve()
    lock_path=path.parent/"btc-market-stream.lock"
    with lock_path.open("ab") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with closing(sqlite3.connect(path,timeout=15)) as conn, conn:
            initialize(conn)
            recover_worker(conn)
    events=Queue(maxsize=QUEUE_SIZE)
    stop=threading.Event()
    reconnect_requested=threading.Event()
    writer=threading.Thread(target=_writer,args=(path,events,stop,reconnect_requested),daemon=False,
                            name="btc-market-storage")
    writer.start()
    if socket_factory is None:
        try:
            import websocket
            socket_factory=websocket.WebSocketApp
        except ImportError as error:
            events.put({"_control":"dependency_missing","at":time.time(),"error":type(error).__name__})
            stop.set()
            writer.join(timeout=5)
            return
    delay=2
    paused=False
    connected_once=False
    enable_cache={"checked":0.0,"value":False}
    def enabled():
        checked_at=time.monotonic()
        if checked_at-enable_cache["checked"] < 5:
            return enable_cache["value"]
        try:
            with closing(sqlite3.connect(f"file:{path}?mode=ro",uri=True,timeout=3)) as conn:
                row=conn.execute("SELECT monitoring FROM btc_specialist WHERE id=1").fetchone()
            enable_cache["value"]=bool(row and row[0])
        except sqlite3.Error:
            enable_cache["value"]=False
        enable_cache["checked"]=checked_at
        return enable_cache["value"]
    try:
        while alive():
            if not enabled():
                if not paused:
                    events.put({"_control":"paused","at":time.time()})
                    paused=True
                time.sleep(5)
                continue
            paused=False
            if connected_once:
                events.put({"_control":"reconnecting","at":time.time()})
            connected_at=time.monotonic()
            events.put({"_control":"connecting","at":time.time()})
            last_error={"text":""}
            def on_open(ws):
                ws.send(json.dumps(subscription(),separators=(",",":")))
                events.put({"_control":"connected","at":time.time()})
            def on_message(ws,message):
                if not alive() or not enabled():
                    ws.close()
                    return
                event=normalize_message(message)
                if event is not None:
                    try:
                        events.put_nowait(event)
                    except Full:
                        reconnect_requested.set()
                        ws.close()
                        events.put(event)
                if reconnect_requested.is_set():
                    ws.close()
            def on_error(ws,error):
                last_error["text"]=str(error)[:200]
                events.put({"_control":"error","at":time.time(),"error":last_error["text"] or type(error).__name__})
            def on_close(ws,status,message):
                normal=status==1000 and not message
                last_error["text"]="" if normal else str(message or status or "closed")[:200]
                events.put({"_control":"disconnected","at":time.time(),
                            "error":last_error["text"] or None})
            ws=socket_factory(URL,on_open=on_open,on_message=on_message,on_error=on_error,on_close=on_close)
            if set_active_socket is not None:
                set_active_socket(ws)
            reconnect_requested.clear()
            try:
                ws.run_forever(ping_interval=30,ping_timeout=5,ping_payload="ping")
            except (OSError,RuntimeError,ValueError) as error:
                last_error["text"]=str(error)[:200]
                events.put({"_control":"error","at":time.time(),"error":last_error["text"]})
            finally:
                if set_active_socket is not None:
                    set_active_socket(None)
            if not alive():
                break
            duration=time.monotonic()-connected_at
            connected_once=True
            if reconnect_requested.is_set():
                delay=2
            elif duration>=300:
                delay=2
            elif "429" in last_error["text"] or "rate limit" in last_error["text"].lower():
                delay=300
            else:
                delay=min(300,max(60,delay*2))
            time.sleep(delay)
    finally:
        stop.set()
        # Do not return while accepted market evidence remains only in memory.
        # The writer retains failed batches and retries until the store recovers.
        writer.join()


def _record_worker_error(database, error):
    try:
        with closing(sqlite3.connect(database, timeout=5)) as conn, conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_market_stream_health'").fetchone():
                conn.execute("UPDATE btc_market_stream_health SET state='worker_error',error=?,updated_at_utc=? WHERE id=1",
                             (type(error).__name__,time.time()))
    except (OSError,sqlite3.Error):
        pass


def run_market_stream(database, alive=lambda: True, socket_factory=None, set_active_socket=None):
    """Restart the public stream after unexpected worker errors with bounded backoff."""
    delay=2
    while alive():
        try:
            _run_market_stream(database,alive,socket_factory,set_active_socket)
            return
        except Exception as error:
            _record_worker_error(database,error)
            print("BTC market worker failed; retrying:",type(error).__name__,file=sys.stderr,flush=True)
            if not alive():
                return
            time.sleep(delay)
            delay=min(60,delay*2)


def main():
    parser=argparse.ArgumentParser(description="Run the read-only Delta BTC market persistence worker.")
    parser.add_argument("--database",default=str(Path(__file__).resolve().parent/".jarvis/specialists.db"),
                        help="existing Jarvis SQLite database")
    path=Path(parser.parse_args().database).expanduser().resolve()
    if not path.is_file():
        parser.error("database does not exist; refusing to initialize a new Jarvis account")
    uri=path.as_uri()+"?mode=ro"
    try:
        with closing(sqlite3.connect(uri,uri=True,timeout=3)) as conn:
            row=conn.execute("SELECT monitoring FROM btc_specialist WHERE id=1").fetchone()
    except sqlite3.Error:
        parser.error("BTC specialist control state is unavailable")
    if not row or not row[0]:
        parser.error("BTC monitoring is not enabled by the owner")
    stop=threading.Event()
    active={"socket":None}
    def set_active_socket(ws):
        active["socket"]=ws
    def request_stop(*_):
        stop.set()
        ws=active["socket"]
        if ws is not None:
            try:
                ws.close()
            except (OSError,RuntimeError):
                pass
    signal.signal(signal.SIGINT,request_stop)
    signal.signal(signal.SIGTERM,request_stop)
    run_market_stream(path,alive=lambda:not stop.is_set(),set_active_socket=set_active_socket)


if __name__ == "__main__":
    main()
