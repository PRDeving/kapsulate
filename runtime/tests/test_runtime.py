import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime import config, system_agents, worker
from app.runtime.engine import Engine, outcome
from app.runtime.store import Store

SOURCE = Path(__file__).resolve().parents[1]


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.template = self.home / "workflow"
        shutil.copytree(SOURCE / "workflows/default", self.template)
        self.engine = Engine(self.home, self.home)
        self.addCleanup(self.engine.store.db.close)
        self.assertTrue(self.engine.loaded, self.engine.config_error)

    @patch("app.runtime.worker.launch", return_value="terminal")
    def test_hook_mentions_scope_one_specialist_conversation_without_claiming_tickets(self, launch):
        message = "Review @hook:review, @hook:initialize-task and @hook:review."
        request = dict(command="prompt", message=message, request_id="a"*32)
        with patch("app.runtime.beads.bd") as bd:
            receipt = self.engine.command(request)
            self.assertEqual(["review", "initialize-task"], receipt["hooks"])
            self.assertEqual(receipt, self.engine.command(request))
            with self.assertRaises(ValueError):
                self.engine.command(dict(request, message="Now @hook:plan"))
            launch.assert_called_once()
            payload = launch.call_args.args[1]
            self.assertEqual({"agent": config.SPECIALIST}, payload["action"])
            self.assertIsNone(payload["task"])
            self.assertEqual(dict(message=message, hooks=receipt["hooks"]), payload["context"])
            run, = self.engine.store.runs()
            self.engine.deliver(run, self.engine.hook(run),
                                dict(summary="Reviewed", files=[], activated=False, validation="Query"))
            bd.assert_not_called()
        result, = self.engine.command({"command": "status"})["conversations"]
        self.assertEqual(dict(run_id=receipt["run_id"], status="completed", summary="Reviewed"), result)

    @patch("app.runtime.worker.launch", return_value="terminal")
    def test_hook_mentions_match_exact_names_and_respect_pauses(self, launch):
        def send(message):
            return self.engine.prompt(message, "a"*32)

        for message in ("@hook:review @hook:missing", "@hook:", "@hook:plan/missing", "@hook:rev"):
            self.assertEqual({"rejected": "unknown_hook"}, send(message))
        self.assertEqual({"rejected": "mixed"}, send("@hook:plan @task-123"))
        self.assertEqual({"kind": "new"}, send("Email user@hook:plan"))
        self.assertEqual({"rejected": "unknown_hook"}, self.engine.command(
            dict(command="prompt", message="Review @task-123", request_id="a"*32, require_hooks=True)))
        self.engine.pause("agent:workflow-specialist", True)
        self.assertEqual({"rejected": "busy"}, send("@hook:plan"))
        self.engine.pause("agent:workflow-specialist", False)
        path = self.template / "workflow.yaml"
        path.write_text(path.read_text().replace("name: plan\n", 'name: "plan for @team-1"\n'))
        self.assertEqual({"rejected": "unknown_hook"}, send("@hook:plan"))
        launch.assert_not_called()
        self.assertEqual(["plan for @team-1"], send('Explain @hook:"plan for @team-1"')["hooks"])

    @patch("app.runtime.worker.launch", return_value="terminal")
    def test_workflow_mentions_share_one_conversation_and_keep_running_agents_separate(self, launch):
        shutil.copytree(SOURCE / "monitors", self.home / "monitors")
        message = ("Compare @monitor:blocked-tasks, @agent:planner and @hook:plan with "
                   "@agent:ticket-assistant. Review @monitor:blocked-tasks and @agent:planner.")
        request = dict(command="prompt", message=message, request_id="a"*32, require_workflow=True)
        with patch("app.runtime.beads.bd") as bd:
            receipt = self.engine.command(request)
            self.assertEqual(["blocked-tasks"], receipt["monitors"])
            self.assertEqual(["plan"], receipt["hooks"])
            self.assertEqual(["planner", "ticket-assistant"], [a["name"] for a in receipt["mentioned_agents"]])
            self.assertEqual(receipt, self.engine.command(request))
            launch.assert_called_once()
            payload = launch.call_args.args[1]
            self.assertIsNone(payload["task"])
            self.assertEqual(dict(message=message, hooks=["plan"], monitors=["blocked-tasks"],
                                  agents=[dict(name="planner", scope="workflow"),
                                          dict(name="ticket-assistant", scope="system")]), payload["context"])
            run, = self.engine.store.runs()
            self.assertEqual([config.SPECIALIST], run["agents"])
            self.assertNotIn("monitor", run)
            bd.assert_not_called()

    @patch("app.runtime.worker.launch", return_value="terminal")
    def test_agent_mentions_resolve_duplicates_by_origin_and_protect_quoted_names(self, launch):
        root = self.home / "monitors/blocked-tasks"
        shutil.copytree(SOURCE / "monitors/blocked-tasks", root)
        path = root / "monitor.yaml"
        path.write_text(path.read_text() + """
agents:
  planner: {runner: codex, model: test, prompt: agent.md}
  "analyst @team-1": {runner: codex, model: test, prompt: agent.md}
""")
        (root / "agent.md").write_text("Prompt")
        self.assertEqual({"rejected": "ambiguous_agent"}, self.engine.prompt("@agent:planner", "a"*32))
        launch.assert_not_called()
        message = 'Compare @agent:workflow/planner, @agent:monitors/blocked-tasks/planner and @agent:"analyst @team-1".'
        receipt = self.engine.prompt(message, "a"*32)
        self.assertEqual(receipt, self.engine.prompt(message, "a"*32))
        self.assertEqual([dict(name="planner", scope="workflow"),
                          dict(name="planner", scope="monitors/blocked-tasks"),
                          dict(name="analyst @team-1", scope="monitors/blocked-tasks")],
                         launch.call_args.args[1]["context"]["agents"])

    @patch("app.runtime.worker.launch", return_value="terminal")
    def test_invalid_workflow_targets_never_create_tasks_or_start_assistant(self, launch):
        def send(message):
            return self.engine.prompt(message, "a"*32, require_workflow=True)

        for message in ("@monitor:", "@monitor:missing", "@hook:plan @monitor:partial/name"):
            self.assertEqual({"rejected": "unknown_monitor"}, send(message))
        for message in ("@agent:", "@agent:missing", "@agent:planner/x", "@agent:system/planner"):
            self.assertEqual({"rejected": "unknown_agent"}, send(message))
        self.assertEqual({"rejected": "mixed"}, send("@agent:planner @task-123"))
        self.assertEqual({"rejected": "unknown_workflow"}, send("@task-123"))
        self.engine.pause("agent:workflow-specialist", True)
        self.assertEqual({"rejected": "busy"}, send("@agent:planner"))
        launch.assert_not_called()

    def test_only_classifier_uses_codex_luna(self):
        agents = self.engine.agents()
        self.assertIn("workflow-specialist", agents)
        self.assertIn("task-classifier", agents)
        for name, agent in agents.items():
            with self.subTest(agent=name):
                expected = "gpt-6-luna" if name == "task-classifier" else "gpt-6.2-sol"
                self.assertEqual((agent["runner"], agent["model"]), ("codex", expected))

    def test_intake_selects_only_new_unlabelled_tasks(self):
        hook = self.engine.config["hooks"]["intake"]
        self.assertEqual(hook["on"], "task.created")
        for kind, status, labels, expected in [
                ("task", "open", [], True), ("task", "blocked", [], False),
                ("task", "open", ["manual"], False), ("task", "open", ["action:plan"], False),
                ("question", "open", [], False)]:
            row = dict(issue_type=kind, status=status, labels=labels)
            self.assertEqual(config.matches(hook["when"], row), expected, row)

    def test_classifier_yaml_is_independent_and_recovers_without_restart(self):
        engine = self.engine
        hook = engine.config["hooks"]["classify"]
        path = engine.state / "task-classifier.yaml"
        self.assertEqual(path.read_text(), (worker.SYSTEM / path.name).read_text())
        path.write_text("runner: claude\nmodel: sonnet\n")
        engine.pause("runner:claude", True)
        agents = engine.command(dict(command="agents"))
        self.assertEqual(agents[config.CLASSIFIER]["model"], "sonnet")
        self.assertEqual(agents[config.SPECIALIST]["runner"], "codex")
        self.assertIn("runner:claude", engine.capacity(hook))
        restarted = Engine(self.home, self.home)
        self.addCleanup(restarted.store.db.close)
        self.assertEqual(restarted.agents()[config.CLASSIFIER], agents[config.CLASSIFIER])
        for bad in ["runner: codex", "runner: other\nmodel: x", "runner: claude\nmodel: '-bad'"]:
            path.write_text(bad)
            self.assertIn(path.name, engine.command(dict(command="status"))["classifier_error"])
            self.assertIn(path.name, engine.capacity(hook))
            self.assertFalse(engine.capacity(engine.config["hooks"]["workflow-specialist"]))
            self.assertFalse(engine.capacity(engine.config["hooks"]["plan"]))
        system_agents.configure(engine.state, config.CLASSIFIER, "codex", "new-model")
        self.assertFalse(engine.command(dict(command="status"))["classifier_error"])
        self.assertFalse(engine.capacity(hook))
        self.assertEqual(engine.agents()[config.CLASSIFIER]["model"], "new-model")

    def test_classifier_uses_the_configured_claude_without_tools(self):
        system_agents.configure(self.engine.state, config.CLASSIFIER, "claude", "chosen-model")
        with patch("app.runtime.beads.show", return_value={"id": "x", "title": "Create a monitor"}), \
                patch("app.runtime.beads.publish"), patch.object(worker, "launch", return_value="terminal") as launch:
            self.engine.command(dict(command="run", agent=config.CLASSIFIER, task="x"))
        request = launch.call_args.args[1]
        result = dict(route="workflow", summary="Monitor", question=None, responsibilities=[])
        with patch.object(worker, "require_herdr") as verify, \
                patch.object(worker, "invoke", return_value=json.dumps({"structured_output": result})) as call:
            self.assertEqual(worker.execute(self.home, request), result)
        verify.assert_called_once_with(request["run_id"])
        cmd, prompt = call.call_args.args[:2]
        self.assertEqual(call.call_args.args[-1], worker.SYSTEM)
        self.assertEqual(cmd[0], "claude")
        self.assertEqual(cmd[cmd.index("--model") + 1], "chosen-model")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertNotIn("--allowedTools", cmd)
        self.assertIn("Create a monitor", prompt)

    def test_investigation_fixes_are_claimed_only_by_the_classifier(self):
        hooks = self.engine.config["hooks"]
        create, close = outcome(hooks["investigate"], dict(action="fix"))["sequence"]
        options = create["create_tasks"]
        self.assertEqual("fixes", options["from"])
        task = dict(issue_type=options["type"], labels=config.change([], options["labels"]))
        self.assertEqual(["classify"], [name for name, hook in hooks.items()
                                        if "claim" in hook and config.matches(hook["claim"], task)])
        self.assertEqual("closed", close["transition"]["status"])

    def test_classifier_routes_the_original_task_and_validates_questions(self):
        hooks = self.engine.config["hooks"]
        hook = hooks["classify"]
        for route, next_hook in [("use_workflow", "initialize-task"), ("workflow", "workflow-specialist")]:
            value = dict(route=route, summary="Reason", question=None, responsibilities=[])
            worker.check(worker.SYSTEM, hook["output"], value)
            transition = outcome(hook, value)["transition"]
            self.assertEqual(transition["status"], "open")
            self.assertTrue(transition["unassign"])
            labels = config.change(["action:classify"], transition["labels"])
            task = dict(issue_type="task", labels=labels)
            self.assertEqual([k for k, h in hooks.items() if "claim" in h and config.matches(h["claim"], task)],
                             [next_hook])
        self.assertEqual(outcome(hook, dict(route="needs_input"))["ask"], {"from": "question"})
        for route, question in [("needs_input", None), ("needs_input", " "), ("workflow", "why?"), ("development", None), ("other", None)]:
            with self.assertRaises(worker.ValidationError):
                worker.check(worker.SYSTEM, hook["output"],
                             dict(route=route, summary="Reason", question=question, responsibilities=[]))

    def test_classifier_rejects_ambiguous_or_incomplete_splits(self):
        project = dict(route="use_workflow", title="Template", description="Add a PR template",
                       acceptance_criteria=["Explain the problem"])
        workflow = dict(project, route="workflow", title="Publishing rule")
        operation = dict(project, route="operation")
        result = dict(route="split", summary="Separate owners", question=None, responsibilities=[project, workflow])
        output = self.engine.config["hooks"]["classify"]["output"]
        worker.check(worker.SYSTEM, output, result)
        worker.check(worker.SYSTEM, output, dict(result, responsibilities=[project, dict(project, title="Export")]))
        invalid_results = [
            dict(result, route="workflow"), dict(result, question="Choose one?"),
            dict(result, responsibilities=[]), dict(result, responsibilities=[project]),
            dict(result, responsibilities=[operation, dict(operation, title="Restart")]),
        ]
        for item in (project, dict(workflow, title=" "), dict(workflow, description=""),
                     dict(workflow, acceptance_criteria=[]), dict(workflow, route="split"),
                     dict(workflow, route="needs_input"), dict(workflow, labels=["action:operate"])):
            invalid_results.append(dict(result, responsibilities=[project, item]))
        for invalid in invalid_results:
            with self.subTest(invalid=invalid), self.assertRaises(worker.ValidationError):
                worker.check(worker.SYSTEM, output, invalid)

    def test_classifier_replays_partial_split_without_duplicate_or_reclassification(self):
        from app.runtime import beads
        hook = self.engine.config["hooks"]["classify"]
        task = dict(id="root", title="Create a PR template and change the workflow",
                    status="in_progress", assignee="run", labels=["action:classify"], revision=1)
        criteria = ["Problem", "Solution", "Implications", "Validation"]
        project = dict(route="use_workflow", title="Template", description="Add a PR template",
                       acceptance_criteria=criteria)
        workflow = dict(route="workflow", title="Publishing", description="Require concise PR descriptions",
                        acceptance_criteria=criteria)
        result = dict(route="split", summary="Separate owners", question=None, responsibilities=[project, workflow])
        run = dict(run_id="run", task="root", owner="run", hook="classify", agent=config.CLASSIFIER, system_hook=hook)
        children = {}

        def write(command, *args, **kwargs):
            if command == "children":
                return list(children.values())
            self.assertEqual(command, "create")
            self.assertEqual(args[args.index("--parent") + 1], "root")
            self.assertIn("--no-inherit-labels", args)
            self.assertEqual(args[args.index("--acceptance") + 1], "\n".join("- " + s for s in criteria))
            key = args[args.index("--title") + 1]
            self.assertNotIn(key, children)
            children[key] = dict(id=key, issue_type="task", status=args[args.index("--status") + 1],
                                 metadata=json.loads(args[args.index("--metadata") + 1]),
                                 labels=[args[i + 1] for i, flag in enumerate(args) if flag == "--labels"])
            if len(children) == 1:
                raise RuntimeError("Interrupted after write")
            return children[key]

        def update(issue, transition, owner=None):
            issue["status"] = transition["status"]
            issue["labels"] = config.change(issue["labels"], transition.get("labels", {}))

        with patch.object(beads, "show", side_effect=lambda key: task if key == "root" else children[key]), \
                patch.object(beads, "publish"), patch.object(beads, "update", side_effect=update), \
                patch.object(beads, "bd", side_effect=write):
            with self.assertRaisesRegex(RuntimeError, "Interrupted"):
                self.engine.deliver(run, hook, result)
            self.assertEqual("in_progress", task["status"])
            saved = self.engine.store.run("run")
            self.engine.finish(saved, set())
        self.assertEqual(["Template", "Publishing"], saved["reported_tasks"])
        self.assertEqual(["role:split-request"], task["labels"])
        self.assertEqual(["action:configure", "role:initiative"], children["Publishing"]["labels"])
        specialist = self.engine.config["hooks"]["workflow-specialist"]
        for label in ("manual", "execution-failed"):
            held = dict(children["Publishing"], labels=children["Publishing"]["labels"] + [label])
            self.assertFalse(config.matches(specialist["claim"], held))
        for key, expected in (("Template", "initialize-task"), ("Publishing", "workflow-specialist")):
            self.assertEqual("open", children[key]["status"])
            self.assertEqual([expected], [name for name, h in self.engine.config["hooks"].items()
                                         if "claim" in h and config.matches(h["claim"], children[key])])

    def test_split_operations_keep_the_actual_request_and_user_answers(self):
        from app.runtime import beads
        task = dict(id="root", title="Add tests and stop Compose", description="Stop only the test services")
        operation = dict(route="operation", title="Remove volumes", description="docker compose down -v")
        with patch.object(beads, "answers", return_value=[dict(answer="Only the proxy")]), \
                patch.object(beads, "split") as split:
            beads.split_request(task, "run", [dict(route="use_workflow"), operation])
        _, child = split.call_args.args[2]
        self.assertEqual(task["title"], child["title"])
        self.assertIn(task["description"], child["description"])
        self.assertIn("Only the proxy", child["description"])
        self.assertNotIn("down -v", child["description"])
        self.assertEqual(["action:operate", "role:operation"], split.call_args.kwargs["labels_by_key"][child["key"]])

    def test_classifier_asks_for_a_binary_choice_before_any_routing(self):
        hook = self.engine.config["hooks"]["classify"]
        question = dict(text="Which workflow?", options=["Kapsulate", "GitHub Actions"])
        result = dict(route="needs_input", summary="Ambiguous workflow", question=question, responsibilities=[])
        checked = worker.check(worker.SYSTEM, hook["output"], result)
        self.assertEqual({"when": {"route": "needs_input"}, "ask": {"from": "question"}}, outcome(hook, checked))
        with self.assertRaises(worker.ValidationError):
            worker.check(worker.SYSTEM, hook["output"], dict(result, question=question["text"]))

    def test_ask_contracts_validate_binary_decisions_and_allow_text_outside_classification(self):
        examples = {
            "classify": dict(route="needs_input", responsibilities=[]),
            "operate": dict(status="needs_input", evidence=None),
            "investigate": dict(action="needs_input", fixes=[]),
            "plan": dict(action="needs_input", repo=None, title="Plan", exclusions=[], acceptance_criteria=[], acceptance_matrix=[], subtasks=[]),
            "develop": dict(status="needs_input", repo=".", tests=[], evidence=[], source_branch=None,
                            target_branch=None, source_commit=None),
            "review": dict(verdict="needs_input", repo=".", reviewed_commit="", reviewed_run="run", findings=[], resolved=[], assessments=[]),
        }
        for name, result in examples.items():
            hook = self.engine.config["hooks"][name]
            root = worker.SYSTEM if hook.get("system") else self.template
            with self.subTest(hook=name):
                questions = [dict(text="Continue?", options=["Yes", "No"]),
                             dict(text="Which branch should I use?", options=["main", "develop"])]
                if name != "classify":
                    questions.append("Which domain should I use?")
                for question in questions:
                    checked = worker.check(root, hook["output"], dict(result, summary="Decision", question=question))
                    self.assertEqual("question", outcome(hook, checked)["ask"]["from"])
                for options in ([], ["A"], ["A", "A"], ["A", " "], ["A", "B", "C"]):
                    with self.assertRaises(worker.ValidationError):
                        worker.check(root, hook["output"], dict(result, summary="Decision",
                                     question=dict(text="Which one?", options=options)))

    def test_operation_gets_a_dedicated_child_and_only_verified_success_closes_it(self):
        hooks = self.engine.config["hooks"]
        result = dict(route="operation", summary="One-off operation", question=None, responsibilities=[])
        worker.check(worker.SYSTEM, hooks["classify"]["output"], result)
        create, release = outcome(hooks["classify"], result)["sequence"]
        options = create["create_subtasks"]
        self.assertEqual(options["from"], "$task")
        self.assertEqual(["role:operation-request"], config.change(["action:classify"], release["transition"]["labels"]))
        operation = hooks["operate"]
        task = dict(issue_type="task", labels=config.change([], options["labels"]))
        self.assertEqual(["operate"], [k for k, h in hooks.items() if "claim" in h and config.matches(h["claim"], task)])
        self.assertFalse(config.matches(operation["claim"], dict(task, labels=["manual", "role:operation"])))
        for status, question, evidence in [("completed", None, "Service stopped"),
                                            ("blocked", None, None), ("needs_input", "Which service?", None)]:
            data = dict(status=status, summary="Result", question=question, evidence=evidence)
            worker.check(worker.SYSTEM, operation["output"], data)
            branch = outcome(operation, data)
            if status == "needs_input":
                self.assertEqual({"from": "question"}, branch["ask"])
            else:
                self.assertEqual("closed" if status == "completed" else "blocked", branch["transition"]["status"])
                self.assertTrue(branch["transition"]["unassign"])
        for status, question, evidence in [("completed", None, " "), ("needs_input", "", None),
                                            ("blocked", "What should I do?", None)]:
            with self.assertRaises(worker.ValidationError):
                worker.check(worker.SYSTEM, operation["output"],
                             dict(status=status, summary="Result", question=question, evidence=evidence))

    def test_operations_can_manage_local_tickets_with_both_runners(self):
        task = dict(id="op-1", title="Move @kapsulate-42 to blocked", issue_type="task",
                    labels=["action:operate", "role:operation"])
        result = dict(status="completed", summary="Moved", evidence="kapsulate-42 blocked", question=None)
        hook = self.engine.config["hooks"]["operate"]
        def claim(selector, owner, rows):
            return dict(task, status="in_progress", assignee=owner)
        with patch("app.runtime.beads.ready", return_value=[task]), \
                patch("app.runtime.beads.claim", side_effect=claim), patch("app.runtime.beads.publish"), \
                patch.object(worker, "launch", return_value="terminal") as launch:
            self.engine.start(hook)
        request = launch.call_args.args[1]

        def invoke(cmd, *args, **kwargs):
            if cmd[0] == "codex":
                Path(cmd[cmd.index("--output-last-message") + 1]).write_text(json.dumps(result))
                return ""
            return json.dumps(dict(structured_output=result))

        for runner in ("codex", "claude"):
            with self.subTest(runner=runner), patch.object(worker, "require_herdr"), \
                    patch.object(worker, "invoke", side_effect=invoke) as call:
                agent = system_agents.agent(config.OPERATIONS, dict(runner=runner, model="test"))
                self.assertEqual(result, worker.execute(self.home, dict(request, agents={config.OPERATIONS: agent})))
                cmd, prompt, _, env = call.call_args.args[:4]
                self.assertEqual(request["run_id"], env["BEADS_ACTOR"])
                self.assertIn(task["title"], prompt)
                self.assertIn("binary decision", prompt)
                self.assertIn("original user's language", prompt)
                self.assertIn("what each choice changes", prompt)
                self.assertIn("how the answer will be used", prompt)
                self.assertIn('"options":["Yes","No"]', prompt)
                for command in ("bd create", "bd update ID --status", "bd delete", "--if-revision", "--dry-run"):
                    self.assertIn(command, prompt)
                if runner == "codex":
                    self.assertIn("--approve-for-me", cmd)
                    self.assertNotIn("read-only", cmd)
                else:
                    allowed = cmd[cmd.index("--allowedTools") + 1:]
                    for verb in ("show", "create", "update", "close", "reopen", "delete"):
                        self.assertIn(f"Bash(bd {verb}:*)", allowed)
                    self.assertNotIn("Bash(bd:*)", allowed)

    def test_automatic_specialist_blocks_unverified_changes_and_preserves_its_hook(self):
        engine = self.engine
        hook = engine.config["hooks"]["workflow-specialist"]
        self.assertEqual(outcome(hook, {"activated": False})["transition"]["status"], "blocked")
        self.assertEqual(outcome(hook, {"activated": True})["transition"]["status"], "closed")
        issue = dict(id="w", issue_type="task", labels=["action:configure"])
        def claim(selector, owner, rows):
            return dict(issue, status="in_progress", assignee=owner)
        with patch("app.runtime.beads.ready", return_value=[issue]), \
                patch("app.runtime.beads.claim", side_effect=claim), \
                patch("app.runtime.beads.publish"), patch.object(worker, "launch", return_value="terminal"):
            engine.start(hook)
        run, = engine.store.runs()
        self.assertIn("Concurrency", engine.capacity(hook))
        engine.config["hooks"].clear()
        self.assertEqual(engine.hook(run), hook)
        self.assertEqual(engine.run_root(run), worker.SYSTEM)

    @patch("app.runtime.worker.launch", return_value="terminal")
    def test_default_specialist_task_does_not_require_dashboard_mentions(self, launch):
        message = "On this node all agents must use claude"
        issue = dict(id="w", title=message, description=message, issue_type="task", labels=["action:configure"])
        self.assertEqual({"kind": "new"}, self.engine.prompt(message, "a"*32))
        with patch("app.runtime.beads.ready", return_value=[issue]), \
                patch("app.runtime.beads.claim", side_effect=lambda _, owner, rows:
                      dict(issue, status="in_progress", assignee=owner)), patch("app.runtime.beads.publish"):
            self.engine.start(self.engine.config["hooks"][config.SPECIALIST])
        request = launch.call_args.args[1]
        text = worker.prompt(worker.SYSTEM, request["action"], request["agents"][config.SPECIALIST], request["task"])
        self.assertIn(message, text)
        self.assertNotIn("context.agents", text)
        self.assertNotIn("context.message", text)
        self.assertIn("All agents on this Kapsulate node", text)

    @patch("app.runtime.worker.launch", return_value="terminal")
    def test_specialist_mentions_keep_their_scope_even_with_a_global_request(self, launch):
        self.engine.prompt("@agent:planner switch all agents to Claude", "a"*32)
        request = launch.call_args.args[1]
        text = worker.prompt(worker.SYSTEM, request["action"], request["agents"][config.SPECIALIST],
                             dict(context=request["context"], input={}))
        self.assertIn("context.agents", text)
        self.assertIn("context.hooks", text)
        self.assertIn("context.monitors", text)
        self.assertNotIn("All agents on this Kapsulate node", text)
        self.assertEqual([dict(name="planner", scope="workflow")], request["context"]["agents"])

    def test_engine_attempts_do_not_consume_user_workflow_budget(self):
        e = self.engine
        e.config["limits"]["max_runs_per_task"] = 1
        for hook in ("intake", "classify"):
            run = dict(run_id=hook, hook=hook, task="x", status="completed", system_hook=e.config["hooks"][hook])
            e.store.save(run)
            self.assertFalse(e.capacity(e.config["hooks"]["classify"], "x"))
            self.assertFalse(e.capacity(e.config["hooks"]["initialize-task"], "x"))
            e.store.archive(run)
        self.assertEqual(0, e.store.archived("x", "global"))

    def test_engine_owns_routing_with_or_without_a_user_definition(self):
        path = self.template / "workflow.yaml"
        path.write_text("agents: {}\nhooks: []\n")
        self.assertFalse(self.engine.reload())
        hooks = self.engine.config["hooks"]
        self.assertEqual({"intake", "classify", "operate", "complete-operation-request",
                          "complete-split-request", "workflow-specialist"}, set(hooks))
        self.assertTrue(all(h["system"] for h in hooks.values()))
        self.assertIn("operations", self.engine.system_agents)
        self.assertNotIn("operations", self.engine.config["agents"])
        path.write_text("bad: yaml")
        fresh = Engine(self.home, self.home)
        self.addCleanup(fresh.store.db.close)
        self.assertFalse(fresh.loaded)
        self.assertEqual(hooks, fresh.config["hooks"])

    def test_system_agents_cannot_be_redefined_or_embedded_in_pipelines(self):
        path = self.template / "workflow.yaml"
        original = path.read_text()
        for invalid in [original.replace("planner:", "task-classifier:"),
                        original.replace("agent: planner", "agent: workflow-specialist"),
                        original.replace("planner:", "operations:"),
                        original.replace("name: plan\n", "name: classify\n"),
                        original.replace("every: [action:initialize], count: 1", "count: 0")]:
            path.write_text(invalid)
            with self.assertRaises(ValueError):
                config.load(self.template)

    def test_worker_commands_have_no_inherited_controlling_terminal(self):
        result = worker.invoke(
            [sys.executable, "-c", "import os; print(os.getsid(0) == os.getpid())"],
            "", self.home, os.environ.copy(), 5)
        self.assertEqual(result.strip(), "True")

    @unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen is required")
    def test_pinned_github_host_key_matches_published_fingerprint(self):
        key = SOURCE / "app/ssh_known_hosts"
        result = subprocess.check_output(["ssh-keygen", "-lf", str(key)], text=True)
        self.assertIn("SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU", result)
        self.assertIn("github.com ssh-ed25519 ", key.read_text())

    def test_examples_are_the_actual_template(self):
        doc = (SOURCE / "docs/default-workflow.md").read_text()
        self.assertEqual(doc.split("```yaml\n")[1].split("```")[0],
                         (self.template / "workflow.yaml").read_text())

    def test_agent_runners_use_automatic_approval(self):
        request = dict(root=str(self.template), cwd=str(self.home), run_id="run-test",
                       owner=None, timeout=30, task={"id": "test"},
                       action={"agent": "planner"}, output="schemas/planning.json")
        for runner, flag in (("codex", "--approve-for-me"), ("claude", "--permission-mode")):
            with self.subTest(runner=runner):
                request["agents"] = {"planner": dict(runner=runner, model="test")}
                def invoke(cmd, *args, umask=-1):
                    self.assertEqual(umask, -1)
                    if runner == "codex":
                        Path(cmd[cmd.index("--output-last-message") + 1]).write_text("{}")
                        return "{}"
                    return '{"structured_output": {}}'
                with patch.object(worker, "require_herdr") as verify, \
                     patch.object(worker, "prompt", return_value="task"), \
                     patch.object(worker, "invoke", side_effect=invoke) as call, \
                     patch.object(worker.maintenance, "usage", return_value={}):
                    worker.execute(self.home, request)
                verify.assert_called_once_with(request["run_id"])
                cmd = call.call_args.args[0]
                self.assertIn(flag, cmd)
                if runner == "claude":
                    self.assertEqual("auto", cmd[cmd.index(flag) + 1])
                    self.assertFalse(any(arg.startswith("Bash(bd") for arg in cmd))

    def test_reject_unknown_fields_and_keep_working_config(self):
        yaml = self.template / "workflow.yaml"
        text = yaml.read_text()
        for bad in ["errors: {retry: 1}\n" + text, text.replace("add:", "set:"),
                    text.replace("action:review", "action:develop"),
                    text.replace("schemas/publish.json", "absent.json"),
                    text.replace("approved", "blocked"),
                    text.replace("runner: codex", "runner: other")]:
            yaml.write_text(bad)
            self.assertTrue(self.engine.reload())
            self.assertEqual(len(self.engine.config["hooks"]), 26)
        yaml.write_text(text)
        self.assertFalse(self.engine.reload())

    def test_disjoint_selectors_for_all_hooks(self):
        path = self.template / "workflow.yaml"
        text = path.read_text()
        extra = """
  - name: second
    on: task.created
    when: {labels: {count: 0}}
    run: {transition: {status: open}}
    output: schemas/transition.json
"""
        path.write_text(text + extra)
        with self.assertRaisesRegex(ValueError, "intake and second on task.created"):
            config.load(self.template)
        path.write_text(text + extra.replace("task.created", "task.available").replace("count: 0", "any: [action:review]"))
        with self.assertRaisesRegex(ValueError, "review and second"):
            config.load(self.template)
        for field in ("from", "to", "status", "hook", "agent"):
            a = extra.replace("task.created", "run.completed").replace("count: 0", "count: 1")
            path.write_text(text + a.replace("when: {", "when: {" + field + ": a, ")
                            + a.replace("second", "third").replace("when: {", "when: {" + field + ": b, "))
            config.load(self.template)

    def test_cursor_and_reaction_persist_together(self):
        hooks = self.engine.config["hooks"]
        issue = dict(id="x", issue_type="task", status="open")
        row = dict(op="create", seq=22, issue_id="x", issue=issue)
        self.engine.store.ingest(hooks, [row, row])
        db = Store(self.home / "runtime/state.sqlite")
        self.addCleanup(db.db.close)
        self.assertEqual(22, db.get("cursor"))
        self.assertEqual(1, len(db.pending()))
        self.assertEqual("intake", db.pending()[0][1]["name"])

    @patch("app.runtime.admission.available_percent", return_value=80)
    def test_capacity_is_shared_between_hooks_and_pauses_persist(self, memory):
        def warm_up(engine):
            with patch("app.runtime.admission.time.monotonic", return_value=engine.admission.changed) as clock:
                for _ in range(6):
                    clock.return_value += 15
                    engine.sample_capacity()

        warm_up(self.engine)
        hook = self.engine.config["hooks"]["review"]
        for n in range(2):
            self.engine.store.save(dict(run_id=str(n), task=str(n), status="running",
                                        hook="other", agents=["reviewer"]))
        # Preparation consumes a script slot. The next stage needs a reviewer slot.
        self.assertFalse(self.engine.capacity(hook))
        stages = config.slots(hook["run"])
        self.assertEqual([[None], ["reviewer"], [None]], stages)
        self.assertIn("Concurrency for reviewer", self.engine.room(stages[1], self.engine.store.runs()))
        self.engine.pause("runner:codex", True)
        after = Engine(self.home, self.home)
        self.addCleanup(after.store.db.close)
        self.assertIn("ramping up", after.capacity(after.config["hooks"]["verify"]))
        warm_up(after)
        self.assertIn("Pause", after.capacity(hook))
        self.assertIn("Pause", after.capacity(after.config["hooks"]["develop"]))
        self.assertFalse(after.capacity(after.config["hooks"]["verify"]))

    def test_only_reviewed_output_advances(self):
        hook = self.engine.config["hooks"]["review"]
        with self.assertRaises(worker.ValidationError):
            worker.check(self.template, hook["output"], {"verdict": "approved"})
        with self.assertRaises(ValueError):
            outcome(hook, {"verdict": "unknown"})
        branch = outcome(hook, {"verdict": "changes_requested"})
        self.assertEqual({"status": "closed", "unassign": True}, branch["transition"])

    def test_fixed_retry_policy_and_suspension(self):
        engine = self.engine
        run = dict(run_id="r", owner="r", hook="plan", task="x", agent="planner",
                   runner="claude", attempt=1, status="running")
        with patch("app.runtime.beads.publish"), patch("app.runtime.beads.show",
                return_value={"assignee": "r"}), patch("app.runtime.beads.update") as update:
            engine.fail(run, worker.error("rate_limit", "429")["error"])
            self.assertEqual("waiting", run["status"])
            update.assert_not_called()
            run["attempt"] = 3
            engine.fail(run, worker.error("provider_unavailable", "503")["error"])
            self.assertEqual("failed", run["status"])
            self.assertEqual("blocked", update.call_args.args[1]["status"])
            engine.fail(run, worker.error("authentication_error", "401")["error"])
            self.assertEqual({"runner:claude"}, engine.pauses)

    def test_failure_is_published_on_the_task_before_blocking(self):
        run = dict(run_id="r", owner="r", hook="develop", task="x", agent="developer",
                   runner="codex", attempt=1, status="running")
        error = worker.error("process_error", "Permission denied")["error"]
        with patch("app.runtime.beads.publish") as publish, \
                patch("app.runtime.beads.show", return_value={"assignee": "r"}), \
                patch("app.runtime.beads.update") as update:
            self.engine.fail(run, error)
        self.assertEqual("x", publish.call_args.args[0])
        self.assertEqual(error, publish.call_args.args[1]["error"])
        self.assertEqual("failed", publish.call_args.args[1]["status"])
        self.assertEqual("blocked", update.call_args.args[1]["status"])

    def test_observer_does_not_consume_own_output(self):
        store = self.engine.store
        row = dict(op="comment", issue={"id": "i"}, issue_id="i", seq=8,
                   comment={"text": json.dumps(dict(kapsulate=1, hook="log", status="completed"))})
        store.ingest({"log": {"on": "run.completed"}}, [row])
        self.assertEqual([], store.pending())

    @patch("app.runtime.admission.available_percent", return_value=80)
    def test_composite_capacity_persists_and_releases_between_stages(self, memory):
        agent = dict(name="p", agent="planner")
        action = {"sequence": [agent, dict(name="group", parallel=[dict(name="script", script="x"),
                                                                    dict(name="d", agent="developer")])]}
        stages = config.slots(action)
        self.assertEqual(stages, [["planner"], [None, "developer"]])
        self.assertEqual(config.slots({"transition": {}}), [[]])
        e = self.engine
        e.config["limits"]["concurrency"] = 2
        with patch("app.runtime.admission.time.monotonic", return_value=e.admission.changed + 15):
            e.sample_capacity()
        e.store.save(dict(run_id="r", task="x", hook="mixed", agents=["planner", "developer"],
                          slots=stages[0], stages=stages, status="running"))
        e.store.save(dict(run_id="s", task="y", hook="other", agents=[], slots=[None], status="running"))
        self.assertFalse(e.reserve_stage("r", 1))
        self.assertEqual([], e.store.run("r")["slots"])
        self.assertIn("Node concurrency", e.capacity(e.config["hooks"]["plan"]))
        self.assertFalse(e.room(["planner"], e.store.runs()))
        e.store.save(dict(run_id="s", status="completed", hook="other"))
        self.assertTrue(e.reserve_stage("r", 1))
        self.assertIn("Global", e.capacity(e.config["hooks"]["review"]))
        self.assertEqual([None, "developer"], e.store.runs()[-1]["slots"])

    def test_impossible_parallel_rejected(self):
        path = self.template / "workflow.yaml"
        text = path.read_text().replace("run:\n      - agent: planner\n        output: schemas/planning.json\n      - script: scripts/plan-result.py\n        output: schemas/planning.json", """run:
      parallel:
        - {name: one, agent: planner, output: schemas/planning.json}
        - {name: two, agent: planner, output: schemas/planning.json}
    output: schemas/planning.json""")
        path.write_text(text)
        with self.assertRaisesRegex(ValueError, "concurrency for planner"):
            config.load(self.template)
        path.write_text(text.replace("parallel:", "sequence:"))
        config.load(self.template)

    def test_metrics_and_retention_preserve_pending_and_limits(self):
        from app.runtime.maintenance import DAY, usage
        import time
        store = self.engine.store
        raw = '{"type":"turn.completed","usage":{"input_tokens":3,"cached_input_tokens":1}}'
        metric = usage("codex", raw + "\n" + raw)
        self.assertEqual(metric, dict(input_tokens=6, cached_tokens=2, output_tokens=None))
        self.assertEqual(usage("claude", {"usage": {"cache_read_input_tokens": 9}})["cached_tokens"], 9)
        for i, status in enumerate(["completed", "waiting", "failed", "running"]):
            key = "run-" + str(i)*16
            folder = self.engine.state / key
            folder.mkdir()
            (folder / "stderr.log").write_text("test")
            store.save(dict(run_id=key, hook="develop", task="x", status=status, agents=["developer"],
                            usage=[dict(metric, agent="developer")], finished=time.time()-100*DAY,
                            started=time.time()-101*DAY))
        rows = self.engine.command(dict(command="stats", agent="developer"))
        self.assertEqual(rows[0]["input_tokens"], 24)
        self.assertEqual(self.engine.command(dict(command="stats", since="7d")), [])
        self.assertEqual(self.engine.command(dict(command="storage"))["reclaimable_bytes"], 8)
        self.assertEqual(self.engine.command(dict(command="cleanup", dry_run=True))["bytes"], 16)
        self.engine.command(dict(command="cleanup"))
        self.assertEqual(self.engine.command(dict(command="storage"))["bytes"], 8)
        self.assertEqual(store.archived("x", "agent:developer"), 2)
        self.assertEqual(store.archived("x", "hook:develop"), 2)
        self.assertEqual(store.archived("x", "global"), 2)
        self.assertEqual({r["status"] for r in store.runs()}, {"running", "waiting"})

    def test_question_title_fits_beads_and_answer_keeps_the_entire_question(self):
        from app.runtime import beads
        cases = [
            ("Ω" * 250, "Ω" * 250),
            ("x" * 501, "x" * 497 + "…"),
            ("a" * 496 + "🌍What should we do?", "a" * 496 + "…"),
            ("Which option?\n" + "Ω" * 355, "Which option?…"),
        ]
        for text, expected in cases:
            with self.subTest(size=len(text.encode())), patch.object(beads, "bd") as bd:
                bd.side_effect = [[], {"id": "q"}, None]
                options = ["One", "Two"] if "\n" not in text else []
                beads.ask("root", "run", {"text": text, "options": options} if options else text)
                args = bd.call_args_list[1].args
                title = args[args.index("--title") + 1]
                self.assertLessEqual(len(title.encode()), 500)
                self.assertEqual(title, expected)
                self.assertIn(text + ("\n\n- One\n- Two" if options else ""),
                              args[args.index("--description") + 1])
                row = dict(title=title, status="closed", close_reason="Two")
                if "--metadata" in args:
                    row["metadata"] = json.loads(args[args.index("--metadata") + 1])
                self.assertEqual(options, row.get("metadata", {}).get("question_options", []))
                with patch.object(beads, "questions", return_value=[row]):
                    self.assertEqual(beads.answers({}), [dict(question=text, answer="Two")])

    def test_created_tasks_and_subtasks_preserve_overlong_titles(self):
        from app.runtime import beads
        item = dict(key="k", title="Ω" * 251, description="Details")
        with patch.object(beads, "bd") as bd, patch.object(beads, "show", return_value={"status": "open"}):
            bd.side_effect = [[], {"id": "a"}, [], {"id": "b"}]
            beads.create_tasks({"from": "items", "identity": "key"}, {"items": [item]},
                               {"hook": "test", "run_id": "run"})
            beads.split("root", "run", [item], {})
            for call in (bd.call_args_list[1], bd.call_args_list[3]):
                args = call.args
                self.assertLessEqual(len(args[args.index("--title") + 1].encode()), 500)
                description = args[args.index("--description") + 1]
                self.assertIn("Details", description)
                self.assertIn(item["title"], description)

    def test_serial_groups_follow_topological_order(self):
        from app.runtime import beads
        children = [dict(key=k, title=k, repo=r, depends_on=d) for k, r, d in
                    [("b", "api", ["ui"]), ("a", "api", []), ("ui", "web", [])]]
        calls = {}
        def create(cmd, *args):
            if cmd == "children":
                return []
            name = args[args.index("--title")+1]
            calls[name] = {args[i+1] for i, a in enumerate(args) if a == "--deps"}
            return {"id": name}
        with patch.object(beads, "bd", create), patch.object(beads, "show", return_value={"status": "open"}):
            beads.split("root", "run", children, {"serial_by": "repo"})
        self.assertEqual(calls, {"ui": set(), "a": set(), "b": {"a", "ui"}})

    def test_split_requires_nonempty_descriptions_and_criteria_per_unit(self):
        unit = dict(key="a", title="Search", repo=".", description="Filter by title",
                    acceptance_matrix=[dict(inventory_id="i", criterion=1, scenario="Search", expected="Match", check="Query")],
                    dependency_reasons=[], acceptance_criteria=["Only matching results appear"], write_paths=[], provides_contracts=[], requires_contracts=[], depends_on=[])
        plan = dict(title="Search", action="split", repo=".", summary="Filter and sort",
                    question=None, exclusions=[], acceptance_matrix=[], acceptance_criteria=["Results match the query"])
        for update in ({}, {"description": " "}, {"acceptance_criteria": []}, {"acceptance_criteria": [" "]}):
            current = dict(unit, **update)
            if not update:
                del current["description"]
            with self.subTest(update=update), self.assertRaises(worker.ValidationError):
                worker.check(self.template, "schemas/planning.json", dict(plan, subtasks=[unit, current]))

    def test_functional_constraints_enforced_after_runner(self):
        plan = dict(title="Feature", action="implement", repo=".", question=None, summary="plan", exclusions=[], subtasks=[],
                    acceptance_criteria=["result"],
                    acceptance_matrix=[dict(inventory_id="i", criterion=1, scenario="Run", expected="result", check="test")])
        dev = dict(status="implemented", repo="app", summary="ok", evidence=[], tests=["pytest"], source_branch="x",
                   target_branch="main", source_commit="a"*40, question=None)
        review = dict(verdict="approved", question=None, repo="app", summary="ok", resolved=[], findings=[],
                      assessments=[dict(case_id="C1", outcome="passed", evidence="test")],
                      reviewed_run="run-x", reviewed_commit="a"*40)
        cases = [("planning", plan, [dict(acceptance_matrix=[]), dict(repo=None), dict(repo="../app"), dict(action="split"),
                                     dict(action="needs_input", question="  ")]),
                 ("implementation", dev, [dict(source_commit=None), dict(source_branch=" "), dict(tests=[])]),
                 ("review", review, [dict(reviewed_commit=""), dict(verdict="changes_requested"),
                                     dict(verdict="needs_input", question=" ")])]
        for name, value, invalid in cases:
            path = "schemas/" + name + ".json"
            worker.check(self.template, path, value)
            for updates in invalid:
                with self.subTest(updates=updates), self.assertRaises(worker.ValidationError):
                    worker.check(self.template, path, value | updates)

    def test_manual_specialist_honors_all_pauses_before_reading_task(self):
        engine = self.engine
        system_agents.configure(engine.state, config.SPECIALIST, "codex", "kapsulate-model")
        request = dict(command="run", agent="workflow-specialist", task="x")
        with patch("app.runtime.beads.show") as show:
            for scope in ("global", "runner:codex", "agent:workflow-specialist", "hook:workflow-specialist"):
                engine.pause(scope, True)
                with self.subTest(scope=scope), self.assertRaisesRegex(ValueError, scope):
                    engine.command(request)
                engine.pause(scope, False)
            show.assert_not_called()
        self.assertEqual(engine.store.runs(), [])

    def test_specialist_settings_are_independent_and_survive_restart(self):
        e = self.engine
        e.pause("runner:claude", True)
        system_agents.configure(e.state, config.SPECIALIST, "codex", "chosen-model")
        self.assertEqual(e.command({"command": "agents"})[worker.SPECIALIST]["model"], "chosen-model")
        (self.template / "workflow.yaml").unlink()
        restarted = Engine(self.home, self.home)
        self.addCleanup(restarted.store.db.close)
        self.assertFalse(restarted.loaded)
        with patch("app.runtime.beads.show", return_value={"id": "x"}), \
                patch("app.runtime.beads.publish"), patch.object(worker, "launch", return_value="terminal") as launch:
            restarted.command(dict(command="run", agent=worker.SPECIALIST, task="x"))
            request = launch.call_args.args[1]
            self.assertEqual(request["agents"][worker.SPECIALIST]["runner"], "codex")
            self.assertEqual(request["agents"][worker.SPECIALIST]["model"], "chosen-model")
            self.assertEqual(request["output"], "specialist.json")
            self.assertEqual(restarted.pauses, {"runner:claude"})

    def test_invalid_specialist_config_does_not_dispatch_or_break_workflow(self):
        e = self.engine
        saved = system_agents.configure(e.state, config.SPECIALIST, "codex", "chosen-model")
        for runner, model in [("other", "x"), ("codex", None), (None, "x"), ("claude", " ")]:
            with self.assertRaises(ValueError):
                system_agents.configure(e.state, config.SPECIALIST, runner, model)
            self.assertEqual(system_agents.read(e.state, config.SPECIALIST), saved)
        path = e.state / "workflow-specialist.yaml"
        for text in ("bad: [", "runner: codex", "runner: invalid\nmodel: x", "runner: codex\nmodel: x\nprompt: y"):
            path.write_text(text)
            self.assertTrue(e.command({"command": "status"})["specialist_error"])
            self.assertIn("workflow-specialist.yaml", e.capacity(e.config["hooks"]["workflow-specialist"]))
            with self.assertRaisesRegex(ValueError, "workflow-specialist.yaml"):
                e.command(dict(command="run", agent=worker.SPECIALIST, task="x"))
            self.assertFalse(e.capacity(e.config["hooks"]["plan"]))
        path.write_text("runner: claude\nmodel: sonnet\n")
        self.assertEqual(e.command({"command": "agents"})[worker.SPECIALIST]["model"], "sonnet")
        self.assertFalse(e.command({"command": "status"})["specialist_error"])

    def test_ask_opens_with_context_and_keeps_the_decision_separate(self):
        from app.runtime import beads
        issue = dict(id="dev", title="Restore uploads", description="Internal work notes")
        context = "An upload can stop when you lose the connection. We can resume it or start over."
        for question, summary, expected in [
                (dict(text="Resume uploads?", options=["Resume", "Start over"], decision_key="uploads:resume"),
                 context, context + "\n\nResume uploads?\n\n- Resume\n- Start over"),
                ("Which folder?", "The recovered files need a destination.",
                 "The recovered files need a destination.\n\nWhich folder?"),
                ("Which folder?", None, "Restore uploads\n\nWhich folder?")]:
            with self.subTest(question=question), patch.object(beads, "show", return_value=issue), \
                    patch.object(beads, "bd", side_effect=[[], [], {"id": "q"}, None]) as bd, \
                    patch.object(beads, "update"):
                beads.apply("dev", "r", {"ask": {"from": "choice"}}, dict(choice=question, summary=summary))
                args = bd.call_args_list[2].args
                self.assertEqual(expected + "\n\n@dev", args[args.index("--description") + 1])
                self.assertEqual(question if isinstance(question, str) else question["text"],
                                 args[args.index("--title") + 1])
                if isinstance(question, dict):
                    metadata = json.loads(args[args.index("--metadata") + 1])
                    self.assertEqual(question["decision_key"], metadata["decision_key"])
                    self.assertEqual(question["options"], metadata["question_options"])

    def test_sibling_questions_share_a_real_blocker_and_keep_unrelated_decisions_separate(self):
        from app.runtime import beads
        rows, links = [], []
        def bd(op, *args, **kwargs):
            if op == "list":
                return [] if "--label" in args else rows
            if op == "create":
                row = dict(id="q" + str(len(rows)), status="open", title=args[args.index("--title")+1],
                           labels=["awaiting-human"], metadata=json.loads(args[args.index("--metadata")+1]))
                rows.append(row)
                return row
            self.assertEqual(op, "dep")
            links.append(args[1:])

        def ask(task, root, options):
            issue = dict(id=task, metadata=dict(initiative=root, repo="app"))
            beads.ask(task, task, dict(text="Which target for BFF?", options=options), issue=issue,
                      summary=f"Different explanation for {task}")

        with patch.object(beads, "bd", bd), patch.object(beads, "show", return_value={}):
            ask("a", "root", ["A", "B"])
            ask("b", "root", ["A", "B"])
            rows[0].update(status="closed", close_reason="A")
            ask("c", "root", ["A", "B"])
            ask("d", "other", ["A", "B"])
            ask("e", "root", ["A", "C"])
        self.assertEqual(links, [("a", "q0"), ("b", "q0"), ("c", "q0"), ("d", "q1"), ("e", "q2")])

    def test_same_target_and_decision_key_link_concurrent_paraphrases_to_one_question(self):
        from app.runtime import beads
        existing = dict(id="decision", title="Wait for main or use the reviewed baseline?",
                        status="open", labels=["awaiting-human"],
                        metadata=dict(decision_scope=["investigation", "app"],
                                      question_options=["Wait", "Advance"],
                                      decision_key="git-base:app:main:abcdef"))
        source = dict(metadata=dict(kapsulate_origin=dict(scope=dict(hook="investigate", task="investigation"))))
        issue = dict(id="dev", metadata=dict(initiative="second", repo="app"))
        question = dict(text="Use the BFF commit now?", options=["Advance", "Wait"],
                        decision_key="git-base:app:main:abcdef")
        with patch.object(beads, "show", return_value=source), patch.object(beads, "bd") as bd:
            bd.side_effect = [[], [existing], None]
            beads.ask("dev", "run", question, issue=issue)
            bd.assert_called_with("dep", "add", "dev", "decision", raw=True)
            self.assertFalse(any(call.args[0] == "create" for call in bd.call_args_list))

    def test_questions_from_before_decision_scopes_are_found_by_dependency(self):
        from app.runtime import beads
        old = dict(id="old", title="What baseline?", labels=["awaiting-human"], status="closed", close_reason="main")
        dev = dict(id="dev", metadata=dict(initiative="root", repo="app"),
                   dependencies=[dict(type="blocks", depends_on_id="old")])
        with patch.object(beads, "bd", side_effect=[[old], [dev]]), patch.object(beads, "show", return_value={}):
            self.assertEqual([q["answer"] for q in beads.decisions(["root", "app"])], ["main"])
