#!/usr/bin/env python3
import json
import sys

from initiative import Project, bd, records

task = json.load(sys.stdin)["task"]["id"]
meta = bd("show", task)[0]["metadata"]
info = Project(meta["initiative"], meta["repo"]).prepare()
if "development" in meta:
    info["delivery_task"] = meta["development"]
    info["delivery_run"] = records(meta["development"])["develop"]["run_id"]
print(json.dumps(info))
