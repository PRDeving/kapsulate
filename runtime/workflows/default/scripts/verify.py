#!/usr/bin/env python3
import json
import sys

from initiative import approved, bd
from tickets import create_round

MAX_ROUNDS = 5


def verify(task):
    project, commit, valid = approved(task)
    if valid and project.verify() == commit and project.clean():
        status = "approved"
    else:
        meta = bd("show", task)[0]["metadata"]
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
