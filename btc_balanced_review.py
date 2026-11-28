"""Compare class weighting on archive-trained models against recorded live BTC forecasts."""
from contextlib import closing
import json
import sqlite3
import time

import numpy as np
from sklearn.linear_model import LogisticRegression

from btc_learning import DB, bars, features
from btc_quant import ASSETS, atomic_json

VERSION = "class-balanced-logit-live-v1"


def evaluate(probabilities, actual):
    up, down = actual==1, actual==0
    predicted = probabilities>=.5
    up_rate = float(np.mean(predicted[up]))
    down_rate = float(np.mean(~predicted[down]))
    return {"up":up_rate,"flat_or_down":down_rate,"balanced":(up_rate+down_rate)/2,
            "brier":float(np.mean((probabilities-actual)**2))}


def run(conn):
    latest = conn.execute("SELECT id FROM btc_learning_runs WHERE state='shadow testing' ORDER BY at DESC LIMIT 1").fetchone()[0]
    saved = conn.execute("SELECT report FROM btc_feedback WHERE run=? AND version=?",(latest,VERSION)).fetchone()
    if saved:
        return json.loads(saved[0])
    predictions = conn.execute("""SELECT candle,probability,actual FROM btc_learning_predictions
        WHERE run=? AND horizon=1 AND actual IS NOT NULL AND issued_at>=candle+60 AND issued_at<candle+120
        ORDER BY candle""",(latest,)).fetchall()
    cutoff = predictions[0][0]
    candles = {r[0]:r for r in bars(conn)}
    train_x, train_y = [], []
    for t in sorted(candles):
        if t+60>=cutoff:
            break
        window = [candles.get(t+i*60) for i in range(-15,2)]
        if all(window):
            x = features(window[:-1])
            train_x.append(x)
            train_y.append(int(window[-1][4]>window[-2][4]))
    test_x, test_y, incumbent = [], [], []
    for t,p,y in predictions:
        window = [candles.get(t+i*60) for i in range(-15,1)]
        if all(window):
            test_x.append(features(window))
            test_y.append(y)
            incumbent.append(p)
    if len(train_x)<500 or len(test_y)<100 or len(set(test_y))!=2 or len(set(train_y))!=2:
        raise ValueError("Insufficient contiguous outcomes")
    x, test, actual = map(np.asarray,(train_x,test_x,test_y))
    center, scale = x.mean(axis=0),np.maximum(x.std(axis=0),1e-6)
    results={"Current live model":evaluate(np.asarray(incumbent),actual)}
    for label, weight in (("Unweighted logistic",None),("Class-balanced logistic","balanced")):
        model=LogisticRegression(class_weight=weight,max_iter=250).fit((x-center)/scale,train_y)
        results[label]=evaluate(model.predict_proba((test-center)/scale)[:,1],actual)
    candidate=results["Class-balanced logistic"]
    wins=all(candidate["balanced"]>row["balanced"] and candidate["brier"]<row["brier"]
             for label,row in results.items() if label!="Class-balanced logistic")
    report={"at":time.time(),"training":len(train_y),"scored":len(test_y),"actual_up":sum(test_y),
            "results":results,"state":"Needs prospective replication" if wins else "Rejected",
            "limitation":"Retrospective on previously observed live dates. Chronological out-of-training evaluation; no model promotion."}
    conn.execute("INSERT INTO btc_feedback VALUES (?,?,?)",(latest,VERSION,json.dumps(report)))
    return report


if __name__=="__main__":
    with closing(sqlite3.connect(DB,timeout=10)) as conn, conn:
        report=run(conn)
    atomic_json(ASSETS/"btc-balanced-review.json",report)
    print(json.dumps(report))
