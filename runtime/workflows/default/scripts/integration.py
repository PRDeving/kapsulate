"""Private unit worktrees and serialized integration of reviewed commits."""
import copy
import fcntl
import os
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from initiative import check
from worktree_permissions import normalize, require_private_parent


@contextmanager
def locked(project):
    # Protect creation, FETCH_HEAD and branch updates, never the agents' work.
    with (Path(project.common) / "kapsulate-integration.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def workspace(project, meta):
    if not meta.get("write_paths"):
        return project
    unit = meta["unit"]
    check(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", unit), "Invalid unit")
    work = copy.copy(project)
    work.shared = False
    work.branch = "unit/" + meta["initiative"] + "/" + unit
    work.tree = project.tree.with_name(project.tree.name + "-" + unit)
    check(work.tree.resolve() == work.tree, "Redirected unit worktree")
    return work


def setting(work, key, value=None):
    name = "branch." + work.branch + ".kapsulate" + key
    if value is not None:
        work.git("config", name, value)
        return value
    try:
        return work.git("config", "--get", name)
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
        return None


def prepare(project, meta, task):
    with locked(project):
        info = project.prepare()
        work = workspace(project, meta)
        if work != project and not work.tree.exists():
            check("development" not in meta and project.clean(), "Missing or dirty worktree")
            require_private_parent(work.tree)
            start = project.verify()
            check(start == setting(project, "Tip"), "Unexpected integration branch history")
            work.git("worktree", "add", "-b", work.branch, work.tree, start, umask=0o077)
            setting(work, "Base", project.base())
            setting(work, "Tip", start)
            normalize(work, apply=True)
        head = work.verify()
        if "development" not in meta:
            key = "Start" + task.encode().hex()
            # A resumed question or retry cannot bless an externally advanced HEAD.
            if not setting(work, key):
                expected = setting(work, "Tip")
                if expected and expected != head:
                    raise ValueError("Unexpected commits on delivery branch")
                if work != project and meta["round"] == meta.get("first_round", 1):
                    # A correction after acceptance starts on the latest integrated tip.
                    tip = project.verify()
                    if head != tip and work.git("merge-base", head, tip) == head:
                        work.git("-C", work.tree, "merge", "--ff-only", tip)
                        head = setting(work, "Tip", tip)
                setting(work, key, head)
        info.update(cwd=str(work.tree), source_branch=work.branch)
        if meta.get("write_paths"):
            info["write_paths"] = meta["write_paths"]
            info["approved_files"] = meta.get("approved_files", [])
        return info


def changes(work, start, end):
    raw = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", "-z", start, end],
                                  cwd=work.repo)
    return {PurePosixPath(os.fsdecode(path)) for path in raw.split(b"\0") if path}


def outside_scope(meta, changed):
    roots = [PurePosixPath(path) for path in meta["write_paths"]]
    return sorted(str(p) for p in changed if str(p) not in meta.get("approved_files", [])
                  and not any(p.is_relative_to(root) for root in roots))


def integrate(project, meta, commit, approved):
    """Record each reviewed round. Only approvals may advance the PR branch."""
    with locked(project):
        work = workspace(project, meta)
        check(work.verify() == commit and work.clean(), "Delivery moved or dirty")
        start = setting(work, "Start" + meta["development"].encode().hex())
        check(start and work.git("rev-list", "--parents", "-1", commit) == commit + " " + start,
              "Expected exactly one commit on the prepared revision")
        if work != project:
            check(not outside_scope(meta, changes(work, start, commit)),
                  "Unit edited paths outside its plan")
        setting(work, "Tip", commit)
        if work == project or not approved:
            return commit
        head = project.verify()
        check(project.clean(), "Dirty integration worktree")
        expected = setting(project, "Tip")
        if head != expected:
            # Only finish the exact reviewed fast-forward recorded before a crash.
            check(setting(project, "Pending") == f"{expected} {commit} {head}",
                  "Unexpected integration branch history")
            project.git("merge-base", "--is-ancestor", commit, head)
            return setting(project, "Tip", head)
        base = project.git("merge-base", head, commit)
        if base == commit:
            return head  # Replay after the merge completed.
        check(not changes(work, base, commit).intersection(changes(project, base, head)),
              "Concurrent changes overlap")
        tip = commit
        if head != base:
            # Compute the merge off the checked-out branch. A conflict leaves
            # both worktrees unchanged and cannot become an unreviewed resolution.
            tree = project.git("merge-tree", "--write-tree", head, commit)
            tip = project.git("commit-tree", tree, "-p", head, "-p", commit,
                              "-m", "Integrate reviewed unit " + meta["unit"])
        setting(project, "Pending", f"{head} {commit} {tip}")
        project.git("-C", project.tree, "merge", "--ff-only", tip)
        check(project.verify() == tip and project.clean(), "Unexpected integration result")
        return setting(project, "Tip", tip)
