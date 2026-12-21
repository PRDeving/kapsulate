# Kapsulate Runtime

Build the Linux x86-64 node image from [application code](app), [boot scripts](vm),
the default workflow, monitors and operating guides. Herdr launches every agent.

## Inside the node

These guides also ship in `/opt/kapsulate/docs/`.

- [Runtime architecture](docs/runtime.md) explains startup, state and recovery.
- [Default workflow](docs/default-workflow.md) follows a request through merge.
- [Configuration](docs/workflow.md) covers agents, limits, contracts and monitors.
- [Operations](docs/operations.md) helps diagnose stalled tasks and VM sleep.

| Operation | Guest | Host |
| --- | --- | --- |
| Provisioning | [Setup](vm/setup) | [cloud-init](../kapsulated/provider/qemu/cloudinit.go), [VirtioFS](../kapsulated/provider/qemu/virtiofs.go), [egress](../kapsulated/provider/qemu/network.go) |
| Enrollment | [gRPC client](app/kapsulate_channel.py) | [Transport](../kapsulated/provider/qemu/channel.go), [verification](../pkg/nodegateway/messages.go) |
| Commands and events | [Receiver](app/receive.py), [outbox](app/runtime/outbox.py) | [Commands](../kapsulated/commands.go), [journal](../kapsulated/events.go) |
| Metrics and ports | [Telemetry](app/telemetry.py), [inventory](app/services.py), [tunnels](app/tunnels.py) | [Metrics](../kapsulated/telemetry.go), [services](../kapsulated/services.go), [tunnels](../kapsulated/tunnels.go) |
| Sleep and wake | [Activity](app/runtime/activity.py) | [Schedules](../kapsulated/activity.go), [policy](../kapsulated/power.go), [hibernation](../kapsulated/provider/qemu/hibernate.go), [clock](../kapsulated/provider/qemu/clock.go) |

## Local build

Provide read and write access to `/dev/kvm`, several GB of free space,
Internet access, Bash, Make, QEMU, qemu-img, genisoimage, tar, curl and sha512sum. Tests need Python
3.11 or later, PyYAML, jsonschema and [telemetry dependencies](app/telemetry-requirements.txt).
Run from the repository root.

```bash
make -C runtime test image
(cd runtime/build && sha256sum -c runtime-linux-amd64.qcow2.sha256)
kapsulate node create --image "$PWD/runtime/build/runtime-linux-amd64.qcow2"
```

The [builder](scripts/build-image) verifies the dated Debian 13 generic amd64
image against a pinned SHA-512 digest. A temporary VM [installs](vm/build-guest) Docker,
Compose v2, Buildx, Git, OpenSSH, Node.js 22.16.0 and Python. The
[tool installer](app/install-tools.py) uses [pinned versions](app/versions.json)
of Beads, Dolt, Herdr Core, GitHub CLI, Codex and Claude Code. The channel
has its own virtual environment at `/opt/kapsulate/telemetry`. See the
[third-party notices](../THIRD_PARTY_NOTICES.md) for license locations
and the Debian package inventory inside each VM.

The builder cleans cloud-init and SSH host keys. The compressed QCOW2 has
12 GiB of virtual capacity and contains no project or agent profiles.
Upstream image and package changes can produce different checksums.

