"""Contract tests for the GitHub workflow without a network or model credentials."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "workflows/default/scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import complete
    import confirm
    import tickets
    import verify
    import cleanup
    import publish
    import pulls
    import initiative
    import resolve
    import correct


def project(name):
    repo = Mock(name=name)
    repo.name = name
    repo.shared = False
    repo.branch = "initiative/i"
    repo.verify.return_value = "a"*40
    repo.clean.return_value = True
    repo.base.return_value = "main"
    return repo


class InitiativeTest(unittest.TestCase):
    def test_explicit_delivery_branch_uses_its_original_worktree(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(Path, "home", return_value=Path(directory)), \
                patch.object(initiative.Project, "git", side_effect=["/repo/.git", "initiative/previous"]):
            root = Path(directory) / "repos"
            (root / "repo").mkdir(parents=True)
            (root / "repo/.git").mkdir()
            project = initiative.Project("new", "repo", root=root)
            self.assertTrue(project.shared)
            self.assertEqual(project.branch, "initiative/previous")
            self.assertIn("previous", project.tree.parts)
            with self.assertRaisesRegex(ValueError, "Missing worktree"):
                project.prepare()

    def test_prepare_uses_local_origin_head_and_fetches_the_base(self):
        with tempfile.TemporaryDirectory() as directory:
            project = initiative.Project.__new__(initiative.Project)
            project.tree = Path(directory) / "tree"
            project.shared = False
            project.branch, project.name, project.common = "initiative/i", ".", "/repo/.git"
            def git(*args, umask=-1):
                if args[0] == "symbolic-ref":
                    return "refs/remotes/origin/release/main"
                if args[0] == "rev-parse":
                    return "a" * 40
                return ""
            with patch.object(project, "git", side_effect=git) as calls, \
                    patch.object(project, "verify"), patch.object(project, "base", return_value="release/main"), \
                    patch.object(initiative, "normalize"):
                result = project.prepare()
            commands = [call.args for call in calls.call_args_list]
            self.assertIn(("fetch", "--no-tags", "origin", "refs/heads/release/main"), commands)
            self.assertFalse(any(args[0] == "ls-remote" for args in commands))
            self.assertEqual(result["target_branch"], "release/main")

    def test_prepare_reports_missing_local_origin_head(self):
        with tempfile.TemporaryDirectory() as directory:
            project = initiative.Project.__new__(initiative.Project)
            project.tree = Path(directory) / "tree"
            project.shared = False
            with patch.object(project, "git", side_effect=subprocess.CalledProcessError(1, "git")):
                with self.assertRaisesRegex(ValueError, "origin/HEAD"):
                    project.prepare()

    def test_planner_can_split_many_units_without_serializing_independent_repos(self):
        items = [dict(key=str(i), repo="api", depends_on=[]) for i in range(65)]
        items.extend([dict(key="ui", repo="web", depends_on=["0"]),
                      dict(key="docs", repo="docs", depends_on=[])])
        graph = {item["key"]: deps for item, deps in tickets.ordered_units(
            dict(action="split", subtasks=items), "Idea")}
        self.assertEqual(len(graph), len(items))
        self.assertEqual(graph["0"], [])
        self.assertEqual(graph["64"], ["63"])
        self.assertEqual(graph["ui"], ["0"])
        self.assertEqual(graph["docs"], [])

    def test_reject_invalid_plans_before_creating_units(self):
        a = dict(key="a", repo="web", depends_on=["b"])
        b = dict(key="b", repo="api", depends_on=["a"])
        for items in ([a, a], [a, b], [a, dict(b, key="c")]):
            with self.subTest(items=items), self.assertRaises(ValueError):
                tickets.ordered_units(dict(action="split", subtasks=items), "Idea")

    def test_keep_existing_root_fields_and_only_fill_missing_acceptance(self):
        plan = dict(summary="Planner summary", acceptance_criteria=["Check A", "Check B"])
        root = dict(id="i", description="Original request", revision="123")
        with patch.object(tickets, "command") as update:
            tickets.fill_root(root, plan)
            update.assert_called_once_with("bd", "update", "i", "--if-revision", "123",
                                           "--acceptance", "- Check A\n- Check B")
            tickets.fill_root(dict(root, acceptance_criteria="Original criteria"), plan)
            update.assert_called_once()

    def test_child_title_is_limited_after_adding_the_workflow_prefix(self):
        title = "Review · " + "📦" * 125
        with patch.object(tickets, "bd", side_effect=[[], {"id": "child"}]) as bd:
            tickets.Children("root").add("review", "action:review", title, {}, brief=("Details", ["OK"]))
        args = bd.call_args.args
        self.assertLessEqual(len(args[args.index("--title") + 1].encode()), 500)
        self.assertIn(title, args[args.index("--description") + 1])

    def test_retry_reuses_completed_and_partial_children(self):
        meta = dict(initiative="root", plan="p", repo=".", description="Limit searches",
                    acceptance_criteria=["Only matching rows appear"])
        unit = dict(id="u", title="Search", metadata=meta)
        children = []
        def beads(op, *args):
            if op == "children":
                return list(children)
            self.assertEqual(op, "create")
            index = str(len(children) + 1)
            child = dict(id=index, labels=[args[args.index("--labels") + 1]],
                         metadata=json.loads(args[args.index("--metadata") + 1]))
            children.append(child)
            return child
        with patch.object(tickets, "bd", beads):
            tickets.create_round(unit, 1, ["e"])
            children.pop()
            tickets.create_round(unit, 1, ["e"])
            tickets.create_round(unit, 1, ["e"])
        self.assertEqual(len(children), 3)
        self.assertEqual(children[-1]["metadata"]["review"], "2")

    @patch.object(verify, "records", return_value={"review": {"result": dict(
        verdict="changes_requested", reviewed_commit="a"*40)}})
    def test_rejected_last_round_blocks_without_creating_tickets(self, records):
        with patch.object(verify, "integrate"), patch.object(verify, "approved", return_value=(project("api"), "a"*40, False)), \
                patch.object(verify, "bd", return_value=[dict(metadata=dict(round=verify.MAX_ROUNDS, review="r", unit="u"))]), \
                patch.object(verify.arbitrate, "schedule") as create:
            self.assertEqual(verify.verify("v")["status"], "blocked")
            create.assert_not_called()

    @patch.object(verify, "records", return_value={"review": {"result": dict(
        verdict="changes_requested", reviewed_commit="a"*40)}})
    def test_review_retries_keep_the_correction_and_its_own_round_limit(self, records):
        meta = dict(unit="u", review="review", correction="change", round=6, first_round=6)
        change = dict(id="change", description="Show current size")
        unit = dict(id="u", title="Editor", metadata=dict(initiative="root", repo="ui", plan="plan",
                    description="Size input", acceptance_criteria=["Allow automatic size"]))
        with patch.object(verify, "integrate"), patch.object(verify, "approved", return_value=(project("ui"), "a"*40, False)), \
                patch.object(verify, "bd", side_effect=[[dict(metadata=meta)], []]), \
                patch.object(verify.arbitrate, "bd", side_effect=[[unit], [change]]), \
                patch.object(tickets, "Children") as children:
            self.assertEqual("corrections", verify.verify("check")["status"])
        calls = children.return_value.add.call_args_list
        self.assertEqual(3, len(calls))
        for call in calls:
            data = call.args[3]
            self.assertEqual(("root", 7, 6, "change"),
                             (data["initiative"], data["round"], data["first_round"], data["correction"]))
            self.assertIn("Show current size", call.kwargs["brief"][0])
            self.assertIn("Allow automatic size", call.kwargs["brief"][0])

    @patch.object(verify, "records", return_value={"review": {"result": dict(
        verdict="approved", reviewed_commit="a"*40)}})
    def test_unit_resolution_uses_the_accepted_round(self, history):
        checks = [dict(id=str(i), labels=["action:verify"], metadata=dict(round=i, review="r", unit="u"), status="closed")
                  for i in (2, 1)]
        with patch.object(verify, "integrate", return_value="b"*40), \
                patch.object(verify, "approved", return_value=(project("api"), "a"*40, True)), \
                patch.object(verify, "bd", return_value=[checks[0]]):
            proof = verify.verify("2")
        with patch.object(complete, "bd", side_effect=[[dict(labels=["role:unit"])], checks]), \
                patch.object(complete, "records", return_value={"verify": {"result": proof}}) as records:
            result = complete.complete("u")
        records.assert_called_once_with("2")
        self.assertIn("b"*40, result["summary"])
        self.assertEqual("accepted", result["status"])

    def test_manual_close_without_verified_last_round_cannot_accept_unit(self):
        checks = [dict(id=str(i), labels=["action:verify"], metadata=dict(round=i, review="r", unit="u"), status="closed")
                  for i in (2, 1)]
        with patch.object(complete, "bd", side_effect=[[dict(labels=["role:unit"])], checks]), \
                patch.object(complete, "records", return_value={}) as records:
            self.assertEqual(complete.complete("u")["status"], "blocked")
            records.assert_called_once_with("2")

    def test_multi_repo_publishes_once_per_repo_only_after_verifying_all_heads(self):
        api, web = project("api"), project("web")
        deliveries = [(api, "b"*40, True), (api, "a"*40, True), (web, "a"*40, True)]
        task = {"id": "i", "title": "demo"}
        with patch.object(publish, "validated", return_value="passed"), \
                patch.object(publish, "candidates", return_value=["a", "b", "c"]), \
                patch.object(publish, "records", return_value={}), \
                patch.object(publish, "approved", side_effect=deliveries*2), \
                patch.object(publish, "publish", side_effect=["pr1", "pr2"]) as create:
            web.verify.return_value = "c"*40
            self.assertEqual(publish.run(task, False)["status"], "delivery_outdated")
            create.assert_not_called()
            web.verify.return_value = "a"*40
            self.assertEqual(publish.run(task, False)["pulls"], ["pr1", "pr2"])
            self.assertEqual(create.call_count, 2)
            api.git.assert_any_call("merge-base", "--is-ancestor", "b"*40, "a"*40)

    def test_wait_for_every_pr_and_reject_a_changed_branch(self):
        def info(repo):
            return dict(repo=repo, number=7, url="url/" + repo, upstream="team/" + repo,
                        origin="fork/" + repo, target_branch="main", source_branch="initiative/i",
                        source_commit="a"*40)
        def pr(repo, merged):
            return dict(html_url="url/" + repo, state="closed" if merged else "open",
                        merged_at="2026-12-13" if merged else None,
                        base=dict(ref="main", repo=dict(full_name="team/" + repo)),
                        head=dict(ref="initiative/i", sha="a"*40, repo=dict(full_name="fork/" + repo)))
        pulls = [info("api"), info("web")]
        with patch.object(cleanup, "api", side_effect=[pr("api", True), pr("web", False)]):
            self.assertEqual(cleanup.pull_status("i", pulls)[0], "pending")
        with patch.object(cleanup, "api", side_effect=[pr("api", True), pr("web", True)]):
            self.assertEqual(cleanup.pull_status("i", pulls)[0], "merged")
        with patch.object(cleanup, "api", return_value=pr("api", True)):
            self.assertEqual(cleanup.pull_status("other", pulls)[0], "blocked")

    def test_merge_signal_cannot_reopen_or_steal_a_cleanup(self):
        origin = dict(scope=dict(monitor="pull-requests"), key="c")
        link = dict(publication="p", initiative="i")
        signal = dict(metadata=dict(link, kapsulate_origin=origin, cleanup="c"))
        for state, owner in [("closed", ""), ("blocked", ""), ("deferred", "other")]:
            ticket = dict(metadata=dict(link, ticket_key="cleanup"), labels=["action:cleanup"],
                          status=state, assignee=owner)
            with patch.object(confirm, "bd", side_effect=[[signal], [ticket]]), \
                    patch.object(confirm, "command") as update:
                self.assertEqual(confirm.confirm("signal")["status"], "stale")
                update.assert_not_called()

    def test_cleanup_refuses_closed_unmerged_dirty_or_changed_worktrees(self):
        repo = project("api")
        info = dict(repo="api", number=7, url="url", upstream="team/app", origin="fork/app",
                    target_branch="main", source_branch=repo.branch, source_commit="a"*40)
        pr = dict(html_url="url", state="closed", base=dict(ref="main", repo=dict(full_name="team/app")),
                  head=dict(ref=repo.branch, sha="a"*40, repo=dict(full_name="fork/app")))
        rows = {"publish": {"result": {"pulls": [info]}}}
        def beads(op, task):
            return [dict(metadata=dict(initiative="i", publication="p"))] if op == "show" else []
        with patch.object(cleanup, "records", return_value=rows), patch.object(cleanup, "bd", side_effect=beads), \
                patch.object(cleanup, "Project", return_value=repo), patch.object(cleanup, "api", return_value=pr):
            self.assertEqual(cleanup.clean("i")[0], "blocked")
            pr["merged_at"] = "2026-12-13"
            repo.clean.return_value = False
            self.assertEqual(cleanup.clean("i")[0], "blocked")
            repo.clean.return_value = True
            repo.verify.return_value = "b"*40
            self.assertEqual(cleanup.clean("i")[0], "blocked")
            repo.verify.return_value = "a"*40
            pr["head"]["sha"] = "b"*40
            self.assertEqual(cleanup.clean("i")[0], "blocked")
            repo.git.assert_not_called()

    def test_recovery_never_pushes_or_opens_a_pr(self):
        repo = project("api")
        with patch.object(pulls, "remote", side_effect=["team/app", "fork/app"]), \
                patch.object(pulls, "api", return_value=[]) as github:
            self.assertIsNone(pulls.publish(repo, "demo", "a"*40, True))
            repo.git.assert_not_called()
            github.assert_called_once()
            self.assertEqual(len(github.call_args.args), 1)

    def test_parallel_scopes_keep_dependencies_and_serialize_overlaps_and_unknown_writers(self):
        def unit(key, paths, *deps):
            return dict(key=key, repo="app", write_paths=paths, depends_on=list(deps))
        plan = dict(action="split", subtasks=[
            unit("a", ["api"]), unit("b", ["panel"]), unit("c", ["api/main.go"]),
            unit("d", ["api2"], "b"), unit("all", [], "c", "d"), unit("last", ["docs"], "all")])
        graph = {item["key"]: set(deps) for item, deps in tickets.ordered_units(plan, "api")}
        self.assertEqual(graph, dict(a=set(), b=set(), c={"a"}, d={"b"}, all={"c", "d"}, last={"all"}))
        plan["subtasks"] = [unit("a", ["api"]), unit("b", ["panel"]), unit("both", [])]
        self.assertEqual(set(tickets.ordered_units(plan, "x")[-1][1]), {"a", "b"})
        for path in ("../outside", "/absolute", "a/*.py"):
            with self.assertRaises(ValueError):
                tickets.ordered_units(dict(action="split", subtasks=[unit("u", [path])]), "x")

    def test_monitor_groups_fixes_and_replaces_the_exhausted_check_before_releasing_it(self):
        report = dict(id="report", metadata=dict(blocked_task="v", blocked_at="time", checksum="hash",
                      kapsulate_origin=dict(key="v:hash", scope=dict(monitor="blocked-tasks"))))
        result = dict(action="fix", summary="Two related failures", question=None,
                      fixes=[dict(title=s, description=s, acceptance_criteria=[s]) for s in ("email", "ID")])
        failed = dict(id="v", parent="u", status="blocked", title="Verify", updated_at="time", revision=7,
                      labels=["action:verify"], metadata=dict(initiative="root", unit="u", review="r", round=5))
        evidence = dict(verify=dict(result=dict(status="blocked")),
                        review=dict(result=dict(verdict="changes_requested")))
        with patch.object(resolve, "bd", return_value=[failed]), patch.object(resolve, "records", return_value=evidence), \
                patch.object(resolve, "Children") as children:
            add = children.return_value.add
            add.return_value = "change"
            self.assertEqual("scheduled", resolve.resolve(report, result)["action"])
            children.assert_called_once_with("u")
            self.assertEqual(add.call_args.args[1], "action:correct")
            self.assertEqual(add.call_args.kwargs["brief"][1], ["email", "ID"])
            failed["updated_at"] = "new"
            self.assertEqual("dismiss", resolve.resolve(report, result)["action"])
            failed["updated_at"] = "time"
            failed["metadata"]["correction"] = "earlier"
            self.assertEqual("blocked", resolve.resolve(report, result)["action"])
            del failed["metadata"]["correction"]
            evidence["verify"]["result"]["reason"] = "Out of scope"
            self.assertEqual("blocked", resolve.resolve(report, result)["action"])
            del evidence["verify"]["result"]["reason"]
            add.assert_called_once()
        data = dict(change=dict(id="change", parent="u", metadata=add.call_args.args[3]),
                    u=dict(id="u", parent="root", status="open", labels=["role:unit"],
                           metadata=dict(repo="app", initiative="root")),
                    root=dict(id="root", status="open", labels=["role:initiative"]),
                    pub=dict(id="pub", status="open", labels=["action:publish"],
                             dependencies=[dict(id="u", dependency_type="blocks")]), v=failed)
        cleanup_task = dict(status="deferred", labels=["action:cleanup"], metadata=dict(publication="pub"))

        def bd(op, key):
            if op == "show":
                return [data[key]]
            return [failed] if key == "u" else [data["pub"], cleanup_task]
        order = []
        with patch.object(correct, "bd", bd), patch.object(correct, "records", return_value=evidence), \
                patch.object(correct, "command", side_effect=lambda *a: order.append(a)), \
                patch.object(correct, "create_round", side_effect=lambda *a, **kw: order.append(a)):
            self.assertEqual(correct.schedule("change")["status"], "scheduled")
            self.assertEqual(order[0], (data["u"], 6, ["change"]))
            self.assertEqual(order[1][:3], ("bd", "update", "v"))
            self.assertIn("--if-revision", order[1])
            self.assertEqual(order[1][-1], "closed")
