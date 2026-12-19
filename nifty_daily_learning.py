"""NIFTY after-close paper review. Reads the existing journal, never trades or calls AI."""
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import json, math, os, sqlite3, tempfile

ROOT = Path(__file__).resolve().parent
IST = ZoneInfo("Asia/Kolkata")

def make_review(rows, snapshots, reviewed_at):
    days = defaultdict(lambda: {"samples":0,"scored":0,"missing":0,"pending":0,
                               "directional":0,"correct":0,"momentum_loss":0.0,"reversal_loss":0.0})
    for session, count in snapshots:
        days[session]["samples"] = count
    def valid_probability(value):
        return type(value) in (float, int) and math.isfinite(value) and 0 <= value <= 1

    for session, state, momentum, reversal, actual in rows:
        d = days[session]
        if state == "scored" and actual in (0,1) and valid_probability(momentum) and valid_probability(reversal):
            d["scored"] += 1
            d["momentum_loss"] += (momentum-actual)**2
            d["reversal_loss"] += (reversal-actual)**2
            if momentum != .5:
                d["directional"] += 1
                d["correct"] += int((momentum > .5) == bool(actual))
        elif state in ("missing", "scored"):
            d["missing"] += 1
        elif state == "pending":
            # An unresolved forecast from an ended session remains unscored.
            d["pending" if session == reviewed_at.date().isoformat() and reviewed_at.hour < 16 else "missing"] += 1
    output = []
    for date, x in sorted(days.items(), reverse=True)[:30]:
        scored = x["scored"]
        if not x["samples"]:
            next_check = "Verify the broker session and collect fresh timestamped quotes first."
        elif x["missing"] and x["missing"] >= scored:
            next_check = "Fix missing later observations before weighing forecast accuracy."
        elif not scored:
            next_check = "Collect an issue-time and later snapshot for the same expiry."
        elif scored < 10:
            next_check = "Keep both paper baselines unchanged; this session has too few scores."
        elif min(x["momentum_loss"],x["reversal_loss"])/scored >= .25:
            next_check = "Neither baseline beat 50/50 on probability error. Check range-bound sessions separately."
        elif x["reversal_loss"] < x["momentum_loss"]:
            next_check = "Reversal scored better in this session. Retest on future sessions before trusting it."
        else:
            next_check = "Momentum scored better in this session. Retest on future sessions before trusting it."
        output.append({"session":date,**{k:x[k] for k in ("samples","scored","missing","pending","directional","correct")},
            "accuracy": x["correct"]/x["directional"] if x["directional"] else None,
            "momentum_brier": round(x["momentum_loss"]/scored,4) if scored else None,
            "reversal_brier": round(x["reversal_loss"]/scored,4) if scored else None,
            "next_check":next_check})
    return {"reviewed_at":reviewed_at.isoformat(),"sessions":output,
            "next_check":output[0]["next_check"] if output else "No live paper observations yet. Collect them before judging accuracy.",
            "guardrail":"Uses recorded outcomes only. No strategy or probability is changed automatically."}

def run(db, dest):
    with sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True) as c:
        rows=c.execute("""SELECT session_date,state,momentum_p,reversal_p,outcome
            FROM index_paper_forecasts WHERE code='nifty'""").fetchall()
        samples=c.execute("""SELECT session_date,count(*) FROM index_option_observations
            WHERE code='nifty' GROUP BY session_date""").fetchall()
    review = make_review(rows,samples,datetime.now(IST))
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=dest.parent,delete=False) as f:
        name=f.name
        json.dump(review,f,ensure_ascii=False,indent=2)
        f.write("\n")
    os.chmod(name,0o644)
    os.replace(name,dest)

if __name__ == "__main__":
    run(ROOT/".jarvis/chat.db", ROOT/"static/nifty-learning-review.json")

