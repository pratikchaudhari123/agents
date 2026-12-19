"""Paper-only read receipt, single review, and exact-contract outcome for scheduled index reports."""
from contextlib import closing
from datetime import datetime,timezone,timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import json,math,os,re,sqlite3,tempfile

ROOT=Path(__file__).resolve().parent
DB=ROOT/".jarvis/chat.db"
RECEIPT=ROOT/"static/market-report-review.json"
TASKS={"6b0dd9f5b36c8191bebf9735055f62f9","6b0dda67b59481919a268d69c2c81e05"}
MARKETS=("nifty","sensex")
IST=ZoneInfo("Asia/Kolkata")
SCHEMA="""
CREATE TABLE IF NOT EXISTS market_report_reviews(
 report_id TEXT NOT NULL, market TEXT NOT NULL, payload TEXT NOT NULL, imported_ms INTEGER NOT NULL,
 PRIMARY KEY(report_id,market));
CREATE TABLE IF NOT EXISTS market_report_followup(
 report_id TEXT NOT NULL, market TEXT NOT NULL, stage TEXT NOT NULL, evidence TEXT NOT NULL,
 PRIMARY KEY(report_id,market,stage));
CREATE TRIGGER IF NOT EXISTS report_review_lock_update BEFORE UPDATE ON market_report_reviews BEGIN SELECT RAISE(ABORT,'immutable paper report review'); END;
CREATE TRIGGER IF NOT EXISTS report_review_lock_delete BEFORE DELETE ON market_report_reviews BEGIN SELECT RAISE(ABORT,'immutable paper report review'); END;
CREATE TRIGGER IF NOT EXISTS report_followup_lock_update BEFORE UPDATE ON market_report_followup BEGIN SELECT RAISE(ABORT,'immutable paper report followup'); END;
CREATE TRIGGER IF NOT EXISTS report_followup_lock_delete BEFORE DELETE ON market_report_followup BEGIN SELECT RAISE(ABORT,'immutable paper report followup'); END;
"""
BLOCK=re.compile(r"(?ms)^\s*```jarvis-paper-v1[ \t]*\r?\n(.*?)^\s*```[ \t]*$")
def epoch(x):
 try:
  t=datetime.fromisoformat(x.replace("Z","+00:00"))
  return int(t.timestamp()*1000) if t.utcoffset() is not None else None
 except (ValueError,TypeError,AttributeError,OverflowError):return None
def number(x):
 return type(x) in (int,float) and math.isfinite(x) and x>0
def expiry(x):
 if not isinstance(x,str):return None
 for fmt in ("%Y-%m-%d","%d%b%Y"):
  try:return datetime.strptime(x,fmt).date().isoformat()
  except ValueError:pass
 return None
def in_session(ms):
 t=datetime.fromtimestamp(ms/1000,IST)
 return t.weekday()<5 and (9*60+15)<=t.hour*60+t.minute<930
def decode(text,market):
 blocks=BLOCK.findall(text)
 if len(blocks)==1 and len(blocks[0])<=2048:
  try:
   data=json.loads(blocks[0])
   if set(data)!=set(MARKETS):return "NOT EXTRACTED",None
   r=data[market]
   if not isinstance(r,dict) or set(r)!={"prior","candidate"} or r["prior"] not in ("WAIT","CE","PE"):return "NOT EXTRACTED",None
   c=r["candidate"]
   if (not isinstance(c,dict) or set(c)!={"expiry","strike","side","valid_until"}
       or not expiry(c["expiry"]) or not number(c["strike"]) or c["side"] not in ("CE","PE")
       or (r["prior"]!="WAIT" and c["side"]!=r["prior"]) or epoch(c["valid_until"]) is None):
    return r["prior"],None
   return r["prior"],{**c,"expiry":expiry(c["expiry"])}
  except (ValueError,TypeError,KeyError):pass
 prior="WAIT" if re.search(r"(?im)^\s*\**(?:final|primary) paper decision:\s*(?:NO TRADE|WAIT)\b",text) else "NOT EXTRACTED"
 return prior,None

def ready(frame,market,at):
 u=frame.get("updated_ms")
 return (frame.get("protocol")=="dual-v1" and frame.get("summary_version")==1 and frame.get("state")=="receiving"
    and not frame.get("replay") and frame.get("mode")!="REPLAY" and type(u) is int and 0<=at-u<=2500
    and (frame.get("markets",{}).get(market) or {}).get("state")=="receiving")
