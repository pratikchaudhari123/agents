"""NIFTY-only local analysis of timestamped Angel One snapshots. No broker calls."""
import json, math, os, sqlite3, tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parent
IST=ZoneInfo("Asia/Kolkata")
SIDES={"CE":"call","PE":"put"}

def n(v):
    return v if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) else None

def delta(a,b):
    return round(a-b,2) if n(a) is not None and n(b) is not None else None

def quote(row, side, k):
    return n(row.get(SIDES[side]+"_"+k))

def index(rows):
    return {r["strike"]:r for r in (rows or []) if (n(r.get("strike")) or 0)>0}

def premium_observations(previous_at, previous, current_at, current):
    """Rank observed moves across both sides of the whole comparable chain."""
    blank={"checked":0,"matched":0,"moves":[]}
    if (type(previous_at) is not int or type(current_at) is not int
            or not 45<=current_at-previous_at<=600
            or not current.get("expiry") or current.get("expiry")!=previous.get("expiry")
            or current.get("data_state")!="LIVE" or previous.get("data_state")!="LIVE"):
        return blank
    old_time=datetime.fromtimestamp(previous_at,IST)
    new_time=datetime.fromtimestamp(current_at,IST)
    if old_time.date()!=new_time.date() or new_time.weekday()>=5:
        return blank
    old=index(previous.get("strikes"))
    new=index(current.get("strikes"))
    matches=0
    moves=[]
    for strike,row in new.items():
        if strike not in old:
            continue
        before=old[strike]
        for side in SIDES:
            a,z=quote(before,side,"ltp"),quote(row,side,"ltp")
            v0,v1=quote(before,side,"volume"),quote(row,side,"volume")
            bid,ask=quote(row,side,"bid"),quote(row,side,"ask")
            if (a is None or z is None or a<=0 or z<=0 or v0 is None or v1 is None or v0<0 or v1<=v0
                    or bid is None or ask is None or not 0<bid<=ask or (ask-bid)/ask>.03):
                continue
            matches+=1
            change=z-a
            ratio=change/a
            if abs(change)<5 or abs(ratio)<.20:
                continue
            moves.append({"strike":strike,"side":side,"before":a,"ltp":z,
                          "premium_delta":round(change,2),"percent":round(100*ratio,1),
                          "volume_delta":delta(v1,v0),"oi_delta":delta(quote(row,side,"oi"),quote(before,side,"oi")),
                          "spread_pct":round(100*(ask-bid)/ask,2)})
    moves.sort(key=lambda item:(-abs(item["percent"]),-item["volume_delta"],item["strike"]))
    return {"checked":2*len(new),"matched":matches,"moves":moves[:6]}


def opening_gate(code, now, samples, expected=None, candidate=None):
    """Validate a sampled regular opening range, not an official bar."""
    if code not in ("nifty","sensex") or now.utcoffset() is None:
        raise ValueError("Exact market and timezone are required")
    local=now.astimezone(IST)
    start=int(local.replace(hour=9,minute=15,second=0,microsecond=0).timestamp())
    end=start+900
    result={"market":code,"state":"WAIT","start":start,"end":end,"checked_at":int(now.timestamp()),"samples":0,"missing":[]}
    if local.weekday()>=5 or now.timestamp()<start:
        return {**result,"reason":"Outside the configured regular opening window."}
    points={}
    for row in samples:
        if not isinstance(row,dict) or row.get("market")!=code or row.get("data_state")!="LIVE":
            continue
        try:
            t=datetime.fromisoformat(row["spot_exchange_time"].replace("Z","+00:00"))
            if t.utcoffset() is None:continue
            ts=int(t.timestamp())
        except (KeyError,TypeError,AttributeError,ValueError):continue
        spot=n(row.get("spot"))
        if ts<start or ts>=end or ts>now.timestamp() or spot is None or spot<=0:continue
        points.setdefault(ts, spot)
    times=sorted(points)
    result["samples"]=len(times)
    observed_end=min(result["checked_at"],end)
    if not times and observed_end>start:result["missing"].append([start,observed_end])
    if times:
        if times[0]-start>60:result["missing"].append([start,times[0]])
        for a,b in zip(times,times[1:]):
            if b-a>120:result["missing"].append([a,b])
        if observed_end-times[-1]>120:result["missing"].append([times[-1],observed_end])
    if now.timestamp()<end:
        return {**result,"reason":"Full 15-minute range is not due yet."}
    if len(times)<8 or result["missing"]:
        return {**result,"reason":"Missing verified index-spot samples in the opening window."}
    if expected is not None and (not isinstance(candidate,dict)
       or any(expected.get(k) is None or expected.get(k)!=candidate.get(k) for k in ("market","token","expiry","strike","side"))
       or expected.get("market")!=code or not isinstance(expected.get("token"),str)
       or not expected["token"].isdigit() or expected.get("side") not in ("CE","PE")):
        return {**result,"reason":"Exact option contract or expiry did not match."}
    return {**result,"state":"READY","low":min(points.values()),"high":max(points.values()),
            "reason":"Sampled opening range verified; this is an observation, not a forecast."}


