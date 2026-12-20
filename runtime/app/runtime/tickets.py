"""Resolve assistant targets in Beads and validate the entire plan before writing."""
import json
import re

from . import beads
from .config import require
from .references import ticket_mentions as mentions


GROUP_ACTIONS = ("append", "append_criteria", "comment")
TICKET_ACTIONS = (*GROUP_ACTIONS, "create_task", "create_operation", "create_correction", "answer", "close",
                  "reopen", "delete", "delete_tree", "none")


class Busy(Exception):
    """A selected ticket belongs to another live run."""


def answer_choice(message, busy):
    # Never route a label supplied by an agent through the prompt interpreter.
    match = re.fullmatch(r"/kapsulate-answer @([a-zA-Z0-9][a-zA-Z0-9_.-]{0,199}) ([a-f0-9]{64}) ([12])", message)
    require(match, "Request rejected (invalid answer)")
    key, version, choice = match.groups()
    require(not busy([key]), "Request rejected (question in use)")
    rows = beads.bd("show", key)
    require(rows and len(rows) == 1 and rows[0]["id"] == key, "Request rejected (unknown question)")
    issue = rows[0]
    question = beads.binary_question(issue)
    require(question.get("question_version") == version and issue.get("revision") is not None,
            "Request rejected (question changed or closed)")
    answer = question["question_options"][int(choice) - 1]
    try:
        beads.bd("close", key, "--reason", answer, "--if-revision", issue["revision"], actor="kapsulate-user", raw=True)
    except beads.Stale as exc:
        raise ValueError("Request rejected (question changed or closed)") from exc
    return {"answered": key}


def group_request(message):
    # Leave ordinary development briefs on the new-task path.
    text = " ".join(message.lower().split())
    operation = r"\b(?:add|append|include|comment|annotate)\b"
    target = (r"\b(?:to|on|in|description of|acceptance criteria of) "
              r"(?:(?:all (?:the )?|the )(?:[\w-]+ )*(?:sub)?(?:tickets|tasks)"
              r"|each (?:[\w-]+ )*(?:sub)?(?:ticket|task))\b")
    return bool(re.search(operation, text) and re.search(target, text))


def receipt(run_id, ids):
    return dict(run_id=run_id, tickets=ids) if ids else dict(run_id=run_id, tickets=[], group=True)


def conversation_comment(key, run_id, text, reply_to=None, failed=False):
    """A restart can happen between the Beads write and the local checkpoint."""
    actor = run_id if reply_to else "kapsulate-user"
    record = dict(kapsulate=1, run_id=run_id, kind="reply" if reply_to else "prompt",
                  reply_to=reply_to, text=text)
    if failed:
        record["failed"] = True
    body = json.dumps(record, ensure_ascii=False)
    comments = beads.bd("comments", key) or []
    if reply_to and not any(c["id"] == reply_to for c in comments):
        # A removed or recreated ticket no longer contains our prompt.
        return
    for comment in comments:
        if comment["author"] == actor and comment["text"] == body:
            return comment["id"]
    return beads.add_comment(key, body, actor)["id"]


def publish_prompts(run):
    run["prompt_ids"] = {
        key: conversation_comment(key, run["run_id"], run["context"]["message"])
        for key in run["tickets"]
    }


def publish_replies(run):
    status = run["reply_status"]
    if status == "completed":
        text = run["result"]["summary"]
    elif status == "stale":
        text = "A ticket changed during the operation. Check the board before retrying."
    elif run["error"]["type"] == "ticket_busy":
        text = "Another agent is working on the ticket. Resubmit when it finishes."
    else:
        # Raw diagnostics can include credentials or internal agent output.
        text = "The agent could not complete the operation. Review the result before retrying."
    for key, parent in run["prompt_ids"].items():
        try:
            conversation_comment(key, run["run_id"], text, parent, failed=status != "completed")
        except RuntimeError:
            # A ticket may also have been deleted outside this run. Retry
            # genuine delivery failures without losing the other replies.
            if any(row["id"] == key for row in beads.bd("list", "--all", "--limit", 0) or []):
                raise


def snapshot(ids):
    if not ids:
        return []
    require(all(len(key) <= 200 for key in ids), "Ticket ID too long")
    try:
        rows = beads.bd("show", *ids) or []
    except RuntimeError as exc:
        raise ValueError("Could not retrieve tickets") from exc
    # bd show also accepts abbreviated IDs. Never act on a fuzzy match.
    by_id = {row["id"]: row for row in rows}
    require(set(ids) == set(by_id), "Some tickets do not belong to this node")
    fields = ("id", "issue_type", "title", "description", "status", "labels", "assignee",
              "acceptance_criteria", "close_reason", "revision", "parent")
    tasks = []
    for key in ids:
        row = by_id[key]
        task = {field: row.get(field) for field in fields}
        task["repo"] = (row.get("metadata") or {}).get("repo")
        tasks.append(task)
    return tasks


