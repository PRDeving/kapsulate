#!/usr/bin/env python3
import json
import sys

from integration import prepare
from reviews import context, repair_context, replay
from initiative import Project, bd, check, records
import write_scope

data = json.load(sys.stdin)
task = data["task"]["id"]
ticket = bd("show", task)[0]
write_scope.apply_answer(ticket)
meta = write_scope.effective(ticket["metadata"])
if data.get("resume"):
    from interruption import workspace_state
    check(workspace_state(task, meta) == data["resume"], "Workspace changed after recovery check")
sources = []
for name, provider in meta.get("contract_sources", {}).items():
    unit = bd("show", provider)[0]
    check(unit["parent"] == meta["initiative"] and unit["status"] == "closed"
          and name in unit["metadata"]["provides_contracts"], "Contract is not available")
    evidence = records(provider)["complete-unit"]["result"]
    proof = records(evidence["evidence"])["verify"]["result"]
    source = Project(meta["initiative"], unit["metadata"]["repo"])
    tip = proof.get("integrated_commit", proof["source_commit"])
    check(evidence["status"] == "accepted" and proof["status"] == "approved",
          "Contract lacks approval")
    source.git("merge-base", "--is-ancestor", tip, source.verify())
    sources.append(dict(name=name, unit=provider, cwd=str(source.tree), commit=tip))
info = prepare(Project(meta["initiative"], meta["repo"]), meta, task)
info.update(context(meta))
if data.get("resume"):
    info["recovery"] = data["resume"]
if sources:
    info["contracts"] = sources
if "development" in meta:
    info["delivery_task"] = meta["development"]
    info["delivery_run"] = records(meta["development"])["develop"]["run_id"]
    previous = repair_context(task)
    if previous:
        info["review_repair"] = previous
        if meta.get("repair_report"):
            saved = replay(previous, info)
            if saved:
                info["rejection"] = saved
print(json.dumps(info))
