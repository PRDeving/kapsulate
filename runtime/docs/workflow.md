# Workflow and monitor configuration

[Runtime](runtime.md) · [Default workflow](default-workflow.md) · [Operations](operations.md)

Edit `/data/workflow/workflow.yaml` and its referenced files. All relative
paths start in `/data/workflow/`. The loader accepts an unquoted `on` key
and the booleans `true` and `false`.

## Workflow input

After [classification](runtime.md#engine-decisions), `use_workflow` leaves an
open, unassigned `task` with a single label, `action:initialize`. Start your
workflow with `on: task.available` and
`claim: {type: task, labels: {every: [action:initialize], count: 1}}`.
The `simple` template calls this hook `initialize-task`. You can choose your
own name, agent or script.

The [engine hooks](../app/runtime/engine.yaml) load separately and appear
with `system: true` in `kapsulate-runtime hooks --json`. The engine reserves
`intake`, `classify`, `operate`, `complete-operation-request`, `complete-split-request` and
`workflow-specialist`. Configure the [operations agent](operations.md#one-off-operations)
separately. Run `kapsulate-runtime workflow validate` and `kapsulate-runtime reload`
after changes.

## Agents, skills and limits

Each named entry in `agents` declares `runner` (`claude` or `codex`), `model`,
`prompt` and optional `skills`. Local skills resolve to `skills/<name>/SKILL.md`.
Each invocation selects its own output schema. Workflows and monitors define
their own agents. Only the system invokes `task-classifier`, `workflow-specialist`,
`ticket-assistant` and `operations`.

To prepare a worktree, have a trusted script return `cwd` and optional
`writable_dirs` for Codex. Only a step with `workspace: input` can use this
data to set its execution environment. It must immediately follow the script.

```yaml
run:
  - script: scripts/worktree.py
    output: schemas/worktree.json
  - agent: developer
    workspace: input
    output: schemas/implementation.json
```

Set `limits` at the root, agent or hook level. All applicable limits must hold.

- `concurrency` limits active runs in scope. Each concurrent script or agent
  consumes one global slot. Internal transitions use none. A composite hook
  occupies one hook slot throughout its run. The engine reserves each parallel
  stage's slots together and releases them between stages. Validation rejects
  stages that alone exceed global or per-agent capacity.
- `max_runs_per_task` includes archived attempts. The six engine hooks share
  global capacity but have separate time limits and iteration counts.
- `timeout` covers the whole attempt. The shortest applicable workflow,
  monitor, hook or agent timeout wins. Use positive integers with `s`, `m`
  or `h`. Defaults are six global slots and 7,200 seconds.
- Pauses accumulate across scopes. A paused agent holds up the entire chain
  before launch.

Both Codex and Claude Code can use `workflow-management` and `kapsulate-context`
from SSH, Herdr and worktrees even when the workflow is missing or invalid.
Links under `/etc/codex/skills` and `/etc/claude-code/.claude/skills` point to
`/opt/kapsulate/app/runtime/skills`. Assign workflow-specific skills under
`/data/workflow/skills` per agent.

Workflow prompts include the context skill. The specialist receives the
management skill. The classifier gets the request and answers, and the ticket
assistant gets validated conversation context. Both run from the system
directory with a read-only Codex sandbox or Claude's built-in tools disabled.

Work agents receive task ID, title, description, acceptance criteria, prompt,
skills, step instructions and schema. The worker exports `KAPSULATE_RUN_ID`,
`KAPSULATE_PARENT_RUN_ID`, `KAPSULATE_AGENT`, `BEADS_ACTOR` and, for task runs,
`KAPSULATE_TASK_ID`. An explicit `--task ID` overrides the environment.
These context scripts retrieve Beads data without loading whole conversations.

| Script | Information |
| --- | --- |
| `task.py`, `parent.py`, `children.py` | Task, parent and children |
| `dependencies.py` | Blockers, dependencies and linked questions |
| `history.py`, `execution.py RUN_ID` | Attempt history or one attempt |
| `results.py --hook NAME --latest` | Last completed result, including scripts |
| `results.py --agent reviewer --latest --field findings` | Last valid review findings |

## Events and work selection

Hooks require a unique `name`, `on` and `run`. Each step declares `output`.
Optional fields include `when`, `claim`, `limits`, `outcomes` and `recovery`.

| Event | Trigger |
| --- | --- |
| `task.created` | Creation with initial labels |
| `task.entered`, `task.exited`, `task.transitioned` | State entry, exit or change. Creation counts as initial entry. |
| `task.available` | A task becomes eligible, possibly because a dependency closed |
| `task.blocked`, `task.unblocked` | Effective blocking starts or ends |
| `task.assigned`, `task.commented` | Assignment changes or a comment appears |
| `task.children_completed` | The last child in a nonempty set completes |
| `task.answered` | A linked question closes with a recorded answer |
| `run.started`, `run.completed` | The engine records a start or saves a validated result |
| `run.failed`, `run.invalid_output`, `run.timeout`, `run.cancelled` | A technical outcome and cause are recorded |

Run events come from structured Beads records. The engine separates these
from ordinary comments to prevent a hook from triggering itself.

Without `claim`, `when` filters the event and its task. Internal transitions
recheck conditions before writing. With `claim`, `task.available` triggers
a search by `type`, `priority`, `sort` and `labels`. Sorting orders candidates.
It cannot resolve hook conflicts. Claims wait until capacity is available.

### Labels

Simple labels can coexist. Each prefix (before the first colon) has one value.
For example, `frontend` and `backend` can coexist. `size:small` and `size:large`
are mutually exclusive. The engine gives `phase` no special meaning.

```yaml
claim:
  labels:
    every: [backend, bug]
    any: [python, typescript]
    none: [manual, suspended]
```

Combine all specified filters with logical AND. Comparisons are literal.
`every` requires all listed labels, `any` requires at least one, `none` excludes
all listed labels and `count` requires exactly that many distinct labels,
including zero. The first three map to [Beads ready filters](https://github.com/gastownhall/beads/blob/v1.4.0/cmd/bd/ready.go#L787-L809).
For conditions such as `count` that Beads cannot filter atomically, the engine
selects a ready candidate, claims by ID and verifies eligibility and ownership
again before execution.

### Conflict validation

Validation rejects two hooks that could match the same event and valid
task, even without claims or matching tasks today. It checks label prefix
uniqueness, counts, type, priority, state, source, destination, hook and agent.
Diagnostics include both hooks and a matching example.

| First filter | Second filter | Result |
| --- | --- | --- |
| `every: [phase:development]` | `every: [phase:review]` | Disjoint values of one prefix |
| `every: [frontend]` | `every: [phase:review]` | Conflict on `[frontend, phase:review]` |
| `any: [python, rust]` | `none: [python]` | Conflict on `[rust]` |
| `count: 0` | `every: [bug]` | Disjoint sets |

Impossible rules, missing references, invalid schemas and ambiguous outcomes
also fail validation. If manual edits introduce conflicting values, `explain`
identifies them and automatic dispatch skips the task until corrected.

## Processing pipelines

A `run` list chains `script`, `agent` and `parallel` steps. Scripts read a JSON
object on stdin. Agents receive the same data in the prompt. The first `input`
is `{}`. Each subsequent step receives the previous validated object. A failure
stops the pipeline. The final result drives `outcomes`.

`context` includes `run_id` and `hook` plus `task` and `event` for workflows.
An agent immediately following a trusted script can declare `references`
such as `{findings.ticket: finding_tickets}`. The runner receives a list of
permitted IDs from the prepared rows. The final script must still validate
references against current state. With `reuse_from: proposal`, the worker
uses a prepared `proposal` field when present and checks it against the agent
output schema. The agent runs when the field is absent. Only supply results
derived from verified state. Never forward unchecked task data as a decision.

Scripts also receive top-level `task`, `event` and `run_id`. Parallel branches
share input and return results keyed by branch name.

```yaml
run:
  - parallel:
      - {name: errors, script: scripts/errors.py, output: schemas/errors.json}
      - {name: metrics, script: scripts/metrics.py, output: schemas/metrics.json}
    output: schemas/observations.json
  - agent: analyst
    output: schemas/findings.json
```

Object-form `run` supports hook-level `output`, `prepare`, direct transitions
and `sequence`. A sequence runs children in order and keeps named results.
Parallel groups synchronize at stage boundaries. Give each child a unique
`name` and `output`. Put composite transitions in outcomes.

The [worker](../app/runtime/worker.py) starts with the first reservation.
For subsequent stages it releases previous slots and requests `_reserve_stage`
from the daemon every half second until capacity is available. Waiting counts
toward the overall timeout.

## Monitors

Each `/data/monitors/NAME/` holds `monitor.yaml`, scripts, agents, schemas
and skills. Match `name` to the directory. Use ASCII letters, digits, hyphens
and underscores for monitor and hook names. Each hook sets `on.every` in
seconds, minutes or hours. Agents use workflow syntax and are local to the
monitor. Global capacity and runner pauses are shared.

```yaml
name: blocked-tasks
description: Check explicit Beads blockers hourly.
enabled: true
limits: {concurrency: 1, timeout: 5m}

hooks:
  - name: detect-blocked-tasks
    on: {every: 1h}
    run:
      - script: scripts/collect.py
        output: schemas/blocked.json
      - script: scripts/prepare-tasks.py
        output: schemas/findings.json
    outcomes:
      - when: findings
        create_tasks:
          from: findings
          identity: key
          duplicate: ignore
          type: task
          labels:
            add: [source:blocked-tasks, kind:investigation, action:investigate, unblock]
```

The blocked-task monitor keys findings by task ID and a checksum of the
blocking state. With `ignore`, the same state reuses its investigation
even after closure. A changed block can trigger a fresh investigation.

The first run is due immediately. Subsequent intervals start at the previous
launch. A hook cannot overlap itself. Only one missed check runs after a
restart or pause. Configuration errors suspend the affected monitor and
appear in `status.monitor_errors`. Use `enabled: false` to disable scheduling.

Monitor runs have no task or claim. Context includes `monitor`, `last_success`
(Unix time or null) and `state` (initially `{}`). The engine saves final
`state` per monitor and hook after task delivery. Failure preserves the
previous state. Use `create_tasks`, `notify`, `noop: true` or a sequence of
these. Transitions, questions and subtasks require a workflow task.

The schedule lives in `settings` under `schedule:MONITOR:HOOK`. Manual runs
preserve the next due time. `monitor run NAME --dry-run` skips outcome effects
and updates to `state` and `last_success`. Scripts and agents still execute
and can have external side effects.

### Create tasks from outcomes

A single `when: findings` branch runs for a nonempty list. An empty list
succeeds without effects. A missing or mistyped field fails. Any collection
name works. For multiple branches use equality checks such as
`when: {status: found}` and `when: {status: clean}`.

`create_tasks.from` names the list. `identity` names a string field unique
within the batch. Each entry requires `title`. Optional fields include
`description`, `acceptance_criteria`, `priority` and `metadata`. YAML priority
wins. Both `create_tasks` and `create_subtasks` accept criteria as text or a
list of nonempty strings. Lists become bullets in `bd create --acceptance`.

```json
{"findings": [{"key": "KAPSULATE-42", "title": "Unblock KAPSULATE-42", "priority": 1,
               "description": "Investigate the blocker",
               "acceptance_criteria": ["Document the cause and steps to resume KAPSULATE-42."],
               "metadata": {"blocked_task": "KAPSULATE-42"}}]}
```

Identity is scoped to the monitor and hook or the workflow hook and source
task. Beads stores `metadata.kapsulate_origin`. The run lists created or reused
tasks in `reported_tasks`. The default `duplicate: while_open` creates a new
task once previous matches close. `ignore` never repeats an identity and
`always` creates one per new run. Resuming the same delivery reuses previous
writes. For claimed tasks, combine creation and transition in `outcome.sequence`.

## Actions and transitions

```yaml
transition:
  status: open
  unassign: true
  labels:
    remove: [draft]
    add: [phase:review, needs-attention]
```

Remove exact matches first, ignoring absent labels. Add simple labels or
replace the value of an existing prefix. The example changes
`[phase:development, frontend, draft]` to `[phase:review, frontend, needs-attention]`.
Repeating it has no further effect. Two values of one prefix in a single
addition are invalid. State, assignment and labels change in one
[conditional update](https://github.com/gastownhall/beads/blob/v1.4.0/cmd/bd/update.go#L1065-L1070)
after the claim, checking expected state, owner and revision where applicable.

`create_subtasks: {from: $task}` creates one child from the claimed Beads
title, description (falling back to title), criteria and clarifications.
Set `create_subtasks.labels` separately. The agent selects the branch.
`create_subtasks.serial_by` names a text field. After checking explicit
dependencies, the engine chains matching values in topological order and
leaves unrelated units independent.

An open, unassigned transition can specify `defer: 1h` (minimum one minute).
Beads temporarily removes the task from ready work. Deferral stays in history
without consuming an iteration.

## Output contract

Every action, including internal transitions, recovery and compositions,
returns validated JSON. `output` describes functional results. Technical
errors follow the common failure schema. Invalid output cannot trigger a
functional outcome.

When a hook closes a task, its final top-level `summary` string is visible
to operators as the task resolution. Write it for the person who requested
the work. Keep secrets, prompts and logs out of it. The runtime links the
closure to the completed run using the Beads journal actor and task ID.
Reopening the task clears the resolution. Questions use the recorded answer.

| Executor | Contract |
| --- | --- |
| Agent | Herdr runs an adapter using Codex `--output-schema` or Claude Code `--json-schema` in print mode. The worker reads `last.json` or `structured_output` respectively. |
| Script | Read JSON on stdin, emit one JSON object on stdout, send logs to stderr. Zero signals technical success. |
| Internal | The engine constructs, validates and records the operation without starting a model. |

Adapters project schemas through `properties` and `items`, omitting `allOf`,
`if`, `then`, `else`, `pattern`, `minLength`, `minItems` and `uniqueItems`.
They include local constraints in the prompt. Local validation uses the full
JSON Schema Draft 2020-12. For nonblank text require presence, `type: string`
and the pattern `\S`. Schema validation alone cannot verify repository state
or test execution.

Work agents and the specialist use Codex `--approve-for-me` or Claude Code
`--permission-mode auto` subject to environment policies. The classifier and
ticket assistant use the [system restrictions](#agents-skills-and-limits).

```mermaid
sequenceDiagram
    accTitle: Reviewing a claimed task
    accDescr: The engine saves validated findings in Beads before closing review. A developer can retrieve them during the next round.
    participant R as Reviewer
    participant E as Engine
    participant B as Beads
    participant D as Developer
    R->>E: Submit JSON
    E->>E: Validate against schema
    alt Changes requested
        E->>B: Save result and run identity
        E->>B: Close and release review
        B-->>E: Verification ready
        E->>B: Verify and create next round if needed
        E->>B: Claim development task
        B-->>E: Claim granted
        E->>D: Launch in Herdr
        D->>B: Read previous findings
        B-->>D: Review findings
    else Invalid output
        E->>B: Record structured error
    end
```

Task runs write structured start and outcome comments. `beads.history()`
requires `kapsulate: 1` and an author matching `run_id`. Retries preserve
history. Run IDs identify duplicates during delivery recovery.

```json
{
  "kapsulate": 1,
  "run_id": "run-91d87cf6e52ed271",
  "attempt": 1,
  "hook": "review",
  "agent": "reviewer",
  "runner": "codex",
  "model": "gpt-6.2-sol",
  "schema": "schemas/review.json",
  "status": "completed",
  "result": {
    "repo": "api",
    "verdict": "changes_requested",
    "reviewed_commit": "0123456789abcdef0123456789abcdef01234567",
    "reviewed_run": "run-9c8b7a6d5e4f3210",
    "question": null,
    "summary": "Missing expiry coverage.",
    "findings": ["Add a test for expired tokens."]
  }
}
```

Object conditions in `outcomes[].when` must select exactly one branch or the
engine records `invalid_output`. Collection conditions allow one branch.
The workflow defines the meaning of fields such as `verdict` and `repo`.

## Notifications

Call `kapsulate-runtime notify "Report ready for review"` from a terminal or
script for immediate delivery even if the run later fails. The engine attaches
the run, hook, task and monitor where applicable. Parallel steps retain the
parent run ID. Omit secrets, logs and authentication data.

For delivery on success, declare `notify` in `outcomes`. Set `from` to a text
field in the final validated result. Both forms require 1–2,000 characters
with visible content. Monitor dry runs suppress notifications.

Text is literal by default. Select `--html` or `format: html` for paragraphs,
headings, emphasis, lists, quotes, code, tables and absolute HTTP(S) links
without credentials. The dashboard strips scripts, images, styles and event
handlers. Escape external data before interpolation.

```bash
kapsulate-runtime notify --html --ref '@hook:review' --ref '@demo-42' '<p><strong>Review ready</strong></p>'
```

Use inline references or repeat `--ref`. Examples include `@demo-42`,
`@hook:review`, `@monitor:blocked-tasks`, `@agent:developer` and `@hook:"QA plan"`.
Disambiguate with `@agent:workflow/dev`, `@agent:system/task-classifier` or
`@agent:monitors/review/dev`. The dashboard opens the ticket or node's
Monitors tab and shows other names as context. References never launch work.
Quote YAML `ref` values. Put dynamic references in the result field.

```yaml
outcomes:
  - when: {status: ready}
    sequence:
      - notify: {from: summary, format: html, ref: '@hook:review'}
      - transition: {status: closed, unassign: true}
```

A notice leaves task ownership unchanged. Resolve a `claim` with `transition`
or `ask`. The engine reports questions, blocks, failures and initiative
closure. Reserve extra [notifications](runtime.md#notification-inbox) for
matters needing attention.

## Questions and answers

When an outcome uses `ask`, the result's `summary` opens the question
description. Explain the goal, the obstacle and the practical effect of
each choice in the user's language. For an open question, explain how the
answer will be used. Keep the question itself short. For example, a summary
could say "The changes are ready on your computer. Publishing lets the team
review them online. Waiting keeps them local for now."

For dashboard buttons, let the schema for `ask.from` accept an object like either example.

```json
{"text": "Publish the branch?", "options": ["Yes", "No"]}
```

```json
{"text": "Which format do you prefer?", "options": ["CSV", "JSON"]}
```

Use distinct choices of at most 80 characters each. The system classifier
requires two choices for every routing question. Other agents can use
a string question for free-form data such as a domain name when their
schema allows it. Users can always type a response. For older workflows
without a summary, the task title provides context. Changing the explanation
does not create a new decision or change the answer options.
Buttons send the position and question version. The node checks that the
question is open and unchanged, then records the literal choice as the
close reason without running the ticket assistant.

Before asking, use `task.py --questions` to check related decisions and
`dependencies.py` to read answers. The default workflow accepts an optional
`decision_key` on binary questions. Identify the specific action, target,
revision and choices. Equal keys can link differently worded questions to
one pending decision. Matching an answered question also requires identical
text and choices. The scope includes the repository and originating initiative
or shared investigation.

`ask` reuses a matching question or creates a Beads `question` with optional
choices, labels `question` and `awaiting-human` and a `question:RUN_ID` marker.
It adds a blocking dependency before reopening and unassigning the original
task. The work label stays in place. The run ends while the task waits.

```mermaid
flowchart TD
    accTitle: Persistent questions
    accDescr: A recorded answer lets a new run resume work after all dependencies close.
    A[Request input] --> B[Find or create question in Beads]
    B --> C[Link dependency and release claim]
    C --> D[User answers and closes question]
    D --> E{Other dependencies open?}
    E -->|Yes| F[Wait for a Beads change]
    F --> E
    E -->|No| G[Task available]
    G --> H[Next agent reads answer]
```

Users can also answer through Beads over SSH. A blank closure needs a
recorded answer before work resumes. The question type and initial label
keep it out of planning.
