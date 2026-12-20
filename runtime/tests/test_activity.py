import base64
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime.engine import Engine


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.home / "monitors/blocked-tasks"
        shutil.copytree(Path(__file__).parents[1] / "monitors/blocked-tasks", self.folder)
        self.engine = self.open()
        self.enterContext(patch("app.runtime.beads.bd", return_value=[]))
        self.enterContext(patch("app.runtime.beads.events", return_value=[]))
        self.enterContext(patch("app.runtime.engine.terminals", return_value=set()))
        self.enterContext(patch("app.runtime.worker.launch", return_value="terminal"))
        self.clock = self.enterContext(patch("time.time", return_value=100000))

    def open(self):
        engine = Engine(self.home, self.home)
        self.addCleanup(engine.store.db.close)
        return engine

    def events(self):
        rows = self.engine.store.db.execute("SELECT payload FROM event_outbox ORDER BY seq")
        return [e for e in map(lambda row: json.loads(row[0]), rows)
                if e["kind"].startswith(("runtime.", "monitor."))]

    def changes(self):
        return [(e["kind"], json.loads(base64.b64decode(e["patch_json"])))
                for e in self.events() if "patch_json" in e]

    def test_public_agent_catalog_tracks_scope_pause_and_removal_across_restarts(self):
        def catalogs():
            rows = self.engine.store.db.execute("SELECT payload FROM event_outbox ORDER BY seq")
            return [json.loads(base64.b64decode(event["patch_json"])) for (raw,) in rows
                    if (event := json.loads(raw))["kind"] == "agents.changed"]

        shutil.copytree(Path(__file__).parents[1] / "workflows/default", self.home / "workflow")
        e = self.engine
        e.reload()
        e.report_activity()
        first, = catalogs()
        self.assertFalse(first["errors"])
        self.assertTrue(any(a["scope"] == "system" for a in first["agents"]))
        dev, = [a for a in first["agents"] if a["name"] == "developer"]
        self.assertEqual(dev["scope"], "workflow")
        self.assertEqual(dev["hooks"], ["develop"])
        self.assertEqual(dev["skills"], ["development"])
        self.assertEqual(dev["limits"]["concurrency"], 3)
        self.assertEqual(dev["state"], "available")
        self.assertNotIn("prompt", json.dumps(first))
        e = self.engine = self.open()
        e.report_activity()
        self.assertEqual(catalogs(), [first])
        definition = e.monitors.definitions["blocked-tasks"]
        definition["agents"]["developer"] = dict(runner="claude", model="test", prompt="private")
        definition["hooks"]["detect-blocked-tasks"]["run"] = dict(agent="developer", instructions="private")
        e.pause("monitor:blocked-tasks", True)
        e.report_activity()
        second = catalogs()[-1]
        self.assertNotIn("private", json.dumps(second))
        self.assertIn(dev, second["agents"])
        self.assertIn(dict(scope="monitors/blocked-tasks", name="developer", runner="claude",
                           model="test", skills=[], limits={}, state="paused", hooks=["detect-blocked-tasks"]),
                      second["agents"])
        e.reload()
        e.report_activity()
        self.assertEqual(catalogs(), [first, second, first])

    def test_public_monitor_changes_survive_restart_and_omit_private_data(self):
        e = self.engine
        name, key = "blocked-tasks", "detect-blocked-tasks"
        e.report_activity()
        hook = dict(every="1h", paused=False)
        expected = [("monitor.created", dict(id=name, name=name, state="active", hooks={key: hook}))]
        self.assertEqual(self.changes(), expected)
        e = self.engine = self.open()
        e.report_activity()
        self.assertEqual(self.changes(), expected)
        self.assertEqual(sum(event["kind"] == "monitor.ready" for event in self.events()), 1)
        e.monitors.record(dict(monitor=name, hook=key), last_success=12, state={"secret": "private"})
        e.report_activity()
        expected.append(("monitor.hook_changed", {"hooks": {key: {"last_success": 12}}}))
        self.assertEqual(self.changes(), expected)
        e.pause("hook:" + key, True)
        e.report_activity()
        expected.extend([("monitor.changed", {"state": "paused"}),
                         ("monitor.hook_changed", {"hooks": {key: {"paused": True}}})])
        self.assertEqual(self.changes(), expected)
        path = self.folder / "monitor.yaml"
        original = path.read_text()
        path.write_text("invalid: sensitive")
        e.reload()
        e.report_activity()
        expected.extend([("monitor.changed", {"state": "error"}),
                         ("monitor.hook_removed", {"hooks": {key: None}})])
        self.assertEqual(self.changes(), expected)
        path.write_text(original.replace("enabled: true", "enabled: false"))
        e.reload()
        e.report_activity()
        expected.extend([("monitor.changed", {"state": "disabled"}),
                         ("monitor.hook_added", {"hooks": {key: dict(hook, paused=True, last_success=12)}})])
        self.assertEqual(self.changes(), expected)
        shutil.rmtree(self.folder)
        e.reload()
        e.report_activity()
        self.assertEqual(self.changes(), expected + [("monitor.deleted", {})])

    def test_empty_snapshot_and_invalid_directory_do_not_block_replication(self):
        shutil.rmtree(self.folder)
        self.engine.reload()
        self.engine.report_activity()
        self.assertEqual(self.changes(), [])
        self.assertIn("monitor.ready", [e["kind"] for e in self.events()])
        bad = self.folder.with_name("bad name")
        bad.mkdir()
        (bad / "monitor.yaml").write_text("invalid: value")
        self.engine.reload()
        self.engine.report_activity()
        (_, row), = self.changes()
        self.assertRegex(row["id"], r"^m\.[a-f0-9]{64}$")
        self.assertEqual(row["state"], "error")

    def test_registration_execution_pause_and_removal(self):
        e = self.engine
        e.tick()
        registered, started = [ev["data"] for ev in self.events() if ev["kind"] == "monitor.scheduled"]
        self.assertEqual("0", registered["next_run_ms"])
        self.assertEqual(dict(monitor="blocked-tasks", hook="detect-blocked-tasks",
                              next_run_ms="103600000"), started)
        self.assertEqual("runtime.busy", self.events()[-1]["kind"])
        run, = e.store.runs()
        e.deliver(run, e.hook(run), {"findings": []})
        e.tick()
        idle = self.events()[-1]
        self.assertEqual("runtime.idle", idle["kind"])
        e.tick()
        self.assertEqual(1, self.events().count(idle))
        e.pause("monitor:blocked-tasks", True)
        e.tick()
        self.assertEqual("monitor.unscheduled", self.events()[-1]["kind"])
        e.pause("monitor:blocked-tasks", False)
        e.tick()
        self.assertEqual(started, self.events()[-1]["data"])
        shutil.rmtree(self.folder)
        e.tick()
        self.assertEqual("monitor.unscheduled", self.events()[-1]["kind"])

    def test_restart_and_fault_invalidate_old_idle_epoch(self):
        shutil.rmtree(self.folder)
        self.engine.tick()
        epoch = self.engine.activity.epoch
        self.assertTrue(epoch)
        self.engine = self.open()
        self.engine.tick()
        self.assertNotEqual(epoch, self.engine.activity.epoch)
        with patch("app.runtime.engine.terminals", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.engine.tick()
        self.assertEqual("", self.engine.activity.epoch)
        self.assertEqual("runtime.unknown", self.events()[-1]["kind"])

    def test_active_delivery_pending_event_and_retry_deadline(self):
        e = self.engine
        e.pause("monitor:blocked-tasks", True)
        hook = dict(name="test", run={"script": "hello"})
        e.config["hooks"]["test"] = hook
        run = dict(run_id="r", hook="test", status="delivering", task="t")
        e.store.save(run)
        e.report_activity()
        self.assertEqual("runtime.busy", self.events()[-1]["kind"])
        e.store.save(dict(run, status="waiting", retry_at=100030))
        e.report_activity()
        self.assertEqual("100030000", self.events()[-1]["data"]["retry_at_ms"])
        with patch.object(e.store, "pending", return_value=[("key", {"name": "test"})]):
            e.report_activity()
            self.assertEqual("runtime.busy", self.events()[-1]["kind"])
        e.report_activity()
        self.clock.return_value += 30
        e.report_activity()
        self.assertEqual("runtime.busy", self.events()[-1]["kind"])
