"""Contract between the node dispatcher, Herdr and each agent runner."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime import worker


class HerdrLaunch(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.home / "run-test"
        self.request = dict(run_id="run-test", cwd=str(self.home))
        self.enterContext(patch.dict(os.environ, HC_TERMINAL_ID="t4"))

    def test_root_and_parallel_worker_use_the_same_herdr_command(self):
        for name, flags in (("run-test", ["--no-parent"]),
                            ("step-test", ["--parent", "t4", "--no-notify"])):
            folder = self.home / name
            request = dict(self.request, run_id=name)
            with patch.object(subprocess, "run") as call:
                call.return_value = subprocess.CompletedProcess([], 0, '{"address":"t8"}')
                self.assertEqual(worker.launch(folder, request), "t8")
                call.assert_called_once_with(
                    ["hc", "run", "--json", "--bg", *flags, "--name", name,
                     "--cwd", str(self.home), "--", sys.executable, str(worker.CLI), "_worker", str(folder)],
                    capture_output=True, text=True, timeout=20)
            self.assertEqual(json.loads((folder / "request.json").read_text()), request)

    def test_failed_herdr_launch_has_no_direct_fallback(self):
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "offline")) as call, \
                patch.object(subprocess, "Popen", side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                worker.launch(self.folder, self.request)
        call.assert_called_once()

    def test_private_worker_cannot_be_started_directly(self):
        del os.environ["HC_TERMINAL_ID"]
        self.folder.mkdir()
        worker.save(self.folder / "request.json", self.request)
        with patch.object(worker, "execute", side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError, "Herdr"):
                worker.run(self.folder)

    def test_only_the_live_worker_process_is_accepted(self):
        terminal = dict(address="t4", name="run-test", state="live", pid=os.getpid())
        with patch.object(subprocess, "run") as call:
            call.return_value.stdout = json.dumps(terminal)
            worker.require_herdr("run-test")
            call.assert_called_once_with(["hc", "get", "t4", "--json"], capture_output=True,
                                         text=True, timeout=10, check=True)
            for change in (dict(address="t9"), dict(name="run-other"), dict(state="finished"),
                           dict(pid=os.getpid() + 1)):
                call.return_value.stdout = json.dumps(dict(terminal, **change))
                with self.subTest(change=change), self.assertRaisesRegex(RuntimeError, "Herdr"):
                    worker.require_herdr("run-test")

    def test_lost_herdr_before_model_invocation_blocks_both_runners(self):
        (self.home / "output.json").write_text('{"type":"object"}')
        for runner in ("codex", "claude"):
            request = dict(self.request, root=str(self.home), owner=None, task=None, timeout=10,
                           output="output.json", action={"agent": "planner"},
                           agents={"planner": dict(runner=runner, model="test")})
            with self.subTest(runner=runner), patch.object(worker, "prompt", return_value="task"), \
                    patch.object(subprocess, "run", side_effect=FileNotFoundError("hc")), \
                    patch.object(worker, "invoke", side_effect=AssertionError):
                with self.assertRaisesRegex(RuntimeError, "Herdr"):
                    worker.execute(self.home, request)
