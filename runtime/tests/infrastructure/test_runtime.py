"""Real Herdr, Dolt, Beads and Git. Simulated models and GitHub API, with real local remotes."""
import base64
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


MODEL = """#!/usr/bin/env python3
import json, os, sys, subprocess
from pathlib import Path
assert os.environ.get("HC_TERMINAL_ID"), "agent outside Herdr"
prompt = sys.stdin.read()
assert "--model" in sys.argv and "kapsulate" in prompt.lower()
task = os.environ.get("KAPSULATE_TASK_ID")
agent = os.environ["KAPSULATE_AGENT"]
skills = {"researcher": "kapsulate-context", "plan-reviewer": "kapsulate-context", "plan-arbitrator": "kapsulate-context",
          "arbitrator": "kapsulate-context", "validator": "kapsulate-context", "investigator": "kapsulate-context", "planner": "task-splitting", "developer": "development", "reviewer": "code-review",
          "workflow-specialist": "workflow-management", "operations": "kapsulate-context"}
if agent not in ("task-classifier", "ticket-assistant"):
    assert "name: kapsulate-context" in prompt and "name: " + skills[agent] in prompt
def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()
if agent not in ("workflow-specialist", "task-classifier", "ticket-assistant", "operations"):
    row = json.loads(subprocess.check_output(["bd", "show", task, "--json"]))[0]
    for field in ("description", "acceptance_criteria"):
        assert row[field].strip() and json.dumps(row[field], ensure_ascii=False) in prompt, field
if agent == "task-classifier":
    assert sys.argv[sys.argv.index("--sandbox")+1] == "read-only"
    assert "--approve-for-me" not in sys.argv
    data = json.loads(next(line for line in prompt.splitlines() if line.startswith("{")))
    assert data["id"] == task
    result = dict(route="use_workflow", summary="Code change", question=None, responsibilities=[])
    if data["title"] == "Create a GitHub PR template and change the workflow":
        assert "split" in prompt and "responsibilities" in prompt
        criteria = ["Problem", "Solution", "Implications", "Validation"]
        result.update(route="split", summary="Two independent responsibilities", responsibilities=[
            dict(route="use_workflow", title="PR template", description="Add a template to the repository",
                 acceptance_criteria=criteria),
            dict(route="workflow", title="PR publishing rule", description="Require concise PR descriptions",
                 acceptance_criteria=criteria)])
    elif "Docker Compose" in data["title"]:
        result.update(route="operation", summary="One-off operation")
        if data["title"] == "Docker Compose" and not data["answers"]:
            result.update(route="needs_input", question=dict(text="Which service?", options=["Proxy", "Backend"]))
    elif "/data/workflow/scripts/cleanup.py" in data["description"]:
        result.update(route="workflow", summary="Workflow cleanup")
    elif "every 2 hours" in data["description"]:
        result.update(route="workflow", summary="Monitor")
    elif data["title"] == "Automate":
        if not data["answers"]:
            assert "binary decision" in prompt
            assert "what each choice changes" in prompt
            result.update(route="needs_input",
                          summary="A monitor checks regularly. A hook runs when something happens.",
                          question=dict(text="What should I automate?",
                          options=["Configure a monitor", "Configure a hook"]))
        else:
            assert data["answers"] == [dict(question="What should I automate?", answer="Configure a monitor")]
            result.update(route="workflow")
elif agent == "ticket-assistant":
    assert not task and sys.argv[sys.argv.index("--sandbox")+1] == "read-only"
    data = json.loads(next(line for line in prompt.splitlines() if line.startswith("{")))["context"]
    reference, = data["tickets"]
    assert "Docker Compose" in data["message"]
    result = dict(summary="Pending", actions=[dict(action="create_operation", id=reference["id"], text="")])
elif agent == "operations":
    assert "--approve-for-me" in sys.argv and "docker compose stop" in prompt
    assert Path.cwd().name == "repo" and "Docker Compose" in prompt and task
    result = dict(status="completed", summary="Checked", evidence="Services stopped", question=None)
    if "Only the proxy" in prompt:
        result.update(status="blocked", summary="The proxy does not exist", evidence=None)
elif agent == "workflow-specialist":
    assert Path.cwd().name == "workflow"
    if "Automate" in prompt:
        subprocess.check_call(["kapsulate-runtime", "notify", "--ref", "@" + task, "--ref", "@hook:classify",
                               "--html", "Reviewing the <strong>workflow</strong>"])
    if "every 2 hours" in prompt:
        assert str(Path.cwd().parent / "monitors") in sys.argv
        path = Path.cwd().parent / "monitors" / "reviews"
        path.mkdir()
        (path / "check.py").write_text('#!/usr/bin/env python3\\nprint("{}")\\n')
        (path / "check.py").chmod(0o755)
        (path / "result.json").write_text('{"type":"object"}')
        hook = dict(name="check", on=dict(every="2h"), run=[dict(script="check.py", output="result.json")])
        (path / "monitor.yaml").write_text(json.dumps(dict(name="reviews", hooks=[hook])))
    command = "reload" if (Path.cwd() / "workflow.yaml").exists() else "restart"
    status = json.loads(subprocess.check_output(["kapsulate-runtime", command, "--json"]))
    result = dict(summary="Restarted", files=[], validation="ok", activated=status["loaded"])
elif agent == "investigator":
    assert "Unblock" in prompt
    result = dict(action="fix", summary="Confirmed", question=None,
                  fixes=[dict(key="fix", title="Fix waiting", description="Fix the cause",
                              acceptance_criteria=["The blocker is resolved"]),
                         dict(key="cleanup", title="Fix cleanup", description="Fix /data/workflow/scripts/cleanup.py",
                              acceptance_criteria=["Cleanup handles base merges"])])
elif agent == "arbitrator":
    result = dict(action="correct", summary="Fix blocker", cases=[],
                  decisions=[dict(ticket=f, decision="retain", reason="Still missing") for f in row["metadata"]["batch"]])
elif agent == "researcher":
    result = dict(risk="low", summary="File", inventory=[
        dict(id="file", source="request", consumer="test", stimulus="Read", expected="File", check="test -s result")])
elif agent in ("plan-reviewer", "plan-arbitrator"):
    result = dict(verdict="approved", summary="Checked", findings=[], resolved=[], question=None)
    if (Path.home() / "audit").exists():
        assert "dependencies" in prompt and "inventory" in prompt
        finding = dict(id="P1", unit="a", severity="structural", inventory_id="file",
                       detail="Read the first byte", expected="Nonempty", check="test -s result",
                       justification="Check before delivery")
        if agent == "plan-arbitrator":
            finding["severity"] = "functional"
        result.update(verdict="revise", findings=[finding])
elif agent == "planner":
    matrix = [dict(inventory_id="file", criterion=1, scenario="Delivery", expected="File exists", check="test -s result")]
    result = dict(title="Write result", repo=".", summary="Create the result file", action="implement", question=None,
                  exclusions=[], acceptance_criteria=["has file"], acceptance_matrix=matrix, subtasks=[])
    if (Path.home() / "scope").exists():
        result.update(action="split", acceptance_matrix=[], subtasks=[
            dict(key=k, repo=".", title=k, description="Scope " + k, acceptance_criteria=["Check " + k],
                 dependency_reasons=[], acceptance_matrix=matrix, write_paths=[k], provides_contracts=[],
                 requires_contracts=[], depends_on=[]) for k in ("first", "other")])
    if (Path.home() / "audit").exists():
        units = [dict(key=k, repo=".", title=k, description="Scope " + k, acceptance_criteria=["Check " + k],
                      dependency_reasons=[], acceptance_matrix=matrix, write_paths=[], provides_contracts=[],
                      requires_contracts=[], depends_on=[]) for k in ("a", "b")]
        if row["metadata"].get("targets"):
            assert row["metadata"]["targets"] == ["a"]
            units[0]["description"] = "Amended A"
            result.update(action="amend", subtasks=units[:1], acceptance_matrix=[])
        else:
            result.update(action="split", subtasks=units, acceptance_matrix=[])
    if (Path.home() / "split").exists():
        rows = json.loads(subprocess.check_output(["bd", "comments", task, "--json"]))
        if not any('"action": "needs_input"' in c["text"] for c in rows):
            assert "how the answer will be used" in prompt
            result.update(action="needs_input", acceptance_matrix=[], question="Which repository?",
                          summary="Several projects are available. Your answer tells us where to make the changes.")
        else:
            result.update(action="split", acceptance_matrix=[], subtasks=[
                dict(key="a", repo=".", title="First", description="Scope A", acceptance_criteria=["Check A"], dependency_reasons=[], acceptance_matrix=matrix, write_paths=[], provides_contracts=[], requires_contracts=[], depends_on=[]),
                dict(key="b", repo=".", title="Second", description="Scope B", acceptance_criteria=["Check B"], dependency_reasons=[], acceptance_matrix=matrix, write_paths=[], provides_contracts=[], requires_contracts=[], depends_on=[])])
elif agent == "validator":
    prepared = json.JSONDecoder().raw_decode(prompt.split("Prepared workspace: ")[-1])[0]
    tree, = prepared["repositories"]
    assert git("rev-parse", "HEAD") == tree["commit"] and Path.cwd() == Path(tree["cwd"])
    subprocess.run(["test", "-s", "result"], check=True)
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True)
    result = dict(verdict="passed", summary="Combined check passed", fixes=[],
                  checks=[dict(repo=".", commit=tree["commit"], kind="suite", command="git diff --exit-code HEAD",
                               exit_code=0, evidence="Clean tree"),
                          dict(repo=".", commit=tree["commit"], kind="integration", command="test -s result",
                               exit_code=0, evidence="Nonempty result")])
    if (Path.home() / "fail-combined").exists() and (Path("result").read_text() != "fixed"):
        assert not (Path.home() / "pr.json").exists()
        result["checks"][-1].update(command="test result = fixed", exit_code=1, evidence="Wrong contents")
        result.update(verdict="changes_requested", summary="Contents differ",
                      fixes=[dict(unit=prepared["units"][0]["id"], title="Fix contents",
                                  description="Write fixed", acceptance_criteria=["result contains fixed"])])
elif agent == "developer":
    prepared = json.JSONDecoder().raw_decode(prompt.split("Prepared workspace: ")[-1])[0]
    ids = [c["case_id"] for c in prepared["acceptance_matrix"]]
    ids.extend(f["id"] for f in prepared["finding_tickets"] if f["status"] != "closed")
    branch = git("branch", "--show-current")
    tree = Path.cwd()
    assert tree.parent == Path.home() / "worktrees" / branch.split("/")[1]
    filename = "result"
    if (Path.home() / "scope").exists():
        assert branch.startswith("unit/")
        if prepared["write_paths"] == ["other"]:
            filename = "other"
        elif not prepared["approved_files"]:
            result = dict(repo=".", summary="One more file is needed.", status="needs_input",
                          question=dict(write_files=["result"]), evidence=[], source_branch=None,
                          target_branch=None, source_commit=None, tests=[])
            Path(sys.argv[sys.argv.index("--output-last-message")+1]).write_text(json.dumps(result))
            sys.exit(0)
        else:
            assert prepared["approved_files"] == ["result"]
    else:
        assert branch.startswith("initiative/")
    (tree/filename).write_text(task if any((Path.home() / m).exists() for m in ("split", "arbitrate")) else "ok")
    if "Write fixed" in prompt:
        assert not (Path.home() / "pr.json").exists()
        assert not git("ls-remote", "origin", "refs/heads/" + branch)
        (tree/"result").write_text("fixed")
    git("-C", str(tree), "add", filename)
    git("-C", str(tree), "commit", "-m", "Development")
    result = dict(repo=".", summary="Development", status="implemented", question=None,
                  evidence=[dict(id=i, result="OK") for i in ids], source_branch=branch, target_branch="main", source_commit=git("rev-parse",branch),tests=["ok"])
else:
    prepared = json.JSONDecoder().raw_decode(prompt.split("Prepared workspace: ")[-1])[0]
    scripts = Path(next(line.removeprefix("Context scripts: ") for line in prompt.splitlines()
                        if line.startswith("Context scripts: ")))
    delivery = json.loads(subprocess.check_output(["python3", scripts/"execution.py", prepared["delivery_run"],
                                                   "--task", prepared["delivery_task"]]))
    assert prepared["delivery_task"] != task
    assert delivery["hook"] == "develop" and delivery["status"] == "completed"
    assert delivery["result"]["source_commit"] == git("rev-parse", "HEAD")
    git("diff", "origin/" + prepared["target_branch"] + "...HEAD")
    result = dict(repo=".", summary="Review", reviewed_commit=git("rev-parse","HEAD"),
                  reviewed_run=prepared["delivery_run"],
                  assessments=[dict(case_id=c["case_id"], outcome="passed", evidence="test -s result")
                               for c in prepared["acceptance_matrix"]],
                  resolved=[dict(ticket=f["id"], evidence="Checked") for f in prepared["finding_tickets"]
                            if f["status"] != "closed"],
                  verdict="approved", findings=[], question=None)
    assert len(prepared["review_history"]) == row["metadata"]["round"] - 1
    if (Path.home() / "scope").exists() and prepared["write_paths"] == ["first"]:
        assert prepared["approved_files"] == ["result"]
        if "review_repair" not in prepared:
            result["assessments"] = []
        else:
            assert prepared["review_repair"]["reviewed_commit"] == result["reviewed_commit"]
    if (Path.home() / "arbitrate").exists() and row["metadata"]["round"] == 2:
        ref = result.pop("resolved")[0]["ticket"]
        result["assessments"][0]["outcome"] = "failed"
        result.update(verdict="changes_requested", resolved=[],
                      findings=[dict(case_id="C1", origin="unknown", detail="Missing validation", ticket=ref,
                                     severity="major", resolution="Validate", justification="Still invalid")])
    if (Path.home() / "correction").exists():
        (Path.home() / "correction").unlink()
        result["assessments"][0]["outcome"] = "failed"
        result.update(verdict="changes_requested",
                      findings=[dict(case_id="C1", origin="unknown", detail="Missing validation", ticket=None,
                                     severity="major", resolution="Validate", justification="Invalid output")])
assert Path(sys.argv[0]).name == "codex"
assert sys.argv[sys.argv.index("--model")+1] == ("gpt-6-luna" if agent == "task-classifier" else "gpt-6.2-sol")
Path(sys.argv[sys.argv.index("--output-last-message")+1]).write_text(json.dumps(result))
"""


