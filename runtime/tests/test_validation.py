"""Contract graph, combined validation and the final pre-push check."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.runtime import worker

FLOW = Path(__file__).resolve().parents[1] / "workflows/default"
with patch.object(sys, "path", [str(FLOW / "scripts"), *sys.path]):
    import expand
    import publish
    import tickets
    import validation


def unit(key, repo, provides=(), requires=()):
    return dict(key=key, repo=repo, provides_contracts=list(provides), requires_contracts=list(requires),
                dependency_reasons=[], acceptance_matrix=[dict(inventory_id="i", criterion=1, scenario="Order", expected="Compatible", check="e2e")],
                title=key, description=key, write_paths=[key], acceptance_criteria=["Compatible"], depends_on=[])


def report(heads):
    checks = [dict(kind="suite", repo=name, commit=sha, command="make test", exit_code=0, evidence="Tests passed")
              for name, sha in heads.items()]
    checks.append(dict(checks[0], kind="integration", command="make e2e", evidence="Client can call API"))
    return dict(verdict="passed", summary="All checks passed", checks=checks, fixes=[])


class ContractTests(unittest.TestCase):
    def test_consumers_share_one_prerequisite_even_across_repositories(self):
        plan = dict(title="Orders", action="split", repo=None, summary="Feature", question=None,
                    acceptance_criteria=["Compatible"], exclusions=[], acceptance_matrix=[], subtasks=[
                        unit("server", "app", requires=["api"]), unit("ui", "web", requires=["api"]),
                        unit("docs", "app"), unit("interface", "app", provides=["api"])])
        worker.check(FLOW, "schemas/planning.json", plan)
        data = {"expand": dict(metadata=dict(initiative="root", plan="plan")),
                "root": dict(id="root", title="Orders", description="Orders", acceptance_criteria="Works")}
        created = {}

        def add(_, key, label, title, meta, deps=(), **kwargs):
            created[key] = (meta, deps)
            return key

        with patch.object(expand, "bd", side_effect=lambda op, key: [data[key]]), \
                patch.object(expand, "records", return_value={"plan": dict(run_id="r", result=plan)}), \
                patch.object(tickets, "bd", return_value=[]), patch.object(tickets.Children, "add", add):
            graph = expand.expand("expand")
        for consumer in ("server", "ui"):
            self.assertEqual(created["unit-" + consumer][0]["contract_sources"], {"api": "unit-interface"})
            self.assertEqual(created["unit-" + consumer][0]["prerequisites"], ["unit-interface"])
        self.assertEqual(created["unit-docs"][0]["prerequisites"], [])
        self.assertEqual(created["validate"][1], ["expand", *graph["units"]])
        self.assertIn(graph["validation"], created["publish"][1])

    def test_expansion_rejects_missing_ambiguous_self_and_cyclic_providers(self):
        provider = unit("interface", "app", provides=["api"])
        for items in ([unit("ui", "app", requires=["api"])],
                      [provider, unit("other", "web", provides=["api"])],
                      [unit("self", "app", ["api"], ["api"])],
                      [unit("one", "app", ["a"], ["b"]), unit("two", "app", ["b"], ["a"])]):
            with self.subTest(items=items), self.assertRaises(ValueError):
                tickets.ordered_units(dict(action="split", subtasks=items), "Contracts")


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.heads = {"app": "a"*40, "web": "b"*40}
        self.snapshot = dict(initiative="root", units=[dict(id="provider", repo="app"), dict(id="client", repo="web", prerequisites=["provider"])],
                             repositories=[dict(repo=k, commit=v) for k, v in self.heads.items()])
        self.report = report(self.heads)

    def test_incomplete_stale_failed_or_unproven_checks_cannot_authorize_push(self):
        worker.check(FLOW, "schemas/validation-report.json", self.report)
        self.assertTrue(validation.passed(self.report, self.heads))
        app, web, end = self.report["checks"]
        for checks in ([], [app, web], [app, end], [app, web, dict(end, exit_code=1)],
                       [app, web, dict(end, evidence=" ")], [app, end, dict(web, commit="c"*40)]):
            with self.subTest(checks=checks), patch.object(validation, "context", return_value=self.snapshot):
                result = validation.finish("gate", dict(self.report, checks=checks))
                self.assertEqual(result["status"], "blocked")

    def test_route_failures_to_the_original_units_in_contract_order_then_revalidate(self):
        fixes = [dict(unit=u, title="Fix", description="API mismatch", acceptance_criteria=["Pass e2e"])
                 for u in ("client", "provider")]
        # A reduced edge must still order fixes when the intermediate unit is unchanged.
        self.snapshot["units"].insert(1, dict(id="bridge", repo="app", prerequisites=["provider"]))
        self.snapshot["units"][-1]["prerequisites"] = ["bridge"]
        fixes.append(dict(fixes[0], title="Second defect", description="Missing cleanup",
                          acceptance_criteria=["Cleanup runs"]))
        failed = dict(self.report, verdict="changes_requested", fixes=fixes)
        failed["checks"][-1].update(exit_code=1, evidence="HTTP 400")
        worker.check(FLOW, "schemas/validation-report.json", failed)
        children, edges = {}, []

        def bd(op, *args):
            if op == "show":
                return [dict(dependencies=edges)]
            if op == "children":
                return children.get(args[0], [])
            self.assertEqual(op, "create")
            parent = args[args.index("--parent")+1]
            child = dict(id="fix-" + parent, metadata=json.loads(args[args.index("--metadata")+1]),
                         labels=[args[args.index("--labels")+1]])
            self.assertIn("HTTP 400", args[args.index("--description")+1])
            if parent == "client":
                self.assertEqual(args[args.index("--deps")+1], "fix-provider,provider")
            children[parent] = [child]
            return child

        def link(*args):
            self.assertEqual(args[:4], ("bd", "dep", "add", "gate"))
            edges.append(dict(id=args[4], dependency_type="blocks"))

        with patch.object(validation, "context", return_value=self.snapshot), \
                patch.object(tickets, "bd", bd), patch.object(validation, "bd", bd), \
                patch.object(validation, "records", return_value={}) as history, patch.object(validation, "command", link):
            for _ in range(2):
                result = validation.finish("gate", failed)
                self.assertEqual(result["status"], "corrections")
                self.assertEqual(result["corrections"], ["fix-provider", "fix-client"])
            self.assertEqual(len(edges), 2)
            self.assertEqual([fixes[0], fixes[2]], children["client"][0]["metadata"]["defects"])
            self.assertEqual(self.heads["web"], children["client"][0]["metadata"]["detected_commit"])
            self.assertEqual(validation.finish("gate", report(self.heads))["status"], "passed")
            history.return_value = {"validate-integration": {"result": {"attempt": validation.MAX_CORRECTIONS}}}
            self.assertEqual(validation.finish("gate", failed)["status"], "blocked")
            self.assertEqual(validation.finish("gate", dict(failed, fixes=[dict(fixes[0], unit="foreign")]))["status"],
                             "blocked")

    def test_closed_validation_requires_matching_evidence_for_publish_and_recovery(self):
        project = Mock()
        project.name = "app"
        project.verify.return_value = "a"*40
        check = dict(status="passed", report=report({"app": "a"*40}))
        tickets_by_id = {"pub": dict(metadata=dict(initiative="root", expansion="exp")),
                         "gate": dict(parent="root", status="closed", labels=["action:validate"],
                                      metadata=dict(expansion="exp"))}
        history = {"exp": {"expand": {"result": {"validation": "gate"}}},
                   "gate": {"validate-integration": {"result": check}}}
        with patch.object(validation, "bd", side_effect=lambda op, key: [tickets_by_id[key]]), \
                patch.object(validation, "records", side_effect=lambda key: history[key]), \
                patch.object(publish, "candidates", return_value=["verify"]), \
                patch.object(publish, "records", return_value={}), \
                patch.object(publish, "approved", return_value=(project, "a"*40, True)), \
                patch.object(publish, "publish", return_value="pr") as push:
            task = dict(id="pub", title="App")
            for bad in ({}, dict(check, report=self.report), dict(check, report=report({"app": "b"*40}))):
                history["gate"]["validate-integration"]["result"] = bad
                for recovery in (False, True):
                    self.assertEqual(publish.run(task, recovery)["status"], "delivery_outdated")
            push.assert_not_called()
            history["gate"]["validate-integration"]["result"] = check
            self.assertEqual(publish.run(task, False)["status"], "published")
            push.assert_called_once()

    def test_legacy_expansion_requires_a_real_gate_before_publishing(self):
        ticket = dict(title="Old", metadata=dict(initiative="root", expansion="exp"))
        history = {"expand": {"result": {"units": ["old"]}}}
        with patch.object(validation, "bd", return_value=[ticket]), patch.object(validation, "records", return_value=history), \
                patch.object(validation, "Children") as children, patch.object(validation, "command") as link:
            children.return_value.add.return_value = "gate"
            self.assertEqual(validation.validated("pub", self.heads), "validation_pending")
            link.assert_called_once_with("bd", "dep", "add", "pub", "gate")
