"""Evidence-constrained OpenAI research planning and local BTC experimentation."""
from copy import deepcopy
import json
import math
from statistics import mean
import time

TASKS = {
    "one-minute-volatility": (1, "Compare one-minute forecast error above and below the prior candle range norm."),
    "five-minute-trend": (5, "Compare five-minute forecast error when forecasts agree or disagree with the prior trend."),
}
FRAMES = (1,3,5,10,15,30,60,240,1440)
FORMAT = {"type":"json_schema","name":"btc_research_plan","strict":True,"schema":{
    "type":"object","properties":{
        "task":{"type":"string","enum":list(TASKS)},
        "evidence_ids":{"type":"array","items":{"type":"string"}},
        "priority":{"type":"string","enum":["forecast reliability","baseline comparison","market-regime sensitivity"]}},
    "required":["task","evidence_ids","priority"],"additionalProperties":False}}


def initialize(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_ai_research(
        id INTEGER PRIMARY KEY, started REAL, model_run TEXT, cutoff INTEGER, state TEXT,
        evidence TEXT, plan TEXT, receipt TEXT, result TEXT, error TEXT)""")


def timeframes(conn, as_of):
    rows = conn.execute("""SELECT t,o,h,l,c,v FROM btc_minute_bars WHERE t>=? AND t<? ORDER BY t""",
                        (as_of-max(FRAMES)*60,as_of)).fetchall()
    indexed = {row[0]:row for row in rows}
    result = {}
    for minutes in FRAMES:
        end = as_of//(minutes*60)*(minutes*60)
        span = [indexed.get(t) for t in range(end-minutes*60,end,60)]
        if any(row is None for row in span):
            result[str(minutes)] = {"available":False,"closed_at":end}
            continue
        result[str(minutes)] = {"available":True,"closed_at":end,
            "open_to_close_percent":round(100*(span[-1][4]/span[0][1]-1),4),
            "volume":round(sum(row[5] for row in span),4)}
    return result


def research_rows(conn, run, horizon, start, end, issued_after=0, limit=360):
    """Non-overlapping forecasts with features identifiable at issue time."""
    if not isinstance(limit, int) or not 1 <= limit <= 1500:
        raise ValueError("Research retrieval limit is outside the bounded range")
    rows = conn.execute("""SELECT candle,probability,benchmark,actual FROM btc_learning_predictions
        WHERE run=? AND horizon=? AND candle>? AND candle+?<? AND actual IS NOT NULL
        AND issued_at>? AND issued_at>=candle+60 AND issued_at<candle+120 ORDER BY candle LIMIT ?""",
        (run,horizon,start,horizon*60,end,issued_after,limit)).fetchall()
    if not rows:
        return []
    candles = {t:(h,l,c) for t,h,l,c in conn.execute(
        "SELECT t,h,l,c FROM btc_minute_bars WHERE t BETWEEN ? AND ?", (rows[0][0]-900,rows[-1][0]))}
    result = []
    next_window = 0
    for candle,p,b,y in rows:
        if candle < next_window or any(t not in candles for t in range(candle-900,candle+1,60)):
            continue
        high,low,close = candles[candle]
        prior_range = mean(candles[t][0]-candles[t][1] for t in range(candle-900,candle,60))
        if horizon == 1:
            group = "wide range" if high-low>prior_range else "normal range"
        else:
            trend = close-candles[candle-900][2]
            group = "agrees with trend" if (p>=.5)==(trend>0) else "disagrees with trend"
        result.append({"candle":candle,"p":p,"b":b,"actual":y,"group":group})
        next_window = candle+horizon*60
    return result


def plan_research(conn, gateway, snapshot, historical, learning):
    if not learning or not learning.get("run"):
        return
    previous = conn.execute("""SELECT started,cutoff,state,error FROM btc_ai_research
        ORDER BY id DESC LIMIT 1""").fetchone()
    if conn.execute("""SELECT 1 FROM btc_ai_research WHERE
        json_extract(result,'$.follow_up.state')='collecting'""").fetchone():
        return
    attempts = conn.execute("SELECT count(*) FROM btc_ai_research").fetchone()[0]
    retry = attempts==1 and previous is not None and previous[2]=="failed" and previous[3]=="ValueError"
    if previous and not retry and (previous[2] in ("planning","queued") or previous[3]=="provider quota exhausted"
                     or time.time()-previous[0]<3600):
        return
    if previous and previous[3]=="local API budget exhausted":
        if time.gmtime(previous[0])[:3]==time.gmtime()[:3]:
            return
    end = snapshot["close_at"]
    start = previous[1] if previous and not retry else max(0,end-3*3600)
    run = learning["run"]
    attempted = {row[0] for row in conn.execute("""SELECT json_extract(plan,'$.task')
        FROM btc_ai_research WHERE model_run=? AND plan IS NOT NULL""",(run,))}
    eligible = {key:len(research_rows(conn,run,h,start,end))
                for key,(h,_) in TASKS.items() if key not in attempted}
    eligible = {key:count for key,count in eligible.items() if count>=12}
    if not eligible:
        return
    evidence = {"market":timeframes(conn,end),"historical":historical,
                "previous_forecast_failures":learning.get("recent_misses",[]),
                "previous_experiments":learning.get("autonomous_research",[]),
                "verified_strategy_experiments":learning.get("strategy_trials",[]),
                "prior_research":[json.loads(row[0]) for row in conn.execute("""SELECT result FROM btc_ai_research
                    WHERE state='verified' ORDER BY id DESC LIMIT 2""")],
                "eligible_experiments":{key:{"description":TASKS[key][1],"outcomes":count}
                                        for key,count in eligible.items()},
                "block":{"start_exclusive":start,"as_of":end}}
    ident = conn.execute("""INSERT INTO btc_ai_research(started,model_run,cutoff,state,evidence)
        VALUES (?,?,?,'planning',?)""",(time.time(),run,end,json.dumps(evidence))).lastrowid
    conn.commit()
    receipt = None
    schema = deepcopy(FORMAT)
    props = schema["schema"]["properties"]
    props["task"]["enum"] = list(eligible)
    props["evidence_ids"]["items"]["enum"] = [key for key,value in evidence.items() if value]
    try:
        response = gateway.model_request(
            instructions=("You are BTC Research Lead. Use supplied public market observations, verified research, and"
                          " prior misses to prioritize one eligible local retrospective diagnostic. Interpret market"
                          " conditions by selecting relevant existing evidence keys, not by adding facts. Choose only"
                          " an eligible experiment. Select one to six top-level evidence keys. No trading or new claims."),
            payload=json.dumps(evidence,separators=(",",":")),text_format=schema)
        if response.usage:
            u=response.usage
            cached=getattr(getattr(u,"input_tokens_details",None),"cached_tokens",0) or 0
            a,b,c=gateway.rates()
            receipt={"id":response.id,"model":response.model,"input":u.input_tokens,"output":u.output_tokens,
                     "usd":((u.input_tokens-cached)*a+u.output_tokens*b+cached*c)/1e6}
        plan=json.loads(response.output_text)
        refs=plan["evidence_ids"]
        if (response.status!="completed" or plan["task"] not in eligible or not 1<=len(refs)<=6
            or any(ref not in evidence or not evidence[ref] for ref in refs)
            or plan["priority"] not in FORMAT["schema"]["properties"]["priority"]["enum"]):
            raise ValueError("Evidence or experiment not available")
    except Exception as error:
        code=getattr(error,"code",None)
        failure=("provider quota exhausted" if code in ("insufficient_quota","billing_hard_limit_reached")
                 else "local API budget exhausted" if str(error)=="Estimated API budget exhausted"
                 else type(error).__name__)
        conn.execute("UPDATE btc_ai_research SET state='failed',error=?,receipt=? WHERE id=?",
                     (failure,json.dumps(receipt) if receipt else None,ident))
    else:
        conn.execute("UPDATE btc_ai_research SET state='queued',plan=?,receipt=? WHERE id=?",
                     (json.dumps(plan),json.dumps(receipt) if receipt else None,ident))
    conn.commit()
    return True


def verify_groups(conn, rows):
    groups={}
    for row in rows:
        groups.setdefault(row["group"],[]).append(row)
    output={}
    for name,samples in groups.items():
        accuracy=mean(int((r["p"]>=.5)==bool(r["actual"])) for r in samples)
        candidate=mean((r["p"]-r["actual"])**2 for r in samples)
        baseline=mean((r["b"]-r["actual"])**2 for r in samples)
        verified=conn.execute("""WITH data AS (SELECT json_extract(value,'$.p') AS p,
          json_extract(value,'$.b') AS b,json_extract(value,'$.actual') AS y FROM json_each(?))
          SELECT count(*), avg(((p>=.5)=y)),avg((p-y)*(p-y)),avg((b-y)*(b-y)) FROM data""",
                              (json.dumps(samples),)).fetchone()
        if verified[0]!=len(samples) or any(not math.isclose(a,b,abs_tol=1e-12) for a,b in
                                          zip((accuracy,candidate,baseline),verified[1:])):
            raise ValueError("Independent SQL score mismatch")
        output[name]={"n":len(samples),"accuracy":accuracy,"model_brier":candidate,"baseline_brier":baseline}
    return output


def execute_next(conn):
    item=conn.execute("""SELECT id,model_run,cutoff,evidence,plan FROM btc_ai_research
        WHERE state='queued' ORDER BY id LIMIT 1""").fetchone()
    if not item:
        return
    ident,run,end,evidence,plan=item
    task=json.loads(plan)["task"]
    horizon,description=TASKS[task]
    start=json.loads(evidence)["block"]["start_exclusive"]
    try:
        rows=research_rows(conn,run,horizon,start,end)
        if len(rows)<12:
            raise ValueError("Insufficient eligible outcomes")
        groups=verify_groups(conn,rows)
        result={"task":description,"horizon":horizon,"groups":groups,"sample":len(rows),
                "verification":"Independent SQL score calculation matched.",
                "lesson":"No basis for promotion from a retrospective subgroup diagnostic.",
                "uncertainty":"Groups may be sparse or regime-dependent. No causal or prospective conclusion.",
                "from":rows[0]["candle"],"through":rows[-1]["candle"]}
    except ValueError as error:
        conn.execute("UPDATE btc_ai_research SET state='failed',error=? WHERE id=?",(str(error),ident))
    else:
        conn.execute("UPDATE btc_ai_research SET state='verified',result=? WHERE id=?",(json.dumps(result),ident))


def history(conn):
    return [{"id":r[0],"started":r[1],"state":r[2],
             "evidence":json.loads(r[3]),"plan":json.loads(r[4]) if r[4] else None,
             "receipt":json.loads(r[5]) if r[5] else None,"result":json.loads(r[6]) if r[6] else None,
             "error":r[7]} for r in conn.execute("""SELECT id,started,state,evidence,plan,receipt,result,error
                     FROM btc_ai_research ORDER BY id DESC LIMIT 5""")]


def forward_followup(conn, now=None):
    """Turn a verified volatility diagnostic into a one-shot prospective test."""
    now = time.time() if now is None else now
    item = conn.execute("""SELECT id,model_run,result FROM btc_ai_research
        WHERE state='verified' AND json_extract(plan,'$.task')='one-minute-volatility'
        AND (json_extract(result,'$.follow_up.state') IS NULL
             OR json_extract(result,'$.follow_up.state')='collecting')
        ORDER BY id LIMIT 1""").fetchone()
    if not item:
        return
    ident, run, raw = item
    result = json.loads(raw)
    trial = result.get("follow_up")
    if trial is None:
        if not {"wide range","normal range"} <= result["groups"].keys():
            result["follow_up"] = {"state":"withheld","decision":"Both regimes require discovery evidence."}
        else:
            result["follow_up"] = {"state":"collecting","registered_at":now,"scored":0,"wide":0,
                "minimum":30,"minimum_wide":8,"maximum":60,
                "hypothesis":"Fall back to the baseline probability on wide-range candles."}
    else:
        observations = research_rows(conn,run,1,result["through"],int(now),trial["registered_at"])
        rows, wide = [], 0
        for row in observations[:trial["maximum"]]:
            is_wide = row["group"]=="wide range"
            wide += int(is_wide)
            rows.append({**row,"group":"all","incumbent":row["p"],"p":row["b"] if is_wide else row["p"]})
            if len(rows)>=trial["minimum"] and wide>=trial["minimum_wide"]:
                break
        if len(rows)==trial["scored"]:
            return
        trial.update(scored=len(rows),wide=wide)
        if len(rows)>=trial["minimum"] and wide>=trial["minimum_wide"]:
            candidate = verify_groups(conn, rows)["all"]
            incumbent = verify_groups(conn, [{**r,"p":r["incumbent"]} for r in rows])["all"]
            improved = candidate["model_brier"]<min(incumbent["model_brier"],candidate["baseline_brier"])
            trial.update(state="verified", candidate=candidate, incumbent=incumbent,
                         first_candle=rows[0]["candle"],last_candle=rows[-1]["candle"],
                         decision="Needs independent replication" if improved else "Rejected",
                         verification="SQL recomputation matched both forecasts on the same outcomes.")
        elif len(rows)==trial["maximum"]:
            trial.update(state="withheld",decision="Too few wide-range observations.")
    conn.execute("UPDATE btc_ai_research SET result=? WHERE id=?",(json.dumps(result),ident))

ABSTENTION = "prospective-abstention-v1"


def abstention_step(conn, run, now=None):
    now = time.time() if now is None else now
    saved = conn.execute("SELECT report FROM btc_feedback WHERE run=? AND version=?",
                         (run,ABSTENTION)).fetchone()
    trial = json.loads(saved[0]) if saved else {
        "state":"collecting","registered_at":now,"required":60,"threshold":.53,"scored":0}
    if trial["state"]!="collecting":
        return trial
    rows = research_rows(conn,run,1,0,int(now),trial["registered_at"])[:trial["required"]]
    if saved and len(rows)==trial["scored"]:
        return trial
    selected = [r for r in rows if abs(r["p"]-.5)+1e-12>=trial["threshold"]-.5]
    trial.update(scored=len(rows),retained=len(selected))
    if len(rows)==trial["required"]:
        all_scores = verify_groups(conn,[{**r,"group":"all"} for r in rows])["all"]
        adjusted = verify_groups(conn,[{**r,"group":"all","p":r["p"] if
            abs(r["p"]-.5)+1e-12>=trial["threshold"]-.5 else .5} for r in rows])["all"]
        selected_scores = verify_groups(conn,[{**r,"group":"selected"} for r in selected]).get("selected")
        decision = "Needs independent replication" if (len(selected)>=20 and
            adjusted["model_brier"]<min(all_scores["model_brier"],all_scores["baseline_brier"],.25)
            and selected_scores["accuracy"]>all_scores["accuracy"]) else "Rejected"
        trial.update(state="verified",decision=decision,accuracy=all_scores["accuracy"],
                     selected_accuracy=selected_scores["accuracy"] if selected_scores else None,
                     incumbent_brier=all_scores["model_brier"], baseline_brier=all_scores["baseline_brier"],
                     candidate_brier=adjusted["model_brier"], neutral_brier=.25)
    conn.execute("""INSERT INTO btc_feedback VALUES (?,?,?)
        ON CONFLICT(run,version) DO UPDATE SET report=excluded.report""",(run,ABSTENTION,json.dumps(trial)))
    return trial
