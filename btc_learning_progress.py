"""Read-only aggregates for the existing BTC Research dashboard."""
import json
from math import isfinite
from pathlib import Path
import re

ID = re.compile(r"[a-f0-9]{16,24}")
MODEL = re.compile(r"model-([a-f0-9]{16,24})\.json")
REPORT = re.compile(r"check-\d{4}-\d{2}-\d{2}-\d+-[a-f0-9]{16,24}-paired-v2\.json")
HORIZONS = (1,5,15,30,60)

def integer(value):
    return value if type(value) is int and value >= 0 else None

def numeric(value):
    return value if type(value) in (int,float) and isfinite(value) else None

def safe_read(path):
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        with path.open("rb") as f:
            raw = f.read(512001)
        if len(raw)>512000:
            return {}
        value=json.loads(raw)
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError,RecursionError):
        return {}

def latest_sandbox(folder, now):
    try:
        files=sorted((p for p in folder.iterdir() if not p.is_symlink() and
          (MODEL.fullmatch(p.name) or REPORT.fullmatch(p.name))),key=lambda p:p.stat().st_mtime,reverse=True)
    except OSError:
        return {"state":"not_available"}
    models=[]
    for p in [p for p in files if MODEL.fullmatch(p.name)][:12]:
        a=safe_read(p)
        at=numeric(a.get("locked_at"))
        if a.get("id")==MODEL.fullmatch(p.name)[1] and a.get("analysis_only") is True and a.get("production") is False and at is not None and 0<at<=now and integer(a.get("training_n")):
            models.append({"id":a["id"],"trained_at":at,"examples":a["training_n"],"fit":fit_receipt(a.get("model"))})
    if not models:
        return {"state":"not_available"}
    candidate=max(models,key=lambda a:a["trained_at"])
    readout={"state":"not_available"}
    gate={}
    for p in [p for p in files if REPORT.fullmatch(p.name)][:12]:
        a=safe_read(p)
        if a.get("analysis_only") is not True or a.get("production") is not False:
            continue
        if a.get("id")==candidate["id"] and a.get("state")=="waiting for new verified outcomes" and not gate:
            gate={"fresh_outcomes":integer(a.get("new_outcomes_on_current")),
                  "required_outcomes":integer(a.get("need_new_outcomes")),
                  "checked_at":a.get("checked_at") if isinstance(a.get("checked_at"),str) and re.fullmatch(r"[0-9:T+\-]{19,35}",a["checked_at"]) else None}
        v=a.get("active_version_forward") or {}
        if isinstance(v,dict) and v.get("id")==candidate["id"]:
            p0=v.get("vs_prior") or {}
            if isinstance(p0,dict):
                readout={"state":"frozen_replay","pairs":integer(v.get("matched_after_freeze")),
                  "days":integer(v.get("complete_ist_days")),"candidate_brier":numeric(p0.get("model_brier")),
                  "baseline_brier":numeric(p0.get("baseline_brier"))}
                if gate:break
    return {"state":"trained","candidate":candidate,"comparison":readout,"retrain_gate":gate}

FEATURES = ("1m return","5m return","15m return","last candle range","relative volume",
            "distance from 15-bar high","distance from 15-bar low","average 16-bar range")

def fit_receipt(model):
    if not isinstance(model,dict):return {}
    kind=model.get("kind")
    labels={"logistic":"Logistic regression","lightgbm":"LightGBM","xgboost":"XGBoost"}
    if not isinstance(kind,str) or kind not in labels:return {}
    return {"algorithm":labels[kind],"iterations":integer(model.get("fit_iterations")),
      "configured_limit":250 if kind=="logistic" else 60}

def bar_map(conn,start,end,now):
    present=set(); valid={}
    for t,o,h,l,c,v in conn.execute("SELECT t,o,h,l,c,v FROM btc_minute_bars WHERE t BETWEEN ? AND ? ORDER BY t",(start,end)):
        if type(t) is not int or t+60>now:continue
        present.add(t)
        if all(numeric(i) is not None for i in (o,h,l,c,v)) and t%60==0 and 0<l<=min(o,c)<=max(o,c)<=h and v>=0:
            valid[t]=(t,o,h,l,c,v)
    return present,valid

def conflict_set(conn,start,end):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_minute_conflicts'").fetchone():return set()
    return {r[0] for r in conn.execute("SELECT t FROM btc_minute_conflicts WHERE t BETWEEN ? AND ?",(start,end))}

