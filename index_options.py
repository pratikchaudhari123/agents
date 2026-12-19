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

from angel_one_local import LOCAL_ANGEL, LocalAngelError, broker_configuration_valid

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


_angel_session_receipt = None


def angel_session_receipt():
    # Read-only: exposing the last validation must not contact the broker again.
    return _angel_session_receipt.copy() if _angel_session_receipt else None


def direct_session_status():
    global _angel_session_receipt
    checked_ms = int(time.time() * 1000)
    try:
        direct = LOCAL_ANGEL.call("status")
    except LocalAngelError as error:
        configured = broker_configuration_valid()
        reason = ("configuration" if not configured else "provider_rejected"
                  if str(error).startswith("Angel One rejected the request") else "connector_unavailable")
        _angel_session_receipt = {"state": "failed", "reason": reason, "checked_ms": checked_ms}
        return {"state": "unavailable", "detail": str(error), "direct": True, "configured": configured}
    if direct.get("session_valid") is True:
        _angel_session_receipt = {"state": "verified", "checked_ms": checked_ms}
        return {"state": "verified", "detail": "Angel One validated the direct market-data session.", "direct": True, "configured": True}
    _angel_session_receipt = {"state": "failed", "reason": "sign_in", "checked_ms": checked_ms}
    return {"state": "sign-in required", "detail": "Use the Angel One PIN and authenticator code in this dashboard.",
            "direct": True, "configured": direct.get("configured") is True}


def session_status(session=None):
    if LOCAL_ANGEL.connected or (not session and not os.getenv("JARVIS_ANGEL_ONE_SERVICE_KEY")):
        return direct_session_status()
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


def expiry_date(value):
    """Parse a broker expiry without depending on the machine locale."""
    months = ("JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC")
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{2}[A-Z]{3}[0-9]{4}",value):
        return None
    try:
        return datetime(int(value[5:]),months.index(value[2:5])+1,int(value[:2])).date()
    except ValueError:
        return None


def require_current_expiry(value, now):
    expiry = expiry_date(value)
    if expiry is None:
        raise ValueError("Choose a valid expiry listed by Angel One.")
    if expiry < now.astimezone(IST).date():
        raise ValueError("That expiry is historical. Saved evidence was kept; load the current chain instead.")
    return expiry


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
            "exchange_time": data.get("exchange_time"), "spot_exchange_time": data.get("spot_exchange_time"),
            "market": data.get("index", "nifty"), "retrieved_at": data["fetched_at"],
            "spot_change": spot - earlier["spot"] if comparable else None,
            "limitation": "Changes compare two distinct live Angel One snapshots for the same expiry."}


