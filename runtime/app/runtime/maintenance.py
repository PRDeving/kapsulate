"""Operational data only. Task history remains in Beads."""
import json
import re
import shutil
import time
from collections import defaultdict

from .config import seconds

DAY = 86400
TOKENS = ("input_tokens", "output_tokens", "cached_tokens")
FINAL = {"completed", "cancelled", "timeout", "failed", "invalid_output", "stale", "retried", "empty"}


def usage(runner, response):
    if runner == "codex":
        totals = defaultdict(int)
        for line in response.splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("type") == "turn.completed":
                for k, v in (entry.get("usage") or {}).items():
                    if type(v) is int:
                        totals[k] += v
        raw, cache = totals, "cached_input_tokens"
    else:
        raw, cache = response.get("usage") or {}, "cache_read_input_tokens"
    return dict(input_tokens=raw.get("input_tokens"), output_tokens=raw.get("output_tokens"),
                cached_tokens=raw.get(cache))


def collect(folder):
    records = []
    for path in folder.glob("**/usage.json"):
        if path.is_file() and not path.is_symlink():
            records.append(json.loads(path.read_text()))
    return records


def stats(store, args):
    since = args.get("since")
    cutoff = 0
    if since:
        delta = int(since[:-1]) * DAY if re.fullmatch(r"[1-9]\d*d", since) else seconds(since)
        cutoff = time.time() - delta
    grouped = defaultdict(list)
    for run in store.runs():
        if run.get("started", 0) < cutoff or run["status"] == "empty":
            continue
        if args.get("hook") and run["hook"] != args["hook"]:
            continue
        metrics = run.get("usage") or [dict(agent=run.get("agent"), model=run.get("model"),
                                             runner=run.get("runner"))]
        for metric in metrics:
            if args.get("agent") and metric.get("agent") != args["agent"]:
                continue
            key = (run["hook"], metric.get("agent"), metric.get("runner"), metric.get("model"))
            grouped[key].append((run, metric))
    rows = []
    for (hook, agent, runner, model), items in grouped.items():
        durations = [m.get("duration_seconds", r.get("duration_seconds")) for r, m in items]
        durations = [v for v in durations if v is not None]
        waits = [r["queue_seconds"] for r, m in items if "queue_seconds" in r]
        row = dict(hook=hook, agent=agent, runner=runner, model=model, runs=len(items),
                   completed=sum(r["status"] == "completed" for r, m in items),
                   failed=sum(r["status"] in FINAL - {"completed", "empty"} for r, m in items),
                   avg_seconds=round(sum(durations)/len(durations), 2) if durations else None,
                   avg_queue_seconds=round(sum(waits)/len(waits), 2) if waits else None)
        for k in TOKENS:
            values = [m[k] for r, m in items if type(m.get(k)) is int]
            row[k] = sum(values) if values else None
        rows.append(row)
    return rows


def storage(store, root, dry_run=True):
    now = time.time()
    report = dict(bytes=0, reclaimable_bytes=0, directories=[], archive=[], dry_run=dry_run)
    for run in store.runs():
        name = run["run_id"]
        if not re.fullmatch(r"run-[0-9a-f]{16}", name):
            continue
        folder = root / name
        if folder.is_symlink():
            continue
        age = (now - run.get("finished", now)) / DAY
        terminal = run["status"] in FINAL
        if folder.is_dir():
            size = sum(p.stat().st_size for p in folder.rglob("*") if not p.is_symlink() and p.is_file())
            report["bytes"] += size
            if terminal and age >= (7 if run["status"] == "completed" else 30):
                report["directories"].append(name)
                report["reclaimable_bytes"] += size
                if not dry_run:
                    shutil.rmtree(folder)
        if terminal and age >= 90:
            report["archive"].append(name)
            if not dry_run:
                store.archive(run)
    return report
