"""Persistent read-only BTC specialist and its evidence-producing tools."""
from contextlib import closing
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import threading
from statistics import mean
from btc_evidence import historical_evidence, local_resources, spot_prices, utc
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


MARKET = "https://api.india.delta.exchange/v2"
CADENCE = 300
PROFILE = "Cross-check BTC/USD spot data from Coinbase and Gemini. Review Delta perpetual data and existing local candle databases. Read-only research and paper analysis."
PLAN = ("Discover local BTC and ScalpMind components", "Verify Delta BTCUSD ticker",
        "Analyze completed hourly candles", "Persist evidence and schedule approved monitoring")


class FixedEndpoint(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def public_market(path):
    with build_opener(ProxyHandler({}), FixedEndpoint()).open(MARKET + path, timeout=8) as response:
        payload = json.loads(response.read(512_001))
    if payload.get("success") is not True:
        raise ValueError("Delta returned an unsuccessful market response")
    return payload["result"]


def price(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Market response contains an invalid price")
    return value


def discover_btc(root):
    found = []
    for directory in [root, *(root / name for name in ("development", "projects", "agents"))]:
        if directory.is_symlink() or not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            if not path.is_symlink() and re.fullmatch(r"(?:btc|bitcoin|scalp[-_ ]?mind)[\w .-]*", path.name, re.I):
                found.append(str(path.relative_to(root)))
    return found[:60]


class BtcSpecialist:
    def __init__(self, database, workspace, *, market_enabled, memory=lambda _: []):
        self.database = database
        self.workspace = workspace
        self.market_enabled = market_enabled
        self.memory = memory

    def db(self):
        connection = sqlite3.connect(self.database, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("""CREATE TABLE IF NOT EXISTS btc_specialist (
            id integer PRIMARY KEY CHECK(id=1), state text NOT NULL, projects text NOT NULL,
            monitoring integer NOT NULL DEFAULT 0, generation integer NOT NULL DEFAULT 0,
            due real, updated real NOT NULL, error text, evidence text
        )""")
        connection.execute("""CREATE TABLE IF NOT EXISTS btc_runs (
            id integer PRIMARY KEY, at real NOT NULL, state text NOT NULL, detail text NOT NULL
        )""")
        return connection

    def hire(self):
        projects = local_resources() + [{"name": item, "kind": "workspace component", "location": str(self.workspace / item), "permission": "read-only"} for item in discover_btc(self.workspace)]
        with closing(self.db()) as connection, connection:
            connection.execute("""INSERT INTO btc_specialist(id,state,projects,updated)
                VALUES(1,'registered',?,?)
                ON CONFLICT(id) DO UPDATE SET projects=excluded.projects""", (json.dumps(projects), time.time()))
            row = connection.execute("SELECT state,due,updated,evidence FROM btc_specialist WHERE id=1").fetchone()
            if row["state"] != "running" and row["due"] is None and (
                not row["evidence"] or time.time() - row["updated"] >= 60
            ):
                self.record(connection, "registered", "BTC research specialist registered with read-only tool limits")
                self.record(connection, "configuring", "Existing workspace and Desktop project evidence collected")
                connection.execute("UPDATE btc_specialist SET state=?,due=? WHERE id=1",
                                   ("configuring" if self.market_enabled else "blocked",
                                    time.time() if self.market_enabled else None))
        return self.status()

    def status(self):
        with closing(self.db()) as connection:
            row = connection.execute("SELECT * FROM btc_specialist WHERE id=1").fetchone()
            if row is None:
                return None
            status = dict(row)
            status["runs"] = [dict(run) for run in connection.execute(
                "SELECT * FROM btc_runs ORDER BY id DESC LIMIT 12")]
        status["projects"] = json.loads(status["projects"])
        status["evidence"] = json.loads(status["evidence"]) if status["evidence"] else None
        status.update(profile=PROFILE, plan=PLAN, source=MARKET, interval=CADENCE,
                      market_enabled=self.market_enabled)
        return status

    def configure(self, monitoring):
        if monitoring and not self.market_enabled:
            raise RuntimeError("Public market access is disabled in this Jarvis instance")
        with closing(self.db()) as connection, connection:
            if not connection.execute("""UPDATE btc_specialist SET monitoring=?, due=?,
                state=?, generation=generation+1, updated=?, error=NULL WHERE id=1""",
                (int(monitoring), time.time() if monitoring else None,
                 "queued" if monitoring else "paused", time.time())).rowcount:
                raise ValueError("Hire the BTC specialist first")

    def record(self, connection, state, detail):
        connection.execute("INSERT INTO btc_runs(at,state,detail) VALUES(?,?,?)",
                           (time.time(), state, detail))

    def step(self):
        if not self.market_enabled:
            return False
        started = time.time()
        with closing(self.db()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("""SELECT generation FROM btc_specialist
                WHERE id=1 AND due<=? AND state!='running' """, (started,)).fetchone()
            if not row:
                return False
            generation = row["generation"]
            connection.execute("""UPDATE btc_specialist SET state='running', updated=?,
                due=NULL WHERE id=1""", (started,))
            self.record(connection, "running", "Checking public ticker and hourly candle data")
        try:
            for attempt in range(2):
                try:
                    evidence = self.collect(started, lambda state, detail: self.log_progress(state, detail))
                    facts = self.memory("BTC ScalpMind Delta project previous decisions")
                    evidence["reference_records"] = [
                        {"category": f.get("category"), "key": f.get("key")}
                        for f in facts
                    ]
                    break
                except (TimeoutError, URLError) as error:
                    if attempt or isinstance(error, HTTPError) and error.code not in {429, 500, 502, 503, 504}:
                        raise
                    with closing(self.db()) as connection, connection:
                        self.record(connection, "retry", type(error).__name__)
            state, error = "idle", None
        except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError) as failure:
            evidence = None
            state, error = "failed", f"{type(failure).__name__}: {failure}"
        saved = False
        with closing(self.db()) as connection, connection:
            if connection.execute("""UPDATE btc_specialist SET state=?, updated=?, error=?,
                    evidence=coalesce(?, evidence),due=CASE WHEN monitoring=1 THEN ? ELSE NULL END
                    WHERE id=1 AND generation=?""",
                    (state, time.time(), error, json.dumps(evidence) if evidence else None,
                     time.time() + CADENCE, generation)).rowcount:
                if evidence:
                    saved = True
                    self.record(connection, "completed", "Independently cross-checked spot price and local historical evidence")
                self.record(connection, state, error or "Specialist ready for future read-only work")
        if saved:
            from btc_quant import record_observation
            try:
                record_observation(self.database, evidence["spot"])
            except (OSError, ValueError, KeyError, sqlite3.Error) as error:
                self.log_progress("warning", "BTC research journal unavailable: " + type(error).__name__)
        return True

    def log_progress(self, state, detail):
        with closing(self.db()) as connection, connection:
            self.record(connection, state, detail)

    def start(self, *, start_market_workers=True):
        with closing(self.db()) as connection, connection:
            changed = connection.execute("UPDATE btc_specialist SET state='configuring',due=? WHERE state='running'",
                                         (time.time(),)).rowcount
            if changed:
                self.record(connection, "configuring", "Recovered interrupted read-only work")
        def loop():
            while True:
                try:
                    self.step()
                except sqlite3.Error:
                    time.sleep(2)
                time.sleep(1)
        threading.Thread(target=loop, daemon=True, name="btc-specialist").start()
        if not start_market_workers:
            return
        from btc_minute import run_monitor
        threading.Thread(target=run_monitor, args=(self.database, public_market),
                         daemon=True, name="btc-minute-monitor").start()
        from btc_market_stream import run_market_stream
        threading.Thread(target=run_market_stream, args=(self.database,),
                         daemon=True, name="btc-market-stream").start()

    @staticmethod
    def collect(started, report=lambda *_: None):
        spot = spot_prices(time.time())
        report("connected", "Coinbase and Gemini public market feeds responded")
        report("verified", "Spot quotes passed instrument, freshness and price-agreement checks")
        history = historical_evidence()
        report("running", "Analyzed bounded historical samples from existing read-only SQLite databases")
        delta = {}
        try:
            delta = BtcSpecialist.delta(started)
        except (OSError, ValueError, KeyError, TypeError) as error:
            delta = {"status": "unavailable", "error": type(error).__name__,
                     "source": MARKET + "/tickers/BTCUSD"}
        return {"spot": spot, "historical": history, "delta": delta, "collected_at": utc(time.time()),
                "limitations": "Local historical samples cover prior periods. Delta perpetual data differs from spot. No trading or forecast.",
                "model_tokens": 0, "paid_api_requests": 0}

    @staticmethod
    def delta(started):
        ticker = public_market("/tickers/BTCUSD")
        if ticker["symbol"] != "BTCUSD":
            raise ValueError("Ticker did not match BTCUSD")

        end = int(started) // 3600 * 3600
        start = end - 24 * 3600
        query = f"/history/candles?resolution=1h&symbol=BTCUSD&start={start}&end={end}"
        candles = {}
        for candle in public_market(query):
            timestamp = int(candle["time"])
            if start <= timestamp < end and timestamp % 3600 == 0:
                candles[timestamp] = price(candle["close"])
        if sorted(candles) != list(range(start, end, 3600)):
            raise ValueError("Expected 24 consecutive completed hourly candles")
        closes = [candles[timestamp] for timestamp in sorted(candles)]
        def optional_float(value):
            try:
                result = float(value)
            except (TypeError, ValueError):
                return None
            return result if math.isfinite(result) else None

        return {"ticker": MARKET + "/tickers/BTCUSD", "candles": MARKET + query,
                "collected_at": time.time(), "symbol": "BTCUSD", "unit": "USD",
                "mark_price": price(ticker["mark_price"]), "contract_type": ticker.get("contract_type"),
                "funding_rate_percent": optional_float(ticker.get("funding_rate")),
                "open_interest": optional_float(ticker.get("oi")),
                "best_bid": optional_float((ticker.get("quotes") or {}).get("best_bid")),
                "best_ask": optional_float((ticker.get("quotes") or {}).get("best_ask")),
                "contract_volume": optional_float(ticker.get("volume")),
                "last_trade_at": ticker.get("time"), "response_at": utc(int(ticker["timestamp"]) / 1_000_000),
                "completed_hourly_samples": len(closes),
                "mean_close": mean(closes), "low_close": min(closes),
                "high_close": max(closes), "change_percent": (closes[-1] / closes[0] - 1) * 100}
