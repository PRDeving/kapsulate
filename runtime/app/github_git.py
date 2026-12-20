#!/usr/bin/env python3
"""Configure GitHub HTTPS authentication when SSH is unavailable and gh is logged in."""
import subprocess


def command(*args, timeout=15):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=timeout, start_new_session=True)


def configure():
    try:
        ssh = command("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-T", "git@github.com", timeout=8)
        if "successfully authenticated" in ssh.stdout + ssh.stderr:
            return
        if command("gh", "auth", "status", "--hostname", "github.com").returncode:
            return
        if command("gh", "auth", "setup-git", "--hostname", "github.com").returncode:
            return
        for prefix in ("git@github.com:", "ssh://git@github.com/"):
            key = "url.https://github.com/.insteadOf"
            current = command("git", "config", "--global", "--get-all", key)
            if prefix not in current.stdout.splitlines():
                result = command("git", "config", "--global", "--add", key, prefix)
                if result.returncode:
                    raise RuntimeError("Could not configure GitHub access for Git")
    except (OSError, subprocess.TimeoutExpired):
        # Optional fallback. Git will report the connection error if used.
        return


if __name__ == "__main__":
    configure()
