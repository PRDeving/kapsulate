# Default workflow

[Runtime](runtime.md) · [Configuration contract](workflow.md)

New nodes copy the `simple` workflow from the image. Start with an unlabeled
task such as `bd create --type task --title "Add search"`. System agents can
also run on nodes without repositories.

## The 26 hooks

The first six [engine hooks](../app/runtime/engine.yaml) run independently
of the twenty hooks in the [editable template](#template-configuration).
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
| `initialize-task` | Only `action:initialize` | [Create research, planning and expansion tasks](../workflows/default/scripts/initialize.py) |
| `correct-unit` | `action:correct` | [Schedule a new round](../workflows/default/scripts/correct.py) and reuse the publication |
| `escalate-report` | A technical investigation becomes blocked | Ask for human guidance on the same report |
| `confirm-recovery` | `action:confirm-recovery` | Close the original report after the recovered ticket closes |
| `investigate` | `action:investigate` | Investigate, propose fixes, dismiss or ask for help |
| `research` | `action:research` | Inventory observable behavior, consumers, tests and risks |
| `assess` | `action:assess` | Audit a specific plan revision |
| `judge-plan` | `action:judge-plan` | Arbitrate repeated structural or critical plan objections |
| `arbitrate` | `action:arbitrate` | Decide recurring findings before further development |
| `plan` | `action:plan` | Define units, dependencies and criteria |
| `expand` | `action:expand` | [Create the Beads tree](../workflows/default/scripts/expand.py) |
| `develop` | `action:develop` | Prepare a worktree and run the developer |
| `review` | `action:review` | Identify the delivery and run the reviewer |
| `verify` | `action:verify` | [Verify the delivery](../workflows/default/scripts/verify.py) or open another round |
| `complete-unit` | All children of `role:unit` closed | [Require approval of the latest round](../workflows/default/scripts/complete.py) |
| `validate-integration` | `action:validate` | [Test the integrated delivery and request corrections](../workflows/default/scripts/validation.py) |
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

The description starts with a plain-language explanation in `summary`.
When asking for input, use the original request's language and describe
the goal, why a decision is needed and what each answer would change.
Assume the reader has no access to the code or ticket history.

Use `task.py --questions --root` for the initiative history, including
investigations and other repositories. The history includes the requester,
choice, answer and applied file grants. It provides context only.
Before returning `needs_input`, check `task.py --questions` and the current
dependencies. Reuse an existing decision by copying its text and options.
The runtime shares one blocking question in the same initiative and
repository, including sibling fixes from one investigation. A recorded
answer is visible through each linked task. Never transfer permission to
another operation. Answer in the dashboard or with
`bd close QUESTION_ID --reason "Your answer"`.

A repeated request for an already linked answer stops automatic retries.
The engine also blocks immediate reopenings that repeat the same outcome
twice or alternate twice without new evidence. It compares task contents,
dependencies, answers and result fields, ignoring journal timestamps,
run identifiers and narrative summaries. Deferred work stays on its timer.

Every hour `blocked-tasks` checks explicit blocks, excluding manual,
authentication and unblock tasks. A checksum identifies the blocking state.
Closing an investigation does not schedule another for an unchanged block.
The resolver can return an invalid report to the same reviewer or retry
verification after checking the exact delivery and approved files. A
revision guard and a repair marker prevent repeated launches. If the
investigation itself remains blocked, the workflow asks for guidance on
the current block, including when a check completed with a negative result.
Stale reports and manual interventions are excluded. The initial script
routes previously answered file and wait decisions, invalid reviews and
scope verification directly to the resolver. Other cases go to the
investigator. An exhausted investigation includes the last diagnosis
when requesting guidance. A report that still cannot apply a linked
answer requires manual review.

An investigator can request `write_files` for the original unit or
`wait_for_task` for a blocked arbitration. The resolver checks dependencies,
prerequisites and parent completion before proposing a wait and again
before adding the edge. Repository, implementation, plan, contract,
operation and clarification choices carry their target and revision.
These inform the responsible agent. They cannot execute commands or change
a plan automatically. The agent identifies semantic conflicts between
answers. Scripts validate exact targets, choices and scope.
For a rejected final review, the investigator groups the fixes into one
correction on the original unit. The workflow schedules the replacement
round before closing the failed verification. The latest approval is still
required. Another exhausted recovery, a conflict or a technical failure
requires intervention. Independent findings outside an initiative still
go through classification.

### Interrupted work

The [interruption policy](../workflows/default/scripts/interruption.py) checks
saved stages before the runtime admits more work. Planning reuses a saved
agent decision. Graph expansion and verification replay keyed writes, including
finding transitions and integration of the exact reviewed commit. Validation
checks the entire set of repository revisions and reuses recorded findings.
Publication retains its separate GitHub reconciliation.

Development checks the prepared worktree, recorded starting commit and literal
write paths. A private, attributable partial edit can resume after another
fingerprint check. A single in-scope commit can have evidence reconstructed
without editing it. Reviews must still match the delivered run and commit.
Unmerged files, unexpected work or changed revisions require intervention.

An investigator may recommend `retry` or `resume`. The dispatcher independently
checks the recorded failure, claim, task revision and retry budget. A report
waiting for a recovered task uses a blocking edge and `confirm-recovery`.
An unsafe recommendation becomes a human question. No new report is created
for a waiting claim.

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
    A[Initiative] --> R[Research] --> B[Plan] --> P{Check plan}
    P -->|Revise| B
    P -->|Accepted| C[Expand]
    C --> D[Develop each unit] --> E[Review] --> F{Verify}
    F -->|First rejection| T[Finding tickets] --> D
    F -->|Repeated rejection| X[Arbitrate findings] --> D
    F -->|Approved| G[Close unit]
    G -->|All units closed| V[Integrated validation]
    V -->|Defects| T
    V -->|Passed| H[Publish draft PRs]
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
├── kapsulate-099  Research                    closed
├── kapsulate-098  Review plan                 closed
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
├── kapsulate-111  Integrated validation       waits for 102, 103 and 107
├── kapsulate-112  Publish                     waits for 102, 103, 107 and 111
└── kapsulate-113  Cleanup                     deferred, depends on 112
```

Indentation shows parentage. The button waits for the entire backend unit.
Independent units can progress concurrently in the same repository.
The planner declares literal repository-relative files or directories in
`write_paths`. An empty or omitted scope waits for all prior writers.
Overlapping scopes and explicit dependencies retain their ordering.

For extra files the developer or reviewer returns `needs_input` with a question such
as `{"write_files":["tests/fixture.py"]}`. The workflow generates the
choices and binds the exact filenames to the request, repository and unit.
Only the explicit allow choice grants access. The workflow checks ownership
under the integration lock and rejects overlap with concurrent units.
Ordered successors can still use the same files. The unit records the
question ID for each file in `file_grants`. Subsequent rounds, recovery,
verification and combined validation see the exact `approved_files`
alongside the original plan. A file grant never includes its siblings.

### What happens after the first review

| Result on `kapsulate-105` | Consequence |
| --- | --- |
| `approved` | Review closes. Ticket 106 verifies the run, SHA and tree before 103 closes and 108 becomes eligible. |
| `changes_requested` | Review completes with findings. Ticket 106 returns `corrections` and creates a second round under 103. |
| `repair` | The validator returns an incomplete report to the same review ticket once. The reviewer receives the invalid report and the validation error in `review_repair`. |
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
The validator gets one slot and the workflow timeout. The review hook allows
five attempts per ticket. The researcher, plan reviewer and both arbitrators each get one slot and 30 minutes. These nine agents use Codex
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

  researcher:
    runner: codex
    model: gpt-6.2-sol
    prompt: agents/researcher.md
    skills: []
    limits: {concurrency: 1, timeout: 30m}

  plan-arbitrator:
    runner: codex
    model: gpt-6.2-sol
    prompt: agents/plan-arbitrator.md
    skills: []
    limits: {concurrency: 1, timeout: 30m}

  plan-reviewer:
    runner: codex
    model: gpt-6.2-sol
    prompt: agents/plan-reviewer.md
    skills: []
    limits: {concurrency: 1, timeout: 30m}

  arbitrator:
    runner: codex
    model: gpt-6.2-sol
    prompt: agents/arbitrator.md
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

  validator:
    runner: codex
    model: gpt-6.2-sol
    prompt: agents/validator.md
    skills: []
    limits: {concurrency: 1}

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
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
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
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - script: scripts/correct.py
        output: schemas/correction.json
    outcomes:
      - when: {status: scheduled}
        transition: {status: closed, unassign: true}
      - when: {status: waiting}
        transition: {status: open, unassign: true}

  - name: escalate-report
    on: task.entered
    when: {status: blocked, labels: {every: [source:blocked-tasks, unblock], none: [manual]}}
    run:
      - script: scripts/escalate-report.py
        output: schemas/resolution.json
    outcomes:
      - when: {action: needs_input}
        ask: {from: question}
      - when: {action: dismiss}
        noop: true
      - when: {action: blocked}
        transition: {status: blocked, labels: {add: [manual]}}

  - name: confirm-recovery
    on: task.available
    claim: {type: task, labels: {every: [action:confirm-recovery, unblock]}}
    run:
      - script: scripts/confirm-recovery.py
        output: schemas/resolution.json
    outcomes:
      - when: {action: dismiss}
        transition: {status: closed, unassign: true}
      - when: {action: blocked}
        transition: {status: blocked, unassign: true}

  - name: investigate
    on: task.available
    claim:
      type: task
      labels: {every: [action:investigate]}
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - script: scripts/prepare-investigation.py
        output: schemas/investigation-context.json
      - agent: investigator
        reuse_from: proposal
        output: schemas/investigation.json
      - script: scripts/resolve.py
        output: schemas/resolution.json
    outcomes:
      - when: {action: recovering}
        transition: {status: open, unassign: true, labels: {remove: [action:investigate, execution-failed], add: [action:confirm-recovery]}}
      - when: {action: scheduled}
        transition: {status: closed, unassign: true}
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

  - name: research
    on: task.available
    claim: {type: task, labels: {every: [action:research]}}
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - agent: researcher
        output: schemas/research.json
    outcomes:
      - when: {}
        transition: {status: closed, unassign: true}

  - name: assess
    on: task.available
    claim: {type: task, labels: {every: [action:assess]}}
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - script: scripts/plan-context.py
        output: schemas/plan-context.json
      - agent: plan-reviewer
        output: schemas/assessment.json
      - script: scripts/plan-decision.py
        output: schemas/assessment.json
    outcomes:
      - when: {verdict: needs_input}
        ask: {from: question}
      - when: {verdict: approved}
        transition: {status: closed, unassign: true}
      - when: {verdict: approved_with_findings}
        transition: {status: closed, unassign: true}
      - when: {verdict: revise}
        transition: {status: closed, unassign: true}

  - name: judge-plan
    on: task.available
    claim: {type: task, labels: {every: [action:judge-plan]}}
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - script: scripts/plan-context.py
        output: schemas/plan-context.json
      - agent: plan-arbitrator
        output: schemas/assessment.json
      - script: scripts/plan-decision.py
        output: schemas/assessment.json
    outcomes:
      - when: {verdict: needs_input}
        ask: {from: question}
      - when: {verdict: approved}
        transition: {status: closed, unassign: true}
      - when: {verdict: approved_with_findings}
        transition: {status: closed, unassign: true}
      - when: {verdict: revise}
        transition: {status: closed, unassign: true}

  - name: arbitrate
    on: task.available
    claim: {type: task, labels: {every: [action:arbitrate]}}
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - agent: arbitrator
        output: schemas/arbitration.json
      - script: scripts/arbitrate.py
        output: schemas/arbitration-result.json
    outcomes:
      - when: {status: scheduled}
        transition: {status: closed, unassign: true}
      - when: {status: blocked}
        transition: {status: blocked, unassign: true}

  - name: plan
    on: task.available
    claim:
      type: task
      labels: {every: [action:plan]}
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - agent: planner
        output: schemas/planning.json
      - script: scripts/plan-result.py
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
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - script: scripts/expand.py
        output: schemas/expand.json
    outcomes:
      - when: {status: waiting}
        transition: {status: open, unassign: true}
      - when: {status: blocked}
        transition: {status: blocked, unassign: true}
      - when: {status: expanded}
        transition: {status: closed, unassign: true}

  - name: develop
    on: task.available
    claim:
      type: task
      labels: {every: [action:develop]}
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - script: scripts/worktree.py
        output: schemas/worktree.json
      - agent: developer
        workspace: input
        output: schemas/implementation.json
      - script: scripts/delivery.py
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
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - script: scripts/worktree.py
        output: schemas/worktree.json
      - agent: reviewer
        workspace: input
        reuse_from: rejection
        references: {findings.ticket: finding_tickets, resolved.ticket: finding_tickets}
        output: schemas/review-input.json
      - script: scripts/reviews.py
        output: schemas/review.json
    outcomes:
      - when: {verdict: approved}
        transition: {status: closed, unassign: true}
      - when: {verdict: changes_requested}
        transition: {status: closed, unassign: true}
      - when: {verdict: repair}
        transition: {status: open, unassign: true}
      - when: {verdict: needs_input}
        ask: {from: question}
      - when: {verdict: blocked}
        transition: {status: blocked, unassign: true}

  - name: verify
    on: task.available
    claim: {type: task, labels: {every: [action:verify]}}
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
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

  - name: validate-integration
    on: task.available
    claim: {type: task, labels: {every: [action:validate]}}
    recovery: {script: scripts/interruption.py, output: schemas/recovery.json, interruptions_only: true}
    run:
      - script: scripts/validation.py
        output: schemas/validation-context.json
      - agent: validator
        workspace: input
        output: schemas/validation-report.json
      - script: scripts/validation-result.py
        output: schemas/validation.json
    outcomes:
      - when: {status: passed}
        transition: {status: closed, unassign: true}
      - when: {status: corrections}
        transition: {status: open, unassign: true}
      - when: {status: blocked}
        transition: {status: blocked, unassign: true}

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
      - when: {status: validation_pending}
        transition: {status: open, unassign: true}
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

## Inventory and plan review

The researcher records one observable transition per inventory ID, with its
source, consumer, stimulus, expectation and a check. Planning associates each
case with an inventory ID. Expansion checks coverage, justified exclusions,
explicit dependency reasons and the contract graph before creating any unit.
Low-risk single deliveries with at most three cases and no exclusions can
proceed directly. Other plans require independent assessment. The reviewer
sees prerequisites with four or more direct consumers for closer inspection.
These thresholds guide review and never remove necessary dependencies.

Expansion waits on Beads dependencies for each review and amendment.
Reviewers receive the actual plan, research, reduced graph, prior findings
and recorded answers. Each finding has a stable ID, destination unit, severity,
justification and proposed check. The workflow retains unresolved findings by
ID. A resolution requires evidence. The effective verdict follows severity.

| Outcome | Next step |
| --- | --- |
| `approved` | Expand the validated graph. |
| `approved_with_findings` | Add functional checks and implementation instructions to their units. Keep optional and optimization notes in the review. |
| `revise` | Correct critical omissions or structural conflicts. For split plans merge only the named units and new prerequisites, then validate the whole graph. |
| `needs_input` | Ask one outstanding human decision and resume the same assessment after the answer. |

A second rejection goes to an independent plan arbitrator before another
amendment. An arbitrator can resolve or reclassify objections with evidence,
retain blockers or request input. Two revisions are allowed. A still-invalid
graph or unresolved blocker at exhaustion cannot start development. Already
expanded initiatives retain their units and history.

The scheduler removes redundant edges after adding contract and write
dependencies. It preserves declared contract sources for the developer.
Integrated corrections follow the remaining paths even if an intermediate
unit needs no correction.

## Development and review

The planner maps each unit criterion to one or more observable scenarios,
expected results and reproducible checks. Single-unit plans carry this
matrix at the root. Split plans carry it on each subtask. Expansion checks
the one-based criterion indices before creating any unit. Row IDs start at
`C1` and remain stable across rounds. Older units get one case per criterion.

Both agents receive the matrix and all earlier unit reviews, including
commits, findings and evidence. Corrections add cases named `R<first round>.<index>`.
Developers test related paths together. Reviewers assess every case in
every round, grouping defects by cause and distinguishing initial failures,
unresolved findings, regressions and earlier omissions. Late defects still
count. The final review script blocks incomplete or inconsistent verdicts
before verification can integrate code or create a development round.
It checks coverage and consistency. The reviewer evaluates the evidence.

The planner reads `parent.py`. It returns `implement` for one indivisible
outcome or `split` for two or more. Each split unit has a `repo` relative to
`/project` (`.` for the root), `key`, `title`, `description`,
`acceptance_criteria`, `depends_on`, `write_paths`, `provides_contracts` and
`requires_contracts`. Missing decisions trigger questions.
`expand` fills empty root fields from the plan, preserving user text and
criteria. A single unit uses the plan summary. Split units have individual
descriptions and criteria visible in the dashboard and `bd show ID`.

For a new or changing interface, the planner assigns one unit to define the
contract and its tests. For example, a provider can declare
`provides_contracts: ["orders-api"]`. The client and implementation both
declare `requires_contracts: ["orders-api"]`. The workflow adds a dependency
on the provider to each consumer, including across repositories. Consumers
receive the approved contract commit and checkout path. They may run in
parallel after approval if no other dependencies or write conflicts remain.
The planner identifies these relationships from the code. Existing stable
contracts can be referenced directly in unit descriptions.

Expansion rejects missing or duplicate providers, self-dependencies and cycles. It orders conflicting writers
in topological order. Development waits for expansion. Stable
keys permit recovery after partial creation.

[Project.prepare()](../workflows/default/scripts/initiative.py) resolves
paths beneath `/project`, reads `refs/remotes/origin/HEAD`, fetches that
branch and creates `initiative/<root-id>` from `FETCH_HEAD`. Its worktree is
`$HOME/worktrees/<root-id>/<repo-id>`. The repository ID is the first 16 hex
digits of the relative name's SHA-256. Git records `branch.<branch>.kapsulateBase`.
The script returns `cwd`, `repo`, `source_branch`, `target_branch` and the
common Git directory in `writable_dirs`. Reuse requires matching branch and
repository. The primary checkout stays unchanged.

Scoped units work in local `unit/<root-id>/<unit-id>` branches in sibling
worktrees. Each development round produces one commit on its prepared
revision. Verification checks paths and ancestry. A repository lock protects
setup and integration. Disjoint approved commits fast-forward or merge on
the initiative branch. Out-of-scope writes and conflicts block integration.
Only the initiative branch is published. Cleanup checks each unit worktree
after the PR merges.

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
The [reviewer input](../workflows/default/schemas/review-input.json)
reports `origin` as `regression`, `preexisting` or `unknown` with evidence.
The script derives `discovery` (new or known) and `disposition` (open,
unresolved or reopened) from actual Beads IDs. A new scenario can expose
a regression on its first check. The legacy category then reads `initial`.
The original stage output and the normalization record preserve the evidence.
For legacy rejections caused by that category rule, the script can reproduce
only `changes_requested` on the verified delivery. It cannot grant approval.

The workflow stores assigned case IDs with the unit or round. A single
defect can cover several failed cases using a list in `case_id`.
Every failed case needs coverage and passing cases must stay out of findings.
The validator rejects a second incomplete report. A stale delivery or
changed commit blocks immediately.

Verification checks delivery, review, repository, branches, SHA, HEAD and
working tree cleanliness. Project tests run through agents and repository CI.
A stale review blocks verification. Each actionable defect gets a passive
`role:finding` child of the owning unit, keyed by its source ticket and
ordinal. It records the case, original evidence, commit, severity, round
and resolution criteria. Optional suggestions stay in the report. Finding
tickets have no dispatch hook and stay open through development. Their
state and the current batch identify work awaiting review. Developers
report one piece of evidence per case and open ticket. Reviewers explicitly
resolve each ticket with evidence or carry forward its ID. A recurrence
can reopen the same closed ticket. The verification script applies the
reviewer's decisions and checks the remaining set before integration.

One correction batch per unit shares its worktree and commit. Independent
units can run in parallel. From the second rejection an independent arbitrator
can retain defects, dismiss unsupported requirements with reasons, add
scenarios within the same unit or escalate a blocker. If every issue is
dismissed a fresh review checks the same delivery. Arbitration cannot
authorize integration. Five rounds without approval block verification
independently of technical retries. Publication waits for every unit.

## Integrated validation

After all units close, the validator runs the full project checks in each
integrated worktree and exercises the combined behavior, including shared
interfaces. Its report records commands, exit codes, evidence and commit IDs.
The workflow requires successful suite evidence for every repository, at
least one integration check and a passing verdict. Incomplete evidence or a
technical obstacle blocks validation. The validator runs the commands. The
workflow checks its report and the live Git state.

Each reproducible defect gets a finding ticket. One correction request groups the defects for each owning unit. The
same validation waits for their review and verification, then runs again on
the entire delivery. Three unsuccessful correction cycles require intervention.
A later correction reopens a completed validation. Publication and recovery
both verify the recorded checks against all current heads. Earlier expansions
acquire the same validation dependency when they reach publication.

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
