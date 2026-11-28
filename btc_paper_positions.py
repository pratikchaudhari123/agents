"""Append-only paper-only BTC position lifecycle journal."""
import argparse
from contextlib import closing
import hashlib
import json
import math
import sqlite3
import time
import uuid
from pathlib import Path

AGENT_ID = "jarvej-btc-intelligence"
ACTIVE = ("PENDING_ENTRY", "POSITION_OPEN", "POSITION_MONITORING", "EXIT_REQUESTED")
TRANSITIONS = {
    "SETUP_IDENTIFIED": {"PENDING_ENTRY", "ENTRY_CANCELLED", "RISK_PAUSED"},
    "PENDING_ENTRY": {"POSITION_OPEN", "ENTRY_CANCELLED", "RISK_PAUSED"},
    "POSITION_OPEN": {"POSITION_MONITORING", "EXIT_REQUESTED"},
    "POSITION_MONITORING": {"EXIT_REQUESTED"},
    "EXIT_REQUESTED": {"POSITION_CLOSED", "POSITION_MONITORING"},
}
EXIT_REASONS = {"stop_loss", "take_profit", "strategy_exit", "risk_limit", "time_limit"}
OBSERVATION_BPS = 5.0
OBSERVATION_SECONDS = 1.0


class PositionError(ValueError):
    pass


def initialize(conn):
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS btc_paper_positions(
        position_id TEXT PRIMARY KEY, decision_id TEXT NOT NULL UNIQUE, agent_id TEXT NOT NULL,
        state TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('LONG','SHORT')),
        strategy_version TEXT NOT NULL, model_version TEXT NOT NULL, signal_at_utc REAL NOT NULL,
        planned_entry REAL NOT NULL, take_profit REAL NOT NULL, stop_loss REAL NOT NULL,
        size_btc REAL NOT NULL CHECK(size_btc>0), modeled_costs_bps REAL NOT NULL CHECK(modeled_costs_bps>=0),
        cost_source TEXT NOT NULL, decision_json TEXT NOT NULL, decision_sha256 TEXT NOT NULL,
        entry_at_utc REAL, entry_price REAL, exit_at_utc REAL, exit_price REAL, exit_reason TEXT,
        gross_return_bps REAL, net_return_bps REAL, max_favorable_bps REAL NOT NULL DEFAULT 0,
        max_adverse_bps REAL NOT NULL DEFAULT 0, last_market_event_id TEXT,
        last_observed_price REAL, last_observation_at_utc REAL, updated_at_utc REAL NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS btc_paper_one_active_position ON btc_paper_positions(agent_id)
        WHERE state IN ('PENDING_ENTRY','POSITION_OPEN','POSITION_MONITORING','EXIT_REQUESTED');
    CREATE INDEX IF NOT EXISTS btc_paper_positions_state_time ON btc_paper_positions(state,updated_at_utc);
    CREATE TABLE IF NOT EXISTS btc_paper_position_events(
        event_id INTEGER PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE,
        position_id TEXT NOT NULL REFERENCES btc_paper_positions(position_id),
        event_type TEXT NOT NULL, from_state TEXT, to_state TEXT NOT NULL,
        at_utc REAL NOT NULL, market_event_id TEXT, payload TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL, request_sha256 TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS btc_paper_position_events_position_time
        ON btc_paper_position_events(position_id,event_id);
    CREATE TABLE IF NOT EXISTS btc_paper_position_health(
        id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL,
        last_success_utc REAL, last_error_utc REAL, error TEXT
    );
    INSERT OR IGNORE INTO btc_paper_position_health(id,state) VALUES (1,'ready');
    CREATE TABLE IF NOT EXISTS btc_paper_schema_migrations(
        version INTEGER PRIMARY KEY, applied_at_utc REAL NOT NULL
    );
    INSERT OR IGNORE INTO btc_paper_schema_migrations VALUES (1,strftime('%s','now'));
    CREATE TRIGGER IF NOT EXISTS btc_paper_events_no_update BEFORE UPDATE ON btc_paper_position_events
        BEGIN SELECT RAISE(ABORT,'paper position events are append-only'); END;
    CREATE TRIGGER IF NOT EXISTS btc_paper_events_no_delete BEFORE DELETE ON btc_paper_position_events
        BEGIN SELECT RAISE(ABORT,'paper position events are append-only'); END;
    CREATE TRIGGER IF NOT EXISTS btc_paper_decision_immutable
        BEFORE UPDATE OF decision_id,agent_id,side,strategy_version,model_version,signal_at_utc,
          planned_entry,take_profit,stop_loss,size_btc,modeled_costs_bps,cost_source,decision_json,decision_sha256
        ON btc_paper_positions BEGIN SELECT RAISE(ABORT,'original paper decision is immutable'); END;
    """)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _positive(value, name):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise PositionError(f"{name} must be finite and positive") from error
    if not math.isfinite(number) or number <= 0:
        raise PositionError(f"{name} must be finite and positive")
    return number


def _event(conn, key, position_id, event_type, old_state, new_state, at, market_event_id,
           payload, request_sha256=None):
    serialized = _canonical(payload)
    payload_sha = hashlib.sha256(serialized.encode()).hexdigest()
    request_sha256 = request_sha256 or payload_sha
    prior = conn.execute("SELECT position_id,request_sha256,to_state,market_event_id FROM btc_paper_position_events WHERE idempotency_key=?",
                         (key,)).fetchone()
    identity = (position_id, request_sha256, new_state, market_event_id)
    if prior:
        if tuple(prior) != identity:
            raise PositionError("Idempotency key reused with different evidence")
        return False
    conn.execute("""INSERT INTO btc_paper_position_events
        (idempotency_key,position_id,event_type,from_state,to_state,at_utc,market_event_id,
         payload,payload_sha256,request_sha256) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (key, position_id, event_type, old_state, new_state, at, market_event_id,
         serialized, payload_sha, request_sha256))
    return True


