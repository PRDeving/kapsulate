# Host setup and access

Use `kapsulate --help` for the installed client's syntax. An existing host
may use a custom `KAPSULATE_HOME` (default `~/.kapsulate`). Use the same user
and state directory as the service. An empty inventory in another directory
does not justify recreating nodes.

## Installation

For an authorized install on Linux x86-64, run the official installer as
the regular user. It may invoke sudo for missing APT packages. Use
`--standalone` without a systemd user session. Download once and inspect
the script before running it.

```bash
installer=$(mktemp)
wget -qO "$installer" https://github.com/PRDeving/kapsulate/releases/latest/download/install.sh
bash "$installer" --check
bash "$installer"
export PATH="$HOME/.local/bin:$PATH"
"$S/diagnose.sh"
```

Add `--standalone` to both Bash invocations if needed. Stop on errors.
Check KVM permissions, QEMU, VirtioFS, SSH and user namespaces on preflight
failure. The installer requires readable release assets. By default it
uses Git to fetch `skills/kapsulate` from the official repository's `main`
branch, updates both `~/.agents/skills` and `~/.claude/skills`, and checks
for jq. The same Git fetch applies to local binary installs.
Use `--skills=agents`, `--skills=claude` or `--no-skills` to narrow the
scope. Apply the same option to the preflight check.
For a skill-only refresh, run `kapsulate skills install`. Append `agents`
or `claude` for one target. This pulls the current revision without a
daemon restart and leaves custom copies and symlinks untouched.

In a source checkout use `./install.sh --check` and `make install`
or build with `make build`.
A build alone does not install a service. The helpers require jq even
when installed separately.

## Service

- `"$S/host.sh" status` reports service and link state. Check
  `journalctl --user -u kapsulate-host -n 60 --no-pager` for systemd or
  the `.services/` logs in the host state directory for standalone mode.
- `"$S/host.sh" start` starts the service. Standalone hosts need this
  after reboot. Use `"$S/host.sh" restart` for a requested service restart. Check the inventory after reconnection.
- Stopping the service can interrupt management while VMs keep working.
  `"$S/host.sh" uninstall` removes the service but preserves pairing,
  binaries, registry and disks. Unlink separately to revoke access.

## Optional Cloud link

Link only with explicit authorization for the **whole host**. The operator
can read history, send tasks, expose services and delete all current and
future nodes. Local work needs no registration.

Run `"$S/host.sh" register --name "Development host"` interactively.
Use `--no-browser` over SSH. Let the user review access, compare the code
and approve in the browser. Do not put codes in chat or automatically
supply consent. Verify with `"$S/host.sh" status`.

Registration requires a configured agent key and a reachable signed dashboard
manifest. A loopback URL refers to the daemon machine. Report discovery or
signature failures without bypassing verification. Existing links retain
their endpoint. For requested revocation run `"$S/host.sh" unregister`
and check status. If the panel was unreachable, verify revocation there too.
