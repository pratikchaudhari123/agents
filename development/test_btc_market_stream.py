from contextlib import closing
import json
from pathlib import Path
import signal
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from io import StringIO
from queue import Queue
from unittest.mock import patch

import btc_market_stream as stream
from btc_market_stream import (
    CHANNELS,
    _valid_levels,
    normalize_message,
    orderbook_checksum,
    persist_batch,
    recover_worker,
    initialize,
    stream_summary,
    subscription,
    run_market_stream,
)


class DeltaMarketStreamTests(unittest.TestCase):
    def test_writer_batch_window_is_bounded_to_one_second(self):
        self.assertGreater(stream.FLUSH_SECONDS, 0)
        self.assertLessEqual(stream.FLUSH_SECONDS, 1.0)

    def test_subscription_uses_public_btc_market_channels(self):
        channels = subscription()["payload"]["channels"]
        names = {item["name"] for item in channels}
        self.assertEqual(names, {item["name"] for item in CHANNELS})
        self.assertIn("trades", names)
        self.assertIn("ob_updates", names)
        self.assertIn("funding_rate", names)
        self.assertIn("candlestick_1d", names)

    def test_normalizes_market_fields_and_preserves_original_payload(self):
        message = {
            "type": "ticker", "sy": "BTCUSD", "sp": "68010.5", "ts": 1775801092453559,
            "d": [{"s": "BTCUSD", "m": "68005", "oi": ["537395", "100"],
                   "q": ["68012", "4", "68010", "5", None]}],
        }
        event = normalize_message(message, received_at=1775801092.5)
        self.assertEqual(event["instrument"], "BTCUSD")
        self.assertEqual(event["mark_price"], 68005)
        self.assertEqual(event["index_price"], 68010.5)
        self.assertEqual((event["ask_price"], event["bid_price"], event["spread"]), (68012, 68010, 2))
        self.assertEqual(event["open_interest"], 537395)
        self.assertIsNone(event["exchange_time_us"])
        self.assertEqual(event["server_time_us"], 1775801092453559)
        self.assertEqual(json.loads(event["payload"]), message)

    def test_mark_price_channel_stores_the_documented_price_field_as_mark(self):
        raw = '{ "type":"mark_price", "sy":"MARK:BTCUSD", "p":"68005.25", "ts":1775814170680883 }'
        event = normalize_message(raw, received_at=1775814171)
        self.assertEqual(event["mark_price"], 68005.25)
        self.assertIsNone(event["last_price"])
        self.assertEqual(event["payload"], raw)

    def test_nonfinite_json_number_is_ignored_and_original_retained(self):
        raw = '{"type":"trades","sy":"BTCUSD","p":NaN}'
        event = normalize_message(raw, received_at=1775814171)
        self.assertEqual(event["channel"], "trades")
        self.assertIsNone(event["last_price"])
        self.assertEqual(event["payload"], raw)

    def test_event_writes_are_idempotent_and_control_gaps_are_durable(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "market.db"
            trade = normalize_message({"type": "trades", "sy": "BTCUSD", "p": "68000", "s": 2,
                                       "t": 1775800366578410, "ts": 1775800367003029})
            self.assertEqual(persist_batch(database, [trade, trade]), 1)
            with closing(sqlite3.connect(database)) as conn, conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM btc_market_events").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT duplicate_events FROM btc_market_stream_health").fetchone()[0], 1)
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE btc_market_events SET last_price=1")
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM btc_market_events")
                conn.commit()
                persist_batch(database, [{"_control": "disconnected", "at": 10, "error": "fixture"}])
                persist_batch(database, [{"_control": "connected", "at": 12}])
            summary=stream_summary(database)
            self.assertEqual(summary["gaps"], 1)
            self.assertGreater(summary["storage"]["database_bytes"], 0)
            self.assertEqual(summary["storage"]["events_24h"], 1)

    def test_supervisor_health_separates_running_workers_from_retained_last_error(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "market.db"
            with closing(sqlite3.connect(database)) as conn, conn:
                initialize(conn)
                conn.execute("""CREATE TABLE btc_worker_supervisor_health(
                    id INTEGER PRIMARY KEY,state TEXT,updated_at_utc REAL,children_json TEXT,
                    restart_counts_json TEXT,last_error TEXT)""")
                children = {name: "running" for name in (
                    "market_stream", "minute_candles", "openai_research", "paper_learning")}
                conn.execute("INSERT INTO btc_worker_supervisor_health VALUES(1,'running',1,?,?,?)",
                    (json.dumps(children), json.dumps({"openai_research": 1}),
                     "openai_research exited with status -15"))
            recovered = stream_summary(database)["supervisor"]
            self.assertTrue(recovered["worker_healthy"])
            self.assertFalse(recovered["error_present"])
            self.assertTrue(recovered["last_error_present"])
            self.assertEqual(recovered["last_error"], "openai_research exited with status -15")

            with closing(sqlite3.connect(database)) as conn, conn:
                children["openai_research"] = "stopped"
                conn.execute("UPDATE btc_worker_supervisor_health SET state='degraded',children_json=?",
                    (json.dumps(children),))
            degraded = stream_summary(database)["supervisor"]
            self.assertFalse(degraded["worker_healthy"])
            self.assertTrue(degraded["error_present"])

    def test_reconnect_gap_records_first_post_reconnect_exchange_time(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "market.db"
            before_gap = normalize_message({"type": "trades", "sy": "BTCUSD", "p": "68000",
                "s": 1, "t": 111, "trade_id": "before-gap"}, received_at=10)
            after_reconnect = normalize_message({"type": "trades", "sy": "BTCUSD", "p": "68001",
                "s": 1, "t": 222, "trade_id": "after-reconnect"}, received_at=31)
            later = normalize_message({"type": "trades", "sy": "BTCUSD", "p": "68002",
                "s": 1, "t": 333, "trade_id": "later"}, received_at=32)

            persist_batch(database, [before_gap])
            persist_batch(database, [{"_control": "disconnected", "at": 20, "error": "fixture"}])
            persist_batch(database, [{"_control": "connected", "at": 30}])
            with closing(sqlite3.connect(database)) as conn:
                self.assertEqual(conn.execute(
                    "SELECT first_event_after_us FROM btc_market_stream_gaps").fetchone()[0], None)

            persist_batch(database, [after_reconnect])
            persist_batch(database, [later])
            with closing(sqlite3.connect(database)) as conn:
                self.assertEqual(conn.execute(
                    "SELECT first_event_after_us FROM btc_market_stream_gaps").fetchone()[0], 222_000_000)

    def test_worker_restart_records_a_gap_if_no_close_callback_was_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "market.db"
            with closing(sqlite3.connect(database)) as conn, conn:
                initialize(conn)
                conn.execute("""UPDATE btc_market_stream_health SET state='connected',
                    last_event_received_utc=100,updated_at_utc=101 WHERE id=1""")
                recover_worker(conn)
                self.assertEqual(conn.execute("SELECT state FROM btc_market_stream_health").fetchone()[0],"starting")
                self.assertEqual(conn.execute("SELECT count(*) FROM btc_market_stream_gaps").fetchone()[0],1)

    def test_orderbook_snapshot_update_checksum_and_sequence_gap(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "market.db"
            asks = [["100.00", "23"], ["100.05", "34"]]
            bids = [["99.04", "87"], ["98.65", "102"], ["98.30", "16"]]
            checksum = orderbook_checksum(_valid_levels(asks), _valid_levels(bids))
            snapshot = normalize_message({"type": "ob_updates", "sy": "BTCUSD", "action": "snapshot",
                                          "seq": 6199, "a": asks, "b": bids, "cs": checksum,
                                          "ts": 1775800367003029})
            persist_batch(database, [snapshot])
            next_asks = [["100.00", "23"], ["100.05", "40"]]
            next_bids = [["98.65", "102"], ["98.30", "16"]]
            next_checksum = orderbook_checksum(_valid_levels(next_asks), _valid_levels(next_bids))
            update = normalize_message({"type": "ob_updates", "sy": "BTCUSD", "action": "update",
                                        "seq": 6200, "a": [["100.05", "40"]],
                                        "b": [["99.04", "0"]], "cs": next_checksum,
                                        "ts": 1775800368003029})
            persist_batch(database, [update])
            with closing(sqlite3.connect(database)) as conn, conn:
                valid = conn.execute("SELECT valid,sequence FROM btc_market_orderbook_state").fetchone()
                self.assertEqual(valid, (1, 6200))
            gap = normalize_message({"type": "ob_updates", "sy": "BTCUSD", "action": "update",
                                     "seq": 6202, "a": [], "b": [], "cs": next_checksum,
                                     "ts": 1775800369003029})
            reconnect = threading.Event()
            persist_batch(database, [gap], reconnect_requested=reconnect)
            with closing(sqlite3.connect(database)) as conn, conn:
                valid, reason = conn.execute("SELECT valid,reason FROM btc_market_orderbook_state").fetchone()
            self.assertEqual(valid, 0)
            self.assertEqual(reason, "order-book sequence gap")
            self.assertTrue(reconnect.is_set())

    def test_worker_subscribes_persists_events_and_shuts_down_cleanly(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "market.db"
            with closing(sqlite3.connect(database)) as conn, conn:
                conn.execute("CREATE TABLE btc_specialist(id INTEGER PRIMARY KEY,monitoring INTEGER)")
                conn.execute("INSERT INTO btc_specialist VALUES (1,1)")
            state = {"alive": True, "sent": []}

            class FakeSocket:
                def __init__(self, url, **callbacks):
                    self.callbacks = callbacks
                    self.url = url

                def send(self, message):
                    state["sent"].append(json.loads(message))

                def close(self):
                    return None

                def run_forever(self, **options):
                    self.callbacks["on_open"](self)
                    for index, price in enumerate(("68000","68001","67999")):
                        self.callbacks["on_message"](self,json.dumps({"type":"trades","sy":"BTCUSD",
                            "p":price,"s":1,"t":1775800366578410+index,"ts":1775800367003029,
                            "trade_id":index}))
                    self.callbacks["on_close"](self,1000,"fixture end")
                    state["alive"] = False

            active=[]
            with patch("btc_market_stream.sqlite3.connect", wraps=sqlite3.connect) as connect:
                run_market_stream(database,alive=lambda:state["alive"],socket_factory=FakeSocket,
                                  set_active_socket=active.append)
            report=stream_summary(database)
            self.assertEqual(state["sent"][0]["type"],"subscribe")
            self.assertEqual(report["persisted_events"],3)
            self.assertEqual(report["state"],"disconnected")
            self.assertEqual(report["gaps"],1)
            self.assertEqual(len(active),2)
            self.assertIsInstance(active[0],FakeSocket)
            self.assertIsNone(active[1])
            self.assertLessEqual(connect.call_count,4)

    def test_process_shutdown_signal_closes_socket_and_exits_drain_loop(self):
        with tempfile.TemporaryDirectory() as folder:
            database=Path(folder)/"market.db"
            with closing(sqlite3.connect(database)) as conn, conn:
                conn.execute("CREATE TABLE btc_specialist(id INTEGER PRIMARY KEY,monitoring INTEGER)")
                conn.execute("INSERT INTO btc_specialist VALUES (1,1)")
            handlers={}
            socket_state={"closed":False}
            class ActiveSocket:
                def close(self):
                    socket_state["closed"]=True
            def run(path, *, alive, set_active_socket):
                set_active_socket(ActiveSocket())
                handlers[signal.SIGTERM](signal.SIGTERM,None)
                self.assertFalse(alive())
                self.assertTrue(socket_state["closed"])
                set_active_socket(None)
            with patch.object(sys,"argv",["btc_market_stream.py","--database",str(database)]), \
                    patch.object(stream.signal,"signal",side_effect=lambda sig,handler:handlers.update({sig:handler})), \
                    patch.object(stream,"run_market_stream",side_effect=run):
                stream.main()

    def test_graceful_disconnect_waits_for_transient_storage_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "market.db"
            with closing(sqlite3.connect(database)) as conn, conn:
                conn.execute("CREATE TABLE btc_specialist(id INTEGER PRIMARY KEY,monitoring INTEGER)")
                conn.execute("INSERT INTO btc_specialist VALUES (1,1)")
            state = {"alive": True}

            class FakeSocket:
                def __init__(self, url, **callbacks):
                    self.callbacks = callbacks

                def send(self, message):
                    return None

                def close(self):
                    return None

                def run_forever(self, **options):
                    self.callbacks["on_open"](self)
                    self.callbacks["on_message"](self, json.dumps({"type":"trades","sy":"BTCUSD",
                        "p":"68000","s":1,"t":1775800366578410,"trade_id":"shutdown-retry"}))
                    self.callbacks["on_close"](self,1000,"fixture end")
                    state["alive"] = False

            original = stream.persist_batch
            attempts = {"count": 0}

            def fail_once(*args, **kwargs):
                attempts["count"] += 1
                if attempts["count"] == 1:
                    raise sqlite3.OperationalError("temporary shutdown write failure")
                return original(*args, **kwargs)

            with patch("btc_market_stream.persist_batch", side_effect=fail_once), \
                    patch("btc_market_stream.time.sleep", return_value=None), \
                    redirect_stderr(StringIO()):
                run_market_stream(database, alive=lambda:state["alive"], socket_factory=FakeSocket)
            self.assertGreaterEqual(attempts["count"], 2)
            with closing(sqlite3.connect(database)) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM btc_market_events").fetchone()[0],1)

    def test_worker_retries_unexpected_socket_construction_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "market.db"
            with closing(sqlite3.connect(database)) as conn, conn:
                conn.execute("CREATE TABLE btc_specialist(id INTEGER PRIMARY KEY,monitoring INTEGER)")
                conn.execute("INSERT INTO btc_specialist VALUES(1,1)")
            state = {"alive": True, "attempts": 0}

            class FakeSocket:
                def __init__(self, url, **callbacks):
                    self.callbacks = callbacks

                def send(self, message):
                    return None

                def run_forever(self, **options):
                    self.callbacks["on_open"](self)
                    self.callbacks["on_message"](self,json.dumps({"type":"trades","sy":"BTCUSD",
                        "p":"68000","s":1,"t":1775800366578410,"ts":1775800367003029}))
                    self.callbacks["on_close"](self,1000,"fixture end")
                    state["alive"] = False

            def factory(url, **callbacks):
                state["attempts"] += 1
                if state["attempts"] == 1:
                    raise RuntimeError("temporary setup failure")
                return FakeSocket(url, **callbacks)

            with patch("btc_market_stream.time.sleep",return_value=None), redirect_stderr(StringIO()):
                run_market_stream(database,alive=lambda:state["alive"],socket_factory=factory)
            self.assertEqual(state["attempts"],2)
            self.assertEqual(stream_summary(database)["persisted_events"],1)

    def test_writer_retries_sqlite_busy_without_reconnecting_market_feed(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "market.db"
            with closing(sqlite3.connect(database)) as conn, conn:
                initialize(conn)
            event = normalize_message({"type":"trades", "sy":"BTCUSD", "p":"68000",
                "s":1, "t":1775800366578410, "trade_id":"retry"})
            events, stop, reconnect = Queue(maxsize=10), threading.Event(), threading.Event()
            events.put(event)
            original = stream.persist_batch
            real_connect = sqlite3.connect
            attempts = {"count":0}

            def fail_once(*args, **kwargs):
                attempts["count"] += 1
                if attempts["count"] == 1:
                    raise sqlite3.OperationalError("database is locked")
                return original(*args, **kwargs)

            with patch.object(stream, "MARKET_BUSY_RETRY_ENABLED", True), \
                    patch("btc_market_stream.persist_batch", side_effect=fail_once), \
                    patch("btc_market_stream.sqlite3.connect", wraps=real_connect) as connect, \
                    patch("btc_market_stream.time.sleep", return_value=None), \
                    redirect_stderr(StringIO()):
                writer = threading.Thread(target=stream._writer,
                    args=(database, events, stop, reconnect), daemon=True)
                writer.start()
                events.join()
                stop.set()
                writer.join(timeout=3)
            self.assertFalse(writer.is_alive())
            self.assertFalse(reconnect.is_set())
            self.assertEqual(connect.call_count, 1)
            self.assertGreaterEqual(attempts["count"],2)
            with closing(sqlite3.connect(database)) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM btc_market_events").fetchone()[0],1)

    def test_writer_retries_busy_database_connection_without_reconnecting_feed(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "market.db"
            with closing(sqlite3.connect(database)) as conn, conn:
                initialize(conn)
            event = normalize_message({"type":"trades", "sy":"BTCUSD", "p":"68000",
                "s":1, "t":1775800366578410, "trade_id":"connect-retry"})
            events, stop, reconnect = Queue(maxsize=10), threading.Event(), threading.Event()
            events.put(event)
            real_connect = sqlite3.connect
            attempts = {"count":0}

            def busy_once(*args, **kwargs):
                attempts["count"] += 1
                if attempts["count"] == 1:
                    raise sqlite3.OperationalError("database is locked")
                return real_connect(*args, **kwargs)

            with patch.object(stream, "MARKET_BUSY_RETRY_ENABLED", True), \
                    patch("btc_market_stream.sqlite3.connect", side_effect=busy_once), \
                    patch("btc_market_stream.time.sleep", return_value=None), \
                    redirect_stderr(StringIO()):
                writer = threading.Thread(target=stream._writer,
                    args=(database, events, stop, reconnect), daemon=True)
                writer.start()
                events.join()
                stop.set()
                writer.join(timeout=3)
            self.assertFalse(writer.is_alive())
            self.assertFalse(reconnect.is_set())
            self.assertEqual(attempts["count"],2)
            with closing(real_connect(database)) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM btc_market_events").fetchone()[0],1)

    def test_standalone_worker_requires_existing_database_and_owner_enable_flag(self):
        with tempfile.TemporaryDirectory() as folder, redirect_stderr(StringIO()):
            missing = Path(folder) / "missing.db"
            with patch("sys.argv", ["btc_market_stream.py", "--database", str(missing)]):
                with self.assertRaises(SystemExit):
                    stream.main()
            self.assertFalse(missing.exists())

            database = Path(folder) / "paused.db"
            with closing(sqlite3.connect(database)) as conn, conn:
                conn.execute("CREATE TABLE btc_specialist(id INTEGER PRIMARY KEY,monitoring INTEGER)")
                conn.execute("INSERT INTO btc_specialist VALUES(1,0)")
            with patch("sys.argv", ["btc_market_stream.py", "--database", str(database)]):
                with self.assertRaises(SystemExit):
                    stream.main()


if __name__ == "__main__":
    unittest.main()