def create_setup(conn, *, decision_id, side, signal_at_utc, planned_entry, take_profit,
                 stop_loss, size_btc, modeled_costs_bps, cost_source,
                 strategy_version, model_version, decision, market_event_id,
                 agent_id=AGENT_ID, now=None):
    """Journal a qualified setup only; does not submit or simulate an entry fill."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_paper_positions'").fetchone():
        raise PositionError("Initialize the durable paper-position journal before recording setups")
    if (side not in ("LONG", "SHORT") or not decision_id or not cost_source or
            not market_event_id or not isinstance(decision, dict)):
        raise PositionError("Direction, decision ID, market evidence, cost source, and decision evidence are required")
    if decision.get("action") != side:
        raise PositionError("Paper setup direction conflicts with its recorded prediction action")
    entry, target, stop, size = (_positive(planned_entry, "planned entry"),
                                _positive(take_profit, "take profit"),
                                _positive(stop_loss, "stop loss"),
                                _positive(size_btc, "size"))
    try:
        signal_at, costs = float(signal_at_utc), float(modeled_costs_bps)
        at = time.time() if now is None else float(now)
    except (TypeError, ValueError, OverflowError) as error:
        raise PositionError("Invalid signal time, cost assumption, or journal time") from error
    if not all(math.isfinite(v) for v in (signal_at, costs, at)) or signal_at <= 0 or costs < 0 or at <= 0:
        raise PositionError("Invalid signal time, cost assumption, or journal time")
    if signal_at - at > 10 or at - signal_at > 180:
        raise PositionError("Paper setup signal is stale or future-dated")
    if (side == "LONG" and not stop < entry < target) or (side == "SHORT" and not target < entry < stop):
        raise PositionError("Entry, stop, and target do not agree with direction")
    record = {"decision_id": str(decision_id), "agent_id": str(agent_id), "side": side,
        "signal_at_utc": signal_at, "planned_entry": entry, "take_profit": target,
        "stop_loss": stop, "size_btc": size, "modeled_costs_bps": costs,
        "cost_source": str(cost_source), "strategy_version": str(strategy_version),
        "model_version": str(model_version), "market_event_id": str(market_event_id),
        "decision": decision}
    serialized = _canonical(record)
    digest = hashlib.sha256(serialized.encode()).hexdigest()
    prior = conn.execute("SELECT position_id,decision_sha256 FROM btc_paper_positions WHERE decision_id=?",
                         (str(decision_id),)).fetchone()
    if prior:
        if prior[1] != digest:
            raise PositionError("Decision ID already exists with changed original evidence")
        return prior[0]
    market_tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('btc_market_stream_health','btc_market_events')")}
    if market_tables != {"btc_market_stream_health", "btc_market_events"}:
        raise PositionError("Paper setup requires initialized persistent BTC market storage")
    health = conn.execute("SELECT state,last_event_received_utc FROM btc_market_stream_health WHERE id=1").fetchone()
    if (health is None or health[0] != "connected" or health[1] is None or
            abs(time.time()-health[1]) > 30):
        raise PositionError("Paper setup requires a fresh, connected BTC market stream")
    _market_trade(conn, market_event_id)
    journal_health = conn.execute("SELECT state FROM btc_paper_position_health WHERE id=1").fetchone()
    if journal_health is None or journal_health[0] != "ready":
        raise PositionError("Paper entries are blocked until position-journal monitoring recovers")
    ident = uuid.uuid4().hex
    try:
        conn.execute("""INSERT INTO btc_paper_positions
            (position_id,decision_id,agent_id,state,side,strategy_version,model_version,signal_at_utc,
             planned_entry,take_profit,stop_loss,size_btc,modeled_costs_bps,cost_source,decision_json,
             decision_sha256,updated_at_utc)
            VALUES (?,?,?,'SETUP_IDENTIFIED',?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ident, str(decision_id), str(agent_id), side, str(strategy_version), str(model_version),
             signal_at, entry, target, stop, size, costs, str(cost_source), serialized, digest, at))
    except sqlite3.IntegrityError as error:
        raise PositionError("Setup violates paper-position storage constraints") from error
    _event(conn, f"setup:{decision_id}", ident, "STATE_TRANSITION", None,
           "SETUP_IDENTIFIED", at, str(market_event_id), record)
    return ident


