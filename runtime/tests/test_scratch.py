import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app.runtime import scratch


class ScratchTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_isolated_worker_failure_restores_dispatcher_and_cleans_read_only_cache(self):
        previous = tempfile.gettempdir()
        with scratch.workspace(self.state) as control:
            with self.assertRaisesRegex(RuntimeError, "worker failed"):
                with scratch.workspace(self.state, worker=True) as job:
                    self.assertNotEqual(control, job)
                    self.assertEqual(job.stat().st_mode & 0o777, 0o700)
                    self.assertEqual(Path(tempfile.gettempdir()), job)
                    for key in ("TMPDIR", "TMP", "TEMP", "GOTMPDIR", "GOCACHE", "GOMODCACHE",
                                "npm_config_cache", "PIP_CACHE_DIR", "UV_CACHE_DIR", "XDG_CACHE_HOME"):
                        self.assertTrue(Path(os.environ[key]).is_relative_to(job))
                    module = Path(os.environ["GOMODCACHE"]) / "lib"
                    module.mkdir(parents=True)
                    (module / "file").touch()
                    module.chmod(0o555)
                    raise RuntimeError("worker failed")
            self.assertFalse(job.exists())
            with tempfile.NamedTemporaryFile() as f:
                self.assertEqual(Path(f.name).parent, control)
        self.assertFalse(control.exists())
        self.assertEqual(previous, tempfile.gettempdir())

    def test_restart_reclaims_only_abandoned_jobs(self):
        with scratch.workspace(self.state, worker=True) as live:
            other = live.parent / "other"
            other.mkdir()
            (live.parent / "job-link").symlink_to(other)
            orphan = Path(subprocess.check_output([sys.executable, "-c", """
import os, sys
from pathlib import Path
from app.runtime import scratch
with scratch.workspace(Path(sys.argv[1]), worker=True) as job:
    (job / "link").symlink_to(job.parent / "other")
    print(job, flush=True)
    os._exit(0)
""", str(self.state)], text=True).strip())
            self.assertTrue(orphan.exists())
            scratch.collect(self.state)
            self.assertFalse(orphan.exists())
            self.assertTrue(live.exists())
            self.assertTrue(other.exists())
            self.assertTrue((live.parent / "job-link").is_symlink())
