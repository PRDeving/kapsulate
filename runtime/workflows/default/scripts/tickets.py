"""Build the simple workflow's Beads graph. A ticket never changes action."""
import json
from graphlib import TopologicalSorter
from pathlib import PurePosixPath

import briefs
import reviews
from initiative import bd, check, command, records


def overlaps(left, right):
    return not left or not right or any(
        a.is_relative_to(b) or b.is_relative_to(a) for a in left for b in right)


def ordered_units(plan, title):
    if plan["action"] == "implement":
        items = [dict(key="main", title=plan.get("title") or title, description=plan["summary"],
                      repo=plan["repo"], depends_on=[],
                      acceptance_criteria=plan["acceptance_criteria"])]
        if "acceptance_matrix" in plan:
            items[0]["acceptance_matrix"] = plan["acceptance_matrix"]
    else:
        check(plan["action"] == "split", "Plan awaiting resolution")
        items = plan["subtasks"]
    units = {item["key"]: item for item in items}
    check(units and len(units) == len(items), "Duplicate keys or empty plan")
    providers = {}
    for key, item in units.items():
        if "acceptance_matrix" in item:
            reviews.cases(item)
        for contract in item.get("provides_contracts", []):
            check(contract not in providers, "Ambiguous contract provider: " + contract)
            providers[contract] = key
    graph = {}
    for key, item in units.items():
        deps = list(item["depends_on"])
        for contract in item.get("requires_contracts", []):
            check(contract in providers, "Missing contract provider: " + contract)
            owner = providers[contract]
            check(key != owner, "A unit cannot require its own contract")
            if owner not in deps:
                deps.append(owner)
        graph[key] = deps
    order = list(TopologicalSorter(graph).static_order())
    check(set(order) == set(units), "Unknown dependency")
    previous, ancestors = {}, {}
    for key in order:
        unit = units[key]
        paths = []
        for raw in unit.get("write_paths", []):
            path = PurePosixPath(raw)
            check(not path.is_absolute() and ".." not in path.parts and str(path) == raw
                  and not any(c in raw for c in "*?[]"), "Expected literal repository paths")
            paths.append(path)
        # Keep only necessary edges, including at a join after parallel work.
        seen = set(graph[key])
        for dep in graph[key]:
            seen.update(ancestors[dep])
        earlier = previous.setdefault(unit["repo"], [])
        for dep, other in reversed(earlier):
            if dep not in seen and overlaps(paths, other):
                graph[key].append(dep)
                seen.update(ancestors[dep])
                seen.add(dep)
        earlier.append((key, paths))
        # A dependency already reachable through another one needs no direct
        # scheduling edge. Keep the original declarations for contract lookup.
        inherited = set().union(*(ancestors[dep] for dep in graph[key]))
        graph[key] = [dep for dep in graph[key] if dep not in inherited]
        ancestors[key] = seen
    return [(units[key], graph[key]) for key in order]


def acceptance(criteria):
    check(criteria and all(line.strip() for line in criteria), "Missing acceptance criteria")
    return "\n".join("- " + line.strip() for line in criteria)


def fill_root(root, plan):
    """Keep the original user brief and any explicit criteria intact."""
    args = []
    if not (root.get("description") or "").strip():
        args.extend(["--description", plan["summary"]])
    if not (root.get("acceptance_criteria") or "").strip():
        criteria = plan["acceptance_criteria"] or [
            f"{item['title']} — {line}" for item in plan["subtasks"] for line in item["acceptance_criteria"]]
        args.extend(["--acceptance", acceptance(criteria)])
    if args:
        command("bd", "update", root["id"], "--if-revision", str(root["revision"]), *args)


class Children:
    """Reuse children on retry, including when a worker stopped halfway through."""
    def __init__(self, parent):
        self.parent = parent
        self.existing = {}
        for child in bd("children", parent) or []:
            key = (child.get("metadata") or {}).get("ticket_key")
            if key:
                check(key not in self.existing, "Duplicate ticket: " + key)
                self.existing[key] = child

    def add(self, key, label, title, meta, deps=(), *, brief, status="open"):
        data = dict(meta, ticket_key=key)
        if key in self.existing:
            child = self.existing[key]
            check(child["metadata"] == data and label in child["labels"],
                  "Existing ticket belongs to another plan or round")
            return child["id"]
        description, criteria = brief
        check(description.strip(), "Missing ticket description")
        # This standalone workflow writes directly to Beads, including the round prefix.
        if len(title.encode()) > 500:
            if title not in description:
                description = title + "\n\n" + description
            prefix = title.encode()[:500 - len("…".encode())]
            title = prefix.decode(errors="ignore").rstrip() + "…"
        args = ["create", "--parent", self.parent, "--no-inherit-labels", "--type", "task",
                "--status", status, "--labels", label, "--title", title, "--metadata", json.dumps(data),
                "--description", description, "--acceptance", acceptance(criteria)]
        if deps:
            args.extend(["--deps", ",".join(deps)])
        child = bd(*args)
        self.existing[key] = child
        return child["id"]


def create_round(unit, number, blockers, previous=None, *, correction=None, first_round=None,
                 batch=(), additional_cases=(), reuse_delivery=None, instructions=""):
    info = unit["metadata"]
    if not info.get("description"):
        # Already planned units may predate native ticket descriptions.
        plan = records(info["plan"])["plan"]["result"]
        info = dict(info, description=unit.get("description") or (
            plan["summary"] if plan["action"] == "implement" else unit["title"]))
    tickets = Children(unit["id"])
    meta = dict(initiative=info["initiative"], repo=info["repo"], unit=unit["id"],
                plan=info["plan"], round=number)
    if batch:
        meta["batch"] = list(batch)
    if additional_cases:
        meta["additional_cases"] = [dict(row, case_id=row.get("case_id", f"A{i}"))
                                    for i, row in enumerate(additional_cases, 1)]
    if info.get("contract_sources"):
        meta["contract_sources"] = info["contract_sources"]
    if info.get("write_paths"):
        meta["write_paths"] = info["write_paths"]
    title = f'{unit["title"]} (ronda {number})'
    if correction:
        meta.update(correction=correction["id"], first_round=first_round or number)
        meta["correction_cases"] = reviews.correction_cases(correction, meta["first_round"])
        request = correction["description"] + "\n" + correction.get("acceptance_criteria", "")
        scope = (f"Correction requested in {correction['id']}\n{request}\n\n"
                 f"Unit context\n{info['description']}\n{acceptance(info['acceptance_criteria'])}")
        criteria = ["Verify the requested change with a test or reproducible evidence.",
                    "Preserve the original criteria unless the correction explicitly changes them."]
        info = dict(info, description=scope, acceptance_criteria=criteria)
        title = "Correction · " + title
    if instructions or batch:
        info = dict(info, description=info["description"] + "\n\n" + instructions +
                    ("\nCorrection batch · " + ", ".join(batch) if batch else ""))
    dev = reuse_delivery or tickets.add(
        f"develop-{number}", "action:develop", "Development · " + title,
        dict(meta, previous_review=previous) if previous else meta, blockers,
        brief=briefs.development(info, previous))
    review = tickets.add(f"review-{number}", "action:review", "Review · " + title,
                         dict(meta, development=dev), [dev, *blockers] if reuse_delivery else [dev], brief=briefs.review(info, dev))
    tickets.add(f"verify-{number}", "action:verify", "Verification · " + title,
                dict(meta, development=dev, review=review), [review], brief=briefs.verification(info, dev, review))
