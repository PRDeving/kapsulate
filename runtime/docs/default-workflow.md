# Default workflow

[Runtime](runtime.md) · [Configuration contract](workflow.md)

New nodes copy the `simple` workflow from the image. Start with an unlabeled
task such as `bd create --type task --title "Add search"`. System agents can
also run on nodes without repositories.

## The 19 hooks

The first six [engine hooks](../app/runtime/engine.yaml) run independently
of the thirteen hooks in the [editable template](#template-configuration).
Action selectors use `task.available` and `claim`. The four parent completion
hooks use `task.children_completed` on an open parent.

| Hook | Trigger | Action |
| --- | --- | --- |
| `intake` | New open unlabeled task | Add `action:classify` |
| `classify` | Only `action:classify` | Route one or more responsibilities or ask a question |
| `operate` | `action:operate` and `role:operation` without `manual` | Run and verify a one-time request |
| `complete-operation-request` | All children of `role:operation-request` closed | Close request |
| `complete-split-request` | All children of `role:split-request` closed | Close request |
| `workflow-specialist` | `action:configure` without `manual` or `execution-failed` | Apply and validate automation changes |
| `initialize-task` | Only `action:initialize` | [Create planning and expansion tasks](../workflows/default/scripts/initialize.py) |
| `correct-unit` | `action:correct` | [Schedule a new round](../workflows/default/scripts/correct.py) and reuse the publication |
| `investigate` | `action:investigate` | Investigate, propose fixes, dismiss or ask for help |
| `plan` | `action:plan` | Define units, dependencies and criteria |
| `expand` | `action:expand` | [Create the Beads tree](../workflows/default/scripts/expand.py) |
| `develop` | `action:develop` | Prepare a worktree and run the developer |
| `review` | `action:review` | Identify the delivery and run the reviewer |
| `verify` | `action:verify` | [Verify the delivery](../workflows/default/scripts/verify.py) or open another round |
| `complete-unit` | All children of `role:unit` closed | [Require approval of the latest round](../workflows/default/scripts/complete.py) |
| `publish` | `action:publish` | [Publish branches and draft PRs](../workflows/default/scripts/publish.py) |
| `confirm-merge` | `action:confirm-merge` and `source:pull-requests` | [Check origin and reactivate cleanup](../workflows/default/scripts/confirm.py) |
| `cleanup` | `action:cleanup` | [Check GitHub and remove verified worktrees](../workflows/default/scripts/cleanup.py) |
| `complete-initiative` | All children of `role:initiative` closed | Require evidence of completed cleanup |

## Request classification

The [classifier](../app/runtime/classifier.json) claims the original task,
uses [Codex with GPT-6 Luna](operations.md#classifier-runner-and-model) by
default and records its reason in Beads.

- `use_workflow` hands `action:initialize` to the active workflow.
- `workflow` assigns `action:configure` to the specialist. Confirmed activation
  closes the task. `activated: false` blocks it with `manual`.
- `operation` keeps the request open with `role:operation-request` and creates
  a child with `action:operate` and `role:operation`.
- `split` keeps the original request open with `role:split-request` until
  all independent tickets close. Each child goes directly to its assigned
  route. One-time operations share one child with the original wording.
- `needs_input` invokes `ask` with a blocking question and two options.
  If the target is ambiguous, classification waits before dispatching any
  part of the request. The classifier receives the original request and
  clarifications when the question closes.

For example, “Create a GitHub PR template and change the workflow to
explain the problem, solution, implications and validation in every PR”
creates two initiatives. The project workflow delivers the template.
The workflow specialist updates the local publishing rule and closes that
initiative after activation. Both tickets carry the four criteria. The
planner can still divide a single project deliverable into units.

“Change the workflow” without further context prompts a choice between
the Kapsulate workflow and a repository workflow. The node's publishing
step controls how its agents write PR descriptions. A request to change
a GitHub Actions workflow instead belongs to the project.

“Review open PRs every two hours and leave comments” configures a local
monitor. Delivering that feature as a GitHub Action uses the project workflow.
“All agents on this Kapsulate node” includes system, monitor and workflow
agents. Dashboard mentions such as `@agent:planner` constrain the specialist
to those entries and their exclusive resources.

List open initiatives with `bd list --label role:initiative`. Add `--all` for
completed work or inspect remaining steps with `bd children ID`.

## Corrections to an active delivery

For “@app-1 the input should show the current size”, the assistant looks for
the editing unit in the open initiative. A unit or stage reference restricts
the search to that unit. Ambiguity prompts a question. Independent work and
completed initiatives go through normal classification.

The original message becomes a child of the unit. `correct-unit` waits for
current verification, checks any existing PR's identity, open state, commit
and worktree, then reopens the unit and publication as needed. A new
development, review and verification round uses the same branch. Publication
checks ancestry and updates the same PR. Cleanup checks the latest SHA.

## One-off operations

The ticket assistant's `create_operation` creates an unlabeled request
with references in metadata. Both “Stop Docker Compose” and “Stop Docker
Compose for @project-123” pass through classification. The engine copies
the request and clarifications into an operations child.

The [operations agent](../app/runtime/operations.md) handles one request at
a time in the project directory. “Stop the environment” calls
`docker compose stop` and checks service state. An explicit `docker compose down`
removes project containers and networks even after a stop. Volumes are
preserved unless explicitly requested. Beads stores the summary and evidence.
An unclear target triggers a question. An obstacle blocks the operation with
`manual`. Closing the child closes the original request. Configure the
[operations runner](operations.md#one-off-operations) separately.

## Questions and investigations

`needs_input` creates a blocking `question` with `question`, `awaiting-human`
and a run-specific label. Answer in the dashboard or use
`bd close QUESTION_ID --reason "Your answer"`. [Binary questions](workflow.md#questions-and-answers)
accept either a button choice or free text.

Every hour `blocked-tasks` checks explicitly blocked tasks. It skips ordinary
dependency waits, questions, `manual` and `unblock` tickets. It creates or
reuses an open investigation per blocker with `action:investigate` and
`unblock`. The investigator may ask for input, report an obstacle, dismiss
the finding or propose corrections. Each confirmed fix becomes a separate
`action:classify` task before the investigation closes. For example, fixing
`/data/workflow/scripts/cleanup.py` goes to the specialist. Internal subtasks
retain their assigned route. The original task stays blocked until its cause
is resolved. The next check may reopen investigation if needed.

## Lifecycle of an initiative

The original `role:initiative` stays open through cleanup. Each `role:unit`
groups development, review and verification tickets. Even an indivisible plan
has one unit. Each executable ticket retains its `action:*` label, results and
claim history. Dependencies determine readiness. A question or block can
interrupt the same ticket between open, in progress and closed.

[Configure GitHub](operations.md#github-and-publishing) first. To rehearse
without publishing, run `kapsulate-runtime pause --hook publish` before
creating tasks.

```mermaid
flowchart TD
    accTitle: Initiative dependencies
    accDescr: Planning and expansion create units. Each unit cycles through development and review until verified. Publication and cleanup precede closure.
    A[Initiative] --> B[Plan] --> C[Expand]
    C --> D[Develop each unit] --> E[Review] --> F{Verify}
    F -->|Corrections| D
    F -->|Approved| G[Close unit]
    G -->|All units closed| H[Publish draft PRs]
    H --> I[Confirm merges] --> J[Clean worktrees] --> K[Close initiative]
```

Inspect `bd children ROOT_ID --json` and `bd children UNIT_ID --json`.
Each hook writes its results in comments on its own ticket.

### Example with two repositories

Suppose `/project/backend` and `/project/frontend` have GitHub and runners
configured. From the host, send a request.

```bash
kapsulate node send UUID "Add CSV order export with an endpoint and a download button"
```

The receipt identifies the root. A `split` plan with `ui` depending on `api`
could produce the following tree. IDs are illustrative.

```text
kapsulate-100  Export orders as CSV             role:initiative
├── kapsulate-101  Plan                        closed
├── kapsulate-102  Expand                      closed
├── kapsulate-103  Backend CSV endpoint        role:unit
│   ├── kapsulate-104  Develop 1               waits for 102
│   ├── kapsulate-105  Review 1                waits for 104
│   └── kapsulate-106  Verify 1                waits for 105
├── kapsulate-107  Frontend button             role:unit
│   ├── kapsulate-108  Develop 1               waits for 102 and 103
│   ├── kapsulate-109  Review 1                waits for 108
│   └── kapsulate-110  Verify 1                waits for 109
├── kapsulate-111  Publish                     waits for 102, 103 and 107
└── kapsulate-112  Cleanup                     deferred, depends on 111
```

Indentation shows parentage. The button waits for the entire backend unit.
Independent repositories can progress concurrently. [Ticket creation](../workflows/default/scripts/tickets.py)
serializes work in one repository within an initiative. Separate initiatives
do not share that lock.

### What happens after the first review

| Result on `kapsulate-105` | Consequence |
| --- | --- |
| `approved` | Review closes. Ticket 106 verifies the run, SHA and tree before 103 closes and 108 becomes eligible. |
| `changes_requested` | Review completes with findings. Ticket 106 returns `corrections` and creates a second round under 103. |
| `needs_input` | A question blocks the unassigned review until answered. |
| `blocked` | The investigation monitor can pick up the blocked review. |
| Invalid JSON | `invalid_output` blocks a still-owned ticket with `execution-failed`. Check logs and side effects before retrying. |

Both approval and a change request are technically successful runs. The
[structured result](workflow.md#output-contract) and verification determine
acceptance. The initiative stays open until both PRs merge and cleanup succeeds.

## Template configuration

The [complete YAML template](../workflows/default/workflow.yaml) sets six
concurrent slots, two hours per attempt and 30 attempts per task. The developer
gets three slots and ten attempts per ticket. The reviewer gets two slots
and 30 minutes. The planner and investigator each get one slot and 30 minutes.
The review hook allows five attempts per ticket. These four agents use Codex
with `gpt-6.2-sol` by default. See also [system agent limits](runtime.md#system-agents).

```yaml
name: simple
limits:
  concurrency: 6
  timeout: 2h
  max_runs_per_task: 30

agents:
  investigator:
    runner: codex
    model: gpt-6.2-sol
    prompt: agents/investigator.md
    skills: []
    limits: {concurrency: 1, timeout: 30m}

  planner:
    runner: codex
    model: gpt-6.2-sol
    prompt: agents/planner.md
    skills: [task-splitting]
    limits: {concurrency: 1, timeout: 30m}

  developer:
    runner: codex
    model: gpt-6.2-sol
    prompt: agents/developer.md
    skills: [development]
    limits: {concurrency: 3, max_runs_per_task: 10}

  reviewer:
    runner: codex
    model: gpt-6.2-sol
    prompt: agents/reviewer.md
    skills: [code-review]
    limits: {concurrency: 2, timeout: 30m}

hooks:
  - name: initialize-task
    on: task.available
    claim: {type: task, labels: {every: [action:initialize], count: 1}}
    run:
      - script: scripts/initialize.py
        output: schemas/initialize.json
    outcomes:
      - when: {}
        transition: {status: open, unassign: true, labels: {remove: [action:initialize], add: [role:initiative]}}

  - name: correct-unit
    on: task.available
    claim: {type: task, labels: {every: [action:correct]}}
    limits: {concurrency: 1}
    run:
      - script: scripts/correct.py
        output: schemas/correction.json
    outcomes:
      - when: {status: scheduled}
        transition: {status: closed, unassign: true}
      - when: {status: waiting}
        transition: {status: open, unassign: true}

  - name: investigate
    on: task.available
    claim:
      type: task
      labels: {every: [action:investigate]}
    run:
      - agent: investigator
        output: schemas/investigation.json
    outcomes:
      - when: {action: fix}
        sequence:
          - create_tasks: {from: fixes, identity: key, duplicate: ignore, type: task, labels: {add: [action:classify]}}
          - transition: {status: closed, unassign: true}
      - when: {action: dismiss}
        transition: {status: closed, unassign: true}
      - when: {action: needs_input}
        ask: {from: question}
      - when: {action: blocked}
        transition: {status: blocked, unassign: true}

  - name: plan
    on: task.available
    claim:
      type: task
      labels: {every: [action:plan]}
    run:
      - agent: planner
        output: schemas/planning.json
    outcomes:
      - when: {action: implement}
        transition: {status: closed, unassign: true}
      - when: {action: split}
        transition: {status: closed, unassign: true}
      - when: {action: needs_input}
        ask: {from: question}
      - when: {action: blocked}
        transition: {status: blocked, unassign: true}

  - name: expand
    on: task.available
    claim: {type: task, labels: {every: [action:expand]}}
    run:
      - script: scripts/expand.py
        output: schemas/expand.json
    outcomes:
      - when: {}
        transition: {status: closed, unassign: true}

  - name: develop
    on: task.available
    claim:
      type: task
      labels: {every: [action:develop]}
    run:
      - script: scripts/worktree.py
        output: schemas/worktree.json
      - agent: developer
        workspace: input
        output: schemas/implementation.json
    outcomes:
      - when: {status: implemented}
        transition: {status: closed, unassign: true}
      - when: {status: needs_input}
        ask: {from: question}
      - when: {status: blocked}
        transition: {status: blocked, unassign: true}

  - name: review
    on: task.available
    claim:
      type: task
      labels: {every: [action:review]}
    limits: {max_runs_per_task: 5}
    run:
      - script: scripts/worktree.py
        output: schemas/worktree.json
      - agent: reviewer
        workspace: input
        output: schemas/review.json
    outcomes:
      - when: {verdict: approved}
        transition: {status: closed, unassign: true}
      - when: {verdict: changes_requested}
        transition: {status: closed, unassign: true}
      - when: {verdict: needs_input}
        ask: {from: question}
      - when: {verdict: blocked}
        transition: {status: blocked, unassign: true}

  - name: verify
    on: task.available
    claim: {type: task, labels: {every: [action:verify]}}
    run:
      - script: scripts/verify.py
        output: schemas/verify.json
    outcomes:
      - when: {status: approved}
        transition: {status: closed, unassign: true}
      - when: {status: corrections}
        transition: {status: closed, unassign: true}
      - when: {status: blocked}
        transition: {status: blocked, unassign: true}

  - name: complete-unit
    on: task.children_completed
    when: {status: open, labels: {every: [role:unit]}}
    run:
      - script: scripts/complete.py
        output: schemas/complete.json
    outcomes:
      - when: {status: accepted}
        transition: {status: closed}
      - when: {status: blocked}
        transition: {status: blocked}

  - name: publish
    on: task.available
    claim: {type: task, labels: {every: [action:publish]}}
    run:
      - script: scripts/publish.py
        output: schemas/publish.json
    recovery:
      script: scripts/recover.sh
      output: schemas/recovery.json
    outcomes:
      - when: {status: published}
        transition: {status: closed, unassign: true}
      - when: {status: delivery_outdated}
        transition: {status: blocked, unassign: true}

  - name: confirm-merge
    on: task.available
    claim: {type: task, labels: {every: [action:confirm-merge, source:pull-requests]}}
    run:
      - script: scripts/confirm.py
        output: schemas/confirm.json
    outcomes:
      - when: {}
        transition: {status: closed, unassign: true}

  - name: cleanup
    on: task.available
    claim: {type: task, labels: {every: [action:cleanup]}}
    run:
      - script: scripts/cleanup.py
        output: schemas/cleanup.json
    outcomes:
      - when: {status: pending}
        transition: {status: deferred, unassign: true}
      - when: {status: blocked}
        transition: {status: blocked, unassign: true}
      - when: {status: cleaned}
        transition: {status: closed, unassign: true}

  - name: complete-initiative
    on: task.children_completed
    when: {status: open, labels: {every: [role:initiative]}}
    run:
      - script: scripts/complete.py
        output: schemas/complete.json
    outcomes:
      - when: {status: accepted}
        transition: {status: closed}
      - when: {status: blocked}
        transition: {status: blocked}
```

## Development and review

The planner reads `parent.py`. It returns `implement` for one indivisible
outcome or `split` for two or more. Each split unit has a `repo` relative to
`/project` (`.` for the root), `key`, `title`, `description`,
`acceptance_criteria` and `depends_on`. Missing decisions trigger questions.
`expand` fills empty root fields from the plan, preserving user text and
criteria. A single unit uses the plan summary. Split units have individual
descriptions and criteria visible in the dashboard and `bd show ID`.

Expansion checks keys, references and cycles. It adds same-repository
dependencies in topological order. Development waits for expansion. Stable
keys permit recovery after partial creation.

[Project.prepare()](../workflows/default/scripts/initiative.py) resolves
paths beneath `/project`, reads `refs/remotes/origin/HEAD`, fetches that
branch and creates `initiative/<root-id>` from `FETCH_HEAD`. Its worktree is
`$HOME/worktrees/<root-id>/<repo-id>`. The repository ID is the first 16 hex
digits of the relative name's SHA-256. Git records `branch.<branch>.kapsulateBase`.
The script returns `cwd`, `repo`, `source_branch`, `target_branch` and the
common Git directory in `writable_dirs`. Reuse requires matching branch and
repository. The primary checkout stays unchanged.

Creation uses `umask 0077`. [Permission setup](../workflows/default/scripts/worktree_permissions.py)
keeps the initiative directory at `0700`, grants `0755` to the mount root,
source directories and executables, and `0644` to ordinary tracked files.
Existing trees are checked without changing modes. See [Docker permissions](operations.md#docker-worktree-permissions).

An explicit `branch.<branch>.kapsulateSource` referencing another initiative
requires its worktree. [PR checks](../workflows/default/scripts/pulls.py)
verify the previous remote SHA and ancestry before extending an open PR.
The original initiative owns removal of the shared worktree.

[Implementation](../workflows/default/schemas/implementation.json) requires
a full SHA and at least one entry in `tests`. The reviewer uses `delivery_run`
and `delivery_task` with `execution.py RUN_ID --task DEVELOPMENT_ID`. The
[review contract](../workflows/default/schemas/review.json) requires the
reviewed run and at least one finding for `changes_requested`.

Verification checks delivery, review, repository, branches, SHA, HEAD and
working tree cleanliness. Project tests run through agents and repository CI.
Requested changes, a mismatched approval or stale SHA trigger three new
tickets before verification closes. The new development ticket references
`metadata.previous_review`. Five rounds without approval block verification
for intervention, independently of technical retries. Only the latest
approved verification releases dependents. Publication waits for every unit.

## Publication and cleanup

Before pushing, `publish` checks every repository tip against approved
deliveries and verifies inclusion of all unit commits. It pushes each exact
SHA to `origin` without force and uses `gh` to open a draft PR against the
base branch. Beads records URL, number, repositories, branches and SHA.
Merges happen on GitHub. The local base branch stays untouched.

Publication proceeds one repository at a time. After interruption,
[recover.sh](../workflows/default/scripts/recover.sh) invokes
`publish.py --recover`. It reuses matching PRs and may report `safe_to_retry`
for missing ones. Changed identities and failed queries require investigation.

The deferred `action:cleanup` child depends on publication and has no wake
date. The hourly [monitor](workflow.md#monitors) `pull-requests` checks closed
publication tickets. Open PRs keep worktrees and the root alive. Query failures
appear in `errors` and retry next cycle. When all PRs merge, one closes without
merging or identity changes, the monitor creates or reuses an open
`action:confirm-merge` notice. The hook checks its origin and reactivates
cleanup. Cleanup checks GitHub again. An unmerged closure or identity mismatch
blocks removal. Open PRs return to waiting.

After all merges, cleanup verifies children, worktrees, branches, SHAs and
local changes. It runs `git worktree remove` without force and preserves
branches. The root closes only with all children closed and a `cleaned` result.

Inspect with `kapsulate-runtime monitor run pull-requests --dry-run`. Omit
`--dry-run` to issue notices. Pausing the monitor stops new notices. Use
`kapsulate-runtime pause --hook cleanup` to hold ready cleanups too.
