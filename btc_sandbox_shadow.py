"""Forward-only, analysis-only shadow scoring for the separate BTC Sandbox model."""
import hashlib
import json
import math
from pathlib import Path
import re

HORIZON = 15
ID = re.compile(r"[a-f0-9]{16,24}")
DEFAULT_DIR = Path.home() / "krishna-jarvis-sandbox/btc-analysis-only-20261207/continual"


def initialize(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_sandbox_shadow_predictions(
        candidate_id TEXT NOT NULL,
        parent_id TEXT,
        candle INTEGER NOT NULL,
        horizon INTEGER NOT NULL CHECK(horizon=15),
        issued_at_utc REAL NOT NULL,
        probability REAL NOT NULL CHECK(probability>=0 AND probability<=1),
        parent_probability REAL CHECK(parent_probability IS NULL OR
          (parent_probability>=0 AND parent_probability<=1)),
        baseline_probability REAL NOT NULL CHECK(baseline_probability>=0 AND baseline_probability<=1),
        features_json TEXT NOT NULL,
        input_evidence_sha256 TEXT NOT NULL,
        actual INTEGER CHECK(actual IS NULL OR actual IN (0,1)),
        verified_at_utc REAL,
        outcome_evidence_sha256 TEXT,
        PRIMARY KEY(candidate_id,candle)
    )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS btc_sandbox_shadow_outcomes
        ON btc_sandbox_shadow_predictions(candidate_id,actual,candle)""")


def _model_document(folder, ident, now):
    from btc_learning_progress import safe_read
    if not isinstance(ident, str) or not ID.fullmatch(ident):
        return None
    path = folder / f"model-{ident}.json"
    doc = safe_read(path)
    if (doc.get("id") != ident or doc.get("analysis_only") is not True or
            doc.get("production") is not False or type(doc.get("locked_at")) not in (int,float) or
            not 0 < doc["locked_at"] <= now or type(doc.get("last_training_target")) is not int or
            not 0 <= doc["last_training_target"] < doc["locked_at"] or
            type(doc.get("prior")) not in (int,float) or not math.isfinite(doc["prior"]) or
            not 0 <= doc["prior"] <= 1 or type(doc.get("training_n")) is not int or
            doc["training_n"] < 1):
        return None
    model = doc.get("model")
    if not isinstance(model, dict):
        return None
    kind = model.get("kind")
    if kind == "logistic":
        if not all(isinstance(model.get(key),list) and len(model[key]) == 8
                   for key in ("coef","center","scale")):
            return None
        if (type(model.get("intercept")) not in (int,float) or
                not math.isfinite(model["intercept"]) or
                any(type(v) not in (int,float) or not math.isfinite(v)
                    for key in ("coef","center","scale") for v in model[key]) or
                any(v <= 0 for v in model["scale"])):
            return None
    elif kind in ("lightgbm","xgboost"):
        if not isinstance(model.get("model"),str) or not model["model"]:
            return None
    else:
        return None
    return doc


def _closed_rows(live, now):
    rows=[]
    for raw in live:
        try:
            t=int(raw[0]); values=tuple(float(value) for value in raw[1:])
        except (TypeError,ValueError,OverflowError):
            continue
        if (t % 60 or t+60 > now or len(values)!=5 or
                not all(math.isfinite(value) for value in values)):
            continue
        o,h,l,c,v=values
        if not 0 < l <= min(o,c) <= max(o,c) <= h or v < 0:
            continue
        rows.append((t,o,h,l,c,v))
    rows.sort(key=lambda row:row[0])
    return rows


def _score_pending(conn, candidate_id, mapping, now):
    pending=conn.execute("""SELECT candle FROM btc_sandbox_shadow_predictions
        WHERE candidate_id=? AND actual IS NULL AND candle+?<=? ORDER BY candle LIMIT 1000""",
        (candidate_id,60*(HORIZON+1),int(now))).fetchall()
    scored=0
    for (candle,) in pending:
        stamps=range(candle-15*60,candle+HORIZON*60+1,60)
        window=[mapping.get(t) for t in stamps]
        if any(row is None for row in window):
            continue
        evidence=json.dumps(window,separators=(",",":"),allow_nan=False)
        digest=hashlib.sha256(evidence.encode()).hexdigest()
        actual=int(window[-1][4] > window[15][4])
        cur=conn.execute("""UPDATE btc_sandbox_shadow_predictions
            SET actual=?,verified_at_utc=?,outcome_evidence_sha256=?
            WHERE candidate_id=? AND candle=? AND actual IS NULL""",
            (actual,now,digest,candidate_id,candle))
        scored+=cur.rowcount
    return scored


def observe(conn, live, now=None, folder=None):
    """Score matured Sandbox forecasts, then issue one fresh 15m shadow forecast."""
    import time
    from btc_learning import features, predict
    from btc_learning_progress import latest_sandbox

    now=time.time() if now is None else float(now)
    folder=Path(folder) if folder is not None else DEFAULT_DIR
    initialize(conn)
    summary=latest_sandbox(folder,now)
    candidate=summary.get("candidate") or {}
    candidate_id=candidate.get("id")
    doc=_model_document(folder,candidate_id,now)
    if doc is None:
        return {"state":"candidate_model_unavailable","issued":0,"scored":0}

    parent_id=doc.get("parent")
    parent=_model_document(folder,parent_id,now) if parent_id else None
    closed=_closed_rows(live,now)
    mapping={row[0]:row for row in closed}
    scored=_score_pending(conn,candidate_id,mapping,now)
    if not closed:
        return {"state":"waiting_for_closed_candle","issued":0,"scored":scored}
    anchor=closed[-1][0]
    if not 0 <= now-(anchor+60) < 60:
        return {"state":"latest_close_outside_issue_window","issued":0,"scored":scored}
    if anchor <= doc["last_training_target"] or anchor+60 <= doc["locked_at"]:
        return {"state":"waiting_for_post_fit_candle","issued":0,"scored":scored}
    if conn.execute("SELECT 1 FROM btc_sandbox_shadow_predictions WHERE candidate_id=? AND candle=?",
                    (candidate_id,anchor)).fetchone():
        return {"state":"already_recorded_for_latest_close","issued":0,"scored":scored}
    window=[mapping.get(anchor-60*i) for i in range(15,-1,-1)]
    if any(row is None for row in window):
        return {"state":"missing_or_conflicted_input_candles","issued":0,"scored":scored}
    x=features(window)
    if x is None or len(x)!=8 or any(not math.isfinite(float(value)) for value in x):
        return {"state":"invalid_model_features","issued":0,"scored":scored}
    try:
        probability=float(predict(doc["model"],[x])[0])
        previous=(float(predict(parent["model"],[x])[0]) if parent else None)
    except (KeyError,ValueError,TypeError,IndexError,ImportError,RuntimeError,OSError):
        return {"state":"model_inference_failed","issued":0,"scored":scored}
    if (not math.isfinite(probability) or not 0<=probability<=1 or
            (previous is not None and (not math.isfinite(previous) or not 0<=previous<=1))):
        return {"state":"invalid_model_probability","issued":0,"scored":scored}
    input_json=json.dumps(window,separators=(",",":"),allow_nan=False)
    input_digest=hashlib.sha256(input_json.encode()).hexdigest()
    features_json=json.dumps(x,separators=(",",":"),allow_nan=False)
    conn.execute("""INSERT OR IGNORE INTO btc_sandbox_shadow_predictions
        (candidate_id,parent_id,candle,horizon,issued_at_utc,probability,parent_probability,
         baseline_probability,features_json,input_evidence_sha256)
        VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (candidate_id,parent_id,anchor,HORIZON,now,probability,previous,float(doc["prior"]),
         features_json,input_digest))
    return {"state":"issued","issued":1,"scored":scored,"candidate_id":candidate_id,
            "candle":anchor,"probability":probability}


