"""Make ordinary Git content readable inside bind mounts below a private initiative."""
import argparse
import errno
import json
import os
import re
import stat
import subprocess
from pathlib import Path


# Git stores the executable bit, but has no representation for private files.
PRIVATE = re.compile(
    r"^\.(?:env|ssh|aws|gnupg|npmrc|netrc|docker|kube|git|codex|claude|secrets?|credentials?)(?:[._-]|$)"
    r"|^id_(?:rsa|dsa|ecdsa|ed25519)"
    r"|(?:^|[._-])(?:secrets?|credentials?|private[-_]?key|service[-_]?account)"
    r"(?:\.(?:json|ya?ml|toml|ini|txt|xml|conf|properties))?$"
    r"|\.(?:env|pem|key|p12|pfx|jks|keystore|kdbx|gpg|age)$", re.I)


def tracked(tree, scopes):
    """Use HEAD, excluding local changes, symlinks, submodules and untracked paths."""
    def entries(*args):
        data = subprocess.check_output(["git", "-C", tree, *args])
        return os.fsdecode(data).rstrip("\0").split("\0") if data else []

    dirty = {row[3:] for row in entries("--no-optional-locks", "status", "--porcelain=v1",
                                        "--no-renames", "--untracked-files=no", "-z")}
    for entry in entries("ls-tree", "-r", "-z", "HEAD"):
        header, name = entry.split("\t", 1)
        mode = header.split()[0]
        if mode not in ("100644", "100755") or name in dirty:
            continue
        path = Path(name)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("Git path outside worktree")
        if scopes and not any(path.is_relative_to(scope) for scope in scopes):
            continue
        if not any(PRIVATE.search(part) for part in path.parts):
            yield path, int(mode, 8) & 0o777


def require_private_parent(tree):
    parent = tree.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
        raise ValueError("A private initiative directory (0700) owned by the current user is required")
    if "system.posix_acl_default" in os.listxattr(tree.parent):
        raise ValueError("A default ACL on the initiative directory may override the umask")


def normalize(project, *, apply=False, scopes=()):
    tree = project.tree
    require_private_parent(tree)
    # Build only the paths Git identified. Never follow a replaced path component
    # or chmod by name after checking a different inode.
    paths = {}
    for path, mode in tracked(tree, scopes):
        children = paths
        for part in path.parts[:-1]:
            children = children.setdefault(part, {})
        children[path.name] = mode

    changes = []

    def visit(parent_fd, name, path, item):
        directory = isinstance(item, dict)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            fd = os.open(name, flags | (os.O_DIRECTORY if directory else 0), dir_fd=parent_fd)
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ELOOP, errno.ENOTDIR, errno.EACCES):
                return
            raise
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or any(a.startswith("system.posix_acl_") for a in os.listxattr(fd)):
                return
            if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                return
            mode = 0o755 if directory else item
            in_scope = not scopes or any(path.is_relative_to(scope) for scope in scopes)
            if in_scope and stat.S_IMODE(info.st_mode) == (mode & 0o700):
                if not directory and b"PRIVATE KEY-----" in os.pread(fd, 256, 0):
                    return
                if apply:
                    os.fchmod(fd, mode)
                changes.append((str(path), f"{mode:04o}"))
            if directory:
                for child, value in item.items():
                    visit(fd, child, path / child, value)
        finally:
            os.close(fd)

    visit(None, tree, Path("."), paths)
    return changes


def main():
    from initiative import Project

    parser = argparse.ArgumentParser(description="Inspect worktree permissions from the project root")
    parser.add_argument("initiative")
    parser.add_argument("repo")
    parser.add_argument("--path", type=Path, action="append", default=[])
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if any(path.is_absolute() or ".." in path.parts for path in args.path):
        parser.error("--path must be relative to the worktree")
    project = Project(args.initiative, args.repo)
    project.verify()
    changes = normalize(project, apply=args.apply, scopes=args.path)
    print(json.dumps(dict(tree=str(project.tree), applied=args.apply, count=len(changes), changes=changes)))


if __name__ == "__main__":
    main()
