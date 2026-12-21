#!/usr/bin/env python3
"""Check phase-specific effects before the dispatcher resumes the same claim."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import PurePosixPath

from initiative import Project, bd, check, records
from integration import changes, locked, setting, workspace
import write_scope


def files(work, roots, approved_files=()):
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=work.tree)

    check(not git("ls-files", "-u"), "Unmerged worktree")
    names = set(git("diff", "--no-renames", "--name-only", "-z", "HEAD").split(b"\0"))
    names.update(git("ls-files", "-o", "--exclude-standard", "-z").split(b"\0"))
    names.update(git("diff", "--cached", "--no-renames", "--name-only", "-z").split(b"\0"))
    digest = hashlib.sha256(git("diff", "--cached", "--binary", "--no-ext-diff"))
    paths = sorted(os.fsdecode(path) for path in names if path)
    for name in paths:
        path = work.tree / name
        check((name in approved_files or any(PurePosixPath(name).is_relative_to(root) for root in roots))
              and path.resolve() == path and (not path.exists() or path.is_file()),
              "Work outside the prepared scope")
        digest.update(os.fsencode(name) + b"\0")
        if path.exists():
            digest.update(str(path.stat().st_mode).encode())
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    return paths, digest.hexdigest()


def workspace_state(task, meta):
    project = Project(meta["initiative"], meta["repo"])
    with locked(project):
        work = workspace(project, meta)
        head = work.verify()
        approved_files = meta.get("approved_files", [])
        paths, fingerprint = files(work, meta.get("write_paths", []), approved_files)
        if "development" in meta:
            proof = records(meta["development"])["develop"]
            check(not paths and proof["result"]["source_commit"] == head
                  and proof["result"]["source_branch"] == work.branch, "Review delivery changed")
            return dict(mode="review", head=head, delivery=proof["run_id"])
        start = setting(work, "Start" + task.encode().hex())
        check(start and start == setting(work, "Tip"), "Unexpected delivery history")
        mode = "partial" if paths else "clean"
        if head != start:
            check(not paths and work.git("rev-list", "--parents", "-1", head) == head + " " + start,
                  "Unexpected commits or edits on delivery")
            roots = meta.get("write_paths", [])
            check(roots and all(str(p) in approved_files or any(p.is_relative_to(r) for r in roots)
                                for p in changes(work, start, head)),
                  "Unattributed commit")
            mode = "committed"
        return dict(mode=mode, start=start, head=head, paths=paths, fingerprint=fingerprint)


def decide(task, data):
    phase, stages = data["hook"], data["stages"]
    retry = dict(status="safe_to_retry", result=None)
    def completed(result):
        return dict(status="already_completed", result=result)

    if phase in ("develop", "review"):
        ticket = bd("show", task)[0]
        meta = write_scope.effective(ticket["metadata"])
        check(ticket["parent"] == meta["unit"], "Unexpected unit")
        if not stages and phase == "develop" and not data["workspace_started"]:
            work = workspace(Project(meta["initiative"], meta["repo"]), meta)
            if not work.tree.exists():
                return retry
        state = workspace_state(task, meta)
        if stages:
            work = workspace(Project(meta["initiative"], meta["repo"]), meta)
            check(stages[0]["cwd"] == str(work.tree) and stages[0]["source_branch"] == work.branch
                  and stages[0].get("write_paths") == meta.get("write_paths")
                  and stages[0].get("approved_files", []) == meta.get("approved_files", []), "Workspace changed")
            if phase == "review":
                check(stages[0]["delivery_run"] == state["delivery"], "Review no longer matches delivery")
        if state["mode"] in ("partial", "committed"):
            check(stages and data["workspace_started"] or data.get("previous") == state,
                  "No evidence of an interrupted edit")
        if len(stages) >= 2:
            import delivery
            import reviews
            if phase == "review":
                return completed(reviews.finish(task, stages[1]))
            result = delivery.finish(task, stages[1])
            if result["status"] == "implemented":
                check(state["mode"] == "committed" and state["head"] == result["source_commit"],
                      "Saved delivery does not match HEAD")
            return completed(result)
        partial = state["mode"] in ("partial", "committed")
        return dict(status="resume_partial" if partial else "safe_to_retry", result=None, resume=state)
    if phase == "validate-integration":
        import validation
        current = validation.context(task)
        if stages:
            check(current["repositories"] == stages[0]["repositories"], "Integrated revisions changed")
        if len(stages) >= 2:
            return completed(validation.finish(task, stages[1]))
        return dict(retry, resume=dict(repositories=current["repositories"]))
    if phase in ("plan", "investigate", "assess", "judge-plan", "arbitrate"):
        # A saved model decision is immutable. Replay only the deterministic
        # finalizer, including its keyed child records and guarded transitions.
        index = 1 if phase in ("assess", "judge-plan", "investigate") else 0
        if len(stages) > index + 1:
            return completed(stages[-1])
        if len(stages) > index:
            return dict(retry, resume=dict(agent_stage=index, decision=stages[index]))
        if data.get("previous") and "decision" in data["previous"]:
            return dict(retry, resume=data["previous"])
        return retry
    if phase in ("research", "initialize-task", "expand", "correct-unit", "verify"):
        # Children.add keys graph writes. Verification rechecks the reviewed
        # commit, findings and integration ancestry before making progress.
        if phase == "expand" and not stages:
            links = bd("show", task)[0].get("dependencies", [])
            waiting = [d["id"] for d in links if d["dependency_type"] == "blocks" and d["status"] != "closed"]
            if waiting:
                return completed(dict(status="waiting", summary="Waiting for " + ", ".join(waiting)))
        return completed(stages[0]) if stages else retry
    raise ValueError("Phase has no interruption policy")


if __name__ == "__main__":
    data = json.load(sys.stdin)
    try:
        result = decide(data["task"]["id"], data["recovery"])
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        result = dict(status="needs_intervention", result=None,
                      reason=str(error) if isinstance(error, ValueError) else "Cannot confirm phase effects")
    print(json.dumps(result))