def _market_trade(conn, event_id):
    row = conn.execute("""SELECT exchange_time_us,received_at_utc_us,last_price FROM btc_market_events
        WHERE event_id=? AND channel='trades' AND instrument='BTCUSD'""", (event_id,)).fetchone()
    if not row:
        raise PositionError("Paper entry/exit requires a persisted BTCUSD public trade event")
    event_at = row[0] / 1e6 if row[0] else row[1] / 1e6
    if abs(time.time() - row[1] / 1e6) > 30 or abs(time.time() - event_at) > 30:
        raise PositionError("Paper entry/exit requires fresh market evidence")
    price = _positive(row[2], "market trade price")
    return price, event_at


def current(conn, position_id=None):
    fields = ("position_id decision_id state side strategy_version model_version signal_at_utc "
        "planned_entry take_profit stop_loss size_btc entry_at_utc entry_price exit_at_utc exit_price "
        "exit_reason gross_return_bps net_return_bps modeled_costs_bps cost_source max_favorable_bps "
        "max_adverse_bps last_market_event_id last_observed_price last_observation_at_utc updated_at_utc").split()
    query = "SELECT " + ",".join(fields) + " FROM btc_paper_positions"
    if position_id:
        row = conn.execute(query + " WHERE position_id=?", (position_id,)).fetchone()
    else:
        row = conn.execute(query + " WHERE state IN ('PENDING_ENTRY','POSITION_OPEN','POSITION_MONITORING','EXIT_REQUESTED') ORDER BY updated_at_utc DESC LIMIT 1").fetchone()
    if row is None:
        return None
    result = dict(zip(fields, row))
    result["events"] = []
    for item in conn.execute("""SELECT event_id,event_type,from_state,to_state,at_utc,market_event_id,payload
        FROM btc_paper_position_events WHERE position_id=? ORDER BY event_id DESC LIMIT 20""",
                             (result["position_id"],)):
        result["events"].append(dict(zip(("event_id","event_type","from_state","to_state","at_utc",
            "market_event_id","payload"), (*item[:6], json.loads(item[6])))))
    return result


