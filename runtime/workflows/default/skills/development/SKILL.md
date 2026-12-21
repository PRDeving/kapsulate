---
name: development
description: Implement and verify one unit in its prepared worktree.
---

1. Check the prepared `cwd`, `repo`, `source_branch` and `target_branch`
   against `pwd`, `git branch --show-current` and `git status --porcelain`.
   Work only in this checkout. Respect the prepared `write_paths` when
   supplied. Never import another branch or fast-forward the checkout.
   Produce exactly one commit on the prepared revision per round. Return `blocked` with a reason for unrelated changes, an
   unexpected branch or insufficient permissions.
2. Read `acceptance_criteria` and check the unit with `parent.py`. Use
   `metadata.plan` with `results.py --task PLAN_ID --hook plan --latest`
   for the overall plan if needed. Read answers with `dependencies.py`.
   If `task.py` reports `metadata.previous_review`, inspect that ticket with
   `results.py --task REVIEW_ID --hook review --latest`. Verify findings
   and SHA before editing. For a missing decision use `needs_input` with
   a specific question.
3. Limit changes to the unit. Run relevant tests and review the diff before
   committing. Preserve history, the primary checkout and the worktree.
   Leave publication to the workflow.
4. Require a clean tree for `implemented`. Set `source_commit` to the full
   output of `git rev-parse HEAD` and use the supplied branches. Record
   commands and observed results or the specific obstacle in `tests`.
   Never claim an unexecuted test passed.

Return JSON matching the contract. The reviewer owns approval and the
`publish` hook handles publication.

Before editing a correction, compare review_history with acceptance_matrix.
List all paths sharing each defect, including analogous failure and cleanup
paths. Exercise them together. In tests, cite the case IDs, commands and
observed results, including the previously failing examples.
