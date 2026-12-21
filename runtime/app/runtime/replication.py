"""Public resource fields. A missing patch key leaves the old value intact."""
import hashlib
import re

from .beads import binary_question
from .config import slots


TASK_FIELDS = """id title description acceptance_criteria issue_type status priority assignee
                 parent created_at updated_at closed_at close_reason defer_until""".split()
RUN_FIELDS = """run_id task tickets hook status agents agent slots stages started finished
                attempt runner model monitor dry_run terminal""".split()
FLAGS = ("available", "is_blocked", "children_done")


def task_view(issue, previous, reconciled, closing_run=None):
    view = {key: issue[key] for key in TASK_FIELDS if key in issue}
    if issue.get("status") == "closed" and issue.get("issue_type") != "question":
        if closing_run and closing_run.get("task") == issue["id"] and closing_run["status"] == "completed":
            result = closing_run.get("result")
            summary = result.get("summary") if isinstance(result, dict) else None
            if isinstance(summary, str) and summary.strip():
                view["resolution"] = summary.strip()
        elif previous.get("resolution") and previous.get("closed_at") == issue.get("closed_at"):
            # List snapshots and later edits don't carry the journal actor.
            view["resolution"] = previous["resolution"]
    view.update(binary_question(issue))
    view["labels"] = sorted(set(issue.get("labels") or []))
    # Journal rows lack the dependency graph and ready queue.
    graph = issue if reconciled else previous
    view["blocked_by"] = sorted(set(graph.get("blocked_by") or []))
    for key in FLAGS:
        view[key] = bool(graph.get(key))
    return view


def diff(before, after):
    return {k: after.get(k) for k in sorted(before.keys() | after.keys()) if before.get(k) != after.get(k)}


def task_changes(before, after):
    if not after:
        return {"task.deleted": {}} if before else {}
    if not before:
        return {"task.created": after}
    changes = diff(before, after)
    result = {}
    if "status" in changes:
        result["task.transitioned"] = {"from": before.get("status"), "to": changes.pop("status")}
    if "labels" in changes:
        old, new = set(before["labels"]), set(changes.pop("labels"))
        result["task.labeled"] = dict(added=sorted(new - old), removed=sorted(old - new))
    for key, kind in (("assignee", "assigned"), ("available", "available" if after["available"] else "unavailable"),
                      ("is_blocked", "blocked" if after["is_blocked"] else "unblocked"),
                      ("children_done", "children_completed" if after["children_done"] else "children_reopened")):
        if key in changes:
            result["task." + kind] = {key: changes.pop(key)}
    if "blocked_by" in changes:
        kind = "task.blocked" if after["is_blocked"] else "task.unblocked"
        result.setdefault(kind, {})["blocked_by"] = changes.pop("blocked_by")
    if "close_reason" in changes and after.get("issue_type") == "question" and after.get("status") == "closed":
        result["task.answered"] = {"close_reason": changes.pop("close_reason")}
    if "task.transitioned" in result:
        for key in ("closed_at", "close_reason", "resolution"):
            if key in changes:
                result["task.transitioned"][key] = changes.pop(key)
    if result and "updated_at" in changes:
        next(iter(result.values()))["updated_at"] = changes.pop("updated_at")
    if changes:
        result["task.changed"] = changes
    return result


def run_changes(previous, run):
    def public(row):
        return {key: row[key] for key in RUN_FIELDS if key in row}
    return diff(public(previous), public(run)) if previous else public(run)


def monitor_view(name, definition, error, clock, paused):
    # Even invalid directory names must not block the node's ordered journal.
    identity = name if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,255}", name) else (
        "m." + hashlib.sha256(name.encode(errors="surrogateescape")).hexdigest())
    hooks = {}
    if not error:
        for key, hook in definition["hooks"].items():
            values = clock(hook)
            hooks[key] = dict(every=hook["on"]["every"], paused=bool(paused(hook)),
                              **{k: values[k] for k in ("next_run", "last_success") if k in values})
    state = ("error" if error else "disabled" if not definition.get("enabled", True)
             else "paused" if all(h["paused"] for h in hooks.values()) else "active")
    return dict(id=identity, name=name.encode(errors="replace").decode(), state=state, hooks=hooks)


def monitor_changes(before, after):
    if not after:
        yield "monitor.deleted", {}
    elif not before:
        yield "monitor.created", after
    else:
        if before["state"] != after["state"]:
            yield "monitor.changed", {"state": after["state"]}
        old, new = before["hooks"], after["hooks"]
        # Hook names belong in the patch. Event metadata is truncated at 256 characters.
        for key in sorted(old.keys() | new.keys()):
            if key not in new:
                yield "monitor.hook_removed", {"hooks": {key: None}}
            elif key not in old:
                yield "monitor.hook_added", {"hooks": {key: new[key]}}
            elif old[key] != new[key]:
                yield "monitor.hook_changed", {"hooks": {key: diff(old[key], new[key])}}


def agent_catalog(engine):
    """Expose only the public settings of the definitions admitted by the dispatcher."""
    agents, errors = [], []

    def hook_names(hooks):
        uses = {}
        for hook, definition in hooks.items():
            for stage in slots(definition["run"]):
                for name in stage:
                    if name is not None:
                        uses.setdefault(name, set()).add(hook)
        return uses

    def add(scope, definitions, uses, disabled=False):
        for name, agent in sorted(definitions.items(), key=lambda item: str(item[0])):
            if not isinstance(name, str) or not name or not isinstance(agent["model"], str):
                errors.append(scope)
                continue
            pauses = {"global", "agent:" + name, "runner:" + agent["runner"]}
            if scope.startswith("monitors/"):
                pauses.add("monitor:" + scope.removeprefix("monitors/"))
            state = "disabled" if disabled else "paused" if engine.pauses & pauses else "available"
            limits = {key: value for key, value in agent.get("limits", {}).items()
                      if key in ("timeout", "concurrency", "max_runs_per_task")}
            agents.append(dict(scope=scope, name=name, runner=agent["runner"], model=agent["model"],
                               skills=[s for s in agent.get("skills", []) if isinstance(s, str)],
                               limits=limits, hooks=sorted(uses.get(name, ())), state=state))

    if engine.agent_errors:
        errors.append("system")
    uses = hook_names(engine.config["hooks"])
    add("system", engine.system_agents, uses)
    if engine.loaded:
        add("workflow", engine.config["agents"], uses)
    if engine.config_error and engine.root.exists():
        errors.append("workflow")
    for name in sorted(engine.monitors.errors):
        errors.append("monitors/" + name.encode(errors="replace").decode())
    for name, definition in sorted(engine.monitors.definitions.items()):
        if name not in engine.monitors.errors:
            add("monitors/" + name, definition["agents"], hook_names(definition["hooks"]),
                not definition.get("enabled", True))
    return dict(agents=agents, errors=sorted(set(errors)))
