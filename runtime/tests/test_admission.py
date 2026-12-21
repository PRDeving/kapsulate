import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime.admission import available_percent
from app.runtime.engine import Engine


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(Path(__file__).parents[1] / "workflows/default", home / "workflow")
        self.memory = self.enterContext(patch("app.runtime.admission.available_percent", return_value=80))
        self.clock = self.enterContext(patch("app.runtime.admission.time.monotonic", return_value=0))
        self.engine = Engine(home, home)
        self.addCleanup(self.engine.store.db.close)
        self.hook = self.engine.config["hooks"]["develop"]

    def sample(self, percent, elapsed=0):
        self.memory.return_value = percent
        self.clock.return_value += elapsed
        return self.engine.command({"command": "status"})["admission"]["limit"]

    def test_linux_available_memory_includes_reclaimable_cache(self):
        with patch.object(Path, "read_text", return_value="MemFree: 1 kB\nMemTotal: 400 kB\nMemAvailable: 100 kB"):
            self.assertEqual(25, available_percent())
        for data in ("", "MemAvailable: unknown", "MemTotal: 0\nMemAvailable: 0"):
            with patch.object(Path, "read_text", return_value=data):
                self.assertIsNone(available_percent())
        with patch.object(Path, "read_text", side_effect=OSError):
            self.assertIsNone(available_percent())

    def test_pressure_drops_immediately_and_relaxes_gradually(self):
        self.assertEqual(1, self.sample(80))
        self.assertEqual(1, self.sample(80, 14))
        self.assertEqual(2, self.sample(80, 1))
        self.assertEqual([3, 4, 5, 6, 6], [self.sample(26, 15) for _ in range(5)])
        self.assertEqual(3, self.sample(25))
        self.assertEqual(3, self.sample(15))
        self.assertEqual(0, self.sample(14.99))
        self.assertIn("critical memory", self.engine.capacity(self.hook))
        self.assertEqual(0, self.sample(60, 14))
        self.assertEqual(0, self.sample(14))
        self.assertEqual(0, self.sample(60, 1))
        self.assertEqual(1, self.sample(60, 14))
        self.assertEqual(2, self.sample(80, 15))
        self.assertEqual(1, self.sample(None))
        self.engine.config["limits"]["concurrency"] = 1
        self.assertEqual(1, self.sample(20, 15))
        self.assertEqual(1, self.sample(90, 15))

    def test_critical_pressure_keeps_existing_work_and_waiting_claims_alive(self):
        e = self.engine
        e.store.save(dict(run_id="r", task="x", hook="develop", status="running",
                          slots=[None], stages=[[None], ["developer"]]))
        e.store.save(dict(run_id="w", task="y", hook="develop", status="waiting", owner="w", retry_at=0))
        self.sample(5)
        with patch.object(e, "finish") as finish, patch.object(e, "retry") as retry, \
                patch("app.runtime.beads.bd") as bd:
            e.manage({"r"})
            finish.assert_called_once()
            retry.assert_not_called()
            bd.assert_called_once_with("heartbeat", "y", actor="w", raw=True)
        self.assertEqual([None], e.store.run("r")["slots"])
        self.assertFalse(e.reserve_stage("r", 1))
        self.assertFalse(e.capacity(dict(name="internal", run={"transition": {}})))
        self.assertIn("critical memory", e.capacity(self.hook))
        self.sample(60, 15)
        self.assertTrue(e.reserve_stage("r", 1))
        self.assertEqual(["developer"], e.store.run("r")["slots"])

    def test_heartbeat_incident_needs_distinct_runs_and_successful_beads_scans(self):
        e = self.engine
        def fail_heartbeat(key):
            e.store.save(dict(run_id=key, hook="develop", status="running", task=key, slots=[]))
            (e.state / key).mkdir()
            (e.state / key / "heartbeat-error.json").touch()

        with patch("app.runtime.engine.terminals", return_value=set()), patch.object(e, "finish"), \
                patch("app.runtime.beads.events", return_value=[]), patch("app.runtime.beads.bd", return_value=[]) as bd, \
                patch.object(e, "start", return_value=None) as start:
            fail_heartbeat("a")
            e.tick()
            e.tick()
            self.assertFalse(e.admission.checking)
            start.reset_mock()
            fail_heartbeat("b")
            self.clock.return_value = 15
            e.tick()
            self.assertIn("heartbeat failures", e.capacity(self.hook))
            self.clock.return_value = 30
            bd.side_effect = RuntimeError("offline")
            with self.assertRaises(RuntimeError):
                e.tick()
            bd.side_effect = None
            self.clock.return_value = 31
            e.tick()
            self.assertTrue(e.admission.checking)
            start.assert_not_called()
            self.clock.return_value = 46
            e.tick()
            self.assertFalse(e.admission.checking)
            self.assertEqual(1, e.admission.limit)
            start.assert_called()
            e.tick()
            self.assertFalse(e.admission.checking)

    def test_ready_work_survives_memory_pause_without_claim_or_idle(self):
        e = self.engine
        issue = dict(id="dev", status="open", issue_type="task", labels=["action:develop"])
        self.memory.return_value = 10
        with patch("app.runtime.engine.terminals", return_value=set()), \
                patch("app.runtime.beads.events", return_value=[]), \
                patch("app.runtime.beads.bd", return_value=[issue]), \
                patch("app.runtime.beads.ready", return_value=[issue]), \
                patch("app.runtime.beads.claim", return_value=None) as claim:
            e.tick()
            claim.assert_not_called()
            self.assertEqual("busy", e.activity.state[0])
            self.memory.return_value = 70
            self.clock.return_value += 15
            e.tick()
            claim.assert_called_once()

    def test_memory_drop_between_claims_stops_the_same_dispatch_pass(self):
        e = self.engine
        for _ in range(5):
            self.sample(80, 15)
        tasks = [dict(id=str(n), issue_type="task", status="open", labels=["action:develop"]) for n in range(2)]

        def claim(selector, owner, rows):
            return dict(tasks.pop(), assignee=owner, status="in_progress")

        def launch(run, hook, task):
            self.memory.return_value = 10

        with patch("app.runtime.engine.terminals", return_value=set()), \
                patch.object(e, "scan", return_value=True), patch.object(e, "begin", side_effect=launch), \
                patch("app.runtime.beads.ready", return_value=tasks), patch("app.runtime.beads.unanswered", return_value=False), \
                patch("app.runtime.beads.claim", side_effect=claim) as reserve:
            e.tick()
            reserve.assert_called_once()
            self.assertEqual(1, len(tasks))
            self.assertEqual(0, e.admission.limit)

    def test_pressure_does_not_prevent_collecting_a_recovery_result(self):
        e = self.engine
        run = dict(run_id="r", task="t", hook="publish", terminal="r-check", status="recovering",
                   started=0, timeout=100)
        folder = e.state / "r" / "recovery"
        folder.mkdir(parents=True)
        (folder.parent / "heartbeat-error.json").touch()
        (folder / "result.json").write_text('{"result":{"status":"already_completed","result":{"status":"published"}}}')
        self.sample(5)
        with patch.object(e, "deliver") as deliver, patch("app.runtime.engine.time.time", return_value=10):
            e.finish(run, {"r-check"})
            deliver.assert_not_called()
            e.finish(run, set())
            deliver.assert_called_once_with(run, e.hook(run), {"status": "published"})

    def test_unrelated_heartbeat_failures_do_not_stop_admission(self):
        gate = self.engine.admission
        gate.heartbeat_failures({"a"})
        self.clock.return_value = 61
        gate.heartbeat_failures({"b"})
        self.assertFalse(gate.checking)

    def test_storage_pressure_and_unknown_samples_recover_gradually(self):
        gate = self.engine.admission
        for _ in range(5):
            self.sample(80, 15)
        disk = dict(available_mib=1023, available_inodes=1024)
        tmp = dict(available_mib=128, available_inodes=1024)
        with patch("app.runtime.admission.storage", side_effect=lambda p: tmp if p == "/tmp" else disk):
            self.assertEqual(3, self.sample(80))
            self.assertEqual("low scratch space", gate.reason)
            tmp["available_mib"] = 63
            self.assertEqual(0, self.sample(80))
            self.assertEqual("critical tmp space", gate.reason)
            self.assertEqual(63, gate.status()["storage"]["tmp"]["available_mib"])
            tmp["available_mib"] = 128
            disk["available_inodes"] = 0
            self.assertEqual(0, self.sample(80, 15))
            self.assertEqual("critical scratch space", gate.reason)
            disk["available_inodes"] = 1024
            disk["available_mib"] = 511
            self.assertEqual(0, self.sample(80, 15))
            disk["available_mib"] = 1024
            self.assertEqual(1, self.sample(80, 15))
        with patch("app.runtime.admission.os.statvfs", side_effect=OSError):
            self.assertEqual(0, self.sample(80, 15))
            self.assertEqual("scratch unavailable", gate.reason)

    def test_saved_claims_renew_then_launch_one_at_a_time_without_blocking_stage_changes(self):
        e = self.engine
        for key in ("a", "b"):
            e.store.save(dict(run_id=key, hook="develop", status="starting", task=key, owner=key,
                              slots=[None], stages=[[None], ["developer"]], agents=["developer"], started=0))

        def launch(run, hook, task):
            run.update(status="running", terminal=run["run_id"], timeout=300)
            e.store.save(run)

        def issue(key):
            return dict(id=key, assignee=key, issue_type="task", status="in_progress", labels=["action:develop"])

        with patch.object(e, "begin", side_effect=launch) as begin, patch("app.runtime.beads.bd") as bd, \
                patch("app.runtime.beads.show", side_effect=issue), patch("app.runtime.beads.unanswered", return_value=False):
            self.memory.return_value = 10
            e.manage(set())
            self.assertEqual(2, bd.call_count)
            begin.assert_not_called()
            self.sample(80, 15)
            e.manage(set())
            begin.assert_called_once()
            run = begin.call_args.args[0]
            self.assertGreater(run["started"], 0)
            self.assertTrue(e.reserve_stage(run["run_id"], 1))
            self.assertEqual(1, sum(r["status"] == "starting" for r in e.store.runs()))
