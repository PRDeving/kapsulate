"""Single dispatcher per Kapsulate. Terminal processes live independently of it."""
import json
import re
import random
import subprocess
import time
import uuid

from . import authentication, beads, config, worker, maintenance, notifications, recovery, system_agents, tickets
from .config import ASSISTANT, CLASSIFIER, OPERATIONS, SPECIALIST, SYSTEM_OUTPUTS, matches, require, seconds
from .references import InvalidMention, workflow_mentions
from .messages import valid_message
from .store import Store
from .monitors import Monitors
from .activity import Activity
from .admission import Admission
from .outbox import enqueue

ACTIVE = ("starting", "running", "recovering", "delivering")


def terminals():
    p = subprocess.run(["hc", "ls", "--json"], capture_output=True, text=True, timeout=10, check=True)
    return {t.get("name") for t in json.loads(p.stdout)["terminals"]}


def agents_in(action):
    return [name for stage in config.slots(action) for name in stage if name]


def brief(task):
    return {k: task.get(k, "") for k in ("id", "title", "description", "acceptance_criteria")}


def outcome(hook, result):
    if "transition" in hook["run"]:
        return hook["run"]
    if not hook.get("outcomes"):
        return None
    first = hook["outcomes"][0]
    if isinstance(first["when"], str):
        entries = result.get(first["when"])
        require(isinstance(entries, list), f"Expected a list in {first['when']}")
        return first if entries else None
    options = [b for b in hook["outcomes"] if all(result.get(k) == v for k, v in b["when"].items())]
    require(len(options) == 1, "No unambiguous outcome for the result")
    return options[0]


