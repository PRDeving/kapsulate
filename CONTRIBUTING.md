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

## Test a node

For changes to boot, networking, disks, guest code or bundled workflows,
use a disposable node on an x86-64 Linux host with KVM and the
[image build tools](runtime/README.md#local-build). Follow the
[VM test sequence](README.md#tests-and-releases). A shared folder gives
the guest write access to host files. Use a disposable directory.

## Open a pull request

Describe the user-visible change, how to reproduce it and which tests you
ran. List any skipped checks. Keep credentials, VM disks and local state
out of commits and logs. CI runs the host, runtime and KVM checks.

Changes to the shipped VM need a fresh `runtimeVersion` in
`kapsulated/provider/qemu/image.go`. Coordinate that version with the
maintainer. GitHub Actions creates [releases](runtime/README.md#distribution)
and verifies the image before publishing the host binaries.
