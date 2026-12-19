from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import json

from codex_missions import CodexMissions
from improvement_intake import RECIPES, SCHEDULED, collect, prior_scheduled_checks, enqueue_confirmed
from quality import Quality


class IntakeTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.state = Path(td.name)
        self.engine = CodexMissions(self.state, self.state, lambda _: self.fail("private memory used"))
        self.now = datetime(2026, 12, 16, 10, tzinfo=timezone.utc)
        self.records = []
        self.nifty = replace(RECIPES[1], probe=lambda: False)
        self.btc = replace(RECIPES[0], probe=lambda: False)

    def run_checks(self, recipes):
        self.records = []
        def check(name, ok, evidence):
            self.records.append(dict(name=name, state="observed" if ok is None else "pass" if ok else "fail", evidence=evidence))
        return collect(check, recipes)

    def prior(self, ago, trigger=SCHEDULED):
        with closing(sqlite3.connect(":memory:")) as c:
            Quality.initialize(c)
            c.execute("INSERT INTO quality_runs(created,trigger,checks) VALUES(?,?,?)",
                      ((self.now - timedelta(seconds=ago)).isoformat(), trigger, json.dumps(self.records)))
            return prior_scheduled_checks(c, self.now)

    def queue(self, failures, prior, enabled=True, paused=False):
        return enqueue_confirmed(failures, prior, self.engine, enabled=enabled, paused=lambda: paused)

    def test_real_durable_queue_two_separate_confirmations_and_dedup(self):
        failures = self.run_checks([self.nifty])
        self.assertIsNone(self.queue(failures, self.prior(10)))
        self.assertIsNone(self.queue(failures, self.prior(60, "owner dashboard")))
        self.assertIsNone(self.queue(failures, self.prior(3601)))
        prior = self.prior(900)
        self.assertIsNone(self.queue(failures, prior, enabled=False))
        self.assertIsNone(self.queue(failures, prior, paused=True))
        mission = self.queue(failures, prior)
        self.assertIsNotNone(mission)
        self.assertIsNone(self.queue(failures, prior))
        self.assertEqual(len(self.engine.observed_improvements()), 1)
        # Verify existing Codex runner receives the durable mission. No model is called.
        with patch("codex_missions.shutil.which", return_value="/fixture/codex"), patch.object(
                self.engine, "run", return_value=("completed", "test receipt")) as execute:
            self.assertTrue(self.engine.step())
            self.assertFalse(self.engine.step())
            self.assertEqual(execute.call_args.args[0]["id"], mission)

    def test_second_registered_module_uses_same_engine(self):
        failures = self.run_checks([self.nifty, self.btc])
        prior = self.prior(900)
        first = self.queue(failures, prior)
        self.assertEqual(len(self.engine.observed_improvements()), 1)
        second = self.queue(failures, prior)
        self.assertIsNotNone(second)
        self.assertNotEqual(first, second)
        self.assertIsNone(self.queue(failures, prior))
        self.assertEqual(len(self.engine.observed_improvements()), 2)

    def test_no_enqueue_for_unavailable_pass_or_changed_evidence(self):
        self.assertEqual(self.run_checks([replace(self.nifty, probe=lambda: True)]), [])
        def unavailable():
            raise OSError("blocked")
        self.assertEqual(self.run_checks([replace(self.nifty, probe=unavailable)]), [])
        self.assertEqual(self.records[0]["state"], "observed")
        failures = self.run_checks([self.nifty])
        prior = self.prior(900)
        prior[self.nifty.name]["evidence"] = "unrelated failure"
        self.assertIsNone(self.queue(failures, prior))
