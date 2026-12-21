"""Bind human choices to the blocked target. Never interpret free text as permission."""
import hashlib
import json

from initiative import bd, check, command, records
import write_scope


def check_wait(rows, source, target):
    active = {r["id"]: r for r in rows if r["status"] != "closed"}
    check(source in active and target in active and active[target].get("issue_type") == "task",
          "Wait requires active tasks")
    root = active[source]["metadata"]["initiative"]
    check((active[target].get("metadata") or {}).get("initiative") == root, "Foreign wait target")
    graph = {}
    for key, row in active.items():
        edges = graph.setdefault(key, set())
        edges.update((row.get("metadata") or {}).get("prerequisites", []))
        if row.get("parent"):
            graph.setdefault(row["parent"], set()).add(key)
        for link in row.get("dependencies") or []:
            kind = link.get("type", link.get("dependency_type"))
            dest = link.get("depends_on_id", link.get("id"))
            if kind == "blocks":
                edges.add(dest)
            if kind == "parent-child":
                graph.setdefault(dest, set()).add(key)
    pending, seen = [target], set()
    while pending:
        key = pending.pop()
        if key in seen or key not in active:
            continue
        check(key != source, "This wait would create a dependency cycle")
        seen.add(key)
        pending.extend(graph.get(key, ()))


def arbitration(blocked):
    info = blocked["metadata"]
    source = bd("show", info["verification"])[0]
    proof = records(source["id"])["verify"]["result"]
    meta = source["metadata"]
    check(blocked["parent"] == source["parent"] == info["unit"] == meta["unit"]
          and meta["initiative"] == info["initiative"] and meta["review"] == info["review"]
          and source["status"] == "closed" and proof.get("arbitration") == blocked["id"]
          and proof["source_commit"] == info["commit"] and proof["batch"] == info["batch"],
          "Stale arbitration request")
    return source, proof


def prepare(blocked, question):
    meta = blocked["metadata"]
    target = blocked["id"]
    if "write_files" in question:
        if "action:arbitrate" in blocked.get("labels", []):
            meta = arbitration(blocked)[0]["metadata"]
        else:
            check(set(blocked.get("labels", [])).intersection({"action:verify", "action:review", "action:develop"}),
                  "Unsupported file decision")
        choice = write_scope.request(target, meta, question["write_files"])
        choice.pop("write_files")
        write_scope.check_overlap(bd("children", meta["initiative"]), meta["unit"], question["write_files"])
        return choice
    if "wait_for_task" in question:
        dest = question["wait_for_task"]
        check("action:arbitrate" in blocked.get("labels", []), "Only arbitration supports a delayed reassessment")
        check_wait(bd("list", "--all", "--limit", "0"), target, dest)
        question = dict(kind="wait_for_task", target=dest, text=f"Wait for {dest} before reassessment?",
                        options=["Wait for this task", "Keep the original order"])
    decision = dict(kind=question["kind"], target=question["target"], task=target,
                    initiative=meta.get("initiative"), repo=meta.get("repo"), unit=meta.get("unit"),
                    revision=blocked["revision"], options=question["options"])
    key = hashlib.sha256(json.dumps(decision, sort_keys=True).encode()).hexdigest()
    return dict(decision=decision, decision_key="choice:" + key, text=question["text"], options=question["options"])


def apply(task, blocked, question, check_delivery):
    decision = question["decision"]
    if decision["kind"] not in ("extend_write_scope", "wait_for_task"):
        return None
    waiting = decision["kind"] == "wait_for_task"
    original = dict(wait_for_task=decision["target"]) if waiting else dict(write_files=decision["resources"])
    check(prepare(blocked, original) == question, "Decision target changed")
    rows = [bd("show", key)[0] for key in write_scope.linked(task)]
    matches = [r for r in rows if (r.get("metadata") or {}).get("decision_key") == question["decision_key"]]
    check(len(matches) == 1, "Missing or ambiguous approval")
    row = matches[0]
    fields = row["metadata"]
    check(row["issue_type"] == "question" and row["status"] == "closed"
          and fields.get("decision") == decision and fields.get("question_options") == question["options"]
          and fields.get("question_text", row["title"]) == question["text"]
          and row.get("close_reason") == question["options"][0], "The requested change was not approved")
    meta = blocked["metadata"]
    check(not meta.get("repair_report") and not blocked.get("assignee")
          and not {"manual", "execution-failed"}.intersection(blocked.get("labels", [])), "Recovery requires manual review")
    if "action:arbitrate" in blocked.get("labels", []):
        source, proof = arbitration(blocked)
        check(not check_delivery(source, proof, False), "Delivery changed before arbitration")
        meta = source["metadata"]
    elif "action:develop" not in blocked.get("labels", []):
        review = "action:review" in blocked.get("labels", [])
        proof = records(blocked["id"])["review" if review else "verify"]["result"]
        missing = check_delivery(blocked, proof, review)
        check(set(missing) <= set(decision["resources"]), "Unapproved files in delivery")
    if waiting:
        check_wait(bd("list", "--all", "--limit", "0"), blocked["id"], decision["target"])
        command("bd", "dep", "add", blocked["id"], decision["target"])
        blocked = bd("show", blocked["id"])[0]
    else:
        write_scope.grant(meta, decision["resources"], row["id"])
    return schedule(task, blocked)


def schedule(task, blocked):
    target = blocked["id"]
    command("bd", "update", target, "--if-revision", str(blocked["revision"]), "--if-status", "blocked",
            "--if-assignee", "", "--status", "open", "--set-metadata", "repair_report=" + task["id"])
    return dict(action="scheduled", correction=target, fixes=[], question=None,
                summary="Rescheduled the original delivery check on " + target)
