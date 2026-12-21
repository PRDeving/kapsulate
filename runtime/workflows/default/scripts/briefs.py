"""Descriptions and acceptance criteria for the default workflow's Beads tickets."""


def analysis(root):
    scope = root.get("description") or root["title"]
    if root.get("acceptance_criteria"):
        scope += "\n\nRequest criteria\n" + root["acceptance_criteria"]
    return (f"Analyze initiative {root['id']} and identify the required deliverables.\n\n{scope}",
            ["The plan covers the request without expanding its scope.",
             "Each independently testable unit has a repository and scenarios for every criterion.",
             "Shared contracts have one defining unit and all consumers identify it.",
             "Dependencies are explicit, with no cycles or unknown references."])


def expansion(plan):
    return (f"Create the units from plan {plan} and a ticket for each phase in Beads.",
            ["Each planned unit appears once with its description and criteria.",
             "Development respects dependencies and the work order within each repository.",
             "Integrated validation waits for every unit and must pass before publication."])


def unit_scope(info):
    paths = info.get("write_paths")
    scope = f"\nWrite scope: {paths}" if paths else ""
    for i, row in enumerate(info.get("acceptance_matrix", []), 1):
        scope += (f"\nC{i} (criterion {row['criterion']}) {row['scenario']} → "
                  f"{row['expected']} — {row['check']}")
    if info.get("provides_contracts"):
        scope += f"\nDefine and test contracts: {info['provides_contracts']}"
    if info.get("requires_contracts"):
        scope += f"\nConsume the approved contracts: {info['requires_contracts']}"
    return f"{info['description']}{scope}\n\nRepository: {info['repo']} · Plan: {info['plan']}"


def development(info, previous=None):
    instruction = "Implement only the described change and verify its behavior."
    criteria = list(info["acceptance_criteria"])
    if previous:
        instruction = f"Review {previous} and correct the delivery without expanding the scope."
        criteria.append(f"Applicable findings from {previous} have been addressed and the new delivery verified.")
    criteria.append("The delivery identifies the commit on the prepared branch and documents tests or blockers.")
    return (instruction + "\n\n" + unit_scope(info), criteria)


def review(info, development):
    return (f"Review the commit delivered in {development} against each unit criterion. "
            "Check the diff and tests without modifying the code.\n\n" + unit_scope(info),
            [*info["acceptance_criteria"],
             "The verdict identifies the reviewed run and commit. Each violation has supporting evidence."])


def verification(info, development, review):
    return (f"Compare delivery {development} with review {review} before closing the unit.\n\n"
            + unit_scope(info),
            ["Approval must refer to the same repository, run and commit as the delivery.",
             "Accept the unit only with a clean worktree and HEAD at the approved commit.",
             "If changes are needed, start another round or record the blocker when the limit is reached."])


def validation(root, units):
    return (f"Validate the integrated initiative {root} across all units: {', '.join(units)}.",
            ["Run the full project checks on every integrated branch and test shared contracts.",
             "Verify the original requirements and report commands, results and exact Git revisions.",
             "Route reproducible defects to their owning units and revalidate the entire delivery."])


def publication(root, units):
    return (f"Publish initiative {root} after checking the approved units: {', '.join(units)}.",
            ["Each repository branch contains all approved deliveries and has no local changes.",
             "Integrated validation passed on exactly the commits being pushed.",
             "Each repository has one PR for this initiative. Record its URL, base branch and published SHA."])


def cleanup(root, publication):
    return (f"Remove the worktrees for {root} once all PRs in {publication} have merged.",
            ["GitHub confirms each merge and the branches and commits match.",
             "No sibling tasks remain open and there are no local changes or later commits.",
             "Remove worktrees without force and keep the branches."])