def monitoring_status(conn, now=None):
    now=time.time() if now is None else float(now)
    position=current(conn)
    stream=None
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_market_stream_health'").fetchone():
        row=conn.execute("""SELECT state,last_event_received_utc,last_channel,error
            FROM btc_market_stream_health WHERE id=1""").fetchone()
        if row:
            age=now-row[1] if row[1] is not None else None
            stream={"state":row[0],"last_event_received_utc":row[1],"last_channel":row[2],
                    "age_seconds":max(0,age) if age is not None else None,
                    "freshness":"fresh" if age is not None and 0<=age<=30 and row[0]=="connected" else "stale",
                    "error_present":bool(row[3])}
    latest=conn.execute("""SELECT event_id,exchange_time_us,received_at_utc_us,last_price FROM btc_market_events
        WHERE channel='trades' AND instrument='BTCUSD' AND last_price IS NOT NULL
        ORDER BY received_at_utc_us DESC LIMIT 1""").fetchone() if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_market_events'").fetchone() else None
    trade_age=now-latest[2]/1e6 if latest else None
    exchange_age=now-latest[1]/1e6 if latest and latest[1] is not None else trade_age
    trade_fresh=(trade_age is not None and 0<=trade_age<=30 and
                 exchange_age is not None and 0<=exchange_age<=30)
    mark_to_market=None
    observation_age=None
    gaps_since_entry=0
    if position:
        observed_at=(position["last_observation_at_utc"] or position["entry_at_utc"] or
                     position["updated_at_utc"])
        observation_age=max(0,now-observed_at)
        if position["entry_price"] is not None and latest:
            side=1 if position["side"]=="LONG" else -1
            gross=10000*side*(latest[3]/position["entry_price"]-1)
            mark_to_market={"price":latest[3],"event_id":latest[0],
                "received_at_utc":latest[2]/1e6,"exchange_time_utc":latest[1]/1e6 if latest[1] else None,
                "gross_bps":gross,
                "net_bps":gross-position["modeled_costs_bps"],
                "freshness":"fresh" if trade_fresh and stream and stream["freshness"]=="fresh" else "stale",
                "limitation":"Modeled mark-to-market from a persisted public trade, not a realized fill or cash P&L."}
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='btc_market_stream_gaps'").fetchone():
            if position["entry_at_utc"] is not None:
                gaps_since_entry=conn.execute("""SELECT count(*) FROM btc_market_stream_gaps
                    WHERE disconnected_at_utc>=?""",(position["entry_at_utc"],)).fetchone()[0]
    position_fresh=(position is None or observation_age is not None and observation_age<=30)
    return {"checked_at_utc":now,"stream":stream,"position_observation_age_seconds":observation_age,
            "position_freshness":"fresh" if position_fresh and stream and stream["freshness"]=="fresh" else "stale",
            "latest_trade":{"event_id":latest[0],"price":latest[3],"received_at_utc":latest[2]/1e6,
                            "exchange_time_utc":latest[1]/1e6 if latest[1] else None,
                            "age_seconds":max(0,trade_age),
                            "exchange_age_seconds":max(0,exchange_age) if exchange_age is not None else None,
                            "freshness":"fresh" if trade_fresh else "stale"}
                if latest else None,
            "mark_to_market":mark_to_market,"market_gaps_since_entry":gaps_since_entry}


