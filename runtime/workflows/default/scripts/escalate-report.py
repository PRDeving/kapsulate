#!/usr/bin/env python3
"""An exhausted investigation cannot be investigated by another report."""
import json
import sys

from initiative import bd


def escalation(ticket):
    info = ticket.get("metadata") or {}
    target = info.get("blocked_task")
    origin = info.get("kapsulate_origin", {})
    skip = dict(action="dismiss", summary="No unresolved technical failure.", fixes=[], question=None)
    if (not target or origin.get("scope", {}).get("monitor") != "blocked-tasks"
            or origin.get("key") != target + ":" + info.get("checksum", "")
            or ticket.get("assignee") or ticket["status"] != "blocked"):
        return skip
    source = bd("show", target)[0]
    if (source["status"] != "blocked" or source.get("updated_at") != info.get("blocked_at")
            or "manual" in source["labels"] or not any("execution-failed" in row["labels"]
                                                       for row in (ticket, source))):
        return skip
    return dict(action="needs_input", fixes=[],
                summary=f"Work stopped on “{source.get('title') or target}”. "
                        "The automatic checks could not find a safe way to continue. "
                        "Your answer will guide the next check before work resumes.",
                question=f"What should we check before continuing task {target}?")


if __name__ == "__main__":
    task = json.load(sys.stdin)["task"]["id"]
    print(json.dumps(escalation(bd("show", task)[0])))
