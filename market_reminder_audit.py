"""Compare explicitly timestamped archive forecasts; do not infer trades from prose."""
from contextlib import closing
import hashlib,json,math,re,sqlite3
from pathlib import Path
from market_reminder_sync import stamp
ROOT=Path(__file__).resolve().parent
DB=ROOT/".jarvis/chat.db"
BTC=ROOT/".jarvis/specialists.db"
BLOCK=re.compile(r"(?m)^\s*```jarvis-forecast-v1\s*\n([^\x60]{1,12000})\n\s*```\s*$")
MARKETS=("nifty","sensex","btc")
def number(v):
    return type(v) in (int,float) and math.isfinite(v) and 0<v<=1_000_000_000

def typed(text,market,published):
    m=BLOCK.search(text)
    if not m:return []
    try: data=json.loads(m.group(1))
    except ValueError:return []
    if not isinstance(data,list) or len(data)>24:return []
    rows=[]
    for f in data:
        if not isinstance(f,dict) or f.get("market")!=market or f.get("direction") not in ("UP","DOWN"):continue
        required={"market","symbol","reference_at","issued_at","target_at","reference","direction"}
        if market!="btc":required|={"expiry","strike","side"}
        if set(f)!=required or not number(f["reference"]):continue
        if market=="btc":
            if f["symbol"]!="BTCUSD":continue
        elif (f["symbol"]!=market.upper() or not isinstance(f["expiry"],str)
              or not re.fullmatch(r"[0-9]{2}[A-Z]{3}[0-9]{4}",f["expiry"]) or
              not number(f["strike"]) or f["side"] not in ("CE","PE")):continue
        ref,issued,target=map(stamp,(f["reference_at"],f["issued_at"],f["target_at"]))
        if not ref or not issued or not target:continue
        if not (ref<=issued<=published<target and 0<=(issued-ref).total_seconds()<=120 and
                (published-issued).total_seconds()<=120 and (target-issued).total_seconds() in (300,900,1800,3600)):continue
        if any(x.microsecond for x in (ref,target)):continue
        record={**f,"reference_at":int(ref.timestamp()),"issued_at":int(issued.timestamp()),"target_at":int(target.timestamp())}
        rows.append(record)
    return rows

def compare(f,lookup,now):
    if f["target_at"]>now:return {"state":"pending"}
    first,last=lookup(f)
    if not number(first) or not number(last) or abs(first-f["reference"])>0.011:return {"state":"unverified"}
    change=round(last-first,4)
    return {"state":"flat" if not change else "hit" if (change>0)==(f["direction"]=="UP") else "miss",
            "actual_change":change,"actual_percent":round(100*change/first,4)}

def db_quote(f,db_path,btc_path,observed_now):
    market=f["market"];start=f["reference_at"];target=f["target_at"]
    path=btc_path if market=="btc" else db_path
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)) as c:
            if market=="btc":
                if start%60 or target%60 or c.execute("SELECT 1 FROM btc_minute_conflicts WHERE t BETWEEN ? AND ? LIMIT 1",(start-60,target-60)).fetchone():return None,None
                prices=dict(c.execute("SELECT t,c FROM btc_minute_bars WHERE t IN (?,?)",(start-60,target-60)))
                return prices.get(start-60),prices.get(target-60)
            q=lambda sql,params:c.execute(sql,params).fetchone()
            a=q("SELECT session_date,snapshot FROM index_option_observations WHERE code=? AND expiry=? AND exchange_at=?",(market,f["expiry"],start))
            if not a:return None,None
            b=q("""SELECT session_date,snapshot FROM index_option_observations WHERE code=? AND expiry=? AND session_date=?
                   AND exchange_at BETWEEN ? AND ? ORDER BY exchange_at LIMIT 1""",(market,f["expiry"],a[0],target,min(target+60,observed_now)))
            if not b:return None,None
            side="call" if f["side"]=="CE" else "put"
            def quote(row):
                d=json.loads(row[1])
                if d.get("data_state")!="LIVE" or d.get("expiry")!=f["expiry"]:return {}
                return next((q for q in d["strikes"] if q.get("strike")==f["strike"]),{})
            x,y=quote(a),quote(b)
            v,w=x.get(side+"_volume"),y.get(side+"_volume")
            if type(v) not in (float,int) or type(w) not in (float,int) or not 0<=v<w:return None,None
            return x.get(side+"_ltp"),y.get(side+"_ltp")
    except (OSError,sqlite3.Error,ValueError,KeyError,TypeError):return None,None

def audit(now,path=DB,btc_path=BTC):
    result={m:{"versions":0,"legacy_or_invalid":0,"partial_or_failed":0,"pending":0,"unverified":0,"hit":0,"miss":0,"flat":0} for m in MARKETS}
    seen=set()
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)) as c:
            records=c.execute("SELECT task,asof,markets,text,partial,failure FROM market_analysis_archive WHERE task NOT LIKE 'local-paper-tape-%' ORDER BY asof,partial,id LIMIT 300").fetchall()
            total=c.execute("SELECT count(*) FROM market_analysis_archive WHERE task NOT LIKE 'local-paper-tape-%'").fetchone()[0]
    except (OSError,sqlite3.Error):return {"markets":result,"sample_limited":False}
    for task,asof,markets,text,partial,failed in records:
        published=stamp(asof)
        if not published or published>now:continue
        for m in json.loads(markets):
            if m not in result:continue
            bucket=result[m];bucket["versions"]+=1
            if partial or failed:bucket["partial_or_failed"]+=1;continue
            rows=typed(text,m,published)
            if not rows:bucket["legacy_or_invalid"]+=1;continue
            for f in rows:
                identity=tuple(f[k] for k in ("market","symbol","expiry","strike","side","issued_at","target_at") if k in f)
                if identity in seen:continue
                seen.add(identity)
                outcome=compare(f,lambda r:db_quote(r,path,btc_path,int(now.timestamp())),int(now.timestamp()))
                bucket[outcome["state"]]+=1
    return {"markets":result,"sample_limited":total>300}
