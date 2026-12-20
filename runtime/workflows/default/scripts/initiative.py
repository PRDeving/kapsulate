"""Git and Beads conventions owned by the simple workflow."""
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path

from worktree_permissions import normalize, require_private_parent


def check(ok, message):
    if not ok:
        raise ValueError(message)


def command(*args, cwd=None, umask=-1):
    return subprocess.check_output(args, cwd=cwd, text=True, umask=umask).strip()


def bd(*args):
    if args[0] != "create":
        return json.loads(command("bd", *args, "--json"))
    # The analysis ticket may carry the entire incoming message.
    cmd = list(args)
    index = cmd.index("--description")
    body = cmd[index + 1]
    cmd[index:index + 2] = ["--body-file", "-"]
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as metadata:
        index = cmd.index("--metadata") + 1
        metadata.write(cmd[index])
        metadata.flush()
        cmd[index] = "@" + metadata.name
        return json.loads(subprocess.check_output(["bd", *cmd, "--json"], text=True, input=body))


def records(task):
    history = {}
    for item in bd("comments", task) or []:
        try:
            row = json.loads(item["text"])
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get("kapsulate") == 1 and row.get("status") == "completed"
                and row.get("run_id") == item["author"]):
            history[row["hook"]] = row
    return history


class Project:
    def __init__(self, initiative, name, root=None):
        root = (Path(root) if root is not None else Path.cwd()).resolve()
        self.repo = (root / name).resolve()
        check(self.repo.is_relative_to(root) and str(self.repo.relative_to(root)) == name
              and (self.repo / ".git").exists(), "Unknown repository or noncanonical path")
        check(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", initiative), "Invalid initiative")
        self.name = name
        self.branch = "initiative/" + initiative
        self.common = self.git("rev-parse", "--path-format=absolute", "--git-common-dir")
        # An explicitly assigned existing branch can be used to extend an open PR.
        try:
            source = self.git("config", "--get", "branch." + self.branch + ".kapsulateSource")
        except subprocess.CalledProcessError:
            source = None
        self.shared = source is not None
        if source is not None:
            check(re.fullmatch(r"initiative/[a-zA-Z0-9][a-zA-Z0-9_.-]*", source),
                  "Invalid delivery branch")
            self.branch = source
            initiative = source.removeprefix("initiative/")
        key = hashlib.sha256(name.encode()).hexdigest()[:16]
        self.tree = Path.home() / "worktrees" / initiative / key
        check(self.tree.resolve() == self.tree, "Redirected worktree path")

    def git(self, *args, umask=-1):
        return command("git", *args, cwd=self.repo, umask=umask)

    def verify(self):
        check(not (self.tree / ".git").is_symlink() and (self.tree / ".git").is_file() and
              self.git("-C", self.tree, "branch", "--show-current") == self.branch and
              self.git("-C", self.tree, "rev-parse", "--path-format=absolute", "--git-common-dir") == self.common,
              "Worktree belongs to another branch or repository")
        return self.git("-C", self.tree, "rev-parse", "HEAD")

    def clean(self):
        return not self.git("-C", self.tree, "status", "--porcelain", "--untracked-files=all")

    def prepare(self):
        if self.shared:
            check(self.tree.exists(), "Missing worktree for the delivery branch")
        creating = not self.tree.exists()
        if creating:
            self.tree.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            require_private_parent(self.tree)
            try:
                ref = self.git("symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
            except subprocess.CalledProcessError as error:
                raise ValueError("Missing local origin/HEAD reference") from error
            prefix = "refs/remotes/origin/"
            check(ref.startswith(prefix) and len(ref) > len(prefix),
                  "origin/HEAD does not point to a branch on origin")
            base = ref[len(prefix):]
            self.git("fetch", "--no-tags", "origin", "refs/heads/" + base)
            sha = self.git("rev-parse", "--verify", "FETCH_HEAD^{commit}")
            # Keep hooks, private files and Git administration private even from a shell.
            self.git("worktree", "add", "-b", self.branch, self.tree, sha, umask=0o077)
            self.git("config", "branch." + self.branch + ".kapsulateBase", base)
            self.git("config", "branch." + self.branch + ".kapsulateTip", sha)
        self.verify()
        if creating:
            normalize(self, apply=True)
        return dict(cwd=str(self.tree), repo=self.name, source_branch=self.branch,
                    target_branch=self.base(), writable_dirs=[self.common])

    def base(self):
        return self.git("config", "--get", "branch." + self.branch + ".kapsulateBase")


def approved(task):
    meta = bd("show", task)[0]["metadata"]
    name = meta["repo"]
    project = Project(meta["initiative"], name)
    from integration import workspace
    work = workspace(project, meta)
    delivery = records(meta["development"])["develop"]
    review = records(meta["review"])["review"]["result"]
    dev = delivery["result"]
    check(dev["status"] == "implemented" and dev["repo"] == name and
          dev["source_branch"] == work.branch and dev["target_branch"] == project.base(),
          "Delivery does not match the initiative")
    sha = dev["source_commit"]
    valid = (review["verdict"] == "approved" and review["reviewed_run"] == delivery["run_id"]
             and review["repo"] == name and review["reviewed_commit"] == sha)
    return project, sha, valid