def transition(conn, position_id, new_state, *, idempotency_key, at_utc=None,
                market_event_id=None, payload=None):
    payload = dict(payload or {})
    health = conn.execute("SELECT state FROM btc_paper_position_health WHERE id=1").fetchone()
    if health and health[0] != "ready":
        raise PositionError("Paper position transitions are blocked until journal monitoring recovers")
    request_digest = hashlib.sha256(_canonical(payload).encode()).hexdigest()
    try:
        at = time.time() if at_utc is None else float(at_utc)
    except (TypeError, ValueError, OverflowError) as error:
        raise PositionError("Invalid transition timestamp") from error
    if not idempotency_key or not math.isfinite(at) or at <= 0:
        raise PositionError("Transition requires a valid time and idempotency key")
    prior = conn.execute("SELECT position_id,request_sha256,to_state,market_event_id FROM btc_paper_position_events WHERE idempotency_key=?",
                         (idempotency_key,)).fetchone()
    if prior:
        if tuple(prior) != (position_id, request_digest, new_state, market_event_id):
            raise PositionError("Idempotency key reused with different transition data")
        return current(conn, position_id)
    row = conn.execute("""SELECT state,side,entry_price,take_profit,stop_loss,modeled_costs_bps
        FROM btc_paper_positions WHERE position_id=?""", (position_id,)).fetchone()
    if not row:
        raise PositionError("Unknown paper position")
    old_state, side, entry, target, stop, costs = row
    if new_state not in TRANSITIONS.get(old_state, set()):
        raise PositionError(f"Illegal paper-position transition: {old_state} to {new_state}")
    changes = {"state": new_state, "updated_at_utc": at}
    if new_state == "POSITION_OPEN":
        price, entry_at = _market_trade(conn, market_event_id)
        planned_entry = conn.execute("SELECT planned_entry FROM btc_paper_positions WHERE position_id=?",
                                     (position_id,)).fetchone()[0]
        if (side == "LONG" and price > planned_entry) or (side == "SHORT" and price < planned_entry):
            raise PositionError("Observed paper entry is worse than the planned limit entry")
        if (side == "LONG" and (price <= stop or price >= target)) or (side == "SHORT" and (price >= stop or price <= target)):
            raise PositionError("Entry observation has already invalidated the planned bracket")
        changes.update(entry_at_utc=entry_at, entry_price=price,
                       last_market_event_id=market_event_id, last_observed_price=price)
        payload.update(entry_price=price, paper_fill_basis="modeled limit observation, not a guaranteed fill or exchange fill")
    elif new_state == "POSITION_MONITORING" and old_state == "POSITION_OPEN":
        _market_trade(conn, market_event_id)
        changes["last_market_event_id"] = market_event_id
    elif new_state == "EXIT_REQUESTED":
        if payload.get("reason") not in EXIT_REASONS:
            raise PositionError("Exit request requires a recognized reason")
        if old_state in ("POSITION_OPEN", "POSITION_MONITORING"):
            _market_trade(conn, market_event_id)
    elif new_state == "POSITION_CLOSED":
        if not market_event_id or payload.get("reason") not in EXIT_REASONS:
            raise PositionError("Closing requires a market trade reference and recognized reason")
        exit_price, exit_at = _market_trade(conn, market_event_id)
        if entry is None:
            raise PositionError("Position has no verified paper entry")
        direction = 1 if side == "LONG" else -1
        gross = 10000 * direction * (exit_price / entry - 1)
        changes.update(exit_at_utc=exit_at, exit_price=exit_price, exit_reason=payload["reason"],
                       gross_return_bps=gross, net_return_bps=gross-costs,
                       last_market_event_id=market_event_id, last_observed_price=exit_price)
        payload.update(exit_price=exit_price, gross_return_bps=gross, modeled_costs_bps=costs,
            net_return_bps=gross-costs, exit_basis="observed public trade, modeled paper exit not an exchange fill")
    elif new_state in ("ENTRY_CANCELLED", "RISK_PAUSED") and not payload.get("reason"):
        raise PositionError("Cancellation or risk pause requires a reason")
    conn.execute("UPDATE btc_paper_positions SET " + ",".join(f"{key}=?" for key in changes) +
                  " WHERE position_id=?", (*changes.values(), position_id))
    _event(conn, idempotency_key, position_id, "STATE_TRANSITION", old_state, new_state,
           at, market_event_id, payload, request_digest)
    return current(conn, position_id)


def _observe_extreme(conn, row, event_id, at, price, excursion):
    position_id, state, favorable, adverse, previous_at = row
    new_favorable, new_adverse = max(favorable, excursion, 0), min(adverse, excursion, 0)
    material = (new_favorable-favorable >= OBSERVATION_BPS or
                adverse-new_adverse >= OBSERVATION_BPS or at-(previous_at or 0) >= OBSERVATION_SECONDS)
    if not material:
        return
    payload = {"observed_price": price, "excursion_bps": excursion,
               "max_favorable_bps": new_favorable, "max_adverse_bps": new_adverse}
    _event(conn, f"observation:{event_id}", position_id, "OBSERVATION", state,
           state, at, event_id, payload)
    conn.execute("""UPDATE btc_paper_positions SET max_favorable_bps=?,max_adverse_bps=?,
        last_market_event_id=?,last_observed_price=?,last_observation_at_utc=?,updated_at_utc=?
        WHERE position_id=?""", (new_favorable,new_adverse,event_id,price,at,at,position_id))


