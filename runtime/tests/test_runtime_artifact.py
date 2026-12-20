import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml


class RuntimeArtifact(unittest.TestCase):
    def test_only_the_builders_image_and_manifest_are_accepted(self):
        action = Path(__file__).resolve().parents[2] / ".github/actions/restore-runtime/action.yml"
        check, = [step["run"] for step in yaml.safe_load(action.read_text())["runs"]["steps"] if "run" in step]
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        image = folder / "runtime-linux-amd64.qcow2"
        manifest = folder / (image.name + ".sha256")
        expected = hashlib.sha256(b"tested").hexdigest()

        def accepted():
            result = subprocess.run(["bash", "-eo", "pipefail", "-c", check], cwd=folder,
                                    env=dict(os.environ, EXPECTED=expected), capture_output=True)
            return result.returncode == 0

        image.write_bytes(b"tested")
        self.assertFalse(accepted())
        manifest.write_text(f"{expected}  {image.name}\n")
        self.assertTrue(accepted())
        image.write_bytes(b"replaced")
        self.assertFalse(accepted())
        manifest.write_text(f"{hashlib.sha256(image.read_bytes()).hexdigest()}  {image.name}\n")
        self.assertFalse(accepted())
