"""The only writer of automatic task changes. Never edit Dolt directly."""
import hashlib
import json
import tempfile
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import subprocess
from graphlib import TopologicalSorter

from .config import change, matches, require, valid, seconds

TITLE_BYTES = 500  # Beads 1.4 counts UTF-8 bytes, including the ellipsis.
AWAITING_HUMAN = "awaiting-human"


def short_title(text):
    require(isinstance(text, str) and text.strip(), "Empty title")
    if len(text.encode()) <= TITLE_BYTES:
        return text
    first = text.strip().splitlines()[0]
    prefix = first.encode()[:TITLE_BYTES - len("…".encode())]
    return prefix.decode(errors="ignore").rstrip() + "…"


def task_text_args(item):
    title = short_title(item["title"])
    description = item.get("description", "")
    if title != item["title"] and item["title"] not in description:
        description = item["title"] + ("\n\n" + description if description else "")
    return ["--title", title, "--description", description]


class Stale(Exception):
    """The owner or revision changed. Do not retry the transition."""


def bd(*args, actor="kapsulate-runtime", raw=False, stdin=None):
    cmd = ["bd", "--actor", actor, *map(str, args)]
    if not raw:
        cmd.append("--json")
    # Linux limits individual argv entries. Move bulky Beads fields to native
    # file inputs, without shortening the task or the agent's result.
    with ExitStack() as stack:
        for index in range(4, len(cmd)):
            value = cmd[index]
            if len(value.encode()) < 64 * 1024:
                continue
            flag = cmd[index - 1]
            if args[0] in ("create", "update") and flag == "--description":
                cmd[index - 1:index + 1] = ["--body-file", "-"]
                stdin = value
            elif args[0] in ("create", "update") and flag == "--metadata":
                source = stack.enter_context(tempfile.NamedTemporaryFile(mode="w", encoding="utf-8"))
                source.write(value)
                source.flush()
                cmd[index] = "@" + source.name
        p = subprocess.run(cmd, input=stdin, text=True, capture_output=True, timeout=45)
    if p.returncode == 13:
        raise Stale(p.stderr)
    if p.returncode:
        raise RuntimeError(f"bd {args[0]}: {p.stderr or p.stdout}")
    return p.stdout.strip() if raw else json.loads(p.stdout or "null")


def setup():
    bd("config", "set", "events-journal", "true", raw=True)
    old = bd("config", "get", "types.custom", raw=True)
    types = [] if "(not set)" in old else old.split(",")
    if "question" not in types:
        bd("config", "set", "types.custom", ",".join(types + ["question"]), raw=True)


def events(cursor):
    data = bd("events", "tail", "--since", cursor, "--limit", 200, "--json", raw=True)
    return [json.loads(line) for line in data.splitlines()]


def show(task):
    return bd("show", task)[0]


def history(task):
    records = []
    for comment in bd("comments", task) or []:
        try:
            record = json.loads(comment["text"])
        except (ValueError, KeyError):
            continue
        if (isinstance(record, dict) and record.get("kapsulate") == 1
                and record.get("run_id") == comment.get("author") and record.get("status")):
            records.append(record)
    return records


def add_comment(task, text, actor, *, raw=False):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as source:
        source.write(text)
        source.flush()
        return bd("comments", "add", task, "--file", source.name, actor=actor, raw=raw)


def publish(task, record):
    if any(item["run_id"] == record["run_id"] and item["status"] == record["status"]
           for item in history(task)):
        return
    add_comment(task, json.dumps(dict(record, kapsulate=1), ensure_ascii=False),
       actor=record["run_id"], raw=True)


def ready(selector, owner=None):
    args = ["ready", "--limit", 0]
    for key in ("type", "priority", "sort"):
        if key in selector:
            args.extend(["--" + key, selector[key]])
    for key, flag in (("every", "--label"), ("none", "--exclude-label"), ("any", "--label-any")):
        for label in selector.get("labels", {}).get(key, []):
            args.extend([flag, label])
    if owner:
        return bd(*args, "--claim", actor=owner) or []
    return bd(*args, "--unassigned") or []


def questions(task):
    for dep in task.get("dependencies", []):
        if dep.get("issue_type") == "question" and dep.get("dependency_type") == "blocks":
            yield show(dep["id"])


def unanswered(task):
    return any(q["status"] != "closed" or not q.get("close_reason", "").strip() for q in questions(task))


