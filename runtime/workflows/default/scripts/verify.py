#!/usr/bin/env python3
import json
import subprocess
import sys

import arbitrate
import findings
import write_scope
from initiative import approved, bd, check, records
from integration import integrate
from tickets import Children

MAX_ROUNDS = 5


def verify(task):
    project, commit, valid = approved(task)
    meta = bd("show", task)[0]["metadata"]
    report = records(meta["review"])["review"]["result"]
    try:
        meta = write_scope.effective(meta)
        check(report["verdict"] == ("approved" if valid else "changes_requested")
              and report["reviewed_commit"] == commit, "Review is stale or incomplete")
        batch = findings.apply(Children(meta["unit"]), meta, report) if "resolved" in report else []
        active = findings.inventory(bd("children", meta["unit"]) or [])
        check({t["id"] for t in active if t["status"] != "closed"} == set(batch),
              "Unaccounted finding tickets")
        integrated = integrate(project, meta, commit, valid)
    except (ValueError, subprocess.CalledProcessError) as error:
        return dict(status="blocked", repo=project.name, source_commit=commit,
                    reason=str(error) if isinstance(error, ValueError) else "Git integration failed")
    if valid:
        return dict(status="approved", repo=project.name, source_commit=commit, integrated_commit=integrated,
                    summary=f"Approved and integrated the changes in commit {integrated}.")
    if meta["round"] - meta.get("first_round", 1) + 1 >= MAX_ROUNDS:
        return dict(status="blocked", repo=project.name, source_commit=commit)
    if batch and meta["round"] > meta.get("first_round", 1):
        arbitration = arbitrate.request(task, meta, batch, commit)
        return dict(status="corrections", repo=project.name, source_commit=commit,
                    batch=batch, arbitration=arbitration, summary="Pending independent arbitration " + arbitration)
    arbitrate.schedule(meta, task, batch)
    return dict(status="corrections", repo=project.name, source_commit=commit, batch=batch,
                summary=f"Requested corrections for {commit} and scheduled another review round.")


if __name__ == "__main__":
    print(json.dumps(verify(json.load(sys.stdin)["task"]["id"])))
