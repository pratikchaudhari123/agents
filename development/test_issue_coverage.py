import unittest
from issue_found import SCREENS, screen_checks, angel_feed_finding, broker_failure

class CoverageTests(unittest.TestCase):
    def test_owner_gate_denial_is_correct_not_broken(self):
        result=screen_checks(lambda port,path,expected,_:(True,f'HTTP {expected}; expected {expected}',1))
        self.assertEqual(len(result),len(SCREENS))
        self.assertTrue(all(r['passed'] for r in result))
        self.assertEqual(sum(r['evidence']=='HTTP 401; expected 401' for r in result),2)
        self.assertTrue(all('access was denied' in r['scope'] for r in result if r['id'].endswith('_gate')))

    def test_status_not_raw_private_response(self):
        def bad(port,path,expected,_):
            return False,'unexpected private server text',2
        result=screen_checks(bad)
        self.assertTrue(all(r['evidence']=='Local check was unavailable.' for r in result))
        self.assertFalse(any(r['passed'] for r in result))

    def test_idle_and_stale_do_not_clear_a_broker_failure(self):
        self.assertEqual(angel_feed_finding({"state":"idle"},10000),"not verified")
        self.assertEqual(angel_feed_finding({"state":"unavailable","reason":"Angel One sign-in required."},10000),"failed")
        stream={"protocol":"dual-v1","state":"receiving","updated_ms":9000,
                "markets":{"nifty":{"state":"receiving","fresh":4},"sensex":{"state":"idle","fresh":0}}}
        self.assertEqual(angel_feed_finding(stream,10000),"verified")
        self.assertEqual(angel_feed_finding(stream,12000),"not verified")
        stream["markets"]["nifty"]["fresh"]=0
        self.assertEqual(angel_feed_finding(stream,10000),"not verified")

    def test_rejected_broker_check_overrides_idle_without_new_request(self):
        s={"state":"idle","broker_check":{"state":"failed","reason":"provider_rejected","checked_ms":8000}}
        self.assertEqual(angel_feed_finding(s,10000),"failed")
        self.assertIn("rejected",broker_failure(s,10000))
        self.assertEqual(angel_feed_finding(s,908001),"not verified")
        s["broker_check"]["reason"]="unexpected private text"
        self.assertIsNone(broker_failure(s,10000))

    def test_verified_login_is_not_live_data(self):
        from issue_found import broker_session_verified
        packet={"state":"idle","protocol":"dual-v1","broker_check":{"state":"verified","checked_ms":9000}}
        self.assertTrue(broker_session_verified(packet,10000))
        self.assertEqual(angel_feed_finding(packet,10000),"not verified")
        self.assertFalse(broker_session_verified(packet,1000000))
        self.assertFalse(broker_session_verified(dict(packet,state="unavailable"),10000))

    def test_documented_delta_ticker_timestamp_only(self):
        import sqlite3
        from btc_desk import persisted_market
        db=sqlite3.connect(":memory:")
        db.executescript("""CREATE TABLE btc_market_events(instrument,channel,bid_price,ask_price,
          funding_rate,open_interest,received_at_utc_us,exchange_time_us,server_time_us);
          CREATE INDEX btc_market_events_received ON btc_market_events(received_at_utc_us);""")
        sql="INSERT INTO btc_market_events VALUES('BTCUSD',?,?,?,NULL,NULL,?,NULL,?)"
        db.execute(sql,("ticker",100,101,99000000,98000000))
        for bad in [("mark_price",110,111,100000000,99000000),
         ("ticker",120,121,100000000,100000001),("ticker",130,129,100000000,99000000),
         ("ticker",140,141,100000000,81000000),("ob_l1",150,151,100000000,99000000)]:
            db.execute(sql,bad)
        out=persisted_market(db,100)
        self.assertEqual((out["bid"],out["exchange_us"],out["received_us"]),(100,98000000,99000000))
        self.assertIsNone(persisted_market(db,165))

if __name__=='__main__':unittest.main()