def answers(task):
    return [dict(question=(q.get("metadata") or {}).get("question_text", q["title"]),
                 answer=q["close_reason"]) for q in questions(task)
            if q["status"] == "closed" and q.get("close_reason")]


def claim(selector, owner, candidates):
    # Filters not expressible in bd ready (e.g. count) need a named reservation.
    use_id = "count" in selector.get("labels", {}) or any(not valid(t.get("labels", [])) for t in candidates)
    if use_id:
        for task in candidates:
            if matches(selector, task) and not unanswered(show(task["id"])):
                bd("update", task["id"], "--claim", actor=owner, raw=True)
                return show(task["id"])
        return None
    rows = ready(selector, owner)
    return show(rows[0]["id"]) if rows else None


def update(task, transition, owner=None, *, actor=None, assign=None):
    assignee = task.get("assignee", "")
    if owner and (assignee != owner or task["status"] != "in_progress"):
        raise Stale(task["id"])
    args = ["update", task["id"], "--if-status", task["status"], "--if-assignee", assignee,
            "--if-revision", task["revision"]]
    if "status" in transition:
        args.extend(["--status", transition["status"]])
    if "defer" in transition:
        until = datetime.now(timezone.utc) + timedelta(seconds=seconds(transition["defer"]))
        args.extend(["--defer", until.isoformat(timespec="seconds")])
    if assign:
        args.extend(["--assignee", assign])
    if transition.get("unassign"):
        args.extend(["--assignee", ""])
    before = set(task.get("labels", []))
    after = set(change(before, transition.get("labels", {})))
    require(valid(after), f"Duplicate prefixes: {after}")
    for value in before - after:
        args.extend(["--remove-label", value])
    for value in after - before:
        args.extend(["--add-label", value])
    if len(args) > 8:
        # bd 1.4 requires a field mutation for CAS, even on a labels-only change.
        if "status" not in transition and not transition.get("unassign"):
            args.extend(["--status", task["status"]])
        bd(*args, actor=owner or actor or "kapsulate-runtime", raw=True)


def acceptance_args(item):
    """Expose structured criteria through Beads' native text field."""
    if "acceptance_criteria" not in item:
        return []
    value = item["acceptance_criteria"]
    if isinstance(value, list):
        require(all(isinstance(line, str) and line.strip() for line in value), "Empty criterion")
        value = "\n".join("- " + line.strip() for line in value)
    require(isinstance(value, str) and value.strip(), "Invalid acceptance criteria")
    return ["--acceptance", value.strip()]


def split(task, run_id, children, options, *, labels_by_key=None, initial_status="blocked"):
    by_key = {child["key"]: child for child in children}
    graph = {key: list(item.get("depends_on", [])) for key, item in by_key.items()}
    require(bool(children) and len(by_key) == len(children), "Invalid subtask keys")
    order = list(TopologicalSorter(graph).static_order())
    require(set(order) == set(by_key), "Unknown dependency")
    if "serial_by" in options:
        previous = {}
        for key in order:
            group = by_key[key][options["serial_by"]]
            require(isinstance(group, str) and group.strip(), "Empty execution group")
            if group in previous and previous[group] not in graph[key]:
                graph[key].append(previous[group])
            previous[group] = key
    ids = {}
    for item in children:
        acceptance_args(item)
    for child in bd("children", task) or []:
        meta = child.get("metadata") or {}
        if meta.get("split_run") == run_id:
            ids[meta["key"]] = child["id"]
    for key in order:
        if key in ids:
            continue
        item = by_key[key]
        meta = dict(item, split_run=run_id, split_parent=task)
        args = ["create", "--parent", task, "--no-inherit-labels", "--type", options.get("type", "task"),
                "--status", initial_status, *task_text_args(item),
                "--metadata", json.dumps(meta), *acceptance_args(item)]
        for dep in graph[key]:
            args.extend(["--deps", ids[dep]])
        labels = labels_by_key[key] if labels_by_key else change([], options.get("labels", {}))
        for label in labels:
            args.extend(["--labels", label])
        ids[key] = bd(*args)["id"]
    for key in order:
        child = show(ids[key])
        if child["status"] == initial_status and not child.get("assignee"):
            update(child, {"status": "open"})
    return [ids[key] for key in order]


