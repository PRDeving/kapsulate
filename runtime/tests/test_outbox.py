import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from app.node_rpc import node_pb2 as pb
from app.runtime import outbox, worker
from app.runtime.store import Store


class EventDelivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "state.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.db = self.store.db

    def append(self, count):
        with self.db:
            for i in range(count):
                outbox.enqueue(self.db, "beads", "task.created", task=i)

    def test_commit_with_cursor_and_execution_change(self):
        row = dict(op="create", seq=9, issue_id="t", issue=dict(id="t", status="open", description="public task text"))
        with self.assertRaises(KeyError):
            self.store.ingest({}, [row, {}])
        self.assertIsNone(outbox.batch(self.db))
        self.store.ingest({}, [row, row])
        self.store.ingest({}, [row])
        run = dict(run_id="r", status="running", task="t", prompt="private")
        self.store.save(run)
        self.store.save(run)
        req = dict(state_db=str(self.path), run_id="step-1", parent_run_id="r",
                   task=row["issue"], action={"agent": "planner"})
        worker.report_worker(req, "worker.started")
        worker.report_worker(req, "worker.completed")
        self.store.save(dict(run, status="completed"))
        last, data = outbox.batch(self.db)
        self.assertEqual(last, 6)
        self.assertNotIn(b"private", data.SerializeToString())
        self.assertEqual(json.loads(data.batch.events[0].patch_json)["description"], "public task text")
        self.assertEqual([e.kind for e in data.batch.events],
                         ["task.created", "task.entered", "run.running", "worker.started",
                          "worker.completed", "run.completed"])

    def test_pipeline_reports_one_terminal_without_assuming_a_single_agent(self):
        req = dict(state_db=str(self.path), run_id="run-1", parent_run_id="run-1",
                   task=None, action=[{"script": "collect.py"}, {"agent": "planner"}])
        worker.report_worker(req, "worker.started")
        worker.report_worker(req, "worker.completed")
        _, body = outbox.batch(self.db)
        events = body.batch.events
        self.assertEqual(["worker.started", "worker.completed"], [e.kind for e in events])
        for event in events:
            self.assertEqual({"terminal": "run-1", "run_id": "run-1"}, {a.name:a.value for a in event.data})

    async def test_restart_after_lost_reply_and_concurrent_enqueue(self):
        post = AsyncMock()
        self.append(205)
        first = outbox.batch(self.db)
        post.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            await outbox.deliver(self.db, post)
        self.db.close()
        db = Store(self.path).db
        self.addCleanup(db.close)
        retry = outbox.batch(db)
        self.assertEqual(retry[0], first[0])
        self.assertEqual(retry[1].batch, first[1].batch)
        self.assertNotEqual(retry[1].id, first[1].id)
        payload, = db.execute("SELECT payload FROM event_outbox WHERE seq=1").fetchone()
        self.assertEqual(set(json.loads(payload)), {"source", "kind", "ts_ms", "data"})
        seen = []

        def accept(body):
            events = body.batch.events
            seen.extend(e.seq for e in events)
            if seen[-1] == 205:
                with db:
                    outbox.enqueue(db, "runtime", "run.completed")
            return pb.Receipt(ref=body.id, ack=seen[-1])

        post.side_effect = accept
        while await outbox.deliver(db, post):
            pass
        self.assertEqual(seen, list(range(1, 207)))
        self.assertEqual(post.call_count, 5)
        with db:
            outbox.enqueue(db, "runtime", "run.completed")
        self.assertEqual(outbox.batch(db)[0], 207)

    async def test_notifications_are_discarded_only_after_ack_and_replay_stays_silent(self):
        run = dict(run_id="r", status="completed", hook="review", notifications=[dict(message="Ready")])
        self.store.save(run)
        self.assertNotIn("notifications", self.store.run("r"))
        last, publication = outbox.batch(self.db)
        notice = publication.batch.events[-1]
        self.assertEqual(("runtime", "notification.created"), (notice.source, notice.kind))
        self.assertEqual(dict(kind="notify", message="Ready", run_id="r", hook="review"),
                         json.loads(notice.patch_json))
        with self.assertRaises(TimeoutError):
            await outbox.deliver(self.db, AsyncMock(side_effect=TimeoutError()))
        self.assertEqual(publication.batch, outbox.batch(self.db)[1].batch)
        await outbox.deliver(self.db, AsyncMock(side_effect=lambda req: pb.Receipt(ref=req.id, ack=last)))
        self.assertIsNone(outbox.batch(self.db))
        self.store.save(run)
        self.assertIsNone(outbox.batch(self.db))

    async def test_ack_must_match_exact_batch(self):
        post = AsyncMock()
        self.append(1)
        for ack, wrong_ref in [(None, False), (0, False), (2, False), (1, True)]:
            post.side_effect = lambda body: pb.Receipt(ref="wrong" if wrong_ref else body.id, ack=ack)
            with self.assertRaises(ValueError):
                await outbox.deliver(self.db, post)
            self.assertEqual(outbox.batch(self.db)[0], 1)

    def test_byte_limit_never_splits_an_event(self):
        with self.db:
            for i in range(100):
                outbox.enqueue(self.db, "runtime", "run.completed", agent="🦆" * 256, hook="🦆" * 256)
        last, data = outbox.batch(self.db)
        self.assertLess(last, 100)
        self.assertLessEqual(data.ByteSize(), outbox.MAX_BYTES)
        self.assertEqual(len(data.batch.events), last)
