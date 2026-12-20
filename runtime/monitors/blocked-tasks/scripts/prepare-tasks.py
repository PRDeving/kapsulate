#!/usr/bin/env python3
import json
import sys

blocked = json.load(sys.stdin)["input"]["blocked"]
findings = []
for task in blocked:
    key = task["id"]
    findings.append(dict(key=key, title=f"Unblock {key} · {task['title']}",
                         description=f"Investigate why task {key} is still blocked. "
                                     "Review its history and determine what it needs to resume.",
                         acceptance_criteria=[
                             f"Document why {key} is blocked and what evidence is available.",
                             "Propose a verifiable fix, request a decision or justify dismissal."],
                         priority=task.get("priority", 2), metadata={"blocked_task": key}))
print(json.dumps({"findings": findings}, ensure_ascii=False))
