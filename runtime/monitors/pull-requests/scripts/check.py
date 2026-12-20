#!/usr/bin/env python3
"""Read only. Share GitHub identity checks with the simple workflow."""
import json
import subprocess
import sys
from pathlib import Path


def scan():
    tasks = json.loads(subprocess.check_output([
        "bd", "list", "--type", "task", "--label", "action:cleanup",
        "--status", "deferred", "--limit", "0", "--json"]))
    result = dict(findings=[], errors=[])
    if not tasks:
        return result

    # Monitors and the workflow are siblings in the Kapsulate data directory.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "workflow/scripts"))
    from cleanup import pull_status
    from initiative import bd, records

    for task in tasks:
        meta = task.get("metadata") or {}
        if meta.get("ticket_key") != "cleanup" or task.get("assignee"):
            continue
        try:
            publication = meta["publication"]
            if bd("show", publication)[0]["status"] != "closed":
                continue
            pulls = records(publication)["publish"]["result"]["pulls"]
            status, summary = pull_status(meta["initiative"], pulls)
            if status == "pending":
                continue
            info = dict(initiative=meta["initiative"], cleanup=task["id"], publication=publication,
                        result=status)
            result["findings"].append(dict(key=task["id"], title="Check PR · " + meta["initiative"],
                                            description=f"{summary}. Check the notification from {publication}.",
                                            acceptance_criteria=[
                                                f"Verify that cleanup {task['id']} corresponds to the publication.",
                                                "Reactivate only deferred, unassigned cleanup tasks."],
                                            metadata=info))
        except (KeyError, ValueError, IndexError, TypeError, subprocess.SubprocessError) as exc:
            # One inaccessible repo must not hold up the others or authorize removal.
            result["errors"].append(f"{task['id']}: {type(exc).__name__}")
    return result


if __name__ == "__main__":
    print(json.dumps(scan()))
