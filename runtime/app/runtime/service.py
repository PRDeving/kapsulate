"""Control sockets are private to the node user, never exposed on the network."""
import argparse
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import traceback
from pathlib import Path

from . import beads, config, scratch, system_agents, worker
from .engine import Engine, ACTIVE
from .messages import MAX_MESSAGE_BYTES

DATA = Path(os.environ.get("KAPSULATE_DATA", "/data"))
CWD = Path(os.environ.get("KAPSULATE_CWD", "/project"))
BASE = Path(os.environ.get("XDG_RUNTIME_DIR", "/run/kapsulate/user"))
CONTROL, DAEMON = BASE / "supervisor.sock", BASE / "runtime.sock"


def request(path, data):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(120)
        sock.connect(str(path))
        sock.sendall(json.dumps(data, ensure_ascii=False).encode() + b"\n")
        reply = json.loads(sock.makefile().readline())
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply["response"]


@contextlib.contextmanager
def listener(path):
    path.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind(str(path))
        sock.listen(16)
        sock.settimeout(.2)
        try:
            yield sock
        finally:
            path.unlink(missing_ok=True)


def serve(sock, handler):
    try:
        conn, _ = sock.accept()
    except TimeoutError:
        return
    with conn:
        conn.settimeout(5)
        try:
            # JSON can escape a single control byte as six ASCII bytes.
            line = conn.makefile("rb").readline(6 * MAX_MESSAGE_BYTES + 131072)
            config.require(line.endswith(b"\n"), "Incomplete or oversized request")
            args = json.loads(line)
            reply = {"response": handler(args)}
        except Exception as exc:
            reply = {"error": str(exc) or "Invalid request"}
        with contextlib.suppress(OSError):
            conn.sendall(json.dumps(reply).encode() + b"\n")


def supervise():
    child = None
    stopped = False
    last_start = 0

    def control(args):
        nonlocal child, stopped, last_start
        command = args["command"]
        config.require(command in ("start", "stop", "restart", "status"), "Unknown command")
        if child and child.poll() is not None:
            child = None
        if child and command in ("stop", "restart"):
            if command == "stop":
                request(DAEMON, {"command": "drain"})
            else:
                child.terminate()
            child.wait(timeout=100)
            child = None
        if command in ("start", "restart") and not child:
            DAEMON.unlink(missing_ok=True)
            last_start = time.monotonic()
            child = subprocess.Popen([sys.executable, str(worker.CLI), "_daemon"])
        if command != "status":
            stopped = command == "stop"
        return {"service": "stopped" if not child else "running" if DAEMON.exists() else "starting"}

    def stop(*_):
        raise SystemExit

    signal.signal(signal.SIGTERM, stop)
    try:
        with listener(CONTROL) as sock:
            while True:
                if not stopped and (not child or child.poll() is not None) and time.monotonic() - last_start > 3:
                    control({"command": "start"})
                serve(sock, control)
    finally:
        if child and child.poll() is None:
            child.terminate()
            child.wait(timeout=20)


def daemon():
    beads.setup()
    engine = Engine(DATA, CWD)
    done = draining = False

    def stop(*_):
        nonlocal done
        done = True

    def handler(args):
        nonlocal draining
        if args["command"] == "drain":
            draining = True
            return {}
        if args["command"] == "_check_idle":
            if draining:
                return ""
            # Reconcile claims and monitor clocks before sampling the current epoch.
            engine.next_scan = 0
            engine.tick()
            return engine.activity.epoch
        return engine.command(args)

    signal.signal(signal.SIGTERM, stop)
    next_poll = next_cleanup = 0
    with listener(DAEMON) as sock:
        while not done:
            serve(sock, handler)
            if time.monotonic() < next_poll:
                continue
            try:
                if time.monotonic() >= next_cleanup:
                    next_cleanup = time.monotonic() + 60
                    scratch.collect(DATA / "runtime")
                if draining:
                    from .engine import terminals
                    engine.manage(terminals())
                    if not any(r["status"] in ACTIVE for r in engine.store.runs()):
                        break
                else:
                    engine.tick()
            except Exception as exc:
                engine.problem = str(exc)
                traceback.print_exc()
            next_poll = time.monotonic() + 1


