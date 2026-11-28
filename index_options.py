"""Read-only bridge to the existing loopback Angel One service."""
from datetime import datetime
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlencode
import json
import math
import os
import re
import sqlite3
import threading
import time
from zoneinfo import ZoneInfo

from angel_one_local import LOCAL_ANGEL, LocalAngelError

INDEXES = {"nifty": ("NIFTY 50", "/api/angel-one/nifty/chain"),
           "sensex": ("SENSEX", "/api/angel-one/sensex/chain")}
SESSION_PATH = "/api/angel-one/session/validate"
INTERVAL = 300
IST = ZoneInfo("Asia/Kolkata")


class BrokerError(RuntimeError):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def broker_get(path, session=None, expiry=None):
    if path not in {SESSION_PATH, *(entry[1] for entry in INDEXES.values())}:
        raise ValueError("Unsupported broker endpoint")
    headers = {"Accept": "application/json"}
    if session and re.fullmatch(r"[\w.~-]{1,4096}", session):
        headers["Cookie"] = "krishna_owner_session=" + session
    elif os.getenv("JARVIS_ANGEL_ONE_SERVICE_KEY"):
        headers["X-API-Key"] = os.environ["JARVIS_ANGEL_ONE_SERVICE_KEY"]
    connection = HTTPConnection("127.0.0.1", 4000, timeout=240 if path != SESSION_PATH else 6)
    try:
        connection.request("GET", path + ("?" + urlencode({"expiry": expiry}) if expiry else ""), headers=headers)
        response = connection.getresponse()
        if response.status in (401, 403):
            payload = json.loads(response.read(4096))
            reason = payload.get("error", "") if isinstance(payload, dict) else ""
            message = ("Sign in to the existing Jarvis workspace first, then open Angel One."
                       if reason.startswith(("Unauthorized:", "Invalid or expired owner session"))
                       else "The Angel One broker session needs sign-in or renewal in the existing workspace.")
            raise BrokerError(message, response.status)
        if response.status != 200:
            raise BrokerError(f"Angel One backend returned HTTP {response.status}.", response.status)
        data = json.loads(response.read(2_000_000))
        if not isinstance(data, dict):
            raise BrokerError("Unexpected response from the existing Angel One service.", 502)
        return data
    except (OSError, ValueError, HTTPException) as error:
        raise BrokerError("The existing Angel One service did not provide a usable response.", 503) from error
    finally:
        connection.close()


def session_status(session=None):
    if LOCAL_ANGEL.connected or (not session and not os.getenv("JARVIS_ANGEL_ONE_SERVICE_KEY")):
        try:
            direct = LOCAL_ANGEL.call("status")
        except LocalAngelError as error:
            return {"state": "unavailable", "detail": str(error), "direct": True, "configured": False}
        if direct.get("session_valid") is True:
            return {"state": "verified", "detail": "Angel One validated the direct market-data session.", "direct": True, "configured": True}
        return {"state": "sign-in required", "detail": "Use the Angel One PIN and authenticator code in this dashboard.",
                "direct": True, "configured": direct.get("configured") is True}
    try:
        data = broker_get(SESSION_PATH, session)
    except BrokerError as error:
        return {"state": "sign-in required" if error.status in (401, 403) else "unavailable", "detail": str(error)}
    if data.get("source") == "ANGEL_ONE_BACKEND" and data.get("session_valid") is True and data.get("connected") is True:
        return {"state": "verified", "detail": "The existing Angel One backend validated its market-data session."}
    if data.get("configured") is True:
        return {"state": "sign-in required", "detail": "Open the existing Angel One workspace and complete broker sign-in."}
    return {"state": "not configured", "detail": "The existing backend reports incomplete Angel One configuration."}


def finite(value):
    return value if isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value) else None


def summarize(data, earlier):
    if data.get("source") != "ANGEL_ONE" or data.get("data_state") not in {
        "LIVE", "MARKET_CLOSED", "STALE", "PARTIAL", "UNKNOWN"
    }:
        raise ValueError("Rejected chain without verified Angel One provenance")
    spot, expiry = finite(data.get("spot")), data.get("expiry")
    if spot is None or spot <= 0 or not isinstance(expiry, str) or not data.get("fetched_at"):
        raise ValueError("Missing underlying, expiry or collection time")
    comparable = bool(earlier and earlier.get("expiry") == expiry and earlier.get("data_state") == "LIVE"
                      and data["data_state"] == "LIVE" and earlier.get("exchange_time") != data.get("exchange_time"))
    previous = {item["strike"]: item for item in earlier["strikes"]} if comparable else {}
    quotes = {}
    for row in data.get("options", []):
        strike = finite(row.get("strike"))
        side = {"CE": "call", "PE": "put"}.get(row.get("type"))
        if strike is None or side is None:
            continue
        strike_row = quotes.setdefault(strike, {"strike": strike})
        for metric in ("ltp", "oi", "bid", "ask", "volume"):
            name = side + "_" + metric
            value = finite(row.get(metric))
            old = previous.get(strike, {}).get(name)
            strike_row[name] = value
            strike_row[name + "_change"] = value - old if value is not None and old is not None else None
    if not quotes:
        raise ValueError("No valid strikes in the option chain")
    strikes = sorted(quotes.values(), key=lambda item: item["strike"])
    return {"expiry": expiry, "expiries": data.get("expiries", []), "spot": spot, "strikes": strikes,
            "contracts_expected": data.get("contracts_expected"), "contracts_received": data.get("contracts_received"),
            "data_state": data["data_state"],
            "exchange_time": data.get("exchange_time"), "retrieved_at": data["fetched_at"],
            "spot_change": spot - earlier["spot"] if comparable else None,
            "limitation": "Changes compare two distinct live Angel One snapshots for the same expiry."}


