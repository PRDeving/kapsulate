# How kapsulated works

One `kapsulated` process per user manages multiple VMs outside the guest.
The Go daemon calls native tools including QEMU, OpenSSH and genisoimage.
Python tooling lives in the runtime image and, separately, in Kapsulate Cloud.

## Service and commands

The [installer](../install.sh) places both binaries in `~/.local/bin`.
The [CLI](../kapsulate-cli/README.md) exits after returning a result. The
daemon keeps serving requests. Build it alone with `make daemon`.

Installation enables and starts the `kapsulate-host.service` systemd user unit.
`--standalone` starts a background daemon without a unit. Reinstalling in the
same mode restarts it. The daemon locks `$KAPSULATE_HOME/.services/host.lock`
exclusively and listens on `host.sock` beside it. State defaults to
`~/.kapsulate`. There is no TCP command listener.

The CLI resolves relative paths and sends a JSON operation with stdin, stdout
and stderr descriptors so SSH can use the original terminal. The daemon
validates requests, resolves the node and serializes changes to each VM.
Interactive SSH releases the lock before connecting so another terminal can
stop the VM.

## Providers

The [host](backend.go) owns identity, permissions, operation ordering and the
registry. [Startup](daemon.go) registers QEMU by default. Each node stores its
provider in `launcher.json`. Missing providers cause an error. Changing defaults
affects new nodes only.

Implement [Provider and Instance](provider/provider.go) and register the
provider in `newHost`. `Open` restores an operational handle even after daemon
restart. `Prepare` initializes resources once. `Start` must support retries.
`Status` also feeds Cloud inventory. `Destroy` releases infrastructure before
registry removal. `Logs` exposes the console and `Resize` changes resources.

Implement `ChannelSource` to connect the provider's transport to each node's
gRPC server. QEMU supplies endpoint, UUID and host certificate through
cloud-init. The VM initiates management and tunnel connections. Other providers
must supply equivalent information and route each connection to its receiver.

## Key registration

Each VM has an [independent channel](../pkg/nodegateway/identity.go). Before
boot the host generates a dedicated Ed25519 key pair and a random 256-bit
invitation valid for five minutes. `host/connection/identity.json` records
UUID, invitation digest (SHA-256) and expiry. The ISO contains the invitation,
public host certificate and connection settings. Private keys stay at the
endpoint that generated them. SSH keys are generated on demand.

The VM sends its public key in an `Events.Publish` handshake. The host checks
UUID, invitation, signature and equality of TLS and signing keys. It atomically
replaces the invitation with the node public key before acknowledgment. A lost
reply can be recovered with the same identity. A changed key is rejected.

Every connection begins with a signed handshake. Only verified management
connections count toward connected status. Enrollment and regular operation
use successive connections. Subsequent connections use the saved identity.

The [server](../pkg/nodegateway/server.go) requires mutual TLS 1.3 and
[Ed25519 signatures](../pkg/nodegateway/messages.go) over UUID, method, time,
nonce and Protobuf message. It rejects requests older than 60 seconds and
remembers nonces until expiry or restart. Signed unary responses bind to
requests. Commands bind to subscription and position. See the [protocol](../protocol/README.md).

## Commands and results

`node send` persists a UUID and command in the [host queue](commands.go).
The runtime opens `Commands.Subscribe`. The host sends pending commands.
The node persists its decision and returns `Events.Publish` events with the
command UUID in `ref`.

- `command.accepted` or `command.rejected` removes the queued command.
- `command.started` records the start of execution.
- `command.completed` or `command.failed` finishes the operation. The CLI
  waits up to two minutes. Timeout leaves the command in effect.

Queue changes and journal entries commit together. Reconnect resends commands
awaiting a decision in order. The node deduplicates UUIDs. An interrupted
started operation with an unknown outcome records `interrupted` to avoid
repeating effects. Pending text lives in private databases on both sides.
Command events contain identifiers and short receipts. Remote VM start and
stop use the provider directly even if the guest runtime is unavailable.

## TCP tunnels

