<h1 align="center">
  <img src="assets/kapsulate-pod.svg" width="72" height="72" alt=""><br>
  Kapsulate
</h1>

<p align="center">
  <strong>Run coding agents in isolated Linux virtual machines on your own hardware.</strong>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#documentation">Docs</a> ·
  <a href="https://github.com/PRDeving/kapsulate/releases">Releases</a> ·
  <a href="CONTRIBUTING.md">Contribute</a>
</p>

One host can run multiple QEMU/KVM nodes without a Kapsulate Cloud account.
Each node has its own disk, agent profiles, terminals, Docker containers and
task board.

![The Kapsulate command-line client talks to the host daemon over a Unix socket. The daemon manages two separate virtual machines.](assets/architecture.svg)

## Quickstart

Run as a regular user on **Linux x86-64** with [KVM access](kapsulate-cli/README.md#prepare-the-host),
Bash and wget. The installer includes the [agent skill](kapsulate-cli/README.md#agent-skills)
by default.

```bash
wget -qO- https://github.com/PRDeving/kapsulate/releases/latest/download/install.sh | bash
export PATH="$HOME/.local/bin:$PATH"
kapsulate node create
kapsulate node list
```

Kapsulate downloads and verifies the runtime image on first use.

1. **On the host**, run `kapsulate node ssh UUID` with the ID from `node list`.
2. **Inside the VM**, clone your repository into `/project` and
   [sign in to Codex](runtime/docs/operations.md#answer-unblock-and-retry) or
   [configure Claude Code](runtime/docs/operations.md#classifier-runner-and-model).
3. **Back on the host**, send a task to the same node.

```bash
kapsulate node send UUID "Find gaps in test coverage"
```

Use the receipt to [follow the task](runtime/docs/operations.md#3-trace-a-ticket-to-its-terminal).
For code changes, the [default workflow](runtime/docs/default-workflow.md#lifecycle-of-an-initiative)
can publish draft pull requests once all units pass verification.

![The workflow plans the request, develops and reviews each unit, then verifies it. Changes go back to development. Approved units proceed to draft pull requests.](assets/workflow.svg)

## Documentation

| Topic | Guides |
| --- | --- |
| Getting started | [Installation](kapsulate-cli/README.md#installation) · [Agent skill](skills/kapsulate/SKILL.md) · [Private and shared projects](kapsulate-cli/README.md#work-with-a-local-project) |
| Managing nodes | [CLI](kapsulate-cli/README.md) · [Networking](kapsulate-cli/README.md#forward-tcp-ports) · [Sleep and wake](kapsulate-cli/README.md#idle-shutdown) · [Troubleshooting](runtime/docs/operations.md#troubleshoot-a-node) |
| Running agents | [Workflows](runtime/docs/workflow.md) · [GitHub publishing](runtime/docs/operations.md#github-and-publishing) · [Task tracking](skills/kapsulate/references/tasks.md) |
| Architecture | [Host daemon](kapsulated/README.md) · [Runtime](runtime/README.md) · [Node protocol](protocol/README.md) · [Cloud host permissions](kapsulated/byod.md) |

[MIT License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [Security policy](SECURITY.md)
