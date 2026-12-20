#!/usr/bin/env python3
"""Schedule corrections on the original unit, including after publication."""
import json
import sys

from initiative import Project, bd, check, command, records
from pulls import api, identity
from tickets import create_round


def reopen(ticket):
    if ticket["status"] == "closed":
        command("bd", "reopen", ticket["id"], "--if-revision", str(ticket["revision"]),
                "--reason", "Correction requested for the delivery")


def check_delivery(publication, info):
    pulls = records(publication)["publish"]["result"]["pulls"]
    previous, = [pr for pr in pulls if pr["repo"] == info["repo"]]
    project = Project(info["initiative"], info["repo"])
    pr = api(f"{previous['upstream']}/pulls/{previous['number']}")
    check(pr["state"] == "open" and identity(pr, previous) and pr["html_url"] == previous["url"]
          and project.branch == previous["source_branch"] and project.base() == previous["target_branch"]
          and project.verify() == previous["source_commit"] and project.clean(),
          "PR or worktree no longer matches the published delivery")


def schedule(task):
    request = bd("show", task)[0]
    meta = request["metadata"]
    unit = bd("show", meta["unit"])[0]
    info = unit["metadata"]
    root = bd("show", meta["initiative"])[0]
    check(request["parent"] == unit["id"] and unit["parent"] == root["id"] == info["initiative"]
          and "role:unit" in unit["labels"] and "role:initiative" in root["labels"]
          and root["status"] == "open" and unit["status"] in ("closed", "open"),
          "Correction does not match an active unit")
    siblings = bd("children", root["id"])
    publication, = [c["id"] for c in siblings if "action:publish" in c.get("labels", [])]
    cleanup, = [c for c in siblings if "action:cleanup" in c.get("labels", [])]
    delivery = bd("show", publication)[0]
    check(delivery["status"] in ("closed", "open") and not delivery.get("assignee")
          and cleanup["status"] == "deferred" and cleanup["metadata"]["publication"] == publication
          and any(d["id"] == unit["id"] and d["dependency_type"] == "blocks"
                  for d in delivery["dependencies"]), "Publication is not waiting for this unit")

    children = bd("children", unit["id"])
    checks = [c for c in children if "action:verify" in c.get("labels", [])]
    # If the unit already closed, let later work on the same branch finish first.
    pending = list(checks)
    if unit["status"] == "closed":
        for sibling in siblings:
            if ("role:unit" in sibling.get("labels", []) and sibling["status"] != "closed"
                    and sibling["metadata"]["repo"] == info["repo"]):
                pending.extend(c for c in bd("children", sibling["id"]) if "action:verify" in c.get("labels", []))
    for verification in pending:
        if verification["status"] != "closed" and verification["metadata"].get("correction") != task:
            command("bd", "dep", "add", task, verification["id"])
            return dict(status="waiting", unit=unit["id"])

    # A retry may find a partially constructed round. Reuse its original number.
    last = max(c["metadata"]["round"] for c in checks if c["metadata"].get("correction") != task)
    if delivery["status"] == "closed":
        check_delivery(publication, info)
    reopen(unit)
    reopen(delivery)
    create_round(unit, last + 1, [task], correction=request)
    return dict(status="scheduled", unit=unit["id"])


if __name__ == "__main__":
    print(json.dumps(schedule(json.load(sys.stdin)["task"]["id"])))