def outcome_reason(anchor,horizon,now,present,valid,conflicts):
    target=anchor+60*horizon
    if target+60>now:return "target_not_closed"
    needed=range(anchor-900,target+1,60)
    if any(t in conflicts for t in needed):return "conflicting_candle"
    if target not in present:return "target_candle_not_stored"
    if any(t not in present for t in needed):return "missing_candle_inside_window"
    if any(t not in valid for t in needed):return "invalid_candle_inside_window"
    return "complete_now_awaiting_score"

def learner_diagnostics(conn,run,now,latest):
    s={"worker_poll_seconds":25,"fresh_close_limit_seconds":60,"latest_forecast_close":None,
       "latest_issue_at":None,"recent_20_closed_candles_without_forecasts":None,"reasons":{},"features":list(FEATURES)}
    if not run:return s
    s["latest_forecast_close"],s["latest_issue_at"]=conn.execute(
      "SELECT max(candle)+60,max(issued_at) FROM btc_learning_predictions WHERE run=?",(run,)).fetchone()
    if latest:
        s["recent_20_closed_candles_without_forecasts"]=conn.execute(
         "SELECT count(*) FROM (SELECT t FROM btc_minute_bars WHERE t<=? ORDER BY t DESC LIMIT 20) a "
         "WHERE NOT EXISTS(SELECT 1 FROM btc_learning_predictions p WHERE run=? AND p.candle=a.t)",(latest-60,run)).fetchone()[0]
    rows=conn.execute("SELECT horizon,candle FROM btc_learning_predictions WHERE run=? AND actual IS NULL "
      "AND candle+60*(horizon+1)<=? ORDER BY candle DESC LIMIT 250",(run,now)).fetchall()
    if rows:
        end=max(t+60*h for h,t in rows);start=max(min(t for _,t in rows)-900,end-7*86400)
        present,valid=bar_map(conn,start,end,now)
        conflicts=conflict_set(conn,start,end)
        for h,t in rows:
            reason=outcome_reason(t,h,now,present,valid,conflicts) if t-900>=start else "outside_recent_review_window"
            a=s["reasons"].setdefault(str(h),{});a[reason]=a.get(reason,0)+1
    row=conn.execute("SELECT models FROM btc_learning_runs WHERE id=?",(run,)).fetchone()
    try: models=json.loads(row[0] or "{}") if row else {}
    except (ValueError,TypeError):models={}
    s["run_models"]={str(h):fit_receipt(models[str(h)].get("model")) for h in HORIZONS
      if isinstance(models,dict) and isinstance(models.get(str(h)),dict)}
    return s

def frozen_pair(conn,folder,candidate,now):
    from btc_learning import samples,predict
    from datetime import datetime
    from zoneinfo import ZoneInfo
    n=safe_read(folder/f"model-{candidate['id']}.json")
    parent=n.get("parent")
    p=safe_read(folder/f"model-{parent}.json") if isinstance(parent,str) and ID.fullmatch(parent) else {}
    res={"state":"not_available","required_outcomes":72,"earliest_refit_at":candidate["trained_at"]+20*3600,
         "minimum_review_pairs":200,"minimum_review_days":10}
    if (not parent or p.get("id")!=parent or p.get("analysis_only") is not True or p.get("production") is not False or
        not fit_receipt(n.get("model")) or not fit_receipt(p.get("model")) or
        (numeric(p.get("locked_at")) or now)>candidate["trained_at"] or
        not all(numeric(m.get("prior")) is not None and 0<=m["prior"]<=1 for m in (n,p))):
        return res
    freeze=candidate["trained_at"];start=int(max(freeze,now-7*86400));lo=start-960
    _,valid=bar_map(conn,lo,int(now),now);bad=conflict_set(conn,lo,int(now))
    rows=[valid[t] for t in sorted(valid) if t not in bad]
    test=[];last=start
    for x in samples(rows,15):
        a,b=x[0]+60,x[1]+60
        if a<=freeze or a<last or b>now:continue
        test.append(x);last=b
    res.update(state="paired_replay",previous_id=parent,latest_id=candidate["id"],n=len(test),
       coverage_capped=start>freeze,checked_at=now)
    if not test:return res
    yy=[x[3] for x in test];xx=[x[2] for x in test]
    def stats(values):
        v=list(map(float,values))
        if len(v)!=len(yy) or any(numeric(x) is None or not 0<=x<=1 for x in v):raise ValueError
        hits=sum((x>=.5)==bool(y) for x,y in zip(v,yy))
        return {"correct":hits,"wrong":len(yy)-hits,"accuracy":hits/len(yy),"brier":sum((x-y)**2 for x,y in zip(v,yy))/len(yy)}
    try:
        res.update(latest=stats(predict(n["model"],xx)),previous=stats(predict(p["model"],xx)),baseline=stats([n["prior"]]*len(yy)))
        ist=ZoneInfo("Asia/Kolkata"); today=datetime.fromtimestamp(now,ist).date(); first=datetime.fromtimestamp(freeze,ist).date()
        res["complete_days"]=len({datetime.fromtimestamp(x[0]+60,ist).date() for x in test
                                  if first<datetime.fromtimestamp(x[0]+60,ist).date()<today})
    except (ImportError,ValueError,KeyError,TypeError,RuntimeError,OSError):
        res["state"]="model_evaluation_unavailable"
    return res