class IndexOptions:
    def __init__(self, database):
        self.database = database
        self.lock = threading.Lock()
        self.sessions = {}
        self.reason = None

    @staticmethod
    def schema(conn):
        conn.execute("""CREATE TABLE IF NOT EXISTS index_option_observations (
            code TEXT NOT NULL, expiry TEXT NOT NULL, exchange_at INTEGER NOT NULL,
            session_date TEXT NOT NULL, spot REAL NOT NULL, snapshot TEXT NOT NULL,
            PRIMARY KEY(code,expiry,exchange_at))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS index_paper_forecasts (
            code TEXT NOT NULL, expiry TEXT NOT NULL, session_date TEXT NOT NULL,
            issued_at INTEGER NOT NULL, target_at INTEGER NOT NULL, initial_spot REAL NOT NULL,
            momentum_p REAL NOT NULL, reversal_p REAL NOT NULL, outcome INTEGER,
            outcome_at INTEGER, outcome_spot REAL, state TEXT NOT NULL DEFAULT 'pending',
            PRIMARY KEY(code,expiry,issued_at))""")
        conn.execute("""CREATE INDEX IF NOT EXISTS index_paper_forecasts_pending
            ON index_paper_forecasts(code,expiry,state,target_at)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS index_option_briefs (
            code TEXT NOT NULL, session_date TEXT NOT NULL, exchange_time TEXT NOT NULL,
            state TEXT NOT NULL, brief TEXT, PRIMARY KEY(code,session_date))""")
        conn.execute("""CREATE INDEX IF NOT EXISTS index_option_observations_session
            ON index_option_observations(code,session_date,expiry,exchange_at)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS index_options (
            code TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
            due REAL, state TEXT NOT NULL, error TEXT, evidence TEXT)""")

        conn.execute("""CREATE TABLE IF NOT EXISTS index_paper_premium_samples (
            code TEXT NOT NULL, expiry TEXT NOT NULL, issued_at INTEGER NOT NULL,
            strike REAL NOT NULL, ce REAL NOT NULL, pe REAL NOT NULL,
            PRIMARY KEY(code,expiry,issued_at))""")

        # Enforce audit integrity in storage, not just in this caller's WHERE clause.
        # BEFORE INSERT guards also cover OR REPLACE when recursive triggers are off.
        conn.execute("""CREATE TRIGGER IF NOT EXISTS index_forecast_insert_once
            BEFORE INSERT ON index_paper_forecasts WHEN EXISTS (
                SELECT 1 FROM index_paper_forecasts
                WHERE code=NEW.code AND expiry=NEW.expiry AND issued_at=NEW.issued_at
            ) BEGIN SELECT RAISE(IGNORE); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS index_forecast_issue_immutable
            BEFORE UPDATE ON index_paper_forecasts WHEN
                NEW.code IS NOT OLD.code OR NEW.expiry IS NOT OLD.expiry
                OR NEW.session_date IS NOT OLD.session_date OR NEW.issued_at IS NOT OLD.issued_at
                OR NEW.target_at IS NOT OLD.target_at OR NEW.initial_spot IS NOT OLD.initial_spot
                OR NEW.momentum_p IS NOT OLD.momentum_p OR NEW.reversal_p IS NOT OLD.reversal_p
            BEGIN SELECT RAISE(ABORT, 'Issued index forecast is immutable'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS index_forecast_finalize_once
            BEFORE UPDATE ON index_paper_forecasts WHEN (
                NEW.state IS NOT OLD.state OR NEW.outcome IS NOT OLD.outcome
                OR NEW.outcome_at IS NOT OLD.outcome_at OR NEW.outcome_spot IS NOT OLD.outcome_spot
            ) AND (
                OLD.state<>'pending' OR OLD.outcome IS NOT NULL
                OR OLD.outcome_at IS NOT NULL OR OLD.outcome_spot IS NOT NULL
                OR NOT (
                    (NEW.state='missing' AND NEW.outcome IS NULL
                        AND NEW.outcome_at IS NULL AND NEW.outcome_spot IS NULL)
                    OR (NEW.state='scored' AND NEW.outcome IS NOT NULL
                        AND NEW.outcome_at IS NOT NULL AND NEW.outcome_spot IS NOT NULL
                        AND NEW.outcome_spot>0 AND NEW.outcome_at BETWEEN OLD.target_at AND OLD.target_at+360
                        AND NEW.outcome=(NEW.outcome_spot>OLD.initial_spot))
                )
            ) BEGIN SELECT RAISE(ABORT, 'Index forecast outcome can only be finalized once'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS index_forecast_no_delete
            BEFORE DELETE ON index_paper_forecasts
            BEGIN SELECT RAISE(ABORT, 'Issued index forecasts cannot be deleted'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS index_premium_insert_once
            BEFORE INSERT ON index_paper_premium_samples WHEN EXISTS (
                SELECT 1 FROM index_paper_premium_samples
                WHERE code=NEW.code AND expiry=NEW.expiry AND issued_at=NEW.issued_at
            ) BEGIN SELECT RAISE(IGNORE); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS index_premium_immutable
            BEFORE UPDATE ON index_paper_premium_samples
            BEGIN SELECT RAISE(ABORT, 'Issued CE/PE baseline is immutable'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS index_premium_no_delete
            BEFORE DELETE ON index_paper_premium_samples
            BEGIN SELECT RAISE(ABORT, 'Issued CE/PE baselines cannot be deleted'); END""")

    @staticmethod
    def record_observation(conn, code, result):
        if result["data_state"] != "LIVE":
            return
        try:
            exchange = datetime.fromisoformat(result["exchange_time"].replace("Z", "+00:00"))
            retrieved = datetime.fromisoformat(result["retrieved_at"].replace("Z", "+00:00"))
            if exchange.utcoffset() is None or retrieved.utcoffset() is None:
                return
            age = (retrieved - exchange).total_seconds()
        except (AttributeError, TypeError, ValueError):
            return
        if not 0 <= age <= 120:
            return
        local = exchange.astimezone(IST)
        expiry = expiry_date(result.get("expiry"))
        if expiry is None or expiry < local.date():
            return
        if local.weekday() >= 5 or not 915 <= local.hour * 100 + local.minute < 1530:
            return
        if (finite(result.get("spot")) or 0) <= 0:
            return
        session_date = local.date().isoformat()
        latest = conn.execute("""SELECT max(exchange_at) FROM index_option_observations
            WHERE code=? AND expiry=? AND session_date=?""",
            (code,result["expiry"],session_date)).fetchone()[0]
        if latest is not None and int(exchange.timestamp()) <= latest:
            return
        inserted = conn.execute("""INSERT OR IGNORE INTO index_option_observations
            (code,expiry,exchange_at,session_date,spot,snapshot) VALUES (?,?,?,?,?,?)""",
            (code,result["expiry"],int(exchange.timestamp()),session_date,result["spot"],json.dumps(result))).rowcount
        if inserted:
            IndexOptions.evaluate_observation(conn, code, result["expiry"], exchange, retrieved, result["spot"], result.get("strikes", []))

    @staticmethod
    def evaluate_observation(conn, code, expiry, exchange, retrieved, spot, strikes=()):
        """Score only with a later live observation and issue frozen shadow comparisons."""
        session = exchange.astimezone(IST)
        day = session.date().isoformat()
        observed = int(exchange.timestamp())
        issued = int(retrieved.timestamp())
        conn.execute("""UPDATE index_paper_forecasts SET state='missing'
            WHERE code=? AND state='pending' AND
            (session_date<? OR target_at<?)""", (code,day,observed-360))
        conn.execute("""UPDATE index_paper_forecasts
            SET state='scored',outcome=(?>initial_spot),outcome_at=?,outcome_spot=?
            WHERE code=? AND expiry=? AND session_date=? AND state='pending'
                AND target_at<=? AND target_at>=?""", (spot,observed,spot,code,expiry,day,observed,observed-360))
        # Horizon and grace window must end before the Indian cash-market close.
        target = issued + 900
        close = int(session.replace(hour=15,minute=30,second=0,microsecond=0).timestamp())
        if target + 360 >= close:
            return
        previous = conn.execute("""SELECT spot FROM index_option_observations
            WHERE code=? AND expiry=? AND session_date=? AND exchange_at BETWEEN ? AND ?
            ORDER BY exchange_at DESC LIMIT 1""",(code,expiry,day,observed-600,observed-240)).fetchone()
        if not previous or previous[0] <= 0:
            return
        if conn.execute("""SELECT 1 FROM index_paper_forecasts
            WHERE code=? AND session_date=? AND target_at>? LIMIT 1""",(code,day,observed)).fetchone():
            return
        move = (spot-previous[0])/previous[0]
        momentum = .55 if move >= .001 else .45 if move <= -.001 else .5
        inserted = conn.execute("""INSERT OR IGNORE INTO index_paper_forecasts
            (code,expiry,session_date,issued_at,target_at,initial_spot,momentum_p,reversal_p)
            VALUES (?,?,?,?,?,?,?,?)""",(code,expiry,day,issued,target,spot,momentum,1-momentum)).rowcount
        if inserted:
            eligible = [r for r in strikes if all((finite(r.get(k)) or 0) > 0
                        for k in ("strike","call_ltp","put_ltp","call_volume","put_volume"))]
            if eligible:
                r = min(eligible, key=lambda r: (abs(r["strike"]-spot),r["strike"]))
                conn.execute("INSERT INTO index_paper_premium_samples VALUES (?,?,?,?,?,?)",
                             (code,expiry,issued,r["strike"],r["call_ltp"],r["put_ltp"]))

    @staticmethod
    def premium_sample(conn, code):
        row = conn.execute("""SELECT f.expiry,f.issued_at,f.target_at,f.outcome_at,f.state,
                   p.strike,p.ce,p.pe,o.snapshot
            FROM index_paper_forecasts f JOIN index_paper_premium_samples p USING(code,expiry,issued_at)
            LEFT JOIN index_option_observations o ON o.code=f.code AND o.expiry=f.expiry
                AND o.exchange_at=f.outcome_at
            WHERE f.code=? ORDER BY f.issued_at DESC LIMIT 1""",(code,)).fetchone()
        if row is None:
            return None
        expiry,issued,target,observed,state,strike,ce,pe,snapshot = row
        quote = next((r for r in json.loads(snapshot).get("strikes",[]) if r.get("strike")==strike),{}) if snapshot else {}
        end = [finite(quote.get(k+"_ltp")) if (finite(quote.get(k+"_volume")) or 0)>0 else None
               for k in ("call","put")]
        end = [x if x and x>0 else None for x in end]
        if state=="scored" and None in end:
            state="quotes incomplete"
        return dict(expiry=expiry,issued_at=issued,target_at=target,observed_at=observed,
                    state=state,strike=strike,start=[ce,pe],end=end,
                    change_pct=[(later/first-1)*100 if later is not None else None
                                for first,later in zip((ce,pe),end)])

    def evaluation(self,code):
        with self.database() as conn:
            totals = dict(conn.execute("""SELECT state,count(*) FROM index_paper_forecasts
                WHERE code=? GROUP BY state""",(code,)))
            # A flat index observation is neither an up nor a down result.
            # Preserve the immutable journal, but exclude flat rows from binary metrics.
            row = conn.execute("""SELECT
                avg(CASE WHEN outcome_spot!=initial_spot THEN (momentum_p-outcome)*(momentum_p-outcome) END),
                avg(CASE WHEN outcome_spot!=initial_spot THEN (reversal_p-outcome)*(reversal_p-outcome) END),
                count(DISTINCT session_date),
                sum(outcome_spot=initial_spot),
                sum(outcome_spot!=initial_spot AND momentum_p!=0.5),
                sum(outcome_spot!=initial_spot AND momentum_p!=0.5 AND (momentum_p>0.5)=outcome)
                FROM index_paper_forecasts WHERE code=? AND state='scored'""",(code,)).fetchone()
            premium = self.premium_sample(conn, code)
        momentum,reversal,sessions,flat,directional,correct = row
        return {"scored":totals.get("scored",0),"pending":totals.get("pending",0),"flat":flat or 0,
                "missing":totals.get("missing",0),"sessions":sessions,"baseline_brier":.25 if momentum is not None else None,
                "momentum_brier":momentum,"reversal_brier":reversal,
                "directional":directional or 0,"momentum_accuracy":correct/directional if directional else None,
                "premium_sample":premium,
                "qualification":"Shadow comparison only. Sampled premiums are not fills, highs, or after-cost returns."}

    @staticmethod
    def session_summary(conn, code, expiry):
        day = conn.execute("""SELECT max(session_date) FROM index_option_observations
            WHERE code=? AND expiry=?""", (code,expiry)).fetchone()[0]
        if day is None:
            return None
        rows = conn.execute("""SELECT exchange_at,spot FROM index_option_observations
            WHERE code=? AND expiry=? AND session_date=? ORDER BY exchange_at""",
            (code,expiry,day)).fetchall()
        return {"session":day,"expiry":expiry,"samples":len(rows),"first_at":rows[0][0],"last_at":rows[-1][0],
                "first":rows[0][1],"last":rows[-1][1],"observed_high":max(row[1] for row in rows),
                "observed_low":min(row[1] for row in rows),"change":rows[-1][1]-rows[0][1]}

    def install(self):
        with self.database() as conn:
            self.schema(conn)
            conn.executemany("INSERT OR IGNORE INTO index_options(code,state) VALUES (?,'blocked')",
                             [(key,) for key in INDEXES])

    def status(self):
        with self.database() as conn:
            self.schema(conn)
            rows = conn.execute("SELECT code,enabled,due,state,error,evidence FROM index_options ORDER BY code").fetchall()
            sessions = {code: self.session_summary(conn, code, json.loads(evidence).get("expiry"))
                        for code, _, _, _, _, evidence in rows if evidence}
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
                            "evidence": snapshot, "observed_session": sessions.get(code), "supported": True})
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
        now = datetime.now(IST)
        if expiry is not None:
            require_current_expiry(expiry,now)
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
                require_current_expiry(result["expiry"],datetime.now(IST))
                self.record_observation(conn, code, result)
                conn.execute("UPDATE index_options SET state='idle',error=NULL,evidence=? WHERE code=?",
                             (json.dumps(result), code))
            return result

    def assess_material_change(self, code, result):
        if not self.reason:
            return
        from index_intelligence import explain, inspect

        report = inspect(result)
        move = finite(result.get("spot_change"))
        if not report["fresh"] or move is None or abs(move) < report["spot"] * .0025:
            return
        day = datetime.now(IST).date().isoformat()
        with self.database() as conn:
            claimed = conn.execute("""INSERT OR IGNORE INTO index_option_briefs
                (code,session_date,exchange_time,state) VALUES (?,?,?,'requested')""",
                (code,day,report["exchange_time"])).rowcount
        if not claimed:
            return
        try:
            brief = explain(self.reason, code, "Explain the material index movement from the supplied quote comparison.",
                            {**report, "spot_change": move})
            state = "completed"
        except Exception as error:
            state, brief = "failed", type(error).__name__
        with self.database() as conn:
            conn.execute("UPDATE index_option_briefs SET state=?,brief=? WHERE code=? AND session_date=?",
                         (state,brief,code,day))

    def latest_brief(self, code):
        with self.database() as conn:
            row = conn.execute("""SELECT session_date,exchange_time,state,brief FROM index_option_briefs
                WHERE code=? ORDER BY session_date DESC LIMIT 1""", (code,)).fetchone()
        return dict(zip(("session","exchange_time","state","text"),row)) if row else None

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
            result = self.fetch(code)
            self.assess_material_change(code, result)
        except (BrokerError, ValueError) as error:
            blocked = isinstance(error, BrokerError) and error.status in (401, 403)
            with self.database() as conn:
                conn.execute("UPDATE index_options SET state=?,error=?,enabled=CASE WHEN ? THEN 0 ELSE enabled END "
                             "WHERE code=? AND enabled=1", ("blocked" if blocked else "failed", str(error), blocked, code))
