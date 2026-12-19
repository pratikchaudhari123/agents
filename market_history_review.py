"""Read-only comparison of dated paper forecasts with independently recorded market outcomes."""
import math
from pathlib import Path
import sqlite3
from contextlib import closing

ROOT=Path(__file__).resolve().parent
HORIZONS=(1,5,15,30,60)


def valid_num(x):
    return type(x) in (float,int) and math.isfinite(x)


def summarize_paired(rows, now):
    """Tuple: horizon, reference minute, forecast issue time, verify time, model, baseline, outcome, two closes."""
    from btc_learning import paired_forward_review
    groups={}
    ends={}
    for h,t,issue,verified,p,b,actual,start,close in sorted(rows,key=lambda row:(row[0],row[1])):
        if h not in HORIZONS or type(t) is not int or t%60 or type(actual) is not int or actual not in (0,1):
            continue
        if not all(valid_num(v) for v in (issue,verified,p,b,start,close)): continue
        at=t+60
        due=at+h*60
        if not (at<=issue<=min(at+60,due-0.001) and due<=verified<=now and t>=ends.get(h,0)
                and 0<=p<=1 and 0<=b<=1 and min(start,close)>0 and close!=start and actual==int(close>start)):
            continue
        groups.setdefault(h,[]).append((p,b,actual))
        ends[h]=t+h*60
    output=[]
    for h,sample in sorted(groups.items()):
        review=paired_forward_review(sample)
        model,baseline=review["model"],review["baseline"]
        output.append(dict(minutes=h,n=len(sample),model_brier=round(model["brier"],4),baseline_brier=round(baseline["brier"],4),
            model_accuracy=round(model["accuracy"],4),baseline_accuracy=round(baseline["accuracy"],4),
            floor=review["review_floor"],state=review["state"]))
    return output


def btc_history(now, path=ROOT/".jarvis/specialists.db"):
    """Use a single model run and exact later Delta closes, never merged runs or hindsight backfill."""
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)) as c:
            run=c.execute("""SELECT r.id FROM btc_learning_runs r WHERE EXISTS
                (SELECT 1 FROM btc_prediction_outcomes q WHERE q.run=r.id)
                ORDER BY r.at DESC LIMIT 1""").fetchone()
            if not run: return {"state":"no verified outcomes","paired":[]}
            rows=c.execute("""SELECT p.horizon,p.candle,p.issued_at,q.verified_at_utc,p.probability,p.benchmark,q.actual,a.c,b.c
                FROM btc_learning_predictions p JOIN btc_prediction_outcomes q USING(run,candle,horizon)
                JOIN btc_minute_bars a ON a.t=p.candle JOIN btc_minute_bars b ON b.t=p.candle+p.horizon*60
                WHERE p.run=? AND p.candle>=? AND length(q.market_evidence_sha256)=64
                AND NOT EXISTS (SELECT 1 FROM btc_minute_conflicts f WHERE f.t BETWEEN p.candle AND p.candle+p.horizon*60)
                ORDER BY p.horizon,p.candle LIMIT 20000""",(run[0],int(now)-14*86400)).fetchall()
        pairs=summarize_paired(rows,now)
    except (OSError,sqlite3.Error,ValueError):
        return {"state":"verified journal unavailable","paired":[]}
    return {"state":"matched paper outcomes" if pairs else "no eligible pairs","run":run[0][:16],"days":14,"paired":pairs}


def index_history(row):
    def safe(n): return round(n,4) if valid_num(n) and 0<=n<=1 else None
    counts={k:row.get(k) for k in ("scored","pending","missing","sessions","directional")}
    counts={k:v if type(v) is int and v>=0 else None for k,v in counts.items()}
    if not counts["scored"]:
        return {**counts,"state":"no verified scored option-monitor forecasts","baseline_brier":None,
                "momentum_brier":None,"reversal_brier":None,"direction_accuracy":None}
    return {**counts,"state":"index direction only, not option fills",
            "direction_accuracy":safe(row.get("momentum_accuracy")) if counts["directional"] else None,
            **{k:safe(row.get(k)) for k in ("baseline_brier","momentum_brier","reversal_brier")}}


