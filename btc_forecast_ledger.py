"""Bounded, read-only view of stored BTC forecast and immutable outcome records."""
import math,re
from btc_learning_progress import bar_map, conflict_set, outcome_reason

HORIZONS = (1,5,15,30,60)
TOKEN_FIELD = re.compile(r"[A-Za-z0-9_.-]{1,80}")

def parse(query):
    cursor=query.get("before")
    limit=query.get("limit","20")
    try:
        before=int(cursor) if cursor else None
        size=int(limit)
        if before is not None and not 0<before<2**63 or not 1<=size<=50:
            raise ValueError
        scope=query.get("scope","latest")
        horizon=query.get("horizon","all")
        if scope not in ("latest","all") or horizon not in ("all","1","5","15","30","60"):
            raise ValueError
        return scope,None if horizon=="all" else int(horizon),before,size
    except (ValueError,TypeError,OverflowError):
        raise ValueError("Choose a supported scope, horizon and page.")

def probability(p):
    return p if type(p) in (int,float) and math.isfinite(p) and 0<=p<=1 else None

def valid_epoch(t,now):
    return t if type(t) in (int,float) and math.isfinite(t) and 0<t<=now else None

def safe_id(v):
    return v if isinstance(v,str) and TOKEN_FIELD.fullmatch(v) else None

def read_page(conn,now,scope="latest",horizon=None,before=None,limit=20):
    current=conn.execute("SELECT id FROM btc_learning_runs ORDER BY at DESC,rowid DESC LIMIT 1").fetchone()
    current=safe_id(current[0]) if current else None
    if scope=="latest" and current is None:
        return {"rows":[],"current_run":None,"next_before":None,"checked_at":now}
    clauses=["p.horizon IN (1,5,15,30,60)","typeof(p.candle)='integer'","p.candle>0","p.candle<=?"]
    params=[int(now)]
    if scope=="latest":clauses.append("p.run=?");params.append(current)
    if horizon is not None:clauses.append("p.horizon=?");params.append(horizon)
    if before is not None:clauses.append("p.rowid<?");params.append(before)
    results=conn.execute(
     "SELECT p.rowid,p.run,p.candle,p.horizon,p.issued_at,p.probability,p.benchmark,p.model_version,"
     "o.verified_at_utc,o.actual FROM btc_learning_predictions p LEFT JOIN btc_prediction_outcomes o "
     "ON o.run=p.run AND o.candle=p.candle AND o.horizon=p.horizon WHERE "+" AND ".join(clauses)+
     " ORDER BY p.rowid DESC LIMIT ?",[*params,limit+1]).fetchall()
    page=results[:limit]
    waiting=[(c,h) for _,_,c,h,_,_,_,_,v,y in page if c+60*(h+1)<=now and not (valid_epoch(v,now) and type(y) is int and y in (0,1))]
    bounds=None
    if waiting:
        hi=max(c+60*h for c,h in waiting)
        lo=max(min(c for c,_ in waiting)-900,hi-7*86400)
        present,valid=bar_map(conn,lo,hi,now);conflicts=conflict_set(conn,lo,hi)
        bounds=lo,present,valid,conflicts
    out=[]
    for uid,run,c,h,issue,prob,base,version,scored,actual in page:
        t=c+60*(h+1);issued=valid_epoch(issue,now)
        if issued is not None and not c+60<=issued<t:issued=None
        observed=valid_epoch(scored,now)
        verified=observed is not None and observed>=t and type(actual) is int and actual in (0,1)
        p=probability(prob)
        direction=("UP" if p>=.5 else "NOT_UP") if p is not None and issued is not None else None
        reason=None
        if verified:state="SCORED"
        elif t>now:state="PENDING";reason="target_not_closed"
        else:
            state="AWAITING_EVIDENCE"
            reason=outcome_reason(c,h,now,*bounds[1:]) if bounds and c-900>=bounds[0] else "outside_recent_review_window"
        out.append({"id":uid,"run":safe_id(run),"horizon":h,"anchor_close":c+60,"target_close":t,
           "issued_at":issued,"model_version":safe_id(version),"probability_up":p if issued is not None else None,
           "baseline_up":probability(base) if issued is not None else None,"forecast_direction":direction,
           "actual_direction":("UP" if actual else "NOT_UP") if verified else None,
           "verified_at":observed if verified else None,"state":state,"reason":reason,
           "correct":(direction==("UP" if actual else "NOT_UP")) if direction is not None and verified else None})
    return {"rows":out,"current_run":current,"next_before":page[-1][0] if len(results)>limit and page else None,"checked_at":now}
