#!/usr/bin/env python3
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from runtime import beads


def main():
    mode = Path(sys.argv[0]).stem
    parser = argparse.ArgumentParser()
    parser.add_argument("--task", default=os.environ.get("KAPSULATE_TASK_ID"))
    parser.add_argument("--agent")
    parser.add_argument("--hook")
    parser.add_argument("--questions", action="store_true")
    parser.add_argument("--root", action="store_true")
    parser.add_argument("--latest", action="store_true")
    parser.add_argument("--field")
    if mode == "execution":
        parser.add_argument("run_id")
    args = parser.parse_args()
    task = args.task
    if not task:
        parser.error("Missing --task ID")
    if args.questions:
        if args.root:
            return list(beads.root_questions(beads.show(task)))
        return list(beads.decisions(beads.decision_scope(beads.show(task))))
    if mode == "task":
        return beads.show(task)
    if mode == "children":
        return beads.bd("children", task)
    if mode == "parent":
        issue = beads.show(task)
        parent = issue.get("parent") or next((dep["id"] for dep in issue.get("dependencies", [])
                                             if dep.get("dependency_type") == "parent-child"), None)
        return beads.show(parent) if parent else None
    if mode == "dependencies":
        return [beads.show(dep["id"]) for dep in beads.show(task).get("dependencies", [])
                if dep["dependency_type"] != "parent-child"]
    rows = [r for r in beads.history(task)
            if (not args.agent or r.get("agent") == args.agent)
            and (not args.hook or r.get("hook") == args.hook)]
    if mode == "execution":
        return next((r for r in reversed(rows) if r["run_id"] == args.run_id), None)
    if mode == "history":
        return [{k: v for k, v in r.items() if k != "result"} for r in rows]
    values = [r["result"] for r in rows if r.get("status") == "completed"]
    if args.field:
        values = [item.get(args.field) for item in values]
    return (values[-1] if values else None) if args.latest else values


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False))
