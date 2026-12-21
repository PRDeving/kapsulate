#!/usr/bin/env python3
"""Check the combined worktrees and route failures to their owning units."""
import hashlib
import json
import sys

import briefs
from initiative import Project, bd, check, command, records
from tickets import Children

MAX_CORRECTIONS = 3


def context(task):
    ticket = bd("show", task)[0]
    meta = ticket["metadata"]
    root = meta["initiative"]
    graph = records(meta["expansion"])["expand"]["result"]
    check(ticket["parent"] == root and graph.get("validation", task) == task
          and meta["ticket_key"] == "validate", "Unexpected validation ticket")
    units = {c["id"]: c for c in bd("children", root) if "role:unit" in c.get("labels", [])}
    check(set(units) == set(graph["units"]), "Unit list changed")
    repos, projects, scope = {}, {}, []
    for key in graph["units"]:
        unit = units[key]
        check(unit["status"] == "closed", "Unit is still open")
        info = unit["metadata"]
        accepted = records(key)["complete-unit"]["result"]
        check(accepted["status"] == "accepted", "Unit lacks acceptance")
        proof = records(accepted["evidence"])["verify"]["result"]
        name = info["repo"]
        check(proof["status"] == "approved" and proof["repo"] == name, "Unit lacks approval")
        if name not in repos:
            project = projects[name] = Project(root, name)
            head = project.verify()
            check(project.clean(), "Dirty integrated worktree")
            repos[name] = dict(repo=name, cwd=str(project.tree), commit=head)
        tip = proof.get("integrated_commit", proof["source_commit"])
        projects[name].git("merge-base", "--is-ancestor", tip, repos[name]["commit"])
        scope.append(dict(id=key, prerequisites=info.get("prerequisites", []), title=unit["title"], repo=name, write_paths=info.get("write_paths", []),
                          approved_files=sorted(info.get("file_grants", {})),
                          provides=info.get("provides_contracts", []), requires=info.get("requires_contracts", [])))
    trees = list(repos.values())
    return dict(initiative=root, cwd=trees[0]["cwd"], writable_dirs=[r["cwd"] for r in trees[1:]],
                repositories=trees, units=scope, description=ticket["description"],
                acceptance_criteria=ticket["acceptance_criteria"])


def passed(report, heads):
    checks = report.get("checks", [])
    return (report.get("verdict") == "passed" and bool(heads) and not report.get("fixes")
            and {c["repo"] for c in checks if c["kind"] == "suite"} == set(heads)
            and any(c["kind"] == "integration" for c in checks)
            and {c["repo"] for c in checks} == set(heads)
            and all(c["commit"] == heads[c["repo"]] and c["exit_code"] == 0
                    and c["command"].strip() and c["evidence"].strip() for c in checks))


def finish(task, report):
    snapshot = context(task)
    heads = {r["repo"]: r["commit"] for r in snapshot["repositories"]}
    result = dict(status="blocked", report=report, corrections=[], summary=report["summary"])
    if passed(report, heads):
        return dict(result, status="passed")
    if report["verdict"] == "passed":
        return dict(result, summary="Integrated checks missing, failed or on stale revisions")
    if report["verdict"] != "changes_requested":
        return result
    units = {u["id"]: u for u in snapshot["units"]}
    fixes = {}
    for item in report["fixes"]:
        group = fixes.setdefault(item["unit"], [])
        if item not in group:
            group.append(item)
    if (not fixes or not fixes.keys() <= set(units)
            or not report["checks"] or any(heads.get(c["repo"]) != c["commit"] for c in report["checks"])):
        return dict(result, summary="Missing evidence, stale revisions or unknown correction target")
    prior = records(task).get("validate-integration", {}).get("result", {})
    attempt = prior.get("attempt", 0) + 1
    if attempt > MAX_CORRECTIONS:
        return dict(result, summary="Integrated validation exhausted its correction budget", attempt=attempt)
    key = hashlib.sha256(json.dumps(heads, sort_keys=True).encode()).hexdigest()
    evidence = "\n".join(f"{c['repo']} @ {c['commit']} · {c['command']} ({c['exit_code']})\n{c['evidence']}"
                         for c in report["checks"])
    # Follow the plan order. On retry, existing tickets and blocker edges survive.
    requests, barriers = {}, {}
    for unit in units:
        # Project the graph onto just the units being corrected. A skipped
        # intermediate unit must not release a downstream correction early.
        barriers[unit] = set()
        for parent in units[unit].get("prerequisites", []):
            barriers[unit].update({parent} if parent in fixes else barriers[parent])
        if unit not in fixes:
            continue
        group = fixes[unit]
        deps = []
        for parent in sorted(barriers[unit]):
            # Wait for both the reopening request and the corrected unit.
            deps.extend([requests[parent], parent])
        details = "\n\n".join(f["title"] + "\n" + f["description"] for f in group)
        criteria = [line for f in group for line in f["acceptance_criteria"]]
        request = requests[unit] = Children(unit).add(
            "integration-" + key, "action:correct", "Integrated validation · " + group[0]["title"],
            dict(initiative=snapshot["initiative"], unit=unit, validation=task,
                 defects=group, detected_commit=heads[units[unit]["repo"]]), deps,
            brief=(details + "\n\n" + evidence, criteria))
        current = bd("show", task)[0]
        if not any(d["id"] == request and d["dependency_type"] == "blocks"
                   for d in current.get("dependencies", [])):
            command("bd", "dep", "add", task, request)
        result["corrections"].append(request)
    return dict(result, status="corrections", attempt=attempt)


def validated(publication, heads):
    """Require a completed validation on the exact branch tips, even on recovery."""
    ticket = bd("show", publication)[0]
    meta = ticket["metadata"]
    root = meta["initiative"]
    graph = records(meta["expansion"])["expand"]["result"]
    validation = graph.get("validation")
    if not validation:
        # Older expansions acquire the same prerequisite only when ready to publish.
        validation = Children(root).add("validate", "action:validate",
                                        "Integrated validation · " + ticket["title"],
                                        dict(initiative=root, expansion=meta["expansion"]), graph["units"],
                                        brief=briefs.validation(root, graph["units"]))
        if not any(d["id"] == validation and d["dependency_type"] == "blocks"
                   for d in ticket.get("dependencies", [])):
            command("bd", "dep", "add", publication, validation)
            return "validation_pending"
    gate = bd("show", validation)[0]
    check(gate["parent"] == root and gate["metadata"]["expansion"] == meta["expansion"]
          and "action:validate" in gate["labels"], "Unrelated validation")
    proof = records(validation).get("validate-integration", {}).get("result", {})
    if gate["status"] != "closed" or proof.get("status") != "passed" or not passed(proof["report"], heads):
        return "delivery_outdated"
    return "passed"


if __name__ == "__main__":
    data = json.load(sys.stdin)
    snapshot = context(data["task"]["id"])
    if data.get("resume"):
        check(snapshot["repositories"] == data["resume"]["repositories"], "Validation target changed")
    print(json.dumps(snapshot))
