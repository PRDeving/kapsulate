# Kapsulate

Run development agents in local QEMU/KVM virtual machines. Each node has its
own disk, terminals, Docker containers and task board. You can create nodes
and connect over SSH without a Kapsulate Cloud account.

## Your first node

Use Linux x86-64 with KVM access, Bash and wget. Install as a regular user.

```bash
wget -qO- https://github.com/PRDeving/kapsulate/releases/latest/download/install.sh | bash
export PATH="$HOME/.local/bin:$PATH"
kapsulate host status
kapsulate node create
kapsulate node list
```

The installer checks QEMU and VirtioFS. On APT systems it uses sudo to install
missing packages. Without a systemd user session, replace `| bash` with
`| bash -s -- --standalone`. See the [installation guide](kapsulate-cli/README.md#installation).

The first node downloads and verifies the runtime image. Replace `UUID` with
the identifier printed by the CLI and run `kapsulate node ssh UUID`.
The session starts in `/project`. Sign in to your preferred runner inside
the VM before sending work.

```bash
kapsulate node send UUID "Review the tests in this project"
```

## Agent skill

The installer fetches the latest [Kapsulate skill](skills/kapsulate/SKILL.md)
from this repository's `main` branch using Git. It installs or updates
`~/.agents/skills/kapsulate` and `~/.claude/skills/kapsulate` by default.
The Bash helpers use jq to inspect nodes, delegate work, follow tickets
and diagnose runs.

Use `--skills=agents` or `--skills=claude` for one destination. To skip both
and leave any existing skills in place, run

```bash
wget -qO- https://github.com/PRDeving/kapsulate/releases/latest/download/install.sh | bash -s -- --no-skills
```

Run `kapsulate skills install` again to pull the latest skill without
updating the CLI or restarting the host. Locally edited copies are preserved.
[Installation options](kapsulate-cli/README.md#agent-skills) cover updates
and local customizations.

## Components

| Component | Purpose | Location |
| --- | --- | --- |
| [kapsulate-cli](kapsulate-cli/README.md) | `kapsulate` command-line client | Host |
| [kapsulated](kapsulated/README.md) | VM lifecycle, disks, networking and power | Host |
| [runtime](runtime/README.md) | Debian, Docker Compose, Herdr, Beads and workflows | Each VM |

Each node opens a management connection and one connection per
[TCP tunnel](kapsulate-cli/README.md#forward-tcp-ports). The [protocol](protocol/README.md)
defines enrollment, telemetry, events and commands.

## Inside a node

The [runtime](runtime/docs/runtime.md) dispatches work. Beads tracks tasks,
Herdr manages terminals and SQLite records attempts and event delivery.
Follow an [initiative](runtime/docs/default-workflow.md#lifecycle-of-an-initiative)
from request to commits, pull requests and cleanup. For stalled tasks see
[troubleshooting](runtime/docs/operations.md#troubleshoot-a-node).

## Build and install the host

With Go 1.23 or later, `make build` creates `build/kapsulate` and
`build/kapsulated`. Use `make cli` or `make daemon` to build them individually.
Both share a [local protocol](internal/local) and [service management](internal/service).

`make install` builds and installs both executables. After building, you can
also run `./install.sh --local build/kapsulate`.

## Local development

To use a checkout without a release, prepare the [host](kapsulate-cli/README.md#prepare-the-host)
and [image build tools](runtime/README.md#local-build). From the repository
root, run these commands as a regular user.

```bash
./install.sh --check
make -C runtime image
make install
export PATH="$HOME/.local/bin:$PATH"
kapsulate host status
kapsulate node create --image "$PWD/runtime/build/runtime-linux-amd64.qcow2"
kapsulate node list
kapsulate node status UUID
kapsulate node ssh UUID
```

The default node has a private disk. Add `--fs PATH` only to share a directory
with **write access to host files**. Nodes start with fresh agent profiles.
Authenticate Codex, Claude or Git inside each node as needed.

After [ten idle minutes](kapsulate-cli/README.md#idle-shutdown) private nodes
hibernate and shared nodes shut down. Work, scheduled checks and retries
can wake them. A manual stop requires a manual start.

Internet access is enabled by default. Use `kapsulate node create --internet off`
or [change access live](kapsulate-cli/README.md#control-internet-access).
[Discover services](kapsulate-cli/README.md#discover-tcp-services) with
`kapsulate node services UUID` and open a tunnel with `kapsulate node forward UUID 3000`.

## Connect to Kapsulate Cloud

[Registration](kapsulated/byod.md) is optional. Running `kapsulate host register`,
installing the proprietary agent and approving the code grants an operator access to **all current and future
nodes on this host**, including task and notification history. Withdraw access
with `kapsulate host unregister`.

## Tests and releases

```bash
make test
go test -race ./...
python3 -m pip install PyYAML jsonschema -r runtime/app/telemetry-requirements.txt
make -C runtime test
```

After building both binaries and the runtime image, run integration checks
in disposable VMs.

```bash
tests/smoke-runtime
tests/smoke-power
export KAPSULATE_TEST_IMAGE="$PWD/runtime/build/runtime-linux-amd64.qcow2"
tests/smoke-go
```

[CI](.github/workflows/checks.yml) tests the host, runtime and KVM integration.
[GitHub Actions](.github/workflows/release.yml) verifies the [runtime image](runtime/README.md#distribution)
before [publishing host assets](kapsulate-cli/README.md#distribution).

## Contributing

See the [contribution guide](CONTRIBUTING.md) for development and pull
requests. Follow the [security policy](SECURITY.md) for private reports.

## License

Kapsulate is distributed under the [MIT License](LICENSE). Third-party tools
in the image retain their own licenses. See [third-party notices](THIRD_PARTY_NOTICES.md)
and the `licenses.tar.gz` archive in the host release.
