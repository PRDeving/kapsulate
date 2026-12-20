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
