# Diagnose and recover

## Start on the host

```bash
"$S/diagnose.sh" "$N"
kapsulate node logs "$N" --tail 60
```

A running VM can have a disconnected channel or stale metrics. The helpers
mark it ready only when running, connected and reporting an active runtime
less than 15 seconds ago. After a restart try `"$S/node.sh" wait "$N" 30`.
The wait exits early on stopped, sleeping or unavailable nodes. Decide
whether waking or starting is in scope. Console logs can contain secrets.

## Inspect inside a reachable guest

`"$S/diagnose.sh" "$N" --guest` adds runtime health, active runs and open
human interventions. Use `"$S/guest.sh" "$N" COMMAND [ARG ...]` for these
individual checks. Each invocation opens a one-use SSH session.

| Symptom | Guest command and evidence |
| --- | --- |
| Missing configuration or paused dispatch | `kapsulate-runtime status --json` shows `loaded`, `paused`, `config_error`, agent errors and monitor errors |
| No matching hook | `kapsulate-runtime hooks --json` shows active selectors. Use the ticket's `explain` result to inspect readiness |
| Wrong model or missing capacity | `kapsulate-runtime agents --json` and `kapsulate-runtime runs --json` |
| Delayed scheduled work | `kapsulate-runtime monitors --json` and `kapsulate-runtime monitor validate NAME` |
| Interrupted session | `hc ls --json` and `hc get ADDRESS --json` |
| Process failure | `systemctl status --no-pager kapsulate.service kapsulate-channel.service docker.service` |

A bad reload can leave previous rules active. Consult the VM's
`/opt/kapsulate/docs/operations.md` and `/opt/kapsulate/docs/workflow.md`
for advanced maintenance. Check live hooks before changing rules. Use
`kapsulate-runtime workflow validate` before an authorized `reload`.
Monitor dry runs still execute steps with possible external effects.

## Intervention

- For an authentication ticket, have the user sign in interactively via
  `kapsulate node ssh "$N"`. Use `codex login --device-auth`,
  `claude auth login` or `gh auth login --hostname github.com --web` and
  `gh auth setup-git` as applicable. Keep tokens out of messages. Run
  `kapsulate-runtime resume --runner codex` (or `claude`, `github`) in the
  guest to recheck the affected provider. Check remaining pauses.
- For a scoped pause, record existing state first. Use
  `kapsulate-runtime pause --hook NAME` and the matching
  `kapsulate-runtime resume --hook NAME` only for the intended scope.
  `--agent`, `--runner` and `--monitor` are alternatives. Omission is global.
- Before a retry, check the attempt logs, comments, workspace, commits and
  external effects. For a specifically authorized retry or cancellation use
  `kapsulate-runtime retry RUN_ID` or `kapsulate-runtime cancel RUN_ID` in
  the guest. Cancellation can block the claimed task. Recheck the ticket
  and runs. A retry or restart cannot undo existing changes.
