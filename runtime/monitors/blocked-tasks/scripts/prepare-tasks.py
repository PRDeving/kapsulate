#!/usr/bin/env python3
import hashlib
import json
import sys

blocked = json.load(sys.stdin)["input"]["blocked"]
findings = []
for task in blocked:
    key = task["id"]
    # Include the block episode, not volatile fields such as dependent counts.
    state = {k: task.get(k) for k in ("title", "description", "acceptance_criteria", "notes",
                                      "priority", "metadata", "updated_at", "comment_count")}
    state["labels"] = sorted(task.get("labels") or [])
    state["dependencies"] = sorted((d.get("depends_on_id", d.get("id")), d.get("type"))
                                   for d in task.get("dependencies") or [])
    digest = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()
    findings.append(dict(key=f"{key}:{digest}", title=f"Unblock {key} · {task['title']}",
                         description=f"Investigate why task {key} is still blocked. "
                                     "Review its history and determine what it needs to resume.",
                         acceptance_criteria=[
                             f"Document why {key} is blocked and what evidence is available.",
                             "Propose a verifiable fix, request a decision or justify dismissal."],
                         priority=task.get("priority", 2), metadata={"blocked_task": key, "blocked_at": task.get("updated_at"), "checksum": digest}))
print(json.dumps({"findings": findings}, ensure_ascii=False))
