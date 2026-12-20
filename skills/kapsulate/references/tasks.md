# Delegate work and follow it

## Before sending

Use the UUID for a private node and verify the intended checkout. Host
paths outside a share are invisible in the VM. Include the goal, scope,
constraints, acceptance checks and permitted external actions in the message.
Mention whether the work may publish a branch or PR. The default development
workflow includes publication and cleanup. Inspect customized hooks before
relying on them. Runner authentication happens inside the VM.

If a task may exist, find its full ID first. The search matches a literal
substring in IDs, titles and descriptions, including closed tasks. Use a
distinctive ticket key or phrase.

```bash
"$S/tasks.sh" "$N" search "API-471"
"$S/tasks.sh" "$N" board
```

These reads use SSH and may wake the VM. For a passive host check, use
`"$S/node.sh" status "$N"`. A ready channel can still have paused dispatch.

## Submit once

Review the message and send a file or pipe plain text into the helper.
Choose one method per request.

```bash
"$S/tasks.sh" "$N" send request.txt
```

For a follow-up on an existing ticket, set `T` to its exact ID without
the @ prefix. A ticket mention routes the message to a conversation.

```bash
printf 'Add this acceptance check to @%s: reject empty input.\n' "$T" | "$S/tasks.sh" "$N" send
```

The helper calls `kapsulate node send NODE --stdin` once. The limit is
3 MiB of nonblank UTF-8 text including whitespace, with no NUL bytes.
There is no host `send --json`. A message without references normally
creates a task. Group requests can start conversations. Configuration
mentions such as `@hook:review`, `@monitor:NAME` and
`@agent:workflow/reviewer` select the workflow specialist. Keep ticket and
configuration references separate. Check copied text for unintended mentions.

The helper returns JSON with `node`, the original `receipt` and the recognized
`task_id`, `run_id` or `answered` field. Keep the receipt. A task ID identifies
a ticket, a run ID identifies a conversation attempt and `answered`
acknowledges a saved answer. None proves the requested work
finished. On timeout or transport failure the command can still run later.
Search tasks, comments and runs before considering a resend. Every new send
has a new request ID.

## Follow a ticket

Use the specific queries needed. Substitute the full task and run IDs.

```bash
"$S/tasks.sh" "$N" show "$T"
"$S/tasks.sh" "$N" children "$T"
"$S/tasks.sh" "$N" comments "$T"
"$S/tasks.sh" "$N" explain "$T"
"$S/tasks.sh" "$N" runs
"$S/tasks.sh" "$N" runs all
"$S/tasks.sh" "$N" logs "$RUN"
```

Follow children to the active unit or blocker. Check labels, dependencies,
assignment and readiness. For a conversation match the run ID to the reply
in comments and check for failure. Active runs omit waiting retries. For
long work use bounded checks appropriate to the user's request. Stop on
completion, required user input or the agreed deadline. Report the last
observed state if the outcome is pending.

Check the latest attempt, review outcome, tests and PR state separately.
A closed review can lead to another round. An initiative can be waiting
for a merge. Return corrections to the active unit via its ticket ID and
verify the new child before assuming a new review has begun.

## Answer a question

```bash
"$S/tasks.sh" "$N" questions
"$S/tasks.sh" "$N" show "$Q"
"$S/tasks.sh" "$N" answer "$Q" "$ANSWER"
```

Read the full description, options and blocked task before answering.
Use the user's decision or one they authorized you to make. The last
command checks the exact open question, closes it with the supplied reason
and verifies the saved answer. Never use it to bypass an authentication
task or close ordinary work. Recheck the blocked task with `explain`.
Other blockers can remain.
