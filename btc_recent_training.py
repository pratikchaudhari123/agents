"""One-shot chronological BTC training comparison; never activates a candidate."""
from contextlib import closing
import json
import sqlite3
import time

import numpy as np
from sklearn.linear_model import LogisticRegression

from btc_balanced_review import evaluate
from btc_learning import DB, bars, features
from btc_quant import ASSETS, atomic_json

VERSION = "recent-weight-5m-v1"


def train(conn):
    run = conn.execute("""SELECT id FROM btc_learning_runs WHERE state='shadow testing'
        ORDER BY at DESC LIMIT 1""").fetchone()[0]
    saved = conn.execute("SELECT report FROM btc_feedback WHERE run=? AND version=?", (run,VERSION)).fetchone()
    if saved:
        return json.loads(saved[0])
    forecasts = conn.execute("""SELECT candle,probability,benchmark,actual FROM btc_learning_predictions
        WHERE run=? AND horizon=5 AND actual IS NOT NULL
        AND issued_at>=candle+60 AND issued_at<candle+120 ORDER BY candle""",(run,)).fetchall()
    if len(forecasts)<100:
        raise ValueError("Not enough scored live forecasts")
    cutoff = forecasts[len(forecasts)//3][0]
    series = {row[0]:row for row in bars(conn)}
    def window(t, end):
        return [series.get(t+i*60) for i in range(-15,end+1)]
    times,x,y=[],[],[]
    for t in sorted(series):
        if t+300>=cutoff:
            break
        rows=window(t,5)
        if all(rows):
            times.append(t)
            x.append(features(rows[:16]))
            y.append(int(rows[-1][4]>rows[15][4]))
    test,actual,incumbent,baseline=[],[],[],[]
    after=cutoff
    for t,p,b,label in forecasts:
        if t<after:
            continue
        rows=window(t,5)
        if all(rows):
            test.append(features(rows[:16]))
            actual.append(label)
            incumbent.append(p)
            baseline.append(b)
            after=t+300
    if len(test)<20 or len(set(actual))<2:
        raise ValueError("Not enough independent evaluation outcomes")
    x, test, actual = map(np.asarray,(x,test,actual))
    center,scale=x.mean(axis=0),np.maximum(x.std(axis=0),1e-6)
    results={"Current model":evaluate(np.asarray(incumbent),actual),
             "Frozen baseline":evaluate(np.asarray(baseline),actual)}
    for name,weight in (("Equal-weight logistic",None),
                        ("Recent-weight logistic",np.where(np.asarray(times)>=cutoff-86400,3.0,1.0))):
        model=LogisticRegression(max_iter=250)
        model.fit((x-center)/scale,y,sample_weight=weight)
        results[name]=evaluate(model.predict_proba((test-center)/scale)[:,1],actual)
    result={"at":time.time(),"run":run,"training":len(y),"scored":len(actual),"cutoff":cutoff,
            "results":results,"limitation":"Out of training, but retrospectively replayed. No model promotion."}
    conn.execute("INSERT INTO btc_feedback VALUES (?,?,?)",(run,VERSION,json.dumps(result)))
    return result


if __name__=="__main__":
    with closing(sqlite3.connect(DB,timeout=10)) as conn, conn:
        report=train(conn)
    atomic_json(ASSETS/"btc-recent-training.json",report)
    print(json.dumps(report))
