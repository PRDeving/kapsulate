#!/usr/bin/env python3
"""Publish once. Reconcile partially published initiatives before retrying."""
import json
import sys
from collections import defaultdict

from initiative import approved, bd, check, records
from pulls import publish
from validation import validated


def candidates(task):
    meta = bd("show", task)[0]["metadata"]
    graph = records(meta["expansion"])["expand"]["result"]
    check(graph["publication"] == task, "Publication ticket does not belong to the plan")
    units = {c["id"]: c for c in bd("children", meta["initiative"]) if "role:unit" in c.get("labels", [])}
    check(set(units) == set(graph["units"]), "Units changed")
    for key in graph["units"]:
        check(units[key]["status"] == "closed", "Initiative still has pending work")
        result = records(key)["complete-unit"]["result"]
        check(result["status"] == "accepted", "Missing unit verification")
        yield result["evidence"]


def run(task, recovery):
    projects = {}
    commits = defaultdict(set)
    integrated = defaultdict(set)
    for verification in candidates(task["id"]):
        project, sha, valid = approved(verification)
        check(valid, "Approval expired")
        projects[project.name] = project
        commits[project.name].add(sha)
        proof = records(verification).get("verify", {}).get("result", {})
        integrated[project.name].add(proof.get("integrated_commit", sha))
    # Verify the entire initiative before publishing any branch.
    heads = {}
    for name, project in projects.items():
        tip = project.verify()
        if tip not in integrated[name] or not project.clean():
            return dict(status="delivery_outdated", pulls=[], summary="Review branch for " + name)
        for sha in commits[name] | integrated[name]:
            project.git("merge-base", "--is-ancestor", sha, tip)
        heads[name] = tip
    prior = records(task["id"]).get("publish", {}).get("result", {})
    status = validated(task["id"], heads)
    if status != "passed":
        return dict(status=status, pulls=prior.get("pulls", []), summary="Integrated validation required")
    previous = {pr["repo"]: pr for pr in prior.get("pulls", [])}
    if previous or prior.get("status") == "published":
        check(previous.keys() == projects.keys(), "Published PR list changed")
    pulls = []
    for name, project in projects.items():
        pr = publish(project, task["title"].removeprefix("Publish · "), heads[name], recovery,
                     previous=previous.get(name))
        if pr is None:
            return None
        pulls.append(pr)
    return dict(status="published", pulls=pulls, summary="Initiative PRs verified")


if __name__ == "__main__":
    recovery = "--recover" in sys.argv
    result = run(json.load(sys.stdin)["task"], recovery)
    if recovery:
        result = dict(status="already_completed" if result else "safe_to_retry", result=result)
    print(json.dumps(result))
