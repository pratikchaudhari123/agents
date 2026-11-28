from contextlib import closing
import json
import sqlite3
import unittest

from btc_ai_research import forward_followup, initialize, timeframes, verify_groups


class ResearchTests(unittest.TestCase):
    def test_timeframes_exclude_incomplete_candles_and_gaps(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            db.execute("CREATE TABLE btc_minute_bars(t,o,h,l,c,v)")
            db.executemany("INSERT INTO btc_minute_bars VALUES (?,100,105,99,104,2)",
                           [(i*60,) for i in range(13)])
            result = timeframes(db,12*60)
            self.assertEqual(result["3"]["volume"],6)
            self.assertEqual(result["5"]["closed_at"],600)
            self.assertFalse(result["15"]["available"])
            db.execute("DELETE FROM btc_minute_bars WHERE t=600")
            self.assertFalse(timeframes(db,720)["3"]["available"])

    def test_timeframes_include_ten_minute_and_complete_daily_context(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            db.execute("CREATE TABLE btc_minute_bars(t,o,h,l,c,v)")
            db.executemany("INSERT INTO btc_minute_bars VALUES (?,100,105,99,104,2)",
                           [(i*60,) for i in range(1440)])
            result=timeframes(db,1440*60)
            self.assertTrue(result["10"]["available"])
            self.assertEqual(result["10"]["volume"],20)
            self.assertTrue(result["1440"]["available"])
            self.assertEqual(result["1440"]["closed_at"],1440*60)

    def test_regime_scores_agree_with_independent_sql(self):
        samples=[{"group":"wide","p":.8,"b":.5,"actual":1},
                 {"group":"wide","p":.4,"b":.5,"actual":0},
                 {"group":"normal","p":.6,"b":.5,"actual":0}]
        with closing(sqlite3.connect(":memory:")) as db, db:
            result=verify_groups(db,samples)
        self.assertAlmostEqual(result["wide"]["model_brier"],.10)
        self.assertEqual(result["wide"]["accuracy"],1)
        self.assertEqual(result["normal"]["baseline_brier"],.25)

    def test_followup_uses_only_forecasts_issued_after_registration(self):
        from unittest.mock import patch
        with closing(sqlite3.connect(":memory:")) as db, db:
            initialize(db)
            db.execute("""INSERT INTO btc_ai_research(model_run,state,plan,result)
                VALUES ('r','verified',?,?)""", (json.dumps({"task":"one-minute-volatility"}),
                json.dumps({"through":120,"groups":{"wide range":{},"normal range":{}}})))
            forward_followup(db,now=180)
            rows=[{"candle":240+i*60,"group":"wide range" if i<10 else "normal range",
                   "p":.7,"b":.5,"actual":0} for i in range(30)]
            with patch("btc_ai_research.research_rows",return_value=rows) as load:
                forward_followup(db,now=4000)
                load.assert_called_once_with(db,"r",1,120,4000,180)
            result=json.loads(db.execute("SELECT result FROM btc_ai_research").fetchone()[0])
            self.assertEqual(result["follow_up"]["state"],"verified")
            self.assertEqual(result["follow_up"]["decision"],"Rejected")
