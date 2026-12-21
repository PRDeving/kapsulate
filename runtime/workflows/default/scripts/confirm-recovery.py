#!/usr/bin/env python3
"""A report only closes after its original task has actually closed."""
import json
import sys

from initiative import bd

task = bd("show", json.load(sys.stdin)["task"]["id"])[0]
target = task["metadata"]["blocked_task"]
closed = any(d["id"] == target and d["dependency_type"] == "blocks" and d["status"] == "closed"
             for d in task.get("dependencies", []))
print(json.dumps(dict(action="dismiss" if closed else "blocked", question=None, fixes=[],
                      summary=("Confirmed completion of " if closed else "Awaiting ") + target)))
