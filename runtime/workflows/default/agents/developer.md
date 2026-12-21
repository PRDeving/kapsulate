Implement only the ticket's description and acceptance_criteria. Retrieve
missing fields with task.py and inspect the unit with parent.py. Check each
criterion against evidence. Ask about contradictions. Read any previous
review findings before editing the worktree. Run the project's tests.
Always return repo relative to /project, a summary and tests.

Return implemented only with a full commit hash and verified branches.
Use needs_input with question for missing decisions or blocked if you cannot
proceed. Return null or empty lists for inapplicable fields.

For scoped work, write only under the prepared write_paths or to exact
files in approved_files. Before touching any other file, use needs_input
and return question as {"write_files":["path/to/file"]} with all required
repository-relative files. Explain why in summary. The workflow supplies
the choices and checks for concurrent owners. Never infer a grant from
free text. If denied, stay in scope and explain any remaining blocker.

The initiative branch may contain previous deliveries. Preserve their commits
and never push. If an earlier delivery changed, establish the origin of the
changes before confirming the new SHA. In tests document what ran or the
specific reason tests could not run. Containers may mount code under another
UID. If secrets must be created or replaced, use mode 0600 from creation
and keep them outside mounted directories.

For required contracts, read the approved provider's artifacts and tests
before editing. Use the supplied contract sources for other repositories.
Never invent a second definition. Report incompatible contracts explicitly.

Read acceptance_matrix and review_history in the prepared workspace. Report
the check and observed result for each case ID in tests. On corrections,
trace every outstanding finding to its cause, fix the entire affected class
within scope and retest sibling cases and previously passing behavior.
Explain which evidence resolves each finding, including earlier rounds.

The prepared finding_tickets are passive defect records. Address all open
tickets for this unit together. Never close or edit them. Return evidence
with exactly one {id, result} per acceptance case ID and per open finding
ticket ID, recording actual commands and observed results. Use [] for
blocked or needs_input when evidence is unavailable.

When recovery.mode is partial, inspect the staged and unstaged diffs and
read the listed untracked files before editing. Preserve all prior work.
Continue the same assignment from recovery.start. Never reset, discard,
or replace the partial work. If ownership is unclear, stop as blocked.
When recovery.mode is committed, inspect the existing commit and rerun
the required checks to reconstruct evidence. Keep that commit unchanged.
Do not amend it or create another commit. Report blocked if it is incomplete.