def binary_question(issue):
    """Expose only the choices and bind each click to the question as displayed."""
    if issue.get("issue_type") != "question" or issue.get("status") in (None, "closed"):
        return {}
    metadata = issue.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    options = metadata.get("question_options")
    if not (isinstance(options, list) and len(options) == 2 and
            all(isinstance(s, str) and 0 < len(s) <= 80 and s == s.strip() and s.isprintable() for s in options)
            and options[0].casefold() != options[1].casefold()):
        return {}
    text = metadata.get("question_text") or issue.get("title")
    if not isinstance(text, str) or not text.strip():
        return {}
    content = json.dumps([issue.get("title"), text, issue.get("description"), issue.get("updated_at"), options])
    return dict(question_text=text, question_options=options,
                question_version=hashlib.sha256(content.encode()).hexdigest())


def decision_scope(task):
    """Sibling deliveries from one investigation share its decision context."""
    meta = task.get("metadata") or {}
    root = meta.get("initiative") or meta.get("split_parent") or task["id"]
    source = show(root) if root != task["id"] else task
    origin = (source.get("metadata") or {}).get("kapsulate_origin") or {}
    scope = origin.get("scope") or {}
    if scope.get("hook") == "investigate" and scope.get("task"):
        root = scope["task"]
    return [root, meta.get("repo")]


def root_questions(task):
    """Read-only context. Inclusion here does not grant consent across scopes."""
    rows = {r["id"]: r for r in bd("list", "--all", "--limit", 0) or []}
    rows[task["id"]] = task

    def root(key):
        seen = set()
        while key in rows and key not in seen:
            seen.add(key)
            row = rows[key]
            meta = row.get("metadata") or {}
            scope = (meta.get("kapsulate_origin") or {}).get("scope") or {}
            parent = (meta.get("blocked_task") or meta.get("initiative") or meta.get("split_parent")
                      or row.get("parent") or next((d["depends_on_id"] for d in row.get("dependencies", [])
                                                  if d.get("type") == "parent-child"), None)
                      or (scope.get("task") if scope.get("hook") == "investigate" else None))
            if not parent or parent == key:
                break
            key = parent
        return key

    origin = root(task["id"])
    related = {key for key in rows if root(key) == origin}
    owners, grants = {}, {}
    for key in related:
        row = rows[key]
        for dep in row.get("dependencies") or []:
            if dep.get("type", dep.get("dependency_type")) == "blocks":
                owners.setdefault(dep.get("depends_on_id", dep.get("id")), []).append(key)
        for name, question in (row.get("metadata") or {}).get("file_grants", {}).items():
            grants.setdefault(question, []).append(name)
    for key, row in rows.items():
        if row.get("issue_type") != "question":
            continue
        meta = row.get("metadata") or {}
        scope = meta.get("decision_scope") or [None, None]
        if key not in owners and scope[0] not in related:
            continue
        yield dict(id=key, text=meta.get("question_text") or row["title"], status=row["status"],
                   options=meta.get("question_options", []), decision_key=meta.get("decision_key"),
                   answer=row.get("close_reason") if row["status"] == "closed" else None,
                   created_at=row.get("created_at"), scope=scope, tasks=sorted(owners.get(key, [])),
                   decision=meta.get("decision"), applied_files=sorted(grants.get(key, [])))


def legacy_decisions():
    # Earlier releases recorded only a blocking edge. Resolve the original
    # requester from that edge rather than guessing from the question title.
    owners = {}
    for task in bd("list", "--all", "--type", "task", "--limit", 0) or []:
        for dep in task.get("dependencies") or []:
            if dep["type"] == "blocks":
                owners.setdefault(dep["depends_on_id"], task)
    return owners


def decisions(scope):
    legacy = None
    for row in bd("list", "--all", "--type", "question", "--limit", 0) or []:
        fields = row.get("metadata") or {}
        if AWAITING_HUMAN not in row.get("labels", []):
            continue
        context = fields.get("decision_scope")
        if context is None:
            if legacy is None:
                legacy = legacy_decisions()
            if row["id"] not in legacy:
                continue
            context = decision_scope(legacy[row["id"]])
        if context != scope:
            continue
        if row["status"] == "closed" and not (row.get("close_reason") or "").strip():
            continue
        yield dict(id=row["id"], text=fields.get("question_text") or row["title"],
                   decision_key=fields.get("decision_key"), decision=fields.get("decision"),
                   options=fields.get("question_options", []), answer=row.get("close_reason")
                   if row["status"] == "closed" else None)