def direction_evidence(samples):
    """Paper confirmation, never a trade or a prediction. Reuse captured Angel One data."""
    def wait(reason, opening=None, confirmed=0):
        return dict(state="WAIT",reason=reason,opening=opening,confirmed=confirmed)
    if not samples:return wait("No verified NIFTY observations.")
    at,current=samples[-1]
    local=datetime.fromtimestamp(at,IST)
    start=int(local.replace(hour=9,minute=15,second=0,microsecond=0).timestamp())
    end=start+900
    def usable(ts,row):
        return row.get("data_state")=="LIVE" and row.get("expiry")==current.get("expiry") and (n(row.get("spot")) or 0)>0 and start<=ts
    early=[(ts,row["spot"]) for ts,row in samples if start<=ts<end and usable(ts,row)]
    if (len(early)<2 or early[0][0]-start>120 or end-early[-1][0]>120
        or any(b[0]-a[0]>120 for a,b in zip(early,early[1:]))):
        return wait("Opening range needs verified samples from both ends, with no gap over two minutes.")
    band=dict(low=min(q[1] for q in early),high=max(q[1] for q in early),samples=len(early))
    if len(samples)<2:return wait("Awaiting two post-opening observations.",band)
    prev_at,previous=samples[-2]
    if prev_at<end or not 0<at-prev_at<=180 or not usable(at,current) or not usable(prev_at,previous):
        return wait("Awaiting two nearby, same-expiry post-opening observations.",band)
    a,b=previous["spot"],current["spot"]
    side="CE" if min(a,b)>band["high"] else "PE" if max(a,b)<band["low"] else None
    if side is None:return wait("Spot has not held outside the sampled opening range for two observations.",band)
    before=index(previous.get("strikes")); last=index(current.get("strikes"))
    matched=0
    for strike in sorted(last,key=lambda k:abs(k-b))[:5]:
        if strike not in before:continue
        x,y=before[strike],last[strike]
        z=[quote(q,side,k) for q in (x,y) for k in ("bid","ask","volume")]
        if any(v is None for v in z):continue
        b0,a0,v0,b1,a1,v1=z
        if (0<b0<=a0 and 0<b1<=a1 and v1>v0>=0
          and (a0-b0)/((a0+b0)/2)<=.03 and (a1-b1)/((a1+b1)/2)<=.03
          and a1+b1>a0+b0):
            matched+=1
    if not matched:return wait("Spot moved, but no nearby contract on the same side has a rising midpoint, added volume and a spread within 3%.",band)
    return dict(state=side+" observed",reason="Two verified spot observations and nearby option quotes agree. Not a forecast.",opening=band,confirmed=matched)


