#!/usr/bin/env python3
"""A closed review or a manually closed child is not evidence of acceptance."""
import json
import sys

from initiative import bd, records


def complete(task):
    unit = "role:unit" in bd("show", task)[0]["labels"]
    hook, expected = ("verify", "approved") if unit else ("cleanup", "cleaned")
    children = bd("children", task) or []
    checks = [c for c in children if "action:" + hook in c.get("labels", [])]
    if checks and all(c["status"] == "closed" for c in children):
        last = max(checks, key=lambda c: c["metadata"].get("round", 0))
        result = records(last["id"]).get(hook, {}).get("result", {})
        if result.get("status") == expected:
            return dict(status="accepted", evidence=last["id"],
                        summary=result.get("summary") or f"Accepted based on {last['id']}.")
    return dict(status="blocked", evidence=None)


if __name__ == "__main__":
    print(json.dumps(complete(json.load(sys.stdin)["task"]["id"])))
