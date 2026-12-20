#!/usr/bin/env python3
import json
import sys

import briefs
from tickets import Children

task = json.load(sys.stdin)["task"]
tickets = Children(task["id"])
meta = dict(initiative=task["id"])
plan = tickets.add("plan", "action:plan", "Analysis · " + task["title"], meta, brief=briefs.analysis(task))
expand = tickets.add("expand", "action:expand", "Create units · " + task["title"],
                     dict(meta, plan=plan), [plan], brief=briefs.expansion(plan))
print(json.dumps(dict(plan=plan, expand=expand)))
