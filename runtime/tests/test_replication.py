import json
import unittest

from app.runtime import outbox
from app.runtime.store import Store


class BoardEvents(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.issue = dict(id="kapsulate-42", status="open", priority=3, title="Investigate",
                          assignee="Ada", labels=["one", "two"], updated_at="yesterday")
        self.seq = 0

    def write(self, op="update", **extra):
        self.seq += 1
        self.store.ingest({}, [dict(op=op, seq=self.seq, issue_id=self.issue["id"], issue=self.issue, **extra)])

    def patches(self):
        _, req = outbox.batch(self.store.db)
        events = req.batch.events
        self.store.db.execute("DELETE FROM event_outbox")
        return {ev.kind: json.loads(ev.patch_json) for ev in events if ev.patch_json}

    def test_semantic_deltas_including_simultaneous_and_cleared_fields(self):
        self.write("create")
        created = self.patches()["task.created"]
        self.assertEqual(self.issue, {k: created[k] for k in self.issue})
        self.issue.update(labels=["two", "three"])
        self.write()
        self.assertEqual({"task.labeled": {"removed": ["one"], "added": ["three"]}}, self.patches())
        self.issue.update(priority=1, status="in_progress", updated_at="today")
        del self.issue["assignee"]
        self.write()
        self.assertEqual({"task.transitioned": {"from": "open", "to": "in_progress", "updated_at": "today"},
                          "task.assigned": {"assignee": None}, "task.changed": {"priority": 1}}, self.patches())
        self.write("comment", comment={"id": "1", "author": "user", "text": "hello"})
        self.assertEqual(self.patches()["task.commented"]["comment"]["text"], "hello")
        self.write("delete")
        self.assertEqual({"task.deleted": {}}, self.patches())

    def test_binary_question_only_exposes_choices_while_open(self):
        self.issue.update(issue_type="question", metadata=dict(question_text="Publish?",
                          question_options=["Yes", "No"], private="secret"))
        self.write("create")
        created = self.patches()["task.created"]
        self.assertNotIn("metadata", created)
        self.assertEqual("Publish?", created["question_text"])
        self.assertEqual(["Yes", "No"], created["question_options"])
        self.assertRegex(created["question_version"], "^[a-f0-9]{64}$")
        self.issue.update(status="closed", close_reason="No")
        self.write()
        patches = self.patches()
        self.assertEqual({"close_reason": "No"}, patches["task.answered"])
        self.assertIsNone(patches["task.changed"]["question_options"])
        self.assertIsNone(patches["task.changed"]["question_version"])

    def test_only_the_closing_run_summary_survives_reconciliation_and_archive(self):
        self.write("create")
        run = dict(run_id="run-close", task=self.issue["id"], hook="develop", status="completed",
                   result=dict(summary="Fixed the parser.\nAll tests pass.", evidence="private"))
        self.store.save(run)
        self.store.save(dict(run, run_id="run-other", result=dict(summary="Unrelated")))
        self.assertNotIn("result", self.patches()["run.completed"])
        self.issue.update(status="closed", closed_at="today")
        self.write(actor="run-close")
        self.assertEqual(self.patches(), {"task.transitioned": {
            "from": "open", "to": "closed", "closed_at": "today", "resolution": run["result"]["summary"]}})
        self.store.archive(run)
        self.store.reconcile({}, [self.issue], set())
        self.assertEqual({"run.deleted": {}}, self.patches())
        self.issue.update(status="open")
        del self.issue["closed_at"]
        self.write()
        self.assertIsNone(self.patches()["task.transitioned"]["resolution"])
        self.issue.update(status="closed", close_reason="Superseded")
        self.write(actor="user")
        self.assertNotIn("resolution", self.patches()["task.transitioned"])

    def test_no_resolution_from_incomplete_or_unrelated_runs(self):
        self.write("create")
        for status, task in (("delivering", self.issue["id"]), ("failed", self.issue["id"]), ("completed", "other")):
            with self.subTest(status=status, task=task):
                self.store.save(dict(run_id="run-1", hook="plan", status=status, task=task,
                                     result=dict(summary="Not a resolution")))
                self.issue.update(status="closed")
                self.write(actor="run-1")
                self.assertNotIn("resolution", self.patches()["task.transitioned"])
                self.issue.update(status="open")
                self.write()

    def test_repair_after_gap_and_indirect_dependency_changes(self):
        self.store.reconcile({}, [self.issue], {"kapsulate-42"})
        self.assertTrue(self.patches()["task.created"]["available"])
        changed = dict(self.issue, title="New", dependencies=[dict(type="blocks", depends_on_id="missing")])
        self.store.reconcile({}, [changed], set())
        self.assertEqual({"task.changed": {"title": "New"}, "task.blocked": {"is_blocked": True, "blocked_by": ["missing"]},
                          "task.unavailable": {"available": False}}, self.patches())
        self.store.reconcile({}, [changed], set())
        self.assertIsNone(outbox.batch(self.store.db))
        self.store.reconcile({}, [], set())
        self.assertEqual({"task.deleted": {}}, self.patches())

    def test_run_changes_while_running_and_archive(self):
        run = dict(run_id="r", task="kapsulate-42", hook="plan", status="running", slots=[None], agents=["a"])
        self.store.save(run)
        self.assertEqual(run, self.patches()["run.running"])
        self.store.save(dict(run, slots=["a"]))
        self.assertEqual({"run.changed": {"slots": ["a"]}}, self.patches())
        self.store.archive(run)
        self.assertEqual({"run.deleted": {}}, self.patches())

    def test_journal_preserves_blocker_until_reconciliation_sees_it_closed(self):
        gate = dict(id="auth", status="open", title="Sign in to Codex")
        self.issue["dependencies"] = [dict(type="blocks", depends_on_id="auth")]
        self.store.reconcile({}, [gate, self.issue], set())
        self.patches()
        self.issue["priority"] = 1
        self.write()
        self.assertEqual({"task.changed": {"priority": 1}}, self.patches())
        self.store.reconcile({}, [dict(gate, status="closed"), self.issue], {"kapsulate-42"})
        self.assertEqual({"is_blocked": False, "blocked_by": []}, self.patches()["task.unblocked"])

    def test_large_description_reassembles_across_publications(self):
        self.issue["description"] = "☀️" * 50000
        self.write("create")
        chunks = []
        while batch := outbox.batch(self.store.db):
            last, req = batch
            self.assertLessEqual(req.ByteSize(), outbox.MAX_BYTES)
            for ev in req.batch.events:
                if ev.patch_json:
                    chunks.append(ev)
            self.store.db.execute("DELETE FROM event_outbox WHERE seq<=?", (last,))
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(ev.more for ev in chunks[:-1]))
        self.assertFalse(chunks[-1].more)
        self.assertEqual(self.issue["description"], json.loads(b"".join(ev.patch_json for ev in chunks))["description"])
