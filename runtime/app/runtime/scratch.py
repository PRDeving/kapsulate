"""Private, disk-backed temporary storage for each dispatcher and Herdr worker."""
import fcntl
import os
import shutil
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path


@contextmanager
def lock(path, flags):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, flags)
        yield
    finally:
        os.close(fd)


def discard(path):
    try:
        try:
            shutil.rmtree(path)
        except PermissionError:
            # Go module caches can contain read-only directory trees.
            for _, _, _, fd in os.fwalk(path):
                os.fchmod(fd, 0o700)
            shutil.rmtree(path)
    except OSError as exc:
        # Cleanup must not change the result of a completed execution.
        print(f"Scratch cleanup deferred for {path.name} (errno {exc.errno})", file=sys.stderr)


def collect(state):
    """A dispatcher restart does not stop live terminals. Skip their locked trees."""
    root = state / "scratch"
    try:
        with lock(root, fcntl.LOCK_SH):
            candidates = list(root.glob("job-*"))
        for path in candidates:
            try:
                with lock(path, fcntl.LOCK_EX | fcntl.LOCK_NB):
                    discard(path)
            except (BlockingIOError, FileNotFoundError, NotADirectoryError):
                continue
    except FileNotFoundError:
        pass


@contextmanager
def workspace(state, *, worker=False):
    root = state / "scratch"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Publish a directory only after acquiring its lifetime lock.
    with ExitStack() as lease:
        with lock(root, fcntl.LOCK_EX):
            path = Path(tempfile.mkdtemp(prefix="job-", dir=root)).absolute()
            lease.enter_context(lock(path, fcntl.LOCK_EX))
        env = dict.fromkeys(("TMPDIR", "TMP", "TEMP"), str(path))
        if worker:
            env.update(GOTMPDIR=str(path), GOCACHE=str(path / "go-build"),
                       GOMODCACHE=str(path / "go-mod"), npm_config_cache=str(path / "npm"),
                       PIP_CACHE_DIR=str(path / "pip"), UV_CACHE_DIR=str(path / "uv"),
                       XDG_CACHE_HOME=str(path / "cache"))
        previous = {key: os.getenv(key) for key in env}
        cached = tempfile.tempdir
        try:
            os.environ.update(env)
            tempfile.tempdir = str(path)
            yield path
        finally:
            tempfile.tempdir = cached
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            discard(path)
