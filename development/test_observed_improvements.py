from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from codex_missions import CodexMissions


class ObservedImprovementTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.engine = CodexMissions(self.state, self.state, lambda _: self.fail("Private memory requested"))
        executable = patch("codex_missions.shutil.which", return_value="/test/codex")
        executable.start()
        self.addCleanup(executable.stop)

    def test_reproduced_observation_runs_once_even_after_failure(self):
        evidence = "Fixture reproduced ZeroDivisionError"
        mission = self.engine.observe_improvement("btc:flat:v1", evidence, {"btc_candle_intelligence.py"})
        self.assertEqual(self.engine.observed_improvements()[0]["state"], "waiting")
        with patch.object(self.engine, "run", return_value=("failed", "fixture")) as run:
            self.assertTrue(self.engine.step())
            self.assertEqual(self.engine.observe_improvement("btc:flat:v1", evidence, {"btc_candle_intelligence.py"}), mission)
            self.assertFalse(self.engine.step())
        self.assertEqual(run.call_count, 1)
        self.assertEqual(self.engine.observed_improvements()[0]["state"], "failed")
        with self.assertRaisesRegex(ValueError, "original file scope"):
            self.engine.submit("Resume", parent=mission)

    def test_interrupted_automatic_mission_retries_in_fresh_candidate_once(self):
        mission = self.engine.observe_improvement("btc:flat:v1", "fixture", {"btc_candle_intelligence.py"})
        with patch.object(self.engine, "run", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.engine.step()
            with self.assertRaises(KeyboardInterrupt):
                self.engine.step()
        self.assertFalse(self.engine.step())
        with closing(self.engine.db()) as connection:
            workspace, status = connection.execute("SELECT workspace,status FROM missions").fetchone()
        self.assertEqual(Path(workspace).name, mission + "-retry")
        self.assertEqual(status, "interrupted")
        self.assertEqual(self.engine.observed_improvements()[0]["retries"], 1)

    def test_owner_mission_takes_priority_over_automatic_backlog(self):
        owner = self.engine.submit("Owner mission")
        automatic = self.engine.observe_improvement("btc:flat:v1", "fixture", {"btc_candle_intelligence.py"})
        with patch.object(self.engine, "run", return_value=("completed", "fixture")) as run:
            self.assertTrue(self.engine.step())
            self.assertTrue(self.engine.step())
        self.assertEqual([call.args[0]["id"] for call in run.call_args_list], [owner, automatic])
