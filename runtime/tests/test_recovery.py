import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime import beads, recovery, worker
from app.runtime.engine import Engine, brief

TEMPLATE = Path(__file__).resolve().parents[1] / "workflows/default"
with patch.object(sys, "path", [str(TEMPLATE / "scripts"), *sys.path]):
    import interruption
    import resolve
    spec = importlib.util.spec_from_file_location("escalate", TEMPLATE / "scripts/escalate-report.py")
    escalate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(escalate)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(TEMPLATE, home / "workflow")
        self.enterContext(patch("app.runtime.admission.available_percent", return_value=80))
        self.engine = Engine(home, home)
        self.addCleanup(self.engine.store.db.close)
        self.task = dict(id="dev", issue_type="task", status="in_progress", assignee="r",
                         labels=["action:develop"], title="Implement", revision="23")
        self.hook = self.engine.config["hooks"]["develop"]
        self.run = dict(task="dev", owner="r", run_id="r", hook="develop", status="running",
                        terminal="r", started=time.time(), timeout=500, attempt=1, runner="codex",
                        agent="developer", schema=self.hook["output"], slots=[None], stages=[[None], ["developer"]])
        self.folder = self.engine.state / "r"
        self.folder.mkdir()
        self.write_request(self.folder)
        self.enterContext(patch.object(beads, "unanswered", return_value=False))
        self.enterContext(patch.object(beads, "show", return_value=self.task))
        self.enterContext(patch.object(beads, "publish"))
        self.enterContext(patch.object(beads, "bd", return_value=[]))
        self.update = self.enterContext(patch.object(beads, "update"))
        self.launch = self.enterContext(patch.object(worker, "launch", return_value="addr"))
        self.enterContext(patch("app.runtime.engine.terminals", return_value=set()))

    def write_request(self, path):
        worker.save(path / "request.json", dict(task=brief(self.task), owner="r", parent_run_id="r",
                    action=self.hook["run"], root=str(TEMPLATE), output=self.hook["output"]))

    def test_heartbeat_interruption_reuses_claim_and_resumes_through_a_fresh_terminal(self):
        (self.folder / "heartbeat-error.json").touch()
        with patch("app.runtime.engine.subprocess.run") as kill:
            self.engine.finish(self.run, {"r"})
            kill.assert_called_once()
        self.assertEqual(self.run["interruption"], "heartbeat_failed")
        self.assertEqual(self.run["status"], "waiting")
        self.assertGreater(self.run["retry_at"], time.time() + 29)
        self.engine.manage(set())
        self.launch.assert_not_called()
        self.run["retry_at"] = 0
        self.engine.store.save(self.run)
        self.engine.manage(set())
        self.assertEqual(self.launch.call_args.args[1]["recovery"]["hook"], "develop")
        folder, _ = self.launch.call_args.args
        folder.mkdir(parents=True)
        worker.save(folder / "result.json", dict(result=dict(status="resume_partial", resume={"mode": "partial"})))
        self.engine.manage(set())
        self.engine.manage(set())
        current = self.engine.store.run("r")
        self.assertEqual((current["status"], current["attempt"], current["resumes"]), ("running", 1, 1))
        self.assertEqual(current["terminal"], "r-resume-1")
        folder, request = self.launch.call_args.args
        self.assertEqual(folder.name, "resume-1")
        self.assertEqual(request["resume"], {"mode": "partial"})
        self.assertEqual(request["owner"], "r")
        self.update.assert_not_called()

    def test_changed_boot_and_interrupted_check_have_bounded_durable_backoff(self):
        self.run["boot_id"] = "previous"
        self.engine.finish(self.run, set())
        self.assertEqual(self.run["interruption"], "runtime_restarted")
        for count, delay in enumerate((120, 300), 1):
            self.engine.check_recovery(self.run, self.hook)
            self.assertEqual(self.run["terminal"], f"r-check-{count}")
            self.engine.finish(self.run, set())
            self.assertGreater(self.run["retry_at"], time.time() + delay - 1)
        self.engine.check_recovery(self.run, self.hook)
        self.engine.finish(self.run, set())
        self.assertEqual(self.run["error"]["type"], "recovery_exhausted")
        self.update.assert_called_once()

    def test_waiting_developer_does_not_consume_a_verification_slot(self):
        e = self.engine
        e.admission.limit = 6
        e.config["agents"]["developer"]["limits"]["concurrency"] = 2
        for key in ("first", "second"):
            e.store.save(dict(self.run, run_id=key, task=key, agents=["developer"], slots=[None]))
        self.run.update(stages=[[None], ["developer"]], check_pending=False)
        self.assertFalse(e.recovery_ready(self.run, self.hook))
        self.assertFalse(e.capacity(e.config["hooks"]["verify"]))
        e.store.save(dict(self.run, run_id="first", task="first", status="completed"))
        self.assertTrue(e.recovery_ready(self.run, self.hook))

    def test_real_deadline_is_not_an_interruption(self):
        self.run["started"] -= 800
        with patch("app.runtime.engine.subprocess.run"):
            self.engine.finish(self.run, {"r"})
        self.assertEqual(self.run["status"], "timeout")
        self.launch.assert_not_called()

    def test_lost_claim_never_restarts_or_changes_task(self):
        self.task["assignee"] = "other"
        self.engine.store.save(self.run)
        self.engine.manage(set())
        self.assertEqual(self.engine.store.run("r")["status"], "stale")
        self.update.assert_not_called()
        self.launch.assert_not_called()

    def test_adoption_is_conditional_and_excludes_real_timeouts_and_dependencies(self):
        self.task.update(status="blocked", assignee="", labels=["action:develop", "execution-failed"])
        self.run.update(status="timeout", error={"type":"timeout"})
        self.engine.store.save(self.run)
        with self.assertRaisesRegex(ValueError, "No recoverable"):
            self.engine.recover(self.run, 23)
        (self.folder / "heartbeat-error.json").touch()
        with self.assertRaisesRegex(ValueError, "Task changed"):
            self.engine.recover(self.run, 25)
        self.task["dependencies"] = [dict(dependency_type="blocks", status="open")]
        with self.assertRaisesRegex(ValueError, "dependency"):
            self.engine.recover(self.run, 23)
        self.task["dependencies"] = []
        self.assertEqual("waiting", self.engine.recover(self.run, 23)["status"])
        self.assertEqual(self.update.call_args.kwargs, {"assign":"r"})
        self.assertEqual(self.update.call_args.args[1]["status"], "in_progress")
        with self.assertRaises(ValueError):
            self.engine.recover(self.run, 23)

    def test_partial_decision_is_checked_before_launch_and_does_not_consume_a_round(self):
        recovery.schedule(self.run, "worker_interrupted")
        self.engine.checked(self.run, self.hook, dict(status="safe_to_retry", result=None))
        self.task["description"] = "different"
        with self.assertRaisesRegex(ValueError, "pipeline changed"):
            self.engine.resume_checked(self.run, self.hook)
        self.launch.assert_not_called()

    def test_saved_result_is_delivered_without_rerunning_agent(self):
        recovery.schedule(self.run, "worker_interrupted")
        with patch.object(self.engine, "deliver") as deliver:
            self.engine.checked(self.run, self.hook, dict(status="already_completed", result={"status":"implemented"}))
            deliver.assert_called_once_with(self.run, self.hook, {"status":"implemented"})
        self.launch.assert_not_called()

    def test_plan_checkpoint_skips_the_model_and_runs_only_finalizer(self):
        decision = {"action": "split"}
        saved = interruption.decide("p", dict(hook="plan", stages=[decision]))
        request = dict(action=self.engine.config["hooks"]["plan"]["run"], timeout=30, root=str(TEMPLATE),
                       run_id="r", resume=saved["resume"])
        with patch.object(worker, "reserve"), patch.object(worker, "check", side_effect=lambda a,b,v:v), \
                patch.object(worker, "execute", return_value={"plan":"complete"}) as execute:
            self.assertEqual({"plan":"complete"}, worker.pipeline(self.folder, request))
            execute.assert_called_once()
            self.assertEqual(execute.call_args.args[1]["input"], decision)

    def test_exhausted_report_asks_for_current_functional_and_technical_blocks(self):
        report = dict(id="report", status="blocked", labels=["unblock"],
                      metadata=dict(blocked_task="dev", checksum="hash", blocked_at="time",
                                    kapsulate_origin=dict(key="dev:hash", scope=dict(monitor="blocked-tasks"))))
        self.task.update(status="blocked", updated_at="time")
        with patch.object(escalate, "bd", return_value=[self.task]):
            self.assertEqual("needs_input", escalate.escalation(report)["action"])
            with patch.object(escalate, "bd", return_value=[dict(id="dev", status="blocked", updated_at="time")]):
                self.assertEqual("needs_input", escalate.escalation(report)["action"])
            self.task["labels"].append("manual")
            self.assertEqual("dismiss", escalate.escalation(report)["action"])
            self.task["labels"].remove("manual")
            report["labels"].append("execution-failed")
            question = escalate.escalation(report)
            self.assertEqual("needs_input", question["action"])
            self.assertIn(self.task["title"], question["summary"])
            self.assertIn("dev", question["question"])
            self.task["updated_at"] = "later"
            self.assertEqual("dismiss", escalate.escalation(report)["action"])

    def test_report_recommendation_requires_current_origin_and_attaches_dependency(self):
        report = dict(id="report", metadata=dict(blocked_task="dev", checksum="hash", blocked_at="time",
                      kapsulate_origin=dict(scope=dict(monitor="blocked-tasks"), key="dev:hash")))
        result = dict(action="resume", summary="Interrupted", fixes=[], question=None)
        self.task.update(status="blocked", labels=["execution-failed"], updated_at="time")
        with patch.object(resolve, "bd", return_value=[self.task]), patch.object(resolve, "command") as command:
            command.return_value = "[]"
            question = resolve.resolve(report, result)
            self.assertEqual("needs_input", question["action"])
            self.assertIn("duplicate work", question["summary"])
            self.assertIn("dev", question["question"])
            command.reset_mock()
            command.side_effect = [json.dumps([self.run]), "{}", ""]
            self.assertEqual("recovering", resolve.resolve(report, result)["action"])
            self.assertEqual(command.call_args.args, ("bd","dep","add","report","dev"))
            self.task["updated_at"] = "new"
            self.assertEqual("dismiss", resolve.resolve(report, result)["action"])
            self.assertEqual(3, command.call_count)


class PartialWorkTests(unittest.TestCase):
    def test_fingerprint_covers_staged_untracked_and_unstaged_files_and_rejects_foreign_paths(self):
        tree = Path(self.enterContext(tempfile.TemporaryDirectory()))
        def git(*args):
            subprocess.run(["git", *args], cwd=tree, check=True, capture_output=True)
        git("init")
        (tree / "one").write_text("original")
        git("add", "one")
        git("-c", "user.name=Test", "-c", "user.email=t@example.org", "commit", "-m", "Original")
        work = type("Work", (), dict(tree=tree))
        roots = ["one", "two"]
        (tree / "one").write_text("staged")
        git("add", "one")
        (tree / "two").write_text("untracked")
        paths, first = interruption.files(work, roots)
        self.assertEqual(["one", "two"], paths)
        (tree / "one").write_text("unstaged")
        self.assertNotEqual(first, interruption.files(work, roots)[1])
        (tree / "outside").touch()
        with self.assertRaisesRegex(ValueError, "outside"):
            interruption.files(work, roots)
