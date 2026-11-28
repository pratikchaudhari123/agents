"""Preregistered BTC paper experiments on disjoint, prospective candle blocks."""
from datetime import datetime
import json
from statistics import mean, median
import time
from zoneinfo import ZoneInfo

from btc_quant import atomic_json

TRIALS = (
    ("breakout / next open", 5, "breakout", "open", 1.0, 2.0),
    ("range rebound / pullback", 5, "reversal", "pullback", 1.0, 1.5),
    ("trend / wider bracket", 15, "trend", "open", 1.5, 3.0),
    ("trend / pullback entry", 15, "trend", "pullback", 1.0, 2.0),
)
PREFIX = "prospective-strategy-v2:"
FUNDING_AWARE_PREFIX = PREFIX
LEGACY_PREFIX = "prospective-strategy-v1:"
BLOCK = 12
COSTS = (16, 24)
IST = ZoneInfo("Asia/Kolkata")
FUNDING_INTERVAL_SECONDS = 8 * 60 * 60


def funding_overlap(entry_time, end_time):
    """Conservatively detect a BTCUSD position spanning a scheduled funding boundary."""
    entry_time, end_time = float(entry_time), float(end_time)
    if end_time < entry_time:
        raise ValueError("Position end must not precede entry")
    next_settlement = ((int(entry_time) + FUNDING_INTERVAL_SECONDS - 1) //
                       FUNDING_INTERVAL_SECONDS) * FUNDING_INTERVAL_SECONDS
    return next_settlement <= end_time


def experiment(window, params):
    _, _, regime, method, stop_atr, target_atr = params
    history, future = window[:21], window[21:]
    price = history[-1][4]
    high, low = max(r[2] for r in history[:-1]), min(r[3] for r in history[:-1])
    span = max(price*.0005, median(r[2]-r[3] for r in history))
    move = price-history[-6][4]
    if regime == "breakout":
        side = 1 if price>high else -1 if price<low else 0
    elif regime == "reversal":
        side = -1 if price>high else 1 if price<low else 0
    else:
        slow = price-history[0][4]
        side = (1 if move>0 else -1) if abs(slow)>=2*span and move*slow>0 else 0
    if not side:
        return None
    bar = future[0]
    entry = bar[1] if method=="open" else price-side*.5*span
    if method=="pullback" and not bar[3]<=entry<=bar[2]:
        return None
    stop, target = entry-side*stop_atr*span, entry+side*target_atr*span
    exit_price, outcome, exit_candle = future[-1][4], "expiry", future[-1][0]
    for i, (_,op,hi,lo,*_) in enumerate(future):
        stop_hit = lo<=stop if side>0 else hi>=stop
        target_hit = hi>=target if side>0 else lo<=target
        if stop_hit:
            exit_candle = future[i][0]
            exit_price = (min(op,stop) if side>0 else max(op,stop)) if i else stop
            outcome = "stop"
            break
        # A pullback fill and target in the same candle have unknown order.
        if target_hit and (method=="open" or i):
            exit_price,outcome,exit_candle = target,"target",future[i][0]
            break
    return {"entry":entry,"exit":exit_price,"side":side,"outcome":outcome,
            "stop":stop,"target":target,"exit_candle":exit_candle,
            "gross_bps":10000*side*(exit_price/entry-1)}


def results(conn, run):
    reports = []
    for version, raw in conn.execute("""SELECT version,report FROM btc_feedback
        WHERE run=? AND (version LIKE ? OR version LIKE ?) ORDER BY version""",
        (run, LEGACY_PREFIX+"%", FUNDING_AWARE_PREFIX+"%")):
        report = json.loads(raw)
        report.setdefault("journal_version", version)
        reports.append(report)
    return reports


