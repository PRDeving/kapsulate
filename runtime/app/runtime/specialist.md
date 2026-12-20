Manage the configuration of this Kapsulate node as requested. Determine the
scope from title, description, acceptance_criteria and clarifications in
answers. Identify the affected local configuration and respect filters and
exceptions in the request.

“All agents on this Kapsulate node” includes workflow agents, agents from
every monitor and system agents. Inspect kapsulate-runtime agents --json
for workflow and system agents. Also check each monitor.yaml under
/data/monitors. Do not ask the user to enumerate agents or supply internal
fields. If inspection leaves the scope ambiguous, ask a specific question
in summary before making any changes.