def learning_progress(conn, now, sandbox_dir=None):
    result={"checked_at":now,"training":{"state":"not_available"},"worker":"not_verified","source":"Delta BTCUSD perpetual","collection":{},"outcomes":[]}
    candle=conn.execute("SELECT min(t),max(t),count(*) FROM btc_minute_bars WHERE t+60<=?",(int(now),)).fetchone()
    if candle[1] is not None:
        result["collection"]={"first_bar":candle[0],"closed_at":candle[1]+60,"stored_closed_bars":candle[2]}
    health=conn.execute("SELECT updated_at_utc,children_json FROM btc_worker_supervisor_health WHERE id=1").fetchone() if conn.execute("SELECT 1 FROM sqlite_master WHERE name='btc_worker_supervisor_health'").fetchone() else None
    if health and numeric(health[0]) is not None and 0<=now-health[0]<=180:
        try:
            a=json.loads(health[1]); status=a.get("paper_learning")
            if status in ("running","stopped"):result["worker"]=status
        except (ValueError,AttributeError,TypeError):
            pass
    r=conn.execute("SELECT id,at,state,report FROM btc_learning_runs ORDER BY at DESC LIMIT 1").fetchone()
    if r and ID.fullmatch(str(r[0])):
        try: report=json.loads(r[3] or "{}")
        except (ValueError,TypeError):report={}
        if not isinstance(report,dict):report={}
        result["training"]={"state":r[2] if r[2] in ("training","shadow testing","blocked","interrupted") else "not_verified","run":r[0],
          "started_at":numeric(r[1]),"input_bars":integer(report.get("bars"))}
        for horizon,n,scored,pending in conn.execute("""SELECT horizon,count(*),sum(actual IS NOT NULL),
             sum(actual IS NULL AND candle+60*(horizon+1)>?) FROM btc_learning_predictions WHERE run=? GROUP BY horizon""",(now,r[0])):
            if horizon in HORIZONS:
                result["outcomes"].append({"horizon":horizon,"issued":n,"scored":scored,"pending":pending,"unscored":n-scored-pending})
    if sandbox_dir is None:
        sandbox_dir=Path.home()/"krishna-jarvis-sandbox"/"btc-analysis-only-20261207"/"continual"
    result["sandbox"]=latest_sandbox(sandbox_dir,now)
    result["diagnostics"]=learner_diagnostics(conn,result["training"].get("run"),now,result["collection"].get("closed_at"))
    if result["sandbox"].get("candidate"):
        result["sandbox"]["paired_models"]=frozen_pair(conn,sandbox_dir,result["sandbox"]["candidate"],now)
        from btc_sandbox_shadow import review as sandbox_shadow_review
        live_forward=sandbox_shadow_review(conn,result["sandbox"]["candidate"]["id"],now=now)
        result["sandbox"]["live_forward"]=live_forward
        trained_at=result["sandbox"]["candidate"]["trained_at"]
        earliest_refit=trained_at+20*3600
        new_outcomes=live_forward.get("paired",0)
        result["sandbox"]["retrain_gate"]={
          "fresh_outcomes":new_outcomes,"required_outcomes":72,
          "earliest_refit_at":earliest_refit,"time_gate_open":now>=earliest_refit,
          "ready":new_outcomes>=72 and now>=earliest_refit,
          "state":"ready for review" if new_outcomes>=72 and now>=earliest_refit else "collecting live evidence",
          "evidence":"forward-only, non-overlapping Sandbox forecasts"}
    return result
