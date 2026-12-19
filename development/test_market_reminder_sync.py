from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from market_reminder_sync import classify, merge, load, save

NOW=datetime(2026,12,5,21,32,tzinfo=timezone.utc)

class MarketSyncTest(unittest.TestCase):
    def test_name_routes(self):
        self.assertEqual(classify('Morning NIFTY50 + SENSEX + BTCUSD paper'),['nifty','sensex','btc'])
        self.assertEqual(classify('Nifty Fifty report'),['nifty'])
        self.assertEqual(classify('Bank Nifty and Nifty Next 50'),[])
        self.assertEqual(classify('General calendar digest'),[])

    def test_new_update_and_archive_without_duplicates(self):
        rows=[{'id':'1234567890','title':'NIFTY SENSEX','schedule_status':'active','next_run_time':'2026-12-06T03:00:00Z'}]
        first, stats=merge({'tasks':[]}, rows, NOW)
        self.assertEqual(stats['added'],1)
        self.assertEqual(first['tasks'][0]['markets'],['nifty','sensex'])
        self.assertIsNone(first['tasks'][0]['result'])
        snapshot,stats=merge(first,rows,NOW)
        self.assertEqual(stats,{'added':0,'updated':0})
        self.assertEqual(len(snapshot['tasks']),1)
        other,stats=merge(first,[dict(rows[0],title="Personal tasks")],NOW)
        self.assertEqual(other['tasks'][0]['markets'],[])
        self.assertNotIn('Personal tasks',str(other))

    def test_never_replaces_new_reply_with_old_or_no_reply(self):
        row={'id':'1234567890','title':'BTC','schedule_status':'paused',
             'result':{'text':'Future direction unknown','at':'2026-12-05T21:00:00Z'}}
        first,_=merge({'tasks':[]},[row],NOW)
        old=dict(row,result={'text':'old','at':'2026-12-05T20:00:00Z'})
        for candidate in (old, dict(row,result=None),dict(row,result={'text':'future','at':'2027-01-01T09:00:00Z'})):
            new,_=merge(first,[candidate],NOW)
            self.assertEqual(new['tasks'][0]['result'],first['tasks'][0]['result'])

    def test_private_atomic_file_and_reject_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'archive.json'
            save(path,{'tasks':[]})
            self.assertEqual(path.stat().st_mode&0o777, 0o600)
            self.assertEqual(load(path),{'tasks':[]})
            link=Path(tmp)/'link'
            link.symlink_to(path)
            with self.assertRaises(OSError):
                load(link)

if __name__=='__main__': unittest.main()
