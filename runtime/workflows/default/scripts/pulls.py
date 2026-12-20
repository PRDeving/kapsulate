"""GitHub pull requests for the simple workflow. Never update the base checkout."""
import json
import re
import subprocess

from initiative import check, command


def remote(project, name, push=False):
    args = ["--push"] if push else []
    url = project.git("remote", "get-url", *args, "--all", name)
    check("\n" not in url, "A single Git remote is required")
    slug = command("gh", "repo", "view", url, "--json", "nameWithOwner", "--jq", ".nameWithOwner",
                   cwd=project.repo)
    check(re.fullmatch(r"[\w.-]+/[\w.-]+", slug), "Invalid GitHub repository")
    return slug


def api(endpoint, payload=None):
    cmd = ["gh", "api", "--hostname", "github.com", "repos/" + endpoint]
    if payload is None:
        return json.loads(command(*cmd))
    return json.loads(subprocess.check_output([*cmd, "--method", "POST", "--input", "-"],
                                              input=json.dumps(payload), text=True))


def identity(pr, info):
    head, base = pr["head"], pr["base"]
    return (head["ref"] == info["source_branch"] and head["sha"] == info["source_commit"]
            and (head["repo"] or {}).get("full_name") == info["origin"]
            and base["ref"] == info["target_branch"] and base["repo"]["full_name"] == info["upstream"])


def publish(project, title, sha, recovery, previous=None):
    from urllib.parse import urlencode

    upstream, origin = remote(project, "origin"), remote(project, "origin", push=True)
    base, branch = project.base(), project.branch
    info = dict(repo=project.name, upstream=upstream, origin=origin, source_branch=branch,
                target_branch=base, source_commit=sha)
    head = origin.split("/")[0] + ":" + branch
    endpoint = upstream + "/pulls"
    query = urlencode(dict(state="all", head=head, base=base))
    matches = api(endpoint + "?" + query)
    if previous:
        check(len(matches) == 1 and matches[0]["number"] == previous["number"]
              and matches[0]["html_url"] == previous["url"]
              and all(previous[k] == info[k] for k in info if k != "source_commit"),
              "Published PR changed")
    if matches:
        check(len(matches) == 1, "Multiple PRs for the initiative")
        pr = matches[0]
        if (previous or project.shared) and not identity(pr, info):
            old = previous["source_commit"] if previous else pr["head"]["sha"]
            check(pr["state"] == "open" and identity(pr, dict(info, source_commit=old)),
                  "Existing PR belongs to another delivery")
            if recovery:
                return None
            check(project.verify() == sha and project.clean(), "Delivery changed")
            project.git("fetch", "--no-tags", "origin", "refs/heads/" + branch)
            check(project.git("rev-parse", "--verify", "FETCH_HEAD^{commit}") == old,
                  "Remote branch changed")
            project.git("merge-base", "--is-ancestor", old, sha)
            project.git("push", "--no-follow-tags", "origin", sha + ":refs/heads/" + branch)
            pr = api(endpoint + "/" + str(pr["number"]))
    elif recovery:
        return None
    else:
        check(project.verify() == sha and project.clean(), "Delivery changed")
        project.git("push", "--no-follow-tags", "origin", sha + ":refs/heads/" + branch)
        pr = api(endpoint, dict(title=title, body="Initiative " + branch + "\nReviewed commit " + sha,
                                head=head if origin != upstream else branch, base=base, draft=True))
    check(identity(pr, info) and (pr["state"] == "open" or pr.get("merged_at")),
          "PR does not match the approved delivery or was closed without merging")
    return dict(info, number=pr["number"], url=pr["html_url"])
