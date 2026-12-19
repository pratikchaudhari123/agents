from contextlib import closing
import unittest
from pathlib import Path
import plistlib
import sqlite3
import tempfile
from unittest.mock import patch

from btc_worker_supervisor import _health, build_commands, next_restart_delay, run
from specialists import BtcSpecialist


class BtcSupervisorTests(unittest.TestCase):
    def test_launch_agent_enables_lossless_market_retry_on_sqlite_busy(self):
        path = Path(__file__).resolve().parents[1] / "launchd/com.krishna.jarvej-btc.plist"
        with path.open("rb") as source:
            environment = plistlib.load(source)["EnvironmentVariables"]
        self.assertEqual(environment["JARVIS_BTC_MARKET_BUSY_RETRY_ENABLED"], "1")

    def test_dashboard_specialist_does_not_launch_duplicate_market_workers(self):
        with tempfile.TemporaryDirectory() as folder:
            specialist = BtcSpecialist(Path(folder) / "specialists.db", Path(folder), market_enabled=True)
            with closing(specialist.db()) as connection, connection:
                connection.execute("INSERT INTO btc_specialist(id,state,projects,monitoring,generation,updated) "
                                   "VALUES(1,'queued','[]',1,0,0)")
            with patch("specialists.threading.Thread") as thread:
                specialist.start(start_market_workers=False)
            self.assertEqual(thread.call_count, 1)
            self.assertEqual(thread.call_args.kwargs["name"], "btc-specialist")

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

    def test_openai_interpreter_keeps_virtualenv_symlink_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env_python = root / ".jarvis/app-env/bin/python"
            env_python.parent.mkdir(parents=True)
            env_python.symlink_to("/usr/bin/python3")
            commands = build_commands(root, root / ".jarvis/specialists.db", 123,
                "/usr/bin/python3", "/ml-python", openai_enabled=True)
            self.assertEqual(commands["openai_research"][0], str(root.resolve() / ".jarvis/app-env/bin/python"))

    def test_restart_backoff_is_bounded(self):
        self.assertEqual(next_restart_delay(1), 2)
        self.assertEqual(next_restart_delay(2), 4)
        self.assertEqual(next_restart_delay(150), 300)
        self.assertEqual(next_restart_delay(300), 300)

    def test_database_busy_health_writes_are_bounded_and_nonfatal(self):
        with patch("btc_worker_supervisor.sqlite3.connect", side_effect=sqlite3.OperationalError("database is locked")), \
                patch("btc_worker_supervisor.time.sleep") as sleep:
            result = _health("/busy.db", "running", {}, {}, "")
        self.assertFalse(result)
        self.assertEqual(sleep.call_count, 2)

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
            clock = [0.0]
            def monotonic():
                clock[0] += 1.0
                return clock[0]
            stop = StopAfterThreeWaits()
            spawned = []
            def spawn(command, **_):
                spawned.append(command)
                return FakeProcess(len(spawned))

            with patch("btc_worker_supervisor._monitoring_enabled", return_value=True), \
                    patch("btc_worker_supervisor._health") as health, \
                    patch("btc_worker_supervisor.time.monotonic", side_effect=monotonic):
                run(database, root=folder, system_python="/python", ml_python="/ml-python",
                    openai_enabled=False,
                    stop=stop, popen=spawn, sleep_seconds=0)
            self.assertEqual(len(spawned), 6)
            self.assertEqual(health.call_args_list[-1].args[1], "stopped")
            self.assertEqual(health.call_args_list[-1].args[3],
                             {"market_stream":1,"minute_candles":1,"paper_learning":1})
            self.assertIsNone(health.call_args_list[-1].args[4])


if __name__ == "__main__":
    unittest.main()