def monitor_trade(conn, event_id):
    """Fast deterministic bracket monitoring for an already-persisted trade tick."""
    row = conn.execute("""SELECT position_id,state,side,entry_price,take_profit,stop_loss,
        modeled_costs_bps,max_favorable_bps,max_adverse_bps,last_observation_at_utc
        FROM btc_paper_positions WHERE state IN ('PENDING_ENTRY','POSITION_OPEN','POSITION_MONITORING','EXIT_REQUESTED') LIMIT 1""").fetchone()
    if not row:
        return None
    raw = conn.execute("""SELECT exchange_time_us,received_at_utc_us,last_price FROM btc_market_events
        WHERE event_id=? AND channel='trades' AND instrument='BTCUSD'""", (event_id,)).fetchone()
    if not raw:
        return None
    event_at = raw[0]/1e6 if raw[0] else raw[1]/1e6
    if abs(time.time() - raw[1] / 1e6) > 30 or abs(time.time() - event_at) > 30:
        return None
    price = _positive(raw[2], "market trade price")
    at = event_at
    position_id, state, side, entry, target, stop, costs, favorable, adverse, previous_at = row
    if state == "EXIT_REQUESTED":
        reason = conn.execute("""SELECT json_extract(payload,'$.reason') FROM btc_paper_position_events
            WHERE position_id=? AND to_state='EXIT_REQUESTED' ORDER BY event_id DESC LIMIT 1""",
                              (position_id,)).fetchone()[0]
        transition(conn, position_id, "POSITION_CLOSED", idempotency_key=f"close:{event_id}",
                   at_utc=at, market_event_id=event_id, payload={"reason": reason})
        return True
    if state == "PENDING_ENTRY":
        planned_entry = conn.execute("SELECT planned_entry FROM btc_paper_positions WHERE position_id=?",
                                     (position_id,)).fetchone()[0]
        crossed = price <= planned_entry if side == "LONG" else price >= planned_entry
        bracket_invalid = (price <= stop or price >= target) if side == "LONG" else (price >= stop or price <= target)
        if bracket_invalid:
            transition(conn, position_id, "ENTRY_CANCELLED", idempotency_key=f"cancel-gap:{event_id}",
                at_utc=at, payload={"reason":"market_gapped_past_entry_bracket","observed_price":price})
            return True
        if crossed:
            transition(conn, position_id, "POSITION_OPEN", idempotency_key=f"entry:{event_id}",
                              at_utc=at, market_event_id=event_id,
                              payload={"reason":"planned_limit_observed","observed_price":price})
        return True
    direction = 1 if side == "LONG" else -1
    excursion = 10000 * direction * (price/entry-1)
    _observe_extreme(conn, (position_id,state,favorable,adverse,previous_at), event_id, at, price, excursion)
    stop_hit = price <= stop if side == "LONG" else price >= stop
    target_hit = price >= target if side == "LONG" else price <= target
    if stop_hit or target_hit:
        reason = "stop_loss" if stop_hit else "take_profit"
        transition(conn, position_id, "EXIT_REQUESTED", idempotency_key=f"exit:{event_id}",
                    at_utc=at, market_event_id=event_id, payload={"reason":reason,"observed_price":price})
        transition(conn, position_id, "POSITION_CLOSED", idempotency_key=f"close:{event_id}",
                   at_utc=at, market_event_id=event_id, payload={"reason":reason})
        return True
    if state == "POSITION_OPEN":
        transition(conn, position_id, "POSITION_MONITORING", idempotency_key=f"monitor:{event_id}",
                   at_utc=at, market_event_id=event_id, payload={"observed_price":price})
    return True


def recent_closed(conn, limit=10):
    limit = min(max(int(limit), 1), 50)
    ids = [r[0] for r in conn.execute("""SELECT position_id FROM btc_paper_positions
        WHERE state IN ('POSITION_CLOSED','ENTRY_CANCELLED','RISK_PAUSED')
        ORDER BY updated_at_utc DESC LIMIT ?""", (limit,))]
    return [current(conn, ident) for ident in ids]


