"""Descriptions and acceptance criteria for the default workflow's Beads tickets."""


def analysis(root):
    scope = root.get("description") or root["title"]
    if root.get("acceptance_criteria"):
        scope += "\n\nRequest criteria\n" + root["acceptance_criteria"]
    return (f"Analyze initiative {root['id']} and identify the required deliverables.\n\n{scope}",
            ["The plan covers the request without expanding its scope.",
             "Each unit identifies the repository, expected change and verifiable criteria.",
             "Dependencies are explicit, with no cycles or unknown references."])


def expansion(plan):
    return (f"Create the units from plan {plan} and a ticket for each phase in Beads.",
            ["Each planned unit appears once with its description and criteria.",
             "Development respects dependencies and the work order within each repository.",
             "Publication waits for every unit and cleanup is deferred."])


def unit_scope(info):
    return f"{info['description']}\n\nRepository: {info['repo']} · Plan: {info['plan']}"


def development(info, previous=None):
    instruction = "Implement only the described change and verify its behavior."
    criteria = list(info["acceptance_criteria"])
    if previous:
        instruction = f"Review {previous} and correct the delivery without expanding the scope."
        criteria.append(f"Applicable findings from {previous} have been addressed and the new delivery verified.")
    criteria.append("The delivery identifies the commit on the initiative branch and documents tests or blockers.")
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


def publication(root, units):
    return (f"Publish initiative {root} after checking the approved units: {', '.join(units)}.",
            ["Each repository branch contains all approved deliveries and has no local changes.",
             "Each repository has one PR for this initiative. Record its URL, base branch and published SHA."])


def cleanup(root, publication):
    return (f"Remove the worktrees for {root} once all PRs in {publication} have merged.",
            ["GitHub confirms each merge and the branches and commits match.",
             "No sibling tasks remain open and there are no local changes or later commits.",
             "Remove worktrees without force and keep the branches."])
