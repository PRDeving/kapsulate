#!/usr/bin/env python3
"""Resolve repeated rejections without granting an arbitration a merge vote."""
import json
import sys

from findings import transition
from initiative import bd, check, records
from tickets import Children, create_round


def schedule(meta, blocker, batch, *, cases=(), instructions="", reuse=None):
    unit = bd("show", meta["unit"])[0]
    correction = bd("show", meta["correction"])[0] if meta.get("correction") else None
    create_round(unit, meta["round"] + 1, [blocker], meta["review"], correction=correction,
                 first_round=meta.get("first_round"), batch=batch, reuse_delivery=reuse,
                 additional_cases=[*meta.get("additional_cases", []), *cases], instructions=instructions)


def request(task, meta, batch, commit):
    return Children(meta["unit"]).add(
        f"arbitrate-{meta['round']}", "action:arbitrate", "Arbitrate · " + meta["unit"],
        dict(initiative=meta["initiative"], unit=meta["unit"], verification=task, review=meta["review"],
             batch=batch, commit=commit), [task],
        brief=("Reconcile repeated review findings against the original requirements and evidence.\n"
               + "\n".join(batch), ["Decide every finding and explain the next safe step."]))


def decide(batch, report):
    decisions = report["decisions"]
    check(len(batch) == len(decisions) and set(batch) == {d["ticket"] for d in decisions},
          "Arbitrate each pending ticket exactly once")
    check(bool(report["cases"]) == (report["action"] == "replan"),
          "A local replan must add checkable scenarios")
    return [d["ticket"] for d in decisions if d["decision"] == "retain"]


def finish(task, report):
    if report["action"] == "escalate":
        return dict(status="blocked", summary=report["summary"])
    ticket = bd("show", task)[0]
    info = ticket["metadata"]
    source = bd("show", info["verification"])[0]
    meta = source["metadata"]
    proof = records(source["id"])["verify"]["result"]
    check(ticket["parent"] == source["parent"] == info["unit"] == meta["unit"]
          and meta["review"] == info["review"] and source["status"] == "closed"
          and proof.get("arbitration") == task and proof["source_commit"] == info["commit"]
          and proof["batch"] == info["batch"], "Stale arbitration request")
    retained = decide(info["batch"], report)
    for decision in report["decisions"]:
        if decision["decision"] == "dismiss":
            transition(info["unit"], decision["ticket"], True,
                       f"Dismissed by {task} @ {info['commit']}. " + decision["reason"])
    # No artificial empty commit when the reviewer must reassess the same delivery.
    reuse = meta["development"] if not retained and not report["cases"] else None
    schedule(meta, task, retained, cases=report["cases"], instructions=report["summary"], reuse=reuse)
    return dict(status="scheduled", summary=report["summary"])


if __name__ == "__main__":
    data = json.load(sys.stdin)
    print(json.dumps(finish(data["task"]["id"], data["input"])))
