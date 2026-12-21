import json
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from app.runtime import worker

FLOW = Path(__file__).resolve().parents[1] / "workflows/default"
with patch.object(sys, "path", [str(FLOW / "scripts"), *sys.path]):
    import delivery
    import integration
    import resolve
    import write_scope


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.meta = dict(initiative="root", unit="u", repo="app", plan="p", write_paths=["src"])
        self.ticket = dict(id="dev", parent="u", metadata=self.meta,
                           dependencies=[dict(id="q", issue_type="question", dependency_type="blocks")])
        self.unit = dict(id="u", parent="root", revision=7, status="open", labels=["role:unit"],
                         metadata=self.meta.copy())
        self.other = dict(self.unit, id="sibling", metadata=dict(self.meta, write_paths=["tests"]))
        self.files = ["tests/fixture.py"]

    def test_denial_free_text_and_wrong_scope_never_grant_files(self):
        result = dict(status="needs_input", repo="app", summary="Additional test file", source_branch=None,
                      source_commit=None, target_branch=None, evidence=[], tests=[], question=dict(write_files=self.files))
        worker.check(FLOW, "schemas/implementation.json", result)
        with patch.object(delivery, "bd", return_value=[self.ticket]):
            result = delivery.finish("dev", result)
        worker.check(FLOW, "schemas/implementation.json", result)
        question = result["question"]
        answer = dict(id="q", issue_type="question", status="closed", title=question["text"],
                      metadata=dict(decision=question["decision"], question_text=question["text"], question_options=question["options"],
                                    decision_key=question["decision_key"]))
        with patch.object(write_scope, "records", return_value={"develop": dict(result=result)}), \
                patch.object(write_scope, "bd", return_value=[answer]), patch.object(write_scope, "grant") as grant:
            for reason in ("yes", "", question["options"][1]):
                answer["close_reason"] = reason
                write_scope.apply_answer(self.ticket)
            grant.assert_not_called()
            answer["close_reason"] = question["options"][0]
            write_scope.apply_answer(self.ticket)
            grant.assert_called_once_with(self.meta, self.files, "q")
            for key in ("repo", "unit", "initiative"):
                with self.assertRaises(ValueError):
                    write_scope.apply_answer(dict(self.ticket, metadata=dict(self.meta, **{key: "x"})))
            answer["metadata"]["question_text"] = "Something else?"
            with self.assertRaises(ValueError):
                write_scope.apply_answer(self.ticket)
            self.assertEqual(grant.call_count, 1)

    def test_literal_files_only_and_concurrent_owners_block_until_ordered(self):
        for name in ("", ".", "../other", "src/../../root", "src/**", "/absolute", ".git/config", "a\nb"):
            with self.assertRaises(ValueError):
                write_scope.request("dev", self.meta, [name])
        units = [self.unit, self.other]
        with self.assertRaisesRegex(ValueError, "Concurrent"):
            write_scope.check_overlap(units, "u", self.files)
        self.other["metadata"]["prerequisites"] = ["middle"]
        units.append(dict(self.unit, id="middle", metadata=dict(self.meta, prerequisites=["u"])))
        write_scope.check_overlap(units, "u", self.files)
        self.other["metadata"].update(prerequisites=[], write_paths=["elsewhere"], file_grants={self.files[0]: "q"})
        with self.assertRaisesRegex(ValueError, "Concurrent"):
            write_scope.check_overlap(units, "u", self.files)

    def test_effective_scope_survives_rounds_and_replay_without_granting_a_directory(self):
        def bd(op, key):
            return [self.unit] if op == "show" else [self.unit, dict(self.other, status="closed")]
        def update(*args):
            self.assertIn("--if-revision", args)
            self.unit["metadata"] = json.loads(args[-1])
        with patch.object(write_scope, "Project"), patch.object(write_scope, "locked", return_value=nullcontext()), \
                patch.object(write_scope, "bd", bd), patch.object(write_scope, "command", side_effect=update) as cmd:
            for _ in range(2):
                write_scope.grant(self.meta, self.files, "q")
            cmd.assert_called_once()
            effective = write_scope.effective(dict(self.meta, round=2))
            self.assertEqual(["src"], effective["write_paths"])
            self.assertEqual(self.files, effective["approved_files"])
            changed = map(PurePosixPath, ["src/main", "tests/fixture.py", "tests/fixture.py/nested", "tests/other"])
            self.assertEqual(["tests/fixture.py/nested", "tests/other"], integration.outside_scope(effective, changed))

    def test_monitor_repairs_only_current_block_and_never_approves_it(self):
        report = dict(id="report", metadata=dict(blocked_task="r", blocked_at="time", checksum="hash",
                      kapsulate_origin=dict(scope=dict(monitor="blocked-tasks"), key="r:hash")))
        ticket = dict(id="r", metadata=self.meta, status="blocked", revision=8,
                      labels=["action:review"], updated_at="time")
        proposal = dict(action="fix", summary="Repair", fixes=[{}])
        proof = dict(review=dict(result=dict(verdict="blocked", summary="Invalid review: missing case")))
        with patch.object(resolve, "bd", return_value=[ticket]), patch.object(resolve, "records", return_value=proof), \
                patch.object(resolve, "check_delivery", return_value=[]), patch.object(resolve.decisions, "command") as cmd:
            self.assertEqual("scheduled", resolve.resolve(report, proposal)["action"])
            args = cmd.call_args.args
            self.assertEqual("r", args[2])
            self.assertEqual("open", args[args.index("--status")+1])
            self.assertEqual("8", args[args.index("--if-revision")+1])
            self.meta["repair_report"] = "report"
            self.assertEqual("blocked", resolve.resolve(report, proposal)["action"])
            ticket["updated_at"] = "later"
            self.assertEqual("dismiss", resolve.resolve(report, proposal)["action"])
            cmd.assert_called_once()
