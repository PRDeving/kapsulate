import asyncio
import json
import socket
import sqlite3
import time
import unittest
from unittest.mock import AsyncMock, patch
import uuid

from app import receive, ssh_once
from app.node_rpc import node_pb2 as pb
from app.runtime import outbox


class ConsoleTests(unittest.TestCase):
    def test_listener_closes_after_first_connection_even_before_authentication(self):
        def connect(address):
            self.address = ("127.0.0.1", address[1])
            self.client = self.enterContext(socket.create_connection(self.address, timeout=1))

        with ssh_once.accept_once(time.time() + 2, connect, port=0) as connection:
            with self.assertRaises(ConnectionRefusedError):
                socket.create_connection(self.address, timeout=1)
            self.client.sendall(b"ok")
            self.assertEqual(connection.recv(2), b"ok")

    def test_invalid_window_cannot_announce_ready(self):
        for interval in (-1, 200):
            with self.assertRaises(ValueError):
                ssh_once.accept_once(time.time() + interval, self.fail, port=0)

    def test_expired_listener_closes_without_any_connection(self):
        addresses = []
        with self.assertRaises(TimeoutError):
            ssh_once.accept_once(time.time() + .2, addresses.append, port=0)
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", addresses[0][1]), timeout=1)


class ControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute(outbox.SCHEMA)
        receive.initialize(self.db)
        self.key = b"x"*32

    def grant(self, ttl=20, key=None):
        return pb.Command(id=str(uuid.uuid4()), open_ssh=pb.OpenSSH(
            public_key=self.key if key is None else key, expires_at=int(time.time()) + ttl))

    def test_closed_actions_and_grant_validation(self):
        for command in [self.grant(-1), self.grant(60), self.grant(key=b"invalid"),
                        pb.Command(id=str(uuid.uuid4()))]:
            receive.accept(self.db, command)
        states = self.db.execute("SELECT state,message FROM command_inbox").fetchall()
        self.assertEqual(states, [("rejected", None)] * 4)

    async def test_expiration_checked_again_at_dispatch(self):
        command = self.grant()
        receive.accept(self.db, command)
        with patch.object(ssh_once.time, "time", return_value=command.open_ssh.expires_at), \
                patch.object(ssh_once.asyncio, "create_subprocess_exec") as run:
            with self.assertRaises(ValueError):
                await receive.dispatch(command)
            run.assert_not_called()

    async def test_grant_not_blocked_by_send_and_replay_cannot_reopen(self):
        receive.accept(self.db, pb.Command(id=str(uuid.uuid4()), send="queued"))
        command = self.grant()
        receive.accept(self.db, command)
        with patch.object(ssh_once, "authorize", new_callable=AsyncMock, return_value="server-key") as grant:
            worker = asyncio.create_task(receive.process(self.db, console=True))
            try:
                for _ in range(50):
                    if grant.await_count:
                        break
                    await asyncio.sleep(.01)
                receive.accept(self.db, command)
                grant.assert_awaited_once_with(command.id, command.open_ssh)
                self.assertEqual(self.db.execute("SELECT state,message FROM command_inbox WHERE id=?",
                                                 (command.id,)).fetchone(), ("completed", None))
                events = [json.loads(row[0]) for row in self.db.execute("SELECT payload FROM event_outbox")]
                self.assertEqual([e["kind"] for e in events], ["command.accepted", "command.accepted",
                                                               "command.started", "command.completed"])
                self.assertEqual([e["ref"] for e in events[1:]], [command.id] * 3)
                self.assertEqual(events[-1]["data"], {"public_key": "server-key"})
                self.assertNotIn(self.key, outbox.batch(self.db)[1].SerializeToString())
            finally:
                worker.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await worker