def ask(task, run_id, question, *, issue=None, summary=None):
    text = question if isinstance(question, str) else question["text"]
    require(text.strip(), "Empty question")
    marker = "question:" + run_id
    rows = bd("list", "--all", "--label", marker)
    options = [] if isinstance(question, str) else question.get("options", [])
    scope = decision_scope(issue) if issue else None
    key = question.get("decision_key") if isinstance(question, dict) else None
    decision = question.get("decision") if isinstance(question, dict) else None
    if isinstance(decision, dict) and decision.get("kind") == "extend_write_scope":
        scope = [decision.get("initiative"), decision.get("repo")]
    if not rows and scope:
        # The engine serializes outcome delivery. Recheck even if both agents
        # started before the first question appeared in the context query.
        for candidate in decisions(scope):
            # A key names the exact decision including its target. A paraphrase
            # may share a pending question, never silently reuse old consent.
            exact = candidate["text"].strip() == text.strip() and candidate["options"] == options
            same_key = key and candidate["decision_key"] == key
            if decision != candidate.get("decision"):
                continue
            if (same_key and not candidate["answer"] and not decision) or (exact and candidate["decision_key"] == key):
                rows = [candidate]
                break
    if not rows:
        # Explain the decision without making the explanation part of its identity.
        context = summary.strip() if isinstance(summary, str) else ""
        if not context or context == text.strip():
            context = (issue or {}).get("title", "").strip()
        description = f"{context}\n\n{text}" if context and context != text.strip() else text
        if options:
            description += "\n\n" + "\n".join("- " + option for option in options)
        description += f"\n\n@{task}"
        title = short_title(text)
        fields = {"decision_scope": scope} if scope else {}
        if decision:
            fields["decision"] = decision
        if key:
            fields["decision_key"] = key
        if title != text:
            fields["question_text"] = text
        if options:
            fields["question_options"] = options
        metadata = ["--metadata", json.dumps(fields, ensure_ascii=False)] if fields else []
        rows = [bd("create", "--type", "question", "--title", title, "--description", description, *metadata,
                   "--acceptance", "Close the question with an explicit answer as the closing reason.",
                   "--labels", f"question,{AWAITING_HUMAN},{marker}")]
    if not issue or not any(dep["id"] == rows[0]["id"] and dep.get("dependency_type") == "blocks"
                            for dep in issue.get("dependencies", [])):
        bd("dep", "add", task, rows[0]["id"], raw=True)
    elif rows[0].get("answer") or rows[0].get("status") == "closed":
        return rows[0]["id"]


def progress(task, result):
    """Ignore journal noise while retaining changes to evidence and dependencies."""
    def stable(value):
        if isinstance(value, dict):
            return {k: stable(v) for k, v in value.items() if k not in
                    {"run_id", "reviewed_run", "timestamp", "updated_at", "created_at", "comments", "summary"}}
        if isinstance(value, list):
            return [stable(v) for v in value]
        return value

    deps = sorted((d["id"], d.get("status"), d.get("dependency_type")) for d in task.get("dependencies", []))
    state = [task.get("metadata"), sorted(task.get("labels", [])), task.get("description"),
             task.get("acceptance_criteria"), deps, answers(task), result]
    return hashlib.sha256(json.dumps(stable(state), sort_keys=True).encode()).hexdigest()


def repeating(records, run, stamp):
    prior = [r.get("progress") for r in records if r.get("hook") == run["hook"]
             and r.get("status") == "completed" and r["run_id"] != run["run_id"]]
    return bool(prior and (prior[-1] == stamp or
                len(prior) >= 3 and prior[-3] == prior[-1] and prior[-2] == stamp))


