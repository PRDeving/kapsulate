#!/usr/bin/env python3
"""Only remove verified worktrees after GitHub confirms the reviewed PR was merged."""
import json
import os
import subprocess
import sys
from pathlib import Path

from initiative import Project, bd, records
from pulls import api, identity


def pull_status(initiative, prs):
    if not prs:
        return "blocked", "Publication has no PRs"
    pending = False
    for info in prs:
        pr = api(f"{info['upstream']}/pulls/{info['number']}")
        branch = "initiative/" + initiative
        if branch != info["source_branch"]:
            try:
                project = Project(initiative, info["repo"], root=Path(os.environ.get("KAPSULATE_CWD", "/project")))
                branch = project.branch if project.shared else branch
            except (ValueError, KeyError, OSError, subprocess.SubprocessError):
                return "blocked", "Could not verify the delivery branch"
        if (not identity(pr, info) or branch != info["source_branch"]
                or pr["html_url"] != info["url"]):
            return "blocked", "PR identity changed"
        if not pr.get("merged_at"):
            if pr["state"] != "open":
                return "blocked", "PR closed without merging"
            pending = True
    if pending:
        return "pending", "Waiting for all PRs to merge"
    return "merged", "All PRs merged"


def clean(task):
    meta = bd("show", task)[0]["metadata"]
    prs = records(meta["publication"])["publish"]["result"]["pulls"]
    status, summary = pull_status(meta["initiative"], prs)
    if status != "merged":
        return status, summary
    projects = [(Project(meta["initiative"], info["repo"]), info["source_commit"]) for info in prs]
    if any(c["id"] != task and c["status"] != "closed" for c in bd("children", meta["initiative"]) or []):
        return "blocked", "Active subtasks remain"
    for project, sha in projects:
        if project.shared:
            continue  # The original initiative owns the shared worktree.
        if project.tree.exists() and (project.verify() != sha or not project.clean()):
            return "blocked", "Local changes or later commits found"
    for project, sha in projects:
        if project.shared:
            continue
        if project.tree.exists() and project.verify() == sha and project.clean():
            project.git("worktree", "remove", project.tree)
        if project.tree.exists():
            return "blocked", "Could not remove the worktree"
    return "cleaned", "PRs merged and worktrees removed"


if __name__ == "__main__":
    task = json.load(sys.stdin)["task"]["id"]
    status, summary = clean(task)
    print(json.dumps(dict(status=status, summary=summary)))
