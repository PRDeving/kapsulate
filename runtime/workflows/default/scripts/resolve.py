#!/usr/bin/env python3
"""Route findings for an active verification back into its owning unit."""
import json
import sys

from initiative import bd, check, records
from tickets import Children


def resolve(task, result):
    info = task.get("metadata") or {}
    target = info.get("blocked_task")
    if result["action"] != "fix" or not target:
        return result
    if not info.get("checksum"):
        return dict(action="blocked", summary="Legacy report requires confirmation.", fixes=[], question=None)
    origin = info["kapsulate_origin"]
    check(origin["scope"]["monitor"] == "blocked-tasks" and
          origin["key"] == target + ":" + info["checksum"], "Unknown block report")
    blocked = bd("show", target)[0]
    meta = blocked.get("metadata") or {}
    if blocked["status"] != "blocked" or blocked["updated_at"] != info["blocked_at"]:
        return dict(action="dismiss", summary="The block changed during investigation.", fixes=[], question=None)
    if not meta.get("initiative") and "role:initiative" not in blocked.get("labels", []):
        return result
    # Failed tools, merge conflicts and exhausted recoveries need an explicit
    # intervention. Never publish these findings as unrelated new requests.
    verification = records(target).get("verify", {}).get("result", {})
    if ("action:verify" not in blocked["labels"] or meta.get("correction")
            or verification.get("status") != "blocked" or verification.get("reason")
            or records(meta["review"])["review"]["result"]["verdict"] != "changes_requested"):
        return dict(action="blocked", summary=result["summary"], fixes=[], question=None)
    check(blocked["parent"] == meta["unit"], "Unexpected verification owner")
    details = [result["summary"]]
    criteria = []
    for fix in result["fixes"]:
        details.extend([fix["title"], fix["description"]])
        criteria.extend(fix["acceptance_criteria"])
    request = Children(meta["unit"]).add(
        "recover-" + target, "action:correct", "Recover · " + blocked["title"],
        dict(unit=meta["unit"], initiative=meta["initiative"], recovery=target,
             verification_revision=blocked["revision"], investigation=task["id"]),
        [task["id"]], brief=("\n\n".join(details), criteria))
    return dict(action="scheduled", summary=result["summary"], correction=request, fixes=[], question=None)


if __name__ == "__main__":
    data = json.load(sys.stdin)
    print(json.dumps(resolve(bd("show", data["task"]["id"])[0], data["input"])))
