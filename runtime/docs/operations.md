# Node operations

Use `kapsulate node` on the host. Run `kapsulate-runtime`, `bd` and `hc`
inside the VM. Substitute the actual UUID, task ID and run ID. See the
[runtime architecture](runtime.md) and [command reference](runtime.md#control-from-the-vm).

## Troubleshoot a node

### 1. Check the VM from the host

```bash
kapsulate node list
kapsulate node status UUID --json
kapsulate node power UUID
kapsulate node services UUID
kapsulate node logs UUID --tail 100
```

These queries leave a sleeping VM asleep. Logs show the VM console.
`kapsulate node ssh UUID` can wake a sleeping VM to inspect systemd and agent
results. For a stopped VM, issue `kapsulate node start UUID` first.

### 2. Check processes inside the node

```bash
systemctl status --no-pager kapsulate.service kapsulate-channel.service docker.service
sudo journalctl -b -u kapsulate-setup -u kapsulate-enroll --no-pager -n 60
sudo journalctl -b -u kapsulate -u kapsulate-channel --no-pager -n 100
kapsulate-runtime status --json
hc ls --json
```

Setup and enrollment are one-shot services. Check `/etc/kapsulate/activated`
and `/etc/kapsulate/enrolled` if first boot failed.

| Observation | Next check |
| --- | --- |
| Missing samples | Setup, enrollment, VM clock and channel logs. Local work can continue during disconnection. |
| `runtime.active` is zero | Inspect `kapsulate.service` and [both sockets](runtime.md#supervisor-and-daemon). A supervisor reporting `stopped` means the daemon is down. |
| `loaded` is false | Classification continues. For tasks waiting at `action:initialize`, validate the [entry hook](workflow.md#workflow-input). |
| `loaded` is true with `config_error` | The last valid rules remain active. Fix files before restarting or submitting work. |
| `classifier_error`, `assistant_error`, `operations_error` or `specialist_error` | Check that agent's YAML in `/data/runtime/` and model selection. |
| `monitor_errors` | Run `kapsulate-runtime monitor validate NAME`. |
| `problem` | Inspect Beads, Herdr and service logs for the last cycle. |
| `gap` | Compare the rebuilt view after journal truncation with tickets and comments. |
| Growing `pending` | Check pauses and capacity. The count covers waiting reactions only. |

### 3. Trace a ticket to its terminal

Start from the receipt ID and follow children to the relevant stage.

```bash
bd show TASK_ID --json
bd children TASK_ID --json
bd comments TASK_ID --json
bd ready --limit 0 --unassigned --json
bd list --type question --json
kapsulate-runtime explain TASK_ID
kapsulate-runtime hooks --json
kapsulate-runtime runs --active --json
kapsulate-runtime runs --json
```

1. Check state, labels, owner, dependencies and questions. An initiative
   may simply be waiting for a PR merge. Check [notification delivery](runtime.md#notification-inbox).
2. In `explain` check `valid_labels`, `ready` and `hooks`. An `available`
   hook has capacity. Check task readiness separately. Event-driven hooks
   without claims, including unit closure, are absent from this list.
3. Match `assignee` or a comment's `run_id` to `runs`. Omit `--active` for
   `waiting` attempts. Check `retry_at`, `attempt`, `error.type` and pauses.
4. Use `hc get ADDRESS --json` for a terminal address and
   `kapsulate-runtime logs RUN_ID` for `stderr.log`, `result.json` and
   `heartbeat-error.json` in the attempt and stage directories.
5. Compare [attempt state](runtime.md#attempt-states-and-delivery), functional
   result and ticket. A valid `changes_requested` can close a review and
   create three correction tickets.

### 4. Check for an event backlog

If the host view lags behind the VM, read the channel journal and inspect
SQLite in read-only mode inside the VM.

```bash
python3 - <<'PY'
import sqlite3

db = sqlite3.connect("file:/data/runtime/state.sqlite?mode=ro", uri=True)
print("Pending events, first and last sequence",
      db.execute("SELECT count(*), min(seq), max(seq) FROM event_outbox").fetchone())
print("Commands by state",
      db.execute("SELECT state, count(*) FROM command_inbox GROUP BY state").fetchall())
db.close()
PY
```

Temporary queues are normal. For sustained growth check channel connectivity,
free space and batch acknowledgments. Preserve rows and cursors to maintain
sequence continuity. Review logs and comments for private data before sharing.

## Power and connectivity

`kapsulate node power UUID` reports the policy. After ten idle minutes,
private VMs normally save their session and shared VMs shut down. Restart
services as needed on shared nodes. See [activity and power](runtime.md#activity-and-power).

| Goal | Command on the host |
| --- | --- |
| Keep services running | `kapsulate node power UUID always-on` |
| Sleep after 15 idle minutes | `kapsulate node power UUID auto --idle 15m` |
| Allow scheduled wakeups only | `kapsulate node power UUID auto --wake-on-demand off` |
| Restore demand wakeups | `kapsulate node power UUID auto --wake-on-demand on` |
| Toggle outbound access | `kapsulate node internet UUID off` or `on` |
| Forward a service | `kapsulate node forward UUID 3000` |

For an unreachable service inspect `docker ps`, `docker compose ls --all`,
the listening address and published versus container ports. Tunnels connect
to VM loopback. Idle listeners allow sleep. Open SSH sessions prevent it.

## Runtime control

Inspect `loaded`, `config_error`, `problem` and `paused` from SSH or Herdr.
If the workflow directory is missing, restore the template with
`cp -R /opt/kapsulate/workflows/default /data/workflow`. Preserve customizations.
Run only trusted scripts. The VM account has sudo and Docker access.

Before editing related rules, note existing pauses and pause dispatch.

```bash
kapsulate-runtime status --json
kapsulate-runtime pause
kapsulate-runtime runs --active
```

Wait for active work to finish. Back up files outside `/data/workflow` and
`/data/monitors`, edit and validate.

```bash
kapsulate-runtime workflow validate
kapsulate-runtime reload
kapsulate-runtime status --json
```

Fix errors or restore your copy. Verify `loaded`, `config_error` and
`monitor_errors`. Use `kapsulate-runtime resume` only for a global pause you
introduced. Scoped pauses survive. Changes are also detected automatically.

`kapsulate-runtime restart` replaces the daemon and can recover live terminals.
Restarting `kapsulate.service` also affects Herdr and Dolt. Use
`kapsulate-runtime stop` to drain, check `status` and use `start` to resume.

### Ticket assistant runner and model

Inspect `/data/runtime/ticket-assistant.yaml` with `kapsulate-runtime assistant --json`.
Change both fields with `kapsulate-runtime assistant --runner codex --model gpt-6.2-sol`.
Choose an available model. The engine validates [ticket actions](runtime.md#ticket-conversations)
separately from classification.

### Classifier runner and model

Each node initializes `/data/runtime/task-classifier.yaml` from the
[image template](../app/runtime/task-classifier.yaml).

```yaml
runner: codex
model: gpt-6-luna
```

Edit the file or run these commands.

```bash
kapsulate-runtime classifier --json
kapsulate-runtime classifier --runner codex --model gpt-6-luna
kapsulate-runtime agents --json
```

Choose `codex` or `claude` and a model available to your account. Changes
apply to new attempts. Invalid YAML sets `classifier_error` and holds
`action:classify` tasks. Use `kapsulate-runtime pause --agent task-classifier`
and `kapsulate-runtime resume --agent task-classifier`. Other pauses persist.

### One-off operations

The [operations agent](default-workflow.md#one-off-operations) runs in
`/project` even without a workflow. Its selection lives in `/data/runtime/operations.yaml`.

```bash
kapsulate-runtime operations --json
kapsulate-runtime operations --runner codex --model gpt-6.2-sol
```

`operate` claims `action:operate` and `role:operation`. Inspect the queue
with `bd list --label action:operate`. Use `kapsulate-runtime pause --hook operate`
or `kapsulate-runtime resume --hook operate` to control new launches.

“Move @kapsulate-123 to blocked”, “Create two manual test tickets” and
“Change the priority of @kapsulate-456” use Beads operations. Explicit close,
reopen and delete by ID have [direct actions](runtime.md#ticket-conversations).
The agent checks IDs, respects existing claims, requires explicit deletion
requests and verifies results. Record-only tickets get `manual`.

### Specialist runner and model

The specialist works even with missing or invalid workflow YAML. As the
regular VM user, inspect or change both settings together. File access works
with the daemon stopped. Listing agents and launching work require it running.

```bash
kapsulate-runtime specialist --json
kapsulate-runtime specialist --runner codex --model gpt-6.2-sol
kapsulate-runtime agents --json
```

Check `specialist_error` and existing pauses. Changing runners leaves the
previous runner's pause intact. Label manual work to avoid classification.

```bash
id=$(bd create --type task --labels manual --title "Review the workflow" --silent)
kapsulate-runtime run workflow-specialist --task "$id"
kapsulate-runtime runs
```

### Answer, unblock and retry

`bd list --label awaiting-human --status open` lists questions and manual
authentication tasks. The label stays on the intervention after closure.
Use `bd list --type question` and `bd close ID --reason "Specific answer"`.
The answer persists in `close_reason`. Check other dependencies with `bd show TASK_ID`.

Authentication failure creates a P0 manual task per provider and node.
Affected tasks depend on that ticket. Follow its instructions inside the VM.

| Provider | Sign in | Verify and resume |
| --- | --- | --- |
| Codex | `codex login --device-auth` | `kapsulate-runtime resume --runner codex` |
| Claude | `claude auth login` | `kapsulate-runtime resume --runner claude` |
| GitHub | `gh auth login --hostname github.com --web` and `gh auth setup-git` | `kapsulate-runtime resume --runner github` |

The engine checks authentication, closes the ticket and requeues work subject
to remaining dependencies. GitHub pauses only affected hooks. Quota pauses
are [independent](runtime.md#errors-and-limits).

Before `kapsulate-runtime retry RUN_ID` inspect the terminal, comments, Git
and external side effects. An attempt can create a PR or change a service
before failing. For interrupted conversations inspect tickets before sending
another message. `kapsulate-runtime cancel RUN_ID` can end an active terminal
and block a claimed task. Side effects remain.

### Runtime statistics and maintenance

```bash
kapsulate-runtime stats --since 7d
kapsulate-runtime stats --agent developer --hook develop --json
kapsulate-runtime storage
kapsulate-runtime cleanup --dry-run
kapsulate-runtime cleanup
```

Statistics group attempts by hook, agent, runner and model. A change request
counts as technical success. Queue entries supply wait time. Runners supply
token counts. Missing measurements appear as `null`.

Daily cleanup removes successful run directories after seven days and failed
ones after thirty. After ninety days it compacts completed history and retains
per-task counters. Active and waiting runs and Beads comments remain. This
cleans `/data/runtime`. Control worktree cleanup separately with `pause --hook cleanup`.

## Docker worktree permissions

Compare `id` and `stat` inside the VM and container. Bind mounts preserve
file modes. A container process needs directory traversal and file read access.
SSH and workers may use different masks.

Wait for writes to finish. As `kapsulate` in the VM, substitute the owning
initiative ID, repository relative to `/project` or `.`, and mounted paths.
Review the proposed path and mode changes before applying them.

```bash
cd /project
tool=/data/workflow/scripts/worktree_permissions.py
args=(INITIATIVE_ID REPO --path app/src --path app/public)
python3 "$tool" "${args[@]}" | jq .
# After checking paths and modes
python3 "$tool" "${args[@]}" --apply | jq .count
python3 "$tool" "${args[@]}" | jq .count
```

The last count should be zero. Omit `--path` only to inspect the whole
repository. The script checks branch, common Git directory and private parent.
It handles Git-compatible `0600` and `0700` modes, skipping local changes,
untracked files, submodules, links, special modes, ACLs and sensitive names
including `.env*`, keys and credentials. Git cannot distinguish intentional
private modes. Name and key-header filters can miss secrets. Review every path.

Workers keep `0077`. Codex and Claude children in prepared private initiative
worktrees inherit `0022`, including subprocesses after directory changes.
Create secrets explicitly with `0600` or a private umask. The script grants
no container write permissions.

Rebuild the image for new nodes. Existing nodes retain their disk across
reboots. Update `/opt/kapsulate/app/runtime/worker.py` and merge template
changes to `scripts/initiative.py`, `scripts/worktree_permissions.py` and
`agents/developer.md` into `/data/workflow`, preserving local changes. New
workers read these files at startup.

## GitHub and publishing

The [default workflow](default-workflow.md) needs write access to `origin`.
Check `git remote -v`, `git ls-remote --symref origin HEAD` and `gh auth status`
in each repository. Startup installs GitHub's published SSH host key. When
SSH authentication fails and `gh` is authenticated, Git can use that session
over HTTPS for GitHub SSH URLs. PRs start as drafts. Review and merge happen
remotely. The local base branch remains unchanged.

The VM does not import host GitHub tokens, token files or Git author settings.
Configure your own account inside the node as needed.

```bash
gh auth login
gh auth setup-git
git config --global user.name "Your name"
git config --global user.email "you@example.org"
```

The home directory persists. New nodes default to `Kapsulate Agent` and
`kapsulate@localhost`. Publishing requires GitHub authentication or an
authorized SSH key.
