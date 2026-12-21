"""Recovery boundaries for repeated decisions, evidence and waits."""
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime import beads, config, worker

FLOW = Path(__file__).resolve().parents[1] / "workflows/default"
with patch.object(sys, "path", [str(FLOW / "scripts"), *sys.path]):
    import decisions
    import reviews
    import write_scope
    prepare = runpy.run_path(str(FLOW / "scripts/prepare-investigation.py"))["prepare"]


class DecisionTests(unittest.TestCase):
    def test_mechanical_investigation_uses_script_instead_of_another_model(self):
        task = dict(id="report", metadata=dict(blocked_task="r", blocked_at="time", checksum="hash"))
        source = dict(id="r", status="blocked", updated_at="time", labels=["action:review"])
        review = dict(verdict="blocked", summary="Review repair exhausted: missing evidence")
        previous = dict(question=dict(decision=dict(kind="extend_write_scope")), summary="Approved file")
        with patch.dict(prepare.__globals__, bd=lambda *args: [source],
                        records=lambda key: dict(review=dict(result=review), investigate=dict(result=previous))):
            self.assertEqual("repair_review", prepare(task)["proposal"]["action"])
            task["dependencies"] = [dict(id="q", issue_type="question", dependency_type="blocks")]
            self.assertEqual("apply_decision", prepare(task)["proposal"]["action"])
            source.pop("labels")
            self.assertEqual({}, prepare(dict(task, dependencies=[])))
            source["updated_at"] = "new"
            self.assertEqual("dismiss", prepare(task)["proposal"]["action"])

    def test_script_proposal_runs_finalizer_without_invoking_model_and_cannot_skip_validation(self):
        flow = config.load(FLOW)
        steps = flow["hooks"]["investigate"]["run"]
        proposal = dict(action="repair_review", summary="Invalid report", fixes=[], question=None)
        result = dict(action="scheduled", summary="Rescheduled", correction="r", fixes=[], question=None)
        request = dict(root=str(FLOW), action=steps, timeout=30, run_id="run")
        for value in (proposal, dict(proposal, action="unrecognized")):
            with tempfile.TemporaryDirectory() as path, patch.object(worker, "reserve"), \
                    patch.object(worker, "execute", side_effect=[dict(proposal=value), result]) as execute:
                if value == proposal:
                    self.assertEqual(result, worker.pipeline(Path(path), request))
                    self.assertEqual(proposal, execute.call_args.args[1]["input"])
                    self.assertEqual(2, execute.call_count)
                else:
                    with self.assertRaises(worker.ValidationError):
                        worker.pipeline(Path(path), request)
                    self.assertEqual(1, execute.call_count)

    def test_consumed_answer_does_not_dispatch_investigation_again(self):
        q = dict(id="q", title="Which?", status="closed", close_reason="A", labels=["awaiting-human"],
                 metadata=dict(decision_scope=["report", None]))
        issue = dict(id="report", labels=["source:blocked-tasks"], status="blocked",
                     dependencies=[dict(id="q", dependency_type="blocks", issue_type="question")])
        with patch.object(beads, "show", return_value=issue), patch.object(beads, "add_comment"), \
                patch.object(beads, "bd", side_effect=[[], [q]]) as bd, patch.object(beads, "update") as update:
            beads.apply("report", "run", {"ask": {"from": "question"}}, dict(question="Which?"))
            self.assertEqual(2, bd.call_count)
            self.assertEqual("blocked", update.call_args.args[1]["status"])
            self.assertIn("manual", update.call_args.args[1]["labels"]["add"])

    def test_root_context_includes_sibling_repositories_and_indirect_investigation(self):
        issue = dict(id="review", metadata=dict(initiative="root", repo="one"))
        rows = [dict(id="unit", metadata=dict(initiative="root", repo="two")),
                dict(id="arbitration", parent="unit"), dict(id="report", metadata=dict(blocked_task="arbitration"),
                    dependencies=[dict(type="blocks", depends_on_id="q")]),
                dict(id="q", issue_type="question", status="closed", close_reason="A", title="Choice"),
                dict(id="other", issue_type="question", status="open", title="Unrelated",
                     metadata=dict(decision_scope=["foreign", None]))]
        with patch.object(beads, "bd", return_value=rows):
            answer, = beads.root_questions(issue)
        self.assertEqual(("q", ["report"], "A"), (answer["id"], answer["tasks"], answer["answer"]))

    def test_progress_ignores_noise_but_preserves_commit_and_dependencies(self):
        task = dict(id="t")
        a = beads.progress(task, dict(commit="a", summary="old", run_id="first"))
        b = beads.progress(task, dict(commit="b"))
        self.assertEqual(a, beads.progress(task, dict(commit="a", summary="new")))
        self.assertNotEqual(a, beads.progress(dict(task, dependencies=[dict(id="q")]), dict(commit="a")))
        run = dict(run_id="new", hook="check")
        def repeated(stamps, stamp):
            return beads.repeating([dict(run_id=str(i), status="completed", hook="check", progress=s)
                                    for i, s in enumerate(stamps)], run, stamp)
        self.assertTrue(repeated([a], a))
        self.assertFalse(repeated([a, b], a))
        self.assertTrue(repeated([a, b, a], b))
        self.assertFalse(repeated([a, b, a], "new"))

    def test_question_cleanup_never_guesses_or_drops_a_real_alternative(self):
        def clean(options):
            return worker.clean_choices(dict(question=dict(options=options)), ["question"])["question"]["options"]
        self.assertEqual(["A", "B"], clean([" A", "B", " ", "A"]))
        for options in (["A", "a"], ["", "B"], ["A", "B", "C"]):
            with self.assertRaises(ValueError):
                clean(options)

    def test_wait_rejects_successor_through_prerequisites_children_and_edges(self):
        def task(key, deps=(), **kw):
            return dict(id=key, status="open", issue_type="task",
                        metadata=dict(initiative="root", prerequisites=deps), **kw)
        rows = [task("owner"), task("source", parent="owner"), task("middle", ["owner"]),
                task("later", ["middle"]), task("independent"),
                task("indirect", dependencies=[dict(type="blocks", depends_on_id="later")])]
        decisions.check_wait(rows, "source", "independent")
        for key in ["source", "owner", "later", "indirect", "missing"]:
            with self.assertRaises(ValueError):
                decisions.check_wait(rows, "source", key)

    def test_bound_choice_is_rechecked_before_scheduling(self):
        meta = dict(initiative="root", repo="app", unit="u", plan="plan", write_paths=["src"])
        task = dict(id="report", dependencies=[dict(id="q", dependency_type="blocks", issue_type="question")])
        source = dict(id="r", metadata=meta, labels=["action:review"], revision=8)
        row = dict(id="q", issue_type="question", status="closed", close_reason="yes")
        with patch.object(decisions, "bd", return_value=[row]), patch.object(write_scope, "check_overlap"), \
                patch.object(decisions, "records", return_value={"review": {"result": {}}}), \
                patch.object(write_scope, "grant") as grant, patch.object(decisions, "schedule") as schedule:
            q = decisions.prepare(source, dict(write_files=["tests/check"]))
            worker.check(FLOW, "schemas/resolution.json", dict(action="needs_input", summary="Reason", question=q, fixes=[]))
            row.update(title=q["text"], metadata=dict(decision=q["decision"], question_options=q["options"],
                                                      decision_key=q["decision_key"]))
            for reason in ("yes", q["options"][1]):
                row["close_reason"] = reason
                with self.assertRaises(ValueError):
                    decisions.apply(task, source, q, lambda *args: [])
            row["close_reason"] = q["options"][0]
            with self.assertRaises(ValueError):
                decisions.apply(task, dict(source, metadata=dict(meta, plan="other")), q, lambda *args: [])
            grant.assert_not_called()
            decisions.apply(task, source, q, lambda *args: [])
            grant.assert_called_once_with(meta, ["tests/check"], "q")
            schedule.assert_called_once_with(task, source)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.prepared = dict(acceptance_matrix=[dict(case_id="A12"), dict(case_id="A13")],
                             review_history=[], finding_tickets=[])
        self.report = dict(repo=".", reviewed_run="dev", reviewed_commit="a"*40, verdict="blocked", question=None,
                           summary="Review repair exhausted: use initial only when all affected cases are new",
                           resolved=[], assessments=[dict(case_id=c, outcome="failed", evidence="failed test")
                                                    for c in ("A12", "A13")],
                           findings=[dict(case_id=["A12", "A13"], detail=f"Defect {i}", ticket=None,
                                          category="regression", justification="Previous commit passed",
                                          severity="major", resolution="Pass test") for i in range(5)])

    def test_stored_case_ids_survive_reordering_and_correction_edits(self):
        plan = dict(acceptance_criteria=["Allowed"], acceptance_matrix=[
            dict(case_id="C2", criterion=1), dict(case_id="C1", criterion=1)])
        request = dict(description="Check", acceptance_criteria="One\nTwo")
        meta = dict(unit="u", round=1, correction="c", correction_cases=reviews.correction_cases(request, 3),
                    additional_cases=[dict(case_id="A2"), dict(case_id="A1")])
        with patch.object(reviews, "bd", side_effect=[[dict(metadata=plan)], []]):
            rows = reviews.context(meta)["acceptance_matrix"]
        self.assertEqual(["C2", "C1", "R3.1", "R3.2", "A2", "A1"], [r["case_id"] for r in rows])

    def test_replay_preserves_five_defects_and_cannot_turn_into_approval(self):
        value = reviews.replay(self.report, self.prepared)
        worker.check(FLOW, "schemas/review-input.json", value)
        prior = dict(run_id="prior", result=self.report)
        dev = dict(run_id="dev", result=dict(source_commit="a"*40))
        meta = dict(development="d", repair_report="report", repo=".")
        with patch.object(reviews, "bd", return_value=[dict(metadata=meta)]), \
                patch.object(reviews, "records", return_value=dict(review=prior, develop=dev)), \
                patch.object(reviews, "context", return_value=self.prepared):
            result = reviews.finish("r", value)
        worker.check(FLOW, "schemas/review.json", result)
        self.assertEqual(("changes_requested", "prior", 5),
                         (result["verdict"], result["replayed_from"], len(result["normalization"])))
        self.assertEqual(5, len(result["findings"]))
        for actual, item in zip(result["findings"], self.report["findings"]):
            self.assertEqual(dict(item, category="initial", origin="regression", discovery="new",
                                  disposition="open"), actual)
        self.assertIsNone(reviews.replay(dict(self.report, assessments=[]), self.prepared))
        self.assertIsNone(reviews.replay(dict(self.report, findings=[]), self.prepared))

    def test_live_ids_limit_runner_and_local_validation_rejects_foreign_ids(self):
        item = self.report["findings"][0]
        self.prepared["finding_tickets"] = [dict(item, id="f-50", status="closed")]
        self.prepared["review_history"] = [self.report]
        schema = config.schema(FLOW / "schemas/review-input.json")
        worker.bind_references(schema, {"findings.ticket": "finding_tickets"}, self.prepared)
        self.assertEqual(["f-50", None], schema["properties"]["findings"]["items"]["properties"]["ticket"]["enum"])
        for ref in (None, "f-1", "f-50"):
            report = dict(self.report, verdict="changes_requested",
                          findings=[dict(item, ticket=ref, case_id=["A12", "A12", "A13"])])
            value = reviews.normalize(report, **self.prepared)
            if ref == "f-50":
                reviews.validate(value, **self.prepared)
                self.assertEqual("reopened", value["findings"][0]["disposition"])
            else:
                with self.assertRaises(ValueError):
                    reviews.validate(value, **self.prepared)
