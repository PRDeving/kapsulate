"""Transactional command inbox. Only typed operations are allowed."""
import asyncio
import json
from pathlib import Path
import uuid

from .runtime.messages import valid_message
from .runtime.outbox import enqueue
from .node_rpc import node_pb2 as pb
from . import ssh_once, tunnels


def transition(db, command_id, state, result=None):
    if state in ("accepted", "rejected"):
        raise ValueError("new commands must go through accept")
    db.execute("UPDATE command_inbox SET state=?, message=NULL WHERE id=?", (state, command_id))
    enqueue(db, "runtime", "command." + state, ref=command_id, **(result if isinstance(result, dict) else {"result": result}))


def initialize(db):
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS command_inbox(
            id TEXT PRIMARY KEY, state TEXT NOT NULL, lane INTEGER NOT NULL, message BLOB)""")
        # A crash after dispatch may have created a task. Never repeat an uncertain effect.
        for (command_id,) in db.execute("SELECT id FROM command_inbox WHERE state='started'").fetchall():
            transition(db, command_id, "failed", "interrupted")


def accept(db, command):
    if str(uuid.UUID(command.id)) != command.id:
        raise ValueError("invalid command ID")
    text = command.send
    action = command.WhichOneof("action")
    valid = (
        (action == "send" and valid_message(text))
        or (action == "check_idle" and tunnels.valid_id(command.check_idle))
        or (action == "open_tunnel" and tunnels.valid_open(command.open_tunnel))
        or (action == "close_tunnel" and tunnels.valid_id(command.close_tunnel.tunnel))
        or (action == "open_ssh" and ssh_once.valid_grant(command.open_ssh))
    )
    state = "accepted" if valid else "rejected"
    lane = 2 if action in ("open_tunnel", "close_tunnel") else int(action == "open_ssh")
    with db:
        inserted = db.execute("INSERT OR IGNORE INTO command_inbox VALUES(?,?,?,?)",
                              (command.id, state, lane, command.SerializeToString() if valid else None))
        if inserted.rowcount:
            enqueue(db, "runtime", "command." + state, ref=command.id)


async def execute(text):
    proc = await asyncio.create_subprocess_exec(
        "/opt/kapsulate/app/kapsulate-runtime", "send", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/home/kapsulate",
             "LANG": "C.UTF-8", "USER": "kapsulate"})
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(text.encode()), 110)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        # Keep diagnostic output and prompts out of the durable event log.
        try:
            error = json.loads(stderr)["error"]
            if isinstance(error, str) and error.startswith("Request rejected ("):
                return "failed", error
        except (ValueError, KeyError, TypeError):
            pass
        return "failed", "runtime_error"
    return "completed", stdout.decode().strip()


async def check_idle():
    reader, writer = await asyncio.open_unix_connection("/run/kapsulate/user/runtime.sock")
    try:
        writer.write(b'{"command":"_check_idle"}\n')
        await writer.drain()
        reply = json.loads(await asyncio.wait_for(reader.readline(), 10))
        return {"epoch": reply.get("response", ""), "ssh": int(any(Path("/run").glob("kapsulate-ssh-*")))}
    finally:
        writer.close()
        await writer.wait_closed()


async def dispatch(command):
    if command.HasField("check_idle"):
        return "completed", await check_idle()
    if command.HasField("send"):
        return await execute(command.send)
    if command.HasField("open_ssh"):
        public = await ssh_once.authorize(command.id, command.open_ssh)
        return "completed", {"public_key": public}
    raise ValueError("unknown command")


async def process(db, *, console=False, manager=None):
    lane = 2 if manager is not None else int(console)
    # A slow send must never consume the brief window for an interactive login.
    while True:
        row = db.execute("""SELECT id, message FROM command_inbox
                            WHERE state='accepted' AND lane=? ORDER BY rowid LIMIT 1""", (lane,)).fetchone()
        if not row:
            await asyncio.sleep(.2)
            continue
        command_id, body = row
        command = pb.Command.FromString(body)
        if command.HasField("send") and not Path("/run/kapsulate/user/runtime.sock").is_socket():
            await asyncio.sleep(.2)
            continue
        with db:
            transition(db, command_id, "started")
        try:
            state, result = await (manager.dispatch(command) if manager else dispatch(command))
        except (OSError, ValueError, RuntimeError):
            state, result = "failed", "execution_error"
        with db:
            if command.HasField("open_tunnel"):
                kind = "tunnel.opened" if state == "completed" else "tunnel.failed"
                enqueue(db, "runtime", kind, ref=command_id, port=command.open_tunnel.port)
            transition(db, command_id, state, result)
