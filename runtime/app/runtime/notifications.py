"""Emit notices in the triggering transaction. Only the SaaS owns the inbox."""

from .config import outcome_steps, require
from .notification_html import parse_html
from .references import references
from .outbox import enqueue


def message(value, format="text", ref=None):
    require(isinstance(value, str) and value.strip() and len(value) <= 2000 and "\0" not in value,
            "Notifications require between 1 and 2000 characters")
    require(format in ("html", "text"), "Invalid notification format")
    notice = parse_html(value.strip()) if format == "html" else dict(message=value.strip())
    visible = " ".join(p for p in notice.get("parts", [notice["message"]]) if isinstance(p, str))
    refs = []
    if ref is not None:
        for token in ref if isinstance(ref, list) else [ref]:
            refs.extend(references(token, explicit=True))
    for target in references(visible):
        if target not in refs:
            refs.append(target)
    if refs:
        notice["references"] = refs
    return notice


def outcome_messages(action, result):
    notices = (step["notify"] for step in outcome_steps(action) if "notify" in step)
    return [message(result[notice["from"]], notice.get("format", "text"), notice.get("ref")) for notice in notices]


class Publisher:
    def __init__(self, db):
        self.db = db
        # Keep only deduplication keys after delivery, never the message or its read state.
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS notification_origins(origin TEXT PRIMARY KEY)""")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='notifications'").fetchone():
                # Pre-SaaS messages were local only. Do not publish them on upgrade.
                db.execute("""INSERT OR IGNORE INTO notification_origins
                              SELECT origin FROM notifications WHERE origin IS NOT NULL""")
                db.execute("ALTER TABLE notifications RENAME TO legacy_notifications")

    def add(self, kind, message, *, origin=None, **context):
        if origin is not None and not self.db.execute(
                "INSERT OR IGNORE INTO notification_origins VALUES(?)", (origin,)).rowcount:
            return
        data = dict(kind=kind, message=message, **{k: v for k, v in context.items() if v})
        return enqueue(self.db, "runtime", "notification.created", patch=data)

    def task_event(self, issue, seq=None):
        task, status = issue["id"], issue.get("status")
        labels = issue.get("labels") or []
        title = (issue.get("title") or task)[:2000]
        if issue.get("issue_type") == "question":
            if status == "closed" or issue.get("from") not in (None, "closed"):
                return
            origin = f"reopen:{seq}:{task}" if issue.get("from") == "closed" else f"question:{task}"
            run_id = next((s.removeprefix("question:") for s in labels
                           if s.startswith("question:run-")), None)
            self.add("question", title, origin=origin, task=task, run_id=run_id)
        elif status == "closed" and "role:initiative" in labels:
            self.add("initiative.closed", title, origin=f"task:{seq}:{task}", task=task)
        elif status == "blocked" and "execution-failed" not in labels:
            self.add("task.blocked", title, origin=f"task:{seq}:{task}", task=task)

    def run_event(self, run):
        if run.get("dry_run"):
            return
        status = run["status"]
        reason = run.get("error", {}).get("type")
        provider = run.get("error", {}).get("provider") or run.get("runner")
        if status in ("failed", "timeout", "invalid_output", "waiting") and reason in (
                "authentication_error", "quota_exhausted") and provider:
            self.for_run(run, "runner.paused", f"{provider} paused · {reason}", "pause")
        elif status in ("failed", "timeout", "invalid_output", "stale"):
            self.for_run(run, "run." + status, f"{run['hook']} · {reason or status}", "failure")
        elif status == "completed":
            for index, notice in enumerate(run.get("notifications", [])):
                self.for_run(run, "notify", key=f"outcome:{index}", **notice)

    def for_run(self, run, kind, message, key=None, agent=None, *, format=None, parts=None, references=None):
        origin = f"{run['run_id']}:{key}" if key else None
        return self.add(kind, message, format=format, parts=parts, references=references,
                        origin=origin, run_id=run["run_id"], task=run.get("task"),
                        agent=agent or run.get("agent"), hook=run["hook"], monitor=run.get("monitor"))
