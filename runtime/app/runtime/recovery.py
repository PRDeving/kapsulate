"""Reconcile interrupted reservations without opening a second claim."""
import hashlib
import json
import random
import time
from pathlib import Path

from . import beads, worker
from .config import matches, require

DELAYS = (30, 120, 300)
INTERRUPTIONS = {"heartbeat_failed", "runtime_restarted", "worker_interrupted"}


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def folder(state, run):
    base = state / run["run_id"]
    attempt = run.get("resumes", 0)
    return base / f"resume-{attempt}" if attempt else base


def cause(run, path):
    if (path / "heartbeat-error.json").exists():
        return "heartbeat_failed"
    if run.get("boot_id") and run["boot_id"] != boot_id():
        return "runtime_restarted"
    return "worker_interrupted"


def scope(task):
    return hashlib.sha256(json.dumps({key: task.get(key) for key in
        ("parent", "metadata", "title", "description", "acceptance_criteria")}, sort_keys=True).encode()).hexdigest()


def eligible(task, run, hook, *, blocked=False, checking=False):
    if blocked:
        require(task["status"] == "blocked" and not task.get("assignee")
                and "execution-failed" in task["labels"], "Not an unassigned execution failure")
    elif task.get("assignee") != run["owner"] or task["status"] != "in_progress":
        raise beads.Stale(task["id"])
    require(not run.get("claim_scope") or run["claim_scope"] == scope(task), "Claim scope changed")
    labels = task.get("labels", [])
    require("manual" not in labels and not any(l.startswith("auth:") for l in labels)
            and matches(hook["claim"], dict(task, labels=[l for l in labels if l != "execution-failed"]))
            and not beads.unanswered(task),
            "Reservation needs intervention")
    require(checking or not task.get("is_blocked") and not any(
        d.get("dependency_type") in ("blocks", "conditional-blocks", "waits-for")
        and d.get("status") != "closed" for d in task.get("dependencies", [])),
        "Unresolved dependency")


def snapshot(path, run, hook, task):
    require((path / "request.json").is_file(), "Missing execution checkpoint")
    request = json.loads((path / "request.json").read_text())
    require(request["parent_run_id"] == run["run_id"] and request["owner"] == run["owner"]
            and request["task"] == task and request["action"] == hook["run"]
            and request["output"] == hook["output"], "Task or pipeline changed since interruption")
    values = []
    if isinstance(hook["run"], list):
        for index, step in enumerate(hook["run"]):
            result = path / f"stage-{index}" / "result.json"
            if not result.is_file():
                break
            values.append(worker.check(Path(request["root"]), step["output"], json.loads(result.read_text())))
    return dict(hook=hook["name"], cause=run["interruption"], stages=values,
                workspace_started=(path / "stage-1" / "prepared.json").exists(),
                previous=request.get("resume"))


def schedule(run, kind, *, immediate=False):
    count = len(run.get("interruptions", []))
    require(count < len(DELAYS), "Infrastructure recovery exhausted")
    delay = 0 if immediate else DELAYS[count] + random.uniform(0, 5)
    run.setdefault("interruptions", []).append(dict(type=kind, terminal=run["terminal"], at=time.time()))
    run.update(status="waiting", interruption=kind, retry_at=time.time() + delay, check_pending=True)
    for field in ("finished", "duration_seconds", "error"):
        run.pop(field, None)


def legacy_cause(run, path):
    error = run.get("error", {})
    if error.get("type") == "timeout" and (path / "heartbeat-error.json").exists():
        return "heartbeat_failed"
    if error.get("type") == "interrupted" and error.get("message") == "Terminal exited without a result":
        return cause(run, path)
    raise ValueError("No recoverable interruption recorded")
