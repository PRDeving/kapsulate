"""Translate committed Beads writes, ignoring intermediate snapshots for dispatch."""
import json


def semantic(row, previous):
    issue = row.get("issue") or {}
    event = dict(issue, **{"from": previous.get("status"), "to": issue.get("status")})
    if row["op"] == "comment":
        comment = row["comment"]
        try:
            record = json.loads(comment["text"])
        except ValueError:
            record = None
        if isinstance(record, dict) and record.get("kapsulate") == 1:
            if record.get("status") in ("started", "completed", "failed", "timeout", "invalid_output", "cancelled"):
                yield "run." + record["status"], dict(event, hook=record.get("hook"),
                                                      agent=record.get("agent"), execution=record)
        else:
            yield "task.commented", dict(event, comment=comment)
        return
    if row["op"] == "create":
        yield "task.created", event
    if not issue:
        return
    if event["from"] != event["to"]:
        if event["from"]:
            yield "task.exited", event
            yield "task.transitioned", event
        yield "task.entered", event
    if previous.get("assignee") != issue.get("assignee"):
        yield "task.assigned", event
    if issue.get("issue_type") == "question" and issue.get("status") == "closed" and issue.get("close_reason"):
        if previous.get("status") != "closed" or not previous.get("close_reason"):
            yield "task.answered", event


def availability(before, after):
    """Include changes to other tasks when a blocker closes."""
    def blocked(t):
        return bool(t.get("is_blocked") or t.get("status") == "blocked")
    for key, task in after.items():
        old = before.get(key, {})
        if blocked(old) != blocked(task):
            yield ("task.blocked" if blocked(task) else "task.unblocked"), task
        if task.get("available") and not old.get("available"):
            yield "task.available", task
        if task.get("children_done") and not old.get("children_done"):
            yield "task.children_completed", task
