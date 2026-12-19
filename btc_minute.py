"""One-minute BTCUSD Perp paper forecast journal, using the existing BTC database."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
import sqlite3
import time

from btc_quant import ASSETS, atomic_json, iso
from btc_strategy_review import SOURCE

HORIZON = 5
MODEL_SPEC = {"version": "minute-logit-v1", "features": ["return_1m", "return_5m", "return_15m",
               "last_range", "relative_volume"], "horizon_minutes": HORIZON, "steps": 100, "l2": .02}
MAX_CANDLE_RESPONSE = 2000
CATCHUP_CANDLES = 1800


def point(rows):
    if len(rows) < 16 or any(b[0]-a[0]!=60 for a,b in zip(rows[-16:], rows[-15:])):
        return None
    last = rows[-1]
    volume = sum(r[5] for r in rows[-16:-1])/15
    return [100*(last[4]/rows[-offset-1][4]-1) for offset in (1,5,15)] + [
        100*(last[2]-last[3])/last[4], min(20,last[5]/volume) if volume else 0]


def sigmoid(value):
    return 1/(1+math.exp(-max(-30,min(30,value))))


def prediction(model, features):
    z = [(x-m)/s for x,m,s in zip(features,model["mean"],model["scale"])]
    return sigmoid(model["weights"][0]+sum(w*x for w,x in zip(model["weights"][1:],z)))


def fit(rows):
    examples = []
    for i in range(15,len(rows)-HORIZON):
        features = point(rows[i-15:i+1])
        future = rows[i+HORIZON]
        if features is not None and all(b[0]-a[0]==60 for a,b in zip(rows[i:i+HORIZON],rows[i+1:i+HORIZON+1])):
            examples.append((rows[i][0],future[0],features,int(future[4]>rows[i][4])))
    if len(examples)<300:
        raise ValueError("Insufficient contiguous historical candles")
    cut = examples[len(examples)*7//10][0]
    train = [item for item in examples if item[1]<cut]
    test = [item for item in examples if item[0]>=cut]
    columns=list(zip(*(r[2] for r in train)))
    means=[sum(col)/len(col) for col in columns]
    scales=[max(1e-8,(sum((x-m)**2 for x in col)/len(col))**.5) for col,m in zip(columns,means)]
    features=[([1,*[(x-m)/s for x,m,s in zip(row[2],means,scales)]],row[3]) for row in train]
    w=[0.0]*6
    for _ in range(MODEL_SPEC["steps"]):
        gradient=[0.0]*6
        for x,y in features:
            error=sigmoid(sum(a*b for a,b in zip(w,x)))-y
            for j,v in enumerate(x):
                gradient[j]+=error*v
        w=[v-.15*(gradient[j]/len(features)+(MODEL_SPEC["l2"]*v if j else 0)) for j,v in enumerate(w)]
    model={"spec":MODEL_SPEC,"mean":means,"scale":scales,"weights":w,
           "training":len(train),"holdout":len(test),"holdout_start":iso(cut),"last_training_label":iso(train[-1][1]),
           "last_evaluation_label":iso(test[-1][1])}
    majority=sum(r[3] for r in train)/len(train)
    scored=[(prediction(model,r[2]),r[3]) for r in test]
    model.update({"holdout_brier":sum((p-y)**2 for p,y in scored)/len(scored),
                  "baseline_brier":sum((majority-y)**2 for _,y in scored)/len(scored),
                  "holdout_accuracy":sum((p>=.5)==bool(y) for p,y in scored)/len(scored),
                  "baseline_accuracy":sum((majority>=.5)==bool(y) for _,y in scored)/len(scored)})
    return model


def initialize(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS btc_minute_bars(t INTEGER PRIMARY KEY,o REAL,h REAL,l REAL,c REAL,v REAL);
    CREATE TABLE IF NOT EXISTS btc_minute_market_events(
        event_id TEXT PRIMARY KEY, source TEXT NOT NULL, instrument TEXT NOT NULL,
        resolution TEXT NOT NULL, event_at_utc INTEGER NOT NULL, received_at_utc REAL NOT NULL,
        payload TEXT NOT NULL, o REAL NOT NULL, h REAL NOT NULL, l REAL NOT NULL,
        c REAL NOT NULL, v REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS btc_market_events_time
        ON btc_minute_market_events(instrument,resolution,event_at_utc);
    CREATE TABLE IF NOT EXISTS btc_minute_missing(
        t INTEGER PRIMARY KEY, first_seen_utc REAL NOT NULL, last_seen_utc REAL NOT NULL,
        resolved_at_utc REAL
    );
    CREATE INDEX IF NOT EXISTS btc_minute_missing_open
        ON btc_minute_missing(resolved_at_utc,t);
    CREATE TABLE IF NOT EXISTS btc_minute_conflicts(
        t INTEGER PRIMARY KEY, first_values TEXT NOT NULL, revised_values TEXT NOT NULL,
        detected_at_utc REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS btc_minute_models(id TEXT PRIMARY KEY, payload TEXT NOT NULL, created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS btc_minute_paper(t INTEGER NOT NULL, model TEXT NOT NULL, target INTEGER NOT NULL,
        baseline REAL NOT NULL, probability REAL NOT NULL, features TEXT NOT NULL,
        observed REAL, state TEXT NOT NULL, PRIMARY KEY(t,model));
    """)