def exact(frame,market,want,at):
 if not ready(frame,market,at):return None
 rows=((frame["markets"][market].get("premium") or {}).get("rows") or [])
 matches=[]
 for r in rows:
  q=r.get("exchange_ms");b=r.get("bid");a=r.get("ask");token=r.get("token")
  if (r.get("stale") is False and isinstance(token,str) and token.isdigit() and r.get("side")==want["side"]
      and expiry(r.get("expiry"))==want["expiry"] and r.get("strike")==want["strike"]
      and (want.get("token") is None or token==want["token"]) and type(q) is int and 0<=at-q<=5000
      and number(b) and number(a) and b<=a and (a-b)/((a+b)/2)<=.03):
   matches.append({"token":token,"expiry":want["expiry"],"strike":r["strike"],"side":r["side"],"bid":b,"ask":a,"exchange_ms":q})
 return matches[0] if len(matches)==1 else None

def decide(report,market,imported,read_at,frame,opening):
 source=epoch(report["asof"])
 prior,c=decode(report["text"],market)
 result=dict(report_id=report["id"],reminder=report["title"],market=market,prior=prior,decision="WAIT",
             published_ms=source,imported_ms=imported,read_ms=read_at,decision_ms=read_at,delay_ms=imported-source)
 def stop(reason):return {**result,"reason":reason}
 if not in_session(read_at):return stop("Outside the configured market session; no paper entry.")
 if not 0<=read_at-source<=300000:return {**stop("Expired: report older than five minutes at review."),"expired":True}
 if not c:return stop("No unambiguous, valid exact-contract candidate in the full report.")
 until=epoch(c["valid_until"])
 local=datetime.fromtimestamp(read_at/1000,IST)
 if until<=read_at or until-source>1800000 or not in_session(read_at+316000) or c["expiry"]<local.date().isoformat():
  return stop("Report validity, expiry or five-minute scoring window does not qualify.")
 evidence=(opening.get(market) or {}).get("decision_evidence") or {}
 spot_at=evidence.get("spot_at");direction=evidence.get("state")
 if not number(evidence.get("spot")) or not number(spot_at) or not 0<=read_at-spot_at*1000<=90000:
  return stop("No fresh timestamped Angel One index spot.")
 if direction!={"CE":"UP","PE":"DOWN"}[c["side"]]:return stop("Verified opening-range direction does not confirm the same side.")
 tick=exact(frame,market,c,read_at)
 if not tick:return stop("Exact contract missing, stale, ambiguous or spread too wide.")
 return {**result,"decision":c["side"],"reason":"Fresh index direction and exact two-sided quote qualified; paper only.",
         "spot":evidence["spot"],"spot_ms":round(spot_at*1000),"contract":tick,"valid_until_ms":until}

def connect(path):
 db=sqlite3.connect(path,timeout=4);db.row_factory=sqlite3.Row
 db.executescript(SCHEMA);return db
def ingest(incoming,imported,read_at,frame,opening,path=DB):
 from market_reminder_sync import stamp
 targets={(x["id"],stamp((x.get("result") or {}).get("at"))) for x in incoming if isinstance(x,dict)
          and x.get("id") in TASKS and isinstance(x.get("result"),dict) and not x["result"].get("truncated")
          and not x["result"].get("failure") and x["result"].get("text")}
 if not targets:return 0
 count=0
 with closing(connect(path)) as db,db:
  db.execute("BEGIN IMMEDIATE")
  for task,t in targets:
   if t is None or int(t.timestamp()*1000)>imported:continue
   for r in db.execute("SELECT * FROM market_analysis_archive WHERE task=? AND asof=? AND partial=0 AND failure=0",
      (task,t.isoformat())).fetchall():
    for m in MARKETS:
     if m not in json.loads(r["markets"]):continue
     if db.execute("SELECT 1 FROM market_report_reviews WHERE report_id=? AND market=?",(r["id"],m)).fetchone():continue
     payload=decide(r,m,imported,read_at,frame,opening)
     count+=db.execute("INSERT OR IGNORE INTO market_report_reviews VALUES(?,?,?,?)",
      (r["id"],m,json.dumps(payload,allow_nan=False),imported)).rowcount
 return count
