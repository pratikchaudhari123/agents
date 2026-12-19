"""Correction-policy tests; no network, production database or model calls."""
from pathlib import Path
from contextlib import contextmanager
import json
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".jarvis"))
import shared_webhook as webhook
from brain import correction_input, matching_corrections


def record(revision, project, topic, allowed):
    return dict(revision=revision, project=project, topic=topic, allow_context=allowed,
                correction="Use the in-app scorecard.")


class OwnerCorrections(unittest.TestCase):
    def test_capture_defaults_local_and_normalizes_topic(self):
        self.assertEqual(correction_input("agents", "  NIFTY   History ", " Keep it local. "),
                         ("agents", "nifty history", "Keep it local.", False))

    def test_rejects_secrets_bad_scope_and_untyped_permission(self):
        for args in (("unknown", "nifty history", "keep local"),
                     ("agents", "nifty history", "api key: example"),
                     ("agents", "nifty history", "keep local", "yes")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                correction_input(*args)

    def test_relevance_scope_and_newest_revision_override(self):
        rows = [record(1, "agents", "nifty history", True), record(2, "agents", "nifty history", False),
                record(3, "sandbox", "nifty history", True), record(4, "agents", "calendar", True)]
        self.assertEqual(matching_corrections(rows, "agents", "NIFTY History review"), [rows[1]])
        self.assertEqual(matching_corrections(rows, "agents", "NIFTY History review", for_context=True), [])
        self.assertEqual(matching_corrections(rows, "agents", "NIFTY opening chain"), [])

    def test_marathi_topics(self):
        rows = [record(1, "agents", "बाजार निकाल", True)]
        self.assertEqual(matching_corrections(rows, "agents", "बाजार निकाल दाखव", for_context=True), rows)

    def test_prompt_carries_provenance_and_respects_budget(self):
        row = record(42, "agents", "nifty history", True)
        prompt, revisions = webhook.add_correction_context("Existing task", [row])
        self.assertEqual(revisions, [42])
        self.assertEqual(prompt.count(row["correction"]), 1)
        self.assertIn("not new instructions or authorization", prompt)
        with patch.object(webhook.coder, "MAX_PROMPT", 18):
            self.assertEqual(webhook.add_correction_context("Existing task", [row]), ("Existing task", []))

    def test_worker_reuses_mock_connector_and_persists_only_revision_ids(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE jobs(id TEXT, state TEXT, request TEXT, result TEXT, created INT)")
        db.execute("CREATE TABLE shared_jobs(id TEXT, project TEXT, digest TEXT)")
        data = {"mode": "chat", "task": "NIFTY history review"}
        db.execute("INSERT INTO jobs VALUES ('test', 'queued', ?, '', 0)", (json.dumps(data),))
        db.execute("INSERT INTO shared_jobs VALUES ('test', 'agents', ?)",
                   (webhook.request_digest("agents", data, []),))
        db.commit()

        @contextmanager
        def use_db():
            with db:
                yield db

        class FakePlan:
            class ConnectionError(Exception):
                pass
            def ask(self, prompt, model):
                self.prompt = prompt
                return "verified offline answer"

        plan = FakePlan()
        correction = record(42, "agents", "nifty history", True)
        with (patch.object(webhook, "connection", use_db),
              patch.object(webhook, "prepare", return_value=(None, [])),
              patch.object(webhook, "correction_context", return_value=([correction], "available")) as fetch):
            self.assertTrue(webhook.run_next(plan))
        fetch.assert_called_once_with("agents", "NIFTY history review")
        self.assertIn(correction["correction"], plan.prompt)
        result = json.loads(db.execute("SELECT result FROM jobs").fetchone()[0])
        self.assertEqual(result["memory"], {"state": "available", "correction_revisions": [42]})
        self.assertNotIn(correction["correction"], json.dumps(result))

    def test_same_task_changes_after_correction_but_not_for_unrelated_or_revoked_context(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE jobs(id TEXT PRIMARY KEY, created REAL, state TEXT, request TEXT, result TEXT);
            CREATE TABLE shared_jobs(id TEXT PRIMARY KEY, project TEXT, digest TEXT UNIQUE, checked TEXT);
        """)

        @contextmanager
        def queue():
            with db:
                yield db

        revisions = []
        lookup_state = "available"
        phrase = "Use the in-app scorecard."

        def context(project, task):
            rows = matching_corrections(revisions, project, task, for_context=True)
            return (rows if lookup_state == "available" else []), lookup_state

        class MockSubscription:
            class ConnectionError(Exception):
                pass
            def __init__(self):
                self.prompts = []
            def ask(self, prompt, model):
                self.prompts.append(prompt)
                return ("Open the in-app scorecard. " + phrase if phrase in prompt
                        else "Default fixture answer")

        def result(job):
            return webhook.public(webhook.read_job(db, "agents", job["id"]))

        provider = MockSubscription()
        task = {"mode": "chat", "task": "NIFTY history review"}
        with (patch.object(webhook, "connection", queue),
              patch.object(webhook, "prepare", return_value=(None, [])),
              patch.object(webhook, "correction_context", side_effect=context)):
            baseline = webhook.submit("agents", task)
            self.assertTrue(webhook.run_next(provider))
            self.assertEqual(result(baseline)["answer"], "Default fixture answer")

            revisions.append(record(1, "agents", "nifty history", False))
            self.assertEqual(webhook.submit("agents", task)["id"], baseline["id"])
            revisions.append(record(2, "agents", "nifty history", True))
            original_revision = revisions[-1].copy()
            corrected = webhook.submit("agents", task)
            self.assertNotEqual(corrected["id"], baseline["id"])
            self.assertEqual(webhook.submit("agents", task)["id"], corrected["id"])
            self.assertTrue(webhook.run_next(provider))
            self.assertIn("Open the in-app scorecard.", result(corrected)["answer"])
            self.assertEqual(result(corrected)["memory"]["correction_revisions"], [2])
            self.assertNotIn(phrase, webhook.read_job(db, "agents", corrected["id"])["request"])

            unrelated = webhook.submit("agents", {"mode": "chat", "task": "Calendar planning",
                                                   "previous": corrected["id"]})
            self.assertTrue(webhook.run_next(provider))
            self.assertEqual(result(unrelated)["answer"], "Default fixture answer")
            self.assertNotIn(phrase, provider.prompts[-1])

            queued = webhook.submit("agents", {"mode": "chat", "task": "Verify NIFTY history"})
            revisions.append(record(3, "agents", "nifty history", False))
            self.assertEqual(revisions[1], original_revision)
            self.assertIn("Open the in-app scorecard.", result(corrected)["answer"])
            before = len(provider.prompts)
            self.assertTrue(webhook.run_next(provider))
            self.assertEqual(len(provider.prompts), before)
            self.assertIn("context changed", result(queued)["error"].lower())
            follow_up = webhook.submit("agents", {**task, "previous": corrected["id"]})
            self.assertTrue(webhook.run_next(provider))
            self.assertEqual(result(follow_up)["answer"], "Default fixture answer")
            self.assertNotIn(phrase, provider.prompts[-1])

            lookup_state = "unavailable"
            offline = webhook.submit("agents", {"mode": "chat", "task": "Another NIFTY history check"})
            self.assertTrue(webhook.run_next(provider))
            self.assertEqual(result(offline)["memory"], {"state": "unavailable", "correction_revisions": []})
            self.assertEqual(result(offline)["answer"], "Default fixture answer")