class Engine:
    def __init__(self, data, cwd):
        self.root, self.cwd = data / "workflow", cwd
        self.state = data / "runtime"
        self.state.mkdir(mode=0o700, exist_ok=True)
        self.store = Store(self.state / "state.sqlite")
        self.monitors = Monitors(data / "monitors", self.store)
        self.config = config.load_engine()
        self.signature = None
        self.loaded = False
        self.config_error = self.problem = ""
        self.next_scan = 0
        self.ready_for_claim = False
        self.last_heartbeat = 0
        self.pauses = set(self.store.get("pauses", []))
        self.activity = Activity()
        self.refresh_system_agents(initialize=True)
        self.reload()
        self.admission = Admission(self.state)
        self.sample_capacity()

    def sample_capacity(self):
        previous = self.admission.limit
        self.admission.sample(self.config.get("limits", {}).get("concurrency", 6))
        if self.admission.limit > previous:
            self.next_scan = 0

    def refresh_system_agents(self, initialize=False):
        self.system_agents = {}
        self.agent_errors = {}
        load = system_agents.configure if initialize else system_agents.read
        for name in (*SYSTEM_OUTPUTS, ASSISTANT):
            try:
                self.system_agents[name] = system_agents.agent(name, load(self.state, name))
            except (ValueError, OSError) as exc:
                self.agent_errors[name] = str(exc)

    def reload(self, force=True):
        sig = [(str(p), p.stat().st_mtime_ns) for p in sorted(self.root.rglob("*"))
               if p.is_file() and "__pycache__" not in p.parts]
        if force or sig != self.signature:
            self.signature = sig
            try:
                self.config = config.load(self.root)
                self.loaded = True
                self.config_error = ""
                self.next_scan = 0
            except Exception as exc:
                self.config_error = str(exc)
        self.monitors.reload(force, self.config.get("limits", {}).get("concurrency", 6))
        return self.config_error

    def pause(self, key, enable, *, auth_run=None):
        if enable:
            self.pauses.add(key)
        else:
            provider = key.removeprefix("runner:")
            if key.startswith("runner:") and key in self.pauses and provider in self.store.get("authentication", {}):
                authentication.verify(provider)
            self.pauses.discard(key)
            self.next_scan = 0
        with self.store.db:
            self.store.put("pauses", sorted(self.pauses))
            if auth_run is not None:
                authentication.remember(self.store, key.removeprefix("runner:"), auth_run)
                self.next_scan = 0
        return sorted(self.pauses)

    def agents(self, monitor=None):
        if monitor:
            return self.monitors.definitions.get(monitor, {}).get("agents", {})
        return self.config["agents"] | self.system_agents

    def hook(self, run):
        if run.get("monitor"):
            return self.monitors.hook(run["monitor"], run["hook"])
        if run.get("manual"):
            return run["manual"]
        if run.get("system_hook"):
            return run["system_hook"]
        return self.config["hooks"].get(run["hook"])

    def room(self, stage, active, monitor=None, *, starting=False):
        used = [slot for run in active for slot in run.get("slots", run.get("agents") or [None])]
        occupied = len(used)
        cap = self.config.get("limits", {}).get("concurrency", 6)
        if stage and len(used) + len(stage) > cap:
            return f"Global concurrency: {len(used)}/{cap}"
        local = [r for r in active if r.get("monitor") == monitor]
        used = [slot for run in local for slot in run.get("slots", run.get("agents") or [None])]
        if monitor:
            cap = self.monitors.definitions.get(monitor, {}).get("limits", {}).get("concurrency")
            if cap and len(used) + len(stage) > cap:
                return f"Monitor concurrency: {len(used)}/{cap}"
        for name in set(stage) - {None}:
            cap = self.agents(monitor).get(name, {}).get("limits", {}).get("concurrency")
            if cap and used.count(name) + stage.count(name) > cap:
                return f"Concurrency for {name}: {used.count(name)}/{cap}"
        # A waiting pipeline still owns a terminal and a heartbeat. Count it
        # against new starts, but release its slots for other stage changes.
        if starting:
            occupied += sum(1 for r in active if r.get("slots") == [] and any(r.get("stages", [])))
        if stage and occupied + len(stage) > self.admission.limit:
            return f"Node concurrency ({self.admission.reason}): {occupied}/{self.admission.limit}"
        return ""

    def reserve_stage(self, run_id, index):
        # The daemon serializes admissions, including simultaneous requests after restart.
        self.sample_capacity()
        active = [r for r in self.store.runs() if r["status"] in ACTIVE and r["status"] != "starting"]
        run = next(r for r in active if r["run_id"] == run_id)
        stage = run["stages"][index]
        busy = self.room(stage, [r for r in active if r is not run], run.get("monitor"))
        slots = [] if busy else stage
        if run.get("slots") != slots:
            run["slots"] = slots
            self.store.save(run)
        return not busy

    def paused(self, hook):
        names = agents_in(hook["run"])
        monitor = hook.get("monitor")
        agents = self.agents(monitor)
        scopes = ["global", "hook:" + hook["name"]]
        if monitor:
            scopes.append("monitor:" + monitor)
        for name in names:
            if name not in agents:
                continue
            scopes.extend(("agent:" + name, "runner:" + agents[name]["runner"]))
        if "runner:github" in self.pauses:
            blocked = self.store.get("authentication", {}).get("github", {}).get("hooks", [])
            if [monitor, hook["name"]] in blocked:
                scopes.append("runner:github")
        return self.pauses.intersection(scopes)

    def capacity(self, hook, task=None, *, restarting=False):
        names = agents_in(hook["run"])
        monitor = hook.get("monitor")
        agents = self.agents(monitor)
        for name in names:
            if name in self.agent_errors:
                return self.agent_errors[name]
        paused = self.paused(hook)
        if paused:
            return f"Paused: {sorted(paused)}"
        history = self.store.runs()
        active = [r for r in history if r["status"] in ACTIVE and not (restarting and r["status"] == "starting")]
        cap = hook.get("limits", {}).get("concurrency")
        same = [r for r in active if r.get("monitor") == monitor and r["hook"] == hook["name"]]
        if monitor and same:
            return "Monitor hook already active"
        if cap and len(same) >= cap:
            return f"Hook concurrency: {cap}/{cap}"
        if task:
            groups = [("hook", hook, [r for r in history if r["hook"] == hook["name"]])]
            if not hook.get("system"):
                groups.append(("global", self.config, [r for r in history if not r.get("system_hook")]))
            groups.extend((name, agents[name], [r for r in history if name in r.get("agents", [])])
                          for name in set(names))
            for key, group, runs in groups:
                count = group.get("limits", {}).get("max_runs_per_task")
                scope = "hook:" + hook["name"] if key == "hook" else "global" if key == "global" else "agent:" + key
                if count and self.store.archived(task, scope) + sum(r["task"] == task and not r.get("deferred") for r in runs) >= count:
                    return f"Iteration limit for {key}: {count}"
        return self.room(config.slots(hook["run"])[0], active, monitor, starting=True)

    def start(self, hook, issue=None, pending=None, manual=False, attempt=1, retry=None, scheduled=False, dry_run=False,
              conversation=None):
        run_id = "run-" + uuid.uuid4().hex[:16]
        names = agents_in(hook["run"])
        monitor = hook.get("monitor")
        definition = self.monitors.definitions.get(monitor, {})
        agents = self.agents(monitor)
        runner = agents[names[0]] if names else {}
        workflow = {} if hook.get("system") else self.config
        timeout = min([seconds(obj["limits"]["timeout"]) for obj in
                       [workflow, definition, hook, *(agents[n] for n in names)] if "timeout" in obj.get("limits", {})]
                      or [7200])
        run = dict(run_id=run_id, hook=hook["name"], status="starting", agents=names,
                   agent=names[0] if len(names) == 1 else None, runner=runner.get("runner"), model=runner.get("model"),
                   task=issue["id"] if issue else None, attempt=attempt, timeout=timeout,
                   owner=run_id if "claim" in hook else None, schema=hook["output"], started=time.time())
        run["stages"] = config.slots(hook["run"])
        run["slots"] = run["stages"][0]
        if conversation:
            run.update(conversation)
        if monitor:
            clock = self.monitors.clock(hook)
            run.update(monitor=monitor, dry_run=dry_run, context=dict(
                monitor=monitor, hook=hook["name"], run_id=run_id,
                state=clock.get("state", {}), last_success=clock.get("last_success")))
            if scheduled:
                self.monitors.record(run, next_run=run["started"] + seconds(hook["on"]["every"]))
        if manual:
            run["manual"] = hook
        elif hook.get("system"):
            # Preserve the admitted routing rules until delivery.
            run["system_hook"] = hook
        if retry:
            run["retry_of"] = retry
        if pending:
            run["queue_seconds"] = round(time.time() - pending[1].get("queued", time.time()), 3)
            run["event"] = pending[1]["event"]
        if "claim" in hook:
            selector = hook["claim"]
            if not hook.get("system"):
                rule = selector.get("labels", {})
                excluded = sorted(config.SYSTEM_LABELS.union(rule.get("none", [])))
                selector = dict(selector, labels=dict(rule, none=excluded))
            rows = beads.ready(selector)
            if issue:
                rows = [t for t in rows if t["id"] == issue["id"]]
                selector = dict(selector, labels=dict(selector.get("labels", {}), count=len(issue.get("labels", []))))
            if not any(matches(selector, row) for row in rows):
                return
            self.store.save(run)
            issue = beads.claim(selector, run_id, rows)
            if issue is None:
                run["status"] = "empty"
                self.store.save(run)
                return
            run["task"] = issue["id"]
            self.store.save(run)
            if issue.get("assignee") != run_id:
                raise beads.Stale(issue["id"])
            reason = self.capacity_for_task(hook, run)
            if reason or not matches(selector, issue) or issue.get("is_blocked") or beads.unanswered(issue):
                self.fail(run, worker.error("blocked", reason or "Ineligible reservation")["error"])
                return
        self.store.save(run, pending[0] if pending else None)
        self.activity.report(self, "busy", executed=(monitor, hook["name"]) if monitor and not dry_run else None)
        self.begin(run, hook, issue)
        # A dispatch pass can admit several claims without returning to tick().
        self.sample_capacity()
        return run_id

    def capacity_for_task(self, hook, run):
        # The current reservation already consumes one slot.
        for cfg, key, value in [(self.config, None, None), (hook, "hook", hook["name"]),
                                *((self.agents()[a], "agent", a) for a in run["agents"])]:
            if not key and hook.get("system"):
                continue
            cap = cfg.get("limits", {}).get("max_runs_per_task")
            if not cap:
                continue
            scope = f"{key}:{value}" if key else "global"
            used = self.store.archived(run["task"], scope)
            for row in self.store.runs():
                if not key and row.get("system_hook"):
                    continue
                if not row.get("deferred") and row["task"] == run["task"] and (not key or (
                        value in row.get("agents", []) if key == "agent" else row[key] == value)):
                    used += 1
            if used > cap:
                return "Iteration limit reached"
        return ""

    def run_root(self, run):
        if run.get("monitor"):
            return self.monitors.path / run["monitor"]
        if run.get("system_hook") or run["agent"] in SYSTEM_OUTPUTS or run["agent"] == ASSISTANT:
            return worker.SYSTEM
        return self.root

    def begin(self, run, hook, issue, recovering=False):
        folder = recovery.folder(self.state, run)
        root = self.run_root(run)
        suffix = f"-resume-{run['resumes']}" if run.get("resumes") else ""
        action = hook["recovery"] if recovering else hook["run"]
        if not recovering and issue:
            if "recovery" in hook and run.get("owner"):
                run["claim_scope"] = recovery.scope(issue)
            beads.publish(issue["id"], self.record(run, "started"))
        if run.get("tickets"):
            tickets.publish_prompts(run)
        agents = self.agents(run.get("monitor"))
        task = brief(issue) if issue else None
        if run["agent"] in SYSTEM_OUTPUTS or run["agent"] == ASSISTANT:
            # A recovered launch must use the exact selection admitted and recorded.
            agents[run["agent"]] = system_agents.agent(run["agent"], run)
            if issue:
                task["answers"] = beads.answers(issue)
            elif run["agent"] == SPECIALIST:
                agents[SPECIALIST]["prompt"] = "specialist-mentions.md"
        context = run.get("context", dict(task=task, event=run.get("event"), hook=run["hook"], run_id=run["run_id"]))
        request = dict(root=str(root), cwd=str(self.cwd), task=task, context=context,
                       state_db=str(self.state / "state.sqlite"),
                       agents=agents, action=action, event=run.get("event"),
                       timeout=run["timeout"], output=action["output"] if recovering else run["schema"],
                       owner=run["owner"], parent_run_id=run["run_id"],
                       run_id=run["run_id"] + suffix + ("-check" if recovering else ""))
        if recovering and run.get("interruption"):
            request["recovery"] = recovery.snapshot(folder, run, hook, task)
        elif not recovering and run.get("resume"):
            request["resume"] = run["resume"]
        run["boot_id"] = recovery.boot_id()
        if not recovering:
            request["ask_fields"] = [step["ask"]["from"] for branch in hook.get("outcomes", [])
                                     for step in config.outcome_steps(branch) if "ask" in step]
        if recovering:
            if run.get("interruption"):
                run["check_number"] = len(run["interruptions"])
                request["run_id"] += "-" + str(run["check_number"])
            folder = folder / self.check_directory(run)
        run["status"] = "recovering" if recovering else "running"
        run["terminal"] = request["run_id"]
        self.store.save(run)
        if "transition" in action:
            result = worker.execute(folder, request)
            folder.mkdir(exist_ok=True)
            worker.save(folder / "result.json", {"result": result})
        else:
            run["address"] = worker.launch(folder, request)
            self.store.save(run)

    @staticmethod
    def record(run, status, **values):
        return dict({k: run.get(k) for k in ("run_id", "hook", "agent", "runner", "model", "schema", "attempt")},
                    status=status, **values)

    def fail(self, run, info):
        kind = info["type"]
        status = kind if kind in ("cancelled", "timeout", "invalid_output") else "failed"
        run.update(error=info, status=status)
        task = run["task"]
        if task:
            beads.publish(task, self.record(run, status, error=info))
        provider = info.get("provider") or run.get("runner")
        if kind == "authentication_error" and provider in authentication.PROVIDERS and not run.get("dry_run"):
            self.pause("runner:" + provider, True, auth_run=run)
            self.save_outcome(run)
            return
        suspend = kind == "quota_exhausted" and run["runner"]
        if suspend:
            self.pause("runner:" + run["runner"], True)
        safe = kind in ("rate_limit", "provider_unavailable", "safe_to_retry")
        retry = (safe and run["attempt"] < 3) or suspend
        if task and run["owner"]:
            issue = beads.show(task)
            if issue.get("assignee") == run["owner"]:
                if retry:
                    run.update(status="waiting", retry_at=time.time() + 30 * 2 ** min(run["attempt"]-1, 5)
                               + random.uniform(0, 5))
                else:
                    beads.update(issue, {"status": "blocked", "unassign": True,
                                         "labels": {"add": ["execution-failed"]}}, run["owner"])
        self.save_outcome(run)

    def save_outcome(self, run):
        if run.get("prompt_ids"):
            # Checkpoint the actual outcome (including generated task IDs) before
            # replying. Recovery must never repeat the assistant's actions.
            run["reply_status"] = run["status"]
            run["status"] = "delivering"
            self.store.save(run)
            self.finish_replies(run)
        else:
            self.store.save(run)

    def finish_replies(self, run):
        tickets.publish_replies(run)
        run["status"] = run.pop("reply_status")
        self.store.save(run)

    def deliver(self, run, hook, result):
        root = self.run_root(run)
        worker.check(root, hook["output"], result)
        action = outcome(hook, result)
        messages = notifications.outcome_messages(action or {}, result)
        run.update(status="delivering", result=result, deferred="defer" in (action or {}).get("transition", {}))
        self.store.save(run)
        if run["agent"] == ASSISTANT:
            self.next_scan = 0
            try:
                tickets.apply(run, result, lambda ids: self.busy_tickets(ids, run["run_id"]))
            except tickets.Busy as exc:
                self.fail(run, worker.error("ticket_busy", exc)["error"])
                return
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                self.fail(run, worker.error("delivery_error", exc)["error"])
                return
        if run["task"]:
            record = self.record(run, "completed", result=result)
            transition = (action or {}).get("transition", {})
            if (run["owner"] and transition.get("status") == "open" and "defer" not in transition
                    and not transition.get("labels") and not run.get("dry_run")):
                issue = beads.show(run["task"])
                record["progress"] = beads.progress(issue, result)
                if beads.repeating(beads.history(run["task"]), run, record["progress"]):
                    record["stalled"] = True
                    action = {"transition": {"status": "blocked", "unassign": True}}
            beads.publish(run["task"], record)
        if action and not run.get("dry_run"):
            guard = {k: v for k, v in hook.get("when", {}).items() if k in ("labels", "priority", "type", "status")}
            ids = beads.apply(run["task"], run["run_id"], action, result, run["owner"], guard, run)
            if ids:
                run["reported_tasks"] = ids
        elif run["owner"]:
            beads.update(beads.show(run["task"]), {"status": "blocked", "unassign": True}, run["owner"])
        if run.get("monitor") and not run["dry_run"]:
            self.monitors.record(run, last_success=time.time(), state=result.get("state", run["context"]["state"]))
        run["status"] = "completed"
        if messages and not run.get("dry_run"):
            run["notifications"] = messages
        self.save_outcome(run)
        self.next_scan = 0

    @staticmethod
    def check_directory(run):
        return "recovery-" + str(run["check_number"]) if run.get("check_number") else "recovery"

    def attempt_folder(self, run):
        folder = recovery.folder(self.state, run)
        return folder / self.check_directory(run) if run["status"] == "recovering" else folder

    def finish(self, run, live):
        hook = self.hook(run)
        folder = self.attempt_folder(run)
        if run.get("terminal") in live and time.time() - run["started"] < run["timeout"] + 15:
            if not (folder / "heartbeat-error.json").exists():
                return
        if not hook:
            self.fail(run, worker.error("configuration_error", "Missing hook")["error"])
            return
        if run["status"] == "delivering":
            if "reply_status" in run:
                self.finish_replies(run)
                return
            if run["agent"] == ASSISTANT:
                self.fail(run, worker.error("interrupted", "Delivery interrupted. Check the tickets.")["error"])
                return
            self.deliver(run, hook, run["result"])
            return
        if run["status"] == "starting":
            # Re-admit saved claims in order. Other unlaunched claims cannot
            # consume slots here or prevent a live pipeline from advancing.
            self.sample_capacity()
            if self.capacity(hook, restarting=True) or not self.first_agent_available(run):
                if run.get("owner") and run.get("task") and time.time() - self.last_heartbeat > 45:
                    beads.bd("heartbeat", run["task"], actor=run["owner"], raw=True)
                return
            run["started"] = time.time()
            if run.get("monitor") or run.get("request_id"):
                self.begin(run, hook, None)
                return
            if not run["task"]:
                rows = beads.bd("list", "--assignee", run["run_id"])
                if not rows:
                    run["status"] = "empty"
                    self.store.save(run)
                    return
                run["task"] = rows[0]["id"]
            task = beads.show(run["task"])
            if run["owner"] and (task.get("assignee") != run["owner"] or
                                 not matches(hook["claim"], task) or beads.unanswered(task)):
                self.fail(run, worker.error("claim_lost", "Ineligible reservation")["error"])
                return
            self.begin(run, hook, task)
            return
        recovering = run["status"] == "recovering"
        if (folder / "result.json").exists():
            record = json.loads((folder / "result.json").read_text())
        elif run["terminal"] in live:
            if time.time() - run["started"] < run["timeout"] + 15 and not (folder / "heartbeat-error.json").exists():
                return
            subprocess.run(["hc", "kill", run["terminal"]], check=True, timeout=20)
            kind = "heartbeat_failed" if (folder / "heartbeat-error.json").exists() else "timeout"
            record = worker.error(kind, "Run interrupted")
        else:
            record = worker.error(recovery.cause(run, folder), "Terminal exited without a result")
        run["usage"] = maintenance.collect(self.state / run["run_id"])
        if "result" in record:
            result = record["result"]
            if recovering:
                if run.get("interruption"):
                    self.checked(run, hook, result)
                elif result["status"] == "already_completed":
                    self.deliver(run, hook, result["result"])
                else:
                    self.fail(run, worker.error(result["status"], "Checking side effects")["error"])
            else:
                self.deliver(run, hook, result)
        elif (record["error"]["type"] in recovery.INTERRUPTIONS and "recovery" in hook
              and run.get("owner") and (not recovering or run.get("interruption"))):
            task = beads.show(run["task"])
            if task.get("assignee") != run["owner"] or task["status"] != "in_progress":
                raise beads.Stale(run["task"])
            if len(run.get("interruptions", [])) >= len(recovery.DELAYS):
                self.fail(run, worker.error("recovery_exhausted", "Manual intervention required")["error"])
                return
            recovery.schedule(run, record["error"]["type"])
            self.store.save(run)
        elif "recovery" in hook and not recovering and not hook.get("interruptions_only"):
            run["started"] = time.time()
            self.begin(run, hook, beads.show(run["task"]), True)
        else:
            self.fail(run, record["error"])

    def recover(self, run, revision):
        """Adopt a previously blocked interruption with a revision-guarded reservation."""
        hook = self.hook(run)
        require(hook and "recovery" in hook and "claim" in hook and run["status"] in ("failed", "timeout")
                and run.get("owner") == run["run_id"] and not run.get("interruption"),
                "No eligible interruption")
        require(not self.busy_tickets([run["task"]]) and run["terminal"] not in terminals()
                and next(r for r in self.store.runs() if r.get("task") == run["task"]
                         and r["hook"] == run["hook"])["run_id"] == run["run_id"], "Attempt superseded or active")
        task = beads.show(run["task"])
        require(str(task["revision"]) == str(revision), "Task changed")
        recovery.eligible(task, run, hook, blocked=True)
        path = recovery.folder(self.state, run)
        recovery.schedule(run, recovery.legacy_cause(run, path), immediate=True)
        recovery.snapshot(path, run, hook, brief(task))
        run["claim_scope"] = recovery.scope(task)
        run["adopt_revision"] = task["revision"]
        self.store.save(run)
        self.adopt(run, task)
        return dict(run_id=run["run_id"], status=run["status"])

    def adopt(self, run, task):
        # Persist intent before the CAS. A daemon restart can finish either half.
        if task["status"] == "blocked" and task["revision"] == run["adopt_revision"]:
            beads.update(task, {"status": "in_progress", "labels": {"remove": ["execution-failed"]}},
                         assign=run["owner"])
        elif task.get("assignee") != run["owner"] or task["status"] != "in_progress":
            raise beads.Stale(run["task"])
        del run["adopt_revision"]
        self.store.save(run)

    def recovery_ready(self, run, hook):
        if self.capacity(hook):
            return False
        return run["check_pending"] or self.first_agent_available(run)

    def first_agent_available(self, run):
        # A burst of resumes must not fill the node with preparation scripts
        # queued behind the same saturated agent. Keep these claims waiting
        # without an open terminal, leaving room for other kinds of work.
        first = next((stage for stage in run.get("stages", []) if any(stage)), ())
        monitor = run.get("monitor")
        active = [r for r in self.store.runs() if r["status"] in ACTIVE and r["status"] != "starting"
                  and r.get("monitor") == monitor]
        for name in set(first) - {None}:
            limit = self.agents(monitor)[name].get("limits", {}).get("concurrency")
            used = sum(name in other.get("agents", []) for other in active)
            if limit and used + first.count(name) > limit:
                return False
        return True

    def check_recovery(self, run, hook):
        task = beads.show(run["task"])
        recovery.eligible(task, run, hook, checking=True)
        require(not self.busy_tickets([run["task"]], exclude=run["run_id"]), "Another worker is active")
        run["started"] = time.time()
        run["slots"] = [None]
        self.begin(run, hook, task, recovering=True)

    def checked(self, run, hook, result):
        task = beads.show(run["task"])
        decision = result["status"]
        recovery.eligible(task, run, hook, checking=decision == "already_completed")
        recovery.snapshot(recovery.folder(self.state, run), run, hook, brief(task))
        if decision == "already_completed":
            self.deliver(run, hook, result["result"])
        elif decision in ("safe_to_retry", "resume_partial"):
            run.update(check_pending=False, retry_at=time.time(), status="waiting",
                       resume=result.get("resume"), recovery_decision=decision)
            self.store.save(run)
        else:
            self.fail(run, worker.error("needs_intervention", result.get("reason", "Unverified effects"))["error"])

    def resume_checked(self, run, hook):
        task = beads.show(run["task"])
        recovery.eligible(task, run, hook)
        require(not self.busy_tickets([run["task"]], exclude=run["run_id"]), "Another worker is active")
        recovery.snapshot(recovery.folder(self.state, run), run, hook, brief(task))
        run.pop("interruption")
        run.pop("check_number", None)
        run.update(resumes=run.get("resumes", 0) + 1, started=time.time(), slots=run["stages"][0])
        self.begin(run, hook, task)
        self.sample_capacity()

    def retry(self, run):
        require(not run.get("request_id"), "Review the result and send a new message")
        hook = self.hook(run)
        require(hook and not self.capacity(hook, run["task"]), "Hook unavailable or at capacity")
        if run.get("monitor"):
            require(hook["monitor"] not in self.monitors.errors, "Invalid monitor configuration")
            require(self.monitors.definitions[hook["monitor"]].get("enabled", True) or run["dry_run"],
                    "Monitor disabled")
            return self.start(hook, attempt=run["attempt"]+1, retry=run["run_id"], dry_run=run["dry_run"])
        task = beads.show(run["task"])
        if run["status"] == "waiting":
            if task.get("assignee") != run["owner"]:
                raise beads.Stale(run["task"])
            beads.bd("reclaim", "--id", task["id"], "--assignee", run["owner"], "--older-than", "0s", raw=True)
            task = beads.show(run["task"])
            if task.get("assignee") or task["status"] != "open":
                beads.update(task, {"status": "open", "unassign": True}, run["owner"])
        elif run.get("owner"):
            require(task["status"] == "blocked" and not task.get("assignee"), "Task is no longer blocked")
            beads.update(task, {"status": "open", "labels": {"remove": ["execution-failed"]}})
        run["status"] = "retried"
        self.store.save(run)
        return self.start(hook, beads.show(run["task"]), manual="manual" in run,
                          attempt=run["attempt"]+1, retry=run["run_id"])

    def manage(self, live):
        now = time.time()
        runs = self.store.runs()
        failures = {run["run_id"] for run in runs if run["status"] in ("running", "recovering")
                    and (self.attempt_folder(run) / "heartbeat-error.json").exists()}
        self.admission.heartbeat_failures(failures)
        self.sample_capacity()
        for run in runs:
            try:
                if run["status"] in ACTIVE:
                    self.finish(run, live)
                elif run["status"] == "waiting":
                    hook = self.hook(run)
                    if "adopt_revision" in run:
                        self.adopt(run, beads.show(run["task"]))
                    if run.get("interruption"):
                        require(hook and "recovery" in hook, "Missing recovery hook")
                        if now >= run["retry_at"] and not self.problem and self.recovery_ready(run, hook):
                            if run["terminal"] in live:
                                continue
                            if run["check_pending"]:
                                self.check_recovery(run, hook)
                            else:
                                self.resume_checked(run, hook)
                        elif now - self.last_heartbeat > 45:
                            beads.bd("heartbeat", run["task"], actor=run["owner"], raw=True)
                    elif hook and now >= run["retry_at"] and not self.capacity(hook, run["task"]):
                        self.retry(run)
                    elif now - self.last_heartbeat > 45:
                        beads.bd("heartbeat", run["task"], actor=run["owner"], raw=True)
            except beads.Stale as exc:
                run.update(status="stale", error=worker.error("claim_lost", exc)["error"])
                self.save_outcome(run)
            except (ValueError, KeyError, worker.ValidationError) as exc:
                self.fail(run, worker.error("invalid_output", exc)["error"])
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                self.problem = str(exc)
        if now - self.last_heartbeat > 45:
            self.last_heartbeat = now

    def scan(self):
        hooks = self.config["hooks"]
        try:
            rows = beads.events(self.store.get("cursor", 0))
        except RuntimeError as exc:
            if "events_journal_truncated" not in str(exc):
                raise
            with self.store.db:
                self.store.put("gap", str(exc))
                self.store.put("questions_seen", False)
                data = str(exc)
                head = re.search(r'"head"\s*:\s*(\d+)', data)
                if not head:
                    raise
                enqueue(self.store.db, "beads", "journal.gap", previous=self.store.get("cursor", 0),
                        beads_seq=head[1])
                self.store.put("cursor", int(head[1]))
            rows = []
            self.next_scan = 0
        self.store.ingest(hooks, rows)
        if rows or time.monotonic() >= self.next_scan:
            tasks = beads.bd("list", "--all", "--limit", 0) or []
            ready = {i["id"] for i in beads.ready({})}
            self.ready_for_claim = any(
                task["id"] in ready and any(
                    "claim" in h and (h.get("system") or not config.engine_task(task))
                    and matches(h["claim"], task) and not self.paused(h) for h in hooks.values())
                for task in tasks)
            self.store.reconcile(hooks, tasks, ready)
            authentication.reconcile(self.store, self.pauses, tasks)
            self.next_scan = time.monotonic() + 15
            return True
        return False

    def tick(self):
        try:
            self.dispatch()
            self.report_activity()
        except Exception:
            self.admission.health(False)
            self.activity.report(self, "unknown")
            raise

    def report_activity(self):
        if self.problem or self.admission.checking or (self.config_error and self.root.exists()):
            return self.activity.report(self, "unknown")
        if self.ready_for_claim and self.admission.limit < self.config.get("limits", {}).get("concurrency", 6):
            return self.activity.report(self, "busy")
        retries = []
        for run in self.store.runs():
            if run["status"] in ACTIVE:
                return self.activity.report(self, "busy")
            if run["status"] == "waiting":
                hook = self.hook(run)
                if hook and not self.paused(hook):
                    retries.append(run["retry_at"])
        for _, pending in self.store.pending():
            hook = self.config["hooks"].get(pending["name"])
            if hook and not self.paused(hook):
                return self.activity.report(self, "busy")
        if any(not self.paused(hook) for hook in self.monitors.due()):
            return self.activity.report(self, "busy")
        if retries and min(retries) <= time.time():
            return self.activity.report(self, "busy")
        self.activity.report(self, "idle", min(retries, default=None))

    def dispatch(self):
        self.reload(False)
        self.refresh_system_agents()
        self.problem = ""
        live = terminals()
        self.manage(live)
        if time.time() - self.store.get("cleaned", 0) > maintenance.DAY:
            with self.store.db:
                self.store.put("cleaned", time.time())
            maintenance.storage(self.store, self.state, dry_run=False)
        if self.activity.schedule is None:
            self.activity.report(self, "unknown")
        if "global" not in self.pauses:
            for hook in self.monitors.due():
                if not self.capacity(hook):
                    self.start(hook, scheduled=True)
        scan = self.scan()
        if self.problem or scan:
            self.admission.health(not self.problem)
        self.sample_capacity()
        if "global" in self.pauses:
            return
        hooks = self.config["hooks"]
        for key, pending in self.store.pending():
            hook = hooks.get(pending["name"])
            event = pending["event"]
            if not hook or hook["on"] != pending["kind"] or "claim" in hook:
                with self.store.db:
                    self.store.done(key)
                continue
            if self.capacity(hook):
                continue
            issue = beads.show(event["id"])
            current = dict(event, labels=issue.get("labels", []), status=issue["status"])
            if pending["kind"] == "task.children_completed":
                children = beads.bd("children", issue["id"])
                if not children or any(c["status"] != "closed" for c in children):
                    with self.store.db:
                        self.store.done(key)
                    continue
            if ((not hook.get("system") and config.engine_task(current))
                    or not matches(hook.get("when", {}), current) or self.capacity(hook, issue["id"])):
                with self.store.db:
                    self.store.done(key)
                continue
            self.start(hook, issue, (key, pending))
        if scan:
            for hook in hooks.values():
                if "claim" in hook:
                    while not self.capacity(hook):
                        if not self.start(hook):
                            break

    def busy_tickets(self, ids, exclude=None, conversations_only=False):
        targets = set(ids)
        return any(r["run_id"] != exclude and r["status"] in (*ACTIVE, "waiting")
                   and (targets.intersection(r.get("tickets", [])) or not conversations_only and r["task"] in targets)
                   for r in self.store.runs())

    def workflow_conversation(self, message, **targets):
        self.reload(force=False)
        monitors = {name: definition for name, definition in self.monitors.definitions.items()
                    if name not in self.monitors.errors}
        hooks = targets.get("hooks", [])
        if hooks and any(name not in self.config["hooks"] or
                         (self.config_error and not self.config["hooks"][name].get("system")) for name in hooks):
            raise InvalidMention("unknown_hook")
        if not set(targets.get("monitors", [])) <= monitors.keys():
            raise InvalidMention("unknown_monitor")
        context = dict(message=message, **targets)
        if "mentioned_agents" in targets:
            # Keep the original spelling for receipts and resolve the exact
            # scope for the specialist. run.agents counts executing agents.
            sources = {"system": self.system_agents}
            if not self.config_error:
                sources["workflow"] = self.config["agents"]
            sources.update({"monitors/" + name: definition["agents"] for name, definition in monitors.items()})
            agents, mentions = [], []
            for ref in context.pop("mentioned_agents"):
                matches = [scope for scope, rows in sources.items() if ref["name"] in rows
                           and (not ref["scope"] or ref["scope"] == scope)]
                if len(matches) != 1:
                    raise InvalidMention("ambiguous_agent" if matches else "unknown_agent")
                agent = dict(name=ref["name"], scope=matches[0])
                if agent not in agents:
                    agents.append(agent)
                    mentions.append(ref)
            targets["mentioned_agents"] = mentions
            context["agents"] = agents
        return context, targets

    def prompt(self, message, request_id, *, require_hooks=False, require_workflow=False):
        require(re.fullmatch(r"[a-f0-9]{32}", request_id) and valid_message(message),
                "Invalid message (maximum 3 MiB in UTF-8)")
        for run in self.store.runs():
            if run.get("request_id") == request_id:
                require(run["context"]["message"] == message, "This submission already has a different message")
                if "tickets" in run:
                    return tickets.receipt(run["run_id"], run["tickets"])
                return {k: run[k] for k in ("run_id", "hooks", "monitors", "mentioned_agents") if k in run}
        try:
            targets, rest = workflow_mentions(message)
        except InvalidMention as exc:
            return {"rejected": str(exc)}
        if require_hooks and "hooks" not in targets:
            return {"rejected": "unknown_hook"}
        if require_workflow and not targets:
            return {"rejected": "unknown_workflow"}
        ids = tickets.mentions(rest)
        if targets:
            if ids:
                return {"rejected": "mixed"}
            try:
                context, targets = self.workflow_conversation(message, **targets)
            except InvalidMention as exc:
                return {"rejected": str(exc)}
            hook = dict(name=SPECIALIST, run={"agent": SPECIALIST}, output=SYSTEM_OUTPUTS[SPECIALIST])
            if SPECIALIST in self.agent_errors:
                return {"rejected": "configuration"}
            if self.capacity(hook):
                return {"rejected": "busy"}
            conversation = dict(request_id=request_id, context=context, **targets)
            run_id = self.start(hook, manual=True, conversation=conversation)
            return dict(run_id=run_id, **targets)
        if not ids and not tickets.group_request(message):
            return {"kind": "new"}
        hook = dict(name=ASSISTANT, run={"agent": ASSISTANT}, output="tickets.json")
        if ASSISTANT in self.agent_errors:
            return {"rejected": "configuration"}
        if self.capacity(hook) or self.busy_tickets(ids, conversations_only=True):
            return {"rejected": "busy"}
        try:
            conversation = tickets.conversation(message, ids, corrections="correct-unit" in self.config["hooks"])
        except ValueError:
            return {"rejected": "unknown"}
        conversation["request_id"] = request_id
        run_id = self.start(hook, manual=True, conversation=conversation)
        return tickets.receipt(run_id, ids)

    def send(self, message):
        if message.startswith("/kapsulate-answer "):
            reply = tickets.answer_choice(message, self.busy_tickets)
            self.next_scan = 0
            return reply
        request_id = uuid.uuid4().hex
        reply = self.prompt(message, request_id)
        if "rejected" in reply:
            raise ValueError(f"Request rejected ({reply['rejected']})")
        if reply.get("run_id"):
            return reply
        require(reply.get("kind") == "new", "Runtime did not acknowledge the request")
        title = message.strip().partition("\n")[0].strip()
        if len(title) > 100:
            title = title[:99] + "…"
        task = beads.bd("create", "--type", "task", "--title=" + title, "--body-file", "-",
                        "--external-ref", "kapsulate-web-" + request_id, actor="kapsulate-user", stdin=message)
        require(isinstance(task, dict) and task.get("id"), "Beads did not acknowledge the task")
        return {"task_id": task["id"]}

    def command(self, args):
        cmd = args["command"]
        if cmd == "notify":
            notice = notifications.message(args.get("message"), args.get("format", "text"), args.get("ref"))
            with self.store.db:
                if args.get("run_id"):
                    run = self.store.run(args["run_id"])
                    require(run and run["status"] in ("running", "recovering"), "Inactive run")
                    agent = args.get("agent")
                    require(not agent or agent in run["agents"], "Agent does not belong to this run")
                    if run.get("dry_run"):
                        return {"dry_run": True}
                    key = self.store.notices.for_run(run, "notify", agent=agent, **notice)
                else:
                    key = self.store.notices.add("notify", **notice)
            return {"id": key}
        if cmd in ("status", "run", "retry", "explain", "prompt", "monitor"):
            self.sample_capacity()
        if cmd in ("status", "agents", "run", "retry", "explain", "prompt", "send"):
            self.refresh_system_agents()
        if cmd == "send":
            return self.send(args["message"])
        if cmd == "prompt":
            return self.prompt(args["message"], args["request_id"], require_hooks=args.get("require_hooks", False),
                               require_workflow=args.get("require_workflow", False))
        if cmd == "_reserve_stage":
            return self.reserve_stage(args["run_id"], args["index"])
        if cmd == "status":
            return dict(service="running", loaded=self.loaded, config_error=self.config_error,
                        admission=self.admission.status(),
                        conversations=self.store.get("conversations", []),
                        assistant_error=self.agent_errors.get(ASSISTANT, ""),
                        specialist_error=self.agent_errors.get(SPECIALIST, ""),
                        classifier_error=self.agent_errors.get(CLASSIFIER, ""),
                        operations_error=self.agent_errors.get(OPERATIONS, ""),
                        monitor_errors=self.monitors.errors, problem=self.problem,
                        paused=sorted(self.pauses), cursor=self.store.get("cursor", 0),
                        gap=self.store.get("gap"), pending=len(self.store.pending()))
        if cmd == "reload":
            self.reload()
            require(not self.config_error, self.config_error)
            return self.command({"command": "status"})
        if cmd in ("pause", "resume"):
            return {"paused": self.pause(args["scope"], cmd == "pause")}
        if cmd == "monitors":
            return self.monitors.status()
        if cmd == "monitor":
            name = args["name"]
            require(name in self.monitors.definitions and name not in self.monitors.errors,
                    self.monitors.errors.get(name, "Unknown monitor"))
            definition = self.monitors.definitions[name]
            require(definition.get("enabled", True) or args.get("dry_run"),
                    "Monitor disabled. Use --dry-run to test it")
            hooks = definition["hooks"]
            key = args.get("hook") or (next(iter(hooks)) if len(hooks) == 1 else None)
            require(key in hooks, "Specify a monitor hook name with --hook")
            reason = self.capacity(hooks[key])
            require(not reason, reason)
            return {"run_id": self.start(hooks[key], dry_run=args.get("dry_run", False))}
        if cmd == "hooks":
            return self.config["hooks"]
        if cmd == "agents":
            return self.agents()
        if cmd == "stats":
            return maintenance.stats(self.store, args)
        if cmd in ("cleanup", "storage"):
            return maintenance.storage(self.store, self.state, cmd == "storage" or args.get("dry_run", False))
        if cmd == "runs":
            return [r for r in self.store.runs() if not args.get("active") or r["status"] in ACTIVE]
        if cmd == "explain":
            issue = beads.show(args["task"])
            return dict(task=issue, valid_labels=config.valid(issue.get("labels", [])),
                        ready=issue["id"] in {i["id"] for i in beads.ready({})},
                        hooks={k: self.capacity(h, issue["id"]) or "available"
                               for k, h in self.config["hooks"].items()
                               if "claim" in h and (h.get("system") or not config.engine_task(issue))
                               and matches(h["claim"], issue)})
        if cmd == "run":
            agent = args["agent"]
            require(agent != ASSISTANT, "Use prompt with the referenced tickets")
            if agent in SYSTEM_OUTPUTS:
                hook = dict(name=agent, run={"agent": agent}, output=SYSTEM_OUTPUTS[agent])
            else:
                require(agent in self.agents(), "Unknown agent")
                require(args["output"], "Missing --output")
                config.schema(config.file(self.root, args["output"]))
                hook = dict(name="manual-" + agent, run={"agent": agent}, output=args["output"])
            reason = self.capacity(hook, args["task"])
            require(not reason, reason)
            return {"run_id": self.start(hook, beads.show(args["task"]), manual=True)}
        run = self.store.run(args["run_id"])
        require(run, "Unknown run")
        if cmd == "recover":
            return self.recover(run, args["revision"])
        if cmd == "retry":
            require(not (run["status"] == "waiting" and run.get("interruption")),
                    "Automatic recovery pending")
            if run["agent"] in self.agent_errors:
                raise ValueError(self.agent_errors[run["agent"]])
            require(run["status"] in ("failed", "cancelled", "timeout", "invalid_output", "waiting"),
                    "Cannot retry this attempt")
            return {"run_id": self.retry(run)}
        if cmd == "cancel":
            require(run["status"] in ("running", "recovering", "waiting"), "Not active")
            if run["terminal"] in terminals():
                subprocess.run(["hc", "kill", run["terminal"]], check=True, timeout=15)
            self.fail(run, worker.error("cancelled", "Canceled by user")["error"])
            return run
        raise ValueError(cmd)
