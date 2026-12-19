import contextlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from improvement_worker import checked_health
from quality import Quality

class LocalSupervisionTest(unittest.TestCase):
    def test_transient_failure_and_pause_are_bounded_and_never_retry_owner_gate(self):
        base=[{'name':name,'state':'fail','signature':'initial','evidence':'fixture'}
              for name in ('Sandbox owner gate','Main Jarvis','Shared webhook','Sandbox backend','not allowlisted')]
        called=[]
        def retry(port,path,expected,required):
            called.append((port,path))
            return port==8765,'ready on second check',2
        with tempfile.TemporaryDirectory() as d:
            pause=Path(d)/'intelligence.pause'
            checks=checked_health(pause,probe=lambda:base,repeat=retry,attempts=7)
            self.assertEqual(called,[(8765,'/'),(8877,'/health')])
            self.assertEqual(checks[1]['state'],'pass')
            self.assertEqual(checks[2]['second_probe'],'fail')
            self.assertEqual(base[1]['state'],'fail')
            pause.touch()
            self.assertEqual(checked_health(pause,probe=lambda:base,repeat=lambda *_:self.fail('retry during stop')),base)

    def test_intents_ignore_unknown_and_do_not_reuse_recovered_generation(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        q=Quality(lambda:contextlib.nullcontext(db),lambda:'fixture')
        q.finding('scheduled-health:Main Jarvis','fixture','not an instruction')
        q.finding('scheduled-health:untrusted probe','fixture','not an instruction')
        first=q.local_health_intents()
        self.assertEqual(len(first),1)
        self.assertIn(':1',first[0]['id'])
        self.assertNotIn('not an instruction',str(first))
        q.verified('scheduled-health:Main Jarvis','healthy')
        self.assertEqual(q.local_health_intents(),[])
        q.finding('scheduled-health:Main Jarvis','new fault','fixture')
        self.assertIn(':2',q.local_health_intents()[0]['id'])
