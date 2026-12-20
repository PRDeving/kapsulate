# Kapsulate CLI

`kapsulate` sends commands to the [local daemon](../kapsulated/README.md)
through a private Unix socket. Both executables run outside the checkout
without Python on the host. The [runtime image](../runtime/README.md)
contains the guest tools and workflow.

## Prepare the host

Run the installer as a regular user on Linux x86-64. Building from source
requires Go 1.23 or later. To check a checkout without installing anything, run

```bash
./install.sh --check
# On hosts without a systemd user session
./install.sh --check --standalone
```

On APT systems the installer uses `sudo apt-get` for missing packages.
It checks QEMU, qemu-img, genisoimage or mkisofs, OpenSSH, virtiofsd with
UID/GID translation, certificates and installation tools. With another
package manager, install the reported equivalents. APT additions remain
installed if later steps fail.

The installer tries a paused diskless QEMU machine with KVM and user networking
before replacing binaries. Enable virtualization, check that `/dev/kvm` exists
and grant your session read and write access. Sign in again after group
changes. Shared folders also require user namespaces.

## Installation

From a public GitHub release, use Bash and wget as your regular user.

```bash
wget -qO- https://github.com/PRDeving/kapsulate/releases/latest/download/install.sh | bash
```

The [installer](../install.sh) downloads both executables and `SHA256SUMS`
from the same release. It checks both before installing into `~/.local/bin`.
These checks depend on trust in the download server. The local
`.kapsulate.sha256` detects changed or unrelated binaries during updates.

Run `export PATH="$HOME/.local/bin:$PATH"` if needed. To change the destination,
export an absolute `KAPSULATE_INSTALL_DIR` before installation. By default
the installer creates, enables and starts the `kapsulate-host.service` user unit.

### Agent skills