def verify_and_recover(conn):
    """Clear a fail-closed journal only after verifying its durable evidence."""
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise PositionError("SQLite integrity check failed; paper journal remains blocked")
    rows = conn.execute("""SELECT position_id,state,side,decision_json,decision_sha256,
        entry_price,exit_price,gross_return_bps,net_return_bps,modeled_costs_bps,last_market_event_id
        FROM btc_paper_positions""").fetchall()
    active = 0
    for row in rows:
        (position_id,state,side,decision_json,decision_sha,entry,exit_price,gross,net,costs,last_market) = row
        if hashlib.sha256(decision_json.encode()).hexdigest() != decision_sha:
            raise PositionError("Original decision evidence hash mismatch; paper journal remains blocked")
        original_decision = json.loads(decision_json)
        signal_event = original_decision.get("market_event_id")
        signal_evidence = conn.execute("""SELECT channel,instrument FROM btc_market_events
            WHERE event_id=?""", (signal_event,)).fetchone() if signal_event else None
        if not signal_evidence or signal_evidence != ("trades", "BTCUSD"):
            raise PositionError("Original decision lacks its referenced persisted BTC market event")
        events = conn.execute("""SELECT event_type,from_state,to_state,market_event_id,payload,payload_sha256
            FROM btc_paper_position_events WHERE position_id=? ORDER BY event_id""", (position_id,)).fetchall()
        if not events or events[-1][2] != state:
            raise PositionError("Position state does not match its append-only event history")
        previous = None
        for event_type, from_state, to_state, market_event_id, payload, payload_sha in events:
            if event_type == "STATE_TRANSITION":
                if from_state != previous:
                    raise PositionError("Position transition chain is discontinuous")
                if (from_state is None and to_state != "SETUP_IDENTIFIED") or (
                        from_state is not None and to_state not in TRANSITIONS.get(from_state, set())):
                    raise PositionError("Position history contains an illegal state transition")
            elif event_type == "OBSERVATION":
                if previous is None or from_state != previous or to_state != previous:
                    raise PositionError("Position observation does not match its lifecycle state")
            else:
                raise PositionError("Position history contains an unknown event type")
            if hashlib.sha256(payload.encode()).hexdigest() != payload_sha:
                raise PositionError("Position event evidence hash mismatch; paper journal remains blocked")
            json.loads(payload)
            if market_event_id:
                evidence = conn.execute("""SELECT channel,instrument,last_price FROM btc_market_events
                    WHERE event_id=?""", (market_event_id,)).fetchone()
                if not evidence or evidence[:2] != ("trades", "BTCUSD"):
                    raise PositionError("Position event references missing or incompatible market evidence")
                if event_type == "STATE_TRANSITION" and to_state == "POSITION_OPEN" and not math.isclose(entry, evidence[2], rel_tol=1e-10):
                    raise PositionError("Paper entry price does not match its referenced market event")
                if event_type == "STATE_TRANSITION" and to_state == "POSITION_CLOSED" and not math.isclose(exit_price, evidence[2], rel_tol=1e-10):
                    raise PositionError("Paper exit price does not match its referenced market event")
            previous = to_state
        if state in ACTIVE:
            active += 1
        if state in ("POSITION_OPEN", "POSITION_MONITORING", "EXIT_REQUESTED", "POSITION_CLOSED"):
            if entry is None:
                raise PositionError("Open or closed position lacks a verified entry price")
        if state == "POSITION_CLOSED":
            if exit_price is None or gross is None or net is None:
                raise PositionError("Closed position lacks exit or P&L evidence")
            expected_gross = 10000 * (1 if side == "LONG" else -1) * (exit_price / entry - 1)
            if not math.isclose(gross, expected_gross, rel_tol=1e-10, abs_tol=1e-8):
                raise PositionError("Closed position gross return does not match its prices")
            if not math.isclose(net, gross-costs, rel_tol=1e-10, abs_tol=1e-8):
                raise PositionError("Closed position modeled costs do not reconcile")
        if last_market and not conn.execute(
                "SELECT 1 FROM btc_market_events WHERE event_id=?", (last_market,)).fetchone():
            raise PositionError("Position references missing latest market evidence")
    if active > 1:
        raise PositionError("Multiple active positions violate the single-agent paper risk limit")
    conn.execute("""UPDATE btc_paper_position_health SET state='ready',last_success_utc=?,
        error=NULL WHERE id=1""", (time.time(),))
    return {"verified_positions": len(rows), "active_positions": active,
            "state": "ready", "integrity": integrity}


def main():
    parser = argparse.ArgumentParser(description="Verify and recover the BTC paper-position journal.")
    parser.add_argument("--verify-recover", metavar="DATABASE", required=True,
                        help="existing SQLite database; only clears the paper journal block after verification")
    path = Path(parser.parse_args().verify_recover).expanduser().resolve()
    if not path.is_file():
        parser.error("database file does not exist; refusing to create a new database")
    with closing(sqlite3.connect(path, timeout=15)) as conn, conn:
        print(json.dumps(verify_and_recover(conn), sort_keys=True))


if __name__ == "__main__":
    main()
