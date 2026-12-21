"""Bind one independently observed behavior to each acceptance case."""
from collections import Counter

from copy import deepcopy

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


BLOCKERS = {"critical", "structural"}
MAX_PLANS = 3


def amend(previous, proposal, targets):
    """Merge a partial revision by stable unit key. Never replace unrelated work."""
    if proposal["action"] in ("needs_input", "blocked"):
        return proposal
    if not targets:
        check(proposal["action"] != "amend", "Missing amendment scope")
        return proposal
    check(previous and previous["action"] == "split" and proposal["action"] == "amend",
          "Expected a scoped plan amendment")
    units = {u["key"]: u for u in previous["subtasks"]}
    changes = {u["key"]: u for u in proposal["subtasks"]}
    check(len(changes) == len(proposal["subtasks"]) and set(targets) <= changes.keys(),
          "Amend each requested unit exactly once")
    check(changes.keys() & units.keys() == set(targets), "Unexpected change outside the amendment")
    units.update(changes)
    return dict(previous, subtasks=list(units.values()))


def history(refs):
    return [records(ref["task"])[ref["hook"]]["result"] for ref in refs]


def reconcile(previous, decision):
    """Carry earlier observations forward unless explicitly resolved with evidence."""
    active = dict(previous)
    seen = set()
    for entry in decision.get("resolved", []):
        key = entry["id"]
        check(key in active and entry["evidence"].strip(), "Unknown or unproven resolution " + key)
        del active[key]
        seen.add(key)
    for item in decision.get("findings", []):
        key = item["id"]
        check(key not in seen, "Duplicate plan finding " + key)
        if key in active:
            check(active[key]["unit"] == item["unit"], "Finding changed owner " + key)
        active[key] = item
        seen.add(key)
    return active


def classify(prior, decision):
    if decision["verdict"] == "needs_input":
        return decision
    active = {}
    for previous in prior:
        active = reconcile(active, previous)
    active = reconcile(active, decision)
    if any(f["severity"] in BLOCKERS for f in active.values()):
        verdict = "revise"
    elif active:
        verdict = "approved_with_findings"
    else:
        check(decision["verdict"] == "approved" or decision["resolved"],
              "A rejection must identify specific findings")
        verdict = "approved"
    return dict(decision, verdict=verdict)


def enrich(result, observations):
    """Project accepted findings into the owning unit before any tickets are created."""
    plan = deepcopy(result)
    units = {u["key"]: u for u in plan["subtasks"]} if plan["action"] == "split" else {"main": plan}
    for item in observations:
        severity = item["severity"]
        check(severity not in BLOCKERS, "Unresolved plan blocker " + item["id"])
        if severity in ("optimization", "optional"):
            continue
        key = item["unit"]
        check(key in units, "Unknown finding owner " + key)
        unit = units[key]
        field = "summary" if unit is plan else "description"
        unit[field] += f"\n[{item['id']}] {item['detail']}"
        if severity == "functional":
            rows = unit["acceptance_matrix"]
            scenario = item["detail"]
            if any(row["scenario"].casefold().strip() == scenario.casefold().strip() and
                   row["expected"] == item["expected"] and row["check"] == item["check"] for row in rows):
                continue
            unit["acceptance_criteria"].append(f"[{item['id']}] {item['expected']}")
            rows.append(dict(criterion=len(unit["acceptance_criteria"]), inventory_id=item["inventory_id"],
                             scenario=f"[{item['id']}] {scenario}", expected=item["expected"], check=item["check"]))
    return plan


def select(task, meta, root):
    """Replay immutable planning tickets. Only a viable plan can enter expansion."""
    research = records(meta["research"])["research"]["result"]
    tickets = Children(meta["initiative"])
    plan_id = meta["plan"]
    reviews, sources, active = [], [], {}

    def wait(key, label, title, data, brief):
        child = tickets.add(key, label, title, data, brief=brief)
        if not any(d["id"] == child and d["dependency_type"] == "blocks"
                   for d in bd("show", task)[0].get("dependencies", [])):
            command("bd", "dep", "add", task, child)
        return None, dict(status="waiting", summary="Waiting for " + child)

    for attempt in range(1, MAX_PLANS + 1):
        plan = records(plan_id)["plan"]
        result = plan["result"]
        targets = []
        try:
            fanout = inspect_plan(result, research)
        except (ValueError, KeyError) as error:
            feedback = "Invalid plan. " + str(error)
        else:
            if (attempt == 1 and research["risk"] == "low" and result["action"] == "implement"
                    and not result["exclusions"] and len(result["acceptance_matrix"]) <= 3):
                return dict(plan, ticket=plan_id), None
            for hook in ("assess", "judge-plan"):
                key = hook + "-" + plan["run_id"]
                gate = tickets.existing.get(key)
                if not gate or gate["status"] != "closed":
                    name = "Review" if hook == "assess" else "Arbitrate"
                    return wait(key, "action:" + hook, f"{name} plan · {attempt} · " + root["title"],
                                dict(initiative=meta["initiative"], research=meta["research"], plan=plan_id,
                                     plan_run=plan["run_id"], fanout=fanout, attempt=attempt,
                                     reviews=list(reviews), sources=list(sources)),
                                ("Check the inventory, prior decisions and effective dependencies.",
                                 ["Separate structural blockers from work the owning units can complete."]))
                decision = records(gate["id"])[hook]["result"]
                reviews.append(dict(task=gate["id"], hook=hook))
                active = reconcile(active, decision)
                blockers = [f for f in active.values() if f["severity"] in BLOCKERS]
                # Older assessments only recorded free text. Never bypass an old rejection.
                legacy = decision["verdict"] == "revise" and "findings" not in decision
                if not blockers and not legacy:
                    enriched = enrich(result, active.values())
                    inspect_plan(enriched, research)
                    return dict(plan, ticket=plan_id, result=enriched), None
                feedback = decision["summary"] + "".join(
                    f"\n[{f['id']}] {f['unit']} · {f['detail']} · {f['expected']}" for f in blockers)
                if attempt == 1 or hook == "judge-plan":
                    if result["action"] == "split" and not legacy:
                        targets = sorted({f["unit"] for f in blockers})
                        check(set(targets) <= {u["key"] for u in result["subtasks"]}, "Unknown amendment target")
                    break
        if attempt == MAX_PLANS:
            return None, dict(status="blocked", summary="Unresolved structural or invalid plan. " + feedback)
        key = "revision-" + plan["run_id"]
        revision = tickets.existing.get(key)
        if not revision or revision["status"] != "closed":
            description, criteria = briefs.analysis(root)
            if targets:
                description += "\n\nReturn action amend for these units only: " + ", ".join(targets)
            return wait(key, "action:plan", f"Revise plan · {attempt} · " + root["title"],
                        dict(initiative=meta["initiative"], research=meta["research"], previous_plan=plan_id,
                             targets=targets, reviews=reviews),
                        (description + "\n\nRequired revisions\n" + feedback, criteria))
        sources.append(plan_id)
        plan_id = revision["id"]