For [node forward](../kapsulate-cli/README.md#forward-tcp-ports), the
[daemon](tunnels.go) checks telemetry, reserves all ports on `127.0.0.1`
and sends one `open_tunnel` per port. It waits up to 30 seconds in total.
Client acceptance starts after all openings and control streams are confirmed.
The VM initiates each gRPC connection to the management endpoint. Tunnels
require no inbound guest listener beyond the target application.

The [forward registry](forwarding.go) persists ports and service identity in
`host/forwards.json` and keeps listeners during sleep. Daemon restart attempts
to reclaim them and generates new proxy keys. Each runtime session creates
fresh channels. Proxy wake waits for the same service before forwarding data.
The [dashboard](byod.md) and CLI can close a forward during sleep. Manual VM
stop or restart removes forwards.

## Single-use SSH console

The [channel](channels.go) must be connected with active runtime telemetry
less than 15 seconds old. QEMU starts without inbound ports and the image
disables `ssh.service` and `ssh.socket`.

1. For `node ssh` the [provider](provider/qemu/ssh.go) creates a temporary
   Ed25519 identity in a private directory under `/dev/shm`.
2. Signed `open_ssh` carries the public key and a 20-second deadline. The
   node checks the deadline on receipt and execution, allowing up to 30
   seconds for clock skew.
3. A [temporary service](../runtime/app/ssh_once.py) records the key under
   `/run` and creates a server key pair. Once listening, `command.completed`
   returns the sole entry for the host's temporary `known_hosts`.
4. Via QMP the host forwards a loopback port to guest port 22 and starts
   OpenSSH with strict host verification. The first attempt consumes the
   grant even on failed authentication. Only that connection reaches
   `sshd -i`. Unused grants expire.
5. The host removes forwarding and temporary files on client exit or after
   30 seconds, whichever comes first. Authenticated sessions can continue.
   The guest removes the public key when the service ends.

Each session requires fresh gRPC authorization. The console runs as
`kapsulate` with sudo inside the VM.

## Metrics and event transport

QEMU `guestfwd` routes `10.0.2.100:4317` to `kapsulated grpc UUID`. QEMU fixes
the UUID. The helper connects only to that VM's private Unix socket. The
second interface handles outbound Internet access.

The [receiver](otlp.go) accepts `Telemetry.Publish` up to 32 KiB and validates
five gauges including RAM and disk bounds. The [cache](telemetry.go) expires
samples 15 seconds after receipt. Restart restores receivers for live VMs
and waits for fresh samples. Guest readings are diagnostic. QMP supplies VM
state. Linked hosts include current samples in reports.

[Service inventory](services.go) is validated independently. Missing or
invalid inventory clears previous entries while preserving valid metrics.
Queries add local forwards for matching node and target port.

The [journal](events.go) accepts up to 100 events and 128 KiB per batch.
Each record has `seq`, `source`, `kind`, `ts_ms` and `data` plus `ref` for
commands. The host commits the full batch to bbolt at
`$KAPSULATE_HOME/<project>/host/events.db` before signing a receipt.
`ref` identifies the publication and `ack` confirms its last sequence.
Each node has a bucket with 64-bit keys starting at 1. The bucket counter
tracks the last confirmed sequence. Publication and receipt UUIDs are transient.

A retry can prefix new events with identical confirmed entries. Gaps and
conflicts roll back with `FAILED_PRECONDITION`. Storage failures return
`UNAVAILABLE`. The [sender](../runtime/README.md#event-delivery) retains
unconfirmed data. Host history currently grows without rotation. Destroying
a node deletes history and the VM's pending queue.

[Notifications](../protocol/README.md#journal-replication) use the same
ordered journal. Host acknowledgment releases the pending runtime copy.
Cloud acknowledgment advances the replication cursor and preserves local
history. A new manager can rebuild notices from sequence one. Read times
belong to Cloud.

The serial console carries logs. Every 15 seconds the active receiver checks
file size. At 16 MiB it saves the last 64 KiB to `console.log.1` and truncates
the open file. QEMU can continue writing while the daemon is stopped.

## Creation and persistence

1. `kapsulate node create` allocates a private node. `--fs PATH` identifies
   a project by canonical path and reuses an existing node there.
2. Fetch the [runtime image](../runtime/README.md#distribution) and SHA-256,
   checking both before caching and on reuse. `--image` imports a trusted local image.
3. Generate identity and cloud-init data. Create a QCOW2 overlay on the
   read-only base. Save [resources](../kapsulate-cli/README.md#work-with-a-local-project)
   in `launcher.json`. Defaults are two vCPUs, 4 GiB RAM and 32 GiB disk.
4. Boot QEMU. The ISO selects private or shared `/project`. For `--fs` the
   host runs virtiofsd. The guest can read and write shared files, including secrets.
5. After cloud-init, [setup](../runtime/vm/kapsulate-setup.service) initializes
   workflow and monitors under `/data`. The guest enrolls and opens gRPC.
   Creation and each subsequent start require valid `kapsulate.runtime.active=1`
   telemetry before reporting success.

Disks, keys, console and launcher data live under `$KAPSULATE_HOME/<project>/host/`.
The host checks QMP identity before operating on QEMU. Use the UUID or,
for shared nodes, the original path.

| Command after `kapsulate` | Effect |
| --- | --- |
| `node list` | Query each provider and list local nodes |
| `node status .` | Inspect identity, resources, state and provisioning |
| `node logs . -f` | Follow boot output without locking the node |
| `node restart .` | Shut down and restart under one lock |
| `node resize . --storage 48G --restart` | Grow the overlay and restart if active |
| `node ssh .` | Request a [single-use console](#single-use-ssh-console) |
| `node forward . 8080:3000` | Forward local 8080 to guest 3000 |
| `node services .`, `node ports .` | Inspect services, ports and connections |
| `node unforward . 8080` | Close by local port |
| `node send . "message"` | Queue a signed command and await its result |
| `node stop .` | Shut down gracefully and retain the disk |
| `node start .` | Boot the existing disk and wait for runtime readiness |
| `node destroy .` | Verify shutdown and disk, then remove node data including VM-only changes |

QEMU runs in a separate session. Stopping or uninstalling the daemon preserves
disks and running VMs. Service recovery reschedules sleeping nodes. Explicitly
stopped nodes need a manual start.

## Node power management

The [power manager](power.go) applies [policy](../kapsulate-cli/README.md#idle-shutdown)
per UUID under the same lifecycle lock as local and remote commands. Changes
interrupt the node timer. [Activity](activity.go) updates in the event
transaction. Replays preserve the idle start. Tunnel connections and traffic
in either direction update host activity.

Sleep requires recent telemetry, a working channel, no pending commands or SSH
sessions and a fresh confirmation of the same idle epoch. The host rechecks
tunnel use after hibernation preparation. Deadlines within five seconds keep
the VM awake. `host/power.json` records sleep intent and earliest wake time.
Concurrent commands wait for the lock and can wake the node. Manual stop
cancels the next wake.

Providers with [Hibernator](provider/provider.go) use `Hibernate`. Others
use `Stop`. Both recover with `Start` and fresh telemetry. The daemon,
storage and transport must stay available outside the sleeping node.

### QEMU hibernation

For private nodes [QEMU](provider/qemu/hibernate.go) pauses CPUs and runs
`savevm` to store `kapsulate-idle` in `system.qcow2`. On confirmation it
records UUID and resources in `host/hibernate.json`, exits and frees memory.
Allow disk space for RAM. Snapshots can contain credentials. Protect node
data and backups.

Before the final idle check, temporary SSH starts a [transient systemd unit](provider/qemu/clock.go).
For 30 seconds of guest execution it corrects clock lag against the virtual
RTC, which tracks host time during sleep. This supports offline signatures
and schedules. The unit expires even after canceled hibernation.

Resume starts paused, loads the snapshot, applies current Internet policy,
resumes CPUs and removes the snapshot after confirmation. A save failure
attempts to continue. A load failure preserves the session for another start.
If execution after resume is uncertain, `host/restoring.json` blocks replay
to protect subsequent writes. Preserve the disk and state for diagnosis.

Shared folders are outside snapshots, so `--fs` uses graceful shutdown.
Before resizing a hibernated VM, `node stop` restores it and requests a clean
shutdown. `tests/smoke-power` checks boot continuity, Docker without automatic
restart, demand wake, scheduled wake after daemon restart and manual stop.

## Disk overlays

The [image store](provider/qemu/image.go) keeps bases at
`$KAPSULATE_IMAGES/sha256-<digest>/runtime-linux-amd64.qcow2` under
`~/.local/share/kapsulate/images` by default. A reference file maps version
and source to digest. Identical local and downloaded images share an entry.

`qemu.json` records the absolute base path and SHA-256. `system.qcow2` stores
changed blocks. Before boot the provider checks base digest and permissions
and validates overlay path, format and capacity.

Resize validates resources and stages an updated registry before shutdown.
Only the stopped overlay grows. The host atomically renames the registry
before restart. After interruption between growth and rename, repeat the same
resize while stopped and then start the node.

**Retain bases at their original paths and include them in backups.**
Existing nodes keep their original runtime. Destroying a node retains the
shared base. Unreferenced bases currently require manual management.

## Networking and remote management

The [QEMU provider](provider/qemu/network.go) configures two networks via
`network-config` on `seed.iso`.

| Interface | Address | Purpose |
| --- | --- | --- |
| Management | `10.0.2.15/24` | Restricted gRPC and single-use SSH, no default route |
| Internet | `10.0.3.15/24` | QEMU NAT, gateway `10.0.3.2` and DNS `10.0.3.3` |

The [CLI](../kapsulate-cli/README.md#control-internet-access) controls
`internet` in `launcher.json`. For live changes the provider verifies UUID,
uses QMP `set_link` and persists confirmed changes. Stopped nodes only update
the registry. Offline boot starts with `-S`, disconnects the link before
`cont` and aborts on rejection. Guest setup treats that interface as optional.

Applications can reach public IPv4 TCP and UDP endpoints. Git, APT and Docker
use the default route and guest credentials. NAT leaves guest ports unpublished
on the LAN. Public endpoints can receive project data including shared files.

A Unix datagram socket pair connects the Internet interface to NAT. The host
installs and locks a Linux BPF filter on the guest frame receiver. Failure
aborts startup. It allows ARP and IPv4 from the assigned address, blocking
private networks, loopback, link-local addresses, infrastructure metadata,
multicast and host interface subnets measured at startup. QEMU DNS on TCP/UDP
53 is the local exception. Restart the VM to recalculate subnets after VPN
changes. IPv6 is disabled. Filtering does not inspect domains or content.

QEMU retains both sockets when the daemon stops. Its helper copy under `host/`
forwards gRPC when the daemon returns. Network policy remains active.

After [optional registration](byod.md), the daemon supervises a separately
distributed agent. It checks the signed executable before each launch.
A per-link Unix socket exposes filtered inventory, journal reads, typed
operations and delegated service streams. Each call checks the active grant.
The CLI socket and its terminal descriptors remain separate. Both processes
run as the same OS user. Install an agent only if you trust it with that account.
