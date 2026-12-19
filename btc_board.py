"""One read-only BTC paper snapshot for chart, chat and outcome comparison."""
from contextlib import closing
import hashlib
import json
import math
import re
from pathlib import Path
import sqlite3
import time

ROOT=Path(__file__).resolve().parent
HORIZONS=(30,60)

def number(x):
    return type(x) in (int,float) and math.isfinite(x)

def bucket(p):
    return "Up lean" if p>=.55 else "Flat/down lean" if p<=.45 else "No clear lean"

def read_snapshot(db=None,now=None,tracked=None):
    db=Path(db or ROOT/'.jarvis/specialists.db')
    if db.is_symlink() or not db.is_file():
        raise OSError("BTC journal unavailable")
    now=time.time() if now is None else now
    with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True,timeout=3)) as c:
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        c.row_factory=sqlite3.Row
        result=collect(c,now)
        result["tracked"]=read_tracked(c,tracked,now)
        return result

def collect(c,now):
    c.row_factory=sqlite3.Row
    active=c.execute("SELECT monitoring FROM btc_specialist WHERE id=1").fetchone()
    active=bool(active and active[0])
    cutoff=int(now//60)*60
    rows=c.execute("""SELECT t,o,h,l,c FROM btc_minute_bars WHERE t>=? AND t<?
        ORDER BY t ASC""",(cutoff-7200,cutoff)).fetchall()
    conflicted={r[0] for r in c.execute("SELECT t FROM btc_minute_conflicts WHERE t>=? AND t<?",(cutoff-7200,cutoff))}
    bars=[dict(at=r[0]+60,open=r[1],high=r[2],low=r[3],close=r[4])
          for r in rows if r[0]%60==0 and r[0] not in conflicted and all(number(x) for x in r) and 0<r[3]<=min(r[1],r[4])<=max(r[1],r[4])<=r[2]]
    result={"source":"Delta Exchange India BTCUSD perpetual","checked_at":now,"bars":bars,
            "state":"unavailable","paper":True,"forecast":[],"outcomes":[],"trade":None,"moves":{}}
    if not bars:return result
    anchor=bars[-1]["at"]
    current=bars[-1]["close"]
    observed={r["at"]:r for r in bars}
    gap=sum(max(0,(b["at"]-a["at"])//60-1) for a,b in zip(bars,bars[1:]))
    issue_ok=active and 0<=now-anchor<=120 and all(anchor-k*60 in observed for k in range(16))
    result.update(anchor=anchor,close=current,gaps=gap,state="current" if issue_ok else "paused" if not active else "delayed",
                  ready_for_current_forecast=issue_ok)
    result["moves"]={str(m):round(100*(current/observed[anchor-m*60]["close"]-1),3)
        for m in (5,15,30,60) if all(anchor-n*60 in observed for n in range(m+1))}
    recent=bars[-30:]
    result["range"]=[min(b["low"] for b in recent),max(b["high"] for b in recent)] if len(recent)==30 and all(
        b["at"]-a["at"]==60 for a,b in zip(recent,recent[1:])) else None
    if active:
        try:
            trade=c.execute("""SELECT exchange_time_us,received_at_utc_us,last_price FROM btc_market_events
                WHERE received_at_utc_us>? AND received_at_utc_us<=? AND instrument='BTCUSD' AND channel='trades'
                AND exchange_time_us>? AND exchange_time_us<=? AND last_price>0
                ORDER BY received_at_utc_us DESC LIMIT 1""",
                (int((now-35)*1e6),int(now*1e6),int((now-30)*1e6),int(now*1e6))).fetchone()
            if trade and all(number(x) for x in trade):
                result["trade"]={"at":trade[0]/1e6,"received":trade[1]/1e6,"price":trade[2]}
        except sqlite3.OperationalError:
            pass
    def valid(p):
        return (type(p["candle"]) is int and p["horizon"] in HORIZONS and p["model_version"]
                and number(p["probability"]) and 0<=p["probability"]<=1
                and number(p["issued_at"]) and p["candle"]+60<=p["issued_at"]<=min(now,p["candle"]+120))
    for h in HORIZONS:
        candidates=c.execute("""SELECT run,candle,horizon,probability,issued_at,model_version
            FROM btc_learning_predictions WHERE candle=? AND horizon=? ORDER BY issued_at DESC LIMIT 4""",
              (anchor-60,h)).fetchall() if issue_ok else []
        p=next((p for p in candidates if valid(p)),None)
        if p:
            result["forecast"].append({"horizon":h,"probability_up":p["probability"],"lean":bucket(p["probability"]),
                "anchor":anchor,"due":anchor+60*h,"issued_at":p["issued_at"],"ref":p["run"][:16]+":"+str(h)})
    # Verified outcomes only; compare with the exact same issued reference and exact later candle.
    for h in HORIZONS:
        for p in c.execute("""SELECT p.run,p.candle,p.horizon,p.probability,p.issued_at,p.model_version,
            q.actual,q.verified_at_utc,q.market_evidence_sha256,a.c AS baseline,b.c AS outcome
            FROM btc_learning_predictions p JOIN btc_prediction_outcomes q USING(run,candle,horizon)
            JOIN btc_minute_bars a ON a.t=p.candle
            JOIN btc_minute_bars b ON b.t=p.candle+p.horizon*60
            WHERE p.horizon=? AND p.candle BETWEEN ? AND ? ORDER BY p.candle DESC LIMIT 8""",
                    (h,anchor-86400,anchor-60*(h+1))):
            if not valid(p) or not p["market_evidence_sha256"] or not number(p["outcome"]) or not number(p["baseline"]):continue
            if not number(p["verified_at_utc"]) or not p["candle"]+(h+1)*60<=p["verified_at_utc"]<=now:continue
            if p["actual"]!=int(p["outcome"]>p["baseline"]):continue
            actual="Up" if p["outcome"]>p["baseline"] else "Down" if p["outcome"]<p["baseline"] else "Flat"
            lean=bucket(p["probability"])
            result["outcomes"].append({"horizon":h,"anchor":p["candle"]+60,"due":p["candle"]+(h+1)*60,
               "call":lean,"actual":actual,"outcome":p["outcome"],
               "result":"No directional call" if lean=="No clear lean" else "Matched" if (lean=="Up lean")== (actual=="Up") else "Miss",
               "verified_at":p["verified_at_utc"],"ref":p["run"][:16]+":"+str(h)})
            break
    payload=[anchor,bars,result["forecast"]]
    result["id"]=hashlib.sha256(json.dumps(payload,separators=(',',':'),allow_nan=False).encode()).hexdigest()[:12]
    return result

def read_tracked(c, tracked, now):
    if not isinstance(tracked,list):
        return []
    output=[]
    for tag in tracked[:2]:
        if not isinstance(tag,dict):continue
        run,t,h=tag.get("run"),tag.get("anchor"),tag.get("horizon")
        if not isinstance(run,str) or not re.fullmatch(r"[a-f0-9]{16}",run) or type(t) is not int or t%60 or h not in HORIZONS or not 0<=now-t<=604800:
            continue
        due=t+h*60
        p=c.execute("""SELECT p.probability,p.issued_at,p.model_version,q.actual,q.verified_at_utc,
            q.market_evidence_sha256,a.c AS baseline,b.c AS outcome,
            EXISTS(SELECT 1 FROM btc_minute_conflicts f WHERE f.t BETWEEN p.candle AND p.candle+p.horizon*60) AS conflicted
            FROM btc_learning_predictions p LEFT JOIN btc_prediction_outcomes q USING(run,candle,horizon)
            LEFT JOIN btc_minute_bars a ON a.t=p.candle
            LEFT JOIN btc_minute_bars b ON b.t=p.candle+p.horizon*60
            WHERE p.run=? AND p.candle=? AND p.horizon=?""",(run,t-60,h)).fetchone()
        if p is None or not p["model_version"] or not number(p["probability"]) or not 0<=p["probability"]<=1 or not number(p["issued_at"]) or not t<=p["issued_at"]<=min(now,t+60):continue
        lean=bucket(p["probability"])
        out={"horizon":h,"anchor":t,"due":due,"call":lean,"probability_up":p["probability"],
             "result":"Pending target close" if now<due else "Awaiting verified result","actual":None,"outcome":None}
        if p["conflicted"]:
            out["result"]="Withheld: candle conflict"
        elif (p["market_evidence_sha256"] and number(p["verified_at_utc"]) and due<=p["verified_at_utc"]<=now
              and number(p["outcome"]) and number(p["baseline"]) and p["actual"]==int(p["outcome"]>p["baseline"])):
            actual="Up" if p["outcome"]>p["baseline"] else "Down" if p["outcome"]<p["baseline"] else "Flat"
            out.update(actual=actual,outcome=p["outcome"],result="No directional call" if lean=="No clear lean"
                   else "Matched" if (lean=="Up lean")== (actual=="Up") else "Miss")
        output.append(out)
    return output

def paper_mark(path=None,now=None):
    """Only the typed Delta mark-price event; never trade/candle/spot fallback."""
    path=Path(path or ROOT/'.jarvis/specialists.db')
    if path.is_symlink() or not path.is_file():
        return {"state":"unavailable"}
    now=time.time() if now is None else now
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as c:
        return read_paper_mark(c,now)

def read_paper_mark(c,now):
    c.row_factory=sqlite3.Row
    active=c.execute("SELECT monitoring FROM btc_specialist WHERE id=1").fetchone()
    if not active or not active[0]:
        return {"state":"paused"}
    row=c.execute("""SELECT event_id,mark_price,COALESCE(exchange_time_us,server_time_us) AS venue_time,
       received_at_utc_us FROM btc_market_events INDEXED BY btc_market_events_received
       WHERE received_at_utc_us BETWEEN ? AND ? AND channel='mark_price'
       AND instrument='MARK:BTCUSD' AND mark_price>0
       AND COALESCE(exchange_time_us,server_time_us) BETWEEN ? AND ?
       ORDER BY received_at_utc_us DESC LIMIT 1""",
       (int((now-15)*1e6),int(now*1e6),int((now-15)*1e6),int(now*1e6))).fetchone()
    if not row or not number(row["mark_price"]) or not re.fullmatch(r"[a-f0-9]{64}",row["event_id"] or ""):
        return {"state":"unavailable"}
    return {"state":"verified","symbol":"BTCUSD","price":row["mark_price"],"timestamp_ms":row["venue_time"]//1000,
      "received_ms":row["received_at_utc_us"]//1000,"event_id":row["event_id"],"source":"DELTA_MARK_WEBSOCKET"}
