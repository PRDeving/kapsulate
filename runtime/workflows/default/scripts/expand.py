#!/usr/bin/env python3
import json
import sys

import briefs
import reviews
from initiative import bd, records
from planning import select
from tickets import Children, create_round, fill_root, ordered_units


def expand(task):
    meta = bd("show", task)[0]["metadata"]
    root = meta["initiative"]
    initiative = bd("show", root)[0]
    plan_id = meta["plan"]
    if meta.get("research"):
        plan, pending = select(task, meta, initiative)
        if pending:
            return pending
        plan_id = plan["ticket"]
    else:
        plan = records(plan_id)["plan"]
    title = plan["result"].get("title") or initiative["title"]
    order = ordered_units(plan["result"], title)
    fill_root(initiative, plan["result"])
    tickets = Children(root)
    ids, contracts = {}, {}
    shared = dict(initiative=root, plan=plan_id, plan_run=plan["run_id"])
    for item, deps in order:
        key = item["key"]
        data = dict(item, **shared, prerequisites=[ids[dep] for dep in deps])
        data["acceptance_matrix"] = reviews.cases(data)
        if item.get("requires_contracts"):
            data["contract_sources"] = {name: contracts[name] for name in item["requires_contracts"]}
        data.setdefault("description", item["title"])
        unit = tickets.add("unit-" + key, "role:unit", item["title"], data,
                           brief=(briefs.unit_scope(data), data["acceptance_criteria"]))
        ids[key] = unit
        for name in item.get("provides_contracts", []):
            contracts[name] = unit
        # The expand ticket prevents dispatch until the entire graph exists.
        create_round(dict(id=unit, title=item["title"], metadata=data), 1,
                     [task, *data["prerequisites"]])
    units = list(ids.values())
    validation = tickets.add("validate", "action:validate", "Integrated validation · " + title,
                             dict(initiative=root, expansion=task), [task, *units],
                             brief=briefs.validation(root, units))
    publication = tickets.add("publish", "action:publish", "Publish · " + title,
                              dict(shared, expansion=task), [task, *units, validation], brief=briefs.publication(root, units))
    cleanup = tickets.add("cleanup", "action:cleanup", "Clean up · " + title,
                          dict(shared, publication=publication), [publication], status="deferred",
                          brief=briefs.cleanup(root, publication))
    return dict(status="expanded", units=units, validation=validation, publication=publication, cleanup=cleanup,
                summary=f"Scheduled work for {', '.join(units)} followed by validation, publication and cleanup.")


if __name__ == "__main__":
    print(json.dumps(expand(json.load(sys.stdin)["task"]["id"])))
