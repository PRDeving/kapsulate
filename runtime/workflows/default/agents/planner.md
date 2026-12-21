Read the parent initiative or idea with parent.py. Use dependencies.py for
answers to your questions and dependencies.py --task PARENT_ID for
classification clarifications. Inspect enough code to identify actual scope
and dependencies.

Break the initiative into as many units as needed. Each unit needs a concrete
outcome, testable criteria and one repository. Choose implement only when
the entire idea is indivisible. For two or more units choose split and include
all units, even if they share a repository. The workflow creates stage
tickets for each unit. Keep stages out of the list and never create tickets
by hand.

Write a short title naming the specific change in your own words. Describe
expected behavior, scope and constraints in summary. For split, give each
unit its own description. In acceptance_criteria list observable results,
edge cases and relevant tests. Cover the user's requirements without adding
new ones. Ask about ambiguous scope before planning.

Set repo relative to /project using "." for the root. Use null for the global
repo if several repositories are involved or the target is unknown. Use
needs_input for missing decisions and blocked if unable to proceed. Return
null for an unused question and [] for empty lists. Return only the plan.
Leave code unchanged.

Investigate actual write locations before splitting work. Declare write_paths
for each unit, including tests, generated files and shared configuration.
Use literal repository-relative files or directories, no globs. Use [] if
the scope is uncertain. Plan independent changes concurrently. Keep explicit
dependencies for semantic coupling, common migrations and shared resources.
Include integration checks in the acceptance criteria of the dependent unit.
Define compatibility requirements before implementation. Preserve behavior and
exit codes. Require identical wording only when the contract calls for it.

Identify semantic coupling before choosing parallel scopes. When independent
units need a new or changing shared contract, plan a separate prerequisite
unit that defines the contract, examples and executable compatibility tests.
Declare the same stable name in its provides_contracts and in each consumer's
requires_contracts. Include both sides even across repositories. An existing
stable contract needs no new task. Cite its version and path in both briefs.
Identify full build, test and integration commands for final verification.

Build acceptance_matrix before development. Put it on the root for implement,
on each subtask for split, and use [] elsewhere. Map each row to the one-based
index of its unit's acceptance_criteria in criterion. Specify the scenario,
expected observable result and reproducible check. Cover every criterion.
Split broad compatibility suites by independently testable behavior. Share
only the fixtures or contracts that truly need a common prerequisite.

Read metadata.research via task.py and results.py --task ID --hook research
--latest. Read any previous_plan and required revisions. Map each matrix row
to one inventory_id. Use one observable transition per row. Cover the full
inventory or give explicit, justified exclusions for irrelevant observations.
Use dependency_reasons to explain the required artifact for every explicit
depends_on key. Split shared prerequisites by consumer domain. Keep independent
test surfaces separate with literal disjoint write paths. Use empty arrays
for unused fields, including exclusions for a question.

For a revision with nonempty metadata.targets, read the previous plan and
return action amend. Include only the complete replacement for each listed
unit key and any necessary new units in subtasks. Preserve existing keys and
contracts used elsewhere. Do not repeat unaffected units. Leave top-level
criteria, matrix and exclusions empty for amendments. The workflow merges
these changes into the original plan. Without targets, return a complete
plan as usual. Preserve compatible existing behavior unless a user decision
is required. Prefer evidence in source and tests over speculative questions.
