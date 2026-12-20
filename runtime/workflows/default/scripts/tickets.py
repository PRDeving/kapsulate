"""Build the simple workflow's Beads graph. A ticket never changes action."""
import json
from graphlib import TopologicalSorter

import briefs
from initiative import bd, check, command, records


def ordered_units(plan, title):
    if plan["action"] == "implement":
        items = [dict(key="main", title=plan.get("title") or title, description=plan["summary"],
                      repo=plan["repo"], depends_on=[],
                      acceptance_criteria=plan["acceptance_criteria"])]
    else:
        check(plan["action"] == "split", "Plan awaiting resolution")
        items = plan["subtasks"]
    units = {item["key"]: item for item in items}
    check(units and len(units) == len(items), "Duplicate keys or empty plan")
    graph = {key: list(item["depends_on"]) for key, item in units.items()}
    order = list(TopologicalSorter(graph).static_order())
    check(set(order) == set(units), "Unknown dependency")
    previous = {}
    for key in order:
        repo = units[key]["repo"]
        if repo in previous and previous[repo] not in graph[key]:
            graph[key].append(previous[repo])
        previous[repo] = key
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


def create_round(unit, number, blockers, previous=None, *, correction=None, first_round=None):
    info = unit["metadata"]
    if not info.get("description"):
        # Already planned units may predate native ticket descriptions.
        plan = records(info["plan"])["plan"]["result"]
        info = dict(info, description=unit.get("description") or (
            plan["summary"] if plan["action"] == "implement" else unit["title"]))
    tickets = Children(unit["id"])
    meta = dict(initiative=info["initiative"], repo=info["repo"], unit=unit["id"],
                plan=info["plan"], round=number)
    title = f'{unit["title"]} (ronda {number})'
    if correction:
        meta.update(correction=correction["id"], first_round=first_round or number)
        request = correction["description"]
        scope = (f"Correction requested in {correction['id']}\n{request}\n\n"
                 f"Unit context\n{info['description']}\n{acceptance(info['acceptance_criteria'])}")
        criteria = ["Verify the requested change with a test or reproducible evidence.",
                    "Preserve the original criteria unless the correction explicitly changes them."]
        info = dict(info, description=scope, acceptance_criteria=criteria)
        title = "Correction · " + title
    dev = tickets.add(f"develop-{number}", "action:develop", "Development · " + title,
                      dict(meta, previous_review=previous) if previous else meta, blockers,
                      brief=briefs.development(info, previous))
    review = tickets.add(f"review-{number}", "action:review", "Review · " + title,
                         dict(meta, development=dev), [dev], brief=briefs.review(info, dev))
    tickets.add(f"verify-{number}", "action:verify", "Verification · " + title,
                dict(meta, development=dev, review=review), [review], brief=briefs.verification(info, dev, review))
