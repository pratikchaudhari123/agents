from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import sandbox_theme_trial as trial


class SandboxTrialTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE preferences(key TEXT PRIMARY KEY, value TEXT)')
        self.path=Path(self.temp.name)/'chat.db'
        self.now=datetime(2026,12,5,tzinfo=timezone.utc)
        self.original=(trial.READ_OLD+'\n'+trial.WRITE_OLD).encode()

    def arm(self,expires=100):
        trial.save_state(self.db,{'status':'armed','expires':self.now.timestamp()+expires})

    def test_unarmed_pause_and_expiry_do_not_use_model(self):
        with patch.object(trial,'call') as call,patch.object(trial,'safe_source') as read:
            self.assertIsNone(trial.advance(self.db,self.path,self.now))
            self.arm()
            pause=self.path.with_name('intelligence.pause')
            pause.touch()
            self.assertIsNone(trial.advance(self.db,self.path,self.now))
            pause.unlink()
            self.arm(-1)
            self.assertEqual(trial.advance(self.db,self.path,self.now)['status'],'expired')
            read.assert_not_called()
            call.assert_not_called()

    def test_real_detector_must_report_failure_and_no_resubmit(self):
        self.arm()
        with patch.object(trial,'safe_source',return_value=self.original),patch.object(
                trial,'browser_check',return_value='STORAGE_DEFECT_REPRODUCED') as probe,patch.object(
                trial,'call',side_effect=[{'id':'0123456789abcdef'},{'state':'running'}]) as call:
            self.assertEqual(trial.advance(self.db,self.path,self.now)['status'],'submitted')
            self.assertEqual(trial.advance(self.db,self.path,self.now)['status'],'submitted')
            self.assertEqual([entry.args[0] for entry in call.call_args_list],
                             ['/v1/jobs','/v1/jobs/0123456789abcdef'])
            probe.assert_called_once()

    def test_ambiguous_failure_cannot_spend_again(self):
        self.arm()
        with patch.object(trial,'safe_source',return_value=self.original),patch.object(
                trial,'browser_check',return_value='STORAGE_DEFECT_REPRODUCED'),patch.object(
                trial,'call',side_effect=TimeoutError()) as call:
            self.assertEqual(trial.advance(self.db,self.path,self.now)['status'],'blocked')
            self.assertIsNone(trial.advance(self.db,self.path,self.now))
            call.assert_called_once()

    def test_known_healthy_state_never_spends(self):
        self.arm()
        with patch.object(trial,'safe_source',return_value=self.original),patch.object(
                trial,'browser_check',return_value='STORAGE_HEALTHY'),patch.object(trial,'call') as call:
            self.assertEqual(trial.advance(self.db,self.path,self.now)['status'],'not_reproduced')
            call.assert_not_called()

    def test_unexpected_candidate_bytes_are_not_executed(self):
        with patch.object(trial,'call',return_value={
            'checked':True,'state':'review','usage':{'requests':1,'provider':'ChatGPT plan'},
            'patch':'A different candidate, not the pre-reviewed minimal edit',
        }),patch.object(trial,'browser_check') as browser:
            with self.assertRaises(ValueError):
                trial.stage_verify('0123456789abcdef',self.original,trial.expected_patch(self.original))
            browser.assert_not_called()

    def test_shared_job_failure_is_terminal_without_retry(self):
        self.arm()
        with patch.object(trial,'safe_source',return_value=self.original),patch.object(
                trial,'browser_check',return_value='STORAGE_DEFECT_REPRODUCED'),patch.object(
                trial,'call',side_effect=[{'id':'0123456789abcdef'},{'state':'failed'}]) as call:
            self.assertEqual(trial.advance(self.db,self.path,self.now)['status'],'submitted')
            self.assertEqual(trial.advance(self.db,self.path,self.now)['status'],'blocked')
            self.assertIsNone(trial.advance(self.db,self.path,self.now))
            self.assertEqual(call.call_count,2)
