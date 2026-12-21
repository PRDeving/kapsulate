#!/usr/bin/env python3
"""Check developer evidence without authorizing closure of any finding."""
import json
import sys

from initiative import bd
from reviews import context


def finish(task, result):
    if result["status"] != "implemented":
        return result
    meta = bd("show", task)[0]["metadata"]
    prepared = context(meta)
    required = {row["case_id"] for row in prepared["acceptance_matrix"]}
    required.update(t["id"] for t in prepared["finding_tickets"] if t["status"] != "closed")
    supplied = [row["id"] for row in result["evidence"]]
    if set(supplied) != required or len(supplied) != len(required):
        return dict(result, status="blocked", summary="Expected evidence exactly once for " + ", ".join(sorted(required)))
    return result


if __name__ == "__main__":
    data = json.load(sys.stdin)
    print(json.dumps(finish(data["task"]["id"], data["input"])))
