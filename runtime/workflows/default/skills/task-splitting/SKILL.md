---
name: task-splitting
description: Plan an initiative as verifiable units with cross-repository dependencies.
---

The root task represents the entire initiative. Read criteria with `parent.py`
and previous answers with `dependencies.py`. Identify repositories under
`/project`. Use `.` for the root or a canonical relative path without spaces
or trailing slash. Check remote names with `git remote` without exposing
credentials. The workflow publishes branches to `origin`. Leave remotes and
worktree preparation to the workflow.

Split the idea until each unit can be implemented, tested and reviewed
independently. Cover every requirement. Give each independent outcome a unit,
even in the same repository. There is no fixed count. Keep code and tests
for a change together. Avoid splitting by file or stage. For example, search
with filters and export might have basic search, filters and export units
with dependencies justified by the code.

- Give the plan a short `title`. Explain what changes and what to preserve
  in `summary`. List concrete overall checks in `acceptance_criteria`.
  Respect the user's criteria.
- Choose `implement` for one indivisible unit only. Include `repo`, testable
  criteria and `subtasks: []`.
- Choose `split` for two or more deliveries. Each child has a unique `key`,
  `title`, `description`, `repo`, `acceptance_criteria` and `depends_on`.
  Make each description self-contained. Specify observable conditions and
  results for that unit only. Avoid wording like “works correctly”.
  Use `repo: null` at the root for multiple repositories.
- List functional prerequisite keys in `depends_on`. If a UI needs an API
  contract, the UI depends on the API key. Avoid cycles and external
  references. Use `[]` for an independent unit.
- Use one consistent name per repository. Declare `write_paths` such as
  ["api/users", "tests/users.py"]. Disjoint scopes use isolated worktrees
  and integrate into one branch and PR. Overlapping or unknown scopes wait
  for earlier writers. Include generated files and lockfiles. Do not invent
  dependencies just because two units belong to the same repository.
- Return `needs_input` with a specific question for missing decisions.
  Return `blocked` with the reason for technical obstacles.

Return only the JSON plan. The `expand` hook creates units, development,
review and verification tickets and dependencies. The publication hook opens
one PR per repository once all units pass verification.

## Contract dependencies

Inspect call sites, schemas, payloads, errors, migrations and versioning.
In every split unit return provides_contracts and requires_contracts as
arrays of lower-case names, using [] when empty. Each changed contract
has exactly one provider. Give it a real artifact, such as a schema,
interface or shared fixtures, plus acceptance tests. The workflow adds
dependencies from every consumer to that provider before ordering writers.

For example, define an orders-api contract first. The server implementation
and the client adapter both require orders-api. They can then work in
parallel against its approved fixtures. If implementation depends on the
other unit beyond that contract, also declare depends_on. Never add a
placeholder contract task when the existing interface remains unchanged.

## Acceptance matrix

List each distinct behavior to verify before assigning work. For criterion
1, a row could use scenario "permission revoked on an open stream", expected
"no further protected events reach the client", check "revoke access during
the stream and send another event". Include applicable success, failure,
boundary, lifecycle and compatibility paths from the request and existing
contract. Several rows may reference one criterion. Avoid catch-all rows.
If one unit would cover several independent surfaces, split them and plan
disjoint tests so their reviews can run concurrently.