GH = """#!/usr/bin/env python3
from pathlib import Path
import json, sys, subprocess
args = sys.argv[1:]
if args[0] == "repo":
    print("team/demo")
    sys.exit(0)
assert args[:3] == ["api", "--hostname", "github.com"]
assert args[3].startswith("repos/team/demo/pulls")
path = Path.home() / "pr.json"
if "--method" in args:
    assert not path.exists(), "Duplicate PR"
    request = json.load(sys.stdin)
    assert request["draft"] and request["base"] == "main" and request["head"].startswith("initiative/")
    ref = request["head"].split(":")[-1]
    sha = subprocess.check_output(["git","ls-remote","origin","refs/heads/"+ref], text=True).split()[0]
    pr = dict(number=1, html_url="https://github.com/team/demo/pull/1", state="open", merged_at=None,
              head=dict(ref=ref, sha=sha, repo=dict(full_name="team/demo")),
              base=dict(ref="main",repo=dict(full_name="team/demo")))
    path.write_text(json.dumps(pr))
    print(path.read_text())
elif "?" in args[3]:
    print("[" + path.read_text() + "]" if path.exists() else "[]")
else:
    pr = json.loads(path.read_text())
    if not (Path.home() / "hold").exists():
        pr.update(merged_at="2026-12-13T21:00:00Z", state="closed")
    print(json.dumps(pr))
"""


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for folder in ("home", "beads", "xdg", "bin"):
            (self.root / folder).mkdir(mode=0o700)
        for name in ("claude", "codex"):
            exe = self.root / "bin" / name
            exe.write_text(MODEL)
            exe.chmod(0o755)
        gh = self.root / "bin/gh"
        gh.write_text(GH)
        gh.chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.root / "home"), BEADS_DIR=str(self.root / "beads"),
                        XDG_STATE_HOME=str(self.root / "state"), XDG_CONFIG_HOME=str(self.root / "config"),
                        XDG_RUNTIME_DIR=str(self.root / "xdg"), KAPSULATE_DATA=str(self.root),
                        KAPSULATE_CWD=str(self.repo), HC_SESSION="kapsulate-test", BD_NON_INTERACTIVE="1",
                        PATH=str(self.root / "bin")+":"+os.environ["PATH"])
        shutil.copytree(Path(__file__).resolve().parents[2] / "workflows/default", self.root / "workflow")
        self.call("git", "init", "-b", "main")
        self.call("git", "config", "user.email", "test@example.com")
        self.call("git", "config", "user.name", "Test")
        (self.repo / "src").mkdir()
        (self.repo / "src/base").write_text("base")
        self.call("git", "add", "src/base")
        self.call("git", "commit", "-m", "Base")
        for name in ("origin",):
            remote = str(self.root / name)
            self.call("git", "clone", "--bare", ".", remote)
            self.call("git", "remote", "add", name, remote)
            self.call("git", "fetch", name)
            self.call("git", "remote", "set-head", name, "main")
        self.call("bd", "init", "--server", "--stealth", "--skip-agents", "--skip-hooks",
                  "--non-interactive", "--prefix", "example", "--quiet", cwd=self.root)
        self.addCleanup(self.call, "bd", "dolt", "stop")
        self.call("hc", "server", "start")
        self.addCleanup(self.call, "hc", "server", "stop")
        supervisor = subprocess.Popen(["kapsulate-runtime", "_supervise"], env=self.env, cwd=self.repo)
        self.addCleanup(supervisor.wait, 15)
        self.addCleanup(supervisor.terminate)
        for _ in range(100):
            if (self.root / "xdg/runtime.sock").exists():
                break
            time.sleep(.2)

    def call(self, *args, cwd=None):
        return subprocess.check_output(args, cwd=cwd or self.repo, env=self.env, text=True, timeout=60).strip()

    def cli(self, *args):
        return json.loads(self.call("kapsulate-runtime", *args, "--json"))

    def wait_for(self, condition):
        deadline = time.monotonic() + 130
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            status = self.cli("status")
            self.assertFalse(status.get("problem"), status)
            time.sleep(.8)
        self.fail(str(self.cli("runs"))[:3200])

    def check_pulls(self, dry_run=False):
        monitor = "pull-requests"
        path = self.root / "monitors" / monitor
        if not path.exists():
            self.wait_for(lambda: any(r["hook"] == "publish" and r["status"] == "completed"
                                      for r in self.cli("runs")))
            shutil.copytree(Path(__file__).resolve().parents[2] / "monitors" / monitor, path)
            self.cli("reload")
            self.assertTrue(self.cli("monitor", "validate", monitor)["valid"])
            run_id = None  # The first scan is scheduled immediately.
        else:
            flags = ["--dry-run"] if dry_run else []
            run_id = self.cli("monitor", "run", monitor, *flags)["run_id"]
        def finished():
            for r in self.cli("runs"):
                if r.get("monitor") == monitor and (run_id is None or r["run_id"] == run_id):
                    if r["status"] not in ("running", "starting", "delivering"):
                        self.assertEqual(r["status"], "completed", r)
                        self.assertEqual(r["result"]["errors"], [])
                        return r
        return self.wait_for(finished)

    def test_web_monitor_goes_to_specialist_and_survives_reload(self):
        self.cli("pause", "--agent", "workflow-specialist")
        task = self.call("bd", "create", "--type", "task", "--title", "Create a monitor",
                         "--description", "Check PRs every 2 hours and leave comments",
                         "--external-ref", "kapsulate-web-" + "f"*32, "--silent")
        self.wait_for(lambda: "action:configure" in self.cli("explain", task)["task"].get("labels", []))
        self.assertIn("Pause", self.cli("explain", task)["hooks"]["workflow-specialist"])
        self.cli("resume", "--agent", "workflow-specialist")
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "closed")
        self.assertEqual(self.cli("monitors")["reviews"]["hooks"]["check"]["every"], "2h")
        self.assertFalse(json.loads(self.call("bd", "children", task, "--json")))
        self.assertEqual([r["hook"] for r in reversed(self.cli("runs")) if r["task"] == task],
                         ["intake", "classify", "workflow-specialist"])

    def test_split_request_tracks_template_and_workflow_as_separate_initiatives(self):
        self.cli("pause", "--hook", "plan")
        message = ("Create a GitHub PR template and change the workflow\n"
                   "Every PR must concisely explain the problem, solution, implications and validation.")
        request = json.loads(subprocess.check_output(
            ["kapsulate-runtime", "send", "--json"], input=message, env=self.env,
            cwd=self.repo, text=True, timeout=60))["task_id"]

        def initiatives():
            rows = json.loads(self.call("bd", "children", request, "--json")) or []
            if len(rows) == 2 and all("role:initiative" in row.get("labels", []) for row in rows):
                return {row["title"]: row["id"] for row in rows}

        tickets = self.wait_for(initiatives)
        project, workflow = tickets["PR template"], tickets["PR publishing rule"]
        self.wait_for(lambda: self.cli("explain", workflow)["task"]["status"] == "closed")
        root = self.cli("explain", request)["task"]
        self.assertEqual((root["description"], root["status"], root["labels"]), (message, "open", ["role:split-request"]))
        for ticket in (project, workflow):
            task = self.cli("explain", ticket)["task"]
            self.assertEqual(task["acceptance_criteria"], "- Problem\n- Solution\n- Implications\n- Validation")
        self.assertEqual(self.cli("explain", project)["task"]["status"], "open")
        self.cli("resume", "--hook", "plan")
        self.check_pulls()
        self.wait_for(lambda: self.cli("explain", request)["task"]["status"] == "closed")
        runs = self.cli("runs")
        self.assertEqual([request], [r["task"] for r in runs if r["hook"] == "classify"])
        self.assertEqual([workflow], [r["task"] for r in runs if r["hook"] == "workflow-specialist"])
        self.assertEqual([project], [r["task"] for r in runs if r["hook"] == "initialize-task"])

    def test_authentication_requires_verified_session_before_retry(self):
        codex = self.root / "bin/codex"
        codex.write_text("""#!/bin/sh
if [ "$1 $2" = "login status" ]; then
    test -f "$HOME/logged-in"
    exit $?
fi
echo "401 Unauthorized" >&2
exit 1
""")
        task = self.call("bd", "create", "--type", "task", "--title", "Automate", "--silent")
        def issues():
            return json.loads(self.call("bd", "list", "--all", "--json"))
        def show(ticket):
            return json.loads(self.call("bd", "show", ticket, "--json"))[0]
        self.wait_for(lambda: show(task)["status"] == "blocked")
        gate, = [t for t in issues() if t["id"] != task]
        self.assertEqual(("open", "kapsulate-user", "task", 0),
                         (gate["status"], gate["assignee"], gate["issue_type"], gate["priority"]))
        self.assertIn("codex login --device-auth", gate["description"])
        self.assertIn("awaiting-human", gate["labels"])
        self.assertNotIn("awaiting-human", show(task)["labels"])
        self.assertFalse(show(task).get("assignee"))
        self.assertIn("auth:codex", show(task)["labels"])
        self.assertEqual([gate["id"]], [d["id"] for d in show(task)["dependencies"]
                                       if d["dependency_type"] == "blocks"])
        self.call("bd", "--actor", "kapsulate-user", "update", gate["id"], "--remove-label", "awaiting-human")
        self.cli("restart")
        self.wait_for(lambda: "awaiting-human" in show(gate["id"])["labels"])
        with self.assertRaises(subprocess.CalledProcessError):
            self.cli("resume", "--runner", "codex")
        self.assertIn("runner:codex", self.cli("status")["paused"])
        self.call("bd", "--actor", "kapsulate-user", "close", gate["id"], "--reason", "done")
        self.wait_for(lambda: show(gate["id"])["status"] == "open")
        self.assertEqual("blocked", show(task)["status"])
        self.assertEqual(2, len(issues()))
        (self.root / "home/logged-in").touch()
        self.cli("pause", "--hook", "classify")
        self.cli("resume", "--runner", "codex")
        self.wait_for(lambda: show(task)["status"] == "open")
        self.assertEqual("closed", show(gate["id"])["status"])
        self.assertEqual(["action:classify"], show(task)["labels"])
        codex.write_text(MODEL)
        self.cli("resume", "--hook", "classify")
        self.wait_for(lambda: any(t["issue_type"] == "question" for t in issues())
                      and not self.cli("runs", "--active"))
        pending, = json.loads(self.call("bd", "list", "--label", "awaiting-human", "--status", "open", "--json"))
        self.assertEqual("question", pending["issue_type"])
        self.assertEqual(["failed", "completed"], [r["status"] for r in reversed(self.cli("runs"))
                                                  if r["hook"] == "classify" and r["task"] == task])

    def test_classifier_rechecks_after_answer(self):
        task = self.call("bd", "create", "--type", "task", "--title", "Automate", "--silent")
        question, = self.wait_for(lambda: json.loads(self.call("bd", "list", "--type", "question", "--json")))
        self.wait_for(lambda: not self.cli("runs", "--active"))
        self.assertFalse(json.loads(self.call("bd", "children", task, "--json")))
        self.assertEqual(["action:classify"], self.cli("explain", task)["task"]["labels"])
        self.assertFalse(self.cli("explain", task)["ready"])
        db = sqlite3.connect(self.root / "runtime/state.sqlite")
        self.addCleanup(db.close)

        def notices(kind):
            rows = db.execute("SELECT payload FROM event_outbox ORDER BY seq")
            return [item for (raw,) in rows if (event := json.loads(raw))["kind"] == "notification.created"
                    and (item := json.loads(base64.b64decode(event["patch_json"])))["kind"] == kind]

        notice, = self.wait_for(lambda: notices("question"))
        self.assertEqual(("question", question["id"], "What should I automate?"),
                         (notice["kind"], notice["task"], notice["message"]))
        self.cli("restart")
        self.assertEqual([notice], notices("question"))
        self.assertEqual("open", self.cli("explain", question["id"])["task"]["status"])
        row, = db.execute("SELECT value FROM settings WHERE key=?", ("board:" + question["id"],)).fetchone()
        published = json.loads(row)
        self.assertTrue(published["description"].startswith(
            "A monitor checks regularly. A hook runs when something happens.\n\nWhat should I automate?"))
        self.assertEqual(["Configure a monitor", "Configure a hook"], published["question_options"])
        message = f"/kapsulate-answer @{question['id']} {published['question_version']} 1"
        receipt = json.loads(subprocess.check_output(
            ["kapsulate-runtime", "send", "--json"], input=message, env=self.env,
            cwd=self.repo, text=True, timeout=60))
        self.assertEqual({"answered": question["id"]}, receipt)
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "closed")
        emitted = self.wait_for(lambda: notices("notify"))
        self.assertEqual([(task, "workflow-specialist", "Reviewing the workflow")],
                         [(n["task"], n["agent"], n["message"]) for n in emitted])
        self.assertEqual("html", emitted[0]["format"])
        self.assertEqual([dict(kind="ticket", name=task), dict(kind="hook", name="classify")],
                         emitted[0]["references"])
        self.assertIn({"tag": "strong"}, emitted[0]["parts"])
        self.assertEqual([r["hook"] for r in reversed(self.cli("runs")) if r["task"] == task],
                         ["intake", "classify", "classify", "workflow-specialist"])

    def test_large_operation_without_user_workflow(self):
        self.cli("stop")
        (self.root / "workflow/workflow.yaml").unlink()
        self.assertFalse(self.cli("start")["loaded"])
        prefix = "Stop Docker Compose\n"
        message = prefix + "Ω" * ((3 * 1024 * 1024 - len(prefix)) // 2)
        receipt = json.loads(subprocess.check_output(
            ["kapsulate-runtime", "send", "--json"], input=message, env=self.env,
            cwd=self.repo, text=True, timeout=60))
        task = receipt["task_id"]
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "closed")
        child, = json.loads(self.call("bd", "children", task, "--json"))
        self.assertEqual(message, child["description"])
        self.assertEqual(["intake", "classify", "operate", "complete-operation-request"],
                         [r["hook"] for r in reversed(self.cli("runs"))])

    def test_operation_from_classifier_and_assistant(self):
        self.cli("pause", "--hook", "operate")
        original = self.call("bd", "create", "--type", "task", "--title", "Stop Docker Compose",
                             "--description", "Only test services", "--silent")
        reference = self.call("bd", "create", "--type", "task", "--title", "Web service", "--labels", "manual",
                              "--silent")
        message = "Stop Docker Compose for @" + reference
        def send():
            return json.loads(subprocess.check_output(
                ["kapsulate-runtime", "prompt", "--request-id", "a"*32, "--json"],
                input=message, env=self.env, cwd=self.repo, text=True, timeout=60))
        self.assertEqual(send(), send())
        def operations():
            rows = json.loads(self.call("bd", "list", "--all", "--label", "action:operate", "--json")) or []
            return rows if len(rows) == 2 else None
        rows = self.wait_for(operations)
        self.assertTrue(all(set(t["labels"]) == {"action:operate", "role:operation"} for t in rows))
        self.assertEqual({t["description"] for t in rows}, {message, "Only test services"})
        child, = [t for t in rows if t.get("parent") == original]
        self.assertEqual("open", self.cli("explain", original)["task"]["status"])
        self.cli("resume", "--hook", "operate")
        self.wait_for(lambda: self.cli("explain", original)["task"]["status"] == "closed")
        self.wait_for(lambda: all(t["status"] == "closed" for t in operations()))
        self.assertEqual("open", self.cli("explain", reference)["task"]["status"])
        comments = json.loads(self.call("bd", "comments", reference, "--json"))
        prompt, = [c for c in comments if c["author"] == "kapsulate-user"]
        reply, = [c for c in comments if c["author"] == json.loads(prompt["text"])["run_id"]]
        self.assertEqual(message, json.loads(prompt["text"])["text"])
        self.assertEqual(prompt["id"], json.loads(reply["text"])["reply_to"])
        operation, = [t for t in rows if t["description"] == message]
        self.assertIn(operation["parent"], json.loads(reply["text"])["text"])
        self.wait_for(lambda: self.cli("explain", operation["parent"])["task"]["status"] == "closed")
        runs = self.cli("runs")
        self.assertEqual(sorted(t["id"] for t in rows),
                         sorted(r["task"] for r in runs if r["agent"] == "operations"))
        self.assertEqual({original: [child["id"]], operation["parent"]: [operation["id"]]},
                         {r["task"]: r["reported_tasks"] for r in runs if r["hook"] == "classify"})

    def test_operation_preserves_clarifications_and_leaves_blocked_request_open(self):
        source = self.call("bd", "create", "--type", "task", "--title", "Docker Compose",
                           "--description", "Stop a service", "--acceptance", "Preserve data", "--silent")
        question, = self.wait_for(lambda: json.loads(self.call("bd", "list", "--type", "question", "--json")))
        self.wait_for(lambda: not self.cli("runs", "--active"))
        self.call("bd", "close", question["id"], "--reason", "Only the proxy")
        child, = self.wait_for(lambda: json.loads(self.call("bd", "children", source, "--json")))
        def blocked():
            row = self.cli("explain", child["id"])["task"]
            return row if row["status"] == "blocked" and "manual" in row.get("labels", []) else None
        operation = self.wait_for(blocked)
        self.assertIn("Only the proxy", operation["description"])
        self.assertEqual(operation["acceptance_criteria"], "Preserve data")
        self.assertEqual(self.cli("explain", source)["task"]["status"], "open")

    def test_classifier_config_persists_and_respects_runner_pause(self):
        self.assertEqual(self.cli("classifier"), dict(runner="codex", model="gpt-6-luna"))
        self.cli("pause", "--runner", "claude")
        self.cli("classifier", "--runner", "claude", "--model", "sonnet")
        self.cli("restart")
        task = self.call("bd", "create", "--type", "task", "--title", "New search", "--silent")
        self.wait_for(lambda: "action:classify" in self.cli("explain", task)["task"].get("labels", []))
        self.assertIn("runner:claude", self.cli("explain", task)["hooks"]["classify"])
        self.assertEqual(self.cli("classifier"), dict(runner="claude", model="sonnet"))
        self.assertEqual(self.cli("agents")["workflow-specialist"]["runner"], "codex")
        self.cli("pause", "--hook", "initialize-task")
        (self.root / "runtime/task-classifier.yaml").write_text("runner: codex\nmodel: gpt-6-luna\n")
        self.wait_for(lambda: "action:initialize" in self.cli("explain", task)["task"].get("labels", []))
        run, = [r for r in self.cli("runs") if r["agent"] == "task-classifier"]
        self.assertEqual((run["runner"], run["model"]), ("codex", "gpt-6-luna"))

    def test_plan_arbitration_enriches_only_affected_unit(self):
        (self.root / "home/audit").touch()
        self.cli("pause", "--hook", "develop")
        task = self.call("bd", "create", "--type", "task", "--title", "Audit", "--silent")
        self.wait_for(lambda: any(r["hook"] == "expand" and r["status"] == "completed"
                                 and r["result"]["status"] == "expanded" for r in self.cli("runs")))
        units = {c["metadata"]["key"]: c["metadata"] for c in json.loads(
            self.call("bd", "children", task, "--json")) if "role:unit" in c["labels"]}
        self.assertIn("Amended A", units["a"]["description"])
        self.assertEqual("Read the first byte", units["a"]["acceptance_matrix"][-1]["scenario"].split("] ")[-1])
        self.assertEqual("Scope b", units["b"]["description"])
        self.assertEqual(1, len(units["b"]["acceptance_matrix"]))
        hooks = [r["hook"] for r in self.cli("runs")]
        self.assertEqual((2, 2, 1), tuple(hooks.count(h) for h in ("plan", "assess", "judge-plan")))

    def test_scoped_delivery_repairs_review_on_the_same_commit(self):
        (self.root / "home/scope").touch()
        task = self.call("bd", "create", "--type", "task", "--title", "Scoped delivery", "--silent")
        question, = self.wait_for(lambda: json.loads(self.call("bd", "list", "--type", "question", "--json")))
        self.assertIn("result", question["description"])
        self.call("bd", "close", question["id"], "--reason", "Allow these files for this unit")
        self.assertEqual(len(self.check_pulls()["reported_tasks"]), 1)
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "closed")
        runs = self.cli("runs")
        reviews = [r for r in runs if r["hook"] == "review"]
        repair, = [r for r in reviews if r["result"]["verdict"] == "repair"]
        approved, = [r for r in reviews if r["task"] == repair["task"] and r["result"]["verdict"] == "approved"]
        self.assertEqual(repair["result"]["reviewed_commit"], approved["result"]["reviewed_commit"])
        self.assertEqual(2, sum(r["hook"] == "develop" and r["result"]["status"] == "implemented" for r in runs))

    def test_question_and_split(self):
        (self.root / "home/split").touch()
        (self.root / "home/correction").touch()
        task = self.call("bd", "create", "--type", "task", "--title", "Split", "--silent")
        questions = self.wait_for(lambda: json.loads(self.call("bd", "list", "--type", "question", "--json")))
        self.assertTrue(questions[0]["description"].startswith(
            "Several projects are available. Your answer tells us where to make the changes.\n\nWhich repository?"))
        self.assertTrue(questions[0]["acceptance_criteria"].strip())
        self.assertIn("question", questions[0]["labels"])
        self.assertIn("awaiting-human", questions[0]["labels"])
        planning = next(r["task"] for r in self.cli("runs") if r["hook"] == "plan")
        self.wait_for(lambda: any(d["id"] == questions[0]["id"] and d["dependency_type"] == "blocks"
                                  for d in self.cli("explain", planning)["task"]["dependencies"]))
        self.assertFalse(self.cli("explain", planning)["ready"])
        self.call("bd", "close", questions[0]["id"], "--reason", "Use the root")
        self.assertEqual(len(self.check_pulls()["reported_tasks"]), 1)
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "closed")
        children = json.loads(self.call("bd", "children", task, "--json"))
        self.assertEqual(sorted(c["title"] for c in children if "role:unit" in c["labels"]), ["First", "Second"])
        self.assertTrue(all(c["status"] == "closed" for c in children))
        for row in json.loads(self.call("bd", "list", "--all", "--limit", "0", "--json")):
            self.assertTrue(row["description"].strip(), row["id"])
            self.assertTrue(row["acceptance_criteria"].strip(), row["id"])
        runs = self.cli("runs")
        self.assertEqual(sum(r["hook"] == "plan" for r in runs), 2)
        by_title = {c["title"]: c["id"] for c in children}
        self.assertEqual({r["task"] for r in runs if r["hook"] == "plan"}, {by_title["Analysis · Split"]})
        phases = []
        for name, rounds in [("First", 2), ("Second", 1)]:
            tickets = json.loads(self.call("bd", "children", by_title[name], "--json"))
            findings = [t for t in tickets if "role:finding" in t["labels"]]
            self.assertEqual(len(findings), rounds - 1)
            self.assertTrue(all(f["status"] == "closed" for f in findings))
            tickets = [t for t in tickets if t not in findings]
            self.assertEqual(len(tickets), 3 * rounds)
            for number in range(1, rounds + 1):
                group = {c["labels"][0]: c for c in tickets if c["metadata"]["round"] == number}
                dev, review, verify = [group["action:" + key] for key in ("develop", "review", "verify")]
                current, other = ("A", "B") if name == "First" else ("B", "A")
                for ticket in (dev, review):
                    self.assertIn("Scope " + current, ticket["description"])
                    self.assertIn("Check " + current, ticket["acceptance_criteria"])
                    self.assertNotIn("Check " + other, ticket["acceptance_criteria"])
                self.assertEqual(review["metadata"]["development"], dev["id"])
                self.assertEqual(verify["metadata"]["review"], review["id"])
                if number == 2:
                    self.assertEqual(dev["metadata"]["previous_review"], phases[1])
                    self.assertIn(phases[1], dev["description"])
                phases.extend([dev["id"], review["id"], verify["id"]])
        self.assertEqual([r["task"] for r in reversed(runs) if r["hook"] in ("develop", "review", "verify")],
                         phases)
        self.assertEqual([r["result"]["status"] for r in reversed(runs) if r["hook"] == "verify"],
                         ["corrections", "approved", "approved"])
        self.assertEqual(sum(r["hook"] == "publish" for r in runs), 1)
        self.assertEqual(self.call("git", "rev-list", "--count", "initiative/" + task), "4")

    def wait_for_specialist_restart(self, run):
        # The specialist restarts the daemon. Even the status probe in wait_for
        # can hit the old socket. The worker writes its result after restart.
        result = self.root / "runtime" / run["run_id"] / "result.json"
        deadline = time.monotonic() + 130
        while not result.exists():
            if time.monotonic() >= deadline:
                self.fail(f"Missing specialist result: {result}")
            time.sleep(.2)
        self.wait_for(lambda: not self.cli("runs", "--active"))

    def test_specialist_survives_its_own_restart_without_workflow(self):
        self.cli("stop")
        (self.root / "workflow/workflow.yaml").unlink()
        self.assertFalse(self.cli("start")["loaded"])
        task = self.call("bd", "create", "--type", "task", "--labels", "manual",
                         "--title", "Diagnose", "--silent")
        run = self.cli("run", "workflow-specialist", "--task", task)
        self.wait_for_specialist_restart(run)
        row, = self.cli("runs")
        self.assertEqual(row["run_id"], run["run_id"])
        self.assertEqual(row["status"], "completed", row)
        self.assertFalse(row["result"]["activated"])

    def test_switch_specialist_without_bypassing_runner_pause(self):
        agent = "workflow-specialist"
        self.cli("specialist", "--runner", "claude", "--model", "sonnet")
        self.cli("pause", "--runner", "claude")
        task = self.call("bd", "create", "--type", "task", "--labels", "manual",
                         "--title", "Repair", "--silent")
        def paused(scope):
            attempt = subprocess.run(["kapsulate-runtime", "run", agent, "--task", task],
                                     cwd=self.repo, env=self.env, text=True, capture_output=True, timeout=15)
            self.assertNotEqual(attempt.returncode, 0)
            self.assertIn(scope, attempt.stderr)
            self.assertEqual(self.cli("runs"), [])

        paused("runner:claude")
        self.cli("stop")
        (self.root / "workflow/workflow.yaml").unlink()
        settings = self.cli("specialist", "--runner", "codex", "--model", "gpt-6.2-sol")
        self.assertEqual(settings, {"runner": "codex", "model": "gpt-6.2-sol"})
        self.assertFalse(self.cli("start")["loaded"])
        self.assertEqual(self.cli("agents")[agent]["runner"], "codex")
        self.cli("pause", "--runner", "codex")
        paused("runner:codex")
        self.cli("resume", "--runner", "codex")
        run = self.cli("run", agent, "--task", task)
        self.wait_for_specialist_restart(run)
        run, = self.cli("runs")
        self.assertEqual(run["status"], "completed", run)
        self.assertEqual((run["runner"], run["model"]), ("codex", "gpt-6.2-sol"))
        self.assertEqual(self.cli("status")["paused"], ["runner:claude"])
        self.assertEqual(self.cli("specialist"), settings)

    def test_invalid_script_output_and_hot_reload(self):
        workflow = self.root / "workflow"
        script = workflow / "bad.sh"
        script.write_text("#!/bin/sh\necho '{}'\n")
        script.chmod(0o755)
        path = workflow / "workflow.yaml"
        valid = """agents: {}
hooks:
  - name: test-script
    on: task.available
    claim: {type: task, labels: {every: [test], count: 1}}
    run: {script: bad.sh}
    output: schemas/publish.json
    outcomes:
      - when: {status: published}
        transition: {status: closed}
"""
        path.write_text(valid)
        self.assertTrue(self.cli("reload")["loaded"])
        loaded = self.cli("hooks")
        self.assertEqual([name for name, hook in loaded.items() if not hook.get("system")], ["test-script"])
        path.write_text(valid + valid.split("hooks:")[1].replace("test-script", "conflict"))
        error = self.wait_for(lambda: self.cli("status")["config_error"])
        self.assertIn("Conflict between test-script and conflict", error)
        self.assertEqual(self.cli("hooks"), loaded)
        task = self.call("bd", "create", "--title", "Fail", "--type", "task", "-l", "test", "--silent")
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "blocked")
        run, = self.cli("runs")
        self.assertEqual(run["error"]["type"], "invalid_output")
        self.assertEqual(json.loads(self.cli("logs", run["run_id"])["result.json"])["error"], run["error"])

    def test_interrupted_claim_survives_restart_without_a_second_round(self):
        workflow = self.root / "workflow"
        (workflow / "value.json").write_text('{"type":"object","required":["ok"]}')
        (workflow / "workflow.yaml").write_text("""agents: {}
hooks:
  - name: research
    on: task.available
    claim: {type: task, labels: {every: [test], count: 1}}
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - {script: interrupt.py, output: value.json}
      - {script: finish.py, output: value.json}
    outcomes:
      - when: {}
        transition: {status: closed, unassign: true}
""")
        script = workflow / "interrupt.py"
        script.write_text("""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
run = json.load(sys.stdin)["run_id"]
state = Path(os.environ["KAPSULATE_DATA"]) / "runtime"
scratch = Path(os.environ["TMPDIR"])
assert scratch.parent == state / "scratch"
assert Path(os.environ["GOCACHE"]).parent == scratch
(state / ("scratch-" + run)).write_text(str(scratch))
if "-resume-" not in run:
    folder = state / run
    (folder / "heartbeat-error.json").write_text("{}")
    time.sleep(120)
print(json.dumps({"ok": True}))
""")
        script.chmod(0o755)
        script = workflow / "finish.py"
        script.write_text('#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(json.load(sys.stdin)["input"]))\n')
        script.chmod(0o755)
        self.assertTrue(self.cli("reload")["loaded"])
        task = self.call("bd", "create", "--title", "Interrupt", "--type", "task", "-l", "test", "--silent")
        self.wait_for(lambda: any(r["status"] == "waiting" for r in self.cli("runs")))
        run, = self.cli("runs")
        self.assertEqual(self.cli("explain", task)["task"]["assignee"], run["run_id"])
        self.assertEqual(run["interruption"], "heartbeat_failed")
        self.cli("restart")
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "closed")
        result, = self.cli("runs")
        self.assertEqual((result["run_id"], result["resumes"], result["attempt"]), (run["run_id"], 1, 1))
        self.assertEqual(result["result"], {"ok": True})
        state = self.root / "runtime"
        paths = [Path((state / ("scratch-" + run["run_id"] + suffix)).read_text()) for suffix in ("", "-resume-1")]
        self.assertNotEqual(*paths)
        self.wait_for(lambda: not any(path.exists() for path in paths))

    def test_recover_after_publication_before_output(self):
        script = self.root / "workflow/scripts/publish.py"
        script.write_text(script.read_text().replace("    print(json.dumps(result))",
                           "    if not recovery: sys.exit(1)\n    print(json.dumps(result))"))
        task = self.call("bd", "create", "--type", "task", "--title", "Recover", "--silent")
        self.assertEqual(len(self.check_pulls()["reported_tasks"]), 1)
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "closed")
        self.assertEqual(self.call("git", "rev-list", "--count", "HEAD"), "1")
        publish, = [r for r in self.cli("runs") if r["hook"] == "publish"]
        self.assertEqual(publish["result"]["status"], "published")
        self.assertTrue(publish["terminal"].endswith("-check"))

    def test_failed_integrated_check_corrects_then_retests_before_any_push(self):
        (self.root / "home/fail-combined").touch()
        task = self.call("bd", "create", "--type", "task", "--title", "Add file", "--silent")
        self.check_pulls()
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "closed")
        runs = list(reversed(self.cli("runs")))
        gates = [r for r in runs if r["hook"] == "validate-integration"]
        self.assertEqual(["corrections", "passed"], [r["result"]["status"] for r in gates])
        self.assertEqual(gates[0]["task"], gates[1]["task"])
        self.assertEqual(1, sum(r["hook"] == "correct-unit" for r in runs))
        self.assertEqual(1, sum(r["hook"] == "publish" for r in runs))
        self.assertEqual("fixed", self.call("git", "show", "initiative/" + task + ":result"))

    def test_arbitration_retains_one_finding_across_three_rounds(self):
        for name in ("arbitrate", "correction"):
            (self.root / "home" / name).touch()
        task = self.call("bd", "create", "--type", "task", "--title", "Add file", "--silent")
        self.check_pulls()
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "closed")
        runs = list(reversed(self.cli("runs")))
        gates = [r["result"] for r in runs if r["hook"] == "verify"]
        self.assertEqual(["corrections", "corrections", "approved"], [g["status"] for g in gates])
        self.assertEqual(gates[0]["batch"], gates[1]["batch"])
        finding, = gates[0]["batch"]
        self.assertEqual("closed", self.cli("explain", finding)["task"]["status"])
        self.assertEqual([gates[1]["arbitration"]], [r["task"] for r in runs if r["hook"] == "arbitrate"])
        self.assertEqual(1, sum(r["hook"] == "publish" for r in runs))

    def test_delivery(self):
        self.assertTrue(self.cli("status")["loaded"])
        hold = self.root / "home/hold"
        hold.touch()
        self.cli("pause")
        task = self.call("bd", "create", "--type", "task", "--title", "Add file", "--silent")
        self.assertIn("global", self.cli("restart")["paused"])
        self.assertEqual(self.cli("runs"), [])
        self.cli("resume")
        self.assertEqual(self.check_pulls()["result"]["findings"], [])
        root = self.cli("explain", task)["task"]
        self.assertEqual(root["description"], "Create the result file")
        self.assertIn("has file", root["acceptance_criteria"])
        dev_id = next(r["task"] for r in self.cli("runs") if r["hook"] == "develop")
        dev = self.cli("explain", dev_id)["task"]
        self.assertIn("Write result", dev["title"])
        self.assertIn("Create the result file", dev["description"])
        self.assertIn("has file", dev["acceptance_criteria"])
        tree, = (self.root / "home/worktrees" / task).iterdir()
        self.assertEqual((tree / "result").read_text(), "ok")
        self.cli("restart")
        for path, mode in [(tree.parent, 0o700), (tree, 0o755), (tree / ".git", 0o600),
                           (tree / "src", 0o755), (tree / "src/base", 0o644), (tree / "result", 0o644)]:
            self.assertEqual(path.stat().st_mode & 0o777, mode, path)
        self.assertFalse((self.repo / "result").exists())
        self.assertTrue(self.call("git", "ls-remote", "origin", "refs/heads/initiative/" + task))
        cleanup = next(r["result"]["cleanup"] for r in self.cli("runs") if r["hook"] == "expand")
        self.assertFalse(any(r["hook"] == "cleanup" for r in self.cli("runs")))
        self.assertEqual(self.cli("explain", cleanup)["task"]["status"], "deferred")
        self.assertFalse(self.cli("explain", cleanup)["ready"])
        self.assertEqual(self.cli("explain", task)["task"]["labels"], ["role:initiative"])
        self.assertEqual(self.cli("explain", task)["task"]["status"], "open")
        hold.unlink()
        preview = self.check_pulls(dry_run=True)
        self.assertEqual(preview["result"]["findings"][0]["key"], cleanup)
        self.assertNotIn("reported_tasks", preview)
        self.assertTrue(tree.exists())
        self.cli("pause", "--hook", "confirm-merge")
        signal, = self.check_pulls()["reported_tasks"]
        self.assertEqual(self.check_pulls()["reported_tasks"], [signal])
        self.assertTrue(tree.exists())
        self.cli("resume", "--hook", "confirm-merge")
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "closed")
        runs = self.cli("runs")
        self.assertEqual([(r["hook"], r["status"]) for r in reversed(runs) if not r.get("monitor")],
                         [(h, "completed") for h in ("intake", "classify", "initialize-task", "research", "plan", "expand", "develop", "review",
                                                      "verify", "complete-unit", "validate-integration", "publish", "confirm-merge",
                                                      "cleanup", "complete-initiative")])
        self.assertFalse(tree.exists())
        self.assertEqual(self.cli("stats", "--agent", "developer")[0]["runs"], 1)
        self.assertEqual(self.cli("stop")["service"], "stopped")
        self.assertTrue(self.cli("start")["loaded"])

    def test_monitor_runs_without_task_and_deduplicates_across_restart(self):
        self.cli("pause", "--hook", "investigate")
        self.cli("pause", "--monitor", "blocked-tasks")
        shutil.copytree(Path(__file__).resolve().parents[2] / "monitors", self.root / "monitors")
        self.cli("reload")
        self.assertTrue(self.cli("monitor", "validate", "blocked-tasks")["valid"])
        self.call("bd", "create", "--type", "task", "--title", "Do not automate", "--labels", "manual",
                  "--status", "blocked", "--silent")
        task = self.call("bd", "create", "--type", "task", "--title", "Waiting",
                         "--status", "blocked", "--silent")
        self.cli("resume", "--monitor", "blocked-tasks")

        def completed(count):
            runs = [r for r in self.cli("runs") if r.get("monitor") == "blocked-tasks"]
            if len(runs) >= count and runs[0]["status"] not in ("running", "starting", "delivering"):
                self.assertEqual("completed", runs[0]["status"], runs[0])
                return runs[0]

        first = self.wait_for(lambda: completed(1))
        self.assertIsNone(first["task"])
        report, = first["reported_tasks"]
        self.assertEqual(task, self.cli("explain", report)["task"]["metadata"]["blocked_task"])
        self.call("bd", "update", report, "--status", "blocked")
        # Let the automatic escalation release its slot before restarting
        # with a single admission slot and running the monitor manually.
        self.wait_for(lambda: any(r["hook"] == "escalate-report" and r["task"] == report
                                  and r["status"] == "completed" for r in self.cli("runs")))
        question, = json.loads(self.call("bd", "list", "--type", "question", "--json"))
        self.cli("restart")
        self.cli("monitor", "run", "blocked-tasks")
        second = self.wait_for(lambda: completed(2))
        self.assertEqual([report], second["reported_tasks"])
        self.assertEqual(1, len(second["result"]["findings"]))
        self.call("bd", "close", question["id"], "--reason", "Handled separately")
        self.call("bd", "close", report, "--reason", "Done")
        self.cli("monitor", "run", "blocked-tasks", "--dry-run")
        self.assertNotIn("reported_tasks", self.wait_for(lambda: completed(3)))
        self.cli("monitor", "run", "blocked-tasks")
        self.assertEqual([report], self.wait_for(lambda: completed(4))["reported_tasks"])
        self.call("bd", "update", task, "--description", "The blocker changed")
        self.cli("monitor", "run", "blocked-tasks")
        latest, = self.wait_for(lambda: completed(5))["reported_tasks"]
        self.assertNotEqual(report, latest)
        self.cli("pause", "--hook", "plan")
        self.cli("resume", "--hook", "investigate")
        self.wait_for(lambda: self.cli("explain", latest)["task"]["status"] == "closed")
        investigation = next(r for r in self.cli("runs") if r["hook"] == "investigate")
        fix, cleanup = investigation["reported_tasks"]
        self.wait_for(lambda: self.cli("explain", cleanup)["task"]["status"] == "closed")
        self.assertEqual(["classify", "workflow-specialist"],
                         [r["hook"] for r in reversed(self.cli("runs")) if r["task"] == cleanup])
        self.wait_for(lambda: "role:initiative" in self.cli("explain", fix)["task"].get("labels", []))
        self.assertEqual(["classify", "initialize-task"],
                         [r["hook"] for r in reversed(self.cli("runs")) if r["task"] == fix])
        self.assertIn("The blocker is resolved", self.cli("explain", fix)["task"]["acceptance_criteria"])
        self.assertEqual(latest, self.cli("explain", fix)["task"]["metadata"]["kapsulate_origin"]["scope"]["task"])

    def test_generic_sequence_without_git_or_agents(self):
        self.cli("stop")
        self.call("git", "status")
        (self.repo / ".git").rename(self.root / "unused-git")
        workflow = self.root / "workflow"
        (workflow / "value.json").write_text('{"type":"object","required":["ok"]}')
        (workflow / "group.json").write_text('{"type":"object","required":["both","last"]}')
        script = workflow / "value.py"
        script.write_text('#!/usr/bin/env python3\nimport json\nprint(json.dumps({"ok": True}))\n')
        script.chmod(0o755)
        (workflow / "workflow.yaml").write_text("""agents: {}
limits: {concurrency: 2}
hooks:
  - name: process
    on: task.available
    claim: {labels: {every: [action:initialize], count: 1}}
    run:
      sequence:
        - name: both
          output: pair.json
          parallel:
            - {name: a, script: value.py, output: value.json}
            - {name: b, script: value.py, output: value.json}
        - {name: last, script: value.py, output: value.json}
    output: group.json
    outcomes:
      - when: {}
        transition: {status: closed, unassign: true}
""")
        (workflow / "pair.json").write_text('{"type":"object","required":["a","b"]}')
        self.assertTrue(self.cli("start")["loaded"])
        task = self.call("bd", "create", "--type", "task", "--title", "Plain", "--silent")
        self.wait_for(lambda: self.cli("explain", task)["task"]["status"] == "closed")
        run, classifier, intake = self.cli("runs")
        self.assertEqual(["intake", "classify", "process"], [intake["hook"], classifier["hook"], run["hook"]])
        self.assertEqual("use_workflow", classifier["result"]["route"])
        self.assertEqual(run["result"], {"both": {"a": {"ok": True}, "b": {"ok": True}}, "last": {"ok": True}})
        db = sqlite3.connect(self.root / "runtime/state.sqlite")
        self.addCleanup(db.close)
        events = [json.loads(row[0]) for row in db.execute("SELECT payload FROM event_outbox ORDER BY seq")]
        workers = {}
        for event in events:
            if event["source"] == "herdr" and event["data"]["run_id"] != classifier["run_id"]:
                self.assertEqual(run["run_id"], event["data"]["run_id"])
                workers.setdefault(event["data"]["terminal"], []).append(event["kind"])
        self.assertEqual(len(workers), 4)  # Parent, two parallel steps and the final step.
        for transitions in workers.values():
            self.assertEqual(transitions, ["worker.started", "worker.completed"])

    def test_context_skill_reads_parent_answers_and_specific_attempts(self):
        scripts = Path("/opt/kapsulate/app/runtime/skills/kapsulate-context/scripts")

        def context(name, *args):
            return json.loads(self.call("python3", str(scripts / (name + ".py")), "--task", child, *args))

        parent = self.call("bd", "create", "--type", "task", "--labels", "manual",
                           "--title", "Parent", "--silent")
        child = self.call("bd", "create", "--type", "task", "--labels", "manual", "--parent", parent,
                          "--title", "Child", "--silent")
        question = self.call("bd", "create", "--type", "question", "--title", "Which?", "--silent")
        self.call("bd", "dep", "add", child, question)
        self.call("bd", "close", question, "--reason", "Second option")
        self.assertEqual(context("parent")["id"], parent)
        self.assertEqual(context("dependencies")[0]["close_reason"], "Second option")
        for run, hook, status in [("one", "first", "completed"), ("two", "second", "completed"),
                                  ("three", "first", "failed")]:
            record = dict(kapsulate=1, run_id=run, hook=hook, status=status, agent=None)
            if status == "completed":
                record["result"] = {"value": run}
            self.call("bd", "--actor", run, "comments", "add", child, json.dumps(record))
        self.assertEqual(context("results", "--hook", "first", "--latest", "--field", "value"), "one")
        self.assertEqual(context("execution", "two")["result"]["value"], "two")
        self.assertEqual([r["run_id"] for r in context("history", "--hook", "first")], ["one", "three"])