def tree(root):
    # Beads follows parent-child links recursively, excluding ordinary blockers.
    preview = beads.bd("delete", root, "--cascade", "--dry-run")
    ids = preview.get("would_delete_ids") or []
    require(preview.get("dry_run") and root in ids and len(set(ids)) == preview.get("would_delete"),
            "Could not verify the subtask tree")
    return ids


def tree_snapshots(tasks, rows):
    """Freeze descendants without predicting which action the assistant will choose."""
    children = {}
    for row in rows:
        if row.get("parent"):
            children.setdefault(row["parent"], []).append(row["id"])
    revisions = {t["id"]: t["revision"] for t in tasks}
    trees = {}
    descendants = set()
    for root in revisions:
        pending = [root]
        members = set()
        while pending:
            key = pending.pop()
            if key not in members:
                members.add(key)
                pending.extend(children.get(key, ()))
        trees[root] = members
        descendants.update(members)
    for task in snapshot(sorted(descendants - revisions.keys())):
        revisions[task["id"]] = task["revision"]
    return {root: {key: revisions[key] for key in members} for root, members in trees.items()}


def correction_units(ids, rows):
    """Only expose units of the mentioned initiative, or the enclosing unit of a phase."""
    by_id = {row["id"]: row for row in rows}
    units = []
    for unit in rows:
        if "role:unit" not in (unit.get("labels") or []):
            continue
        meta = unit.get("metadata") or {}
        root = by_id.get(unit.get("parent"), {})
        if ("role:initiative" not in (root.get("labels") or []) or root["status"] != "open"
                or meta.get("initiative") != root["id"] or not meta.get("repo")):
            continue
        for key in ids:
            ref = by_id.get(key, {})
            parent = ref.get("parent")
            if key in (root["id"], unit["id"]) or parent == unit["id"] or (
                    parent == root["id"] and "role:unit" not in (ref.get("labels") or [])):
                units.append(dict(reference=key, initiative=root["id"], unit=unit["id"],
                                  title=unit["title"], description=unit.get("description"),
                                  repo=meta["repo"], status=unit["status"]))
    return units


def conversation(message, ids, *, corrections=False):
    if not ids:
        rows = beads.bd("list", "--all", "--limit", 0) or []
        tasks = snapshot([row["id"] for row in rows if row["issue_type"] == "task"])
        return dict(tickets=[], context=dict(message=message, group=True, tickets=tasks,
                                             permissions=list(GROUP_ACTIONS)))

    tasks = snapshot(ids)
    rows = beads.bd("list", "--all", "--limit", 0) or []
    context = dict(message=message, permissions=list(TICKET_ACTIONS), tickets=tasks)
    units = correction_units(ids, rows) if corrections else []
    if units:
        context["correction_units"] = units
    else:
        context["permissions"].remove("create_correction")
    return dict(tickets=ids, trees=tree_snapshots(tasks, rows), context=context)


def create_request(run, result, correction=None):
    message = run["context"]["message"]
    title = message.strip().splitlines()[0][:100]
    request = dict(key=run["request_id"], title=title, description=message,
                   metadata=dict(references=run["tickets"]))
    options = {"from": "requests", "identity": "key", "duplicate": "ignore"}
    parent = None
    if correction:
        parent = correction["unit"]
        request["metadata"].update(unit=parent, initiative=correction["initiative"])
        options["labels"] = {"add": ["action:correct"]}
    ids = beads.create_tasks(options, {"requests": [request]}, run, parent=parent)
    run["reported_tasks"] = ids
    result["summary"] = (f"Correction · {ids[0]} in unit {parent}." if parent else
                         f"Task · {ids[0]}. References are unchanged.")


def check_revisions(revisions):
    for task in snapshot(list(revisions)):
        if task["revision"] is None or task["revision"] != revisions[task["id"]]:
            raise beads.Stale(task["id"])


