"""Ask both native clients for their skill catalogs without sending a prompt."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


SHARED = {"kapsulate-context", "workflow-management"}
PRIVATE = {"kapsulate-host", "code-review", "task-splitting", "development"}


class SharedSkillsTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cwd = root / "outside-repos"
        self.cwd.mkdir()
        self.env = dict(os.environ, HOME=str(root), CODEX_HOME=str(root / "agents/codex"),
                        CLAUDE_CONFIG_DIR=str(root / "agents/claude"))
        for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
            Path(self.env[key]).mkdir(parents=True)
        for key in ("KAPSULATE_TASK_ID", "KAPSULATE_AGENT", "KAPSULATE_RUN_ID"):
            self.env.pop(key, None)

    def check_skills(self, names):
        self.assertEqual(SHARED - set(names), set(), names)
        self.assertFalse(PRIVATE.intersection(names), names)

    def test_codex_discovers_enabled_skills_without_a_project(self):
        with subprocess.Popen(["timeout", "20", "codex", "app-server"], cwd=self.cwd, env=self.env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as server:
            def call(number, method, params):
                print(json.dumps(dict(id=number, method=method, params=params)), file=server.stdin, flush=True)
                for line in server.stdout:
                    message = json.loads(line)
                    if message.get("id") == number:
                        self.assertIn("result", message)
                        return message["result"]
                self.fail(f"Codex exited before answering {method}")

            try:
                call(1, "initialize", {"clientInfo": {"name": "kapsulate-test", "version": "1"}})
                result = call(2, "skills/list", {"cwds": ["/project", str(self.cwd)], "forceReload": True})
                self.assertEqual({row["cwd"] for row in result["data"]}, {"/project", str(self.cwd)})
                for row in result["data"]:
                    self.check_skills([s["name"] for s in row["skills"] if s["enabled"] and s["scope"] == "admin"])
            finally:
                server.terminate()

    def test_claude_discovers_commands_without_a_project(self):
        request = dict(type="control_request", request_id="check", request={"subtype": "initialize"})
        response = subprocess.check_output(
            ["claude", "--print", "--no-session-persistence", "--verbose",
             "--input-format", "stream-json", "--output-format", "stream-json"],
            input=json.dumps(request) + "\n", text=True, cwd=self.cwd, env=self.env, timeout=20)
        controls = [json.loads(line) for line in response.splitlines()]
        message = next(msg["response"] for msg in controls if msg["type"] == "control_response"
                       and msg["response"]["request_id"] == "check")
        # Claude ships its own unrelated built-in /code-review command.
        self.check_skills([item["name"] for item in message["response"]["commands"] if not item.get("builtin")])
