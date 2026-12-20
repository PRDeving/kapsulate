#!/usr/bin/env python3
import os
import pwd
import re
import socket
import shlex
import signal
import subprocess
import time
from pathlib import Path


USER = 'kapsulate'
ACCOUNT = pwd.getpwnam(USER)
DATA = Path('/data')
PROJECT = "/project"
USER_HOME = Path(ACCOUNT.pw_dir)
CHILDREN = []
STOPPING = False


def run(args, user=False, **kwargs):
    if user:
        args = ['runuser', '-u', USER, '--', '/usr/local/bin/kapsulate-shell', '--exec', *args]
    return subprocess.run(args, check=True, **kwargs)


def start(args, user=False):
    if user:
        args = ['runuser', '-u', USER, '--', '/usr/local/bin/kapsulate-shell', '--exec', *args]
    process = subprocess.Popen(args, start_new_session=True)
    CHILDREN.append(process)
    return process


def stop(signum, frame):
    global STOPPING
    STOPPING = True
    for process in reversed(CHILDREN):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)


def initialize():
    os.chown(DATA, ACCOUNT.pw_uid, ACCOUNT.pw_gid)
    directories = ['agents', 'agents/codex', 'agents/claude', 'beads', 'services', 'herdr', 'herdr/state', 'herdr/config', 'ssh', 'runtime']
    for name in directories:
        path = DATA / name
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chown(path, ACCOUNT.pw_uid, ACCOUNT.pw_gid)
    os.chown(USER_HOME, ACCOUNT.pw_uid, ACCOUNT.pw_gid)
    USER_HOME.chmod(USER_HOME.stat().st_mode | 0o700)
    for name in ('codex', 'claude'):
        target = DATA / 'agents' / name
        link = USER_HOME / ('.' + name)
        if not link.is_symlink() and not link.exists():
            link.symlink_to(target, target_is_directory=True)
    env = {
        'PATH': os.environ['PATH'], 'SHELL': '/usr/local/bin/kapsulate-shell',
        'BASH_ENV': '/etc/kapsulate/session-env',
        'HOME': str(USER_HOME), 'CODEX_HOME':'/data/agents/codex', 'CLAUDE_CONFIG_DIR':'/data/agents/claude',
        'XDG_STATE_HOME':'/data/herdr/state', 'XDG_CONFIG_HOME':'/data/herdr/config', 'XDG_RUNTIME_DIR':'/run/kapsulate/user',
        'HC_SESSION':'kapsulate', 'BEADS_DIR':'/data/beads',
        'GH_PROMPT_DISABLED':'1', 'GIT_TERMINAL_PROMPT':'0',
        'BD_NON_INTERACTIVE':'1', 'USER':USER, 'LOGNAME':USER,
    }
    # Subscriptions are the only default. API credentials are never forwarded.
    for name in ('ANTHROPIC_API_KEY', 'OPENAI_API_KEY', 'OPENAI_BASE_URL', 'ANTHROPIC_BASE_URL', 'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_OAUTH_TOKEN'):
        os.environ.pop(name, None)
    env["KAPSULATE_CWD"] = PROJECT
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'no_proxy'):
        if name in os.environ:
            env[name] = os.environ[name]
    os.environ.update(env)
    Path('/run/kapsulate/user').mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chown('/run/kapsulate/user', ACCOUNT.pw_uid, ACCOUNT.pw_gid)
    exports = Path('/run/kapsulate/environment')
    exports.write_text('\n'.join('export '+k+'='+shlex.quote(v) for k,v in env.items())+'\n')
    exports.chmod(0o640)
    os.chown(exports, 0, ACCOUNT.pw_gid)
    # Keep Git identity local to this kapsulate and preserve later user changes.
    for field, default in (("user.name", "Kapsulate Agent"), ("user.email", "kapsulate@localhost")):
        if subprocess.run(["runuser", "-u", USER, "--", "/usr/local/bin/kapsulate-shell", "--exec",
                           "git", "config", "--global", "--get", field], stdout=subprocess.DEVNULL).returncode == 1:
            run(["git", "config", "--global", field, default], user=True)
    run(["git", "config", "--global", "safe.directory", PROJECT + "/*"], user=True)
    run(["python3", "/opt/kapsulate/app/github_git.py"], user=True)


def setup_beads():
    if (DATA / 'beads/metadata.json').is_file():
        run(['bd', 'dolt', 'start'], user=True, cwd=DATA)
        return
    prefix = re.sub(r'[^a-z0-9_-]+', '-', socket.gethostname().lower()).strip('-_') or 'kapsulate'
    run(['bd', 'init', '--server', '--stealth', '--skip-agents', '--skip-hooks',
         '--non-interactive', '--prefix', prefix, '--quiet'], user=True, cwd=DATA)


def main():
    initialize()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    setup_beads()
    run(['hc','server','start'], user=True, cwd=PROJECT)
    start(['kapsulate-runtime', '_supervise'], user=True)
    print('Kapsulate ready: Herdr, Docker and Beads are running.', flush=True)
    while not STOPPING and all(p.poll() is None for p in CHILDREN):
        time.sleep(1)
    failed = not STOPPING
    stop(signal.SIGTERM, None)
    for command in (['hc', 'server', 'stop'], ['bd', 'dolt', 'stop']):
        try:
            run(command, user=True, timeout=15)
        except (subprocess.SubprocessError, OSError):
            pass
    deadline = time.monotonic()+20
    for process in CHILDREN:
        try:
            process.wait(max(0.1, deadline-time.monotonic()))
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
    return 1 if failed else 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, subprocess.SubprocessError) as error:
        stop(signal.SIGTERM, None)
        raise SystemExit(f'Kapsulate startup failed: {error}')
