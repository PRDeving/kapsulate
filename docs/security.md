# Security model and permissions

[Quickstart](../README.md#quickstart) · [Check access](#check-and-revoke-access) · [Report a vulnerability](../SECURITY.md#reporting-a-vulnerability)

**The virtual machine is the isolation boundary.** A new node has a private
disk, a fresh agent profile and outbound Internet access. Agents in the same
node share a Linux account. Use separate nodes for projects that should
never share credentials, and keep the host account under your control.

This guide covers the QEMU/KVM provider and bundled runtime in this checkout.
Custom images, workflows and services can change guest behavior.

## What can a task reach?

| Resource | Default access and what changes it |
| --- | --- |
| Host files | A private node starts with an empty `/project`. [`--fs PATH`](#files-and-disks) lets the guest read, change and delete host files in the share. |
| Other nodes | Each VM has its own writable disk. Shared files, accounts or services can connect projects across nodes. |
| Internet | Public IPv4 destinations are reachable. [`--internet off`](#network-and-services) disconnects the guest Internet interface. |
| Credentials | Node creation does not copy your Git, SSH or model logins. Agents can use credentials you put in the VM, a share or a prompt. |
| Services | No permanent SSH listener or automatic port forwarding. You can [open local access](#ssh-and-forwarding). A linked operator can expose eligible services remotely. |
| Cloud | Local use requires no registration. [Linking a host](#optional-cloud-access) grants control of **every current and future node** on that host. |

For a first project, clone into the VM, use credentials scoped to that
repository and review the draft pull request before merging. For code you
do not trust, start with a disposable node, no credentials and no shares.

## The host

### Installation and updates

- The [installer](../install.sh) runs as your Linux user. On APT systems it
  uses `sudo` to install missing packages. It installs the CLI and daemon
  under `~/.local/bin` by default and starts a user service or standalone daemon.
- The release installer checks both binaries against `SHA256SUMS`. The
  [image loader](../kapsulated/provider/qemu/image.go) checks the runtime
  image against its SHA-256 digest and verifies cached bases. Runtime
  downloads require HTTPS except for local loopback. The files and
  checksums come from the same source. You still trust the download origin,
  the installer itself and any custom `--image` you supply.
- The [host skill](../kapsulate-cli/README.md#agent-skills) comes from the
  public repository's `main` branch independently of the binary release.
  Its helpers run on the **host** with the invoking user's permissions and
  can operate the local CLI. Review them as host code. Use `--no-skills`
  to skip installation or updates. Existing copies remain.

### CLI and daemon

The [CLI](../kapsulate-cli/README.md) sends validated operations through
`$KAPSULATE_HOME/.services/host.sock`. The [local interface](../internal/local/local.go)
checks that the directory belongs to the calling user and denies group or
other access. The daemon has no TCP command listener.

[The daemon](../kapsulated/README.md#service-and-commands) runs as the host
user and controls VM disks, processes, networking, consoles and deletion.
Treat processes running as that user, host administrators and anyone with
access to the VM files as trusted. The host can inspect or change a node
even when the guest has no shared directory.

### Files and disks

[QEMU with KVM](../kapsulated/provider/qemu/qemu.go) runs each node in its own
VM. A read-only base image can serve several nodes. Changes go to a separate
[QCOW2 overlay](../kapsulated/README.md#disk-overlays) per node. The provider
checks the base digest, permissions and overlay before boot. Keep Linux,
QEMU and the host tools patched. See [QEMU's security model](https://www.qemu.org/docs/master/system/security.html).

With `--fs PATH`, [VirtioFS](../kapsulated/provider/qemu/virtiofs.go) mounts
the selected directory at `/project`. The host checks the canonical path,
runs the file server in a namespace and maps guest writes to the host user.
**Edits and deletions affect the original files**, including hidden and
Git-ignored files. Destroying a node cannot undo them.

Share a dedicated checkout. Keep home directories, credential files, Docker
sockets, Kapsulate state and image storage outside the share. Review changed
scripts and configuration before executing them on the host.

## Inside a node

The [guest account](../runtime/docs/runtime.md#environment-and-permissions)
has passwordless sudo and [Docker access](https://docs.docker.com/engine/install/linux-postinstall/)
inside the VM. Treat code running under this account as capable of controlling
the entire guest. Separate terminals, Git worktrees and agent roles all share
this trust boundary.

### What each role can do

| Component | Permissions and limits |
| --- | --- |
| [Runtime](../runtime/docs/runtime.md#responsibilities), Beads and Herdr | Schedule work, record tasks and results, and run commands in guest terminals. The node channel has no general host shell. |
| [Classifier](../runtime/app/runtime/classifier.md) | Routes a request to the project workflow, an operation, a configuration change or a question. It has no direct execution step. |
| [Ticket assistant](../runtime/docs/runtime.md#ticket-conversations) | Proposes changes to tickets, including deletion. The engine checks IDs, permissions, ownership and revisions before applying actions. |
| [Operations agent](../runtime/app/runtime/operations.md) | Runs one-off commands on project services or the task board. Its instructions define scope. It shares the guest account. |
| [Workflow specialist](../runtime/docs/runtime.md#active-configuration) | Changes workflow steps, agents and scheduled monitors by prompt. The loader validates configuration. Valid automation can still run powerful commands later. |
| [Workflow agents and scripts](../runtime/docs/workflow.md#processing-pipelines) | Read and change code, run tools and use guest credentials. A reviewer role alone does not enforce read-only access. |
| [Monitors](../runtime/docs/workflow.md#monitors) | Run scheduled scripts or agents, send notifications and create tasks. A dry run skips outcome delivery and state updates. Its scripts and agents still execute and can have external effects. |

The [worker](../runtime/app/runtime/worker.py) checks its Herdr terminal
identity and validates structured results. For the classifier and ticket
assistant it runs outside the checkout and requests a read-only sandbox
from Codex or disables Claude's built-in tools. For other agent roles it
requests automatic approvals from Codex or automatic permission mode from
Claude Code. Runner policies still apply. Workflow scripts run directly
under the guest account.

Scheduled monitors can wake a sleeping VM. Timeouts, concurrency limits and
pauses control scheduling. They cannot undo file writes, API calls or charges.
Treat repository instructions, dependencies, logs and externally supplied
prompts as potentially untrusted. Review automation changes as executable code.

### Publishing and credentials

The [default workflow](../runtime/docs/default-workflow.md#publication-and-cleanup)
checks approvals and commit identities, pushes the verified commits without
force and opens draft pull requests. It leaves merging to GitHub. These checks
apply to the bundled publishing step. Other scripts or agents can use whatever
rights the guest credentials grant.

Use repository-scoped credentials, branch protection and independent review.
Keep production secrets out of the node. To try the default workflow without
its publishing step, run `kapsulate-runtime pause --hook publish` **inside
the VM** before submitting work. For read-only jobs, give the VM only
read credentials and enforce permissions on the remote repository.

## Network and services

The provider gives each VM a restricted management interface and a separate
Internet interface. The [host filter](../kapsulated/provider/qemu/network.go)
runs outside the guest. Startup fails if the host cannot install and
[lock the filter](https://docs.kernel.org/networking/filter.html).

- **Internet on** allows outbound connections to public IPv4 addresses.
  The filter blocks private, loopback, link-local, metadata, multicast and
  other special-use destinations, plus directly connected host subnets
  detected at startup. The virtual DNS resolver accepts TCP and UDP on port
  53. IPv6 is disabled. Restart the node after changing VPNs or networks.
- **Internet off** disconnects that interface. Remote model APIs and Git
  servers become unreachable from the guest. The host can still download
  the image. Management, SSH, mounted files, forwarded services and event
  delivery, including replication on a linked host, remain available.

Filtering works by address. It does not check domains, inspect content or
prevent uploads to public destinations. Self-hosting the runtime still allows
a runner to send prompts, code and tool output to its model provider.

### Host and node authentication

The [management interface](../kapsulated/provider/qemu/channel.go) routes
the guest to its own channel socket. The guest cannot select another node's
socket or use the host CLI through that interface.

1. The host provisions a dedicated identity, its public certificate and a
   five-minute invitation. The [guest](../runtime/README.md#first-boot-registration)
   generates its own key. Enrollment binds that public key to the node UUID.
   A retry after a lost receipt can reuse the same identity.
2. The node opens a mutually authenticated TLS 1.3 connection. The
   [gateway](../pkg/nodegateway/messages.go) checks the expected node, key,
   Ed25519 signatures, timestamps and nonces. The replay cache is in memory.
   The guest verifies signed host commands and receipts.
3. The [protocol](../protocol/README.md) carries commands, events, metrics
   and authorized tunnel streams. A signed receipt confirms delivery.
   It does not certify task completion or code quality. A compromised VM
   can still report false results or expose its own key.

### SSH and forwarding

**SSH.** The stock image has no permanent SSH listener. Each
[`node ssh`](../kapsulated/provider/qemu/ssh.go) requests a short-lived
grant over the management channel and uses fresh keys, strict host key
checking and no SSH agent forwarding. The [guest listener](../runtime/app/ssh_once.py)
closes on the first connection, even if authentication fails. It disables
passwords, root login and SSH forwarding. An authenticated session can outlive
the grant and has guest sudo privileges.

**Application ports.** [Service discovery](../kapsulate-cli/README.md#discover-tcp-services)
reports listeners without opening them. A [local forward](../kapsulated/forwarding.go)
binds to `127.0.0.1` on the host and targets guest loopback. Guest port 22 is
reserved. Other local processes can connect, so keep application authentication
enabled. Listeners can survive sleep and daemon restarts. A CLI forward alone
does not publish the service to Cloud.

## Optional Cloud access

[Host registration](../kapsulated/byod.md) is a host-wide decision. Check
the dashboard origin and compare the terminal and browser codes before
approving. Use a separate, dedicated host if the operator should control only
some projects.

**The local Cloud agent** is a separate proprietary executable. Registration
requires [consent to install it](../kapsulate-cli/README.md#optional-kapsulate-cloud-registration).
The daemon verifies the [dashboard manifest](../kapsulated/manifest.go) against a pinned
key and rejects older or conflicting revisions. It checks the [agent signature](../kapsulated/agent.go)
with a separate key before launch. The agent runs as your **host user**.
The signature authenticates the executable. The agent has the operating
system privileges of that account.

**The remote operator** uses a [separate delegation interface](../kapsulated/delegated_socket.go).
The host checks the active registration and restricts which operations the
interface accepts.

| Through the linked host | Scope |
| --- | --- |
| Read | Node names and IDs, resources, usage, services, task and notification history, including events from before pairing. |
| Control | [Create private nodes](../kapsulated/remote_create.go) with an initial Internet setting, start, stop, restart, resize, change power policy, submit work and **permanently destroy nodes**. |
| Expose services | Forward eligible services from the reported inventory. Remote streams require a [matching delegated listener](../kapsulated/streams.go) for that registration. |
| Local only | Choose a host directory or custom image, change an existing node's Internet setting, request the SSH console or administer the daemon. The [command interface](../kapsulated/lifecycle.go) has no arbitrary host shell or host file browser. |

A remote prompt can still cause an agent to use credentials, spend quota,
change a workflow or edit a writable share. A forwarded application may expose
files or administrative functions. Evaluate the permissions behind each service.

## Where data goes

| Destination | Data to protect |
| --- | --- |
| Guest disk | Checkouts, runner profiles, Beads tickets, SQLite state and [worker files](../runtime/docs/runtime.md#the-worker-and-its-files) including prompts, results and diagnostics. |
| Host | `~/.kapsulate` by default contains disks, keys, seed data, queued commands, console logs and the [event journal](../kapsulated/README.md#metrics-and-event-transport). [Hibernation](../kapsulated/README.md#qemu-hibernation) can save credentials from memory to disk. |
| Model providers, Git and other services | Requests made by guest tools, including any code or data the tools send. Provider permissions and retention policies apply. |
| Linked Cloud account | Inventory and [replicated events](../runtime/README.md#event-delivery) can include task descriptions, acceptance criteria, comments, answers, closing summaries and notifications. The standard journal excludes raw terminal logs. Anything copied into a task, summary or notification may still travel with it. |

A command timeout can leave work queued. Check [task history](../skills/kapsulate/references/tasks.md)
before resending. A second submission has a new ID and may repeat an external action.

Keep secrets out of prompts and tickets. Protect VM storage and backups with
host disk encryption and access controls. The host journal has no automatic
rotation. Stopping a VM or uninstalling the host service preserves disks.
Destroying a node removes its local disk and history. It cannot retract
external copies, shared file edits, published commits or backups.

## Check and revoke access

Run these checks **on the host**. Replace `UUID` with the ID from `node list`.

```bash
kapsulate host status
kapsulate node list
kapsulate node status UUID
kapsulate node internet UUID
kapsulate node ports UUID
```

Look for `Host not linked` if you expect local-only operation. In
[`node status`](../kapsulated/inspect.go), `Mode: empty` means a private
project disk, even after you clone a repository. `Mode: fs` and `Path`
identify a writable host directory. Compare `node ports` with the services
you intended to expose. Redact paths, IDs and service details before
sharing command output.

| Goal | Action and limits |
| --- | --- |
| Block guest Internet access from first boot | `kapsulate node create --internet off` creates a new private node. |
| Disconnect an existing node from the Internet | `kapsulate node internet UUID off`. Verify with `kapsulate node internet UUID`. Management stays available. |
| Close a forward | `kapsulate node unforward UUID 8080` for host port 8080. Recheck `node ports`. |
| End Cloud control | `kapsulate host unregister` withdraws the local grant even offline. Check `host status` and revoke in the dashboard if removal was unconfirmed. Already started work and local forwards can remain. |
| Stop guest execution | `kapsulate node stop UUID` powers down the VM. Verify with `node status`. Stopping the host daemon or pausing dispatch alone can leave work running. |
| Retire a share or exposed credential | Stop the shared node and create a private replacement. Revoke credentials at their issuer, check external activity and review shared files before reuse. |

For a suspected compromise on a linked host, unlink first so the remote
operator cannot restart the node. Preserve evidence privately and follow
the [security policy](../SECURITY.md). Host upgrades leave existing VM disks
intact. Recreate affected nodes from an updated image after backing up trusted data.

## Verify the controls

The repository includes tests for [network filtering](../kapsulated/provider/qemu/network_test.go),
[private and shared nodes](../kapsulated/native_test.go), [gateway authentication](../pkg/nodegateway/channel_test.go),
[single-use SSH](../runtime/tests/test_access.py), [service restrictions](../kapsulated/services_test.go)
and [agent verification and revocation](../kapsulated/agent_test.go).
See [Contributing](../CONTRIBUTING.md#test-a-node) for integration checks with disposable VMs.
