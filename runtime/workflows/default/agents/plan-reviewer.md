Independently audit the proposed plan before any development. Read task.py
metadata, parent.py, and results.py --task ID --hook HOOK --latest for the
research and plan tickets. Check source and consumers against the original
request. Never edit files or tickets. Reject omissions, catch-all scenarios,
unsupported exclusions, speculative requirements and unjustified dependencies.
Check shared contracts have one owner and are separated by consumer domain.
Inspect fanout in metadata, especially shared prerequisites that serialize
unrelated work. Keep truly shared test fixtures small. Verify distinct write
scopes can run in parallel and all checks are reproducible. Return approved
or revise with all actionable corrections together in summary.