def create_tasks(options, result, run, *, parent=None):
    """Deduplicate at delivery, including a replay after a partial Beads write."""
    items = result[options["from"]]
    require(isinstance(items, list), "create_tasks requires a list")
    if not items:
        return []
    identity = options["identity"]
    keys = set()
    for item in items:
        require(isinstance(item, dict) and isinstance(item.get(identity), str) and item[identity].strip()
                and item[identity] not in keys, "Missing or duplicate identity in create_tasks")
        keys.add(item[identity])
        require(isinstance(item.get("title"), str) and item["title"].strip()
                and isinstance(item.get("description", ""), str) and isinstance(item.get("metadata", {}), dict),
                "Invalid task proposal")
        acceptance_args(item)
        if "priority" in item:
            require(type(item["priority"]) is int and 0 <= item["priority"] <= 4, "Invalid priority")
    scope = dict(monitor=run.get("monitor"), hook=run["hook"], task=run.get("task"))
    policy = options.get("duplicate", "while_open")
    existing = {}
    for row in bd("list", "--all", "--limit", 0) or []:
        origin = (row.get("metadata") or {}).get("kapsulate_origin")
        if not isinstance(origin, dict) or origin.get("scope") != scope:
            continue
        if (origin.get("run") == run["run_id"] or policy == "ignore"
                or policy == "while_open" and row["status"] != "closed"):
            existing[origin["key"]] = row["id"]
    ids = []
    for item in items:
        key = item[identity]
        if key not in existing:
            origin = dict(scope=scope, key=key, run=run["run_id"])
            meta = dict(item.get("metadata", {}), kapsulate_origin=origin)
            args = ["create", "--type", options.get("type", "task"), *task_text_args(item),
                    "--metadata", json.dumps(meta), *acceptance_args(item)]
            if parent:
                args.extend(["--parent", parent, "--no-inherit-labels"])
            priority = options.get("priority", item.get("priority"))
            if priority is not None:
                args.extend(["--priority", priority])
            for label in change([], options.get("labels", {})):
                args.extend(["--labels", label])
            existing[key] = bd(*args)["id"]
        ids.append(existing[key])
    return ids


def operation_request(task):
    # Delegate the actual request, never a command rewritten by the classifier.
    child = dict(key="request", title=task["title"], description=task.get("description") or task["title"])
    if task.get("acceptance_criteria"):
        child["acceptance_criteria"] = task["acceptance_criteria"]
    clarifications = answers(task)
    if clarifications:
        child["description"] += "\n\nUser clarifications\n" + json.dumps(clarifications, ensure_ascii=False)
    return child


def split_request(task, run_id, responsibilities):
    routes = {
        "use_workflow": ["action:initialize"],
        "workflow": ["action:configure", "role:initiative"],
        "operation": ["action:operate", "role:operation"],
    }
    children, labels = [], {}
    for index, item in enumerate(responsibilities):
        route = item["route"]
        child = operation_request(task) if route == "operation" else dict(item, key=str(index))
        children.append(child)
        labels[child["key"]] = routes[route]
    # Stage the whole batch without emitting blocked-task alerts.
    return split(task["id"], run_id, children, {}, labels_by_key=labels, initial_status="deferred")


def apply(task_id, run_id, action, result, owner=None, guard=None, run=None):
    task = show(task_id) if task_id else None
    if owner and (task.get("assignee") != owner or task["status"] != "in_progress"):
        raise Stale(task_id)
    if task and guard and not matches(guard, task):
        raise Stale(task_id)
    if "create_tasks" in action:
        return create_tasks(action["create_tasks"], result, run)
    if "noop" in action or "notify" in action:  # The engine commits notifications with the run.
        return []
    if "sequence" in action:
        ids = []
        # Keep the reservation until the dependent writes have succeeded.
        transitions = [step for step in action["sequence"] if "transition" in step]
        for step in action["sequence"]:
            if "transition" not in step:
                ids.extend(apply(task_id, run_id, step, result, owner, run=run) or [])
        for step in transitions:
            apply(task_id, run_id, step, result, owner, run=run)
        return ids
    elif "ask" in action:
        consumed = ask(task_id, run_id, result[action["ask"]["from"]], issue=task, summary=result.get("summary"))
        if consumed:
            add_comment(task_id, "Automatic retry stopped. Already answered by " + consumed, run_id, raw=True)
            labels = ["manual"] if "source:blocked-tasks" in task.get("labels", []) else []
            return update(show(task_id), dict(status="blocked", unassign=True, labels=dict(add=labels)), owner)
        update(show(task_id), {"status": "open", "unassign": True}, owner)
    elif "create_subtasks" in action:
        options = action["create_subtasks"]
        if options["from"] == "$task":
            return split(task_id, run_id, [operation_request(task)], options)
        if options["from"] == "$responsibilities":
            require(run and run.get("system_hook") and run["hook"] == "classify", "Only the classifier can route requests")
            return split_request(task, run_id, result["responsibilities"])
        return split(task_id, run_id, result[options["from"]], options)
    else:
        # A parent can close without a claim. Identify its closing run in the journal too.
        transition = action["transition"]
        if not owner and transition.get("status") == "closed":
            update(task, transition, actor=run_id)
        else:
            update(task, transition, owner)
