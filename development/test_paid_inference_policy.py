"""No-paid regression tests. Import a source-only app copy with isolated state."""
from contextlib import ExitStack
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class PaidInferencePolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.resources = ExitStack()
        cls.addClassCleanup(cls.resources.close)
        root = Path(cls.resources.enter_context(tempfile.TemporaryDirectory()))
        for item in (*ROOT.glob("*.py"), ROOT / "AGENTS.md"):
            shutil.copyfile(item, root / item.name)
        cls.resources.enter_context(patch.dict(os.environ, {
            "JARVIS_LOCAL_ONLY": "1", "JARVIS_LOCAL_STATE": ".test-state",
            "OPENAI_API_KEY": "test-placeholder-not-a-credential",
            "JARVIS_BTC_OPENAI_ENABLED": "1",
        }))
        spec = importlib.util.spec_from_file_location("jarvis_isolated_policy_app", root / "app.py")
        cls.app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.app)
        cls.client = cls.app.app.test_client()
        cls.headers = {"X-Jarvis-Token": cls.app.TOKEN}

    def test_gateway_blocks_even_when_paid_key_is_present(self):
        with patch.object(self.app, "LOCAL_ONLY", False), patch("socket.socket.connect") as network:
            for web in (False, True):
                with self.assertRaises(self.app.PaidInferenceDisabled):
                    self.app.model_request(instructions="fixture", payload=[], web=web)
            network.assert_not_called()

    def test_legacy_and_btc_chat_pause_without_a_network_call(self):
        with patch.object(self.app, "LOCAL_ONLY", False), patch("socket.socket.connect") as network:
            for payload in ({"message": "Write a creative poem"},
                            {"message": "Explain the market", "scope": "btc_research"}):
                response = self.client.post("/chat", json=payload, headers=self.headers,
                                            base_url="http://127.0.0.1:8765")
                self.assertEqual(response.status_code, 503)
                self.assertIn("Separately billed AI inference is disabled", response.json["error"])
            network.assert_not_called()

    def test_nifty_can_still_respond_with_missing_local_evidence(self):
        with patch.object(self.app, "LOCAL_ONLY", False),              patch.object(self.app.INDEX_OPTIONS, "snapshot", return_value=None),              patch("socket.socket.connect") as network:
            response = self.client.post("/chat", json={"message":"test", "scope":"index_research"},
                                        headers=self.headers, base_url="http://127.0.0.1:8765")
            self.assertEqual(response.status_code, 200)
            self.assertIn("No verified option chain", response.json["text"])
            network.assert_not_called()

    def test_separate_plan_connector_route_is_preserved(self):
        with patch.object(Path, "is_file", return_value=True),              patch.object(self.app.subprocess, "run") as child:
            child.return_value.returncode = 0
            child.return_value.stdout = json.dumps({"answer":"fixture"})
            response = self.client.post("/dashboard/plan-project", json={"action":"history"},
                                        headers=self.headers, base_url="http://127.0.0.1:8765")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["answer"], "fixture")
            args = child.call_args
            self.assertTrue(args.args[0][-1].endswith("/.jarvis/native_plan_bridge.py"))
            self.assertNotIn("OPENAI_API_KEY", args.kwargs["env"])

    def test_supervisor_ignores_stale_opt_in_and_explicit_opt_in(self):
        import btc_worker_supervisor as supervisor

        class BuildObserved(Exception):
            pass

        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "specialists.db"
            db.touch()
            for explicit in (None, True):
                with patch.object(supervisor, "build_commands", side_effect=BuildObserved) as commands:
                    with self.assertRaises(BuildObserved):
                        supervisor.run(db, openai_enabled=explicit)
                    self.assertIs(commands.call_args.kwargs["openai_enabled"], False)

    def test_explicit_correction_saves_locally_and_retrieves_without_bridge(self):
        from unittest.mock import Mock
        brain = Mock()
        brain.remember_correction.return_value = {"revision":1,"allow_context":False}
        brain.corrections_for.return_value = [{"topic":"paper fixture","correction":"use our fixture"}]
        base = "http://127.0.0.1:8765"
        path = "/dashboard/plan-project"
        payload = {"action":"remember_correction", "topic":"paper fixture", "correction":"use our fixture"}
        with patch.object(self.app, "BRAIN", brain), patch.object(self.app.subprocess, "run") as bridge:
            self.assertEqual(self.client.post(path,json=payload,base_url=base).status_code,403)
            reply=self.client.post(path,json=payload,headers=self.headers,base_url=base)
            self.assertEqual(reply.status_code,200)
            self.assertEqual(reply.json["revision"]["allow_context"],False)
            brain.remember_correction.assert_called_once_with("agents","paper fixture","use our fixture",False)
            got=self.client.post(path,json={"action":"recall_corrections","topic":"paper fixture"},
                                 headers=self.headers,base_url=base)
            self.assertEqual(got.json["corrections"][0]["correction"],"use our fixture")
            bridge.assert_not_called()
