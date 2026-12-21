# Kapsulate node runtime

Each Debian VM has its own engine. On the host, `kapsulated` manages VM
lifecycle, disks, networking and power. Inside the VM, `kapsulate-runtime`
decides what runs. Accepted work can continue through a host disconnection
as long as required services such as model providers and Git remain available.

See the [workflow contract](workflow.md), [example initiative](default-workflow.md#lifecycle-of-an-initiative)
and [troubleshooting guide](operations.md#troubleshoot-a-node).

## Responsibilities

One engine manages one active workflow and any number of [monitors](workflow.md#monitors).
Beads owns tasks, dependencies, assignments, questions and results. The daemon
turns changes into events, evaluates rules and claims work. Herdr runs agents.
Users and agents share the editable workflow and can use `bd` in any terminal.

Beads limits titles to 500 UTF-8 bytes. The runtime and default workflow
shorten long titles and retain full text in descriptions. When someone answers
a shortened question, the agent receives the original question and the answer.

The [six system hooks](../app/runtime/engine.yaml) classify requests, configure
automation and handle operations. The active workflow defines project stages,
repository selection, Git actions and review criteria. The engine can run
with zero, one or multiple repositories.

```mermaid
flowchart TD
    accTitle: Node dispatch
    accDescr: Beads supplies tasks to the engine. Internal transitions run directly. Herdr workers execute scripts and agents before the engine applies outcomes.
    A[Beads] --> B[Engine]
    M[Monitor schedules] --> B
    B --> C[Internal transition] --> A
    B --> D[Herdr worker] --> E[Script or agent]
    E --> F[Validate result and apply outcomes] --> A
```

`intake` adds a label in the daemon. `develop` runs `worktree.py` and
`developer` in a worker. The `blocked-tasks` monitor uses a worker for
`collect.py` and `prepare-tasks.py` even though neither needs a model.

## Known limitations

- The VM is the trust boundary. Agents share an account, Docker and profiles.
  A writable `--fs` mount lets them modify files on the host.
- The [message limit](#message-size) is separate from the model's context window.
- A single dispatcher calls `bd` and `hc` synchronously. Reading a large
  unarchived history in `Store.runs()` can slow dispatch.
- Reload preserves rules in memory on failure. Files on disk can still change
  in-flight work. Pausing leaves existing work running. Draining may start retries.
- External writes can precede their local record. Inspect effects before a retry.
- A pipeline quota error can surface as `process_error` without pausing a runner.
  Valid JSON and a matching commit alone cannot establish that tests ran.
- Idle listeners allow sleep. Nodes using `--fs` lose memory state on shutdown.

## Startup and storage

### First boot

Each node has a writable overlay on a read-only Debian 13 QCOW2 base.
A new image affects newly created nodes. Existing disks retain their software.

The cloud-init ISO provides the UUID, `kapsulate-<UUID>` hostname, network,
`kapsulate` account and four files under `/etc/kapsulate/`. These are
`project-mode`, `channel.json`, `host.crt` and `enroll.token`.

Private mode (`empty`) starts with an empty `/project` on the VM disk.
Shared mode (`fs`) mounts the specified host directory read-write with
VirtioFS and `nosuid,nodev`. The provider maps the host user to guest UID
2000. Profiles, Beads and `/data` stay inside the VM in either mode.

```mermaid
flowchart TD
    accTitle: Independent startup paths
    accDescr: Setup prepares the project. The runtime starts locally while enrollment establishes host connectivity.
    A[cloud-init and Docker] --> B[kapsulate-setup]
    B --> C[kapsulate.service]
    C --> D[Dolt and Herdr] --> E[Supervisor and daemon]
    B --> F[kapsulate-enroll] --> G[kapsulate-channel]
```

| Unit | Behavior |
| --- | --- |
| [kapsulate-setup](../vm/kapsulate-setup.service) | Runs [setup](../vm/setup) once while `activated` is absent. Prepares the project and editable templates. |
| [kapsulate](../vm/kapsulate.service) | Requires Docker and the project mount. Runs [entrypoint.py](../app/entrypoint.py) on each boot. |
| [kapsulate-enroll](../vm/kapsulate-enroll.service) | Registers an invited node without an `enrolled` marker. Retries after three seconds. |
| [kapsulate-channel](../vm/kapsulate-channel.service) | Starts the gRPC client as `kapsulate` after setup and enrollment. |

`activated` records completed setup. `enrolled` records confirmed identity.
Check workflow validity separately.

### Environment and permissions

The entrypoint prepares directories as root and switches to `kapsulate` via
`runuser` and [kapsulate-shell](../app/kapsulate-shell). Existing Beads metadata
triggers `bd dolt start`. First boot runs `bd init` in server mode with a
hostname-derived prefix and no Git hooks. Then `hc server start` and
`kapsulate-runtime _supervise` start Herdr and the supervisor. The daemon
enables the Beads journal and registers `question`.

[session-env](../app/session-env) restores system tools while preserving user
paths. Shells move from home to `/project` and respect explicit worktree paths.

| Variables | Values in order |
| --- | --- |
| `HOME`, `KAPSULATE_CWD` | `/home/kapsulate`, `/project` |
| `CODEX_HOME`, `CLAUDE_CONFIG_DIR` | `/data/agents/codex`, `/data/agents/claude`, linked from home when absent |
| `BEADS_DIR`, `HC_SESSION` | `/data/beads`, `kapsulate` |
| `XDG_STATE_HOME`, `XDG_CONFIG_HOME` | `/data/herdr/state`, `/data/herdr/config` |
| `XDG_RUNTIME_DIR`, `BASH_ENV` | `/run/kapsulate/user`, `/etc/kapsulate/session-env` |
| `BD_NON_INTERACTIVE`, `GH_PROMPT_DISABLED`, `GIT_TERMINAL_PROMPT` | `1`, `1`, `0` |

The account has Docker and passwordless sudo inside the VM. Use trusted
scripts. The entrypoint removes provider variables and keys listed in
`initialize()`. Authenticate [GitHub](operations.md#github-and-publishing)
and model runners inside the node.

### Supervisor and daemon

[service.py](../app/runtime/service.py) implements the client, `_supervise`,
`_daemon` and independent `_worker` processes. Clients send one JSON line per
Unix socket request. For example, `{"command":"status"}` returns `response`
or `error`. The client timeout is 120 seconds. Under `/run/kapsulate/user/`,
`supervisor.sock` handles process status, start, stop and restart.
`runtime.sock` handles engine commands, stage reservations and idle checks.
Validation, logs and system agent settings can use files directly.

Unexpected daemon exits trigger a restart with at least three seconds between
starts. `restart` sends SIGTERM and replaces the daemon. Herdr terminals can
survive. `stop` drains for up to 100 seconds. Ordinary dispatch stops while
`manage()` still handles existing attempts and due retries. Check `status`
after a timeout. Stopping `kapsulate.service` also stops Herdr and Dolt.
Supervisor failure ends the entrypoint and systemd can restart the whole unit.

### Persistent and temporary data

| Path | Contents |
| --- | --- |
| `/opt/kapsulate/` | Programs, system agents, shared skills, docs and image templates |
| `/data/workflow/`, `/data/monitors/` | Editable copies preserved during setup |
| `/data/beads/` | Dolt-backed tasks and journal shared by repositories |
| `/data/runtime/` | SQLite, system agent settings and attempt directories |
| `/data/agents/`, `/data/herdr/` | Runner profiles, Herdr configuration and state |
| `/home/kapsulate/worktrees/` | Development worktrees |
| `/etc/kapsulate/` | Mode, identity, trust, channel and startup markers |
| `/run/kapsulate/` | Environment and sockets recreated on boot |

[Store](../app/runtime/store.py) opens `/data/runtime/state.sqlite` in WAL
mode. Workers, daemon and channel have separate connections. Beads determines
eligibility. SQLite tracks processing progress.

| Table | Contents |
| --- | --- |
| `settings` | Journal cursor, task views, pauses, monitor clocks, maintenance and recent conversation receipts |
| `runs` | Attempt JSON keyed by run ID, including ownership, stages, model, timing, terminal, outcome and errors |
| `counts` | Per-task counts by global, hook and agent scope |
| `pending` | Event reactions awaiting dispatch |
| `notification_origins` | Deduplication keys for automatic notices |
| `command_inbox` | UUID, state, processing lane and accepted command payloads |
| `event_outbox` | Ordered events awaiting host acknowledgment |

## Work intake

Host messages travel through `kapsulated`, [receive.py](../app/receive.py)
and `kapsulate-runtime send`. Local SSH users can call `send` directly.
Both reach [Engine.send()](../app/runtime/engine.py) over `runtime.sock`.
Messages must contain non-whitespace text without NUL bytes. A receipt
confirms creation or conversation launch. Check the ticket or run for results.

| Example | Effect |
| --- | --- |
| Add CSV export | A new unlabeled task, even without a loaded workflow. The title uses up to 100 characters from the first line. The description retains the message. |
| Add VAT to the criteria for @kapsulate-123 | Resolve the exact ticket ID and launch `ticket-assistant`. Return run ID and tickets. |
| Add this criterion to all frontend tasks | Launch the assistant with group permissions. |
| Review @hook:review and @agent:workflow/reviewer | Validate names and start `workflow-specialist` within that scope. |

[References](../app/runtime/references.py) support `@monitor:name` and agent
scopes `system`, `workflow` and `monitors/NAME`. Mixed ticket and configuration
references, unknown names and ambiguous agents are rejected. Missing capacity
or configuration can also reject conversations without creating a task.

Command UUIDs deduplicate host retries. `prompt --request-id` takes 32 lowercase
hex digits and reuses a stored conversation receipt for matching text.
`send` generates a fresh ID. The Beads ID stays with the task across attempts,
each with its own `run_id`.

### Message size

The limit is **3 MiB (3,145,728 UTF-8 bytes)** including whitespace and line
breaks. For example, Ω takes two bytes. Oversized messages are rejected in
full. JSON wrapping, instructions and added context are outside this count.

Use `kapsulate node send . --stdin < request.txt` to avoid OS argument limits.
The CLI sends a control packet up to 128 KiB and long text in chunks up to
64 KiB. The host reassembles before queuing. The node receiver and engine
enforce the [same limit](../app/runtime/messages.py). The socket allows for
JSON escaping. Workers pass composed prompts on stdin. The engine preserves
text between steps. [Beads](../app/runtime/beads.py) uses stdin or files for
supported long fields. Runner context and output constraints still apply.

### Engine decisions

An unlabeled open task passes through `intake` and `classify`. The classifier
reads the task and prior answers.

| Route | Example and effect |
| --- | --- |
| `workflow` | “Check PRs every hour” configures local automation. |
| `operation` | “Restart the backend” or “Move @kapsulate-123 to blocked” operates on services or the [board](operations.md#one-off-operations). |
| `needs_input` | “Restart the service” with several candidates opens a blocking question, then reclassifies with the answer. |
| `split` | [Independent responsibilities](default-workflow.md#request-classification) receive separate tickets under the request. |
| `use_workflow` | “Add CSV export” releases the task with `action:initialize` for the [workflow](workflow.md#workflow-input). |

Only tickets routed to `use_workflow` require an editable workflow. They wait for an eligible
entry hook. Loading valid rules restarts selection. Monitors and explicitly
labeled tasks can trigger hooks directly.

### System agents

[System configuration](../app/runtime/system_agents.py) initializes
`/data/runtime/<name>.yaml` per agent and rereads `runner` and `model` for new attempts.

| Agent | Default Codex model | Slots | Timeout |
| --- | --- | ---: | --- |
| [task-classifier](../app/runtime/classifier.md) | `gpt-6-luna` | 2 | 5 min |
| [ticket-assistant](../app/runtime/tickets.md) | `gpt-6.2-sol` | 2 | 5 min |
| [operations](../app/runtime/operations.md) | `gpt-6.2-sol` | 1 | 30 min |
| [workflow-specialist](../app/runtime/specialist.md) | `gpt-6.2-sol` | 1 | Inherited |

The specialist works in `/data/workflow` and can manage `/data/monitors`.
The [mention prompt](../app/runtime/specialist-mentions.md) constrains changes
to validated references.

### Ticket conversations

[tickets.py](../app/runtime/tickets.py) captures tickets, revisions and
descendants before calling the model. The engine validates proposed JSON
actions against IDs, permissions, revisions and ownership. Cascade deletion
checks the tree against the Beads preview and fixes the affected IDs.

- Explicit references allow adding text or criteria, commenting, answering,
  closing, reopening, deleting a ticket or tree and leaving a ticket unchanged.
- `create_correction` adds the message under a verified [active unit](default-workflow.md#corrections-to-an-active-delivery)
  when `correct-unit` is available.
- `create_task` and `create_operation` create one unlabeled task with the
  original message and references in metadata for classification.
- Group requests can only append text, criteria or comments.

Before launch the engine writes a `kapsulate-user` comment per validated
ticket. It replies on surviving tickets. Inspect `bd comments ID --json`.
Each comment's `text` contains JSON with `kapsulate: 1`, `run_id`, `kind`,
`reply_to` and `text`. A prompt has null `reply_to`. A reply references the
original comment ID and uses the run ID as author. Failures set `failed: true`
and omit diagnostics. These records do not trigger comment or execution
hooks. An interrupted reply can resume from stored results without repeating
ticket actions.

## Active configuration

Edit files directly or use the [specialist](operations.md#specialist-runner-and-model).
Its image-supplied prompt, management skill and schema let it repair missing
or invalid workflows and restart the daemon from Herdr. Manual launch still
checks capacity and pauses.

Each cycle checks paths and modification times. `reload` forces a check.
A bad reload preserves the last valid rules in memory. `loaded: true` and
`config_error` can coexist. At startup without valid rules, `loaded: false`
disables workflow dispatch. Intake and valid monitors continue. A system
agent configuration error affects admissions needing that agent.

One definition is active. Scripts, prompts and schemas on disk can change.
A running process retains instructions already received. Ordinary delivery
checks the current hook definition. Removed hooks and incompatible contracts
can invalidate attempts. Manual and system runs retain their own definition.
Reload neither replays history nor restores old files.

## From event to reservation

### One engine cycle

The daemon alternates requests with [Engine.tick()](../app/runtime/engine.py)
about a second after the last cycle finishes. Workers run concurrently outside
the dispatcher.

1. Reload changes, refresh agents and inspect terminals with `hc ls --json`.
2. Run `manage()` for active attempts, deliveries, retries and due maintenance.
3. Dispatch due monitors subject to pauses and capacity.
4. Scan the journal and reconcile Beads even without a workflow. Global pause
   still allows reads.
5. Process unclaimed reactions and, after reconciliation, claim eligible work
   while capacity remains.
6. Report activity and deadlines. A failed cycle reports unknown activity.

### Node admission

The [dispatcher](../app/runtime/engine.py) checks [node capacity](../app/runtime/admission.py)
before new runs and between pipeline stages. The configured global, hook,
monitor and agent limits still apply. The node starts with one slot and adds
at most one slot every 15 seconds. A lower target takes effect immediately.
Run `kapsulate-runtime status --json` to see the current limit, reason,
available memory percentage and storage samples under `admission`.

| Guest MemAvailable / MemTotal | Target slots |
| --- | --- |
| Above 25% | Configured global limit |
| 15% through 25% | Half the global limit, rounded down, minimum one |
| Below 15% | Zero |
| Missing or invalid sample | One |

The dispatcher also samples free space and available inodes on the runtime
data volume (`storage.scratch`) and on `/tmp` (`storage.tmp`). The lowest
target applies. An unreadable filesystem sample suspends new work.

| Resource | Half capacity, minimum one | Zero slots |
| --- | --- | --- |
| Runtime data volume | Below 1024 MiB | Below 512 MiB |
| `/tmp` | Below 128 MiB | Below 64 MiB |
| Free inodes on either filesystem, when reported | Below 1024 | Below 256 |

Saved claims awaiting launch renew their leases and recheck admission,
pauses and the first agent's concurrency limit before starting. They do
not occupy stage slots needed by live workers.

A pipeline waiting between stages counts as one slot for new runs. It
releases its previous stage's slots so other pipelines can progress.
Parallel stages wait for their entire group to fit. Their existing wall-clock
timeouts continue to apply. Pressure alone never terminates running work.
Internal transitions, result collection, claim renewal and recovery checks
continue even with zero slots.

Heartbeat errors from two distinct running attempts within 60 seconds
suspend new work. The dispatcher resumes at one slot after two successful
Beads reconciliations at least 15 seconds apart, subject to resource pressure.
Another heartbeat error or failed cycle restarts the health check. This
controls admission only. Failed tickets retain their usual recovery policy.

### Temporary storage

The dispatcher and each Herdr worker get separate private directories under
`$KAPSULATE_DATA/runtime/scratch` on the guest data volume. The dispatcher
can still publish results when the guest's RAM-backed `/tmp` fills up.
Stages in the same worker share `TMPDIR`, `TMP`, `TEMP` and private caches
for Go builds and modules, npm, pip, uv and XDG applications. Parallel
workers and retries get fresh directories.

Use `mktemp -d` or `$TMPDIR` for disposable files. Explicit paths such as
`/tmp` and `/dev/shm` still use guest memory. Keep durable outputs in the
workspace. The worker removes its temporary files on exit. On startup and
every minute, the dispatcher removes abandoned job directories. Each live
worker holds a directory lock across dispatcher restarts.

### Journal and reconciliation

The daemon enables the [Beads journal](https://github.com/gastownhall/beads/blob/v1.4.0/cmd/bd/events.go)
with `bd config set events-journal true` and reads
`bd events tail --since N --limit 200 --json` on the same database and branch
as node sessions. Comparing resulting states avoids treating comments as
repeated state entries.

[Event translation](../app/runtime/events.py) produces [semantic events](workflow.md#events-and-work-selection).
One SQLite transaction stores observed state, unclaimed reactions, outbound
events, notices and cursor. Reaction keys combine sequence, event, task and
hook. Saving an attempt consumes its pending reaction.

On new entries or roughly every 15 seconds, the engine compares
`bd list --all --limit 0` with `bd ready --limit 0 --unassigned`. It computes
effective blockers, eligibility and parents with completed children, and
drops reactions for deleted tasks. Closing one task can release another
without changing its ticket.

On `events_journal_truncated` the engine records `gap`, emits `journal.gap`,
uses the reported head as cursor and rebuilds the view including open
questions. It can rediscover eligible work. Transitions confined to lost
history may be missed.

### Selection and ownership

Unclaimed reactions reread state and labels. For `task.children_completed`
the engine requires a nonempty set of closed children. Obsolete reactions
are discarded.

`task.available` triggers a queue search. The selected task can differ from
the event source. The [adapter](../app/runtime/beads.py) normally uses
`bd --actor RUN_ID ready --claim` with hook filters. Label counts or invalid
candidate labels require ID selection and `bd update ID --claim`. The engine
rechecks ownership, selector, limits, blockers and questions. An empty
search can end as `empty` without launching a terminal.

Open tasks can be waiting. Other states include `in_progress`, `blocked`,
`deferred` and `closed`. Claims use the run ID as owner. Transitions check
`--if-status`, `--if-assignee` and `--if-revision` against the preceding
read. Lost ownership or revision conflicts can produce `stale`.

## Execution and recovery

### The worker and its files

[worker.launch()](../app/runtime/worker.py) writes into
`/data/runtime/run-<16 hex digits>/` and starts `kapsulate-runtime _worker DIRECTORY`
with `hc run --json --bg` in the `kapsulate` [Herdr](https://herdr.dev/core/)
session. All agent launches, including manual and parallel work, use this
path. At worker entry and before agent invocation, `hc get` must confirm an
active matching address, run name and PID. Failure stops launch.

Chains share the main worker. Composite leaves can create child terminals.
Codex uses `exec --json --ephemeral` and Claude uses
`-p --no-session-persistence --output-format json`. Beads, Git and local
files carry context across attempts. See [limits](workflow.md#agents-skills-and-limits)
and [output validation](workflow.md#output-contract).

| File | Purpose |
| --- | --- |
| `request.json` | Action, context, task, agents, paths, budget and contract |
| `stage-N/`, `step-…/` | Pipeline stages and child results |
| `prepared.json` | Work directory and prepared data |
| `runner-schema.json`, `last.json` | Provider schema and final Codex message |
| `stderr.log`, `usage.json` | Diagnostics, agent, provider, model, timing and available token counts |
| `heartbeat-error.json` | Claim renewal failure |
| `result.json` | `{"result": …}` or `{"error": {"type": …, "message": …}}` |
| `recovery/` | Optional effect checks |

Workers replace JSON files atomically with `os.replace`. Stage files can
contain private data. An owner thread sends `bd heartbeat` every 45 seconds.
The daemon renews waiting claims. A live terminal without a result has a
15-second grace period after timeout. Heartbeat errors can prompt earlier action.

### Attempt states and delivery

| State | Meaning |
| --- | --- |
| `starting` | Recorded, possibly still acquiring the task |
| `running` | Executing or awaiting collection |
| `recovering` | Checking hook effects |
| `delivering` | Applying a saved outcome or publishing replies |
| `waiting` | Scheduled for `retry_at`, possibly still assigned |
| `completed` | Functional delivery finished, including requests for changes |
| `empty`, `retried` | No candidate or replaced by another attempt |
| `failed`, `timeout`, `invalid_output`, `cancelled`, `stale` | Technical failure, timeout, invalid result, cancellation or lost validity |

Only the first four count toward `runs --active`. `finish()` collects results
and metrics. `deliver()` validates the contract, selects an outcome and saves
`delivering`. The engine writes ordinary results to Beads before transitions,
updates monitor state, saves the outcome in SQLite and forces reconciliation.
A completed comment can precede the ticket update. `worker.completed` records
worker exit. Check the run and Beads to confirm effects.

```mermaid
flowchart TD
    accTitle: Attempt recovery
    accDescr: The daemon reconciles claims and terminals, then resumes delivery or checks earlier effects before retrying.
    A[Recorded claim] --> B{Terminal live?}
    B -->|Yes| C[Wait within deadline]
    B -->|No| D{Result present?}
    C --> D
    D -->|Yes| E[Validate and save outcome] --> F[Deliver and reconcile]
    D -->|No| G[Record interruption and inspect effects]
    G --> H{Safe to retry?}
    H -->|Yes| I[Schedule eligible retry]
    H -->|No| J[Recover result or request intervention]
```

### Restart and recovery

`manage()` reconciles persisted state against Herdr and Beads. If a starting
attempt lacks a task ID, it looks up the run's assignment and verifies ownership.
It waits for healthy live terminals, collects existing results and records
`runtime_restarted` when the boot ID changed or `worker_interrupted` for
a missing worker. A failed renewal records `heartbeat_failed`. Confirmed
ownership loss leaves the newer reservation untouched.

For a claimed hook with `recovery`, these interruptions retain the same run
and reservation. A separate budget allows three checks with delays of 30,
120 and 300 seconds plus up to five seconds of jitter. Capacity and pauses
apply. Each check receives validated stage results in `recovery.stages`.
A hook with `interruptions_only: true` only checks these infrastructure
failures. A real deadline, cancellation or invalid output does not activate it.

The runtime stores resumed worker attempts in `resume-N/`. It verifies
ownership, eligibility and the original task and pipeline before dispatch.
A pending resume waits for its first agent to have capacity before opening
a preparation terminal. A superseded claim becomes stale. Unverified effects and exhausted attempts
block the ticket for investigation. The original task, review round and
iteration count are preserved.

On failure a hook with `recovery` runs a `RUN_ID-check` terminal. It can return
`already_completed`, `safe_to_retry`, `resume_partial` or `needs_intervention`. A saved
`delivering` state permits delivery to resume. Interrupted ticket mutations
require inspection. Pending replies resume from `reply_status`.

SQLite, Beads, Git, Docker and GitHub have separate transaction boundaries.
Inspect external effects before repeating work. [Publication](default-workflow.md#publication-and-cleanup)
has its own reconciliation.

### Errors and limits

`Engine.fail()` controls technical retries. Workflow settings do not include
`errors.retry`. Pauses, capacity and attempt limits still apply.

- Valid results apply their outcomes. Correction rounds are new workflow tasks.
- `rate_limit`, `provider_unavailable` and `safe_to_retry` with a valid claim
  can schedule a second attempt after 30–35 seconds and a third after 60–65.
- `authentication_error` pauses the affected provider, opens a [manual task](operations.md#answer-unblock-and-retry)
  and blocks dependent tasks. Diagnostics expose only the provider and a generic message.
- Recognized `quota_exhausted` pauses the runner, blocks owned work and sends
  a notice. Detection checks error text and a direct agent action. For lists
  such as `develop`, `plan` or `review`, quota failures may appear as
  `process_error`. Inspect `stderr.log` and runner pauses.
- Terminal failure, invalid output, cancellation or unrecovered timeout
  blocks and unassigns a still-owned task with `execution-failed`. Ownership
  or revision conflicts can leave it `stale` to preserve newer decisions.

Before retrying a waiting provider failure, the engine checks ownership and uses
`bd reclaim --id ID --assignee RUN_ID --older-than 0s`. A final failure with
a previous claim requires a blocked unassigned task for retry. Conversations
with `request_id` require a new message. Unclaimed monitors keep their schedule.

## Dashboard agent catalog

The engine saves the visible catalog and queues [agents.changed](../../protocol/README.md#journal-replication)
in one transaction. Cards cover system agents, loaded workflow agents and
valid monitor agents, with their own limits and applicable pauses. Hook pauses
appear under Monitors. Prompts, step instructions and detailed errors stay in
the VM. The host retains the event in its journal.

## Notification inbox

Kapsulate Cloud provides the inbox. The runtime queues `notification.created`
alongside its source operation and retries the same sequence until the host
acknowledges storage. The host can deliver after VM shutdown. Read and mark
notices in the dashboard. Keep secrets out of messages.

The Beads cursor tracks new and reopened questions, closed initiatives and
explicit blocks. First scan and gap recovery also collect open questions.
Ordinary task creation, closure and dependency waits are silent. Execution
failure notices cover `execution-failed` blocks, terminal failures, timeouts,
invalid results, lost claims and automatic quota or authentication pauses.
Transient retries and cancellations stay silent. Automatic and
[outcome notices](workflow.md#notifications) use origin keys for deduplication.

## Management channel

### Identity and transport

The [node client](../app/kapsulate_channel.py) opens one management gRPC
connection and one connection per tunnel. QEMU routes `10.0.2.15` to the
node's host socket via `10.0.2.100:4317`. Outbound IPv4 uses `10.0.3.15`,
gateway `10.0.3.2` and DNS `10.0.3.3`. Host filters exclude internal and
special destinations. Disabling Internet preserves management, SSH and tunnels.

At enrollment the node creates Ed25519 `node.key` (mode `0600`) and `node.crt`
in `/etc/kapsulate/`. It verifies `host.crt` and signs a handshake containing
its public key and invitation. Unused invitations expire after five minutes.
The host records identity and signs a receipt. A lost receipt triggers a retry
with the same key. After verification the node creates `enrolled` and removes
`enroll.token`. The ISO and cloud-init cache can retain the invalidated token.

During normal operation systemd supplies the key through `LoadCredential`.
Each connection uses mutual TLS 1.3 and repeats the handshake without a token.
Request signatures bind UUID, method, time, nonce and Protobuf body. The
client verifies receipts and subscription commands. Root or disk access can
expose node identity.

| RPC | Purpose |
| --- | --- |
| `Events.Publish` | Handshake or event batch with signed receipt |
| `Commands.Subscribe` | Host commands over a node-initiated stream, results via events |
| `Telemetry.Publish` | OTLP samples and optional TCP inventory |
| `Tunnels.Connect` | One control stream per tunnel and a data stream per client |

### Durable receipt and delivery

[receive.py](../app/receive.py) checks UUID and action. One transaction inserts
new commands and queues `command.accepted` or `command.rejected`. Repeated
UUIDs cannot repeat actions. Three independent lanes preserve arrival order
within each lane. The engine lane passes `send` text on stdin or requests
`check_idle`. The console lane prepares `open_ssh`. The tunnel lane handles
`open_tunnel` and `close_tunnel` by opening UUID.

At `started` the receiver clears the payload. It then records `completed` or
`failed`. Restart resumes `accepted` commands and marks outstanding `started`
commands as failed with `interrupted`. Check Beads before resending under a
new UUID because effects may already exist.

The [outbox](../app/runtime/outbox.py) sequences `beads`, `runtime` and `herdr`
events independently of the Beads cursor. Batches carry up to 100 events and
128 KiB. Removal requires a verified signature, node, batch reference and
exact final sequence acknowledgment. Retries retain sequence numbers even
when regrouped. The host accepts matching repeated prefixes and rejects gaps
or conflicts. Reconnection waits range from one to thirty seconds. Both
disks need space. Activity metadata excludes full terminal logs and prompts.
Local diagnostics may contain private data.

### Telemetry, console and services

[Telemetry](../app/telemetry.py) starts after one second and attempts to
publish every five seconds. CPU comes from two `/proc/stat` readings, RAM
from `MemTotal - MemAvailable`, root disk usage from `statvfs` and uptime
from `CLOCK_BOOTTIME`. `kapsulate.runtime.active` requires an active service
and both sockets. Inspect `status` for configuration errors and pauses.

[Service discovery](../app/services.py) joins `/proc/net/tcp` and `tcp6`
listeners with processes and Docker publications. It includes Compose service,
project, container port and health when available. It skips SSH, systemd DNS
and native listeners named `dolt` or `tcp`, including unknown names. Up to
128 distinct sorted ports are returned, with `truncated` for overflow. Docker
failure leaves the kernel view. Missing inventory means unknown. Empty
inventory means zero detected services. `loopback` estimates reachability.

[SSH](../app/ssh_once.py) uses a temporary privileged service with a fresh host
key. Regular SSH units are masked. The first connection consumes the listener
even on failed authentication. Open within 30 seconds. `sshd -i` allows only
`kapsulate` by public key with passwords and forwarding disabled. The opening
deadline does not limit established sessions.

[Tunnels](../app/tunnels.py) allow 16 tunnels and 32 clients each, excluding
port 22. After `bind/ready`, a signed `dial` permits one `attach` and a
five-second connection to guest `127.0.0.1:PORT`. In-memory blocks are at
most 32 KiB. Each direction closes independently. Closing control cancels
clients. Open, failure and closure are recorded.

## Activity and power

[Activity](../app/runtime/activity.py) reports state and deadlines to the host.
Questions, dependencies, pending PRs and future monitors can wait during sleep.

| Event | Host interpretation |
| --- | --- |
| `monitor.reset` | Discard old schedule and idle interval after engine startup |
| `monitor.scheduled`, `monitor.unscheduled` | Update or remove a monitor hook deadline. Zero means first run due. |
| `runtime.busy` | Active work, unpaused reactions, due monitors or retries |
| `runtime.unknown` | Failed cycle or unresolved engine problem |
| `runtime.idle` | Idle UUID `epoch` and optional `retry_at_ms` |

The host counts ten idle minutes by default from receipt or later use.
SSH sessions, pending commands and recent tunnel traffic prevent sleep.
A listener alone allows it. Before sleeping, the host checks the channel and
VM and requests `check_idle`. The daemon reconciles again. The receiver
reports SSH activity. The host compares epochs and rechecks work and deadlines.
It skips sleep for deadlines within five seconds and saves sleep intent and
wake time before disconnecting.

Private QEMU VMs save their session and exit. Processes and containers resume
with RTC correction. External connections may expire. Shared `--fs` VMs shut
down and boot again. Host files may change in between.

With `auto`, scheduled monitors and retries wake the VM even with demand wake
disabled. When enabled, sending work, SSH, forwarding and incoming forwarded
connections can wake it. Status, logs and inventory preserve sleep. Explicit
stops require explicit starts. See [power commands](operations.md#power-and-connectivity).

## Control from the VM

Use `kapsulate-runtime` inside the node. Queries support `--json`.

| Command | Effect |
| --- | --- |
| `status`, `start`, `stop`, `restart` | Inspect, start, drain or replace the daemon |
| `pause`, `resume` | Control new dispatch globally or with `--hook`, `--runner`, `--agent` or `--monitor` |
| `monitors`, `monitor validate NAME` | Inspect schedules and validate a definition |
| `monitor run NAME [--hook HOOK] [--dry-run]` | Run a check. Specify the hook for multiple hooks. Dry runs execute steps but skip outcome effects. |
| `workflow validate`, `reload` | Check and activate configuration |
| `agents`, `hooks`, `runs`, `logs RUN_ID` | Inspect definitions, attempts and diagnostics |
| `notify [--html] [--ref @ID] "MESSAGE"` | Send a notice and return its event sequence |
| `operations`, `classifier`, `assistant`, `specialist` | Inspect or change a selection with `--runner RUNNER --model MODEL` |
| `send [--json]` | Read stdin and return a task or conversation receipt |
| `prompt --request-id ID [--require-workflow] [--require-hooks]` | Route stdin using a stable conversation ID and optional constraints |
| `explain TASK_ID` | Show task, label validity, readiness and matching claim hooks |
| `recover RUN_ID --revision REV` | Adopt a legacy interrupted execution with an unchanged blocked ticket and retained checkpoints |
| `cancel RUN_ID`, `retry RUN_ID` | Cancel or request a checked retry |
| `run AGENT --task TASK_ID --output SCHEMA` | Launch with an explicit or system agent contract |

Notices include plain `message` and `references` with `kind`, `name` and
agent `scope` where applicable. HTML also has `parts` with text, opening `tag`,
optional `href` and closing `end`. The dashboard renders the permitted parts.

Pauses persist across restarts. Inspection and repair remain available.
Resuming rechecks the current state before pending actions run.
