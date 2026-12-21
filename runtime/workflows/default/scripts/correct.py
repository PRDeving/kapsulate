#!/usr/bin/env python3
"""Schedule corrections on the original unit, including after publication."""
import json
import sys

from initiative import Project, bd, check, command, records
from pulls import api, identity
from findings import inventory, record
from tickets import Children, create_round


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
    superseded = None
    for verification in pending:
        if verification["status"] == "blocked" and verification in checks:
            old = bd("show", verification["id"])[0]
            proof = records(old["id"])["verify"]["result"]
            check(old["parent"] == unit["id"] and not old.get("assignee")
                  and old["metadata"]["round"] == max(c["metadata"]["round"] for c in checks
                                                      if c["metadata"].get("correction") != task)
                  and proof["status"] == "blocked" and not proof.get("reason")
                  and records(old["metadata"]["review"])["review"]["result"]["verdict"] == "changes_requested"
                  and (not meta.get("recovery") or
                       (meta["recovery"] == old["id"] and meta["verification_revision"] == old["revision"])),
                  "Stale or unrelated verification block")
            superseded = old
            continue
        if verification["status"] != "closed" and verification["metadata"].get("correction") != task:
            command("bd", "dep", "add", task, verification["id"])
            return dict(status="waiting", unit=unit["id"])

    # A retry may find a partially constructed round. Reuse its original number.
    last = max(c["metadata"]["round"] for c in checks if c["metadata"].get("correction") != task)
    if meta.get("recovery") and not superseded:
        check(any(c["metadata"].get("correction") == task for c in checks)
              and any(c["id"] == meta["recovery"] and c["status"] == "closed" for c in checks),
              "Recovery no longer matches an active block")
    if delivery["status"] == "closed":
        check_delivery(publication, info)
    reopen(unit)
    # Any later correction invalidates the previously validated set of commits.
    for sibling in siblings:
        if "action:validate" in sibling.get("labels", []) and sibling["status"] == "closed":
            reopen(bd("show", sibling["id"])[0])
    reopen(delivery)
    # Create all replacement stages first. A crash must never leave the unit
    # looking complete, and the old rejection must remain in the history.
    batch = [t["id"] for t in inventory(children) if t["status"] != "closed"]
    if meta.get("defects"):
        tickets = Children(unit["id"])
        offset = 1
        for index, defect in enumerate(meta["defects"], 1):
            item = dict(case_id=f"R{last + 1}.{offset}", detail=defect["description"], severity="major",
                        resolution="\n".join(defect["acceptance_criteria"]), category="integration",
                        justification="Integrated checks in " + task)
            ref = record(tickets, task, meta["detected_commit"], last + 1, index, item)
            if ref not in batch:
                batch.append(ref)
            offset += sum(len(line.splitlines()) for line in defect["acceptance_criteria"])
    create_round(unit, last + 1, [task], correction=request, batch=sorted(batch))
    if superseded:
        command("bd", "update", superseded["id"], "--if-status", "blocked", "--if-assignee", "",
                "--if-revision", str(superseded["revision"]), "--status", "closed")
    return dict(status="scheduled", unit=unit["id"], summary=f"Scheduled corrections for {unit['id']}.")


if __name__ == "__main__":
    print(json.dumps(schedule(json.load(sys.stdin)["task"]["id"])))
