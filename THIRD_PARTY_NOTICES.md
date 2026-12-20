# Third-party notices

The [MIT license](LICENSE) covers Kapsulate. Each third-party component
retains its own terms. The host release includes `licenses.tar.gz` and
its SHA-256 checksum. In a node, start at `/opt/kapsulate/THIRD_PARTY_NOTICES.md`.

## CLI and daemon

The archive contains Go's license, patent grant and compiler version in
`licenses/go/`. Subdirectories named for the linked modules and versions
contain their license files and accompanying notices. These cover bbolt,
OTLP, gRPC, gRPC-Gateway, the Go network, system and text packages, Google
API and RPC bindings, YAML v3 and Protocol Buffers. See [go.mod](go.mod) for the
module pins. Run `make release` to collect the notices from the build inputs.

## Node tools

The following files are included in both the archive and the VM under
`licenses/runtime/`. Versions come from [the tool manifest](runtime/app/versions.json)
and [the image builder](runtime/vm/build-guest).

| Component | Upstream | Terms and notices |
| --- | --- | --- |
| Beads | [v1.4.0](https://github.com/gastownhall/beads/tree/v1.4.0) | [MIT](licenses/runtime/beads/LICENSE), [third-party licenses](licenses/runtime/beads/THIRD_PARTY_LICENSES) |
| Dolt | [v2.6.0](https://github.com/dolthub/dolt/tree/v2.6.0) | [Apache 2.0](licenses/runtime/dolt/LICENSE) |
| Herdr Core | [v0.1.23](https://github.com/herdrdev/herdr-core/tree/v0.1.23) | [Apache 2.0](licenses/runtime/herdr-core/LICENSE) |
| GitHub CLI | [v2.102.0](https://github.com/cli/cli/tree/v2.102.0) | [MIT](licenses/runtime/gh/LICENSE) |
| Node.js | [v22.16.0](https://nodejs.org/dist/v22.16.0/) | [Node.js and bundled libraries](licenses/runtime/node/LICENSE) |
| Codex | [0.177.4](https://github.com/openai/codex/tree/rust-v0.177.4) | [Apache 2.0](licenses/runtime/codex/LICENSE), [NOTICE](licenses/runtime/codex/NOTICE) |
| Claude Code | [2.1.346](https://www.npmjs.com/package/@anthropic-ai/claude-code/v/2.1.346) | [Anthropic notice](licenses/runtime/claude-code/LICENSE.md), [applicable agreements](https://code.claude.com/docs/en/legal-and-compliance) |

Claude Code is proprietary. The image installs the upstream package unchanged.
Sign in directly with the provider inside the VM using your own account.
Kapsulate does not supply a subscription or broker usage. The provider's
terms apply to use and redistribution, including preinstallation.

## Debian and package inventories

The node uses [Debian 13 generic amd64](https://cloud.debian.org/images/cloud/trixie/20261217-2695/).
Debian package notices, including those for Linux, Docker, Compose, Buildx,
Python, Git and OpenSSH, are in `/usr/share/doc/<package>/copyright`.
Shared license texts are in `/usr/share/common-licenses/`.

The VM records binary package names, versions, source package names and
source versions in `/opt/kapsulate/licenses/runtime/debian-packages.tsv`.
Use the last two columns to locate the corresponding sources at
[Debian Sources](https://sources.debian.org/) or in the
[Debian snapshot archive](https://snapshot.debian.org/). With the source
indexes enabled, use `apt-get source PACKAGE=VERSION` for current versions.

The VM lists its Python environment in `licenses/runtime/telemetry-packages.txt`
under `/opt/kapsulate`. Package metadata and licenses are in
`/opt/kapsulate/telemetry/lib/python*/site-packages/*.dist-info/`.
Global npm packages retain their upstream files in `/usr/local/lib/node_modules/`.
