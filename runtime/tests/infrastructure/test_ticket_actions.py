"""Run ticket actions on an isolated Beads database without a model."""
import contextlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime import beads, tickets
from app.runtime.store import Store


class TicketActions(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.chdir(folder))
        self.enterContext(patch.dict(os.environ, BEADS_DIR=str(folder / "beads")))
        beads.bd("init", "--server", "--stealth", "--skip-agents", "--skip-hooks",
                 "--non-interactive", "--prefix", "fixture", "--quiet", raw=True)
        self.addCleanup(beads.bd, "dolt", "stop", raw=True)
        self.assertEqual(beads.bd("where", raw=True).splitlines()[0], str(folder / "beads"))

    def test_closed_tasks_retain_the_closing_summary_with_or_without_a_claim(self):
        beads.setup()
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        for claimed in (True, False):
            task = beads.bd("create", "--title", "Resolution", "--type", "task")["id"]
            actor = "run-" + task
            owner = actor if claimed else None
            if claimed:
                beads.bd("update", task, "--claim", actor=actor, raw=True)
            result = dict(summary="Validated " + task, evidence="internal")
            beads.apply(task, actor, dict(transition=dict(status="closed", unassign=True)), result, owner)
            store.save(dict(run_id=actor, task=task, hook="check", status="completed", result=result))
            store.ingest({}, beads.events(store.get("cursor", 0)))
            store.reconcile({}, beads.bd("list", "--all", "--limit", 0), set())
            view = store.get("board:" + task)
            self.assertEqual(result["summary"], view["resolution"])
            self.assertNotIn("internal", json.dumps(view))

    def test_correction_in_open_pr_reuses_closed_unit_and_publication(self):
        self.check_correction(published=True)

    def test_correction_waits_for_current_verification_before_starting_another_round(self):
        self.check_correction(published=False)

    def check_correction(self, published):
        scripts = Path(__file__).resolve().parents[2] / "workflows/default/scripts"
        with patch.object(sys, "path", [str(scripts), *sys.path]):
            import correct

        def create(label, parent=None, deps=None, status="open", **meta):
            args = ["--parent", parent, "--no-inherit-labels"] if parent else []
            if deps:
                args.extend(["--deps", deps])
            return beads.bd("create", "--title", label, "--labels", label, "--type", "task",
                            "--status", status, "--metadata", json.dumps(meta), *args)["id"]

        root = create("role:initiative")
        unit = create("role:unit", root, initiative=root, repo="ui", plan="plan",
                      description="Edit sizes", acceptance_criteria=["Allow automatic mode"])
        verify = create("action:verify", unit, round=1)
        pub = create("action:publish", root, deps=unit, initiative=root)
        cleanup = create("action:cleanup", root, deps=pub, status="deferred", publication=pub)
        if published:
            for key in (verify, unit, pub):
                beads.bd("close", key, raw=True)

        message = f"@{root} The input should show the current size"
        run = dict(run_id="run-change", hook="ticket-assistant", request_id="request",
                   **tickets.conversation(message, [root], corrections=True))
        tickets.publish_prompts(run)
        result = dict(actions=[dict(id=root, action="create_correction", text=unit)])
        tickets.apply(run, result, lambda ids: False)
        request, = run["reported_tasks"]
        self.assertEqual(unit, beads.show(request)["parent"])
        if not published:
            beads.bd("update", request, "--claim", raw=True)
            self.assertEqual("waiting", correct.schedule(request)["status"])
            beads.update(beads.show(request), dict(status="open", unassign=True))
            self.assertNotIn(request, {row["id"] for row in beads.bd("ready")})
            beads.bd("close", verify, raw=True)
            self.assertIn(request, {row["id"] for row in beads.bd("ready")})
        with patch.object(correct, "check_delivery") as validate:
            for _ in range(2):
                self.assertEqual("scheduled", correct.schedule(request)["status"])
            self.assertEqual(int(published), validate.call_count)
        self.assertEqual("open", beads.show(unit)["status"])
        self.assertEqual("open", beads.show(pub)["status"])
        self.assertEqual("deferred", beads.show(cleanup)["status"])
        phases = [t for t in beads.bd("children", unit) if t["id"] not in (request, verify)]
        self.assertEqual(3, len(phases))
        for phase in phases:
            self.assertIn(message, phase["description"])
            self.assertEqual(root, phase["metadata"]["initiative"])
            self.assertEqual(2, phase["metadata"]["round"])
        beads.bd("close", request, raw=True)
        ready = {t["id"] for t in beads.bd("ready")}
        self.assertNotIn(pub, ready)
        self.assertEqual([["action:develop"]], [p["labels"] for p in phases if p["id"] in ready])

    def test_prompt_and_reply_use_real_comment_ids_and_keep_revision_checks(self):
        key = beads.bd("create", "--title", "Question", "--type", "task", "--description", "Text")["id"]
        message = f"Close @{key} with the reason “Resolved”"
        run = dict(run_id="run-fixture", **tickets.conversation(message, [key]))
        tickets.publish_prompts(run)
        tickets.publish_prompts(run)
        summary = "Closed.\n" + "Check passed. " * 200
        run["result"] = dict(summary=summary, actions=[dict(id=key, action="close", text="Resolved")])
        tickets.apply(run, run["result"], lambda ids: False)
        run["reply_status"] = "completed"
        tickets.publish_replies(run)
        tickets.publish_replies(run)
        comments = beads.bd("comments", key)
        self.assertEqual(2, len(comments))
        prompt, = [c for c in comments if c["author"] == "kapsulate-user"]
        reply, = [c for c in comments if c["author"] == run["run_id"]]
        self.assertEqual(message, json.loads(prompt["text"])["text"])
        self.assertEqual(prompt["id"], json.loads(reply["text"])["reply_to"])
        self.assertEqual(summary, json.loads(reply["text"])["text"])
        self.assertEqual("closed", beads.show(key)["status"])

    def test_large_prompt_and_agent_edits_survive_beads_round_trip(self):
        key = beads.bd("create", "--title", "Data", "--type", "task", "--description", "Base")["id"]
        text = "Ω" * 150000
        message = f"Add to @{key} {text}"
        run = dict(run_id="run-large", **tickets.conversation(message, [key]))
        tickets.publish_prompts(run)
        result = dict(summary="Updated", actions=[dict(id=key, action="append", text=text)])
        tickets.apply(run, result, lambda ids: False)
        self.assertEqual("Base\n\n" + text, beads.show(key)["description"])
        comment, = beads.bd("comments", key)
        self.assertEqual(message, json.loads(comment["text"])["text"])

    def test_group_edit_then_remove_only_the_named_tree(self):
        def create(name, *args):
            return beads.bd("create", "--title", name, "--type", "task", "--description", name, *args)["id"]

        root = create("Parent")
        child = create("Frontend", "--parent", root, "--labels", "frontend")
        grandchild = create("Closed", "--parent", child)
        other = create("Backend", "--deps", root)
        another = create("Frontend 2", "--metadata", '{"repo":"frontend"}')
        beads.bd("close", grandchild, raw=True)

        def deliver(message, actions):
            run = dict(run_id="fixture", **tickets.conversation(message, tickets.mentions(message)))
            tickets.apply(run, dict(summary="OK", actions=actions), lambda ids: False)

        deliver("Add X to all frontend tasks",
                [dict(id=key, action="append", text="X") for key in (child, another)])
        self.assertEqual("Frontend\n\nX", beads.show(child)["description"])
        self.assertEqual("Frontend 2\n\nX", beads.show(another)["description"])
        self.assertEqual("Backend", beads.show(other)["description"])
        deliver(f"@{root} delete this task and all its descendants",
                [dict(id=root, action="delete_tree", text="")])
        self.assertEqual({other, another}, {row["id"] for row in beads.bd("list", "--all", "--limit", 0)})
