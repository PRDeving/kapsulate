"""A user can grant exact files to one unit without changing the original plan."""
import hashlib
import json
from pathlib import PurePosixPath

from initiative import Project, bd, check, command, records
from integration import locked
from tickets import overlaps


OPTIONS = ["Allow these files for this unit", "Keep the original scope"]


def paths(names):
    check(isinstance(names, list) and names and len(names) == len(set(names)), "Expected distinct files")
    for name in names:
        path = PurePosixPath(name)
        check(path.parts and not path.is_absolute() and ".." not in path.parts
              and ".git" not in path.parts and str(path) == name and name == name.strip()
              and name.isprintable() and not any(c in name for c in "*?[]\\"),
              "Expected literal repository file names")
    return sorted(names)


def request(task, meta, names, *, legacy=False):
    files = paths(names)
    check(meta.get("write_paths"), "Only scoped units can request extra files")
    identity = [meta["initiative"], meta["unit"], meta["repo"], task, files]
    decision = dict(kind="extend_write_scope", initiative=meta["initiative"], repo=meta["repo"],
                    unit=meta["unit"], plan=meta["plan"], resources=files)
    key = hashlib.sha256(json.dumps(identity if legacy else decision, sort_keys=True).encode()).hexdigest()
    text = f"Allow this unit to also edit these files in {meta['repo']}?\n" + "\n".join(files)
    return dict(text=text, options=OPTIONS, decision_key="files:" + key, write_files=files,
                **({} if legacy else {"decision": decision}))


def check_overlap(units, unit, names):
    """Only already ordered successors may share a newly requested file."""
    index = {t["id"]: t for t in units if "role:unit" in t.get("labels", [])}
    check(unit in index, "Missing unit in initiative")
    wanted = [PurePosixPath(p) for p in paths(names)]
    for key, row in index.items():
        meta = row["metadata"]
        if (key == unit or row["status"] == "closed"
                or meta["repo"] != index[unit]["metadata"]["repo"]):
            continue
        roots = [PurePosixPath(p) for p in meta.get("write_paths", [])]
        extra = [PurePosixPath(p) for p in meta.get("file_grants", {})]
        if not overlaps(wanted, roots) and not (extra and overlaps(wanted, extra)):
            continue
        pending, seen = [key], set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            pending.extend(index[current]["metadata"].get("prerequisites", []))
        check(unit in seen, "Concurrent file ownership by " + key)


def grant(meta, names, question):
    """Caller verifies the decision. Serialize ownership checks with integration."""
    with locked(Project(meta["initiative"], meta["repo"])):
        unit = bd("show", meta["unit"])[0]
        info = unit["metadata"]
        check(unit["parent"] == info["initiative"] == meta["initiative"] and unit["status"] == "open"
              and info["repo"] == meta["repo"] and info["plan"] == meta["plan"]
              and info.get("write_paths") and info["write_paths"] == meta["write_paths"],
              "Scope request does not match the active plan")
        grants = dict(info.get("file_grants", {}))
        additions = [name for name in paths(names) if name not in grants]
        if not additions:
            return
        check_overlap(bd("children", meta["initiative"]), meta["unit"], additions)
        grants.update(dict.fromkeys(additions, question))
        command("bd", "update", meta["unit"], "--if-revision", str(unit["revision"]),
                "--metadata", json.dumps(dict(info, file_grants=grants)))


def linked(ticket):
    return [d["id"] for d in ticket.get("dependencies", []) if d.get("issue_type") == "question"
            and d.get("dependency_type") == "blocks"]


def answer(ticket, expected):
    matches = []
    for key in linked(ticket):
        row = bd("show", key)[0]
        fields = row.get("metadata") or {}
        if fields.get("decision_key") != expected["decision_key"]:
            continue
        check(fields.get("decision") == expected.get("decision")
              and row["issue_type"] == "question" and row["status"] == "closed"
              and fields.get("question_text", row["title"]) == expected["text"]
              and fields.get("question_options") == OPTIONS, "Scope decision changed")
        matches.append(row)
    check(len(matches) <= 1, "Ambiguous scope approval")
    return matches[0] if matches else None


def apply_answer(ticket):
    if not linked(ticket):
        return
    task, meta = ticket["id"], ticket["metadata"]
    reviewing = "action:review" in ticket.get("labels", [])
    previous = records(task).get("review" if reviewing else "develop", {})
    result = previous.get("result", {})
    question = result.get("question")
    if (result.get("verdict" if reviewing else "status") != "needs_input"
            or not isinstance(question, dict) or not question.get("write_files")):
        return
    expected = request(task, meta, question["write_files"], legacy="decision" not in question)
    check(question == expected and ticket["parent"] == meta["unit"], "Unexpected scope request")
    row = answer(ticket, expected)
    check(row, "Missing linked scope decision")
    if row.get("close_reason") == OPTIONS[0]:
        grant(meta, expected["write_files"], row["id"])


def effective(meta):
    if not meta.get("write_paths"):
        return meta
    info = bd("show", meta["unit"])[0]["metadata"]
    check(all(info[k] == meta[k] for k in ("initiative", "repo", "plan", "write_paths")),
          "Unit plan changed")
    return dict(meta, approved_files=sorted(info.get("file_grants", {})))