On first boot cloud-init sets identity, networking and the gRPC destination.
The [setup unit](vm/kapsulate-setup.service) reads `empty` or `fs` from
`/etc/kapsulate/project-mode`, prepares `/project`, `/data/workflow` and
`/data/monitors` and records `/etc/kapsulate/activated`. Credentials and
profiles persist on the node disk across [ephemeral worker runs](docs/runtime.md#the-worker-and-its-files).

## First-boot registration

[Enrollment](vm/kapsulate-enroll.service) creates `/etc/kapsulate/node.key`
with mode `0600`. The client verifies the host certificate supplied on the
ISO and registers the Ed25519 public key through a signed `Events.Publish`
handshake. It retries with the same key after a lost acknowledgment.
On verification it creates `/etc/kapsulate/enrolled` and removes `enroll.token`.
Unused invitations expire after five minutes. Registration invalidates any
remaining ISO or cloud-init cache copies. VM root or disk access can expose
the node key. A compromised node can report false observations.

The [channel service](vm/kapsulate-channel.service) receives the key via
systemd `LoadCredential` and connects to the endpoint in
`/etc/kapsulate/channel.json`. It uses mutual TLS 1.3, repeats the handshake
without an invitation and verifies the signed response before sending data
or subscribing. See the [protocol](../protocol/README.md).

## Host interface

The receiver accepts five actions.

| Command | Effect |
| --- | --- |
| `open_ssh` | Check public key and expiry, prepare one connection and report readiness |
| `open_tunnel` | Check target port and deadline, then open a TCP tunnel |
| `close_tunnel` | Close the tunnel and clients by opening UUID |
| `check_idle` | Recheck work and report idle epoch and SSH activity |
| `send` | Pass a message to the engine and report the result through events |

Tunnels use an independent queue and a separate gRPC connection per tunnel.
TCP payloads remain in memory. Each client connects to guest loopback.
The temporary [SSH service](app/ssh_once.py) returns its public key in
`command.completed`. The first attempt consumes the [authorization](../kapsulated/README.md#single-use-ssh-console).
`sshd -i` disables passwords and forwarding.

The receiver commits command UUID and decision to `command_inbox` and
`event_outbox` together. A separate task invokes `kapsulate-runtime send`
as `kapsulate` over stdin. Reconnection preserves command identity and avoids
repeating work. The [engine](app/runtime/engine.py) creates a Beads task,
launches a conversation or rejects invalid mentions. Try `kapsulate-runtime send --json`
inside the node for a structured receipt.

[Activity and scheduling](../protocol/README.md#activity-and-scheduling)
events let the host sleep while questions and dependencies wait. Active work,
pending deliveries and unpaused reactions keep the VM awake.

## Event delivery

[Storage](app/runtime/store.py) commits Beads changes and execution events
with their cursor or state in SQLite. Herdr workers record starts and results
including parallel steps. `seq` uses `AUTOINCREMENT` and `sqlite_sequence`
retains the high-water mark after the queue empties. The [journal](../protocol/README.md#journal-replication)
replicates task descriptions, acceptance criteria, comments, closure reasons
and the [closing run's summary](docs/workflow.md#output-contract). Other
result fields and terminal logs stay out of the task view.

The [sender](app/runtime/outbox.py) sends up to 100 events and 128 KiB per
batch. Deletion requires a valid host signature, node, batch reference and
exact final `ack`. Retry delays reach 30 seconds. Delivery depends on committed
SQLite writes and space on both disks. A worker interrupted before saving
its outcome may leave only a start event. Journal truncation emits `journal.gap`.
Inspect `journalctl -u kapsulate-channel` and count pending rows.

```bash
python3 -c 'import sqlite3; print(sqlite3.connect("file:/data/runtime/state.sqlite?mode=ro", uri=True).execute("SELECT count(*) FROM event_outbox").fetchone()[0])'
```

## Local telemetry

Every five seconds `Telemetry.Publish` carries five OTLP gauges under
`kapsulate.runtime` on the authenticated management channel.

| Gauge | Source |
| --- | --- |
| `kapsulate.node.cpu.utilization` | Fraction from 0 to 1 from two `/proc/stat` readings |
| `kapsulate.node.memory.usage` | Bytes from `MemTotal - MemAvailable` |
| `kapsulate.node.disk.usage` | Bytes used on `/` from `statvfs` |
| `kapsulate.node.uptime` | Seconds from `CLOCK_BOOTTIME` |
| `kapsulate.runtime.active` | 1 for an active service with both control sockets, otherwise 0 |

Optional TCP inventory combines kernel listeners and Docker port publications.
Docker metadata takes precedence over proxy processes and supplies health.
The kernel view remains available if Docker fails. Discovery is passive.
An IPv6 wildcard may have IPv4 disabled. See [service discovery](docs/runtime.md#telemetry-console-and-services).

## Distribution

[Kapsulate release](../.github/workflows/release.yml) calls [Runtime image](../.github/workflows/runtime.yml)
for the version pinned in the [QEMU provider](../kapsulated/provider/qemu/image.go).
For a missing version, a manual release on `main` publishes the exact image
tested by [CI](../.github/workflows/checks.yml) in that run. CI builds once,
then runs three guest test shards, power checks and shared-folder checks on
separate KVM runners. Each runner and the publisher verify the image against
the builder's SHA-256. The artifact expires after one day. Rerun all jobs if
it has expired.

After a PR merge, a missing image is built and tested from the merge commit.
Both release paths publish
`runtime-linux-amd64.qcow2` and `runtime-linux-amd64.qcow2.sha256` without
moving `latest`. Existing releases are reused. The workflow compares the
manifest with GitHub's asset digest. Draft, prerelease and incomplete images
block the host release.

To reproduce the checks locally run `make -C runtime test release`,
`make build` and `tests/smoke-runtime`. A disposable VM tests loopback download,
boot, SSH, Compose and [infrastructure](tests/infrastructure) using Herdr,
Beads, simulated models and local Git repositories. The script destroys it
afterward. The default runs all guest tests. Use
`KAPSULATE_TEST_SHARD=1/3 tests/smoke-runtime` to reproduce the first shard.

Use a branch dispatch of **Runtime image** to test a build. A standalone
`runtime-v*` tag triggers a draft. For an update, bump `runtimeVersion`
(currently `runtime-v0.5.0`) in the same PR as the runtime changes and let
**Kapsulate release** create the version. Only new nodes use the new image.