def arguments():
    parser = argparse.ArgumentParser(prog="kapsulate-runtime")
    subs = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "start", "stop", "restart", "reload", "monitors", "monitor", "agents", "hooks", "runs",
                 "logs", "cancel", "retry", "recover", "explain", "run", "pause", "resume", "workflow", "stats", "storage", "cleanup",
                 "specialist", "classifier", "assistant", "operations", "prompt", "send", "notify"):
        sub = subs.add_parser(name)
        if name == "notify":
            sub.add_argument("message")
            sub.add_argument("--ref", "--reference", action="append", metavar="@ID",
                             help="Ticket, @hook:name, @monitor:name or @agent:name. May be repeated.")
            sub.add_argument("--html", dest="format", action="store_const", const="html", default="text",
                             help="Interpret the message as limited HTML")
        if name == "prompt":
            sub.add_argument("--request-id", required=True)
            sub.add_argument("--require-hooks", action="store_true")
            sub.add_argument("--require-workflow", action="store_true")
        if name == "recover":
            sub.add_argument("--revision", required=True, type=int)
        if name in ("logs", "cancel", "retry", "recover"):
            sub.add_argument("run_id")
        if name in ("specialist", "classifier", "assistant", "operations"):
            sub.add_argument("--runner", choices=("claude", "codex"))
            sub.add_argument("--model")
        if name == "stats":
            for key in ("agent", "hook", "since"):
                sub.add_argument("--" + key)
        if name == "cleanup":
            sub.add_argument("--dry-run", action="store_true")
        if name == "runs":
            sub.add_argument("--active", action="store_true")
        if name == "run":
            sub.add_argument("agent")
            sub.add_argument("--task", required=True)
            sub.add_argument("--output")
        if name == "explain":
            sub.add_argument("task")
        if name == "monitor":
            sub.add_argument("action", choices=["validate", "run"])
            sub.add_argument("name")
            sub.add_argument("--hook")
            sub.add_argument("--dry-run", action="store_true")
        if name == "workflow":
            sub.add_argument("action", choices=["validate"])
        if name in ("pause", "resume"):
            scope = sub.add_mutually_exclusive_group()
            for flag in ("agent", "hook", "runner", "monitor"):
                scope.add_argument("--" + flag)
        sub.add_argument("--json", action="store_true")
    args = vars(parser.parse_args())
    args["scope"] = next((k + ":" + args[k] for k in ("agent", "hook", "runner", "monitor") if args.get(k)), "global")
    return args


def cli(args):
    command = args["command"]
    if command == "notify":
        args.update(run_id=os.getenv("KAPSULATE_PARENT_RUN_ID") or os.getenv("KAPSULATE_RUN_ID"),
                    agent=os.getenv("KAPSULATE_AGENT"))
    if command in ("prompt", "send"):
        body = sys.stdin.buffer.read(MAX_MESSAGE_BYTES + 1)
        config.require(len(body) <= MAX_MESSAGE_BYTES, "Message too large (maximum 3 MiB in UTF-8)")
        args["message"] = body.decode("utf-8")
    if command in ("specialist", "classifier", "assistant", "operations"):
        name = {"specialist": config.SPECIALIST, "classifier": config.CLASSIFIER, "assistant": config.ASSISTANT,
                "operations": config.OPERATIONS}[command]
        return system_agents.configure(DATA / "runtime", name, args["runner"], args["model"])
    if command == "monitor" and args["action"] == "validate":
        base = DATA / "monitors"
        root = (base / args["name"]).resolve()
        config.require(root.parent == base.resolve() and root.name == args["name"], "Invalid monitor")
        try:
            flow = config.load(DATA / "workflow")
            limit = flow.get("limits", {}).get("concurrency", 6)
        except (ValueError, OSError, config.yaml.YAMLError, config.jsonschema.SchemaError):
            limit = 6
        flow = config.load(root, monitor=True, global_limit=limit)
        return {"valid": True, "hooks": list(flow["hooks"])}
    if command == "workflow":
        flow = config.load(DATA / "workflow")
        return {"valid": True, "hooks": [k for k, hook in flow["hooks"].items() if not hook.get("system")]}
    if command == "logs":
        root = DATA / "runtime"
        path = (root / args["run_id"]).resolve()
        config.require(path.parent == root.resolve() and path.name.startswith("run-") and path.is_dir(),
                       "Unknown run")
        return {str(p.relative_to(path)): p.read_text(errors="replace") for p in path.rglob("*")
                if p.name in ("stderr.log", "result.json", "heartbeat-error.json")}
    if command in ("start", "stop", "restart", "status"):
        response = request(CONTROL, args)
        if command in ("start", "restart"):
            for _ in range(200):
                if DAEMON.exists():
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("Could not start daemon")
        if command == "stop" or (command == "status" and response["service"] != "running"):
            return response
        return request(DAEMON, {"command": "status"})
    return request(DAEMON, args)


def main():
    os.umask(0o077)
    if sys.argv[1:2] == ["_supervise"]:
        return supervise()
    if sys.argv[1:2] == ["_daemon"]:
        with scratch.workspace(DATA / "runtime"):
            return daemon()
    if sys.argv[1:2] == ["_worker"]:
        return worker.run(Path(sys.argv[2]))
    args = arguments()
    try:
        response = cli(args)
        if args["command"] == "send" and not args["json"]:
            if "task_id" in response:
                print("Task created ·", response["task_id"])
            elif "answered" in response:
                print("Answer saved ·", response["answered"])
            else:
                print("Message sent · Run", response["run_id"])
            return
        print(json.dumps(response, ensure_ascii=False, indent=None if args["json"] else 2))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
