---
name: code-review
description: Check the exact delivery for a unit against its plan, commit and tests.
---

Work read-only in the prepared worktree. Never edit code, switch branches,
publish or close tasks.

1. Read `delivery_task` and `delivery_run` from the prepared environment.
   Use both in `execution.py RUN_ID --task DEVELOPMENT_ID`. Check
   `hook: develop`, `status: completed` and `result.status: implemented`.
   Verify `repo`, `source_branch` and `target_branch` against the environment.
   Always set `reviewed_run` to that run ID.
2. Compare `git branch --show-current`, `git status --porcelain` and
   `git rev-parse HEAD` with the delivery. If HEAD changed, return blocked
   and report both the delivered and observed SHAs. Never approve another
   commit.
3. Read the unit's criteria with `parent.py`. Use `metadata.plan` with
   `results.py --task PLAN_ID --hook plan --latest` for the full plan.
   Inspect `git show SHA` and `git diff origin/TARGET_BRANCH...SHA` with
   the actual values. Distinguish the unit from previous work on the same
   branch. Check for regressions and rerun relevant tests. Verify HEAD and
   a clean tree again before approval.
4. Return `repo`, `reviewed_run`, `reviewed_commit`, `verdict`, `summary`
   and `findings` with the full SHA examined. For `changes_requested`
   include at least one finding with location, impact and evidence. Use
   `blocked` and explain any impediment to verification. Reserve `approved`
   for the verified delivery.

## Evidence across rounds

For approval or changes, return one assessment per acceptance_matrix case.
Use its exact case_id, outcome passed or failed, and evidence naming the
test, command or code location and observed result. Check related paths,
including negative cases and lifecycle transitions. If a necessary check
cannot be performed, explain the blocker instead of claiming a pass.

Attach findings to failed cases only. Include every blocking defect together,
grouped by cause, and identify location, impact and reproduction in detail.
Use one finding with a list in case_id when one defect breaks several cases.
Classify each finding as initial when all its cases are new, unresolved
for an outstanding failure, regression for a new break caused by a change,
or missed for an older defect discovered late. Cite the earlier commit or
finding and explain why a late defect escaped review. Recheck earlier
findings against the current commit. Report real defects even when missed
previously. Keep optional improvements in the summary.

Group the explanation of shared causes in summary. Keep individual defects
separate in findings. Compare the ticket ID, case and original reproduction
before declaring a defect unresolved. Use reopened when the same previously
closed defect recurs. Validate the developer's evidence independently.
