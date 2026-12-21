"""Node-wide limits for new work. Existing workers retain their reservations."""
import os
import time
from pathlib import Path


def available_percent():
    try:
        fields = {line.split(":")[0]: int(line.split()[1])
                  for line in Path("/proc/meminfo").read_text().splitlines()
                  if line.startswith(("MemTotal:", "MemAvailable:"))}
        total, available = fields["MemTotal"], fields["MemAvailable"]
        if total > 0 and 0 <= available <= total:
            return 100 * available / total
    except (OSError, KeyError, IndexError, ValueError):
        pass
    return None


def storage(path):
    try:
        stats = os.statvfs(path)
    except OSError:
        return None
    return dict(available_mib=stats.f_bavail * stats.f_frsize // (1024 * 1024),
                available_inodes=stats.f_favail if stats.f_files else None)


class Admission:
    STEP_SECONDS = 15
    HEARTBEAT_WINDOW = 60

    def __init__(self, state):
        self.state = state
        self.limit = 1
        self.changed = time.monotonic()
        self.failures = {}
        self.checking = False
        self.healthy_since = None

    def heartbeat_failures(self, runs):
        now = time.monotonic()
        self.failures = {key: when for key, when in self.failures.items()
                         if now - when <= self.HEARTBEAT_WINDOW or key in runs}
        new = runs - self.failures.keys()
        self.failures.update(dict.fromkeys(new, now))
        recent = sum(now - when <= self.HEARTBEAT_WINDOW for when in self.failures.values())
        if new and (self.checking or recent >= 2):
            self.checking = True
            self.healthy_since = None
            self.limit = 0

    def health(self, success):
        # Use the dispatcher's existing Beads reads, including a full ready scan.
        if not self.checking:
            return
        now = time.monotonic()
        if not success:
            self.healthy_since = None
        elif self.healthy_since is None:
            self.healthy_since = now
        elif now - self.healthy_since >= self.STEP_SECONDS:
            self.checking = False
            self.changed = now
            self.limit = 1

    def sample(self, configured):
        self.available = available_percent()
        if self.checking:
            target, reason = 0, "heartbeat failures"
        elif self.available is None:
            target, reason = 1, "memory unavailable"
        elif self.available < 15:
            target, reason = 0, "critical memory"
        elif self.available <= 25:
            target, reason = max(1, configured // 2), "low memory"
        else:
            target, reason = configured, "normal"
        self.storage = {"scratch": storage(self.state), "tmp": storage("/tmp")}
        for name, minimum in (("scratch", 512), ("tmp", 64)):
            free = self.storage[name]
            if free is None:
                target, reason = 0, f"{name} unavailable"
                break
            inodes = free["available_inodes"]
            if free["available_mib"] < minimum or (inodes is not None and inodes < 256):
                target, reason = 0, f"critical {name} space"
                break
            if free["available_mib"] < 2 * minimum or (inodes is not None and inodes < 1024):
                if target > max(1, configured // 2):
                    target, reason = max(1, configured // 2), f"low {name} space"
        now = time.monotonic()
        if target <= self.limit:
            self.limit = target
            self.changed = now
        elif now - self.changed >= self.STEP_SECONDS:
            self.limit += 1
            self.changed = now
        self.reason = "ramping up" if self.limit < target else reason

    def status(self):
        return dict(limit=self.limit, reason=self.reason, available_percent=self.available,
                    storage=self.storage)
