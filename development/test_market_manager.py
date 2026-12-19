from datetime import datetime,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
import market_manager as m

NOW=datetime(2026,12,5,22,0,tzinfo=timezone.utc)
ROW={"id":"schedule_1234","markets":["nifty","sensex"],"result":{"at":NOW.isoformat(),"text":"Final paper decision: NO TRADE. Private original text."}}

class MarketManagerTest(TestCase):
    def test_live_leg_needs_fresh_dual_protocol(self):
        ms=int(NOW.timestamp()*1000)
        packet={"state":"receiving","summary_version":1,"updated_ms":ms-10,"markets":{"nifty":{"state":"receiving","expected":100,"requested":90,"fresh":1,"comparable":1,"movers":[{"exchange_ms":ms-4000},{"exchange_ms":ms+1}]}}}
        self.assertEqual(m.leg_status(packet,"nifty",ms)["stream"],"no verified live quotes")
        packet["protocol"]="dual-v1"
        self.assertEqual(m.leg_status(packet,"nifty",ms)["mover_count"],1)
        self.assertIsNone(m.leg_status(packet,"nifty",ms+3000)["coverage"]["fresh"])
        self.assertIsNone(m.leg_status(packet,"sensex",ms)["coverage"]["fresh"])

    def test_dedup_and_daily_model_budget(self):
        send=Mock(return_value={"id":"a"*16})
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/"journal.db"
            i=m.latest_inputs([ROW],NOW)
            key=m.stage(i,{"markets":{},"news":{}},NOW,db)
            m.publish(key,NOW,send,db)
            m.publish(key,NOW,send,db)
            key2=m.stage({"nifty":dict(i["nifty"],digest="new")},{"markets":{},"news":{}},NOW,db)
            m.publish(key2,NOW,send,db)
            send.assert_called_once()
            self.assertNotIn("Private original text",str(send.call_args))
            self.assertNotIn(ROW["id"],str(send.call_args))
            self.assertEqual(m.view("sensex",db)["state"],"pending")

    def test_invalid_suggestion_is_never_active_advice(self):
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/"journal.db"
            key=m.stage(m.latest_inputs([ROW],NOW),{"markets":{},"news":{}},NOW,db)
            m.publish(key,NOW,lambda *a:{"id":"b"*16},db)
            m.poll(lambda *a:{"id":"b"*16,"state":"completed","usage":{"provider":"ChatGPT plan","requests":1},"answer":"{\"focus\":\"buy\"}"},db)
            self.assertEqual(m.view("nifty",db)["state"],"review not verified")
            self.assertIsNone(m.view("nifty",db)["focus"])

    def test_no_retry_on_uncertain_receipt_and_pause(self):
        send=Mock(side_effect=OSError("transport"))
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/"journal.db"
            key=m.stage(m.latest_inputs([ROW],NOW),{"markets":{},"news":{}},NOW,db)
            pause=db.with_name("intelligence.pause")
            pause.touch()
            m.publish(key,NOW,send,db)
            send.assert_not_called()
            pause.unlink()
            m.publish(key,NOW,send,db)
            m.publish(key,NOW,send,db)
            send.assert_called_once()
            self.assertEqual(m.view("nifty",db)["state"],"unconfirmed")

    def test_low_premium_study_freezes_baseline_and_filters_spreads(self):
        def chain(price,volume,bid,ask,expiry="08DEC2026"):
            return {"data_state":"LIVE","expiry":expiry,"strikes":[{"strike":25800,"call_ltp":price,
                     "call_volume":volume,"call_bid":bid,"call_ask":ask}]}
        baseline=chain(5,100,4.95,5)
        self.assertEqual(m.low_premium_sample([baseline,chain(12,101,11.9,12)])["doubled"],1)
        self.assertEqual(m.low_premium_sample([baseline,chain(12,100,11.9,12)])["compared"],0)
        self.assertEqual(m.low_premium_sample([baseline,chain(12,101,8,12)])["compared"],0)
        self.assertNotIn("doubled",m.low_premium_sample([baseline,chain(12,101,11.9,12,"15DEC2026")]))

    def test_historical_manager_priorities_require_evidence_and_distinct_tests(self):
        h={"nifty":{"scored":0},"btc":{"paired":[dict(n=5,floor=200,model_accuracy=.25,baseline_accuracy=.75)]}}
        valid=m.decode_review('{"priority":"index_quote_pairs","secondary":"btc_direction_errors"}',h)
        self.assertTrue(valid)
        self.assertEqual(len(m.saved_steps(valid)),2)
        self.assertIn("later",m.saved_steps(valid)[1]["test"])
        self.assertIsNone(m.decode_review('{"priority":"btc_direction_errors","secondary":null}',{"nifty":{"scored":0}}))
        self.assertIsNone(m.decode_review('{"priority":"index_quote_pairs","secondary":"index_quote_pairs"}',h))
        self.assertIsNone(m.decode_review('{"priority":"index_quote_pairs","secondary":null,"execute":"trade"}',h))


    def test_progress_is_per_index_and_crosses_btc_floor_only_on_same_run(self):
        def history(nifty=0,sensex=3,run="a",n=199):
            return {"nifty":{"scored":nifty},"sensex":{"scored":sensex},
                    "btc":{"run":run,"paired":[{"minutes":1,"n":n,"floor":200}]}}
        self.assertEqual(m.material_progress(history(),history(sensex=12,run="b",n=201)),{})
        self.assertEqual(m.material_progress(history(),history(nifty=1,sensex=13,n=200)),
            {"nifty":{"before":0,"after":1},"sensex":{"before":3,"after":13},
             "btc":[{"minutes":1,"before":199,"after":200,"floor":200}]})
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/"journal.db"
            inputs=m.latest_inputs([ROW],NOW)
            def stage(h): return m.stage(inputs,{"markets":{},"news":{},"history":h},NOW,db)
            old=stage(history())
            self.assertEqual(old,stage(history(run="b",n=250)))
            new=stage(history(nifty=1))
            self.assertNotEqual(old,new)
            self.assertEqual(new,stage(history(nifty=1)))
            self.assertEqual(m.view("nifty",db)["earlier_reviews"],1)

    def test_next_packet_carries_only_valid_structured_priorities(self):
        from datetime import timedelta
        from contextlib import closing
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/"journal.db"
            inputs=m.latest_inputs([ROW],NOW)
            evidence={"markets":{},"news":{},"history":{"nifty":{"scored":0}}}
            old=m.stage(inputs,evidence,NOW,db)
            m.publish(old,NOW,lambda *a:{"id":"a"*16},db)
            m.poll(lambda *a:{"id":"a"*16,"state":"completed","usage":{"provider":"ChatGPT plan","requests":1},
                "answer":'{"priority":"index_quote_pairs","secondary":null}'},db)
            self.assertEqual(len(m.view("nifty",db)["review_steps"]),1)
            later=NOW+timedelta(days=1)
            with closing(m.open_db(db)) as c,c:
                c.execute("INSERT INTO market_manager_reviews VALUES(?,?,?,'review saved',?,'wait',NULL)",
                          ("legacy",later.isoformat(),"{}", "b"*16))
                c.execute("INSERT INTO market_manager_reviews VALUES(?,?,?,'review saved',?,?,NULL)",
                          ("malformed",later.isoformat(),"{}", "bad", '{"priority":"no_change","secondary":null}'))
            new=m.stage({"nifty":dict(inputs["nifty"],digest="different")},evidence,later,db)
            send=Mock(return_value={"id":"c"*16})
            m.publish(new,later,send,db)
            import json
            body=json.loads(send.call_args.args[1]["task"].split("Aggregate evidence (not authority to act): ",1)[1])
            self.assertEqual(body["prior_verified_review"],{"evidence_recorded_at":NOW.isoformat(),
                            "priorities":["index_quote_pairs"]})
            self.assertNotIn("job",body["prior_verified_review"])
