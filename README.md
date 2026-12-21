<h1 align="center">
  <img src="assets/kapsulate-pod.svg" width="72" height="72" alt=""><br>
  Kapsulate
</h1>

<p align="center">
  <strong>Send a prompt. Close your terminal. Come back to a draft pull request.</strong>
</p>

<p align="center">
  <a href="#features">Features</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#customize-your-runtime">Customize</a> ·
  <a href="docs/security.md">Security</a> ·
  <a href="#documentation">Docs</a> ·
  <a href="https://github.com/PRDeving/kapsulate/releases">Releases</a>
</p>

Kapsulate is a self-hosted runtime for autonomous coding agents. Each **node**
is an isolated Linux VM that keeps working after you disconnect.

```bash
kapsulate node send UUID "Add a CSV export endpoint and a download button"
```

[![The default workflow plans the work, develops and reviews each change, then verifies it. Requested changes go back to development before publication.](assets/workflow.svg)](runtime/docs/default-workflow.md#lifecycle-of-an-initiative)

## Features

- **One prompt, multiple repos** · Coordinate [backend and frontend changes](runtime/docs/default-workflow.md#example-with-two-repositories) in a single plan.
- **Parallel development** · Agents work on independent tasks in [separate Git worktrees](runtime/docs/default-workflow.md#development-and-review).
- **Automated review** · Agents fix issues and [test the combined changes](runtime/docs/default-workflow.md#integrated-validation).
- **Mid-task feedback** · [Answer questions](runtime/docs/default-workflow.md#questions-and-investigations) or [request changes](runtime/docs/default-workflow.md#corrections-to-an-active-delivery) without starting over.
- **Draft pull requests** · [Connect GitHub](runtime/docs/operations.md#github-and-publishing) to get a draft when checks pass. You decide what to merge.

## Customize your runtime

Edit a node's YAML files or [send a configuration prompt](runtime/docs/runtime.md#active-configuration).

> Check CI every hour and open a task for each new failure.

| Configure | What you control |
| --- | --- |
| [Workflows](runtime/docs/workflow.md#processing-pipelines) | Steps, scripts, parallel execution and required checks |
| [Monitors](runtime/docs/workflow.md#monitors) | Scheduled checks, notifications and automatic task creation |
| [Agents](runtime/docs/workflow.md#agents-skills-and-limits) | Codex or Claude Code, model, prompt, skills and limits per role |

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
