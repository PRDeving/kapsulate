"""Real local Git checkouts, including the permissions inherited by runner children."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime import worker

FLOW = Path(__file__).resolve().parents[1] / "workflows/default"
SCRIPTS = FLOW / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    from initiative import Project
    import correct
    import pulls
    import publish


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


class WorktreePermissions(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1"))
        self.repo = self.home / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "src").mkdir()
        for name in ("src/code", "src/tool", "src/tab\tand\nnewline", "src/.env.local",
                     "src/service.key", "credentials.json", "id_ed25519", "other"):
            (self.repo / name).write_text("base")
        (self.repo / "src/tool").chmod(0o755)
        (self.repo / "unusual").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n")
        (self.repo / "link").symlink_to(self.repo / "other")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=t@example.org", "commit", "-qm", "base")
        self.git("clone", "-q", "--bare", ".", self.home / "origin")
        self.git("remote", "add", "origin", self.home / "origin")
        self.git("fetch", "-q", "origin")
        self.git("remote", "set-head", "origin", "main")
        self.project = Project("test", "repo", root=self.home)
        self.tree = self.project.tree

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def repair(self, *args):
        return json.loads(subprocess.check_output(
            [sys.executable, SCRIPTS / "worktree_permissions.py", "test", "repo", *args], cwd=self.home))

    def test_create_reopen_and_share_without_rewriting_existing_permissions(self):
        result = self.project.prepare()
        for name, expected in [("..", 0o700), (".", 0o755), (".git", 0o600), ("src", 0o755),
                               ("src/code", 0o644), ("src/tool", 0o755), ("src/tab\tand\nnewline", 0o644),
                               ("src/.env.local", 0o600), ("src/service.key", 0o600),
                               ("credentials.json", 0o600), ("id_ed25519", 0o600), ("unusual", 0o600)]:
            self.assertEqual(mode(self.tree / name), expected, name)
        self.assertTrue(self.project.clean())
        (self.tree / "src/code").chmod(0o600)
        self.assertEqual(Project("test", "repo", root=self.home).prepare(), result)
        self.git("config", "branch.initiative/next.kapsulateSource", self.project.branch)
        self.assertEqual(Project("next", "repo", root=self.home).prepare(), result)
        self.assertEqual(mode(self.tree / "src/code"), 0o600)
        self.git("worktree", "remove", self.tree)
        self.assertFalse(self.tree.exists())

    def test_corrected_delivery_advances_only_the_original_open_pr(self):
        project = self.project
        project.prepare()
        branch = project.branch
        old = project.verify()
        self.git("push", "-q", "origin", branch)
        previous = dict(repo="repo", number=12, url="url/12", origin="team/app", upstream="team/app",
                        source_branch=branch, target_branch="main", source_commit=old)
        prior = dict(publish=dict(result=dict(status="published", pulls=[previous])))
        def pr(sha):
            repo = dict(full_name="team/app")
            return dict(number=12, html_url="url/12", state="open", head=dict(repo=repo, ref=branch, sha=sha),
                        base=dict(repo=repo, ref="main"))
        with patch.object(correct, "records", return_value=prior), patch.object(correct, "Project", return_value=project), \
                patch.object(correct, "api", return_value=pr(old)) as github:
            correct.check_delivery("pub", dict(initiative="test", repo="repo"))
            github.return_value = dict(pr(old), state="closed")
            with self.assertRaises(ValueError):
                correct.check_delivery("pub", dict(initiative="test", repo="repo"))
        (self.tree / "src/code").write_text("corrected")
        self.git("-C", self.tree, "-c", "user.name=Test", "-c", "user.email=t@example.org",
                 "commit", "-qam", "Correction")
        new = project.verify()
        def remote_tip():
            return self.git("ls-remote", "origin", "refs/heads/" + branch).split()[0]
        with patch.object(pulls, "remote", return_value="team/app"), patch.object(pulls, "api") as github, \
                patch.object(publish, "records", return_value=prior), \
                patch.object(publish, "candidates", return_value=["verify"]), \
                patch.object(publish, "approved", return_value=(project, new, True)):
            task = dict(id="pub", title="Publish · Editor")
            for matches in ([], [pr("b"*40)], [dict(pr(old), number=13)], [dict(pr(old), state="closed")]):
                github.return_value = matches
                with self.assertRaises(ValueError):
                    publish.run(task, False)
            github.return_value = [pr(old)]
            self.assertIsNone(publish.run(task, True))
            self.assertEqual(old, remote_tip())
            github.side_effect = [[pr(old)], pr(new), [pr(new)]]
            for recovery in (False, True):
                self.assertEqual([dict(previous, source_commit=new)], publish.run(task, recovery)["pulls"])
            self.assertTrue(all(len(call.args) == 1 for call in github.call_args_list))
            self.assertEqual(new, remote_tip())

    def test_non_private_parent_blocks_creation_before_adding_a_branch(self):
        self.tree.parent.mkdir(parents=True)
        self.tree.parent.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "0700"):
            self.project.prepare()
        self.assertFalse(self.tree.exists())
        self.assertFalse(self.git("branch", "--list", self.project.branch))

    def test_repair_rejects_another_branch(self):
        self.project.prepare()
        self.git("-C", self.tree, "switch", "-qc", "unrelated")
        (self.tree / "src/code").chmod(0o600)
        with self.assertRaises(subprocess.CalledProcessError):
            subprocess.check_output([sys.executable, SCRIPTS / "worktree_permissions.py",
                                     "test", "repo", "--apply"], cwd=self.home, stderr=subprocess.PIPE)
        self.assertEqual(mode(self.tree / "src/code"), 0o600)

    def test_scoped_repair_is_explicit_idempotent_and_preserves_local_state(self):
        tree = self.tree
        tree.parent.mkdir(mode=0o700, parents=True)
        subprocess.check_call(["git", "worktree", "add", "-qb", self.project.branch, tree],
                              cwd=self.repo, umask=0o077)
        (tree / "src/code").write_text("local")
        (tree / "src/untracked").touch(mode=0o600)
        (tree / "src/tab\tand\nnewline").chmod(0o4600)
        before = self.git("-C", tree, "status", "--porcelain")
        args = ("--path", "src")
        preview = self.repair(*args)
        self.assertEqual(preview["changes"], [["src", "0755"], ["src/tool", "0755"]])
        self.assertEqual(mode(tree / "src"), 0o700)
        self.assertEqual(self.repair(*args, "--apply")["changes"], preview["changes"])
        self.assertEqual(self.repair(*args, "--apply")["count"], 0)
        self.assertEqual(mode(tree / "src/tab\tand\nnewline"), 0o4600)
        for name in ("src/.env.local", "src/code", "src/untracked", "other"):
            self.assertEqual(mode(tree / name), 0o600)
        self.assertEqual((tree / "src/code").read_text(), "local")
        self.assertEqual(self.git("-C", tree, "status", "--porcelain"), before)

    def test_repair_does_not_follow_links_or_override_acl(self):
        self.project.prepare()
        outside = self.repo / "other"
        outside.chmod(0o600)
        (self.tree / "other").unlink()
        os.link(outside, self.tree / "other")
        code = self.tree / "src/code"
        if shutil.which("setfacl"):
            code.chmod(0o600)
            subprocess.check_call(["setfacl", "-m", f"u:{os.getuid()}:---", code])
        self.assertEqual(self.repair("--apply")["count"], 0)
        self.assertEqual(mode(outside), 0o600)
        (self.tree / "src").rename(self.tree / "saved")
        (self.tree / "src").symlink_to(self.repo / "src")
        (self.repo / "src/code").chmod(0o600)
        self.repair("--apply")
        self.assertEqual(mode(self.repo / "src/code"), 0o600)

    def test_runner_creates_readable_files_without_changing_worker_mask(self):
        info = self.project.prepare()
        folder = self.home / "run"
        folder.mkdir(mode=0o700)
        runner = self.home / "claude"
        runner.write_text("""#!/bin/sh
mkdir src/new
echo ok >src/new/file
echo ok >src/replacement
mv src/replacement src/code
echo sensitive >src/.env.local
(umask 077; echo private >src/private)
echo '{"structured_output": {}}'
""")
        runner.chmod(0o700)
        request = dict(root=str(FLOW), cwd=str(self.home), run_id="run-test",
                       task=None, owner=None, input=info, timeout=10,
                       agents={"developer": dict(runner="claude", model="test")},
                       action=dict(agent="developer", workspace="input"), output="schemas/implementation.json")
        with patch.object(worker, "prompt", return_value="task"), patch.object(worker, "require_herdr"), \
                patch.dict(os.environ, PATH=str(self.home) + ":" + os.environ["PATH"]):
            previous = os.umask(0o077)
            try:
                worker.execute(folder, request)
                (folder / "after").touch()
            finally:
                os.umask(previous)
        for name, expected in [("new", 0o755), ("new/file", 0o644), ("code", 0o644),
                               ("private", 0o600), (".env.local", 0o600)]:
            self.assertEqual(mode(self.tree / "src" / name), expected, name)
        for name in ("after", "stderr.log", "prepared.json", "runner-schema.json"):
            self.assertEqual(mode(folder / name), 0o600, name)