def history_start(conn, end):
    """Fetch recent candles normally, or the oldest bounded page needed for recovery."""
    latest = conn.execute("SELECT max(t) FROM btc_minute_bars").fetchone()[0]
    recent = end - 3600
    if latest is None:
        return (recent // 60) * 60
    return (max(end - CATCHUP_CANDLES * 60, min(recent, latest + 60)) // 60) * 60


def model_for(conn):
    row=conn.execute("SELECT id,payload FROM btc_minute_models ORDER BY created DESC LIMIT 1").fetchone()
    if row:
        return row[0],json.loads(row[1])
    with closing(sqlite3.connect(SOURCE.as_uri()+"?mode=ro",uri=True,timeout=3)) as source:
        rows=source.execute("SELECT time,open,high,low,close,volume FROM candles WHERE symbol='BTCUSD' AND resolution='1m' ORDER BY time").fetchall()
    rows=[tuple(float(x) for x in values) for values in rows if all(x is not None and math.isfinite(float(x)) for x in values)]
    model=fit(rows)
    payload=json.dumps(model,sort_keys=True,allow_nan=False)
    ident=hashlib.sha256(payload.encode()).hexdigest()[:16]
    conn.execute("INSERT OR IGNORE INTO btc_minute_models VALUES (?,?,?)",(ident,payload,time.time()))
    return ident,model


def advance(conn, raw, end, model_id, model, start=None):
    initialize(conn)
    raw = list(raw)
    received = time.time()
    if start is None:
        start = min((int(row["time"]) for row in raw if isinstance(row, dict) and "time" in row),
                    default=end-3600)
    start = max(0, (int(start)//60)*60)
    observed = set()
    for row in raw:
        try:
            t=int(row["time"])
            o,h,l,c,v=(float(row[k]) for k in ("open","high","low","close","volume"))
        except (KeyError,TypeError,ValueError,OverflowError):
            continue
        if t>=end or t%60 or not all(math.isfinite(x) for x in (o,h,l,c,v)) or not 0<l<=min(o,c)<=max(o,c)<=h or v<0:
            continue
        payload=json.dumps(row,sort_keys=True,separators=(",",":"),allow_nan=False)
        identity=hashlib.sha256(f"Delta:BTCUSD:1m:{t}:{payload}".encode()).hexdigest()
        conn.execute("""INSERT OR IGNORE INTO btc_minute_market_events
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (identity,"Delta India REST history candles","BTCUSD","1m",t,received,payload,o,h,l,c,v))
        prior=conn.execute("SELECT o,h,l,c,v FROM btc_minute_bars WHERE t=?",(t,)).fetchone()
        if prior is not None and tuple(prior)!=(o,h,l,c,v):
            conn.execute("""INSERT OR IGNORE INTO btc_minute_conflicts
                VALUES (?,?,?,?)""",(t,json.dumps(prior,separators=(",",":")),
                                      json.dumps([o,h,l,c,v],separators=(",",":")),received))
        else:
            conn.execute("INSERT OR IGNORE INTO btc_minute_bars VALUES (?,?,?,?,?,?)",(t,o,h,l,c,v))
        conn.execute("UPDATE btc_minute_missing SET resolved_at_utc=? WHERE t=? AND resolved_at_utc IS NULL",
                     (received,t))
        observed.add(t)
    expected = range(start,end,60)
    for t in expected:
        if t not in observed:
            conn.execute("""INSERT INTO btc_minute_missing(t,first_seen_utc,last_seen_utc)
                VALUES (?,?,?) ON CONFLICT(t) DO UPDATE SET last_seen_utc=excluded.last_seen_utc
                WHERE btc_minute_missing.resolved_at_utc IS NULL""",(t,received,received))
    conn.execute("""UPDATE btc_minute_paper SET observed=(SELECT c FROM btc_minute_bars WHERE t=target),state='scored'
      WHERE state IN ('pending','missing') AND EXISTS (SELECT 1 FROM btc_minute_bars WHERE t=target)""")
    conn.execute("UPDATE btc_minute_paper SET state='missing' WHERE state='pending' AND target<?",(end-180,))
    recent=conn.execute("SELECT * FROM btc_minute_bars ORDER BY t DESC LIMIT 60").fetchall()[::-1]
    if not recent:
        raise ValueError("No completed Delta bars")
    last=recent[-1]
    features=point(recent)
    conflict_count=conn.execute("SELECT count(*) FROM btc_minute_conflicts WHERE t>=?",
                                (recent[0][0],)).fetchone()[0]
    # Only issue a new forecast on the newest completed bar while the future is still unobserved.
    if features is not None and not conflict_count and last[0]==end-60:
        p=prediction(model,features)
        conn.execute("INSERT OR IGNORE INTO btc_minute_paper VALUES (?,?,?,?,?,?,NULL,'pending')",
                     (last[0],model_id,last[0]+HORIZON*60,last[4],p,json.dumps(features)))
    actual=conn.execute("SELECT t,target,baseline,probability,observed,state FROM btc_minute_paper ORDER BY t DESC LIMIT 12").fetchall()
    count, hits, brier=conn.execute("""SELECT count(*),sum((probability>=.5)=(observed>baseline)),
      avg((probability-(observed>baseline))*(probability-(observed>baseline)))
      FROM btc_minute_paper WHERE model=? AND state='scored'""",(model_id,)).fetchone()
    event_count=conn.execute("SELECT count(*) FROM btc_minute_market_events WHERE event_at_utc>=?",
                              (end-86400,)).fetchone()[0]
    unresolved=conn.execute("SELECT count(*) FROM btc_minute_missing WHERE resolved_at_utc IS NULL").fetchone()[0]
    total_conflicts=conn.execute("SELECT count(*) FROM btc_minute_conflicts").fetchone()[0]
    try:
        from btc_market_stream import stream_summary
        market_stream=stream_summary(conn.execute("PRAGMA database_list").fetchone()[2])
    except (ImportError,OSError,sqlite3.Error,ValueError):
        market_stream={"state":"unavailable"}
    state="conflicted" if conflict_count else "fresh" if last[0]==end-60 else "delayed"
    return {"state":state,"source":"Delta India BTCUSD perpetual",
            "model":model_id,"historical":model,"last_at":iso(last[0]+60),"close":last[4],
            "hour_high":max(row[2] for row in recent),"hour_low":min(row[3] for row in recent),
            "data_quality":{"persisted_candle_events":event_count,"unresolved_missing_minutes":unresolved,
                             "conflicting_recent_minutes":conflict_count,
                             "total_conflicting_minutes":total_conflicts,
                             "last_received_at_utc":iso(received),"market_stream":market_stream},
            "paper_scored":count,"paper_accuracy":hits/count if count else None,"paper_brier":brier,
            "qualified":False,"decision":"NO TRADE — no cost-tested, independently qualified paper strategy",
            "forecasts":[{"issued":iso(t+60),"target":iso(target+60),"observed":obs,"state":state}
                         for t,target,base,p,obs,state in actual],"model_api_calls":0}


def loop(database, fetch, alive=lambda:True):
    last_end=0
    retry_delay=5
    while alive():
        now=time.time()
        end=int((now-4)//60)*60
        if end!=last_end:
            try:
                with closing(sqlite3.connect(database,timeout=10)) as conn, conn:
                    enabled=conn.execute("SELECT monitoring FROM btc_specialist WHERE id=1").fetchone()
                    if enabled and enabled[0]:
                        initialize(conn)
                        ident,model=model_for(conn)
                        start=history_start(conn,end)
                        if (end-start)//60>MAX_CANDLE_RESPONSE:
                            raise ValueError("Candle recovery request exceeds the exchange response limit")
                        raw=fetch(f"/history/candles?resolution=1m&symbol=BTCUSD&start={start}&end={end}")
                        result=advance(conn,raw,end,ident,model,start)
                        conn.commit()
                        atomic_json(ASSETS/"btc-minute-summary.json",result)
                        try:
                            from btc_desk import run_local
                            run_local(conn)
                        except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,ArithmeticError) as error:
                            # A desk report must never stop the collector or replace its healthy output.
                            print("Local BTC desk unavailable:",type(error).__name__,flush=True)
                last_end=end
                retry_delay=5
            except (OSError,sqlite3.Error,ValueError,KeyError,TypeError,OverflowError) as error:
                atomic_json(ASSETS/"btc-minute-summary.json",{"state":"degraded","error":type(error).__name__,"qualified":False})
                time.sleep(retry_delay)
                retry_delay=min(60,retry_delay*2)
                continue
        time.sleep(5)


def run_monitor(database, fetch, alive=lambda: True):
    import fcntl
    from pathlib import Path
    with (Path(database).parent / "btc-minute-monitor.lock").open("ab") as lock:
        while alive():
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(5)
        else:
            return
        loop(database, fetch, alive)


if __name__ == "__main__":
    import argparse
    import os
    from pathlib import Path
    from specialists import public_market
    parser = argparse.ArgumentParser()
    parser.add_argument("--follow", type=int, required=True, metavar="JARVIS_PID")
    args = parser.parse_args()

    def alive():
        try:
            os.kill(args.follow, 0)
        except ProcessLookupError:
            return False
        return True

    run_monitor(Path(__file__).resolve().parent / ".jarvis" / "specialists.db", public_market, alive)
