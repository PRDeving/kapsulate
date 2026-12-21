#!/usr/bin/env python3
"""Route findings for an active verification back into its owning unit."""
import json
import sys
import subprocess

from initiative import Project, bd, check, command, records
from integration import changes, locked, setting, workspace
import write_scope
import decisions
from tickets import Children


def track(report, target):
    links = bd("show", report)[0].get("dependencies", [])
    if not any(d["id"] == target and d["dependency_type"] == "blocks" for d in links):
        command("bd", "dep", "add", report, target)


def recommend(task, blocked, result):
    target = blocked["id"]
    if "execution-failed" in blocked.get("labels", []):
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


def check_delivery(blocked, proof, reviewing):
    meta = write_scope.effective(blocked["metadata"])
    check(blocked["parent"] == meta["unit"] and not blocked.get("assignee")
          and not {"manual", "execution-failed"}.intersection(blocked.get("labels", [])),
          "Task requires manual recovery")
    unit = bd("show", meta["unit"])[0]
    check(unit["status"] == "open" and unit["parent"] == meta["initiative"], "Inactive unit")
    dev = records(meta["development"])["develop"]
    delivery = dev["result"]
    sha = delivery["source_commit"]
    review = proof if reviewing else records(meta["review"])["review"]["result"]
    check(delivery["status"] == "implemented" and delivery["repo"] == meta["repo"] == review["repo"]
          and review["reviewed_run"] == dev["run_id"] and review["reviewed_commit"] == sha,
          "Stale delivery or review")
    if not reviewing:
        check(proof["source_commit"] == sha and review["verdict"] in ("approved", "changes_requested"),
              "Unexpected verification evidence")
    project = Project(meta["initiative"], meta["repo"])
    with locked(project):
        work = workspace(project, meta)
        start = setting(work, "Start" + meta["development"].encode().hex())
        check(work.branch == delivery["source_branch"] and work.verify() == sha and work.clean()
              and start and work.git("rev-list", "--parents", "-1", sha) == sha + " " + start,
              "Delivery changed since review")
        if work != project:
            from integration import outside_scope
            return outside_scope(meta, changes(work, start, sha))
    return []


def repair(task, blocked, proof, reviewing):
    """Requeue only the original review or verification, never manufacture approval."""
    meta = blocked["metadata"]
    target = blocked["id"]
    if meta.get("repair_report"):
        return dict(action="blocked", summary="This delivery already had a repair attempt.", fixes=[], question=None)
    missing = check_delivery(blocked, proof, reviewing)
    if missing:
        question = write_scope.request(target, meta, missing)
        question.pop("write_files")
        answer = write_scope.answer(task, question)
        if not answer:
            return dict(action="needs_input", fixes=[], question=question,
                        summary="The delivered change includes files outside the original plan. "
                                "Allowing these files lets the same work go through review and verification. "
                                "Keeping the original scope requires a different implementation.")
        if answer.get("close_reason") != write_scope.OPTIONS[0]:
            return dict(action="blocked", summary="The extra files were not approved.", fixes=[], question=None)
        write_scope.grant(meta, missing, answer["id"])
        check(not check_delivery(blocked, proof, reviewing), "File scope still incomplete")
    return decisions.schedule(task, blocked)


def resolve(task, result):
    info = task.get("metadata") or {}
    target = info.get("blocked_task")
    question = result.get("question")
    structured = isinstance(question, dict) and any(k in question for k in ("kind", "write_files", "wait_for_task"))
    if not target and structured:
        return dict(action="blocked", summary="This decision needs a current block.", fixes=[], question=None)
    if not target:
        return result if result["action"] in ("dismiss", "fix", "needs_input", "blocked") else dict(result, action="blocked")
    if not info.get("checksum"):
        return dict(action="blocked", summary="Legacy report requires confirmation.", fixes=[], question=None)
    origin = info["kapsulate_origin"]
    check(origin["scope"]["monitor"] == "blocked-tasks" and
          origin["key"] == target + ":" + info["checksum"], "Unknown block report")
    blocked = bd("show", target)[0]
    meta = blocked.get("metadata") or {}
    if blocked["status"] != "blocked" or blocked["updated_at"] != info["blocked_at"]:
        return dict(action="dismiss", summary="The block changed during investigation.", fixes=[], question=None)
    try:
        if write_scope.linked(task):
            previous = records(task["id"]).get("investigate", {}).get("result", {}).get("question")
            if isinstance(previous, dict) and previous.get("decision"):
                applied = decisions.apply(task, blocked, previous, check_delivery)
                if applied:
                    return applied
        if structured:
            return dict(result, action="needs_input", fixes=[], question=decisions.prepare(blocked, question))
    except ValueError as error:
        return dict(action="blocked", summary=result["summary"] + " " + str(error), fixes=[], question=None)
    if result["action"] in ("dismiss", "needs_input", "blocked"):
        return result
    if result["action"] in ("retry", "resume"):
        return recommend(task, blocked, result)
    if result["action"] == "apply_decision":
        return dict(action="blocked", summary="No matching executable decision.", fixes=[], question=None)
    if not meta.get("initiative") and "role:initiative" not in blocked.get("labels", []):
        return result if result["action"] == "fix" else dict(result, action="blocked")
    # Failed tools, merge conflicts and exhausted recoveries need an explicit
    # intervention. Never publish these findings as unrelated new requests.
    history = records(target)
    verification = history.get("verify", {}).get("result", {})
    review = history.get("review", {}).get("result", {})
    reviewing = ("action:review" in blocked.get("labels", []) and review.get("verdict") == "blocked"
                 and review.get("summary", "").startswith(("Invalid review:", "Review repair exhausted:")))
    if (result["action"] == "repair_review" and not reviewing) or (
            result["action"] == "reverify" and "action:verify" not in blocked.get("labels", [])):
        return dict(action="blocked", summary="The requested check does not match the delivery.", fixes=[], question=None)
    if reviewing or ("action:verify" in blocked.get("labels", []) and verification.get("status") == "blocked"
                     and verification.get("reason") == "Unit edited paths outside its plan"):
        try:
            return repair(task, blocked, review if reviewing else verification, reviewing)
        except ValueError as error:
            return dict(action="blocked", summary=str(error), fixes=[], question=None)
    if (result["action"] != "fix" or "action:verify" not in blocked.get("labels", []) or meta.get("correction")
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