def official_examples(market, now):
    """Fixed public exchange receipts fetched and checked 5 Dec 2026 UTC."""
    import datetime
    if now < datetime.datetime(2026,12,5,22,24,tzinfo=datetime.timezone.utc):
        return {}
    if market=="nifty":
        return {"archive_example":{"day":"2026-12-04","forecast":"pre-market WAIT; not scored",
                "actual_open":25677.65,"actual_close":25698.90,"prior_close":25648.50,
                "observed_close_change":50.40},
                "references":["https://nsearchives.nseindia.com/content/indices/ind_close_all_04122026.csv",
                "https://nsearchives.nseindia.com/content/indices/ind_close_all_03122026.csv"]}
    if market=="btc":
        return {"archive_example":{"day":"2026-12-03","forecast":"Archived DOWN report; original issue receipt not independently checked here",
                "observed_close":52837.50,"matched_reference":53448.0,"observed_difference":-610.50},
                "references":["https://api.india.delta.exchange/v2/history/candles?symbol=BTCUSD&resolution=5m&start=1796308200&end=1796310600"]}
    return {}



def legacy_crosschecks(market):
    """Independently sourced observations for old prose reports, not scored forecasts."""
    if market=="nifty":
        return {"legacy_crosschecks":[
          {"date":"2026-11-18","reminder":"Pre-market WAIT; partial report",
           "previous_close":25387.40,"daily_close":25227.95,"points_change":-159.45,"scored":False},
          {"date":"2026-12-01","reminder":"Neutral until confirmation; bearish threshold 26100, bullish threshold 26200",
           "daily_low":25864.35,"daily_high":26077.15,"daily_close":25893.25,
           "interpretation":"Only lower level crossed in daily range; no timed option premium or evidence of sustained trigger.",
           "scored":False},
          {"date":"2026-12-04","reminder":"Pre-market WAIT; intraday trigger outcome unverified", "expiry":"2026-12-08",
           "contracts":[{"strike":25800,"side":"CE","open":125.85,"high":177.30,"close":121.35,"open_close_change":-4.50},
                        {"strike":25600,"side":"PE","open":119.95,"high":232.95,"close":73.40,"open_close_change":-46.55}],
           "interpretation":"Daily data does not show the premium when the reminder trigger occurred.","scored":False}],
          "legacy_sources":[
           "https://nsearchives.nseindia.com/content/indices/ind_close_all_17112026.csv",
           "https://nsearchives.nseindia.com/content/indices/ind_close_all_18112026.csv",
           "https://nsearchives.nseindia.com/content/indices/ind_close_all_01122026.csv",
           "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_20261204_F_0000.csv.zip"]}
    if market=="sensex":
        return {"legacy_crosschecks":[{"date":"2026-12-04","reminder":"WAIT pre-market; later narrative reports index threshold crossings",
           "expiry":"2026-12-10","requested_contracts":["84000 CE","83300 PE"],
           "interpretation":"No independently matched BSE premium at either trigger timestamp.","scored":False}]}
    if market=="btc":
        return {"legacy_crosschecks":[{"date":"2026-12-03","reminder":"Archived after-the-fact DOWN report, not an original issue receipt",
          "symbol":"BTCUSD perpetual, Delta India","archived_reference":53448.0,
          "five_minute_bucket_close":[{"bucket_start_ist":"20:35","close":52837.5},{"bucket_start_ist":"20:40","close":52960.5}],
          "interpretation":"Keep candle start and end separate; original forecast timestamp and reference are unproven.","scored":False}]}
    return {}

def improvement_plan(history, market):
    if market in ("nifty","sensex"):
        if not history.get("scored"):
            return ["Record forecasts before the target time. Compare only against verified later quotes from the same index, or the same expiry/strike/side for premiums.",
                    "Collect enough market-session quote pairs with bid/ask and volume to test CE/PE after costs. Mark missing outcomes and WAIT separately."]
        return ["Separate previous-close gaps, index direction, premium touches and after-cost option outcomes.",
                "Compare probabilities with the 50/50 baseline and replay issues on a later session before changing the rule."]
    pairs=history.get("paired") or []
    weak=[r["minutes"] for r in pairs if r["n"]<r["floor"]]
    direction_losses=[r["minutes"] for r in pairs if r["model_accuracy"]<r["baseline_accuracy"]]
    plans=[]
    if weak: plans.append("Collect more independent outcomes on these thin horizons before claiming improvement: "+", ".join(map(str,weak))+" min.")
    if direction_losses: plans.append("Review direction errors versus the frozen baseline on these horizons: "+", ".join(map(str,direction_losses))+" min. Keep probability error separate.")
    plans.append("Retest on later untrained data and compare after costs before promoting any paper strategy.")
    return plans