class IndexOptions:
    def __init__(self, database):
        self.database = database
        self.lock = threading.Lock()
        self.sessions = {}

    @staticmethod
    def schema(conn):
        conn.execute("""CREATE TABLE IF NOT EXISTS index_options (
            code TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
            due REAL, state TEXT NOT NULL, error TEXT, evidence TEXT)""")

    def install(self):
        with self.database() as conn:
            self.schema(conn)
            conn.executemany("INSERT OR IGNORE INTO index_options(code,state) VALUES (?,'blocked')",
                             [(key,) for key in INDEXES])

    def status(self):
        with self.database() as conn:
            self.schema(conn)
            rows = conn.execute("SELECT code,enabled,due,state,error,evidence FROM index_options ORDER BY code").fetchall()
        results = []
        for code, enabled, due, state, error, evidence in rows:
            snapshot = json.loads(evidence) if evidence else None
            if snapshot and snapshot.get("data_state"):
                snapshot["strike_count"] = len(snapshot["strikes"])
                near = sorted(snapshot["strikes"], key=lambda row: abs(row["strike"] - snapshot["spot"]))[:11]
                snapshot["strikes"] = sorted(near, key=lambda row: row["strike"])
            else:
                snapshot = None
            results.append({"code": code, "name": INDEXES[code][0], "enabled": bool(enabled), "due": due,
                            "state": state, "error": error or ("Waiting for an Angel One snapshot." if not snapshot else None),
                            "evidence": snapshot, "supported": True})
        return results

    def snapshot(self, code):
        if code not in INDEXES:
            return None
        with self.database() as conn:
            row = conn.execute("SELECT evidence FROM index_options WHERE code=?", (code,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def schedule(self, code, enabled, session=None):
        if code not in INDEXES or not INDEXES[code][1]:
            raise ValueError("This index is unavailable through the existing Angel One bridge.")
        if enabled and session_status(session)["state"] != "verified":
            raise ValueError("Verify your Angel One connection before enabling monitoring.")
        with self.lock, self.database() as conn:
            self.schema(conn)
            if enabled and session:
                self.sessions[code] = session
            else:
                self.sessions.pop(code, None)
            conn.execute("UPDATE index_options SET enabled=?,due=?,state=?,error=NULL WHERE code=?",
                (int(enabled), time.time() if enabled else None, "queued" if enabled else "paused", code))

    def fetch(self, code, session=None, expiry=None):
        if code not in INDEXES or not (path := INDEXES[code][1]):
            raise ValueError("This index is unavailable through the existing Angel One bridge.")
        if expiry is not None and (not isinstance(expiry, str) or not re.fullmatch(r"[0-9]{2}[A-Z]{3}[0-9]{4}", expiry)):
            raise ValueError("Choose an expiry listed by Angel One.")
        with self.lock:
            if LOCAL_ANGEL.connected:
                try:
                    data = LOCAL_ANGEL.call(code, expiry=expiry)
                except LocalAngelError as error:
                    raise BrokerError(str(error), error.status) from error
            elif not (session or self.sessions.get(code) or os.getenv("JARVIS_ANGEL_ONE_SERVICE_KEY")):
                raise BrokerError("Connect Angel One in this dashboard before loading the chain.", 401)
            else:
                data = broker_get(path, session or self.sessions.get(code), expiry)
            with self.database() as conn:
                row = conn.execute("SELECT evidence FROM index_options WHERE code=?", (code,)).fetchone()
                earlier = json.loads(row[0]) if row and row[0] else None
                if data.get("index", "nifty") != code:
                    raise ValueError("Angel One returned a different index.")
                result = summarize(data, earlier)
                conn.execute("UPDATE index_options SET state='idle',error=NULL,evidence=? WHERE code=?",
                             (json.dumps(result), code))
            return result

    def start(self):
        def loop():
            while True:
                try:
                    self.step()
                except (OSError, RuntimeError, sqlite3.Error):
                    pass
                time.sleep(10)
        threading.Thread(target=loop, daemon=True, name="index-option-monitors").start()

    def step(self):
        now = datetime.now(IST)
        if now.weekday() >= 5 or not (915 <= now.hour * 100 + now.minute < 1530):
            return
        with self.database() as conn:
            row = conn.execute("SELECT code FROM index_options WHERE enabled=1 AND due<=? ORDER BY due LIMIT 1",
                               (time.time(),)).fetchone()
            if not row:
                return
            code = row[0]
            conn.execute("UPDATE index_options SET due=?,state='running' WHERE code=?", (time.time()+INTERVAL, code))
        try:
            self.fetch(code)
        except (BrokerError, ValueError) as error:
            blocked = isinstance(error, BrokerError) and error.status in (401, 403)
            with self.database() as conn:
                conn.execute("UPDATE index_options SET state=?,error=?,enabled=CASE WHEN ? THEN 0 ELSE enabled END "
                             "WHERE code=? AND enabled=1", ("blocked" if blocked else "failed", str(error), blocked, code))
