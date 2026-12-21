#!/usr/bin/env python3
"""An exhausted investigation cannot be investigated by another report."""
import json
import sys

from initiative import bd, records


def escalation(ticket, previous=None):
    info = ticket.get("metadata") or {}
    target = info.get("blocked_task")
    origin = info.get("kapsulate_origin", {})
    skip = dict(action="dismiss", summary="No current automatic block.", fixes=[], question=None)
    if (not target or origin.get("scope", {}).get("monitor") != "blocked-tasks"
            or origin.get("key") != target + ":" + info.get("checksum", "")
            or ticket.get("assignee") or ticket["status"] != "blocked"):
        return skip
    source = bd("show", target)[0]
    if (source["status"] != "blocked" or source.get("updated_at") != info.get("blocked_at")
            or "manual" in source.get("labels", [])):
        return skip
    if any(d.get("issue_type") == "question" and d.get("dependency_type") == "blocks"
           for d in ticket.get("dependencies", [])):
        return dict(action="blocked", fixes=[], question=None,
                    summary="The previous decision did not unblock this task. Manual review required.")
    diagnosis = (previous or {}).get("summary", "").strip()
    if not diagnosis:
        diagnosis = "The last check failed before it could suggest a safe correction. " \
                    "Retrying could repeat work. Describe what should change before another attempt."
    title = source.get("title") or target
    return dict(action="needs_input", fixes=[], summary=f"Work stopped on “{title}”. {diagnosis}",
                question=f"What change would resolve the blocker for “{title}” ({target})?")


if __name__ == "__main__":
    task = json.load(sys.stdin)["task"]["id"]
    previous = records(task).get("investigate", {}).get("result")
    print(json.dumps(escalation(bd("show", task)[0], previous)))
