import subprocess
import unittest
from unittest.mock import patch

from app import github_git


class GithubGitTests(unittest.TestCase):
    def test_preserve_working_ssh(self):
        response = subprocess.CompletedProcess([], 1, "", "successfully authenticated")
        with patch.object(github_git, "command", return_value=response) as command:
            github_git.configure()
        self.assertEqual(command.call_count, 1)

    def test_use_existing_gh_login_and_add_only_missing_rewrites(self):
        calls = []

        def command(*args, **kwargs):
            calls.append(args)
            output = "git@github.com:\n" if "--get-all" in args else ""
            return subprocess.CompletedProcess(args, 1 if args[0] == "ssh" else 0, output, "")

        with patch.object(github_git, "command", side_effect=command):
            github_git.configure()
        self.assertIn(("gh", "auth", "setup-git", "--hostname", "github.com"), calls)
        writes = [args for args in calls if "--add" in args]
        self.assertEqual(writes, [("git", "config", "--global", "--add",
                                  "url.https://github.com/.insteadOf", "ssh://git@github.com/")])

    def test_no_login_leaves_git_configuration_untouched(self):
        response = subprocess.CompletedProcess([], 1, "", "")
        with patch.object(github_git, "command", return_value=response) as command:
            github_git.configure()
        self.assertEqual(command.call_count, 2)

    def test_unavailable_network_does_not_prevent_startup(self):
        with patch.object(github_git, "command", side_effect=subprocess.TimeoutExpired("ssh", 8)):
            github_git.configure()
