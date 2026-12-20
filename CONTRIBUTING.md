# Contributing to Kapsulate

Kapsulate runs locally without a hosted account. Start with the
[architecture and first node](README.md) and the guide for the
[CLI](kapsulate-cli/README.md), [daemon](kapsulated/README.md),
[runtime](runtime/README.md) or [protocol](protocol/README.md).

Use English for code, documentation, issues, commit messages and pull
requests. For security concerns, follow [SECURITY.md](SECURITY.md).

## Develop locally

Fork the repository, clone your fork and create a topic branch from
`main`. Use Go 1.23 or later, Make, Bash, Python 3.11 or later with venv,
Git and a C compiler for the race detector. On Linux, run these commands
from the repository root.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install PyYAML jsonschema -r runtime/app/telemetry-requirements.txt
make test
go test -race ./...
make -C runtime test
```

Add a regression test for bug fixes. Format changed Go files with `gofmt`.
For protocol changes, regenerate the bindings with [protocol/generate](protocol/generate).
For bundled tools, update the version pins, [notices](THIRD_PARTY_NOTICES.md)
and upstream license files together. Run `make release` to check packaging.

## Build from source

Follow the [host setup](kapsulate-cli/README.md#prepare-the-host) and
[image build guide](runtime/README.md#local-build). From the repository
root, run as a regular user.

```bash
./install.sh --check
make -C runtime image
make install
export PATH="$HOME/.local/bin:$PATH"
kapsulate host status
kapsulate node create --image "$PWD/runtime/build/runtime-linux-amd64.qcow2"
kapsulate node list
```

Use the printed node ID for `kapsulate node status UUID` and
`kapsulate node ssh UUID`. To build without installing, run `make build`
for both host binaries or `make cli` and `make daemon` individually.
The [installer](kapsulate-cli/README.md#without-systemd) also accepts
`./install.sh --local build/kapsulate`.

## Test a node

For changes to boot, networking, disks, guest code or bundled workflows,
use disposable nodes on an x86-64 Linux host with KVM. A shared folder
gives the guest write access to host files. Use a disposable directory.
After building the host binaries and runtime image, run

```bash
tests/smoke-runtime
tests/smoke-power
export KAPSULATE_TEST_IMAGE="$PWD/runtime/build/runtime-linux-amd64.qcow2"
tests/smoke-go
```

[CI](.github/workflows/checks.yml) tests the host, runtime and KVM integration.
The [release workflow](.github/workflows/release.yml) verifies the
[runtime image](runtime/README.md#distribution) before
[publishing host assets](kapsulate-cli/README.md#distribution).

## Open a pull request

Describe the user-visible change, how to reproduce it and which tests you
ran. List any skipped checks. Keep credentials, VM disks and local state
out of commits and logs. CI runs the host, runtime and KVM checks.

Changes to the shipped VM need a fresh `runtimeVersion` in
`kapsulated/provider/qemu/image.go`. Coordinate that version with the
maintainer. GitHub Actions creates [releases](runtime/README.md#distribution)
and verifies the image before publishing the host binaries.
