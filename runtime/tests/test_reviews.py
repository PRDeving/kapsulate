"""Matrix coverage and review history at the workflow boundary."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime import worker

FLOW = Path(__file__).resolve().parents[1] / "workflows/default"
with patch.object(sys, "path", [str(FLOW / "scripts"), *sys.path]):
    import reviews
    import tickets


def row(n, scenario):
    return dict(criterion=n, scenario=scenario, expected="Access denied", check="Send request")


def report(category=None):
    findings = [dict(case_id="C1", category=category, detail="Permission bypass", severity="major",
                     resolution="Reject request", justification="Observed success", ticket=None)] if category else []
    return dict(repo=".", reviewed_run="run", reviewed_commit="a"*40, summary="Checked access", resolved=[],
                verdict="changes_requested" if findings else "approved", question=None, findings=findings,
                assessments=[dict(case_id="C1", outcome="failed" if findings else "passed", evidence="GET /"),
                             dict(case_id="C2", outcome="passed", evidence="POST /")])


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.plan = dict(action="implement", summary="Check access", repo=".",
                         acceptance_criteria=["Deny anonymous requests", "Deny expired sessions"],
                         acceptance_matrix=[row(1, "Anonymous"), row(2, "Expired")])
        self.matrix = reviews.cases(self.plan)

    def test_expansion_binds_cases_and_rejects_missing_or_foreign_criteria(self):
        (unit, _), = tickets.ordered_units(self.plan, "Access")
        self.assertEqual(self.matrix, reviews.cases(unit))
        self.assertEqual("Deny expired sessions", self.matrix[1]["requirement"])
        for index in (0, 1, 3):
            invalid = dict(self.plan, acceptance_matrix=[row(1, "Anonymous"), row(index, "Expired")])
            with self.assertRaisesRegex(ValueError, "every unit criterion"):
                tickets.ordered_units(invalid, "Access")
        self.assertEqual(["C1", "C2"], [c["case_id"] for c in reviews.cases(
            dict(acceptance_criteria=self.plan["acceptance_criteria"]))])

    def test_history_is_ordered_and_correction_extends_original_cases(self):
        meta = dict(unit="u", round=3, correction="fix", first_round=3)
        children = [dict(id=str(i), labels=["action:review"], metadata=dict(round=i)) for i in (3, 2, 1)]
        reports = {"1": report("initial"), "2": report()}
        request = dict(description="Revoke", acceptance_criteria="- Reject\n- Disconnect")
        def bd(op, key):
            if op == "children":
                return children
            return [request if key == "fix" else dict(metadata=self.plan)]
        with patch.object(reviews, "bd", bd), patch.object(
                reviews, "records", lambda key: dict(review=dict(result=reports[key]))):
            prepared = reviews.context(meta)
            children.pop()
            with self.assertRaisesRegex(ValueError, "history"):
                reviews.context(meta)
        self.assertEqual(["C1", "C2", "R3.1", "R3.2"], [c["case_id"] for c in prepared["acceptance_matrix"]])
        self.assertEqual(["1", "2"], [h["task"] for h in prepared["review_history"]])
        self.assertEqual(reports["1"]["findings"], prepared["review_history"][0]["findings"])

    def test_late_defects_remain_blocking_and_require_classification(self):
        first = report("initial")
        for value, history in [(first, []),
                               (report("missed"), [report()]), (report("regression"), [first, report()]),
                               (report(), [first])]:
            worker.check(FLOW, "schemas/review.json", value)
            reviews.validate(value, self.matrix, history)
        for value, history in [(first, [first]), (report("unresolved"), [report()]), (report("missed"), [])]:
            with self.assertRaises(ValueError):
                reviews.validate(value, self.matrix, history)

    def test_one_defect_can_cover_multiple_failed_cases_but_never_a_pass(self):
        value = report("initial")
        value["findings"][0]["case_id"] = ["C1", "C2"]
        worker.check(FLOW, "schemas/review.json", value)
        with self.assertRaisesRegex(ValueError, "non-failed"):
            reviews.validate(value, self.matrix, [])
        value["assessments"][1]["outcome"] = "failed"
        reviews.validate(value, self.matrix, [])
        value["findings"][0]["case_id"] = ["C1", "C1"]
        with self.assertRaises(worker.ValidationError):
            worker.check(FLOW, "schemas/review.json", value)

    def test_invalid_coverage_returns_once_for_repair_but_mismatched_delivery_blocks(self):
        a, b = report()["assessments"]
        delivery = dict(run_id="run", result=dict(source_commit="a"*40))
        meta = dict(unit="u", round=1, repo=".", development="d")
        with patch.object(reviews, "records", return_value={"develop": delivery}), patch.object(
                reviews, "bd", side_effect=lambda op, key: [dict(metadata=self.plan if key == "u" else meta)]):
            for bad in [dict(report(), assessments=rows) for rows in ([a], [b, b], [a, dict(b, case_id="X")])] + [
                    dict(report(), reviewed_run="other"), dict(report("initial"), reviewed_commit="b"*40),
                    dict(report("initial"), assessments=[a, b]), dict(report("initial"), verdict="approved"),
                    dict(report("initial"), assessments=[dict(a, outcome="failed")])]:
                result = reviews.finish("r", bad)
                worker.check(FLOW, "schemas/review.json", result)
                mismatch = bad["reviewed_run"] != "run" or bad["reviewed_commit"] != "a"*40
                self.assertEqual("blocked" if mismatch else "repair", result["verdict"])
                with patch.object(reviews, "repair_context", return_value=result):
                    self.assertEqual("blocked", reviews.finish("r", bad)["verdict"])
            for good in (report(), report("initial")):
                self.assertEqual(reviews.normalize(good, self.matrix, []), reviews.finish("r", good))
