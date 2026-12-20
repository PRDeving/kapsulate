"""One manual Beads prerequisite per provider and authentication incident."""
import socket
import subprocess
import uuid

from . import beads

PROVIDERS = {
    "codex": ("Codex", "codex login --device-auth", "codex login status"),
    "claude": ("Claude", "claude auth login", "claude auth status"),
    "github": ("GitHub", "gh auth login --hostname github.com --web\ngh auth setup-git",
               "gh auth status --hostname github.com"),
}


class Required(RuntimeError):
    def __init__(self, provider):
        self.provider = provider
        super().__init__(f"Sign in to {PROVIDERS[provider][0]} inside the node.")


def check_failure(detail, runner=None):
    """Classify at the failing step, before a pipeline loses its runner."""
    text = detail.lower()
    github = any(s in text for s in ("github.com", "github cli", "gh auth ", "gh: ", "gh_token"))
    if github and any(s in text for s in (
            "gh auth login", "not logged", "bad credentials", "http 401", "authentication failed",
            "could not read username", "permission denied (publickey)", "invalid token",
            "token is invalid", "requires authentication", "authentication required")):
        raise Required("github")
    if runner in ("codex", "claude") and any(s in text for s in (
            "not logged in", "unauthorized", "authentication failed", "invalid api key",
            "authentication_error", "please run /login", "please run codex login", "refresh_token_expired")):
        raise Required(runner)


def verify(provider):
    name, _, command = PROVIDERS[provider]
    try:
        result = subprocess.run(command.split(), timeout=20, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"Could not verify the {name} session.") from exc
    if result.returncode:
        raise ValueError(f"Verify the {name} session inside the node before resuming.")


def remember(store, provider, run):
    # Commit the intent with the pause. Reconciliation can replay it after
    # a crash between creating the prerequisite and linking a dependent.
    requests = store.get("authentication", {})
    incident = requests.setdefault(provider, dict(ref=f"kapsulate-auth-{provider}-{run['run_id']}",
                                                  tasks={}, hooks=[]))
    if run.get("task"):
        incident["tasks"][run["task"]] = run.get("owner")
    hook = [run.get("monitor"), run["hook"]]
    if hook not in incident["hooks"]:
        incident["hooks"].append(hook)
    store.put("authentication", requests)


def create(provider, ref):
    name, login, status = PROVIDERS[provider]
    try:
        node = str(uuid.UUID(socket.gethostname().removeprefix("kapsulate-")))
    except ValueError:
        node = "NODE_UUID"
    text = (f"The node needs a {name} session. From the host, open a terminal with\n"
            f"kapsulate node ssh {node}\n\nInside the node, run\n{login}\n{status}\n\n"
            f"Once signed in, run\nkapsulate-runtime resume --runner {provider}\n\n"
            "The engine will verify the session and close this task. Keep keys and codes off the board.")
    return beads.bd("create", "--type", "task", "--priority", "0", "--assignee", "kapsulate-user",
                    "--title", f"Sign in to {name}", "--description", text,
                    "--labels", f"manual,{beads.AWAITING_HUMAN},role:authentication,provider:{provider}",
                    "--external-ref", ref)


def reconcile(store, pauses, tasks):
    requests = store.get("authentication", {})
    if not requests:
        return
    by_id = {row["id"]: row for row in tasks}
    resolved = []
    for provider, incident in requests.items():
        ref = incident["ref"]
        gate = next((t for t in tasks if t.get("external_ref") == ref), None)
        paused = "runner:" + provider in pauses
        if paused:
            if not gate:
                gate = create(provider, ref)
            else:
                if gate["status"] == "closed":
                    beads.bd("reopen", gate["id"], raw=True)
                if beads.AWAITING_HUMAN not in (gate.get("labels") or []):
                    beads.bd("update", gate["id"], "--add-label", beads.AWAITING_HUMAN,
                             actor="kapsulate-user", raw=True)
        else:
            if gate and gate["status"] != "closed":
                beads.bd("close", gate["id"], "--reason", "Session verified inside the node.",
                         actor="kapsulate-user", raw=True)
            resolved.append(provider)
        marker = "auth:" + provider
        for task, owner in incident["tasks"].items():
            row = by_id.get(task)
            if not row or row["status"] == "closed" or row.get("assignee") not in (None, "", owner):
                continue
            marked = marker in (row.get("labels") or [])
            if paused:
                if not any(d.get("type") == "blocks" and d.get("depends_on_id") == gate["id"]
                           for d in row.get("dependencies", [])):
                    beads.bd("dep", "add", task, gate["id"], raw=True)
                if not marked or row["status"] != "blocked":
                    issue = beads.show(task)
                    if issue["status"] != "closed" and issue.get("assignee") in (None, "", owner):
                        beads.update(issue, dict(status="blocked", unassign=True, labels={"add": [marker]}))
            elif marked or (owner and row.get("assignee") == owner):
                issue = beads.show(task)
                if marked and issue["status"] in ("blocked", "open") and not issue.get("assignee"):
                    # bd ready still enforces all other outstanding dependencies.
                    beads.update(issue, dict(status="open", labels={"remove": [marker]}))
                elif owner and issue.get("assignee") == owner and issue["status"] == "in_progress":
                    # Resume may arrive before the first reconciliation of the failure.
                    beads.update(issue, dict(status="open", unassign=True), owner)
    if resolved:
        with store.db:
            store.put("authentication", {k: v for k, v in requests.items() if k not in resolved})
