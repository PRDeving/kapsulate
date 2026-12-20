"""One transient service per console. Only an inherited connection reaches sshd."""
import asyncio
import base64
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import uuid


def accept_once(expires, notify, port=22):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("0.0.0.0", port))
        listener.listen(1)
        remaining = expires - time.time()
        if not 0 < remaining <= 30:
            raise ValueError("expired SSH grant")
        listener.settimeout(remaining)
        notify(listener.getsockname())
        conn, _ = listener.accept()
        # The listener closes before sshd gets the socket, including on failed auth.
        return conn


def ready(_):
    address = os.environ.pop("NOTIFY_SOCKET")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(b"READY=1", address.replace("@", "\x00", 1) if address.startswith("@") else address)


def serve(public, expires):
    raw = bytes.fromhex(public)
    if len(raw) != 32:
        raise ValueError("expected Ed25519 key")
    blob = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + raw)
    Path("/run/sshd").mkdir(mode=0o755, exist_ok=True)
    # systemd creates and removes this root-owned directory for just this session.
    directory = Path(os.environ["RUNTIME_DIRECTORY"])
    server = directory / "server"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(server)], check=True)
    server.with_suffix(".pub").chmod(0o644)
    key = Path(directory) / "key"
    key.write_bytes(b"restrict,pty ssh-ed25519 " + blob + b"\n")
    key.chmod(0o644)
    with accept_once(expires, ready) as conn:
        grace = min(10, int(expires - time.time()))
        if grace <= 0:
            return
        subprocess.run([
            "/usr/sbin/sshd", "-i", "-f", "/dev/null", "-h", str(server),
            "-o", "AllowUsers=kapsulate", "-o", "UsePAM=yes", "-o", "AuthenticationMethods=publickey",
            "-o", "PermitRootLogin=no", "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
            "-o", "DisableForwarding=yes", "-o", "MaxSessions=1", "-o", "MaxAuthTries=1",
            "-o", f"LoginGraceTime={grace}", "-o", f"AuthorizedKeysFile={key}",
        ], stdin=conn, stdout=conn, check=True)


def valid_grant(grant):
    return len(grant.public_key) == 32 and 0 < grant.expires_at - time.time() <= 30


async def authorize(command_id, grant):
    if not valid_grant(grant):
        raise ValueError("invalid or expired SSH grant")
    name = f"kapsulate-ssh-{uuid.UUID(command_id)}"
    # Type=notify returns only once both the key and the listener are ready.
    proc = await asyncio.create_subprocess_exec(
        "sudo", "-n", "systemd-run", "--quiet", "--collect", "--service-type=notify",
        "--property=TimeoutStartSec=10", f"--property=RuntimeDirectory={name}",
        "--property=RuntimeDirectoryMode=0711", "/usr/bin/python3", "-I",
        "/opt/kapsulate/app/ssh_once.py", grant.public_key.hex(), str(grant.expires_at))
    if await proc.wait():
        raise RuntimeError("SSH grant failed")
    return (Path("/run") / name / "server.pub").read_text().strip()


if __name__ == "__main__":
    serve(sys.argv[1], int(sys.argv[2]))