def review(conn, candidate_id, *, now=None):
    """Summarize non-overlapping live shadow outcomes; never promotes a model."""
    import time
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now=time.time() if now is None else float(now)
    exists=conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        ("btc_sandbox_shadow_predictions",)).fetchone()
    if not exists:
        return {"state":"awaiting_first_shadow_forecast","issued":0,"scored":0,
                "paired":0,"pending":0,"required_pairs":200,"required_days":10}
    rows=conn.execute("""SELECT candle,probability,parent_probability,baseline_probability,actual
        FROM btc_sandbox_shadow_predictions WHERE candidate_id=? ORDER BY candle""",
        (candidate_id,)).fetchall()
    issued=len(rows); scored=[row for row in rows if row[4] in (0,1)]
    paired=[]; next_available=0
    for row in scored:
        candle,p,parent,baseline,actual=row
        if parent is None or candle<next_available:
            continue
        paired.append((candle,float(p),float(parent),float(baseline),int(actual)))
        next_available=candle+HORIZON*60
    def metrics(index):
        values=[row[index] for row in paired]
        if not values:return None
        actual=[row[4] for row in paired]
        return {"accuracy":sum((p>=.5)==bool(y) for p,y in zip(values,actual))/len(actual),
                "brier":sum((p-y)**2 for p,y in zip(values,actual))/len(actual)}
    ist=ZoneInfo("Asia/Kolkata")
    daily={}
    for row in paired:
        day=datetime.fromtimestamp(row[0]+60,ist).date()
        daily[day]=daily.get(day,0)+1
    today=datetime.fromtimestamp(now,ist).date()
    complete_days=sum(day<today and count>=90 for day,count in daily.items())
    return {"state":"ready_for_review" if len(paired)>=200 and complete_days>=10 else
            "collecting_live_shadow_evidence" if issued else "awaiting_first_shadow_forecast",
            "candidate_id":candidate_id,"horizon":HORIZON,"issued":issued,"scored":len(scored),
            "pending":issued-len(scored),"paired":len(paired),"complete_days":complete_days,
            "required_pairs":200,"required_days":10,"candidate":metrics(1),
            "previous":metrics(2),"baseline":metrics(3),
            "latest_issue_at":conn.execute("""SELECT MAX(issued_at_utc) FROM btc_sandbox_shadow_predictions
                 WHERE candidate_id=?""",(candidate_id,)).fetchone()[0],
            "last_verified_at":conn.execute("""SELECT MAX(verified_at_utc) FROM btc_sandbox_shadow_predictions
                 WHERE candidate_id=? AND actual IS NOT NULL""",(candidate_id,)).fetchone()[0],
            "automatic_promotion":False}
