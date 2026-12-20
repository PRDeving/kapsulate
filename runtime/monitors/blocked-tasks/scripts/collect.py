#!/usr/bin/env python3
"""Only explicit blocks. Routine dependency waits are part of normal planning."""
import json
import subprocess


def tasks(*filters):
    return json.loads(subprocess.check_output(
        ["bd", "list", "--type", "task", "--limit", "0", "--json", *filters])) or []


excluded = {"manual", "unblock"}
blocked = [row for row in tasks("--status", "blocked") if excluded.isdisjoint(row.get("labels") or [])
           and not any(label.startswith("auth:") for label in row.get("labels") or [])]
# Older reports keyed only by ID still cover the same unmodified block.
if blocked:
    legacy = {}
    for report in tasks("--all", "--label", "source:blocked-tasks"):
        meta = report.get("metadata") or {}
        key = meta.get("blocked_task")
        if key and not meta.get("checksum"):
            legacy[key] = max(legacy.get(key, ""), report["created_at"])
    blocked = [row for row in blocked if row["id"] not in legacy or row["updated_at"] > legacy[row["id"]]]
print(json.dumps({"blocked": blocked}))
