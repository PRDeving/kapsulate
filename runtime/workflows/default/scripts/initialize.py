#!/usr/bin/env python3
import json
import sys

import briefs
from tickets import Children

task = json.load(sys.stdin)["task"]
tickets = Children(task["id"])
meta = dict(initiative=task["id"])
meta["research"] = tickets.add("research", "action:research", "Research · " + task["title"], dict(meta),
                               brief=(task.get("description") or task["title"],
                                      ["Inventory observable behaviors, dependencies, tests and risks."]))
plan = tickets.add("plan", "action:plan", "Analysis · " + task["title"], meta, [meta["research"]], brief=briefs.analysis(task))
expand = tickets.add("expand", "action:expand", "Create units · " + task["title"],
                     dict(meta, plan=plan), [plan], brief=briefs.expansion(plan))
print(json.dumps(dict(plan=plan, expand=expand)))
