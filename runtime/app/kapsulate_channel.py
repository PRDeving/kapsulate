"""Authenticated management channel and separate tunnel transports. Never log RPC bodies or credentials."""
import asyncio
import json
import os
import secrets
import sqlite3
import ssl
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
from grpclib.client import Channel

from . import receive, services, telemetry, tunnels
from .node_rpc import node_grpc, node_pb2 as pb
from .runtime import outbox

ROOT = Path("/etc/kapsulate")
KEY = ROOT / "node.key"
CERT = ROOT / "node.crt"
HOST = ROOT / "host.crt"

DATABASE = Path("/data/runtime/state.sqlite")


def atomic(path, data, mode):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("wb") as stream:
        os.fchmod(stream.fileno(), mode)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def identity():
    # Keep one identity even when the host commits enrollment but the reply is lost.
    if not KEY.exists():
        if CERT.exists():
            raise ValueError("Missing node key")
        key = Ed25519PrivateKey.generate()
        atomic(KEY, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()), 0o600)
    key = serialization.load_pem_private_key(KEY.read_bytes(), password=None)
    if not CERT.exists():
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "kapsulate-node")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=3650))
                .sign(key, None))
        atomic(CERT, cert.public_bytes(serialization.Encoding.PEM), 0o644)
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def serialize(message):
    return message.SerializeToString(deterministic=True)


class Session:
    def __init__(self):
        settings = json.loads((ROOT / "channel.json").read_text())
        self.node = settings["node"]
        self.host, port = settings["endpoint"].rsplit(":", 1)
        self.port = int(port)
        private = Path(os.environ.get("CREDENTIALS_DIRECTORY", ROOT)) / KEY.name
        self.key = serialization.load_pem_private_key(private.read_bytes(), password=None)
        self.peer = x509.load_pem_x509_certificate(HOST.read_bytes()).public_key()
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_3
        self.tls.load_verify_locations(cafile=str(HOST))
        self.tls.load_cert_chain(CERT, private)
        self.tls.set_alpn_protocols(["h2"])

    def sign(self, method, request):
        created, nonce = str(int(time.time())), secrets.token_hex(16)
        prefix = f"kapsulate-grpc-v1\n{self.node}\n{method.name}\n{created}\n{nonce}\n".encode()
        signature = self.key.sign(prefix + b"request\n" + serialize(request))
        return prefix, {"kapsulate-node": self.node, "kapsulate-time": created, "kapsulate-nonce": nonce, "kapsulate-signature-bin": signature}

    async def call(self, method, request):
        prefix, metadata = self.sign(method, request)
        async with method.open(metadata=metadata, timeout=5) as stream:
            await stream.send_message(request, end=True)
            response = await stream.recv_message()
            await stream.recv_trailing_metadata()
            signature, = stream.trailing_metadata.getall("kapsulate-signature-bin", [])
            self.peer.verify(signature, prefix + b"response:0\n" + serialize(response))
            if (str(uuid.UUID(response.id)) != response.id or response.ref != request.id
                    or response.node != self.node):
                raise ValueError("unrelated receipt")
            return response

    async def handshake(self, channel, token="", *, tunnel=""):
        hello = pb.Handshake(public_key=self.key.public_key().public_bytes_raw(), token=token, tunnel=tunnel)
        await self.call(node_grpc.EventsStub(channel).Publish,
                        pb.Publication(id=str(uuid.uuid4()), handshake=hello))

    async def commands(self, channel, db):
        method = node_grpc.CommandsStub(channel).Subscribe
        request = pb.Subscription(id=str(uuid.uuid4()))
        prefix, metadata = self.sign(method, request)
        async with method.open(metadata=metadata) as stream:
            await stream.send_message(request, end=True)
            index = 0
            async for signed in stream:
                index += 1
                self.peer.verify(signed.signature, prefix + f"command:{index}\n".encode() + signed.command)
                command = pb.Command.FromString(signed.command)
                if command.ref != request.id:
                    raise ValueError("unrelated subscription")
                receive.accept(db, command)
        raise ConnectionError("command stream closed")

    async def metrics(self, channel):
        publish = node_grpc.TelemetryStub(channel).Publish
        previous = telemetry.cpu_sample()
        await asyncio.sleep(1)
        while True:
            start = time.monotonic()
            current = telemetry.cpu_sample()
            values = await asyncio.to_thread(telemetry.sample, telemetry.cpu_percent(previous, current))
            sample = pb.Sample(id=str(uuid.uuid4()), metrics=telemetry.snapshot(values))
            try:
                inventory = await asyncio.wait_for(asyncio.to_thread(services.inventory), 2)
                sample.services.CopyFrom(inventory)
            except (OSError, ValueError, IndexError, TimeoutError):
                # Discovery must never prevent publication of the runtime gauges.
                pass
            await self.call(publish, sample)
            previous = current
            await asyncio.sleep(max(0, 5 - (time.monotonic() - start)))

    async def events(self, channel, db):
        method = node_grpc.EventsStub(channel).Publish
        while True:
            if not await outbox.deliver(db, lambda request: self.call(method, request)):
                await asyncio.sleep(.25)

    async def connect(self, db):
        delay = 1
        while True:
            try:
                async with Channel(self.host, self.port, ssl=self.tls) as channel:
                    await self.handshake(channel)
                    delay = 1
                    async with asyncio.TaskGroup() as group:
                        group.create_task(self.commands(channel, db))
                        group.create_task(self.metrics(channel))
                        group.create_task(self.events(channel, db))
            except Exception as exc:
                cause = exc.exceptions[0] if isinstance(exc, ExceptionGroup) else exc
                print("Reconnecting:", type(cause).__name__, flush=True)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)


async def main():
    os.umask(0o077)
    if sys.argv[1:] == ["enroll"]:
        import pwd
        user = pwd.getpwnam("kapsulate")
        for path in (DATABASE.parent.parent, DATABASE.parent):
            path.mkdir(mode=0o700, exist_ok=True)
            os.chown(path, user.pw_uid, user.pw_gid)
        identity()
        token = ROOT / "enroll.token"
        session = Session()
        async with Channel(session.host, session.port, ssl=session.tls) as channel:
            await session.handshake(channel, token.read_text().strip())
        atomic(ROOT / "enrolled", b"", 0o600)
        token.unlink(missing_ok=True)
        return
    db = sqlite3.connect(DATABASE)
    db.execute("PRAGMA journal_mode=WAL")
    try:
        db.execute(outbox.SCHEMA)
        receive.initialize(db)
        session = Session()
        async with asyncio.TaskGroup() as group:
            group.create_task(session.connect(db))
            group.create_task(receive.process(db))
            group.create_task(receive.process(db, console=True))
            group.create_task(receive.process(db, manager=tunnels.Tunnels(session, db)))
    finally:
        db.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print("Channel unavailable:", type(exc).__name__, flush=True)
        raise SystemExit(1)
