import sqlite3
import time
import unittest
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import receive, tunnels
from app.node_rpc import node_pb2 as pb
from app.runtime import outbox


class TunnelTests(unittest.IsolatedAsyncioTestCase):
    def test_control_checks_signature_sequence_and_reference(self):
        host = Ed25519PrivateKey.generate()
        tunnel = str(uuid.uuid4())
        prefix = b"request-prefix\n"

        def ready():
            frame = pb.Frame(id=str(uuid.uuid4()), ref=tunnel, ready=True)
            body = frame.SerializeToString(deterministic=True)
            frame.signature = host.sign(prefix + b"tunnel:1\n" + body)
            return frame

        peer = host.public_key()
        tunnels.check_control(peer, prefix, 1, tunnel, ready())
        with self.assertRaises(InvalidSignature):
            tunnels.check_control(peer, prefix, 2, tunnel, ready())
        with self.assertRaises(ValueError):
            tunnels.check_control(peer, prefix, 1, str(uuid.uuid4()), ready())
        modified = ready()
        modified.dial = True
        with self.assertRaises(InvalidSignature):
            tunnels.check_control(peer, prefix, 1, tunnel, modified)

    async def test_invalid_grants_never_reach_network(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute(outbox.SCHEMA)
        receive.initialize(db)
        manager = tunnels.Tunnels(None, db)
        for port, lifetime in [(0, 30), (22, 30), (65536, 30), (80, -1), (80, 120)]:
            grant = pb.OpenTunnel(port=port, expires_at=int(time.time()) + lifetime)
            cmd = pb.Command(id=str(uuid.uuid4()), open_tunnel=grant)
            receive.accept(db, cmd)
            self.assertEqual(await manager.dispatch(cmd), ("failed", "invalid_tunnel"))
        close = pb.Command(id=str(uuid.uuid4()), close_tunnel=pb.CloseTunnel(tunnel="bad"))
        receive.accept(db, close)
        self.assertEqual(db.execute("SELECT DISTINCT state FROM command_inbox").fetchall(), [("rejected",)])

        cmd = pb.Command(id=str(uuid.uuid4()), open_tunnel=pb.OpenTunnel(
            port=3000, expires_at=int(time.time()) + 30))
        receive.accept(db, cmd)
        receive.accept(db, cmd)
        self.assertEqual(db.execute("SELECT lane FROM command_inbox WHERE state='accepted'").fetchall(), [(2,)])
        manager.active[cmd.id] = object()
        self.assertEqual(await manager.dispatch(cmd), ("failed", "invalid_tunnel"))