On every install, the CLI uses Git to fetch the latest `skills/kapsulate`
directory from `main` at [PRDeving/kapsulate](https://github.com/PRDeving/kapsulate).
Both destinations use the same commit. Git metadata is discarded after the
copy. Skill updates are independent of CLI releases.

This also applies to `--local`, which selects the host binaries only.
The installer checks for Git and jq and includes them in APT setup when
needed. `--check` skips downloads and writes. Use `--no-skills` for offline
local installs or to skip both skill dependencies.

| Installer option | Destination |
| --- | --- |
| `--skills=both` (default) | Both directories below |
| `--skills=agents` | `~/.agents/skills/kapsulate` |
| `--skills=claude` | `~/.claude/skills/kapsulate` |
| `--no-skills` | Skip both and leave existing copies untouched |

For example, to install only the Claude Code skill alongside the host, run

```bash
wget -qO- https://github.com/PRDeving/kapsulate/releases/latest/download/install.sh | bash -s -- --skills=claude
```

Combine the option with `--standalone` or `--local` as needed. From a
checkout, use `make install INSTALL_FLAGS="--standalone --no-skills"` to
skip both skills without systemd.

Run `kapsulate skills install` to install or refresh both copies separately,
or add `agents` or `claude` for one destination. This requires Git and
access to GitHub. It works without a running daemon. A failed download
leaves existing skills intact. Ensure jq is available for the helpers.
For a checkout build set `KAPSULATE_BIN` to the absolute path of
`build/kapsulate`.

Updates replace only unmodified, installer-managed copies. Existing symlinks,
custom directories and locally edited copies are skipped with a warning.
Move a custom copy aside before installing a managed copy in its place.
The two destinations are independent. Uninstalling the host service leaves
the skills in place. If writing the skill fails after host setup, the
host stays installed. Fix the destination and retry the skill command.

### Without systemd

Replace `| bash` with `| bash -s -- --standalone`. The daemon runs in the
background. Use `kapsulate host start` after restarting your computer.

For installation from source, choose one command at the repository root.

```bash
make install
# Without systemd
make install INSTALL_FLAGS=--standalone
```

After `make build` you can use `./install.sh --local build/kapsulate` with
optional `--standalone`. The installer expects `kapsulated` beside the CLI.
Use `make cli` to compile only the client.

Check `kapsulate host status`. Reinstalling at the same path in the same mode
updates both binaries and restarts the daemon. If daemon setup fails, the
installer restores the previous binaries. Run `kapsulate host uninstall`
before changing service path or mode.

## Distribution

The [release workflow](../.github/workflows/release.yml) runs after merging
a PR into `main` that changes production Go code under `kapsulate-cli/`,
`kapsulated/`, `pkg/` or `internal/`, or changes `go.mod`, `go.sum`, the root
Makefile or `install.sh`. Changes limited to `skills/`, documentation or
`*_test.go` files do not trigger a binary release. The workflow checks
[CI](../.github/workflows/checks.yml)
for the final PR commit. Dispatching **Kapsulate release** on `main` runs
the full checks on that revision.

The workflow reads `runtimeVersion` from the QEMU provider and calls
[Runtime image](../runtime/README.md#distribution). After verifying the
image and checksum, it runs `make release` and publishes `install.sh`,
`kapsulate-linux-amd64`, `kapsulated-linux-amd64`, `SHA256SUMS`,
`licenses.tar.gz` and `licenses.tar.gz.sha256` from
`dist/` under `v0.1.N`. N is the release run number, retained on retries.
Private downloads require access. To use a mirror, export `KAPSULATE_RELEASE_URL`
with the HTTPS directory containing the assets before running the installer.

## Work with a local project

Node commands use `$KAPSULATE_HOME/.services/host.sock`. Cloud registration
is optional. Each node starts Herdr and the runtime in `/project`. Creation
and startup wait for signed runtime telemetry. `kapsulate node ssh UUID`
uses a [single-use authorization](../kapsulated/README.md#single-use-ssh-console)
and requires a connected node with an active sample less than 15 seconds old.
Run the command again for another connection.

| Command | Guest `/project` | Address by |
| --- | --- | --- |
| `kapsulate node create` | Empty directory on a new private disk | UUID |
| `kapsulate node create --fs .` | Current host directory | Path or UUID |

Each private creation is independent. Save the UUID. To set a display name
use `kapsulate node create --name "Local API"` or
`kapsulate node create --fs . --name=frontend`. The default is `node-` plus
the first eight UUID characters. Host and node names accept up to 63
characters, starting with a letter, digit or underscore. Subsequent characters
can also include spaces, periods and hyphens. Names appear in inventories
and the dashboard. Commands still use UUIDs or shared paths. Prefix UUID-like
directory names with `./`.

**Guest processes can change or delete files in a shared directory**, including
hidden files, secrets and Git-ignored files. Share only the necessary folder.
It must exist outside the Kapsulate registry and remain at the same path for
future starts. Its capacity comes from the host filesystem. For a private
checkout, connect over SSH, authenticate inside the node and run
`git clone https://github.com/OWNER/REPOSITORY.git .` under `/project`.
[Guest networking](../kapsulated/README.md#networking-and-remote-management)
supports outbound IPv4 including SSH.

QEMU downloads `runtime-v0.5.0` and verifies its SHA-256 from the same
trusted origin. Each node uses its own [overlay](../kapsulated/README.md#disk-overlays)
over a retained read-only base. **Keep bases in place while in use.**
Avoid sharing `~/.local/share/kapsulate/images/` with `--fs`. Set
`KAPSULATE_IMAGES` before service installation to change storage for new
nodes. `KAPSULATE_RUNTIME_URL` selects an HTTPS directory containing both
image assets. HTTP is accepted on `127.0.0.1` and `[::1]` for testing.

For [local development](../runtime/README.md#local-build), `--image PATH`
imports a trusted standalone QCOW2 and calculates its SHA-256. You may then
rebuild or remove the original file.

```bash
kapsulate node create --cpu 4 --ram 8G --storage 64G
```

| Option | Default | Resource |
| --- | --- | --- |
| `--cpu` | 2 | Virtual CPUs |
| `--ram` | 4 GiB | Guest memory |
| `--storage` | 32 GiB | Total virtual disk capacity |

Use positive integers. Bare sizes are GiB. Examples include `3072MiB`, `8G`
and `1T`. Disk capacity must cover the image's virtual size (12 GiB for the
runtime). Settings persist. Repeating `create --fs` on the same path keeps
omitted values and rejects conflicting names or resources.

```bash
kapsulate node create --fs .
kapsulate node ssh .
kapsulate node stop .
kapsulate node start .
kapsulate node send . "Review the project tests"
kapsulate node send . --stdin < request.txt
```

Sign in to Codex or Claude inside each VM before running agents. `send`
creates a task or conversation through the runtime. Herdr launches agents
and work may consume quota. Messages must contain nonblank text without
NUL bytes. The UTF-8 limit is **3 MiB (3,145,728 bytes)** including whitespace
and line breaks. Use `--stdin` for files and long messages.

The host persists commands for running nodes even with gRPC disconnected.
The CLI waits up to two minutes. A timed-out command can still run after
reconnection. Another `send` generates a new UUID.

**`kapsulate node destroy UUID` deletes the node disk, pending events and
host-side event history.** Shared files and guest edits on the host remain.

## Idle shutdown

After ten idle minutes, Kapsulate releases guest CPU and RAM. Private nodes
save their session. Processes and containers resume even with `restart: "no"`.
External connections can expire. Shared nodes shut down and boot again.
Use `always-on` for uninterrupted processes.

```bash
kapsulate node power UUID
kapsulate node power UUID auto --idle 15m
kapsulate node power UUID auto --wake-on-demand off
kapsulate node power UUID auto --wake-on-demand on
kapsulate node power UUID always-on
kapsulate node status UUID --json
```

The minimum idle duration is `1s`. Omitted settings persist. `manual` and
`always-on` disable automation. Switching to either while sleeping cancels
the next wake and retains the saved session for `node start`.

- `sleeping` nodes wake for `send`, SSH, forwarding and new connections to
  forwarded ports when demand wake is enabled (default). Monitors and retries
  still wake them with `--wake-on-demand off`. A host recovering after downtime
  picks up overdue work. Queries leave sleeping nodes asleep.
- `stopped` nodes require an explicit start. `node stop` on a hibernated VM
  briefly resumes it to shut down gracefully. Do this before resizing.
  `node restart` shuts down and starts a fresh session.

SSH and pending commands prevent sleep. Opening, connecting to or sending
traffic through a forward resets the timer. Idle listeners allow sleep.
Without activity reports the host leaves the node running.

## Discover TCP services

```bash
kapsulate node services .
kapsulate node services . --json
```

Use a UUID for a private node. Results include guest port, source, available
name and active forwards. Docker entries include container port, Compose
project and service and available health status. Publish ports with Compose
`ports`. Native `dolt`, `tcp` and unidentified listeners are excluded.
Docker publications remain visible.

The runtime refreshes every five seconds without probing applications.
Queries leave the node asleep and open no tunnels. JSON `null` means missing
or stale inventory (15 seconds or older). `{"entries":[]}` means a valid empty
sample. `truncated: true` indicates more than 128 ports.

## Forward TCP ports

To reach guest port 3000 at `http://127.0.0.1:8080` on the daemon host, use

```bash
kapsulate node forward . 8080:3000 5432
kapsulate node ports .
kapsulate node ports . --json
kapsulate node unforward . 8080
kapsulate node unforward . 5432
```

Specify `local:guest` or a single port for both ends. The application must
accept guest loopback connections. Publish Docker ports inside the VM.
`active` means the tunnel is ready. Reachability is tested on connection.

Forwarding works offline without an SSH session. Listeners persist during
sleep and are reclaimed after daemon restart when free. Existing connections
may drop during hibernation. New connections wait for wake and runtime
readiness. Start the node first if demand wake is off. `unforward` works
during sleep. Explicit stop and restart remove forwards. Multiple openings
roll back together on failure.

Listeners bind only to `127.0.0.1` on the daemon machine, including remote
hosts. Other local processes can reach them. CLI forwards stay local. Each
node supports 16 tunnels and 32 concurrent clients per tunnel. Guest port 22
is reserved for SSH.

## Control internet access

Nodes default to outbound access. Use `kapsulate node create --internet off`
to start offline, optionally with `--fs` or `--image`. The host may still need
to download the image.

```bash
kapsulate node internet .          # Inspect the saved setting
kapsulate node internet . off      # Disable outbound access
kapsulate node internet . on       # Enable outbound access
```

Changes take effect immediately or at next boot and persist. `list` and
`status` show `on` or `off` and a JSON `internet` boolean. Routing may take
a few seconds to recover. Offline nodes retain SSH, messages, tunnels,
telemetry, events and shared files. External services including model APIs
become unreachable. Existing connections may expire.

## Inspect and modify nodes

```bash
kapsulate node list
kapsulate node list --json
kapsulate node status . --json
kapsulate node logs . --tail 50 --follow
kapsulate node restart .
kapsulate node resize . --cpu 4 --ram 8G --storage 64G --restart
```

- `list` reports CPU across assigned vCPUs and used/total RAM and disk in
  MiB. Root usage includes the base and excludes shared directories. A dash
  means unknown. A stopped node can show `0/4096` and `-/32768`. JSON uses
  `usage.ram_mib` and `usage.storage_mib` (nullable) and `resources` for totals.
- `status` includes provisioning, runtime, uptime and sample age. OTLP samples
  arrive every five seconds and expire at 15 seconds. After daemon restart
  wait for a fresh sample. `connected` means verified gRPC. VM `running`
  state is independent. Neither query requires SSH.
- `logs` shows 100 console lines by default, including boot and QEMU errors,
  even after shutdown. Use `--tail N` or `-n N` and `--follow` or `-f`.
  Follow ends on Ctrl+C or file removal.
- `restart` requires confirmed shutdown before restarting. It starts stopped nodes.
- `resize` keeps omitted values and leaves stopped nodes stopped. Running
  nodes require `--restart`. **Disks can only grow.** Debian expands the
  filesystem on next boot. Shared directory capacity remains host-controlled.

## Optional Kapsulate Cloud registration

Use `kapsulate host register [--accept-agent] [--name NAME] [--no-browser]`.
The optional proprietary agent requires explicit consent. Use `--accept-agent` only after reviewing its access.
Compare the browser and terminal codes before approval within five minutes.
Open the link manually over SSH. The default alias looks like `host-1234abcd`.

Operators can see and control all current and future nodes, including service
tunnels. Run `kapsulate host unregister` to withdraw access without stopping
VMs. Read the [registration guide](../kapsulated/byod.md) before linking.

## Stop and uninstall

Check `kapsulate host status` when a command fails. Errors go to stderr with
a nonzero exit code. Run `install.sh` for a missing service.

```bash
kapsulate host stop
kapsulate host start
kapsulate host uninstall
```

Running nodes queue [events](../runtime/README.md#event-delivery) on disk
while the daemon is stopped. Reconnection delivers ordered batches. Metrics
resume with the next sample. Console logs persist. Local mode works without
Cloud. To power off a VM first, run `kapsulate node stop UUID`.

Uninstall removes the service and preserves binaries, registry, pairing
and disks. State defaults to `~/.kapsulate`. Set `KAPSULATE_HOME` and
`KAPSULATE_IMAGES` before installing and use the same state directory from
the CLI. See `journalctl --user -u kapsulate-host` or standalone logs in
`$KAPSULATE_HOME/.services/`.

## Verification

`make test` builds both binaries, runs Go tests and exercises installation,
corrupted downloads, updates and daemon restart with an empty PATH.
Set `KAPSULATE_TEST_IMAGE` to an absolute path for KVM tests.
`tests/smoke-private empty` checks standalone boot and one-use SSH keys.
`tests/smoke-go` checks VirtioFS, SSH, sending with the runtime paused,
persistence and destruction with a minimal daemon PATH.
`KAPSULATE_TEST_EGRESS=1 tests/smoke-go` adds HTTPS and unauthenticated
GitHub SSH connectivity checks.
