import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime import config
from app.runtime.engine import Engine


class NotificationsTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.restart()

    def restart(self):
        self.engine = Engine(self.home, self.home)
        self.store = self.engine.store
        self.addCleanup(self.store.db.close)

    def notices(self):
        rows = self.store.db.execute("SELECT payload FROM event_outbox ORDER BY seq DESC")
        return [json.loads(base64.b64decode(event["patch_json"])) for (raw,) in rows
                if (event := json.loads(raw))["kind"] == "notification.created"]

    def test_upgrade_preserves_old_messages_privately_and_deduplicates_old_origins(self):
        with self.store.db as db:
            db.execute("CREATE TABLE notifications(origin TEXT UNIQUE, data TEXT)")
            db.execute("INSERT INTO notifications VALUES('question:q', 'local only')")
        self.restart()
        self.store.reconcile({}, [dict(id="q", issue_type="question", status="open", title="Which one?")], set())
        self.restart()
        self.assertEqual([], self.notices())
        self.assertEqual(("local only",), self.store.db.execute("SELECT data FROM legacy_notifications").fetchone())

    def test_routine_task_events_never_write_notifications(self):
        task = dict(id="t", issue_type="task", status="open", title="Development", labels=["role:unit"])
        self.store.ingest({}, [
            dict(op="create", issue=task, issue_id="t", seq=1),
            dict(op="update", issue=dict(task, status="in_progress"), issue_id="t", seq=2),
            dict(op="update", issue=dict(task, status="closed"), issue_id="t", seq=3),
        ])
        self.assertEqual([], self.notices())

    def test_manual_notices_are_independent_and_survive_restart_until_delivered(self):
        for text in ["first", "second", "second"]:
            self.engine.command(dict(command="notify", message=text))
        self.restart()
        self.assertEqual(["second", "second", "first"], [item["message"] for item in self.notices()])
        self.assertNotIn("notifications", self.engine.command(dict(command="status")))
        for value in [" ", None, "a"*2001, "a\0b"]:
            with self.assertRaises(ValueError):
                self.engine.command(dict(command="notify", message=value))

    def test_html_is_explicit_and_preserves_text_links_and_semantics_after_restart(self):
        body = ('<p><strong>Review</strong> &amp; tests</p><ul><li>Ready</li></ul>'
                '<a href="https://example.org/a?x=1&amp;y=2">Report</a>')
        self.engine.command(dict(command="notify", message=body))
        self.engine.command(dict(command="notify", message=body, format="html"))
        self.restart()
        rich, plain = self.notices()
        self.assertEqual(body, plain["message"])
        self.assertNotIn("parts", plain)
        self.assertEqual("html", rich["format"])
        self.assertEqual("Review & tests\n• Ready\nReport (https://example.org/a?x=1&y=2)", rich["message"])
        self.assertIn(dict(tag="strong"), rich["parts"])
        self.assertIn(dict(tag="a", href="https://example.org/a?x=1&y=2"), rich["parts"])

    def test_html_excludes_active_content_attributes_and_unsafe_urls(self):
        body = ('<style>private</style><script>private</script><img src="private">'
                '<svg><text>private</text></svg><strong id="private" onclick="private">Hello</strong>'
                '<a href="jav&#x61;script:private">A</a><a href="//private">B</a>'
                '<a href="https://user:private@example.org">C</a><a href="data:text/html,private">D</a>')
        self.engine.command(dict(command="notify", message=body, format="html"))
        item, = self.notices()
        self.assertEqual("HelloABCD", item["message"])
        self.assertNotIn("private", json.dumps(item))
        self.assertNotIn("href", json.dumps(item))
        for invalid in ("<br>", "<script>hidden</script>", "<b> &nbsp; </b>", "<img src=x>"):
            with self.assertRaises(ValueError):
                self.engine.command(dict(command="notify", message=invalid, format="html"))
        with self.assertRaises(ValueError):
            self.engine.command(dict(command="notify", message="ok", format="other"))
        with self.assertRaises(ValueError):
            config.check_action(dict(notify={"from": "detail", "format": "other"}), self.home, {}, outcome=True)
        self.assertEqual(1, len(self.notices()))

    def test_references_survive_restart_and_use_only_visible_text(self):
        body = ('<strong>@task-1.2</strong> and @agent:monitors/review/dev, @hook:"QA plan". '
                '<a href="https://example.org/@hidden-1">View</a> user@test-mail.com')
        self.engine.command(dict(command="notify", message=body, format="html",
                                 ref=["@task-1.2", "@monitor:review"]))
        self.restart()
        item, = self.notices()
        self.assertEqual([dict(kind="ticket", name="task-1.2"), dict(kind="monitor", name="review"),
                          dict(kind="hook", name="QA plan"),
                          dict(kind="agent", name="dev", scope="monitors/review")], item["references"])
        self.assertEqual([], self.store.pending())
        self.engine.command(dict(command="notify", message="View @task-2, @hook:plan and @agent:developer."))
        self.assertEqual(["plan", "developer", "task-2"], [r["name"] for r in self.notices()[0]["references"]])
        for invalid in ("@hook:", "https://example.org", "@agent:other/name", "@task-2 @task-3"):
            with self.assertRaises(ValueError):
                self.engine.command(dict(command="notify", message="test", ref=invalid))

    def test_replay_does_not_duplicate_notifications_and_reopening_is_a_new_question(self):
        question = dict(id="q", issue_type="question", status="open", title="Which one?", labels=["question:run-1"])
        task = dict(id="t", issue_type="task", status="open", title="Work")
        initiative = dict(task, id="i", labels=["role:initiative"])
        states = [question, dict(question, status="closed", close_reason="A"), question,
                  task, dict(task, status="blocked"), dict(task, status="closed"),
                  initiative, dict(initiative, status="closed")]
        rows = [dict(op="update", issue=i, issue_id=i["id"], seq=n) for n, i in enumerate(states, 1)]
        for _ in range(2):
            self.store.ingest({}, rows)
            self.store.reconcile({}, [question, states[-1]], set())
        items = self.notices()
        self.assertEqual(["initiative.closed", "task.blocked", "question", "question"], [i["kind"] for i in items])
        self.assertEqual("i", items[0]["task"])
        self.assertEqual("run-1", items[-1]["run_id"])
        self.assertEqual("q", items[-1]["task"])
        self.assertEqual([], self.store.pending())

    def test_backfill_only_pending_questions_and_commit_with_cursor(self):
        pending = dict(id="q", issue_type="question", status="open", title="Which one?")
        self.store.reconcile({}, [pending, dict(pending, id="r", status="closed")], set())
        self.assertEqual(1, len(self.notices()))
        row = dict(op="create", seq=1, issue_id="s", issue=dict(pending, id="s"))
        with self.assertRaises(KeyError):
            self.store.ingest({}, [row, {}])
        self.assertEqual(1, len(self.notices()))
        self.assertIsNone(self.store.get("cursor"))

    def test_failures_exclude_transient_retries_raw_diagnostics_and_dry_runs(self):
        run = dict(run_id="r", hook="develop", task="t", agent="dev", runner="claude",
                   status="waiting", error=dict(type="rate_limit", message="private"))
        self.store.save(run)
        self.store.save(dict(run, status="timeout", dry_run=True))
        self.assertEqual([], self.notices())
        self.store.save(dict(run, error=dict(type="quota_exhausted", message="private")))
        failed = dict(run, run_id="s", status="failed")
        self.store.save(failed)
        self.store.save(failed)
        self.assertEqual(["run.failed", "runner.paused"], [i["kind"] for i in self.notices()])
        self.assertNotIn("private", json.dumps(self.notices()))

    def test_agent_message_inherits_run_context_and_cannot_override_task(self):
        run = dict(run_id="run-a", status="running", task="t", hook="review", agents=["dev", "qa"])
        self.store.save(run)
        request = dict(command="notify", message="  Ready  ", run_id="run-a", agent="qa", task="other")
        self.engine.command(request)
        item, = self.notices()
        self.assertEqual(("qa", "review", "t", "run-a", "Ready"),
                         tuple(item[k] for k in ("agent", "hook", "task", "run_id", "message")))
        with self.assertRaises(ValueError):
            self.engine.command(dict(request, agent="other"))
        self.store.save(dict(run, status="completed"))
        with self.assertRaises(ValueError):
            self.engine.command(request)

    @patch("app.runtime.worker.launch", return_value="terminal")
    def test_notify_in_monitor_outcome_is_atomic_and_dry_run_suppresses_both_paths(self, launch):
        folder = self.home / "monitors/review"
        folder.mkdir(parents=True)
        (folder / "test.py").touch()
        (folder / "result.json").write_text('{"type":"object"}')
        (folder / "monitor.yaml").write_text("""name: review
hooks:
  - name: check
    on: {every: 1h}
    run: [{script: test.py, output: result.json}]
    outcomes:
      - when: {}
        sequence:
          - notify: {from: summary}
          - notify: {from: detail, format: html, ref: '@hook:plan'}
""")
        self.engine.reload()
        hook = self.engine.monitors.hook("review", "check")
        for dry in (True, False):
            key = self.engine.start(hook, dry_run=dry)
            run = self.store.run(key)
            if dry:
                self.engine.command(dict(command="notify", run_id=key, message="test"))
            with self.assertRaises(ValueError):
                self.engine.deliver(run, hook, dict(summary="Ready", detail=[]))
            self.assertEqual(0, len(self.notices()))
            self.engine.deliver(run, hook, dict(summary="Ready", detail="<b>2 changes</b>"))
            self.store.save(run)
            self.assertEqual([] if dry else ["2 changes", "Ready"], [i["message"] for i in self.notices()])
        self.assertEqual("review", self.notices()[0]["monitor"])
        self.assertEqual([{"tag": "b"}, "2 changes", {"end": "b"}], self.notices()[0]["parts"])
        self.assertEqual([dict(kind="hook", name="plan")], self.notices()[0]["references"])
        self.assertNotIn("parts", self.notices()[1])

    def test_notify_cannot_leave_a_claim_unresolved(self):
        notify = {"notify": {"from": "summary"}}
        hook = dict(name="test", claim={}, outcomes=[dict(when={}, sequence=[dict(sequence=[notify])])])
        with self.assertRaisesRegex(ValueError, "reservation"):
            config.check_outcomes(hook, self.home, {}, False)
        hook["outcomes"][0]["sequence"].append({"transition": {"status": "closed"}})
        config.check_outcomes(hook, self.home, {}, False)
