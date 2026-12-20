"""Ephemeral reverse TCP forwarding. Only connect to this VM's IPv4 loopback."""
import asyncio
import time
import uuid

from grpclib.client import Channel

from .node_rpc import node_grpc, node_pb2 as pb
from .runtime.outbox import enqueue

CHUNK = 32 * 1024
MAX_CLIENTS = 32


def valid_id(value):
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def valid_open(grant):
    return 1 <= grant.port <= 65535 and grant.port != 22 and 0 < grant.expires_at - time.time() <= 60


def check_control(peer, prefix, index, tunnel, frame):
    signature = frame.signature
    frame.ClearField("signature")
    peer.verify(signature, prefix + f"tunnel:{index}\n".encode() + frame.SerializeToString(deterministic=True))
    if (frame.ref != tunnel or not valid_id(frame.id)
            or not (frame.ready if index == 1 else frame.dial)):
        raise ValueError("unexpected tunnel control")


async def pump(stream, reader, writer):
    async def upload():
        while data := await reader.read(CHUNK):
            await stream.send_message(pb.Frame(data=data))
        await stream.send_message(pb.Frame(eof=True), end=True)

    async def download():
        async for frame in stream:
            if frame.eof:
                writer.write_eof()
                return
            if not frame.data or len(frame.data) > CHUNK:
                raise ValueError("invalid TCP frame")
            writer.write(frame.data)
            await writer.drain()
        raise ConnectionError("missing TCP EOF")

    async with asyncio.TaskGroup() as group:
        group.create_task(upload())
        group.create_task(download())


async def client(session, method, tunnel, dial, port):
    # A refused connection affects only this stream, never the listener.
    request = pb.Frame(id=str(uuid.uuid4()), ref=tunnel, attach=dial)
    _, metadata = session.sign(method, request)
    try:
        async with method.open(metadata=metadata) as stream:
            await stream.send_message(request)
            reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 5)
            try:
                await pump(stream, reader, writer)
            finally:
                writer.close()
    except Exception:
        # Socket and RPC failures are local to this connection. No payloads in logs.
        return


class Tunnels:
    def __init__(self, session, db):
        self.session = session
        self.db = db
        self.active = {}

    async def serve(self, tunnel, grant, ready):
        session = self.session
        clients = set()
        try:
            async with Channel(session.host, session.port, ssl=session.tls) as channel:
                await session.handshake(channel, tunnel=tunnel)
                method = node_grpc.TunnelsStub(channel).Connect
                request = pb.Frame(id=str(uuid.uuid4()), ref=tunnel, bind=True)
                prefix, metadata = session.sign(method, request)
                async with method.open(metadata=metadata) as stream:
                    await stream.send_message(request, end=True)
                    index = 0
                    async for frame in stream:
                        index += 1
                        check_control(session.peer, prefix, index, tunnel, frame)
                        if index == 1:
                            ready.set_result(True)
                            continue
                        if len(clients) >= MAX_CLIENTS:
                            # The host may have released a slot while this side is still draining it.
                            await asyncio.wait(clients, return_when=asyncio.FIRST_COMPLETED)
                        task = asyncio.create_task(client(session, method, tunnel, frame.id, grant.port))
                        clients.add(task)
                        task.add_done_callback(clients.discard)
        except Exception as exc:
            print("Tunnel disconnected:", type(exc).__name__, flush=True)
        finally:
            self.active.pop(tunnel, None)
            for task in clients:
                task.cancel()
            await asyncio.gather(*clients, return_exceptions=True)
            if not ready.done():
                ready.set_result(False)
            elif not ready.cancelled() and ready.result():
                with self.db:
                    enqueue(self.db, "runtime", "tunnel.closed", ref=tunnel, port=grant.port)

    async def close(self, tunnel):
        task = self.active.get(tunnel)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def dispatch(self, command):
        if command.HasField("close_tunnel"):
            await self.close(command.close_tunnel.tunnel)
            return "completed", None
        tunnel, grant = command.id, command.open_tunnel
        if not valid_open(grant) or tunnel in self.active or len(self.active) >= 16:
            return "failed", "invalid_tunnel"
        ready = asyncio.get_running_loop().create_future()
        self.active[tunnel] = asyncio.create_task(self.serve(tunnel, grant, ready))
        try:
            if await asyncio.wait_for(ready, min(10, grant.expires_at - time.time())) and tunnel in self.active:
                return "completed", None
        except TimeoutError:
            pass
        await self.close(tunnel)
        return "failed", "tunnel_unavailable"
