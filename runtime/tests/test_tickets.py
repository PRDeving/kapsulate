import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime import beads, tickets
from app.runtime.engine import Engine
from app.runtime.replication import task_view


def action(key, op, text=""):
    return dict(id=key, action=op, text=text)


class TicketPrompts(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(Path(__file__).resolve().parents[1] / "workflows/default", home / "workflow")
        self.engine = Engine(home, home)
        self.addCleanup(self.engine.store.db.close)
        self.launch = self.enterContext(patch("app.runtime.worker.launch", return_value="terminal"))
        self.enterContext(patch.object(beads, "bd", side_effect=self.bd))
        self.rows = {key: dict(id=key, title=key, issue_type="task", status="open", revision="1")
                     for key in ("p-1.1", "p-1.1.1", "p-1.1.1.1", "p-2", "q-1")}
        self.rows["q-1"]["issue_type"] = "question"
        self.rows["p-1.1"].update(description="Original", labels=["frontend"])
        self.rows["p-1.1.1"].update(metadata={"repo": "frontend"}, parent="p-1.1")
        self.rows["p-1.1.1.1"].update(parent="p-1.1.1", status="closed")
        self.rows["p-2"].update(labels=["backend"])
        self.tree = ["p-1.1", "p-1.1.1", "p-1.1.1.1"]
        self.writes = []
        self.comments = {key: [] for key in self.rows}

    def bd(self, op, *args, **kwargs):
        if op == "list":
            return list(self.rows.values())
        if op == "show":
            return [self.rows[key] for key in args if key in self.rows]
        if op == "comments":
            if args[0] != "add":
                if args[0] not in self.rows:
                    raise RuntimeError("Missing ticket")
                return self.comments[args[0]]
            _, key, flag, source = args
            self.assertEqual("--file", flag)
            text = Path(source).read_text()
            rows = self.comments[key]
            comment = dict(id=f"{key}-{len(rows)}", author=kwargs["actor"], text=text)
            rows.append(comment)
            return comment
        if op == "delete" and "--dry-run" in args:
            self.assertEqual(args, ("p-1.1", "--cascade", "--dry-run"))
            return dict(dry_run=True, would_delete=len(self.tree), would_delete_ids=self.tree,
                        would_orphan_ids=["p-2"])
        self.writes.append((op, *args))
        if op == "create":
            row = dict(id="p-new", status="open", metadata=json.loads(args[args.index("--metadata")+1]))
            self.rows[row["id"]] = row
            return row

    def test_node_send_creates_one_task_with_literal_body(self):
        message = "Line " + "x" * 120 + "\n$(date) 'hello'"
        with patch.object(beads, "bd", return_value={"id": "test-1"}) as create:
            reply = self.engine.command(dict(command="send", message=message))
        self.assertEqual({"task_id": "test-1"}, reply)
        create.assert_called_once()
        self.assertEqual("create", create.call_args.args[0])
        self.assertIn("--title=" + message[:99] + "…", create.call_args.args)
        self.assertEqual(message, create.call_args.kwargs["stdin"])
        self.launch.assert_not_called()

    def test_quick_answer_closes_only_the_selected_question_without_an_agent(self):
        question = self.rows["q-1"]
        for options, index in [(["Yes", "No"], 1), (["A", "B"], 2), (["main", "rama @p-2"], 2)]:
            question.update(metadata=dict(question_options=options))
            version = task_view(question, {}, True)["question_version"]
            reply = self.engine.send(f"/kapsulate-answer @q-1 {version} {index}")
            self.assertEqual({"answered": "q-1"}, reply)
            self.assertEqual(("close", "q-1", "--reason", options[index-1], "--if-revision", "1"), self.writes.pop())
        self.launch.assert_not_called()
        self.assertFalse(self.writes)

    def test_stale_busy_and_invalid_choices_never_become_prompts_or_new_tasks(self):
        question = self.rows["q-1"]
        question.update(metadata=dict(question_options=["Yes", "No"]))
        version = task_view(question, {}, True)["question_version"]
        message = f"/kapsulate-answer @q-1 {version} 1"
        with patch.object(self.engine, "busy_tickets", return_value=True), self.assertRaises(ValueError):
            self.engine.send(message)
        for invalid in (message[:-1] + "3", message.replace("q-1", "p-2"), message.replace("q-1", "unknown-3")):
            with self.assertRaises(ValueError):
                self.engine.send(invalid)
        for change in (dict(status="closed"), dict(title="Other"), dict(metadata={}),
                       dict(metadata=dict(question_options=["No", "Yes"]))):
            with patch.dict(question, change), self.assertRaises(ValueError):
                self.engine.send(message)
        self.assertFalse(self.writes)
        self.launch.assert_not_called()

    def test_node_send_routes_conversations_through_the_dispatcher(self):
        reply = self.engine.command(dict(command="send", message="Review @p-2"))
        self.assertEqual(["p-2"], reply["tickets"])
        self.assertTrue(reply["run_id"])
        self.launch.assert_called_once()
        self.assertFalse(self.writes)

    def test_node_send_never_turns_rejections_into_tasks(self):
        for message in ("@hook:", "@unknown-42", " ", "x" * (3 * 1024 * 1024 + 1), "bad\x00"):
            with self.subTest(message=message[:16]), self.assertRaises(ValueError):
                self.engine.command(dict(command="send", message=message))
        self.assertFalse(self.writes)
        self.launch.assert_not_called()

    def test_limit_counts_original_utf8_bytes_and_allows_engine_intake_during_config_errors(self):
        self.engine.config_error = "invalid"
        message = "Ω" * (3 * 1024 * 1024 // 2)
        with patch.object(beads, "bd", return_value={"id": "p-long"}) as create:
            self.assertEqual({"task_id": "p-long"}, self.engine.send(message))
            self.assertEqual(message, create.call_args.kwargs["stdin"])
            for oversized in (message + " ", message + "a"):
                with self.assertRaises(ValueError):
                    self.engine.send(oversized)
                with self.assertRaises(ValueError):
                    self.engine.prompt(oversized, "a"*32)
            create.assert_called_once()

    def test_large_prompt_is_preserved_in_ticket_comments_and_agent_context(self):
        message = "@p-2 " + "📦" * 50000
        run = self.send(message)
        self.assertEqual(message, run["context"]["message"])
        self.assertEqual(message, json.loads(self.comments["p-2"][0]["text"])["text"])

    def send(self, message):
        for _ in range(2):
            receipt = self.engine.command(dict(command="prompt", message=message, request_id="a"*32))
        self.launch.assert_called_once()
        run, = self.engine.store.runs()
        self.assertEqual(receipt["run_id"], run["run_id"])
        self.assertEqual("ticket-assistant", run["agent"])
        self.assertEqual(run["context"], self.launch.call_args.args[1]["context"])
        return run

    def deliver(self, run, *actions):
        self.engine.deliver(run, self.engine.hook(run), dict(summary="Result", actions=list(actions)))
        return self.engine.store.get("conversations")[0]

    def test_each_mention_keeps_one_prompt_and_its_own_reply_after_archiving(self):
        message = "What remains for @p-1.1 and @p-2?\nReview @p-1.1."
        run = self.send(message)
        for key in ("p-1.1", "p-2"):
            prompt, = self.comments[key]
            self.assertEqual(message, json.loads(prompt["text"])["text"])
            self.assertIsNone(json.loads(prompt["text"])["reply_to"])
            self.assertEqual("prompt", json.loads(prompt["text"])["kind"])
        self.assertFalse(self.comments["p-1.1.1"])
        summary = "Full review. " * 200
        self.engine.deliver(run, self.engine.hook(run), dict(summary=summary, actions=[]))
        self.engine.store.archive(run)
        for key in ("p-1.1", "p-2"):
            prompt, reply = self.comments[key]
            self.assertEqual(prompt["id"], json.loads(reply["text"])["reply_to"])
            self.assertEqual(run["run_id"], reply["author"])
            record = json.loads(reply["text"])
            self.assertEqual("reply", record["kind"])
            self.assertEqual(summary, record["text"])
            self.assertEqual(run["run_id"], record["run_id"])

    def test_resume_partial_publication_never_reapplies_the_action(self):
        run = self.send("Add X to @p-1.1 and review @p-2")
        original = tickets.conversation_comment
        def interrupted(*args, **kwargs):
            comment_id = original(*args, **kwargs)
            if args[0] == "p-1.1":
                raise RuntimeError("Lost connection after write")
            return comment_id
        with patch.object(tickets, "conversation_comment", side_effect=interrupted):
            with self.assertRaises(RuntimeError):
                self.deliver(run, action("p-1.1", "append", "X"), action("p-2", "none"))
        self.engine.manage(set())
        self.assertEqual("completed", self.engine.store.runs()[0]["status"])
        self.assertEqual(["update"], [write[0] for write in self.writes])
        for key in run["tickets"]:
            self.assertEqual(2, len(self.comments[key]))

    def test_interrupted_prompt_is_completed_before_launching_once(self):
        message = "Compare @p-1.1 and @p-2"
        original = tickets.conversation_comment
        def interrupted(key, *args):
            if key == "p-2":
                raise RuntimeError("Connection lost")
            return original(key, *args)
        with patch.object(tickets, "conversation_comment", side_effect=interrupted):
            with self.assertRaises(RuntimeError):
                self.engine.prompt(message, "a"*32)
        self.launch.assert_not_called()
        self.engine.manage(set())
        self.launch.assert_called_once()
        run, = self.engine.store.runs()
        for key in run["tickets"]:
            prompt, = self.comments[key]
            self.assertEqual(prompt["id"], run["prompt_ids"][key])

    def test_rejected_prompt_leaves_no_comments(self):
        self.assertEqual({"rejected": "unknown"}, self.engine.prompt("@p-2 @missing-1", "a"*32))
        self.assertFalse(any(self.comments.values()))

    def test_external_deletion_does_not_block_replies_to_other_tickets(self):
        run = self.send("Compare @p-1.1 and @p-2")
        del self.rows["p-1.1"]
        self.assertEqual("completed", self.deliver(run)["status"])
        _, reply = self.comments["p-2"]
        self.assertEqual("Result", json.loads(reply["text"])["text"])

    def test_failed_agent_replies_without_exposing_diagnostics(self):
        run = self.send("Query @p-2")
        self.engine.fail(run, dict(type="timeout", message="private diagnostic"))
        prompt, reply = self.comments["p-2"]
        self.assertEqual(prompt["id"], json.loads(reply["text"])["reply_to"])
        self.assertTrue(json.loads(reply["text"])["failed"])
        self.assertNotIn("private diagnostic", str(self.comments))

    def test_explicit_tree_uses_only_previewed_descendants(self):
        run = self.send("Delete @p-1.1 and all its descendants")
        self.assertEqual(run["tickets"], ["p-1.1"])
        result = self.deliver(run, action("p-1.1", "delete_tree"))
        self.assertEqual([("delete", *self.tree, "--force")], self.writes)
        self.assertEqual(1, len(self.comments["p-1.1"]))
        self.assertIn("p-1.1.1.1", result["summary"])

    def test_assistant_can_choose_tree_for_derived_tasks_with_a_leading_mention(self):
        run = self.send("@p-1.1 delete this task and all its descendants")
        self.assertIn("delete_tree", run["context"]["permissions"])
        self.assertEqual(set(run["trees"]["p-1.1"]), set(self.tree))
        self.assertFalse(self.writes)
        self.deliver(run, action("p-1.1", "delete_tree"))
        self.assertEqual([("delete", *self.tree, "--force")], self.writes)

    def test_referenced_operation_goes_to_intake_once_without_changing_references(self):
        message = "Stop Docker Compose for @p-1.1 and @p-2 without deleting volumes"
        run = self.send(message)
        actions = [action("p-1.1", "create_operation"), action("p-2", "none")]
        receipt = self.deliver(run, *actions)
        self.assertIn("p-new", receipt["summary"])
        self.assertEqual(["p-new"], run["reported_tasks"])
        self.deliver(run, *actions)
        create, = self.writes
        self.assertEqual("create", create[0])
        self.assertEqual(message, create[create.index("--description")+1])
        self.assertNotIn("--labels", create)
        self.assertEqual(["p-1.1", "p-2"], self.rows["p-new"]["metadata"]["references"])
        for key in run["tickets"]:
            _, reply = self.comments[key]
            self.assertEqual(receipt["summary"], json.loads(reply["text"])["text"])

    def test_normal_request_goes_to_intake(self):
        run = self.send("Create a task to update the component in @p-1.1")
        self.deliver(run, action("p-1.1", "create_task"))
        create, = self.writes
        self.assertEqual("create", create[0])
        self.assertNotIn("--labels", create)

    def active_initiative(self):
        self.rows["p-1.1"]["labels"] = ["role:initiative"]
        self.rows["p-1.1.1"].update(labels=["role:unit"], status="closed",
                                    metadata=dict(initiative="p-1.1", repo="ui"))
        for key, label, status in (("p-1.1.2", "action:publish", "closed"),
                                   ("p-1.1.3", "action:cleanup", "deferred")):
            self.rows[key] = dict(id=key, parent="p-1.1", labels=[label], title=label,
                                  issue_type="task", status=status, revision="1")

    def test_change_in_open_pr_is_one_child_of_the_selected_unit(self):
        self.active_initiative()
        message = "@p-1.1 The input should show the current size"
        run = self.send(message)
        candidate, = run["context"]["correction_units"]
        self.assertEqual("p-1.1.1", candidate["unit"])
        for _ in range(2):
            self.deliver(run, action("p-1.1", "create_correction", candidate["unit"]))
        create, = self.writes
        self.assertEqual("p-1.1.1", create[create.index("--parent")+1])
        self.assertIn("--no-inherit-labels", create)
        self.assertEqual("action:correct", create[create.index("--labels")+1])
        self.assertEqual(message, create[create.index("--description")+1])

    def test_mentioning_a_phase_cannot_target_another_unit_or_a_finished_initiative(self):
        self.active_initiative()
        self.rows["p-1.1.4"] = dict(self.rows["p-1.1.1"], id="p-1.1.4")
        key = "p-1.1.1.1"
        run = self.send(f"Fix @{key}")
        with self.assertRaises(ValueError):
            self.deliver(run, action(key, "create_correction", "p-1.1.4"))
        self.rows["p-1.1"]["status"] = "closed"
        with self.assertRaises(beads.Stale):
            self.deliver(run, action(key, "create_correction", "p-1.1.1"))
        self.assertFalse(self.writes)
        context = tickets.conversation("New delivery", [key], corrections=True)["context"]
        self.assertNotIn("create_correction", context["permissions"])

    def test_independent_work_can_reference_an_open_pr_without_reopening_it(self):
        self.active_initiative()
        run = self.send("Create another editor like the one in @p-1.1")
        self.deliver(run, action("p-1.1", "create_task"))
        create, = self.writes
        self.assertNotIn("--parent", create)
        self.assertNotIn("--labels", create)

    def test_creation_cannot_supply_a_command_change_references_or_multiply_tickets(self):
        run = self.send("Check services for @p-1.1 and @p-2")
        for extra in [action("p-2", "delete"), action("p-2", "close", "OK"), action("p-2", "create_task")]:
            with self.assertRaises(ValueError):
                self.deliver(run, action("p-1.1", "create_operation"), extra)
        with self.assertRaises(ValueError):
            self.deliver(run, action("p-1.1", "create_operation", "Another command"), action("p-2", "none"))
        self.assertFalse(self.writes)

    def test_permissions_and_snapshot_do_not_depend_on_the_words_in_the_message(self):
        requests = ["@p-1.1 what is still pending?", "Delete @p-1.1", "Remove @p-1.1 and all work derived from it",
                    "Keep @p-1.1 and everything under it", "@p-1.1 とその配下を削除して"]
        with patch.object(tickets, "tree", side_effect=AssertionError("Premature delete preview")):
            runs = [tickets.conversation(message, ["p-1.1"]) for message in requests]
        for run in runs:
            self.assertEqual(run["context"]["permissions"], runs[0]["context"]["permissions"])
            self.assertEqual(run["trees"], runs[0]["trees"])
        self.assertFalse(self.writes)

    def test_agent_cannot_exceed_its_permissions_even_when_the_message_requests_a_tree(self):
        run = self.send("Delete @p-1.1 and its subtasks")
        run["context"]["permissions"].remove("delete_tree")
        with self.assertRaises(ValueError):
            self.deliver(run, action("p-1.1", "delete_tree"))
        self.assertFalse(self.writes)

    def test_plain_delete_cannot_expand(self):
        run = self.send("Delete @p-1.1")
        self.deliver(run, action("p-1.1", "delete"))
        self.assertEqual([("delete", "p-1.1", "--force", "--if-revision", "1")], self.writes)

    def test_tree_membership_and_revisions_must_still_match(self):
        run = self.send("Cascade delete @p-1.1")
        self.tree.append("p-2")
        with self.assertRaises(beads.Stale):
            self.deliver(run, action("p-1.1", "delete_tree"))
        self.tree.pop()
        self.rows["p-1.1.1"]["revision"] = "2"
        with self.assertRaises(beads.Stale):
            self.deliver(run, action("p-1.1", "delete_tree"))
        self.assertFalse(self.writes)

    def test_busy_grandchild_blocks_the_whole_deletion(self):
        run = self.send("Delete @p-1.1 and its subtasks")
        self.engine.store.save(dict(run_id="other", status="running", task="p-1.1.1.1"))
        result = self.deliver(run, action("p-1.1", "delete_tree"))
        self.assertEqual(result["status"], "busy")
        self.assertFalse(self.writes)

    def test_group_append_preserves_existing_text_and_only_checks_selected_tasks(self):
        run = self.send("Add X to all frontend tasks")
        tasks = {row["id"]: row for row in run["context"]["tickets"]}
        self.assertNotIn("q-1", tasks)
        self.assertEqual(["frontend"], tasks["p-1.1"]["labels"])
        self.assertEqual("frontend", tasks["p-1.1.1"]["repo"])
        self.rows["p-2"]["revision"] = "2"
        result = self.deliver(run, action("p-1.1", "append", "X"), action("p-1.1.1", "append", "X"))
        self.assertEqual("completed", result["status"])
        self.assertIn("p-1.1.1", result["summary"])
        self.assertNotIn("p-2", result["summary"])
        self.assertFalse(any(self.comments.values()))
        self.assertEqual([("update", "p-1.1", "--description", "Original\n\nX", "--if-revision", "1"),
                          ("update", "p-1.1.1", "--description", "X", "--if-revision", "1")], self.writes)

    def test_group_can_append_a_criterion_without_replacing_the_description(self):
        self.rows["p-2"]["acceptance_criteria"] = "Initial test"
        run = self.send("In all backend tasks add the acceptance criterion “No errors”")
        self.deliver(run, action("p-2", "append_criteria", "No errors"))
        self.assertEqual([("update", "p-2", "--acceptance", "Initial test\n\nNo errors",
                           "--if-revision", "1")], self.writes)

    def test_group_edits_check_busy_targets_before_the_first_write(self):
        run = self.send("Add X to all frontend tasks")
        self.engine.store.save(dict(run_id="other", status="running", task="p-1.1.1"))
        result = self.deliver(run, action("p-1.1", "append", "X"), action("p-1.1.1", "append", "X"))
        self.assertEqual("busy", result["status"])
        self.assertFalse(self.writes)

    def test_group_cannot_expand_permissions_or_partially_write_a_stale_plan(self):
        run = self.send("Add X to each frontend task")
        first = action("p-1.1", "append", "X")
        for invalid in (action("p-2", "delete"), action("p-2", "delete_tree"), action("p-2", "close", "X"),
                        action("p-2", "create_operation"), action("p-2", "create_task"),
                        action("q-1", "append", "X"), action("unknown-1", "append", "X"), first):
            with self.assertRaises(ValueError):
                self.deliver(run, first, invalid)
        self.rows["p-1.1.1"]["revision"] = "2"
        with self.assertRaises(beads.Stale):
            self.deliver(run, first, action("p-1.1.1", "append", "X"))
        self.assertFalse(self.writes)

    def test_no_matches_and_ordinary_briefs(self):
        for brief in ("Add a button to the frontend", "Create a task list", "Add a view for tasks",
                      "Add a filter to show all frontend tasks"):
            self.assertEqual({"kind": "new"}, self.engine.prompt(brief, "a"*32))
        self.rows.clear()
        run = self.send("Add X to all frontend tasks")
        self.assertEqual("completed", self.deliver(run)["status"])
        self.assertFalse(self.writes)
