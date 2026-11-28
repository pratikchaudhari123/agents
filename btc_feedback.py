"""Predeclared probability-shrinkage experiment for the existing BTC learner."""
import json
from statistics import mean

VERSION = "shrink-to-frozen-baseline-v1"
DISCOVERY = 16
TEST = 8


def review(conn, run):
    conn.execute("""CREATE TABLE IF NOT EXISTS btc_feedback (
        run TEXT, version TEXT, report TEXT NOT NULL, PRIMARY KEY(run,version))""")
    saved = conn.execute("SELECT report FROM btc_feedback WHERE run=? AND version=?",
                         (run,VERSION)).fetchone()
    if saved:
        return json.loads(saved[0])
    rows = conn.execute("""SELECT candle,probability,benchmark,actual FROM btc_learning_predictions
        WHERE run=? AND horizon=1 AND actual IS NOT NULL ORDER BY candle LIMIT ?""",
                        (run,DISCOVERY+TEST)).fetchall()
    if len(rows)<DISCOVERY+TEST:
        return {"state":"waiting","available":len(rows),"required":DISCOVERY+TEST}
    early, holdout = rows[:DISCOVERY],rows[DISCOVERY:]
    misses = [row for row in early if (row[1]>=.5)!=bool(row[3])]
    def loss(block, weight):
        return mean((weight*p+(1-weight)*b-y)**2 for _,p,b,y in block)
    weight = min((0,.25,.5,.75,1),key=lambda w:loss(early,w))
    incumbent, candidate = loss(holdout,1),loss(holdout,weight)
    result = {"state":"retrospective experiment scored","version":VERSION,
              "verified_facts":{"discovery":len(early),"test":len(holdout),"discovery_misses":len(misses),
                                "first_test_candle":holdout[0][0],"last_test_candle":holdout[-1][0]},
              "hypothesis":"Shrink directional probabilities toward the frozen baseline to reduce overconfidence.",
              "statistics":{"model_weight":weight,"incumbent_brier":incumbent,
                            "candidate_brier":candidate,"baseline_brier":loss(holdout,0)},
              "uncertainty":"One short retrospective block. A prospective, frozen comparison is still required.",
              "decision":"retain incumbent"}
    conn.execute("INSERT OR IGNORE INTO btc_feedback VALUES (?,?,?)",(run,VERSION,json.dumps(result)))
    return result


def verify_holdout(conn, run):
    """Compare a fixed half-shrink correction on observations after discovery."""
    prior = conn.execute("SELECT report FROM btc_feedback WHERE run=? AND version=?",(run,VERSION)).fetchone()
    if not prior:
        raise ValueError("No feedback review exists for this model run")
    cutoff = json.loads(prior[0])["verified_facts"]["last_test_candle"]
    rows = conn.execute("""SELECT candle,probability,benchmark,actual
        FROM btc_learning_predictions WHERE run=? AND horizon=1 AND candle>? AND actual IS NOT NULL
        ORDER BY candle LIMIT 32""",(run,cutoff)).fetchall()
    if not rows:
        raise ValueError("No later scored forecast yet")
    end = rows[-1][0]
    incumbent = mean((p-y)**2 for _,p,_,y in rows)
    corrected = mean(((p+b)/2-y)**2 for _,p,b,y in rows)
    count, verified, verified_base = conn.execute("""SELECT count(*),
        avg(((probability+benchmark)/2-actual)*((probability+benchmark)/2-actual)),
        avg((probability-actual)*(probability-actual)) FROM btc_learning_predictions
        WHERE run=? AND horizon=1 AND candle>? AND candle<=? AND actual IS NOT NULL""",
        (run,cutoff,end)).fetchone()
    if count!=len(rows) or abs(verified-corrected)>1e-12 or abs(verified_base-incumbent)>1e-12:
        raise ValueError("Independent SQL recomputation disagreed")
    evidence = {"verified_facts":{"cutoff":cutoff,"last_candle":end,"non_overlapping_outcomes":count},
        "hypothesis":"A fixed half-shrink toward the baseline may improve probability calibration.",
        "statistics":{"incumbent_brier":incumbent,"candidate_brier":corrected},
        "verification":"Independent SQL recomputation matched.",
        "uncertainty":"Small retrospective comparison. No model promotion or qualified setup."}
    conn.execute("INSERT OR IGNORE INTO btc_feedback VALUES (?,?,?)",
                 (run,"fixed-half-shrink-verification-v1",json.dumps(evidence)))
    saved = conn.execute("SELECT report FROM btc_feedback WHERE run=? AND version=?",
                         (run,"fixed-half-shrink-verification-v1")).fetchone()
    return json.loads(saved[0])


