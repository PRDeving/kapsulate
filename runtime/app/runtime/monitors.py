"""Per-directory monitor configuration and durable per-hook clocks."""
import time

from . import config
from .replication import monitor_view


class Monitors:
    def __init__(self, path, store):
        self.path = path
        self.store = store
        self.definitions = {}
        self.errors = {}
        self.signatures = {}

    def reload(self, force, global_limit):
        roots = {p.parent.name: p.parent for p in self.path.glob("*/monitor.yaml")
                 if not p.parent.is_symlink() and not p.parent.name.startswith(".")}
        for name in self.signatures.keys() - roots.keys():
            self.signatures.pop(name)
            self.errors.pop(name, None)
            self.definitions.pop(name, None)
        for name, root in roots.items():
            try:
                signature = (global_limit, [(str(p), p.stat().st_mtime_ns) for p in sorted(root.rglob("*"))
                                            if p.is_file() and "__pycache__" not in p.parts])
                if not force and signature == self.signatures.get(name):
                    continue
                self.signatures[name] = signature
                self.definitions[name] = config.load(root, monitor=True, global_limit=global_limit)
                self.errors.pop(name, None)
            except Exception as exc:
                self.errors[name] = str(exc)

    def hook(self, name, hook):
        return self.definitions.get(name, {}).get("hooks", {}).get(hook)

    def clock(self, hook):
        return self.store.get(f"schedule:{hook['monitor']}:{hook['name']}", {})

    def record(self, run, **values):
        key = f"schedule:{run['monitor']}:{run['hook']}"
        self.store.put(key, dict(self.store.get(key, {}), **values))

    def due(self):
        now = time.time()
        for name, definition in self.definitions.items():
            if name in self.errors or not definition.get("enabled", True):
                continue
            for hook in definition["hooks"].values():
                if self.clock(hook).get("next_run", 0) <= now:
                    yield hook

    def replicate(self, paused):
        views = (monitor_view(name, self.definitions.get(name, {}), name in self.errors, self.clock, paused)
                 for name in self.definitions.keys() | self.errors.keys())
        self.store.replicate_monitors({row["id"]: row for row in views})

    def status(self):
        result = {}
        for name in sorted(self.definitions.keys() | self.errors.keys()):
            definition = self.definitions.get(name, {})
            hooks = {key: dict(self.clock(hook), every=hook["on"]["every"])
                     for key, hook in definition.get("hooks", {}).items()}
            result[name] = dict(enabled=definition.get("enabled", True) and name not in self.errors,
                                error=self.errors.get(name), hooks=hooks)
        return result
