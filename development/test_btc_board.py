import json,re,sqlite3,unittest,urllib.request
from pathlib import Path
from btc_board import collect,read_tracked
from btc_minute import initialize as minute_init
from btc_learning import journal as learning_init

A=1800000000
RUN='9'*16
class EvidenceTest(unittest.TestCase):
 def setUp(self):
  self.c=sqlite3.connect(':memory:')
  self.addCleanup(self.c.close)
  minute_init(self.c)
  learning_init(self.c)
  self.c.execute('create table btc_specialist (id integer primary key, monitoring integer)')
  self.c.execute('insert into btc_specialist values(1,1)')
  for i in range(0,120):
   px=40000+i
   self.c.execute('insert into btc_minute_bars values(?,?,?,?,?,?)',(A-(120-i)*60,px,px+3,px-3,px,1))
  for h,p in [(30,.56),(60,.50)]:
   self.c.execute('''insert into btc_learning_predictions(run,candle,horizon,probability,benchmark,issued_at,features_json,action,model_version) values(?,?,?,?,?,?,?,?,?)''',
      (RUN,A-60,h,p,.52,A+10,'[]','NO TRADE','fixture'))
 def test_exact_model_and_staleness(self):
  report=collect(self.c,A+15)
  self.assertEqual(report['anchor'],A)
  self.assertEqual(len(report['bars']),120)
  self.assertEqual([r['due'] for r in report['forecast']],[A+1800,A+3600])
  self.assertEqual([r['lean'] for r in report['forecast']],['Up lean','No clear lean'])
  self.assertFalse(collect(self.c,A+180)['forecast'])
 def test_gap_withholds_direction(self):
  self.c.execute('delete from btc_minute_bars where t=?',(A-120,))
  b=collect(self.c,A+15)
  self.assertEqual(b['state'],'delayed')
  self.assertFalse(b['forecast'])
 def test_tracked_forecast_waits_for_actual_receipt(self):
  self.c.row_factory=sqlite3.Row
  t=[{'run':RUN,'anchor':A,'horizon':30}]
  self.assertEqual(read_tracked(self.c,t,A+15)[0]['result'],'Pending target close')
  self.assertEqual(read_tracked(self.c,t,A+1830)[0]['result'],'Awaiting verified result')
  self.c.execute('insert into btc_minute_bars values(?,?,?,?,?,?)',(A+1740,40190,40193,40180,40191,2))
  self.c.execute('insert into btc_prediction_outcomes values(?,?,?,?,?,?,?)',(RUN,A-60,30,A+1810,1,0,'x'*64))
  self.assertEqual(read_tracked(self.c,t,A+1840)[0]['result'],'Matched')

if __name__=='__main__':unittest.main()
