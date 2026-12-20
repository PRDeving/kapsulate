"""Passive TCP inventory in the guest network namespace."""
import json
import os
from pathlib import Path
import re
import subprocess

from .node_rpc import node_pb2 as pb

LIMIT = 128
PROC = Path("/proc")
HIDDEN_NATIVE_NAMES = {"tcp", "dolt"}


def label(value, fallback=""):
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,63}", value) else fallback


def listeners():
    # Keep one endpoint per VM port, preferring the address used by tunnels.
    ports = {}
    for family in ("tcp", "tcp6"):
        path = PROC / "net" / family
        if family == "tcp6" and not path.exists():
            continue
        with path.open() as table:
            next(table)
            for line in table:
                fields = line.split()
                if fields[3] != "0A":  # TCP_LISTEN
                    continue
                address, raw = fields[1].split(":")
                port = int(raw, 16)
                if port == 22 or (port == 53 and address in ("3500007F", "3600007F")):
                    continue
                # A wildcard IPv6 listener may accept IPv4-mapped connections.
                local = int(address, 16) == 0 or address in ("0100007F", "0000000000000000FFFF00000100007F")
                if local or port not in ports:
                    ports[port] = (local, fields[9])
    return ports


def process_names(inodes):
    # Only read comm for matching sockets. Some processes are not visible to
    # the runtime user, and descriptors can disappear during enumeration.
    names = {}
    for process in PROC.iterdir():
        if not inodes:
            break
        if not process.name.isdecimal():
            continue
        try:
            for fd in (process / "fd").iterdir():
                try:
                    target = os.readlink(fd)
                except OSError:
                    continue
                if target in inodes:
                    name = (process / "comm").read_text(errors="replace").strip()
                    names[target] = label(name, "tcp")
                    inodes.remove(target)
        except OSError:
            continue
    return names


def docker_ports():
    # One bounded request to the local engine, including NAT-only publications.
    raw = subprocess.check_output([
        "/usr/bin/curl", "-q", "--silent", "--fail", "--noproxy", "*",
        "--unix-socket", "/var/run/docker.sock", "--max-filesize", "4194304",
        "http://localhost/containers/json",
    ], timeout=1.5)
    ports = {}
    for container in json.loads(raw):
        labels = container.get("Labels") or {}
        name = label(labels.get("com.docker.compose.service"),
                     label((container.get("Names") or [""])[0].lstrip("/"), "docker"))
        project = label(labels.get("com.docker.compose.project"))
        health = re.search(r"\((healthy|unhealthy|health: starting)\)", container.get("Status", ""))
        for binding in container.get("Ports") or []:
            port = binding.get("PublicPort")
            if not port or port == 22 or binding["Type"] != "tcp":
                continue
            local = binding.get("IP") in ("0.0.0.0", "127.0.0.1", "")
            if local or port not in ports:
                ports[port] = pb.TCPService(port=port, source="docker", name=name, project=project,
                    container_port=binding["PrivatePort"], loopback=local,
                    health=health.group(1).removeprefix("health: ") if health else "")
    return ports


def inventory():
    native = listeners()
    try:
        docker = docker_ports()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        docker = {}
    pending = {port: f"socket:[{inode}]" for port, (local, inode) in native.items()
               if port not in docker or (local and not docker[port].loopback)}
    names = process_names(set(pending.values()))
    result = pb.ServiceInventory()
    for port in sorted(native.keys() | docker.keys()):
        if port in pending:
            name = names.get(pending[port], "tcp")
            if name in HIDDEN_NATIVE_NAMES:
                continue
            binding = pb.TCPService(port=port, source="native", name=name, loopback=native[port][0])
        else:
            binding = docker[port]
        if len(result.entries) == LIMIT:
            result.truncated = True
            break
        result.entries.append(binding)
    return result
