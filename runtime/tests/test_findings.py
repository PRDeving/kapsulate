"""Defect identity, review authority, batching and planning guardrails."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

FLOW = Path(__file__).resolve().parents[1] / "workflows/default"
with patch.object(sys, "path", [str(FLOW / "scripts"), *sys.path]):
    import arbitrate
    import delivery
    import findings
    import planning
    import reviews
    import tickets
    import verify


def defect(detail, category="initial", ticket=None):
    return dict(case_id="C1", category=category, ticket=ticket, severity="major",
                detail=detail, justification="Observed mismatch", resolution="Pass reproduction")


def review(*items, resolved=()):
    return dict(findings=list(items), resolved=[dict(ticket=t, evidence="Passed") for t in resolved],
                reviewed_commit="a"*40, verdict="changes_requested" if items else "approved",
                assessments=[dict(case_id="C1", outcome="failed" if items else "passed", evidence="test")])


class FindingTests(unittest.TestCase):
    def setUp(self):
        self.open = dict(id="f1", case_id="C1", status="open", detail="Failure")
        self.closed = dict(id="f2", case_id="C1", status="closed", detail="Other")
        self.tickets = [self.open, self.closed]

    def test_defects_have_identity_even_with_the_same_case(self):
        findings.reconcile(review(defect("Failure", "unresolved", "f1"),
                                  defect("Other", "reopened", "f2")), self.tickets)
        findings.reconcile(review(defect("New defect", "missed"), resolved=["f1"]), self.tickets)
        for bad in (review(), review(defect("Failure", "unresolved")),
                    review(defect("Failure", "unresolved", "f2")),
                    review(defect("Failure", "missed"), resolved=["f1"]),
                    review(defect("Failure", "unresolved", "f1"), resolved=["f1"]),
                    review(resolved=["foreign"]), review(resolved=["f1", "f1"]),
                    review(dict(defect("Failure", "unresolved", "f1"), case_id="C2"))):
            with self.subTest(report=bad), self.assertRaises(ValueError):
                findings.reconcile(bad, self.tickets)

    def test_replay_creates_one_passive_ticket_per_defect_and_records_verified_commit(self):
        import json
        children = {}
        def bd(op, *args):
            if op == "children":
                return list(children.values())
            if op == "show":
                return [children[args[0]]]
            self.assertEqual(op, "create")
            ref = str(len(children) + 1)
            child = dict(id=ref, parent="unit", status="open", revision=10,
                         metadata=json.loads(args[args.index("--metadata")+1]),
                         labels=[args[args.index("--labels")+1]])
            children[ref] = child
            return child
        meta = dict(review="r1", round=1)
        initial = review(defect("Failure"), defect("Other"))
        with patch.object(tickets, "bd", bd), patch.object(findings, "bd", bd), patch.object(findings, "command") as cmd:
            for _ in range(2):
                batch = findings.apply(tickets.Children("unit"), meta, initial)
                self.assertEqual(["1", "2"], batch)
            self.assertEqual(len(children), 2)
            self.assertEqual(len(findings.inventory(children.values())), 2)
            findings.apply(tickets.Children("unit"), dict(review="r2", round=2), review(resolved=batch))
            self.assertEqual(cmd.call_count, 2)
            for call in cmd.call_args_list:
                self.assertEqual(("bd", "close"), call.args[:2])
                self.assertIn("r2 @ " + "a"*40, call.args[-1])

    def test_developer_must_cover_cases_and_open_tickets_without_closing_them(self):
        ctx = dict(acceptance_matrix=[dict(case_id="C1")], finding_tickets=self.tickets)
        with patch.object(delivery, "context", return_value=ctx), patch.object(delivery, "bd", return_value=[dict(metadata={})]):
            for ids in (["C1"], ["f1"], ["C1", "C1"], ["C1", "f2"], ["C1", "f1"]):
                result = delivery.finish("d", dict(status="implemented", evidence=[dict(id=i, result="OK") for i in ids]))
                self.assertEqual(result["status"], "implemented" if ids == ["C1", "f1"] else "blocked")

    def test_second_rejection_requires_arbitration_before_another_round(self):
        rejected = review(defect("Failure", "unresolved", "f1"))
        meta = dict(unit="u", review="r", round=2)
        with patch.object(verify, "bd", side_effect=[[dict(metadata=meta)], []]), \
                patch.object(verify, "approved", return_value=(type("Project", (), {"name": "."}), "a"*40, False)), \
                patch.object(verify, "records", return_value={"review":dict(result=rejected)}), \
                patch.object(verify, "Children"), patch.object(findings, "apply", return_value=["f1"]), \
                patch.object(findings, "inventory", return_value=self.tickets), patch.object(verify, "integrate"), \
                patch.object(arbitrate, "request", return_value="judge"), patch.object(arbitrate, "schedule") as schedule:
            result = verify.verify("v")
            self.assertEqual(result["arbitration"], "judge")
            schedule.assert_not_called()

    def test_arbitrator_cannot_silently_drop_or_add_work(self):
        decisions = [dict(ticket="a", decision="retain"), dict(ticket="b", decision="dismiss")]
        report = dict(action="correct", decisions=decisions, cases=[])
        self.assertEqual(["a"], arbitrate.decide(["a", "b"], report))
        for bad in [dict(report, decisions=decisions[:1]), dict(report, action="replan"),
                    dict(report, decisions=decisions[:1]*2), dict(report, cases=[{}])]:
            with self.assertRaises(ValueError):
                arbitrate.decide(["a", "b"], bad)


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.plan = dict(action="implement", title="Search", summary="Search", repo=".", exclusions=[],
                         acceptance_criteria=["Deny anonymous requests"],
                         acceptance_matrix=[dict(criterion=1, inventory_id="deny", scenario="Anonymous")])
        self.research = dict(risk="low", inventory=[dict(id="deny")])

    def test_coverage_exclusions_and_unknown_references(self):
        self.assertEqual(planning.inspect_plan(self.plan, self.research), {})
        self.research["inventory"].append(dict(id="other"))
        with self.assertRaises(ValueError):
            planning.inspect_plan(self.plan, self.research)
        self.plan["exclusions"] = [dict(inventory_id="other", reason="Outside request")]
        planning.inspect_plan(self.plan, self.research)
        self.plan["acceptance_matrix"][0]["inventory_id"] = "missing"
        with self.assertRaises(ValueError):
            planning.inspect_plan(self.plan, self.research)

    def test_repeated_rejections_require_independent_review(self):
        records = {"r": {"research": dict(result=self.research)}}
        existing = {}
        for i in range(3):
            records[str(i)] = {"plan": dict(run_id=str(i), result=self.plan)}
            existing["assess-" + str(i)] = dict(status="closed", id="a"+str(i))
            records["a"+str(i)] = {"assess": dict(result=dict(verdict="revise", summary="Incomplete"))}
            existing["revision-" + str(i)] = dict(status="closed", id=str(i+1))
        meta = dict(research="r", initiative="root", plan="0")
        with patch.object(planning, "records", side_effect=records.get), patch.object(planning, "Children") as children:
            children.return_value.existing = existing
            self.assertEqual("0", planning.select("expand", meta, {})[0]["ticket"])
            self.research["risk"] = "elevated"
            for i in ("1", "2"):
                existing["judge-plan-" + i] = dict(status="closed", id="j"+i)
                records["j"+i] = {"judge-plan": dict(result=dict(verdict="revise", summary="Invalid"))}
            self.assertEqual("blocked", planning.select("expand", meta, {})[1]["status"])
            records["j1"]["judge-plan"]["result"] = dict(verdict="approved", summary="Reviewed")
            self.assertEqual("1", planning.select("expand", meta, {})[0]["ticket"])

    def test_functional_findings_survive_revisions_without_blocking(self):
        item = dict(id="P1", unit="main", inventory_id="deny", severity="functional",
                    detail="Expired credential", expected="Denied", check="Send GET", justification="Missing")
        report = dict(verdict="revise", findings=[item], summary="Review", question=None, resolved=[])
        self.assertEqual("approved_with_findings", planning.classify([], report)["verdict"])
        active = planning.reconcile({}, report)
        unchanged = dict(report, findings=[], verdict="approved")
        self.assertEqual(active, planning.reconcile(active, unchanged))
        self.assertEqual("approved_with_findings", planning.classify([report], unchanged)["verdict"])
        updated = planning.enrich(self.plan, active.values())
        self.assertEqual(2, len(updated["acceptance_matrix"]))
        self.assertEqual(1, len(self.plan["acceptance_matrix"]))
        planning.inspect_plan(updated, self.research)
        resolved = dict(unchanged, resolved=[dict(id="P1", evidence="Existing test")])
        self.assertEqual("approved", planning.classify([report], resolved)["verdict"])
        with self.assertRaises(ValueError):
            planning.classify([], resolved)
        with self.assertRaises(ValueError):
            planning.enrich(self.plan, [dict(item, unit="absent")])

    def test_critical_findings_cannot_be_approved_by_omission(self):
        issue = dict(id="P1", unit="main", severity="critical")
        report = dict(verdict="approved", findings=[issue], resolved=[])
        self.assertEqual("revise", planning.classify([], report)["verdict"])
        self.assertEqual("revise", planning.classify([report], dict(report, findings=[]))["verdict"])
        with self.assertRaises(ValueError):
            planning.enrich(self.plan, [issue])
        with self.assertRaises(ValueError):
            planning.reconcile({}, dict(report, findings=[issue, issue]))
        question = dict(verdict="needs_input", question="Choose a version")
        self.assertEqual(question, planning.classify([report], question))

    def test_amendment_preserves_independent_units_and_rechecks_scope(self):
        a, b = dict(key="a"), dict(key="b")
        base = dict(action="split", subtasks=[a, b])
        changed = dict(a, description="Amended")
        patch = dict(action="amend", subtasks=[changed])
        self.assertEqual([changed, b], planning.amend(base, patch, ["a"])["subtasks"])
        for bad in ([changed, b], [], [changed, changed]):
            with self.assertRaises(ValueError):
                planning.amend(base, dict(patch, subtasks=bad), ["a"])
        with self.assertRaises(ValueError):
            planning.amend(base, base, ["a"])

    def test_transitive_reduction_preserves_contract_and_collision_order(self):
        def unit(key, path, deps=(), provides=(), requires=()):
            return dict(key=key, repo=".", write_paths=[path], depends_on=list(deps),
                        provides_contracts=list(provides), requires_contracts=list(requires))
        items = [unit("api", "a", provides=["api"]), unit("adapter", "b", requires=["api"]),
                 unit("client", "b", requires=["api"]), unit("other", "c")]
        order = tickets.ordered_units(dict(action="split", subtasks=items), "Example")
        graph = {u["key"]: d for u, d in order}
        self.assertEqual({"api": [], "adapter": ["api"], "client": ["adapter"], "other": []}, graph)
        self.assertEqual(["api"], items[2]["requires_contracts"])
