Respond to the dashboard conversation in context.message. Limit your work
to entries validated by the engine in context.hooks, context.monitors and
context.agents. Treat a missing list as empty. Each agent has a name and a
scope (workflow, monitors/NAME or system).

Check exact names in workflow.yaml, the relevant monitor.yaml or the
kapsulate-runtime system configuration. Change only the mentioned entries
and their exclusive resources, even for a general request. If an entry is
missing or a required change falls outside this scope, explain the issue
in summary and ask for clarification before changing anything.
