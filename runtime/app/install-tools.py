#!/usr/bin/env python3
"""Install pinned official release artifacts, verifying supplied SHA256 digests."""
import hashlib
import io
import json
import platform
import subprocess
import tarfile
from pathlib import Path

versions = json.loads(Path('/opt/kapsulate/app/versions.json').read_text())
arch = {'x86_64':'amd64', 'aarch64':'arm64'}[platform.machine()]


def fetch(url):
    return subprocess.run(['curl', '--fail', '--location', '--silent', '--show-error', '--retry', '3', '--max-time', '180', url], check=True, capture_output=True).stdout


def install_archive(url, digest, member_suffix, destination):
    data = fetch(url)
    observed = hashlib.sha256(data).hexdigest()
    if observed != digest:
        raise SystemExit(f'SHA256 mismatch for {url}: {observed}')
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
        members = [m for m in archive.getmembers() if m.isfile() and (m.name == member_suffix or m.name.endswith('/'+member_suffix))]
        if len(members) != 1:
            raise SystemExit(f'Ambiguous executable in {url}')
        path = Path(destination)
        path.write_bytes(archive.extractfile(members[0]).read())
        path.chmod(0o755)


bd = versions['beads']
base = f'https://github.com/gastownhall/beads/releases/download/v{bd}'
name = f'beads_{bd}_linux_{arch}.tar.gz'
checksums = dict((line.split()[1].lstrip('*'), line.split()[0]) for line in fetch(base+'/checksums.txt').decode().splitlines() if line.strip())
install_archive(base+'/'+name, checksums[name], 'bd', '/usr/local/bin/bd')

dolt = versions['dolt']
# Digests recorded from the official versioned release; not a floating install script.
dolt_hashes = {'amd64':'a8d4c2e2e94b85fd3592cb80748044f846ccfd03d25a536ed1f754baf7da6401',
               'arm64':'6ca5cba6af38e6b52acd66fa23471e392f054f6bd15c0004498c491b9ba6ecde'}
install_archive(f'https://github.com/dolthub/dolt/releases/download/v{dolt}/dolt-linux-{arch}.tar.gz', dolt_hashes[arch], 'bin/dolt', '/usr/local/bin/dolt')

hc_arch = {'amd64':'x86_64', 'arm64':'aarch64'}[arch]
manifest = json.loads(fetch(f'https://releases.herdr.dev/core/{versions["herdr"]}/manifest.json'))
# The official manifest is a flat mapping of target to URL and SHA256.
release = manifest['targets'][f'linux-{hc_arch}']
install_archive(release['url'], release['sha256'], 'herdr-core', '/usr/local/bin/herdr-core')
Path('/usr/local/bin/hc').symlink_to('/usr/local/bin/herdr-core')

gh = versions['gh']
base = f'https://github.com/cli/cli/releases/download/v{gh}'
name = f'gh_{gh}_linux_{arch}.tar.gz'
checksums = dict((line.split()[1].lstrip('*'), line.split()[0]) for line in fetch(base+f'/gh_{gh}_checksums.txt').decode().splitlines() if line.strip())
install_archive(base+'/'+name, checksums[name], 'bin/gh', '/usr/local/bin/gh')
subprocess.run(['npm', 'install', '--global', '--no-audit', '--no-fund', '@openai/codex@'+versions['codex'], '@anthropic-ai/claude-code@'+versions['claude']], check=True)
