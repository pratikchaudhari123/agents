import unittest
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import patch

from btc_worker_supervisor import build_commands, next_restart_delay, run


class BtcSupervisorTests(unittest.TestCase):
    def test_commands_keep_one_agent_paper_only_and_no_paid_ai_worker(self):
        commands = build_commands("/workspace", "/workspace/.jarvis/specialists.db", 123,
                                  "/usr/bin/python3", "/workspace/.jarvis/ml/bin/python")
        self.assertEqual(set(commands), {"market_stream", "minute_candles", "paper_learning"})
        self.assertEqual(commands["market_stream"], ["/usr/bin/python3", "/workspace/btc_market_stream.py",
            "--database", "/workspace/.jarvis/specialists.db"])
        self.assertEqual(commands["minute_candles"][-2:], ["--follow", "123"])
        self.assertEqual(commands["paper_learning"][-2:], ["--follow", "123"])
        self.assertFalse(any("btc_ai.py" in arg for command in commands.values() for arg in command))
        self.assertTrue(all(Path(command[1]).is_absolute() for command in commands.values()))

    def test_openai_worker_is_explicit_opt_in_and_reuses_supervised_learner(self):
        commands = build_commands("/workspace", "/workspace/.jarvis/specialists.db", 123,
            "/usr/bin/python3", "/workspace/.jarvis/ml/bin/python", openai_enabled=True,
            app_python="/workspace/.jarvis/app-env/bin/python")
        self.assertIn("openai_research", commands)
        self.assertEqual(commands["openai_research"], [
            "/workspace/.jarvis/app-env/bin/python", "/workspace/btc_ai.py",
            "--follow", "123", "--external-learning-supervisor"])

    def test_restart_backoff_is_bounded(self):
        self.assertEqual(next_restart_delay(1), 2)
        self.assertEqual(next_restart_delay(2), 4)
        self.assertEqual(next_restart_delay(150), 300)
        self.assertEqual(next_restart_delay(300), 300)

    def test_supervisor_restarts_exited_children_with_bounded_backoff(self):
        class StopAfterThreeWaits:
            def __init__(self):
                self.waits = 0

            def is_set(self):
                return self.waits >= 3

            def wait(self, _):
                self.waits += 1

        class FakeProcess:
            def __init__(self, index):
                self.returncode = 1 if index <= 3 else None

            def poll(self):
                return self.returncode

            def send_signal(self, _):
                self.returncode = 0

            def wait(self, timeout=None):
                self.returncode = 0
                return self.returncode

            def terminate(self):
                self.returncode = 0

            def kill(self):
                self.returncode = -9

        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "specialists.db"
            sqlite3.connect(database).close()
            clock = iter((0.0, 1.0, 3.0))
            stop = StopAfterThreeWaits()
            spawned = []
            def spawn(command, **_):
                spawned.append(command)
                return FakeProcess(len(spawned))

            with patch("btc_worker_supervisor._monitoring_enabled", return_value=True), \
                    patch("btc_worker_supervisor._health") as health, \
                    patch("btc_worker_supervisor.time.monotonic", side_effect=lambda: next(clock)):
                run(database, root=folder, system_python="/python", ml_python="/ml-python",
                    openai_enabled=False,
                    stop=stop, popen=spawn, sleep_seconds=0)
            self.assertEqual(len(spawned), 6)
            self.assertEqual(health.call_args_list[-1].args[1], "stopped")
            self.assertEqual(health.call_args_list[-1].args[3],
                             {"market_stream":1,"minute_candles":1,"paper_learning":1})


if __name__ == "__main__":
    unittest.main()
