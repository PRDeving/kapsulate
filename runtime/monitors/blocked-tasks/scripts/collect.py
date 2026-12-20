#!/usr/bin/env python3
"""Only explicit blocks. Routine dependency waits are part of normal planning."""
import json
import subprocess

rows = json.loads(subprocess.check_output(
    ["bd", "list", "--status", "blocked", "--type", "task", "--limit", "0", "--json"]))
excluded = {"manual", "unblock"}
blocked = [row for row in rows or [] if excluded.isdisjoint(row.get("labels") or [])
           and not any(label.startswith("auth:") for label in row.get("labels") or [])]
print(json.dumps({"blocked": blocked}))
