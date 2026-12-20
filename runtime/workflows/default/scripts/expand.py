#!/usr/bin/env python3
import json
import sys

import briefs
from initiative import bd, records
from tickets import Children, create_round, fill_root, ordered_units


def expand(task):
    meta = bd("show", task)[0]["metadata"]
    root = meta["initiative"]
    initiative = bd("show", root)[0]
    plan = records(meta["plan"])["plan"]
    title = plan["result"].get("title") or initiative["title"]
    order = ordered_units(plan["result"], title)
    fill_root(initiative, plan["result"])
    tickets = Children(root)
    ids = {}
    shared = dict(initiative=root, plan=meta["plan"], plan_run=plan["run_id"])
    for item, deps in order:
        key = item["key"]
        data = dict(item, **shared)
        data.setdefault("description", item["title"])
        unit = tickets.add("unit-" + key, "role:unit", item["title"], data,
                           brief=(briefs.unit_scope(data), data["acceptance_criteria"]))
        ids[key] = unit
        # The expand ticket prevents dispatch until the entire graph exists.
        create_round(dict(id=unit, title=item["title"], metadata=data), 1,
                     [task, *(ids[dep] for dep in deps)])
    units = list(ids.values())
    publication = tickets.add("publish", "action:publish", "Publish · " + title,
                              dict(shared, expansion=task), [task, *units], brief=briefs.publication(root, units))
    cleanup = tickets.add("cleanup", "action:cleanup", "Clean up · " + title,
                          dict(shared, publication=publication), [publication], status="deferred",
                          brief=briefs.cleanup(root, publication))
    return dict(units=units, publication=publication, cleanup=cleanup)


if __name__ == "__main__":
    print(json.dumps(expand(json.load(sys.stdin)["task"]["id"])))
