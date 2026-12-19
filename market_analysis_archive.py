"""Owner-local version history for actual imported Scheduled Task reports."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3

DB=Path(__file__).resolve().parent/".jarvis/chat.db"
BYTES=64_000
MARKETS=("btc","nifty","sensex")
ID=re.compile(r"[a-zA-Z0-9_-]{10,96}")


def persist(previous, updated, incoming, now, path=DB, *, native_receipts=False):
    from market_reminder_sync import stamp
    collected={}
    # Later incoming copy can be longer; never replace a complete archive with a truncated preview.
    linked={row["id"]:row for row in updated["tasks"]}
    for row in [*previous["tasks"],*updated["tasks"],*incoming]:
        ident=row.get("id") if isinstance(row,dict) else None
        if not isinstance(ident,str) or not ID.fullmatch(ident) or ident not in linked: continue
        source=linked[ident]
        markets=[m for m in MARKETS if m in source.get("markets",[])]
        if not markets: continue
        result=row.get("result")
        if not isinstance(result,dict): continue
        at=stamp(result.get("at"))
        text=result.get("text")
        if not at or at>now or not isinstance(text,str) or not text.strip(): continue
        raw=text.encode()
        clipped=raw[:BYTES].decode(errors="ignore")
        at=at.isoformat()
        key=(ident,at)
        entry=(ident,at,source["title"],json.dumps(markets),clipped,
               result.get("truncated") is True or len(raw)>BYTES,result.get("failure") is True)
        old=collected.get(key)
        if not old or (old[5] and (not entry[5] or len(entry[4])>len(old[4]))):
            collected[key]=entry
    arrived={(r["id"], at.isoformat(),r["result"]["text"]) for r in incoming if isinstance(r,dict) and
             isinstance(r.get("id"),str) and isinstance(r.get("result"),dict) and
             isinstance(r["result"].get("text"),str) and not r["result"].get("truncated") and
             not r["result"].get("failure") and (at:=stamp(r["result"].get("at"))) is not None} if native_receipts else set()
    changed=0
    with closing(sqlite3.connect(path,timeout=5)) as c,c:
        c.execute("""CREATE TABLE IF NOT EXISTS market_analysis_archive(
            id TEXT PRIMARY KEY, task TEXT NOT NULL, asof TEXT NOT NULL, title TEXT NOT NULL,
            markets TEXT NOT NULL, text TEXT NOT NULL, partial INTEGER NOT NULL, failure INTEGER NOT NULL)""")
        if native_receipts:
            from market_report_receipts import schema,accept
            schema(c)
        for ident,at,title,markets,text,partial,failure in collected.values():
            ver=hashlib.sha256(json.dumps([ident,at,text,partial,failure],ensure_ascii=False).encode()).hexdigest()[:32]
            existing=c.execute("""SELECT 1 FROM market_analysis_archive
                WHERE task=? AND asof=? AND partial=0 AND ?=1 AND failure=? LIMIT 1""",(ident,at,partial,failure)).fetchone()
            if existing: continue
            inserted=c.execute("INSERT OR IGNORE INTO market_analysis_archive VALUES(?,?,?,?,?,?,?,?)",
                               (ver,ident,at,title,markets,text,partial,failure)).rowcount
            changed+=inserted
            if inserted and native_receipts and not partial and not failure and (ident,at,text) in arrived:
                accept(c,ver,ident,int(stamp(at).timestamp()*1000),int(now.timestamp()*1000))
    return changed


def view(market, version=None, path=DB):
    if market not in MARKETS or (version is not None and (not isinstance(version,str) or not re.fullmatch(r"[a-f0-9]{32}",version))):
        raise ValueError("Invalid archive scope")
    if not path.is_file(): return None if version else []
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)) as c:
        c.row_factory=sqlite3.Row
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='market_analysis_archive'").fetchone(): return None if version else []
        base=""" FROM market_analysis_archive a
            WHERE EXISTS (SELECT 1 FROM json_each(a.markets) WHERE value=?) AND a.task NOT LIKE 'local-paper-tape-%'"""
        if version:
            row=c.execute("SELECT id,asof,title,text,partial,failure"+base+" AND id=?",(market,version)).fetchone()
            return dict(row) if row else None
        rows=c.execute("SELECT id,asof,title,partial,failure"+base+" ORDER BY asof DESC,partial ASC,id LIMIT 30",(market,))
        return [dict(r) for r in rows]



def observed_move_audit(rows):
    from math import isfinite
    num=lambda v:type(v) in (int,float) and isfinite(v)
    counts={k:0 for k in ("rising","qualified","spread","volume","momentum","unusable","paired_book","not_positive","unknown_book")}
    examples=[]
    for r in rows:
        w=r.get("windows") or {};f=w.get("5") or {};gain,pct=f.get("change"),f.get("percent")
        if not(num(gain) and num(pct)) or gain<=0 or (gain<1 and pct<20):continue
        counts["rising"]+=1
        b,a=r.get("bid"),r.get("ask")
        if not(num(b) and num(a) and 0<b<=a):reason="unusable"
        elif (a-b)/((a+b)/2)>.03 or a-b>gain:reason="spread"
        elif not num(f.get("volume_change")) or f["volume_change"]<=0:reason="volume"
        elif r.get("one_positive") is not True or not num((w.get("3") or {}).get("change")) or w["3"]["change"]<=0:reason="momentum"
        else:reason="qualified" if r.get("qualified") is True else "unusable"
        counts[reason]+=1
        ref,t,now=f.get("reference_ask"),f.get("reference_exchange_ms"),r.get("exchange_ms")
        edge=None
        if num(ref) and ref>0 and num(b) and b>0 and type(t)is int and type(now)is int and 290000<=now-t<=310000:
            edge=round(b-ref,2);counts["paired_book"]+=1;counts["not_positive"]+=edge<=0
        else:counts["unknown_book"]+=1
        examples.append({"strike":r.get("strike"),"side":r.get("side"),"mid_pct":round(pct,2),"reason":reason,"edge":edge})
    return {"counts":counts,"examples":sorted(examples,key=lambda x:(x["reason"]=="qualified",-x["mid_pct"]))[:2]}


def save_local_observation(frame, now, path=DB):
    """Store compact, derived paper evidence; this is not a native ChatGPT reminder or forecast."""
    from math import isfinite
    if now.utcoffset() is None: raise ValueError("Expected an aware clock")
    from datetime import datetime, timezone
    now=now.astimezone(timezone.utc)
    at=int(now.timestamp()*1000); updated=frame.get("updated_ms") if isinstance(frame,dict) else None
    live=frame.get("protocol")=="dual-v1" and frame.get("summary_version")==1 and not frame.get("replay") and frame.get("mode")!="REPLAY" and frame.get("state")=="receiving" and type(updated) is int and 0<=at-updated<=2500
    if not live:return []
    number=lambda n:type(n) in (int,float) and isfinite(n)
    results=[]
    with closing(sqlite3.connect(path,timeout=5)) as c,c:
        c.execute("""CREATE TABLE IF NOT EXISTS market_analysis_archive(
            id TEXT PRIMARY KEY, task TEXT NOT NULL, asof TEXT NOT NULL, title TEXT NOT NULL,
            markets TEXT NOT NULL, text TEXT NOT NULL, partial INTEGER NOT NULL, failure INTEGER NOT NULL)""")
        for market in ("nifty","sensex"):
            leg=(frame.get("markets") or {}).get(market) or {}
            expiry=leg.get("expiry")
            if leg.get("state")!="receiving" or not isinstance(expiry,str) or not re.fullmatch(r"\d{2}[A-Z]{3}\d{4}",expiry):continue
            rows=[r for r in (leg.get("premium") or {}).get("rows",[]) if isinstance(r,dict) and r.get("expiry")==expiry and r.get("stale") is False
                  and r.get("side") in ("CE","PE") and type(r.get("exchange_ms")) is int and 0<=at-r["exchange_ms"]<=5000]
            if not rows:continue
            quoted=max(r["exchange_ms"] for r in rows)
            data={"source":"Angel One","study":"observed premiums, not predictions or fills","exchange_quote_ms":quoted,"expiry":expiry,"fresh_nearest":len(rows),"sides":{},"observed_move_audit":observed_move_audit(rows)}
            for side in ("CE","PE"):
                q=[r for r in rows if r["side"]==side and number(((r.get("windows") or {}).get("5") or {}).get("change"))]
                def w(r,h):return (r.get("windows") or {}).get(str(h)) or {}
                chosen=[r for r in q if r.get("qualified") is True and r.get("one_positive") is True and number(w(r,3).get("change")) and w(r,3)["change"]>0 and
                        all(number(r.get(k)) for k in ("bid","ask","strike")) and r["bid"]>0 and r["ask"]>=r["bid"] and number(w(r,5).get("percent"))]
                chosen.sort(key=lambda r:(-w(r,5)["percent"],r["strike"]))
                lead=None
                if chosen:
                    r=chosen[0]; f=w(r,5); a=r.get("movement") or {}
                    existing={k:r[k] for k in ("strike","bid","ask","exchange_ms")}
                    lead={**existing,"change":f["change"],"pct":f["percent"],"volume_change":f.get("volume_change") if number(f.get("volume_change")) else None,
                          "low":a.get("low_mid") if number(a.get("low_mid")) else None,"high":a.get("peak_mid") if number(a.get("peak_mid")) else None}
                data["sides"][side]={"matched_5m":len(q),"up":sum(w(r,5)["change"]>0 for r in q),
                    "down":sum(w(r,5)["change"]<0 for r in q),"lead":lead}
            ident=hashlib.sha256(json.dumps([market,expiry,quoted,data],sort_keys=True,allow_nan=False).encode()).hexdigest()[:32]
            c.execute("INSERT OR IGNORE INTO market_analysis_archive VALUES (?,?,?,?,?,?,0,0)",
              (ident,"local-paper-tape-"+market,now.isoformat(),"Jarvis paper observation · not a ChatGPT reminder",
               json.dumps([market]),json.dumps(data,allow_nan=False)))
            row=c.execute("SELECT asof,text FROM market_analysis_archive WHERE id=?",(ident,)).fetchone()
            results.append({"id":ident,"market":market,"saved_at":row[0],**json.loads(row[1])})
    return results


def daily_learning_rows(records, day, now_ms):
    """Evidence summary only. No automated inference, forecast changes or promotion."""
    from datetime import datetime, timedelta, timezone
    from math import isfinite
    ist=timezone(timedelta(hours=5,minutes=30))
    stamp=lambda x:type(x) is int and 0<x<=now_ms
    date=lambda x:datetime.fromtimestamp(x/1000,ist).date().isoformat()
    okerr=lambda x:type(x) in (float,int) and isfinite(x) and 0<=x<=1000000
    out=[]
    for m in ("nifty","sensex"):
        seen=set();today=[];later=[]
        for r in records:
            if not isinstance(r,dict) or r.get("market")!=m or r.get("forecast_version")!="momentum-shadow-v1":continue
            ident,issued,target=r.get("id"),r.get("forecast_issued_ms"),r.get("due_ms")
            if not isinstance(ident,str) or ident in seen or not(stamp(issued) and type(target) is int and 0<target-issued<=300000):continue
            if date(issued)>day:continue
            seen.add(ident)
            exit_time=r.get("exit_ms")
            errors=(r.get("forecast_error"),r.get("unchanged_error"),r.get("history_candidate_error"))
            valid=stamp(exit_time) and target<=exit_time<=target+15000 and r.get("state") in ("win","loss","flat")
            if date(issued)==day:today.append((r,valid,errors))
            if valid and r.get("history_candidate_version")=="wait-on-unconfirmed-surge-v1" and all(okerr(x) for x in errors):
                later.append((date(issued),errors))
        pairs=[e for r,v,e in today if v and all(okerr(x) for x in e[:2])]
        hist=[e for r,v,e in today if v and r.get("history_candidate_version")=="wait-on-unconfirmed-surge-v1" and all(okerr(x) for x in e)]
        mean=lambda rows,i:round(sum(x[i] for x in rows)/len(rows),4) if rows else None
        smaller=sum(e[1]<e[0] for e in pairs)
        sessions=len(set(x[0] for x in later))
        signal="insufficient_same_quote_evidence"
        if len(pairs)>=5 and smaller>=max(4,(len(pairs)+1)//2) and mean(pairs,1)<mean(pairs,0):
            signal="unchanged_often_outperformed_this_session"
        out.append({"market":m,"session":day,"paper_only":True,"locked":len(today),"matched":len(pairs),
          "pending":sum(r.get("state")=="pending" and now_ms<=r["due_ms"]+15000 for r,v,e in today),
          "unscored":len(today)-len(pairs)-sum(r.get("state")=="pending" and now_ms<=r["due_ms"]+15000 for r,v,e in today),
          "current_mae":mean(pairs,0),"unchanged_mae":mean(pairs,1),"challenger_pairs":len(hist),
          "challenger_mae":mean(hist,2),"challenger_current_mae":mean(hist,0),"challenger_baseline_mae":mean(hist,1),
          "forward_pairs":len(later),"forward_sessions":sessions,"threshold_met":len(later)>=30 and sessions>=10,
          "finding":signal,"next_test":"Keep the frozen WAIT challenger and unchanged baseline on the same later, timestamped quotes; do not auto-tune.",
          "promoted":False})
    return out


def paired_webhook_forecasts(path, records, market, day):
    from datetime import datetime, timezone, timedelta
    from math import isfinite
    ist=timezone(timedelta(hours=5,minutes=30))
    def stamp(raw):
        try:
            d=datetime.fromisoformat(raw)
            return int(d.timestamp()*1000) if d.utcoffset() is not None else None
        except (TypeError,ValueError,OverflowError):return None
    def num(x):return type(x) in (float,int) and isfinite(x) and 0<x<=1_000_000
    def key(r):return tuple(r.get(k) for k in ("token","expiry","strike","side"))
    outcomes={(*key(r),r.get("entry_ms")):r for r in records if r.get("market")==market and
        r.get("forecast_version")=="momentum-shadow-v1" and r.get("state") in ("win","loss","flat") and
        all(num(r.get(k)) for k in ("actual_mid","unchanged_mid","forecast_mid"))}
    receipts=[];matched=[];used=set()
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)) as c:
            rows=c.execute("SELECT job,state,evidence,focus,reserved FROM market_manager_reviews WHERE created>=? ORDER BY created LIMIT 1000",
                           ((datetime.fromisoformat(day).replace(tzinfo=ist)-timedelta(days=1)).astimezone(timezone.utc).isoformat(),)).fetchall()
    except sqlite3.OperationalError:rows=[]
    for job,state,body,answer,reserved in rows:
        try: packet=json.loads(body);focus=json.loads(answer or "{}")
        except ValueError:continue
        for group,event in (packet.get("premium_leader_events") or {}).items():
            if not group.startswith(market+":") or not event.get("snapshot_id"):continue
            exchange=event.get("exchange_ms")
            if type(exchange) is not int or datetime.fromtimestamp(exchange/1000,ist).date().isoformat()!=day:continue
            request=packet.get("request_attempted_at");reply=focus.get("received_at")
            info={"snapshot_id":event["snapshot_id"],"token":event.get("token"),"expiry":event.get("expiry"),"strike":event.get("strike"),
              "side":event.get("side"),"exchange_ms":exchange,"reserved":reserved,"request_at":request,"reply_at":reply,"job":job,"state":state}
            receipts.append(info)
            r=outcomes.get((*key(event),exchange))
            observed=focus.get("paper_observation") or {}; price=observed.get("predicted_midpoint")
            a,b=stamp(request),stamp(reply)
            if not r or r.get("id") in used or not (a is not None and b is not None and exchange<=a<=b<=exchange+60000
                and focus.get("stale") is False and observed.get("snapshot_id")==event["snapshot_id"] and num(price) and
                r.get("due_ms")==exchange+300000 and r["due_ms"]<=r.get("exit_ms",0)<=r["due_ms"]+15000):continue
            used.add(r["id"])
            matched.append(tuple(abs(r["actual_mid"]-x) for x in (r["forecast_mid"],price,r["unchanged_mid"])))
    result={"matched":len(matched),"receipts":receipts,"state":"Paired numeric forecasts; not a shared actionable-fill comparison." if matched else
            "No verified timely numeric ChatGPT forecast matched to the same exact contract and target quote."}
    for i,k in enumerate(("jarvis_mae","chatgpt_mae","unchanged_mae")):
        result[k]=round(sum(p[i] for p in matched)/len(matched),4) if matched else None
    return result


def daily_move_evidence(data, market, day, now_ms):
    from datetime import datetime, timezone, timedelta
    ist=timezone(timedelta(hours=5,minutes=30))
    def on_day(ms):
        return type(ms) is int and 0<ms<=now_ms and datetime.fromtimestamp(ms/1000,ist).date().isoformat()==day
    windows=[w for w in data.get("move_windows",[]) if on_day(w.get("interval")) and w.get("last_sample_ms",0)<=now_ms]
    summaries=[w["markets"][market] for w in windows]
    records=[r for r in data.get("records",[]) if r.get("market")==market and isinstance(r.get("timeline"),dict) and on_day(r["timeline"].get("lock_ms"))]
    obs=[r["timeline"] for r in records]
    categories=("spread","volume","momentum","other")
    exclusions={k:sum(s["exclusions"][k] for s in summaries) for k in categories}
    reason=max(categories,key=lambda k:exclusions[k]) if any(exclusions.values()) else None
    tests={"spread":"Replay a spread-adjusted move versus the current midpoint rule; keep the live rule unchanged.",
           "volume":"Replay requiring confirmed traded-volume change rather than treating missing volume as zero.",
           "momentum":"Replay a 3m confirmation veto for 5m surges; keep the current rule unchanged.",
           "other":"Replay the rejected quote with exact contract identity and timestamps."}
    matched=[r for r in records if r["timeline"].get("state")=="matched"]
    return {"definition":"Unique contract per observed five-minute bucket, not market-wide events. Material: rise >= INR 1 or >= 20%; eligible: narrow spread, volume up, 1m/3m positive. Timely capture: local alert in same bucket. Reversal: target midpoint below alert midpoint.",
      "windows":len(windows),"first_sample_ms":min((w["first_sample_ms"] for w in windows),default=None),
      "last_sample_ms":max((w["last_sample_ms"] for w in windows),default=None),
      **{k:sum(s[k] for s in summaries) if summaries else None for k in ("comparable","material","eligible","captured","missed","excluded")},
      "exclusions":exclusions if windows else None,"alerts_created":len(obs),
      "delivery_verified":sum(bool(x.get("delivery")) for x in obs),
      "observed_reversals":sum(x.get("midpoint_reversal") is True for x in obs) if matched else None,
      "reversal_coverage":len(matched),"missing_first_ask":sum(x["state"]=="missing_first_ask" for x in obs),
      "missing_exit":sum(x["state"]=="missing_exit" for x in obs),"timeline_pending":sum(x["state"]=="pending" for x in obs),
      "example":next(({k:r.get(k) for k in ("token","expiry","strike","side","detected_ms","detected_exchange_ms","forecast_issued_ms","entry_ms","timeline")} for r in matched),None),
      "recurring_exclusion":reason,"next_sandbox_test":tests[reason] if reason and exclusions[reason]>=2 else None}


def daily_learning(now,path=DB,preview=False,review_day=None):
    from datetime import date,timedelta,timezone
    ist=timezone(timedelta(hours=5,minutes=30))
    local=now.astimezone(ist);today=local.date()
    session=date.fromisoformat(review_day) if review_day else today
    day=session.isoformat()
    if session>today or (not preview and (session.weekday()>=5 or (session==today and local.hour<16))):
        return {"state":"Wait until the 16:00 IST session review."}
    ledger=path.with_name("angel_live_options.json.paper-ledger.json")
    try:
        with ledger.open("rb") as f: raw=f.read(5_000_001)
        if len(raw)>5_000_000:return {"state":"Ledger exceeds the bounded review limit."}
        d=json.loads(raw)
        if d.get("mode")!="LIVE" or d.get("version")!=1 or not isinstance(d.get("records"),list):return {"state":"No eligible live paper ledger."}
    except (OSError,AttributeError,ValueError):return {"state":"Live paper ledger unavailable."}
    rows=daily_learning_rows(d["records"],day,int(now.timestamp()*1000))
    try:
        with path.with_name("angel_live_options.json").open("rb") as f:
            feed=json.loads(f.read(8_000_000))
        from datetime import datetime
        gaps=[g for g in (feed.get("transport") or {}).get("feed_gaps",[]) if type(g.get("started_ms")) is int and
              datetime.fromtimestamp(g["started_ms"]/1000,ist).date().isoformat()==day]
    except (OSError,ValueError,TypeError,AttributeError):gaps=[]
    for row in rows:
        row["move_evidence"]=daily_move_evidence(d,row["market"],day,int(now.timestamp()*1000))
        row["webhook_comparison"]=paired_webhook_forecasts(path,d["records"],row["market"],day)
        row["feed_gaps"]=[{**{k:g.get(k) for k in ("started_ms","noticed_ms","reason","interrupted_again_ms")},
                          "recovered":(g.get("recovered") or {}).get(row["market"],{})} for g in gaps]
    if preview:return {"state":"preview; not a completed session or saved review","markets":rows}
    with closing(sqlite3.connect(path,timeout=5)) as c,c:
        c.execute("""CREATE TABLE IF NOT EXISTS market_analysis_archive(
            id TEXT PRIMARY KEY, task TEXT NOT NULL, asof TEXT NOT NULL, title TEXT NOT NULL,
            markets TEXT NOT NULL, text TEXT NOT NULL, partial INTEGER NOT NULL, failure INTEGER NOT NULL)""")
        for row in rows:
            m=row["market"];key="local-paper-tape-learning-"+m
            ident=hashlib.sha256((key+day).encode()).hexdigest()[:32]
            c.execute("INSERT OR IGNORE INTO market_analysis_archive VALUES(?,?,?,?,?,?,0,0)",(ident,key,now.isoformat(),
              "Jarvis daily paper learning review",json.dumps([m]),json.dumps(row,allow_nan=False)))
            rec=c.execute("SELECT asof,text FROM market_analysis_archive WHERE id=?",(ident,)).fetchone()
            row.clear();row.update({"id":ident,"saved_at":rec[0],**json.loads(rec[1])})
    brain_status="not required: no supported recurring evidence"
    lessons=[r for r in rows if r["finding"]=="unchanged_often_outperformed_this_session"]
    if lessons:
        try:
            from brain import Brain
            brain=Brain(path.with_name("memory.env"))
            for r in lessons:
                label="market-daily-paper-"+r["market"]+"-"+day
                body=json.dumps(r,sort_keys=True,allow_nan=False)
                if not any(x["key"]==label and x["content"]==body for x in brain.read("project_knowledge")):brain.remember("project_knowledge",label,body)
            brain_status="saved supported observations locally; no promotion"
        except Exception as e:brain_status="not saved: "+type(e).__name__
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)) as c:
        for row in rows:
            row["prior_sessions"]=[{k:p.get(k) for k in ("session","matched","current_mae","unchanged_mae","move_evidence")} for (body,) in c.execute(
                "SELECT text FROM market_analysis_archive WHERE task=? AND id<>? AND asof<? ORDER BY asof DESC LIMIT 5",
                ("local-paper-tape-learning-"+row["market"],row["id"],row["saved_at"])) for p in [json.loads(body)]]
    return {"state":"saved local daily paper review", "personal_brain":brain_status,"markets":rows}


def publish_daily_close(path=DB, destination=None):
    """Publish only allowlisted aggregate fields, independently of live quotes."""
    import os,tempfile
    destination=destination or path.parent.parent/"static/market-daily-close.json"
    fields=("session","saved_at","locked","matched","pending","unscored","current_mae","unchanged_mae",
            "challenger_mae","challenger_pairs","forward_sessions")
    numeric=("windows","material","eligible","captured","missed","excluded","observed_reversals","reversal_coverage",
             "missing_first_ask","missing_exit","delivery_verified")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)) as c:
        data={}
        for m in ("nifty","sensex"):
            raw=c.execute("SELECT text,asof FROM market_analysis_archive WHERE task=? ORDER BY json_extract(text,'$.session') DESC LIMIT 5",
                          ("local-paper-tape-learning-"+m,)).fetchall()
            rows=[]
            for body,saved_at in raw:
                r=json.loads(body);r["saved_at"]=saved_at
                q={f:r.get(f) for f in fields}
                score=r.get("webhook_comparison") or {};mv=r.get("move_evidence") or {}
                q["three_way"]={k:score.get(k) for k in ("matched","jarvis_mae","chatgpt_mae","unchanged_mae")}
                q["moves"]={k:mv.get(k) for k in numeric}
                rows.append(q)
            data[m]=rows
    fd,tmp=tempfile.mkstemp(prefix=".market-daily-close-",dir=destination.parent)
    try:
        with os.fdopen(fd,"w") as f:json.dump(data,f,ensure_ascii=False,allow_nan=False)
        os.chmod(tmp,0o644);os.replace(tmp,destination)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return data


def ensure_daily_close(now,path=DB,destination=None):
    """Recover a missed review for the current IST session, never replay yesterday as today."""
    from datetime import datetime,timedelta,timezone
    ist=timezone(timedelta(hours=5,minutes=30));local=now.astimezone(ist);today=local.date()
    latest=today if local.hour>=16 else today-timedelta(days=1)
    cutoff=today-timedelta(days=7)
    try:
        with path.with_name("angel_live_options.json.paper-ledger.json").open("rb") as f: raw=f.read(5_000_001)
        if len(raw)>5_000_000:return {"state":"Paper ledger exceeds review limit."}
        ledger=json.loads(raw)
        if ledger.get("mode")!="LIVE" or ledger.get("version")!=1:return {"state":"No eligible live paper ledger."}
        days=set()
        now_ms=int(now.timestamp()*1000)
        for r in ledger.get("records",[]):
            ts=r.get("forecast_issued_ms")
            if r.get("forecast_version")!="momentum-shadow-v1" or type(ts) is not int or not 0<ts<=now_ms:continue
            d=datetime.fromtimestamp(ts/1000,ist).date()
            if cutoff<=d<=latest and d.weekday()<5:days.add(d.isoformat())
    except (OSError,ValueError,TypeError,AttributeError):return {"state":"Live paper ledger unavailable."}
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)) as c:
            existing={day for (day,) in c.execute("""SELECT json_extract(text,'$.session') FROM market_analysis_archive
             WHERE task IN (?,?) GROUP BY json_extract(text,'$.session') HAVING count(DISTINCT task)=2""",
             ("local-paper-tape-learning-nifty","local-paper-tape-learning-sensex"))}
    except sqlite3.Error:existing=set()
    result={"state":"Daily report already saved."}
    recovered=[]
    for day in sorted(days-existing):
        proof=daily_learning(now,path,preview=True,review_day=day).get("markets") or []
        if not any(r.get("locked",0)>0 for r in proof):continue
        result=daily_learning(now,path,review_day=day)
        if result.get("markets"):recovered.append(day)
    if not (days or existing):return {"state":"No recent closed-session locked local evidence; no report fabricated."}
    data=publish_daily_close(path,destination)
    return {**result,"recovered":recovered,"dashboard":{m:[x["session"] for x in data[m]] for m in ("nifty","sensex")}}


if __name__=="__main__":
    import sys
    from datetime import datetime,timezone
    if sys.argv[1:] in (["--daily-learning"],["--ensure-daily-learning"],["--preview-daily-learning"]):
        now=datetime.now(timezone.utc)
        result=daily_learning(now,preview=True) if sys.argv[1:]==["--preview-daily-learning"] else ensure_daily_close(now)
        print(json.dumps(result,allow_nan=False))
        raise SystemExit(0)
    if sys.argv[1:]!=["--save-live-observation"]:raise SystemExit("Specify --save-live-observation.")
    from issue_found import OPENER,local_read
    with OPENER.open("http://127.0.0.1:8765/",timeout=4) as response:
        token=re.search(r'name="jarvis-token" content="([^"]+)"',response.read(100000).decode()).group(1)
    frame=local_read("/dashboard/angel-one/live-options/nifty",token)
    saved=save_local_observation(frame,datetime.now(timezone.utc))
    if saved:
        import os,tempfile
        published={}
        with closing(sqlite3.connect(DB.as_uri()+"?mode=ro",uri=True,timeout=3)) as c:
            for m in ("nifty","sensex"):
                published[m]=[{"id":i,"saved_at":t,**json.loads(body)} for i,t,body in c.execute(
                    "SELECT id,asof,text FROM market_analysis_archive WHERE task=? ORDER BY asof DESC LIMIT 12",("local-paper-tape-"+m,))]
        dest=DB.parent.parent/"static/market-observation-receipts.json"
        fd,tmp=tempfile.mkstemp(prefix=".market-observations-",dir=dest.parent)
        try:
            with os.fdopen(fd,"w") as f:json.dump(published,f,ensure_ascii=False,allow_nan=False)
            os.chmod(tmp,0o644);os.replace(tmp,dest)
        finally:
            Path(tmp).unlink(missing_ok=True)
    print(json.dumps(saved,ensure_ascii=False,allow_nan=False))
