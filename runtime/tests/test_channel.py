import os
import json
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch, AsyncMock

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from multidict import MultiDict

from app import receive, kapsulate_channel as channel
from app.node_rpc import node_pb2 as pb
from app.runtime import outbox


class ChannelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(channel, ROOT=root, KEY=root / "node.key",
                                         CERT=root / "node.crt", HOST=root / "host.crt"))
        self.enterContext(patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(root)}))
        (root / "channel.json").write_text(json.dumps(dict(node="vm1", endpoint="10.0.2.100:4317")))
        public = channel.identity()
        self.assertEqual(public, channel.identity())
        self.assertEqual(0o600, channel.KEY.stat().st_mode & 0o777)
        channel.HOST.write_bytes(channel.CERT.read_bytes())
        self.session = channel.Session()
        self.host = Ed25519PrivateKey.generate()
        self.session.peer = self.host.public_key()

    async def test_receipt_must_be_signed_for_this_request_and_body(self):
        request = pb.Publication(id=str(uuid.uuid4()), batch=pb.Batch(events=[pb.Event(seq=42)]))
        receipt = pb.Receipt(id=str(uuid.uuid4()), ref=request.id, node="vm1", ack=42)
        method = channel.node_grpc.EventsStub(None).Publish
        stream = AsyncMock()
        stream.recv_message.return_value = receipt
        with patch.object(method, "open") as start:
            def opened(**kwargs):
                md = kwargs["metadata"]
                prefix = f'kapsulate-grpc-v1\nvm1\n{method.name}\n{md["kapsulate-time"]}\n{md["kapsulate-nonce"]}\n'.encode()
                self.session.key.public_key().verify(md["kapsulate-signature-bin"],
                                                     prefix + b"request\n" + channel.serialize(request))
                signature = self.host.sign(prefix + b"response:0\n" + channel.serialize(receipt))
                stream.trailing_metadata = MultiDict({"kapsulate-signature-bin": signature})
                return context

            context = AsyncMock()
            context.__aenter__.return_value = stream
            start.side_effect = opened
            self.assertEqual((await self.session.call(method, request)).ack, 42)
            previous = stream.trailing_metadata
            for field, invalid in (("id", "invalid"), ("ref", str(uuid.uuid4())), ("node", "other")):
                original = getattr(receipt, field)
                setattr(receipt, field, invalid)
                with self.assertRaises(ValueError):
                    await self.session.call(method, request)
                setattr(receipt, field, original)
            stream.recv_message.return_value = pb.Receipt(ack=43)
            with self.assertRaises(InvalidSignature):
                await self.session.call(method, request)
            start.side_effect = None
            start.return_value = context
            stream.recv_message.return_value = receipt
            stream.trailing_metadata = previous
            with self.assertRaises(InvalidSignature):
                await self.session.call(method, request)
            stream.trailing_metadata = MultiDict()
            with self.assertRaises(ValueError):
                await self.session.call(method, request)

    async def test_reject_modified_command_and_stream_replay(self):
        method = channel.node_grpc.CommandsStub(None).Subscribe
        signed = AsyncMock()
        signed.__aenter__.return_value = signed
        sub_id = uuid.uuid4()
        body = channel.serialize(pb.Command(id=str(uuid.uuid4()), ref=str(sub_id), send="hello"))
        prefix, md = self.session.sign(method, pb.Subscription(id=str(sub_id)))
        signature = self.host.sign(prefix + b"command:1\n" + body)
        frame = pb.SignedCommand(command=body, signature=signature)
        self.enterContext(patch.object(channel.uuid, "uuid4", return_value=sub_id))
        with patch.object(channel.node_grpc, "CommandsStub") as stub, patch.object(receive, "accept") as accept:
            stub.return_value.Subscribe = method
            with patch.object(method, "open", return_value=signed), \
                    patch.object(self.session, "sign", return_value=(prefix, md)):
                signed.__aiter__.return_value = [frame, frame]
                with self.assertRaises(InvalidSignature):
                    await self.session.commands(None, None)
                accept.assert_called_once()
                frame.command += b"x"
                signed.__aiter__.return_value = [frame]
                with self.assertRaises(InvalidSignature):
                    await self.session.commands(None, None)
                accept.assert_called_once()


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute(outbox.SCHEMA)
        receive.initialize(self.db)
        self.command = pb.Command(id=str(uuid.uuid4()), send="private")

    def phases(self):
        return [json.loads(row[0])["kind"] for row in self.db.execute("SELECT payload FROM event_outbox ORDER BY seq")]

    def test_reconnect_and_crash_never_redeliver_started_effect(self):
        receive.accept(self.db, self.command)
        receive.initialize(self.db)
        receive.accept(self.db, self.command)
        self.assertEqual(self.phases(), ["command.accepted"])
        with self.db:
            receive.transition(self.db, self.command.id, "started")
        receive.initialize(self.db)
        receive.accept(self.db, self.command)
        self.assertEqual(self.phases(), ["command.accepted", "command.started", "command.failed"])
        self.assertEqual(self.db.execute("SELECT state,message FROM command_inbox").fetchall(), [("failed", None)])
        self.assertNotIn(b"private", outbox.batch(self.db)[1].SerializeToString())

    def test_send_limit_counts_bytes_before_serialization(self):
        body = "€" * (1024 * 1024)
        for text in (body, body + "a"):
            receive.accept(self.db, pb.Command(id=str(uuid.uuid4()), send=text))
        self.assertEqual(self.phases(), ["command.accepted", "command.rejected"])
        message, = self.db.execute("SELECT message FROM command_inbox WHERE state='accepted'").fetchone()
        self.assertEqual(body, pb.Command.FromString(message).send)

    def test_unknown_action_and_invalid_text_are_rejected(self):
        for text in (None, " ", "a\x00b", "x" * (3 * 1024 * 1024 + 1)):
            receive.accept(self.db, pb.Command(id=str(uuid.uuid4()), send=text))
        self.assertEqual(self.phases(), ["command.rejected"] * 4)

    def test_accept_and_event_are_atomic(self):
        with patch.object(receive, "enqueue", side_effect=sqlite3.OperationalError()):
            with self.assertRaises(sqlite3.OperationalError):
                receive.accept(self.db, self.command)
        self.assertIsNone(self.db.execute("SELECT id FROM command_inbox").fetchone())
