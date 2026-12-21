#!/usr/bin/env python3
"""Give the auditor an exact snapshot without requiring database access from the agent."""
import json
import sys

from initiative import bd, check, records
from planning import history
from tickets import ordered_units

task = bd("show", json.load(sys.stdin)["task"]["id"])[0]
meta = task["metadata"]
root = bd("show", meta["initiative"])[0]
plan = records(meta["plan"])["plan"]
check(task["parent"] == root["id"] and plan["run_id"] == meta["plan_run"], "Stale plan review")
answers = []
for key in [meta["plan"], task["id"], *meta.get("sources", [])]:
    for link in bd("show", key)[0].get("dependencies", []):
        if link.get("dependency_type") == "blocks" and link.get("issue_type") == "question":
            question = bd("show", link["id"])[0]
            if question.get("close_reason"):
                answers.append(dict(question=question["title"], answer=question["close_reason"]))
result = plan["result"]
edges = {unit["key"]: deps for unit, deps in ordered_units(result, result["title"])}
print(json.dumps(dict(request=root.get("description") or root["title"], criteria=root.get("acceptance_criteria"),
                      plan=result, research=records(meta["research"])["research"]["result"],
                      answers=answers, dependencies=edges, previous=history(meta.get("reviews", [])),
                      attempt=meta.get("attempt", 1), fanout=meta["fanout"])))
