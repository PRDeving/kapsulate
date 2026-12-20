"""Report dispatcher activity and durable clocks. Only the host controls power."""
import uuid

from .outbox import enqueue
from .replication import agent_catalog


class Activity:
    def __init__(self):
        self.schedule = None
        self.state = None
        self.epoch = ""

    def report(self, engine, state, retry_at=None, executed=None):
        # Last success and configuration can change without moving any deadline.
        engine.monitors.replicate(engine.paused)
        engine.store.replicate_agents(agent_catalog(engine))
        schedule = {}
        for name, definition in engine.monitors.definitions.items():
            if name in engine.monitors.errors or not definition.get("enabled", True):
                continue
            for key, hook in definition["hooks"].items():
                if engine.paused(hook):
                    continue
                clock = engine.monitors.clock(hook)
                schedule[name, key] = int(clock.get("next_run", 0) * 1000)
        previous = self.schedule or {}
        activity = (state, int(retry_at * 1000) if retry_at else None)
        if self.schedule == schedule and self.state == activity and not executed:
            return

        db = engine.store.db
        epoch = self.epoch
        with db:
            if self.schedule is None:
                enqueue(db, "runtime", "monitor.reset")
            for name, hook in sorted(previous.keys() - schedule.keys()):
                enqueue(db, "runtime", "monitor.unscheduled", monitor=name, hook=hook)
            for key, deadline in sorted(schedule.items()):
                if previous.get(key) != deadline or key == executed:
                    enqueue(db, "runtime", "monitor.scheduled", monitor=key[0], hook=key[1],
                            next_run_ms=deadline)
            if activity != self.state:
                epoch = str(uuid.uuid4()) if state == "idle" else ""
                enqueue(db, "runtime", "runtime." + state, epoch=epoch or None, retry_at_ms=activity[1])
        self.schedule, self.state, self.epoch = schedule, activity, epoch