def analyze(samples):
    if not samples:
        return dict(state="awaiting",detail="No timestamped live NIFTY observations yet.")
    at,s=samples[-1]
    spot=s["spot"]
    prev_at,p=samples[-2] if len(samples)>1 else (None,{})
    last=index(s.get("strikes"))
    prev=index(p.get("strikes"))
    near=sorted(last,key=lambda k:(abs(k-spot),k))[:5]
    tracked=[]
    for k in near:
        for side in SIDES:
            row,old=last[k],prev.get(k,{})
            v0,v1=quote(old,side,"volume"),quote(row,side,"volume")
            traded=v0 is not None and v1 is not None and v1>v0
            ltp=quote(row,side,"ltp")
            bid,ask=quote(row,side,"bid"),quote(row,side,"ask")
            gap=(ask-bid)/ask*100 if bid is not None and ask is not None and 0<bid<=ask else None
            tracked.append(dict(strike=k,side=side,ltp=ltp,
                premium_delta=delta(ltp,quote(old,side,"ltp")) if traded and (ltp or 0)>0 and (quote(old,side,"ltp") or 0)>0 else None,
                oi_delta=delta(quote(row,side,"oi"),quote(old,side,"oi")),
                traded_volume=delta(v1,v0) if v0 is not None and v1 is not None and v1>=v0 else None,
                spread_pct=round(gap,2) if gap is not None else None))
    observed=[r for r in tracked if r["premium_delta"] is not None]
    ce_up=sum(r["side"]=="CE" and r["premium_delta"]>0 for r in observed)
    pe_up=sum(r["side"]=="PE" and r["premium_delta"]>0 for r in observed)
    cheap=[]
    # Freeze each candidate at the first recorded session snapshot, not retrospectively at a low.
    start_at,start=samples[0]
    first=index(start.get("strikes"))
    indexed=[(t,index(d.get("strikes"))) for t,d in samples[1:]]
    for side in SIDES:
        candidates=[(k,r) for k,r in first.items() if 1<=(quote(r,side,"ltp") or 0)<=10 and (quote(r,side,"volume") or 0)>0]
        for k,r in sorted(candidates,key=lambda e:(-quote(e[1],side,"volume"),e[0]))[:5]:
            base=quote(r,side,"ltp"); target=round(base*2,2)
            last_volume=quote(r,side,"volume"); high=base; touch=None
            for ts, chain in indexed:
                opt=chain.get(k,{})
                v,price=quote(opt,side,"volume"),quote(opt,side,"ltp")
                if v is not None and v>last_volume and (price or 0)>0:
                    last_volume=v; high=max(high,price)
                    if touch is None and price>=target:touch=ts
            last_contract=last.get(k,{})
            latest=quote(last_contract,side,"ltp")
            cheap.append(dict(strike=k,side=side,baseline=base,target=target,
                sampled_high=high,first_observed_touch=touch,latest_ltp=latest if (latest or 0)>0 else None))
    return dict(state="observed",direction=direction_evidence(samples),expiry=s["expiry"],exchange_at=at,previous_at=prev_at,
        baseline_at=start_at,samples=len(samples),spot=spot,spot_delta=delta(spot,p.get("spot")),
        advances={"CE":ce_up,"PE":pe_up,"compared":len(observed)},tracked=tracked,cheap=cheap,
        option_alerts=premium_observations(prev_at,p,at,s),
        detail="Changes use same-expiry snapshots. Premium change requires added reported trade volume. Target times are first sampled observations, not fills. Greeks and news are not in this feed.")

def run():
    now=datetime.now(IST); date=now.date().isoformat()
    dest=ROOT/"static/nifty-intraday-analysis.json"
    doc=dict(state="awaiting",detail="Waiting for new live NIFTY quotes.")
    if now.weekday()<5 and 915<=now.hour*100+now.minute<=1535:
        db=(ROOT/".jarvis/chat.db").as_uri()+"?mode=ro"
        with sqlite3.connect(db,uri=True,timeout=3) as c:
            latest=c.execute("""SELECT expiry,exchange_at FROM index_option_observations
                WHERE code='nifty' AND session_date=? ORDER BY exchange_at DESC LIMIT 1""",(date,)).fetchone()
            if latest:
                try: cached=json.loads(dest.read_text())
                except (OSError,ValueError):cached={}
                if cached.get("exchange_at")==latest[1] and cached.get("expiry")==latest[0] and "direction" in cached:return
                samples=[(ts,json.loads(raw)) for ts,raw in c.execute("""SELECT exchange_at,snapshot
                    FROM index_option_observations WHERE code='nifty' AND session_date=? AND expiry=?
                    ORDER BY exchange_at""",(date,latest[0]))]
                # The collector stores only verified LIVE rows. Apply the evidence gate again.
                samples=[(t,s) for t,s in samples if s.get("data_state")=="LIVE" and (n(s.get("spot")) or 0)>0
                         and s.get("expiry")==latest[0] and isinstance(s.get("strikes"),list)]
                doc=analyze(samples)
            elif dest.exists():return
    elif dest.exists():return
    with tempfile.NamedTemporaryFile(mode="w",dir=dest.parent,encoding="utf-8",delete=False) as f:
        json.dump(doc,f,ensure_ascii=False,allow_nan=False)
        f.write("\n"); tmp=f.name
    os.chmod(tmp,0o644)
    os.replace(tmp,dest)

if __name__=="__main__":run()
