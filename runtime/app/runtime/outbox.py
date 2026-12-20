"""Transactional functional events. Only the publisher performs network I/O."""
import base64
import json
import time
import uuid


MAX_EVENTS = 100
MAX_BYTES = 128 * 1024
SCHEMA = """CREATE TABLE IF NOT EXISTS event_outbox(
    seq INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL)"""


def enqueue(db, source, kind, *, ref="", patch=None, **metadata):
    # Never enqueue prompts, authentication data or terminal logs.
    data = {key: str(value)[:256] for key, value in metadata.items() if value is not None}
    event = dict(source=source, kind=kind, ts_ms=time.time_ns() // 1_000_000, data=data)
    if ref:
        event["ref"] = ref
    # SQLite assigns a sequence to each fragment. Never truncate a large
    # description or allow it to block all subsequent batches.
    raw = b"" if patch is None else json.dumps(patch, ensure_ascii=False, separators=(",", ":")).encode()
    size = 96 * 1024
    for start in range(0, max(1, len(raw)), size):
        if raw:
            event["patch_json"] = base64.b64encode(raw[start:start + size]).decode()
            event["more"] = start + size < len(raw)
        row = db.execute("INSERT INTO event_outbox(payload) VALUES (?)", (json.dumps(event),))
    return row.lastrowid


def batch(db):
    # The dispatcher runs without gRPC dependencies. Only the publisher imports them.
    from ..node_rpc import node_pb2 as pb

    publication = pb.Publication(id=str(uuid.uuid4()))
    events = publication.batch.events
    rows = db.execute("SELECT seq, payload FROM event_outbox ORDER BY seq LIMIT ?", (MAX_EVENTS,))
    for seq, payload in rows:
        item = json.loads(payload)
        data = item.pop("data")
        if "patch_json" in item:
            item["patch_json"] = base64.b64decode(item["patch_json"])
        event = events.add(seq=seq, **item)
        event.data.extend(pb.Attribute(name=k, value=v) for k, v in data.items())
        if publication.ByteSize() > MAX_BYTES:
            del events[-1]
            if not events:
                raise ValueError("event exceeds the batch limit")
            break
    if events:
        return events[-1].seq, publication


async def deliver(db, publish):
    pending = batch(db)
    if pending is None:
        return False
    last, request = pending
    reply = await publish(request)
    if reply.ref != request.id or not reply.HasField("ack") or reply.ack != last:
        raise ValueError("invalid event acknowledgement")
    with db:
        db.execute("DELETE FROM event_outbox WHERE seq <= ?", (last,))
    return True
