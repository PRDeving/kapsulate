"""Bind one independently observed behavior to each acceptance case."""
from collections import Counter

import briefs
from initiative import bd, check, command, records
from tickets import Children, ordered_units


def inspect_plan(plan, research):
    inventory = {row["id"] for row in research["inventory"]}
    check(inventory and len(inventory) == len(research["inventory"]), "Duplicate inventory IDs")
    order = ordered_units(plan, plan["title"])
    covered = set()
    fanout = Counter()
    for unit, deps in order:
        rows = unit["acceptance_matrix"]
        for row in rows:
            check(row["inventory_id"] in inventory, "Unknown inventory ID " + row["inventory_id"])
            covered.add(row["inventory_id"])
        check(len({row["scenario"].strip().casefold() for row in rows}) == len(rows),
              "Duplicate scenario in " + unit["key"])
        reasons = unit.get("dependency_reasons", [])
        check({r["key"] for r in reasons} == set(unit["depends_on"]) and len(reasons) == len(unit["depends_on"]),
              "Justify each explicit dependency exactly once in " + unit["key"])
        fanout.update(deps)
    exclusions = [r["inventory_id"] for r in plan["exclusions"]]
    check(len(set(exclusions)) == len(exclusions) and set(exclusions) == inventory - covered,
          "Cover or explicitly exclude each remaining item: " + ", ".join(sorted(inventory - covered)))
    return {key: count for key, count in fanout.items() if count >= 4}


def select(task, meta, root):
    """Expand only the accepted revision. Each retry reuses immutable child keys."""
    research = records(meta["research"])["research"]["result"]
    tickets = Children(meta["initiative"])
    plan_id = meta["plan"]

    def wait(key, label, title, data, brief):
        child = tickets.add(key, label, title, data, brief=brief)
        if not any(d["id"] == child and d["dependency_type"] == "blocks"
                   for d in bd("show", task)[0].get("dependencies", [])):
            command("bd", "dep", "add", task, child)
        return None, dict(status="waiting", summary="Waiting for " + child)

    for attempt in range(1, 4):
        plan = records(plan_id)["plan"]
        result = plan["result"]
        try:
            fanout = inspect_plan(result, research)
        except (ValueError, KeyError) as error:
            feedback = "Invalid plan. " + str(error)
        else:
            if (research["risk"] == "low" and result["action"] == "implement"
                    and not result["exclusions"] and len(result["acceptance_matrix"]) <= 3):
                return plan_id, None
            key = "assess-" + plan["run_id"]
            gate = tickets.existing.get(key)
            if not gate or gate["status"] != "closed":
                return wait(key, "action:assess", f"Review plan · {attempt} · " + root["title"],
                            dict(initiative=meta["initiative"], research=meta["research"], plan=plan_id,
                                 plan_run=plan["run_id"], fanout=fanout),
                            ("Audit inventory coverage, contracts and blocking dependencies.",
                             ["Every scenario is testable and dependencies are necessary."]))
            decision = records(gate["id"])["assess"]["result"]
            if decision["verdict"] == "approved":
                return plan_id, None
            feedback = decision["summary"]
        if attempt == 3:
            return None, dict(status="blocked", summary="Plan revision limit reached. " + feedback)
        key = "revision-" + plan["run_id"]
        revision = tickets.existing.get(key)
        if not revision or revision["status"] != "closed":
            description, criteria = briefs.analysis(root)
            return wait(key, "action:plan", f"Revise plan · {attempt} · " + root["title"],
                        dict(initiative=meta["initiative"], research=meta["research"], previous_plan=plan_id),
                        (description + "\n\nRequired revisions\n" + feedback, criteria))
        plan_id = revision["id"]