def step(conn, run, live, now=None):
    now = time.time() if now is None else now
    if len(live)<21 or not 0<=now-(live[-1][0]+60)<180:
        return
    all_reports = results(conn,run)
    journal = [report for report in all_reports
               if report.get("journal_version", "").startswith(FUNDING_AWARE_PREFIX)]
    if not journal or journal[-1]["state"]!="collecting":
        if len(journal)>=len(TRIALS):
            return
        used = {trial["name"] for trial in journal}
        old_high = max(r[2] for r in live[-21:-1])
        old_low = min(r[3] for r in live[-21:-1])
        close = live[-1][4]
        short_move = close-live[-6][4]
        long_move = close-live[-21][4]
        regime_hint = ("breakout" if close>old_high or close<old_low else
                       "trend" if short_move*long_move>0 else "reversal")
        remaining = [p for p in TRIALS if p[0] not in used]
        name, horizon, regime, method, stop, target = next(
            (p for p in remaining if p[2]==regime_hint),remaining[0])
        trial = {"name":name,"state":"collecting","registered_at":now,"selection":"Prior candles suggested "+regime_hint+"; selected an unused hypothesis.",
                 "horizon":horizon,"regime":regime,"entry_method":method,"stop_atr":stop,"target_atr":target,
                 "cursor":int(now//60)*60+60,"windows":[],"required":BLOCK,
                 "funding_policy":"exclude any modeled position crossing a scheduled 8-hour UTC funding boundary when historical rate evidence is unavailable"}
        conn.execute("INSERT INTO btc_feedback VALUES (?,?,?)",(run,FUNDING_AWARE_PREFIX+str(len(journal)),json.dumps(trial)))
        return
    trial = journal[-1]
    params = tuple(trial[key] for key in ("name","horizon","regime","entry_method","stop_atr","target_atr"))
    h = trial["horizon"]
    # The full entry/exit path is reserved, including abstentions. No window is shared by successive trials.
    index = {r[0]:r for r in live}
    original = trial["cursor"]
    for _ in range(48):
        if len(trial["windows"])>=trial["required"] or trial["cursor"]+60*h>live[-1][0]:
            break
        t = trial["cursor"]
        window = [index.get(t+60*i) for i in range(-20,h+1)]
        trial["cursor"] += 60*h
        if any(row is None for row in window):
            trial["gaps"] = trial.get("gaps",0)+1
            continue
        crosses_funding = funding_overlap(t+60, t+60*h)
        trade = None if crosses_funding else experiment(window,params)
        trial["windows"].append({"signal":t,"trade":trade,
                                  "funding_excluded":crosses_funding})
    if trial["cursor"]==original:
        return
    if len(trial["windows"])==trial["required"]:
        trades = [w["trade"] for w in trial["windows"] if w["trade"]]
        # Recompute signed arithmetic in SQLite from stored inputs before publishing.
        truth = conn.execute("""SELECT avg((json_extract(value,'$.trade.exit')-
            json_extract(value,'$.trade.entry'))*10000*json_extract(value,'$.trade.side')/
            json_extract(value,'$.trade.entry')) FROM json_each(?)""",(json.dumps(trial["windows"]),)).fetchone()[0]
        gross = mean(t["gross_bps"] for t in trades) if trades else None
        verified = (truth is None and gross is None) or (truth is not None and abs(truth-gross)<1e-8)
        net = [gross-cost for cost in COSTS] if gross is not None else []
        trial.update(state="verified" if verified else "verification failed",fills=len(trades),
            funding_excluded=sum(bool(window.get("funding_excluded")) for window in trial["windows"]),
            mean_net_bps=net,stops=sum(t["outcome"]=="stop" for t in trades),
            targets=sum(t["outcome"]=="target" for t in trades),cost_assumptions_bps=COSTS,
            decision=("withheld" if not verified else "insufficient fills" if len(trades)<4
                      else "rejected" if min(net)<=0 else "requires independent replication"))
    conn.execute("UPDATE btc_feedback SET report=? WHERE run=? AND version=?",
                 (json.dumps(trial),run,FUNDING_AWARE_PREFIX+str(len(journal)-1)))


def morning_report(state_dir, learning, ai, minute, now=None):
    """Write the report once at or after 08:00 IST on the deployment morning."""
    now = time.time() if now is None else now
    date = datetime.fromtimestamp(now,IST)
    marker = state_dir/"btc-morning-start.json"
    if not marker.exists():
        atomic_json(marker,{"day":date.date().isoformat(),"started_at":date.isoformat(timespec="seconds"),
                            "baseline_cost":ai.get("recorded_usd"),
                            "baseline_scored":{str(r["horizon"]):r["scored"]
                                               for r in learning.get("forward_audit",[])}})
    start = json.loads(marker.read_text())
    target = state_dir/f"btc-morning-{start['day']}.md"
    if target.exists() or (date.date().isoformat()==start["day"] and date.hour<8):
        return None
    lines = ["# BTC Research morning report","",f"Generated {date.isoformat(timespec='seconds')}","",
             f"- Report tracking started {start.get('started_at','unavailable')}",
             f"- Latest completed minute candle {minute.get('last_at','unavailable')}",
             f"- Learner state {learning.get('state','unavailable')}",
             f"- Recorded BTC market assessment OpenAI spend USD {ai.get('recorded_usd')}",
             f"- Recorded BTC research planning OpenAI spend USD {ai.get('research_usd')}",
             f"- Recorded monitor spend at report setup USD {start.get('baseline_cost')}",
             "- Paper research decision NO TRADE","",
             "## Live forecast evidence",""]
    for row in learning.get("forward_audit",[]):
        gained = row["scored"]-start.get("baseline_scored",{}).get(str(row["horizon"]),0)
        lines.append(f"- {row['horizon']} minutes, {row['scored']} non-overlapping outcomes ({gained:+d} since setup), "
                     f"accuracy {row['model']['accuracy']:.1%}, baseline {row['baseline']['accuracy']:.1%}, "
                     f"approximate interval {row['accuracy_interval'][0]:.1%} to {row['accuracy_interval'][1]:.1%}")
    lines+=["","## Research experiments",""]
    for trial in learning.get("autonomous_research",[]):
        lines.append(f"- {trial['name']}: {trial['available']}/{trial['required']} outcomes, "
                     f"{trial.get('decision',trial['state'])}, candidate Brier {trial.get('candidate_brier','pending')}")
    for trial in learning.get("strategy_trials",[]):
        lines.append(f"- {trial['name']}: {len(trial['windows'])}/{trial['required']} windows, "
                     f"{trial.get('decision',trial['state'])}, modeled net bps {trial.get('mean_net_bps','pending')}")
    lines += ["","## Remaining weaknesses","",
              "- Paper costs are assumptions. Funding and actual fills are unverified.",
              "- Small samples and regime changes limit confidence. No automatic promotion."]
    tmp = target.with_suffix(".tmp")
    tmp.write_text("\n".join(lines)+"\n",encoding="utf-8")
    tmp.replace(target)
    return target
