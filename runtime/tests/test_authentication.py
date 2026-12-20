import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime import authentication, worker
from app.runtime.engine import Engine


class Authentication(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def engine(self):
        engine = Engine(self.home, self.home)
        self.addCleanup(engine.store.db.close)
        return engine

    @patch("app.runtime.beads.bd")
    def test_every_provider_marks_the_human_intervention_on_creation(self, bd):
        for provider in authentication.PROVIDERS:
            authentication.create(provider, "ref")
            args = bd.call_args.args
            self.assertEqual({"manual", "awaiting-human", "role:authentication", "provider:" + provider},
                             set(args[args.index("--labels") + 1].split(",")))

    def test_authentication_detected_at_failed_step_without_leaking_diagnostic(self):
        for runner, diagnostic, provider in [
            ("codex", "401 Unauthorized", "codex"),
            ("claude", "Invalid API key · Please run /login", "claude"),
            ("python3", "gh: Bad credentials (HTTP 401)", "github"),
            ("git", "git@github.com: Permission denied (publickey)", "github"),
            ("codex", "GitHub CLI: run gh auth login", "github"),
        ]:
            with self.subTest(diagnostic=diagnostic):
                with self.assertRaises(authentication.Required) as error:
                    authentication.check_failure(diagnostic + " private", runner)
                info = worker.error("authentication_error", error.exception)["error"]
                self.assertEqual(provider, info["provider"])
                self.assertNotIn("private", info["message"])
        authentication.check_failure("401 Unauthorized", "python3")
        authentication.check_failure("gh: Not Found (HTTP 404)", "codex")
        authentication.check_failure("quota exceeded", "claude")

    def test_diagnostics_from_previous_stage_do_not_pause_next_provider(self):
        (self.home / "stderr.log").write_text("gh: Bad credentials (HTTP 401)\n")
        with self.assertRaisesRegex(RuntimeError, "ordinary failure") as error:
            worker.invoke(["sh", "-c", "echo 'ordinary failure' >&2; exit 1"], "", self.home, os.environ, 5)
        self.assertNotIsInstance(error.exception, authentication.Required)

    @patch("app.runtime.beads.publish")
    def test_one_prerequisite_per_provider_survives_restart_and_partial_delivery(self, publish):
        engine = self.engine()
        rows = {}
        for provider in authentication.PROVIDERS:
            for index in range(2):
                task = provider + str(index)
                owner = "run-" + task
                rows[task] = dict(id=task, status="in_progress", assignee=owner)
                run = dict(run_id=owner, owner=owner, hook="publish" if provider == "github" else "plan",
                           task=task, agent="planner", runner="codex", attempt=1, status="running")
                engine.fail(run, worker.error("authentication_error", authentication.Required(provider))["error"])
                self.assertEqual("failed", run["status"])
        engine = self.engine()
        self.assertEqual({"runner:codex", "runner:github", "runner:claude"}, engine.pauses)
        self.assertEqual({"runner:github"}, engine.paused(dict(name="publish", run={"script": "publish.py"})))
        self.assertFalse(engine.paused(dict(name="other", run={"script": "other.py"})))
        def create(provider, ref):
            gate = dict(id=provider, external_ref=ref, status="open", assignee="kapsulate-user",
                        labels=["awaiting-human"])
            rows[provider] = gate
            return gate
        def reconcile():
            authentication.reconcile(engine.store, engine.pauses, list(rows.values()))
        with patch.object(authentication, "create", side_effect=create) as created, \
                patch("app.runtime.beads.show", side_effect=rows.get), \
                patch("app.runtime.beads.bd") as bd, patch("app.runtime.beads.update") as update:
            bd.side_effect = RuntimeError("interrupted")
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                reconcile()
            bd.side_effect = None
            reconcile()
            self.assertEqual(3, created.call_count)
            self.assertEqual(6, update.call_count)
            for call in update.call_args_list:
                issue, change = call.args
                provider = issue["id"][:-1]
                bd.assert_any_call("dep", "add", issue["id"], provider, raw=True)
                self.assertEqual(dict(status="blocked", unassign=True, labels={"add": ["auth:" + provider]}), change)
                issue.update(status="blocked", assignee="", labels=change["labels"]["add"],
                             dependencies=[dict(type="blocks", depends_on_id=provider)])
            bd.reset_mock()
            update.reset_mock()
            reconcile()
            bd.assert_not_called()
            update.assert_not_called()
            for provider, (_, _, status) in authentication.PROVIDERS.items():
                with patch("subprocess.run") as check:
                    check.return_value.returncode = 1
                    with self.assertRaises(ValueError):
                        engine.pause("runner:" + provider, False)
                    self.assertIn("runner:" + provider, engine.pauses)
                    check.return_value.returncode = 0
                    engine.pause("runner:" + provider, False)
                    self.assertEqual(status.split(), check.call_args.args[0])
                reconcile()
                bd.assert_called_with("close", provider, "--reason", "Session verified inside the node.",
                                      actor="kapsulate-user", raw=True)
                self.assertEqual(2, update.call_count)
                for call in update.call_args_list:
                    self.assertEqual(dict(status="open", labels={"remove": ["auth:" + provider]}), call.args[1])
                update.reset_mock()
            self.assertFalse(engine.store.get("authentication"))