def advance(frame,at,path=DB):
 changed=0
 with closing(connect(path)) as db,db:
  db.execute("BEGIN IMMEDIATE")
  rows=db.execute("""SELECT r.payload,e.evidence AS entry FROM market_report_reviews r
   LEFT JOIN market_report_followup e ON e.report_id=r.report_id AND e.market=r.market AND e.stage='entry'
   WHERE json_extract(r.payload,'$.decision') IN ('CE','PE') AND NOT EXISTS(
    SELECT 1 FROM market_report_followup o WHERE o.report_id=r.report_id AND o.market=r.market AND o.stage='outcome')""").fetchall()
  for r in rows:
   d=json.loads(r["payload"]);ent=json.loads(r["entry"]) if r["entry"] else None
   if not ent:
    latest=min(d["valid_until_ms"],d["read_ms"]+15000)
    tick=exact(frame,d["market"],d["contract"],at)
    if tick and d["read_ms"]<=tick["exchange_ms"]<=latest and at<=latest:
     stage="entry";val=tick
    elif at>latest:
     stage="outcome";val={"state":"UNSCORED","reason":"No first fresh same-contract ask after decision."}
    else:continue
   else:
    due=ent["exchange_ms"]+300000
    if at<due:continue
    tick=exact(frame,d["market"],d["contract"],at)
    if tick and due<=tick["exchange_ms"]<=due+15000 and at<=due+15000:
     pnl=tick["bid"]-ent["ask"]
     stage="outcome";val={"state":"SCORED","target_ms":due,"exit":tick,"gross_rupees":round(pnl,2),"gross_pct":round(100*pnl/ent["ask"],3)}
    elif at>due+15000:
     stage="outcome";val={"state":"UNSCORED","reason":"No same-contract bid in the five-minute target window.","target_ms":due}
    else:continue
   changed+=db.execute("INSERT OR IGNORE INTO market_report_followup VALUES(?,?,?,?)",
    (d["report_id"],d["market"],stage,json.dumps(val,allow_nan=False))).rowcount
 return changed
def publish_receipts(path=DB,output=RECEIPT):
 with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
  review_ready={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE name IN ('market_report_reviews','market_report_followup')")}
  rows=db.execute("""SELECT r.payload,e.evidence,o.evidence FROM market_report_reviews r
   LEFT JOIN market_report_followup e ON e.report_id=r.report_id AND e.market=r.market AND e.stage='entry'
   LEFT JOIN market_report_followup o ON o.report_id=r.report_id AND o.market=r.market AND o.stage='outcome'
   ORDER BY r.imported_ms DESC LIMIT 24""").fetchall() if len(review_ready)==2 else []
  from market_report_receipts import receipts
  primary=receipts(db)
 payload={"receipts":primary,"reviews":[{**json.loads(a),"entry":json.loads(b) if b else None,"outcome":json.loads(c) if c else None} for a,b,c in rows]}
 with tempfile.NamedTemporaryFile(mode="w",dir=output.parent,delete=False) as f:
  json.dump(payload,f,allow_nan=False);tmp=f.name
 os.chmod(tmp,0o644);os.replace(tmp,output)
def after_import(incoming,now):
 from issue_found import OPENER,local_read
 from market_manager import watch_opening_status
 if not any(isinstance(x,dict) and x.get("id") in TASKS and x.get("result") for x in incoming):return 0
 frame={}
 try:
  with OPENER.open("http://127.0.0.1:8765/",timeout=3) as f:
   token=re.search(r'name="jarvis-token" content="([^"]+)"',f.read(100000).decode()).group(1)
  frame=local_read("/dashboard/angel-one/live-options/nifty",token)
 except (OSError,AttributeError,ValueError):pass
 read=datetime.now(timezone.utc)
 out=ingest(incoming,int(now.timestamp()*1000),int(read.timestamp()*1000),frame,watch_opening_status(read,frame=frame))
 if out:publish_receipts()
 return out

def drain_intake(path=DB,output=RECEIPT):
 from issue_found import OPENER,local_read
 from market_manager import watch_opening_status
 from market_report_receipts import pending
 backlog=pending(path)
 frame={}
 if backlog:
    try:
        with OPENER.open("http://127.0.0.1:8765/",timeout=3) as f:
            token=re.search(r'name="jarvis-token" content="([^"]+)"',f.read(100000).decode()).group(1)
        frame=local_read("/dashboard/angel-one/live-options/nifty",token)
    except (OSError,AttributeError,ValueError):pass
 reviewed=0
 if backlog:
    read=datetime.now(timezone.utc)
    read_ms=int(read.timestamp()*1000)
    opening=watch_opening_status(read,path=path,frame=frame)
    with closing(connect(path)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        for item in backlog:
            r=db.execute("SELECT * FROM market_analysis_archive WHERE id=? AND partial=0 AND failure=0",(item["id"],)).fetchone()
            if not r:continue
            for m in MARKETS:
                if m not in json.loads(r["markets"]):continue
                decision=decide(r,m,item["imported_ms"],read_ms,frame,opening)
                reviewed+=db.execute("INSERT OR IGNORE INTO market_report_reviews VALUES(?,?,?,?)",
                  (r["id"],m,json.dumps(decision,allow_nan=False),item["imported_ms"])).rowcount
 publish_receipts(path,output)
 return reviewed
