<h1 align="center">
  <img src="assets/kapsulate-pod.svg" width="72" height="72" alt=""><br>
  Kapsulate
</h1>

<p align="center">
  <strong>Self-hosted infrastructure for autonomous AI agents</strong>
</p>

<p align="center">
  <a href="#features">Features</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#customize-your-runtime">Customize</a> ·
  <a href="docs/security.md">Security</a> ·
  <a href="#documentation">Docs</a> ·
  <a href="https://github.com/PRDeving/kapsulate/releases">Releases</a>
</p>

Run agents in isolated Linux VMs on your own hardware. Define what they
watch for, how they work together and when to ask for your input.
Kapsulate can run the entire workflow unattended, even after you disconnect.

## Features

- **[Isolated nodes](docs/security.md#what-can-a-task-reach)** · Each VM has a private disk. You control file sharing and internet access.
- **[Custom workflows](runtime/docs/workflow.md#processing-pipelines)** · Run agents and scripts in sequence or in parallel, with checks between steps.
- **[Configurable agents](runtime/docs/workflow.md#agents-skills-and-limits)** · Give each Codex or Claude Code agent its own model, prompt, skills and limits.
- **[Scheduled monitors](runtime/docs/workflow.md#monitors)** · Turn failed builds or blocked work into tasks and alerts automatically.
- **[Automatic sleep and wake](kapsulate-cli/README.md#idle-shutdown)** · Idle nodes release CPU and RAM, then wake for new work or scheduled checks.
- **[Centralized management](kapsulated/byod.md)** · Use the optional Kapsulate Cloud dashboard to manage nodes and track tasks across hosts.

## Customize your runtime

Use the [local CLI](kapsulate-cli/README.md) to configure each node in
[plain English](runtime/docs/runtime.md#active-configuration) or edit its [YAML files](runtime/docs/workflow.md) directly.

```bash
kapsulate node send UUID \
  "Check CI every hour. For each new failure on main, create a task to fix it."
```

With [GitHub configured](runtime/docs/operations.md#github-and-publishing),
the [default coding workflow](runtime/docs/default-workflow.md#lifecycle-of-an-initiative)
can investigate each failure, test a fix and open a draft pull request.

![The default workflow plans the work, develops and reviews each change, then verifies it. Requested changes go back to development before publication.](assets/workflow.svg)

## Quickstart

Run as a regular user on **Linux x86-64** with [KVM access](kapsulate-cli/README.md#prepare-the-host),
Bash and wget. No Kapsulate Cloud account required.

New nodes have a private disk and outbound Internet access. Agents share
credentials inside the VM. [Review permissions](docs/security.md) before
sharing a host folder, adding credentials or linking Cloud.

```bash
wget -qO- https://github.com/PRDeving/kapsulate/releases/latest/download/install.sh | bash
export PATH="$HOME/.local/bin:$PATH"
kapsulate node create
kapsulate node list
```

1. **On the host**, run `kapsulate node ssh UUID` with the ID from `node list`.
2. **Inside the VM**, clone your repository into `/project`,
   [sign in to your runner](runtime/docs/operations.md#answer-unblock-and-retry)
   and [configure GitHub](runtime/docs/operations.md#github-and-publishing) for publishing.
3. **Back on the host**, run `kapsulate node send UUID "Your request"`.
   Keep the receipt to [track the task](runtime/docs/operations.md#3-trace-a-ticket-to-its-terminal) later.

## Documentation

- **Setup** · [Installation](kapsulate-cli/README.md#installation) · [Agent skill](kapsulate-cli/README.md#agent-skills) · [Private and shared projects](kapsulate-cli/README.md#work-with-a-local-project)
- **Operations** · [CLI](kapsulate-cli/README.md) · [Task tracking](skills/kapsulate/references/tasks.md) · [Troubleshooting](runtime/docs/operations.md#troubleshoot-a-node)
- **Architecture** · [Node diagram](assets/architecture.svg) · [Host daemon](kapsulated/README.md) · [Runtime](runtime/README.md) · [Protocol](protocol/README.md) · [Cloud permissions](kapsulated/byod.md)

[Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md) · [MIT License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