AUTONOMOUS = "autonomous-calibration-v1:"
TRIALS = (("moderate shrink", .75), ("strong shrink", .25))
BLOCK = 6


def autonomous_step(conn, run):
    """Register one frozen trial, then evaluate strictly later forecast issues."""
    prior = conn.execute("SELECT report FROM btc_feedback WHERE run=? AND version=?",
                         (run,VERSION)).fetchone()
    if not prior:
        return
    reports = autonomous_reports(conn, run)
    if len(reports) == len(TRIALS) and reports[-1]["state"] != "waiting":
        return
    if not reports or reports[-1]["state"] != "waiting":
        name, weight = TRIALS[len(reports)]
        count, misses, last = conn.execute("""SELECT count(actual),
            sum((probability>=.5)!=actual),max(candle) FROM btc_learning_predictions
            WHERE run=? AND horizon=1 AND actual IS NOT NULL""",(run,)).fetchone()
        if count < DISCOVERY + TEST or not misses:
            return
        import time
        report = {"state":"waiting","name":name,"weight":weight,"registered_at":time.time(),
                  "discovery":{"scored":count,"misses":misses,"last_candle":last},
                  "hypothesis":"Shrink model probabilities toward the frozen baseline to reduce forecast error.",
                  "required":BLOCK,"available":0,"local_api_calls":0}
        conn.execute("INSERT INTO btc_feedback VALUES (?,?,?)",
                     (run,AUTONOMOUS+str(len(reports)),json.dumps(report)))
        return
    import math
    report = reports[-1]
    series = conn.execute("""SELECT candle,probability,benchmark,actual FROM btc_learning_predictions
        WHERE run=? AND horizon=1 AND issued_at>? AND candle>? AND actual IS NOT NULL ORDER BY candle LIMIT ?""",
        (run,report["registered_at"],report["discovery"]["last_candle"],BLOCK)).fetchall()
    if len(series)==report["available"]:
        return
    report["available"] = len(series)
    if len(series)==BLOCK:
        w=report["weight"]
        incumbent=mean((p-y)**2 for _,p,_,y in series)
        candidate=mean((w*p+(1-w)*b-y)**2 for _,p,b,y in series)
        baseline=mean((b-y)**2 for _,_,b,y in series)
        start,end=series[0][0],series[-1][0]
        count, verified, verified_incumbent, verified_baseline = conn.execute("""
            WITH observations AS (
              SELECT (?*probability + (1-?)*benchmark)-actual AS error,
                     probability-actual AS original, benchmark-actual AS baseline
              FROM btc_learning_predictions
              WHERE run=? AND horizon=1 AND issued_at>? AND actual IS NOT NULL AND candle BETWEEN ? AND ?
            ) SELECT count(*),avg(error*error),avg(original*original),avg(baseline*baseline) FROM observations
        """,(w,w,run,report["registered_at"],start,end)).fetchone()
        checked=count==BLOCK and all(math.isclose(a,b,rel_tol=0,abs_tol=1e-12)
                                    for a,b in ((candidate,verified),(incumbent,verified_incumbent),
                                                (baseline,verified_baseline)))
        decision=("rejected" if candidate>=min(incumbent,baseline) else "promising, needs replication")
        report.update(state="verified" if checked else "verification failed",
                      decision=decision if checked else "withheld",first_candle=start,last_candle=end,
                      incumbent_brier=incumbent,candidate_brier=candidate,baseline_brier=baseline)
    conn.execute("UPDATE btc_feedback SET report=? WHERE run=? AND version=?",
                 (json.dumps(report),run,AUTONOMOUS+str(len(reports)-1)))


def autonomous_reports(conn, run):
    return [json.loads(row[0]) for row in conn.execute("""SELECT report FROM btc_feedback
        WHERE run=? AND version LIKE ? ORDER BY version""",(run,AUTONOMOUS+"%"))]
