"""No-provider-cost checks. No real Codex action is launched."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from codex_missions import CODEX_CHATGPT_CONFIG, CODEX_CHATGPT_REQUIRED, CodexMissions


class CodexAuthPolicyTest(unittest.TestCase):
    def test_exact_chatgpt_label_with_same_env_and_deadline(self):
        env = {"HOME": "/test/home", "CODEX_HOME": "/test/auth"}
        with patch("codex_missions.subprocess.run", return_value=subprocess.CompletedProcess(
                [], 0, "", "non-sensitive warning\nLogged in using ChatGPT\n")) as process:
            self.assertTrue(CodexMissions.chatgpt_login_verified("/test/codex", env, "/test"))
            process.assert_called_once_with(
                ["/test/codex", "-c", CODEX_CHATGPT_CONFIG, "login", "status"],
                cwd="/test", env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=5, check=False)

    def test_key_ambiguous_expired_and_unrecognized_sessions_fail_closed(self):
        states = [(0, "Logged in using an API key"), (1, "Logged in using ChatGPT"),
                  (0, "Welcome, ChatGPT"), (0, "Logged in using ChatGPT\nLogged in using an API key")]
        for returncode, output in states:
            with self.subTest(output=output), patch("codex_missions.subprocess.run",
                    return_value=subprocess.CompletedProcess([], returncode, output, "")):
                self.assertFalse(CodexMissions.chatgpt_login_verified("/test/codex", {}, "/test"))

    def test_missing_cli_and_timeout_fail_without_output(self):
        with patch("codex_missions.subprocess.run", side_effect=subprocess.TimeoutExpired(["codex"], 5)) as run:
            self.assertFalse(CodexMissions.chatgpt_login_verified(None, {}, "/test"))
            run.assert_not_called()
            self.assertFalse(CodexMissions.chatgpt_login_verified("/test/codex", {}, "/test"))
            run.assert_called_once()

    def test_blocked_run_saves_only_safe_reason_and_never_launches_or_reads_brain(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            engine = CodexMissions(root, root, lambda _: self.fail("Brain was read"))
            with patch("codex_missions.shutil.which", return_value="/test/codex"),                     patch.object(engine, "chatgpt_login_verified", return_value=False),                     patch.object(engine, "snapshot") as snapshot,                     patch("codex_missions.subprocess.Popen") as popen:
                mission = engine.submit("fixture")
                self.assertTrue(engine.step())
                snapshot.assert_not_called()
                popen.assert_not_called()
                self.assertEqual(engine.list()[0]["status"], "blocked")
                self.assertEqual(engine.progress(mission)[0]["detail"], CODEX_CHATGPT_REQUIRED)

    def test_approved_auth_uses_same_env_and_executable_when_starting(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            engine = CodexMissions(root, root, lambda _: [])
            env = {"HOME": "/test", "CODEX_HOME": "/same-auth"}
            with patch("codex_missions.shutil.which", return_value="/test/codex"),                     patch.object(engine, "environment", return_value=env),                     patch.object(engine, "chatgpt_login_verified", return_value=True) as verify,                     patch.object(engine, "snapshot"),                     patch("codex_missions.subprocess.Popen", side_effect=OSError("fixture stop")) as popen:
                engine.submit("fixture")
                self.assertTrue(engine.step())
                verify.assert_called_once_with("/test/codex", env, root)
                self.assertEqual(popen.call_args.args[0][0], "/test/codex")
                self.assertIn(CODEX_CHATGPT_CONFIG, popen.call_args.args[0])
                self.assertIn('model_provider="openai"', popen.call_args.args[0])
                self.assertIs(popen.call_args.kwargs["env"], env)