def apply(run, result, busy):
    actions = result["actions"]
    changes = [a for a in actions if a["action"] != "none"]
    if not changes:
        return
    context = run["context"]
    expected = {t["id"]: t for t in context["tickets"]}
    selected = {a["id"] for a in actions}
    require(len(actions) == len(selected) and selected <= expected.keys(), "Unknown or duplicate ticket ID")
    allowed = GROUP_ACTIONS if context.get("group") else TICKET_ACTIONS
    require(all(a["action"] in allowed and a["action"] in context.get("permissions", allowed) for a in actions),
            "Action not allowed for these tickets")
    if not context.get("group"):
        require(selected == expected.keys(), "The agent must identify each mentioned ticket exactly once")

    revisions = {key: expected[key]["revision"] for key in selected}
    if any(a["action"] == "create_correction" for a in changes):
        require(len(changes) == 1, "A correction requires a single unit")
        item = changes[0]
        target = next((u for u in context.get("correction_units", [])
                       if u["reference"] == item["id"] and u["unit"] == item["text"]), None)
        require(target, "Unit unrelated to the reference")
        check_revisions(revisions)
        rows = beads.bd("list", "--all", "--limit", 0) or []
        if target not in correction_units([item["id"]], rows):
            raise beads.Stale(target["unit"])
        siblings = [row for row in rows if row.get("parent") == target["initiative"]]
        publications = [row for row in siblings if "action:publish" in (row.get("labels") or [])]
        cleanups = [row for row in siblings if "action:cleanup" in (row.get("labels") or [])]
        require(len(publications) == len(cleanups) == 1, "Missing initiative delivery")
        publication, cleanup = publications[0], cleanups[0]
        if (publication["status"] not in ("open", "closed") or cleanup["status"] != "deferred"
                or busy([target["unit"], target["initiative"], publication["id"], cleanup["id"]])):
            raise Busy("Delivery is changing")
        create_request(run, result, target)
        if publication["status"] == "open":
            # Keep publication behind this request even when its unit has already closed.
            beads.bd("dep", "add", publication["id"], run["reported_tasks"][0], raw=True)
        return
    if any(a["action"] in ("create_operation", "create_task") for a in changes):
        require(len(changes) == 1 and not changes[0]["text"].strip(),
                "Creation requires a single request that leaves references unchanged")
        check_revisions(revisions)
        create_request(run, result)
        return

    deletes = set()
    writes = {a["id"] for a in changes}
    for item in changes:
        key, op, text = item["id"], item["action"], item["text"].strip()
        task = expected[key]
        if op in ("delete", "delete_tree"):
            require(not text, "Deletion does not accept text")
            deletes.add(key)
            if op == "delete_tree":
                original = run.get("trees", {}).get(key)
                require(original, "Missing subtask tree snapshot")
                if set(tree(key)) != original.keys():
                    raise beads.Stale(key)
                for child, revision in original.items():
                    if revisions.setdefault(child, revision) != revision:
                        raise beads.Stale(child)
                deletes.update(original)
            continue
        require(text and "\x00" not in text, "Missing action text")
        if op in ("answer", "close"):
            require(task["status"] != "closed" and (task["issue_type"] == "question") == (op == "answer"),
                    "Incompatible ticket closure")
        if op == "reopen":
            require(task["status"] == "closed", "Ticket already open")

    require(all(a["id"] not in deletes or a["action"] in ("delete", "delete_tree") for a in actions),
            "Incompatible actions in the subtask tree")
    if busy(writes | deletes):
        raise Busy("Ticket in progress")
    check_revisions(revisions)

    actor = run["run_id"]
    for item in changes:
        key, op, text = item["id"], item["action"], item["text"].strip()
        if op in ("append", "append_criteria"):
            field, flag = ("description", "--description") if op == "append" else ("acceptance_criteria", "--acceptance")
            old = expected[key].get(field) or ""
            value = old + ("\n\n" if old else "") + text
            beads.bd("update", key, flag, value, "--if-revision", revisions[key], actor=actor, raw=True)
        if op == "comment":
            beads.add_comment(key, text, actor, raw=True)
        if op in ("answer", "close", "reopen"):
            beads.bd("reopen" if op == "reopen" else "close", key, "--reason", text,
                     "--if-revision", revisions[key], actor=actor, raw=True)
    if deletes:
        # Freeze the checked IDs. A late child must never join the deletion.
        ids = sorted(deletes)
        guard = ["--if-revision", revisions[ids[0]]] if len(ids) == 1 else []
        beads.bd("delete", *ids, "--force", *guard, actor=actor, raw=True)
        for key in deletes:
            run.get("prompt_ids", {}).pop(key, None)
        if writes <= deletes:
            result["summary"] = f"Deleted tickets ({len(ids)}) · " + ", ".join(ids)
    elif context.get("group"):
        result["summary"] = f"Updated tasks ({len(writes)}) · " + ", ".join(sorted(writes))
