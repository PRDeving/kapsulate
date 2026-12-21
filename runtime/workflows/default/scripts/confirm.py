#!/usr/bin/env python3
"""Deliver a monitor finding to an existing cleanup ticket without touching Git."""
import json
import sys

from initiative import bd, check, command


def confirm(task):
    meta = bd("show", task)[0]["metadata"]
    target = meta["cleanup"]
    origin = meta["kapsulate_origin"]
    check(origin["scope"]["monitor"] == "pull-requests" and origin["key"] == target,
          "Notification did not come from the PR monitor")
    ticket = bd("show", target)[0]
    info = ticket["metadata"]
    check("action:cleanup" in ticket["labels"] and info["ticket_key"] == "cleanup"
          and info["publication"] == meta["publication"] and info["initiative"] == meta["initiative"],
          "Notification does not match the cleanup ticket")
    if ticket["status"] != "deferred" or ticket.get("assignee"):
        return dict(status="stale", cleanup=target, summary=f"Ignored an outdated merge notice for {target}.")
    command("bd", "update", target, "--if-status", "deferred", "--if-assignee", "",
            "--if-revision", str(ticket["revision"]), "--status", "open")
    return dict(status="released", cleanup=target, summary=f"Released cleanup task {target} after merge.")


if __name__ == "__main__":
    print(json.dumps(confirm(json.load(sys.stdin)["task"]["id"])))
