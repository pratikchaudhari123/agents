"""Exercise the shared HTTP flow against temporary projects and a mock connector."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".jarvis"))
import shared_webhook as webhook


class MockConnector:
    class ConnectionError(Exception):
        pass

    def ask(self, prompt, _model):
        if "simulate quota" in prompt:
            raise self.ConnectionError("OpenAI returned HTTP 429.")
        if "coding patch author" in prompt:
            return json.dumps({"summary": "Change sample", "edits": [
                {"path": "sample.py", "old": "value = 1\n", "new": "value = 2\n"}]})
        return "Mock response"


class SharedWebhookTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        base = Path(self.scratch.name)
        old_roots, old_state = webhook.ROOTS, webhook.coder.STATE
        self.addCleanup(setattr, webhook, "ROOTS", old_roots)
        self.addCleanup(setattr, webhook.coder, "STATE", old_state)
        webhook.ROOTS = {project: base / project for project in ("agents", "sandbox")}
        webhook.coder.STATE = base / "queue"
        for root in webhook.ROOTS.values():
            root.mkdir()
            (root / "sample.py").write_text("value = 1\n")
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "add", "sample.py"], check=True)
        webhook.coder.init()
        with webhook.connection() as db:
            db.execute("INSERT INTO jobs VALUES ('legacy',0,'review','{}','{}')")
        webhook.initialize()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), webhook.handler("test-auth"))
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, project="agents", authenticated=True):
        headers = {"Content-Type": "application/json", "X-Jarvis-Project": project}
        if authenticated:
            headers["Authorization"] = "Bearer test-auth"
        request = Request("http://127.0.0.1:" + str(self.server.server_port) + path,
                          data=None if body is None else json.dumps(body).encode(), headers=headers)
        try:
            response = urlopen(request)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def test_auth_allowlist_duplicate_and_history(self):
        self.assertTrue(self.request("/health", authenticated=False)[1]["paper_only"])
        job = {"mode": "chat", "task": "Hello"}
        self.assertEqual(self.request("/v1/jobs", job, authenticated=False)[0], 401)
        self.assertEqual(self.request("/v1/jobs", job, project="other")[0], 403)
        self.assertEqual(self.request("/v1/jobs", {"mode": "chat", "task": "a" * 8200})[0], 413)
        jobs = []
        for project in ("agents", "sandbox"):
            code, submitted = self.request("/v1/jobs", job, project)
            self.assertEqual(code, 202)
            self.assertEqual(submitted, self.request("/v1/jobs", job, project)[1])
            self.assertTrue(webhook.run_next(MockConnector()))
            path = "/v1/jobs/" + submitted["id"]
            self.assertEqual(self.request(path, project=project)[1]["answer"], "Mock response")
            jobs.append(path)
        self.assertNotEqual(*jobs)
        self.assertEqual(self.request(jobs[0], project="sandbox")[0], 404)
        with webhook.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM jobs WHERE id='legacy'").fetchone()[0], "review")

    def test_provider_proof_is_project_scoped_and_requires_auth(self):
        self.assertEqual(self.request('/v1/provider', authenticated=False)[0], 401)
        status, body = self.request('/v1/provider')
        self.assertEqual(status, 200)
        self.assertIsNone(body['last_verified_request'])
        self.assertFalse(body['separately_billed_api'])

    def test_mission_policy_on_existing_http_queue(self):
        from unittest.mock import Mock
        job = {"mode": "mission", "task": "Check local health", "run_id": "a"*32}
        self.assertEqual(self.request("/v1/jobs", job, project="sandbox")[0], 400)
        self.assertEqual(self.request("/v1/jobs", {**job, "files":["sample.py"]})[0], 400)
        ok, submitted = self.request("/v1/jobs", job)
        self.assertEqual(ok, 202)
        ident = submitted["id"]
        self.assertEqual(self.request("/v1/jobs", job)[1]["id"],ident)
        self.assertEqual(self.request("/v1/jobs", {**job, "task":"Another mission"})[0],409)
        mock = MockConnector()
        mock.ask = Mock(return_value=json.dumps({"steps":[{"id":"a","tool":"local_health","after":[]}],"needs_owner":False}))
        with patch("mission_layer.run_read",return_value=("verified","6/6 checks passed")) as adapter, patch(
                "mission_layer.remember_mission",return_value="saved"):
            self.assertTrue(webhook.run_next(mock))
        path = "/v1/jobs/" + ident
        result = self.request(path)[1]
        self.assertEqual(result["mission"]["status"],"verified")
        self.assertEqual(result["mission"]["local_receipt"],"saved")
        mock.ask.assert_called_once()
        adapter.assert_called_once_with("local_health")
        self.assertEqual(result["usage"]["requests"],1)
        self.assertEqual(self.request(path+"/apply",{"approval":"APPLY "+ident})[0],409)
        self.assertEqual(self.request(path+"/retry",{})[0],400)

    def test_mission_continuation_uses_typed_scoped_receipt_only(self):
        from unittest.mock import Mock
        job={"mode":"mission","task":"prior private task text","files":[]}
        _, original=self.request("/v1/jobs",job)
        ident=original["id"]
        follow={"mode":"mission","task":"Continue mission "+ident+": Check remaining evidence",
                "files":[],"run_id":"c"*32}
        self.assertEqual(self.request("/v1/jobs",follow)[0],409)
        mock=MockConnector()
        mock.ask=Mock(return_value=json.dumps({"steps":[{"id":"a","tool":"mission_history","after":[]}],"needs_owner":False}))
        with patch("mission_layer.run_read",return_value=("verified","prior private tool text")), patch(
                "mission_layer.remember_mission",return_value="saved"):
            self.assertTrue(webhook.run_next(mock))
            code, linked=self.request("/v1/jobs",follow)
            self.assertEqual(code,202)
            self.assertEqual(self.request("/v1/jobs",follow)[1]["id"],linked["id"])
            self.assertEqual(self.request("/v1/jobs",follow,project="sandbox")[0],400)
            self.assertTrue(webhook.run_next(mock))
        prompt=mock.ask.call_args.args[0]
        self.assertNotIn("prior private",prompt)
        self.assertEqual(json.loads(prompt.split("\n",1)[1])["previous_mission_receipt"],
                         {"job":ident,"status":"verified","steps":[{"tool":"mission_history","status":"verified"}]})
        actual=self.request("/v1/jobs/"+linked["id"])[1]
        self.assertEqual(actual["mission"]["previous_mission"],ident)
        self.assertEqual(actual["usage"]["requests"],1)
        self.assertEqual(self.request("/v1/jobs",{**follow,"task":"Continue mission 0: broken link"})[0],400)

    def test_mission_refuses_new_work_when_paused_and_requires_completed_mission(self):
        _, legacy=self.request("/v1/jobs",{"mode":"chat","task":"ordinary chat"})
        self.assertTrue(webhook.run_next(MockConnector()))
        req={"mode":"mission","task":"Check records","previous":legacy["id"]}
        self.assertEqual(self.request("/v1/jobs",req)[0],409)
        pause=webhook.ROOTS["agents"]/".jarvis/intelligence.pause"
        pause.parent.mkdir()
        pause.touch()
        self.assertEqual(self.request("/v1/jobs",{"mode":"mission","task":"Check records"})[0],409)
        self.assertEqual(self.request("/v1/jobs",{"mode":"chat","task":"Ordinary chat remains usable"})[0],202)

    def test_review_requires_verification_and_exact_approval(self):
        path = "/v1/jobs/" + self.request("/v1/jobs", {
            "mode": "propose", "task": "Change sample value", "files": ["sample.py"],
        }, "sandbox")[1]["id"]
        self.assertTrue(webhook.run_next(MockConnector()))
        approval = "APPLY " + path.rsplit("/", 1)[1]
        self.assertIn("+value = 2", self.request(path, project="sandbox")[1]["patch"])
        self.assertEqual(self.request(path + "/apply", {"approval": approval}, "sandbox")[0], 409)
        self.assertTrue(self.request(path + "/check", {}, "sandbox")[1]["checked"])
        self.assertEqual(self.request(path + "/apply", {"approval": "yes"}, "sandbox")[0], 403)
        self.assertEqual(self.request(path + "/apply", {"approval": approval}, "sandbox")[1]["state"], "applied")
        self.assertEqual((webhook.ROOTS["sandbox"] / "sample.py").read_text(), "value = 2\n")
        self.assertEqual((webhook.ROOTS["agents"] / "sample.py").read_text(), "value = 1\n")

    def test_path_size_staleness_and_provider_error(self):
        req = {"mode": "investigate", "task": "Read source", "files": ["../agents/sample.py"]}
        self.assertEqual(self.request("/v1/jobs", req)[0], 400)
        req["files"] = ["sample.py"]
        job = self.request("/v1/jobs", req)[1]
        (webhook.ROOTS["agents"] / "sample.py").write_text("value = 3\n")
        webhook.run_next(MockConnector())
        self.assertIn("changed after submission", self.request("/v1/jobs/" + job["id"])[1]["error"])
        job = self.request("/v1/jobs", {"mode": "chat", "task": "simulate quota"})[1]
        webhook.run_next(MockConnector())
        failure = self.request("/v1/jobs/" + job["id"])[1]
        self.assertEqual(failure["state"], "failed")
        self.assertIn("429", failure["error"])
        path = "/v1/jobs/" + job["id"] + "/retry"
        self.assertEqual(self.request(path, {})[0], 409)

    def test_retry_stops_after_identical_transient_failure(self):
        class Offline(MockConnector):
            def ask(self, prompt, model):
                raise self.ConnectionError("OpenAI connection unavailable.")

        job = self.request("/v1/jobs", {"mode": "chat", "task": "Test reconnect"})[1]
        webhook.run_next(Offline())
        path = "/v1/jobs/" + job["id"] + "/retry"
        status, retried = self.request(path, {})
        self.assertEqual(status, 202)
        self.assertEqual(self.request(path, {})[1]["id"], retried["id"])
        webhook.run_next(Offline())
        self.assertEqual(self.request("/v1/jobs/" + retried["id"] + "/retry", {})[0], 409)


    def test_retry_budget_and_direct_submission_bypass(self):
        class Unavailable(MockConnector):
            def __init__(self, status):
                self.status = status

            def ask(self, prompt, model):
                raise self.ConnectionError(f"OpenAI returned HTTP {self.status}.")

        data = {"mode": "chat", "task": "Test retry budget"}
        job = self.request("/v1/jobs", data)[1]
        self.assertEqual(self.request("/v1/jobs", {**data, "retry": job["id"]})[0], 400)
        for status in (502, 503):
            webhook.run_next(Unavailable(status))
            code, job = self.request("/v1/jobs/" + job["id"] + "/retry", {})
            self.assertEqual(code, 202)
        webhook.run_next(Unavailable(504))
        self.assertEqual(self.request("/v1/jobs/" + job["id"] + "/retry", {})[0], 409)

    def test_authentication_failure_is_terminal(self):
        class Expired(MockConnector):
            def ask(self, prompt, model):
                raise self.ConnectionError("Session expired. Run login.")

        job = self.request("/v1/jobs", {"mode": "chat", "task": "Test expired session"})[1]
        webhook.run_next(Expired())
        self.assertEqual(self.request("/v1/jobs/" + job["id"] + "/retry", {})[0], 409)


    def test_local_evidence_access_and_no_job_creation(self):
        data = {"query": "known topic", "offset": 0}
        with patch.object(webhook, "local_recall", return_value={"sources": [{"title": "Known thread"}], "model_requests": 0}) as recall:
            self.assertEqual(self.request("/v1/recall", data, authenticated=False)[0], 401)
            self.assertEqual(self.request("/v1/recall", data, project="sandbox")[1]["sources"][0]["title"], "Known thread")
            self.assertEqual(self.request("/v1/recall", data)[1]["model_requests"], 0)
            self.assertEqual(recall.call_count, 2)
        for project in ("agents", "sandbox"):
            code, result = self.request("/v1/inspect", {"files": ["sample.py:1-1"]}, project)
            self.assertEqual(code, 200)
            self.assertEqual(result["sources"][0]["text"], "value = 1\n")
            self.assertEqual(result["sources"][0]["sha"], webhook.hashlib.sha256(b"value = 1\n").hexdigest())
            self.assertEqual(result["model_requests"], 0)
        with webhook.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM shared_jobs").fetchone()[0], 0)

    def test_project_context_uses_older_persisted_turns(self):
        class Recorder(MockConnector):
            def ask(self, prompt, model):
                self.packet = json.loads(prompt.split("\n", 1)[1])
                return "Verified fixture response"

        connector = Recorder()
        for project in ("agents", "sandbox"):
            previous = None
            for number in range(6):
                task = {"mode": "chat", "task": f"Project detail {number}"}
                if previous:
                    task["previous"] = previous
                _, job = self.request("/v1/jobs", task, project)
                webhook.run_next(connector)
                previous = job["id"]
            self.assertEqual([x["user"] for x in connector.packet["previous"]],
                             [f"Project detail {n}" for n in range(1, 5)])
            status, saved = self.request("/v1/jobs/" + previous, project=project)
            self.assertEqual((status, saved["state"]), (200, "completed"))
            other = "sandbox" if project == "agents" else "agents"
            self.assertEqual(self.request("/v1/jobs/" + previous, project=other)[0], 404)


    def test_project_history_and_rejection_remain_project_scoped(self):
        data = {"mode": "propose", "task": "Review sample", "files": ["sample.py"]}
        _, job = self.request("/v1/jobs", data, "sandbox")
        self.assertEqual(self.request("/v1/jobs", authenticated=False)[0], 401)
        self.assertEqual(self.request("/v1/jobs")[1]["jobs"], [])
        summary = self.request("/v1/jobs", project="sandbox")[1]["jobs"][0]
        self.assertEqual((summary["id"], summary["task"], summary["state"]),
                         (job["id"], "Review sample", "queued"))
        self.assertNotIn("result", summary)
        webhook.run_next(MockConnector())
        path = "/v1/jobs/" + job["id"]
        self.assertEqual(self.request(path + "/reject", {})[0], 404)
        self.assertEqual(self.request(path + "/reject", {}, "sandbox")[1]["state"], "rejected")
        self.assertEqual(self.request(path + "/apply", {"approval": "APPLY " + job["id"]}, "sandbox")[0], 409)
        self.assertEqual((webhook.ROOTS["sandbox"] / "sample.py").read_text(), "value = 1\n")



if __name__ == "__main__":
    unittest.main()
