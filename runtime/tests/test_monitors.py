import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime import beads, config, worker
from app.runtime.engine import Engine, outcome

SOURCE = Path(__file__).resolve().parents[1]


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "monitors/blocked-tasks"
        shutil.copytree(SOURCE / "monitors/blocked-tasks", self.root)
        self.path = self.root / "monitor.yaml"
        self.engine = self.restart()
        self.hook = self.engine.monitors.hook("blocked-tasks", "detect-blocked-tasks")
        self.assertIsNotNone(self.hook, self.engine.monitors.errors)

    def restart(self):
        e = Engine(self.home, self.home)
        self.addCleanup(e.store.db.close)
        return e

    @patch("app.runtime.worker.launch", return_value="terminal")
    def test_discuss_disabled_monitor_without_workflow_and_reject_stale_definitions(self, launch):
        self.path.write_text(self.path.read_text().replace("enabled: true", "enabled: false"))
        message = "Explain @monitor:blocked-tasks"
        receipt = self.engine.prompt(message, "a"*32, require_workflow=True)
        self.assertEqual(["blocked-tasks"], receipt["monitors"])
        self.assertEqual(dict(message=message, monitors=["blocked-tasks"]), launch.call_args.args[1]["context"])
        self.assertEqual({}, self.engine.monitors.clock(self.hook))
        self.path.write_text("bad: yaml")
        self.assertEqual({"rejected": "unknown_monitor"}, self.engine.prompt(message, "b"*32))
        self.assertEqual(receipt, self.engine.prompt(message, "a"*32))
        launch.assert_called_once()

    def test_schedule_survives_restart_without_a_workflow_and_skips_missed_intervals(self):
        e = self.engine
        with patch.object(beads, "bd", return_value=[]), patch.object(beads, "events", return_value=[]), \
             patch("app.runtime.engine.terminals", return_value=set()), \
             patch.object(worker, "launch", return_value="terminal") as launch, \
             patch("time.time", return_value=100000) as now:
            e.pause("monitor:blocked-tasks", True)
            e.tick()
            launch.assert_not_called()
            e.pause("monitor:blocked-tasks", False)
            e.tick()
            payload = launch.call_args.args[1]
            self.assertIsNone(payload["task"])
            self.assertEqual(payload["context"]["state"], {})
            self.assertIsNone(payload["owner"])
            run, = e.store.runs()
            self.assertEqual(103600, e.monitors.clock(self.hook)["next_run"])
            now.return_value += 7201
            self.assertTrue(e.capacity(self.hook))
            e.deliver(run, self.hook, {"findings": [], "state": {"cursor": 33}})
            after = self.restart()
            after.tick()
            self.assertEqual(2, launch.call_count)
            self.assertEqual({"cursor": 33}, launch.call_args.args[1]["context"]["state"])
            self.assertEqual([], list(after.monitors.due()))

    def test_dry_run_and_failure_do_not_commit_state(self):
        e = self.engine
        with patch.object(worker, "launch", return_value="terminal"), patch.object(beads, "bd") as bd:
            e.start(self.hook, dry_run=True)
            run, = e.store.runs()
            e.deliver(run, self.hook, {"findings": [], "state": {"cursor": 11}})
            e.start(self.hook)
            failed = e.store.runs()[0]
            e.fail(failed, dict(type="timeout", message="fail"))
            self.assertEqual({}, e.monitors.clock(self.hook))
            bd.assert_not_called()

    def test_invalid_reload_is_isolated_and_removal_stops_scheduling(self):
        other = self.root.with_name("another")
        shutil.copytree(self.root, other)
        (other / "monitor.yaml").write_text(self.path.read_text().replace("blocked-tasks", "another"))
        self.path.write_text("bad: yaml")
        self.engine.reload()
        self.assertIn("blocked-tasks", self.engine.monitors.errors)
        self.assertEqual(["another"], [h["monitor"] for h in self.engine.monitors.due()])
        (other / "monitor.yaml").unlink()
        self.engine.reload()
        self.assertEqual([], list(self.engine.monitors.due()))

    def test_rejects_task_specific_actions_bad_schedule_and_bad_chains(self):
        original = self.path.read_text()
        for bad in (original.replace("every: 1h", "every: 0s"),
                    original.replace("identity: key", "unknown: key"),
                    original.replace("when: findings", "when: findings\n        transition: {status: closed}"),
                    original.split("    outcomes:")[0] + "    outcomes: [{when: {}, ask: {from: q}}]",
                    original.split("    run:")[0] + "    run: []",
                    original.replace("        output: schemas/blocked.json", ""),
                    original.replace("every: 1h", "every: 1h, event: task.created"),
                    original.replace("    run:", "    claim: {}\n    run:")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.path.write_text(bad)
                config.load(self.root, monitor=True)

    def test_when_uses_the_named_collection(self):
        self.assertIsNone(outcome(self.hook, {"findings": []}))
        self.assertIn("create_tasks", outcome(self.hook, {"findings": [1]}))
        for bad in ({}, {"findings": True}):
            with self.assertRaises(ValueError):
                outcome(self.hook, bad)

    def test_delivery_recovers_partial_writes_and_keeps_hook_identities_separate(self):
        db = []
        def bd(cmd, *args):
            if cmd == "list":
                return db
            if len(db) == 1 and not restored:
                raise RuntimeError("interruption")
            db.append(dict(id=str(len(db)), status="open", metadata=json.loads(args[args.index("--metadata")+1])))
            return db[-1]

        args = dict(self.hook["outcomes"][0]["create_tasks"], duplicate="while_open")
        result = dict(findings=[dict(key=k, title=k) for k in ("a", "b")])
        run = dict(run_id="r", monitor="m", hook="h")
        with patch.object(beads, "bd", bd):
            restored = False
            with self.assertRaises(RuntimeError):
                beads.create_tasks(args, result, run)
            restored = True
            db[0]["status"] = "closed"
            self.assertEqual(["0", "1"], beads.create_tasks(args, result, run))
            self.assertEqual(["2", "1"], beads.create_tasks(args, result, dict(run, run_id="s")))
            self.assertEqual(["3", "4"], beads.create_tasks(args, result, dict(run, hook="other")))
            self.assertEqual(["5", "6"], beads.create_tasks(args, result, dict(run, monitor="other")))

    def test_script_agent_script_share_context_and_forward_only_previous_output(self):
        (self.root / "prompt.md").write_text("Evaluate the signal")
        (self.root / "value.json").write_text('{"type":"object","required":["n"]}')
        self.path.write_text("""name: blocked-tasks
agents:
  evaluator: {runner: claude, model: test, prompt: prompt.md}
hooks:
  - name: check
    on: {every: 1h}
    run:
      - {script: scripts/collect.py, output: value.json}
      - {agent: evaluator, output: value.json}
      - {script: scripts/prepare-tasks.py, output: value.json}
""")
        self.engine.reload()
        hook = self.engine.monitors.hook("blocked-tasks", "check")
        with patch.object(worker, "launch", return_value="terminal") as launch:
            self.engine.start(hook)
        folder, request = launch.call_args.args
        folder.mkdir()
        with patch.object(worker, "require_herdr") as verify, patch.object(worker, "reserve"), patch.object(worker, "invoke", side_effect=[
                '{"n":1}', '{"structured_output":{"n":2}}', '{"n":3}']) as invoke:
            self.assertEqual({"n": 3}, worker.execute(folder, request))
            verify.assert_called_once_with(request["run_id"])
            first, agent, last = invoke.call_args_list
            self.assertEqual({}, json.loads(first.args[1])["input"])
            self.assertIn('"input": {"n": 1}', agent.args[1])
            self.assertNotIn("KAPSULATE_TASK_ID", agent.args[3])
            self.assertEqual({"n": 2}, json.loads(last.args[1])["input"])
            self.assertEqual(request["context"], json.loads(last.args[1])["context"])
        with patch.object(worker, "reserve"), patch.object(worker, "invoke", return_value="{}") as invoke:
            with self.assertRaises(worker.ValidationError):
                worker.execute(folder, request)
            invoke.assert_called_once()

    def test_disabled_monitor_only_allows_preview(self):
        self.path.write_text(self.path.read_text().replace("enabled: true", "enabled: false"))
        self.engine.reload()
        self.assertEqual([], list(self.engine.monitors.due()))
        args = {"command": "monitor", "name": "blocked-tasks"}
        with patch.object(worker, "launch", return_value="terminal") as launch:
            with self.assertRaisesRegex(ValueError, "disabled"):
                self.engine.command(args)
            self.engine.command(dict(args, dry_run=True))
            launch.assert_called_once()
            self.assertTrue(self.engine.store.runs()[0]["dry_run"])

    def test_parallel_branches_share_input_and_next_step_receives_the_group(self):
        (self.root / "obj.json").write_text('{"type":"object"}')
        script = dict(script="scripts/collect.py", output="obj.json")
        group = dict(parallel=[dict(script, name="left"), dict(script, name="right")], output="obj.json")
        request = dict(root=self.root, action=[script, group, script], timeout=10, run_id="r",
                       owner=None, event=None, task=None, context={"monitor": "test"})

        def branch(folder, payload):
            folder.mkdir()
            self.assertEqual({"value": 7}, payload["input"])
            worker.save(folder / "result.json", {"result": {"name": payload["action"]["name"]}})

        with patch.object(worker, "launch", branch), patch.object(worker, "reserve"), \
             patch.object(worker, "invoke", side_effect=['{"value":7}', '{"finished":true}']) as invoke:
            self.assertEqual({"finished": True}, worker.execute(self.home, request))
            self.assertEqual({"left": {"name": "left"}, "right": {"name": "right"}},
                             json.loads(invoke.call_args.args[1])["input"])

    def test_block_identity_survives_reordering_and_changes_with_the_block(self):
        import subprocess
        def key(**fields):
            row = dict(id="u", title="Verify", **fields)
            output = subprocess.check_output([self.root / "scripts/prepare-tasks.py"],
                                             input=json.dumps({"input": {"blocked": [row]}}), text=True)
            return json.loads(output)["findings"][0]["key"]
        original = key(labels=["two", "one"])
        self.assertEqual(original, key(labels=["one", "two"], dependent_count=2))
        self.assertNotEqual(original, key(labels=["one", "two"], description="New evidence"))
        self.assertNotEqual(original, key(labels=["one", "two"], updated_at="later"))
        self.assertEqual("ignore", self.hook["outcomes"][0]["create_tasks"]["duplicate"])
