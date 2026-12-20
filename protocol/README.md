# Node to kapsulated channel

The [Python client](../runtime/app/kapsulate_channel.py) and [Go server](../pkg/nodegateway/server.go)
share [node.proto](node.proto). The node initiates every connection. The
provider's transport determines the expected identity.

| Method | Direction | Behavior |
| --- | --- | --- |
| `kapsulate.v1.Events/Publish` | Node to host | One handshake or event batch with a signed receipt |
| `kapsulate.v1.Telemetry/Publish` | Node to host | OTLP metrics and optional TCP inventory in a sample, with a signed receipt |
| `kapsulate.v1.Commands/Subscribe` | Host to node | The node opens a signed subscription. Results return as events. |
| `kapsulate.v1.Tunnels/Connect` | Both | Tunnel control and one stream per TCP client |

Each `Sample.services` replaces the previous inventory. Absence means no data.
An empty message means zero services. Up to 128 distinct guest TCP ports are
sorted by number, with `truncated` indicating overflow. `loopback` indicates a
listener compatible with `127.0.0.1` without probing it. The host adds local
forwarding ports after receipt.

## Identifiers and retries

Each `Publication`, `Sample` and `Subscription` carries an `id` UUID. Signed
receipts have a new `id`, node UUID in `node` and request UUID in `ref`.
Only batch receipts carry `ack`, the last confirmed sequence in that batch.

An event's identity is `(node, seq)`. SQLite assigns `seq` at insertion into
`event_outbox`. The host journals by sequence. After a lost receipt the node
can regroup events with new ones using a fresh batch UUID in memory. Each
event retains its sequence. Batch and receipt UUIDs stay out of the journal.

Commands include `send`, `open_ssh`, `open_tunnel`, `close_tunnel` and `check_idle`.
Each has a stable UUID for deduplication and a `ref` naming its subscription.
`command.*` events refer to the command UUID. `open_ssh` supplies a temporary
client public key and expiry. `command.completed` returns the temporary
server public key once the single-use listener is ready.

## Activity and scheduling

Runtime events use the ordered journal and decimal Unix milliseconds. The
host starts its grace period when it receives the idle transition.

| Event | Meaning |
| --- | --- |
| `monitor.reset` | Engine startup invalidates the old schedule and idle period. |
| `monitor.scheduled` | Update `next_run_ms` for `monitor` and `hook`. Zero means first run pending. |
| `monitor.unscheduled` | Remove that pair on pause, removal, disablement or configuration failure. |
| `runtime.busy`, `runtime.unknown` | Invalidate idle state because of work or unreliable observations. |
| `runtime.idle` | `epoch` identifies this idle period. Optional `retry_at_ms` schedules a retry. |

Before sleep the host sends `check_idle` with the observed UUID. The engine
rechecks work. `command.completed` returns the current epoch or an empty
string plus `ssh` (0 or 1). The host checks the match, deadlines and pending
commands. The host owns power policy and provider selection.

## Identity and signatures

The first publication on every mTLS connection carries a `Handshake`. The
host checks certificate key possession, signature and UUID. Enrollment also
requires the provisioned invitation. The host stores the node public key and
returns a receipt. Handshake consumes no sequence and keeps the token out
of the journal.

Request metadata includes `kapsulate-node` (UUID), `kapsulate-time` (Unix
seconds), `kapsulate-nonce` (16 random bytes in hex) and
`kapsulate-signature-bin` (Ed25519). The signed input is six LF-terminated
UTF-8 lines followed by the uncompressed Protobuf body.

1. `kapsulate-grpc-v1`
2. Node UUID
3. Full method name with leading slash
4. Request time
5. Request nonce
6. `request`, `response:0` for success or `command:N` for subscription message N starting at 1

Unary calls serialize fields deterministically with unique attribute keys
and no dependence on map ordering across languages. Verify receipts using
`kapsulate-signature-bin` in trailers. Transport and RPC errors never confirm
delivery. Verify `SignedCommand.command` bytes before decoding. Each
subscription has its own nonce. A redelivered command retains its UUID
with a new signature.

## TCP tunnels

The `open_tunnel` UUID identifies the tunnel. It specifies a target port
and opening deadline. A registered node opens a separate mTLS connection
to the same endpoint with `Handshake.tunnel` set to that UUID. This
connection carries only that tunnel and does not establish management presence.

1. The node opens `Tunnels.Connect` with a `bind` frame. The host checks its
   pending reservation and returns `ready`.
2. Each local client gets a `dial` with a fresh UUID. The node uses it as
   `attach` on another stream. The host accepts each grant once within ten seconds.
3. The first node message on each stream uses a request signature in metadata.
   Controls have `id` and `ref` pointing back to the opening. The host signs
   `ready` and `dial` using the bind prefix, `tunnel:N` starting at 1 and
   deterministic serialization with `signature` omitted.
4. After attachment, mTLS protects `data` blocks up to 32 KiB and `eof`.
   Data stays in memory without extra per-block signatures. Each direction
   can end independently.
5. `close_tunnel` references the opening. Closing control revokes the listener
   and clients. `tunnel.opened`, `tunnel.failed` and `tunnel.closed` events
   reference the opening in `ref`.

## Regenerate the protocol

Builds use checked-in bindings. After editing a contract, run these commands
from the repository root in an active Python environment.

```bash
go install google.golang.org/protobuf/cmd/protoc-gen-go@v1.36.10
go install google.golang.org/grpc/cmd/protoc-gen-go-grpc@v1.5.1
export PATH="$(go env GOPATH)/bin:$PATH"
python3 -m pip install grpcio-tools==1.76.0 -r runtime/app/telemetry-requirements.txt
protocol/generate
```

Commit generated files with each contract change. The Go bindings live
under [nodegateway](../pkg/nodegateway). The Python client ships in the runtime.

## Shared Go packages

The node gateway authenticates a single node and connects gRPC handlers
to a storage and command backend. Supply a separate identity and transport
per node. [JournalEvent](../pkg/nodeevent/journal.go) describes immutable
local events. [hostspec](../pkg/hostspec) validates names, IDs, resources
and messages. [metrics](../pkg/metrics) validates the five OTLP gauges.
