#!/usr/bin/env python3
"""Route findings for an active verification back into its owning unit."""
import json
import sys
import subprocess

from initiative import bd, check, command, records
from tickets import Children


def track(report, target):
    links = bd("show", report)[0].get("dependencies", [])
    if not any(d["id"] == target and d["dependency_type"] == "blocks" for d in links):
        command("bd", "dep", "add", report, target)


def recommend(task, blocked, result):
    target = blocked["id"]
    if "execution-failed" in blocked["labels"]:
        attempts = json.loads(command("kapsulate-runtime", "runs", "--json"))
        latest = next((r for r in attempts if r.get("task") == target and r.get("owner")), None)
        if latest:
            try:
                command("kapsulate-runtime", "recover", latest["run_id"],
                        "--revision", str(blocked["revision"]), "--json")
            except subprocess.CalledProcessError:
                pass
            else:
                track(task["id"], target)
                return dict(result, action="recovering")
    return dict(result, action="needs_input",
                summary=f"Work stopped on “{blocked.get('title') or target}”. "
                        "We could not confirm that starting again would be safe. "
                        "Repeating a step could duplicate work already done.",
                question=f"How should we proceed with task {target}?")


def resolve(task, result):
    info = task.get("metadata") or {}
    target = info.get("blocked_task")
    if result["action"] not in ("retry", "resume", "fix"):
        return result
    if not target:
        return result if result["action"] == "fix" else dict(result, action="blocked")
    if not info.get("checksum"):
        return dict(action="blocked", summary="Legacy report requires confirmation.", fixes=[], question=None)
    origin = info["kapsulate_origin"]
    check(origin["scope"]["monitor"] == "blocked-tasks" and
          origin["key"] == target + ":" + info["checksum"], "Unknown block report")
    blocked = bd("show", target)[0]
    meta = blocked.get("metadata") or {}
    if blocked["status"] != "blocked" or blocked["updated_at"] != info["blocked_at"]:
        return dict(action="dismiss", summary="The block changed during investigation.", fixes=[], question=None)
    if result["action"] in ("retry", "resume"):
        return recommend(task, blocked, result)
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
