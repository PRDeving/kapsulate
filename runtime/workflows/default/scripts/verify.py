#!/usr/bin/env python3
import json
import subprocess
import sys

from initiative import approved, bd
from integration import integrate
from tickets import create_round

MAX_ROUNDS = 5


def verify(task):
    project, commit, valid = approved(task)
    meta = bd("show", task)[0]["metadata"]
    try:
        integrated = integrate(project, meta, commit, valid)
    except (ValueError, subprocess.CalledProcessError) as error:
        return dict(status="blocked", repo=project.name, source_commit=commit,
                    reason=str(error) if isinstance(error, ValueError) else "Git integration failed")
    if valid:
        return dict(status="approved", repo=project.name, source_commit=commit, integrated_commit=integrated)
    else:
        if meta["round"] - meta.get("first_round", 1) + 1 >= MAX_ROUNDS:
            status = "blocked"
        else:
            unit = bd("show", meta["unit"])[0]
            correction = bd("show", meta["correction"])[0] if meta.get("correction") else None
            create_round(unit, meta["round"] + 1, [task], meta["review"],
                         correction=correction, first_round=meta.get("first_round"))
            status = "corrections"
    return dict(status=status, repo=project.name, source_commit=commit)


if __name__ == "__main__":
    print(json.dumps(verify(json.load(sys.stdin)["task"]["id"])))
