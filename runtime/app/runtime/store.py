"""Local checkpoints and deliveries. Beads owns the actual queue of available issues."""
import json
import sqlite3
import time

from .maintenance import FINAL

from .config import engine_task, matches
from .events import semantic, availability
from .notifications import Publisher
from .outbox import SCHEMA, enqueue
from .replication import monitor_changes, run_changes, task_changes, task_view


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS counts(task TEXT, scope TEXT, n INTEGER, PRIMARY KEY(task,scope));
            CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY, data TEXT NOT NULL);
        """)
        self.db.execute(SCHEMA)
        self.notices = Publisher(self.db)

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value)))

    def replicate_agents(self, catalog):
        with self.db:
            if self.get("agent_catalog") != catalog:
                enqueue(self.db, "runtime", "agents.changed", patch=catalog)
                self.put("agent_catalog", catalog)

    def replicate_monitors(self, views):
        with self.db:
            previous = {key[8:]: json.loads(value) for key, value in self.db.execute(
                "SELECT key,value FROM settings WHERE key GLOB 'monitor:*'")}
            for identity in sorted(previous.keys() | views.keys()):
                before, after = previous.get(identity), views.get(identity)
                if before == after:
                    continue
                for kind, patch in monitor_changes(before, after):
                    enqueue(self.db, "runtime", kind, monitor=identity, patch=patch)
                if after:
                    self.put("monitor:" + identity, after)
                else:
                    self.db.execute("DELETE FROM settings WHERE key=?", ("monitor:" + identity,))
            if not self.get("monitors_ready"):
                enqueue(self.db, "runtime", "monitor.ready")
                self.put("monitors_ready", True)

    def archive(self, run):
        with self.db:
            if not self.db.execute("DELETE FROM runs WHERE id=?", (run["run_id"],)).rowcount:
                return
            enqueue(self.db, "runtime", "run.deleted", run_id=run["run_id"], patch={})
            if run.get("task") and not run.get("deferred"):
                scopes = {"hook:" + run["hook"]}
                if not run.get("system_hook"):
                    scopes.add("global")
                scopes.update("agent:" + name for name in run.get("agents", []))
                for scope in scopes:
                    self.db.execute("INSERT INTO counts VALUES(?,?,1) ON CONFLICT(task,scope) DO UPDATE SET n=n+1",
                                    (run["task"], scope))

    def archived(self, task, scope):
        row = self.db.execute("SELECT n FROM counts WHERE task=? AND scope=?", (task, scope)).fetchone()
        return row[0] if row else 0

    def save(self, run, pending=None):
        if run["status"] in FINAL:
            run.setdefault("finished", time.time())
            if "started" in run:
                run["duration_seconds"] = round(run["finished"] - run["started"], 3)
        with self.db:
            previous = self.run(run["run_id"])
            saved = run
            if run["status"] == "completed" and "notifications" in run:
                saved = {k: v for k, v in run.items() if k != "notifications"}
            self.db.execute("INSERT INTO runs VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                            (run["run_id"], json.dumps(saved)))
            patch = run_changes(previous, run)
            if patch:
                kind = run["status"] if "status" in patch else "changed"
                enqueue(self.db, "runtime", "run." + kind, run_id=run["run_id"], patch=patch,
                        reason=(run.get("error") or {}).get("type") if "status" in patch else None)
            self.notices.run_event(run)
            if run.get("request_id") and run["status"] in FINAL:
                # Bound dashboard receipts without loading the complete run history on each status poll.
                receipt = dict(run_id=run["run_id"], status=run["status"],
                               summary=run["result"]["summary"][:3000] if run["status"] == "completed" else "")
                if run.get("error", {}).get("type") == "ticket_busy":
                    receipt["status"] = "busy"
                previous = [r for r in self.get("conversations", []) if r["run_id"] != run["run_id"]]
                self.put("conversations", [receipt, *previous[:9]])
            if pending:
                self.done(pending)

    def done(self, key):
        self.db.execute("DELETE FROM pending WHERE id=?", (key,))

    def pending(self):
        return [(key, json.loads(data)) for key, data in self.db.execute("SELECT * FROM pending ORDER BY rowid")]

    def runs(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT data FROM runs ORDER BY rowid DESC")]

    def run(self, run_id):
        row = self.db.execute("SELECT data FROM runs WHERE id=?", (run_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def emit(self, hooks, seq, kind, event, patch=None):
        enqueue(self.db, "beads", kind, task=event["id"], beads_seq=seq, patch=patch,
                status=event.get("status") if kind == "task.entered" else None,
                previous=event.get("from") if kind == "task.exited" else None,
                run_id=event.get("execution", {}).get("run_id"))
        for name, hook in hooks.items():
            if not hook.get("system") and engine_task(event):
                continue
            if kind.startswith("run.") and event.get("hook") == name:
                continue
            if "claim" not in hook and hook["on"] == kind and matches(hook.get("when", {}), event):
                key = f"{seq}/{kind}/{event['id']}/{name}"
                self.db.execute("INSERT OR IGNORE INTO pending VALUES (?,?)",
                                (key, json.dumps(dict(name=name, event=event, kind=kind, queued=time.time()))))

    def replicate_task(self, identity, issue, seq, hooks, semantic_events=(), *, reconciled=False, closing_run=None):
        key = "board:" + identity
        before = self.get(key, {})
        after = task_view(issue, before, reconciled, closing_run) if issue else {}
        patches = task_changes(before, after)
        if after != before:
            if after:
                self.put(key, after)
            else:
                self.db.execute("DELETE FROM settings WHERE key=?", (key,))
        # Only the original semantic events can trigger workflow hooks.
        # A repair after a truncated Beads journal must never replay actions.
        if "task.created" in patches and not any(k == "task.created" for k, _ in semantic_events):
            enqueue(self.db, "beads", "task.created", task=identity, beads_seq=seq, patch=patches.pop("task.created"))
        for kind, event in semantic_events:
            patch = patches.pop(kind, None)
            if kind == "task.commented":
                comment = event["comment"]
                patch = {"comment": {k: comment[k] for k in ("id", "author", "created_at", "text") if k in comment}}
            self.emit(hooks, seq, kind, event, patch)
        for kind, patch in patches.items():
            enqueue(self.db, "beads", kind, task=identity, beads_seq=seq, patch=patch)

    def ingest(self, hooks, rows):
        if not rows:
            return
        with self.db:
            cursor = self.get("cursor", 0)
            for row in rows:
                if row["seq"] <= cursor:
                    continue
                cursor = row["seq"]
                key = "issue:" + row["issue_id"]
                previous = self.get(key, {})
                changes = list(semantic(row, previous))
                for kind, event in changes:
                    if kind == "task.entered":
                        self.notices.task_event(event, row["seq"])
                issue = {} if row["op"] == "delete" else row.get("issue") or previous
                closing_run = None
                if issue.get("status") == "closed" and previous.get("status") != "closed" and row.get("actor"):
                    closing_run = self.run(row["actor"])
                self.replicate_task(row["issue_id"], issue, cursor, hooks, changes, closing_run=closing_run)
                self.put(key, issue)
            self.put("cursor", cursor)

    def reconcile(self, hooks, issues, ready):
        current = {i["id"]: dict(i, available=i["id"] in ready) for i in issues}
        children = {}
        for task in issues:
            for dep in task.get("dependencies", []):
                target = dep.get("depends_on_id")
                if dep.get("type") == "parent-child":
                    children.setdefault(target, []).append(task)
                if dep.get("type") == "blocks" and current.get(target, {}).get("status") != "closed":
                    current[task["id"]]["is_blocked"] = True
                    if target:
                        current[task["id"]].setdefault("blocked_by", []).append(target)
        for parent, items in children.items():
            if parent in current:
                current[parent]["children_done"] = all(i["status"] == "closed" for i in items)
        with self.db:
            # Existing installations may already have consumed the question's creation.
            if not self.get("questions_seen"):
                for issue in issues:
                    if issue.get("issue_type") == "question" and issue.get("status") != "closed":
                        self.notices.task_event(issue)
                self.put("questions_seen", True)
            # A deleted issue can still have events waiting behind a pause.
            for key, pending in self.pending():
                if pending["event"]["id"] not in current:
                    self.done(key)
            changes = {}
            for kind, event in availability(self.get("view", {}), current):
                changes.setdefault(event["id"], []).append((kind, event))
            seq = self.get("cursor", 0)
            known = {key[6:] for key, in self.db.execute("SELECT key FROM settings WHERE key GLOB 'board:*'")}
            for identity in sorted(known - current.keys()):
                self.replicate_task(identity, {}, seq, hooks)
            for identity, issue in current.items():
                self.replicate_task(identity, issue, seq, hooks, changes.get(identity, ()), reconciled=True)
            self.put("view", current)
