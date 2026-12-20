# Link a host to Kapsulate Cloud

The [development manifest](../manifest.yml) targets a dashboard running
on the same machine. Its detached Ed25519 [signature](../manifest.yml.sig)
covers the exact file bytes, including the final newline. Only development
agents configured for local pairing use this file. Release binaries do not
contact a local dashboard.

Local operation requires no account. A build configured for Cloud can
download a separate proprietary Linux agent when you run

```bash
kapsulate host register --name my-pc
```

Read the access notice and type `yes`. Check the code in the terminal and
browser before approving. Use `--no-browser` over SSH and open the printed
link yourself. The link applies to **all current and future nodes**.
Use `kapsulate host status` to check registration.

## What the operator can see and do

Operators receive node names, identifiers, resources, metrics, TCP services
and task history, including events recorded before registration. They can
create, resize, start, stop, restart and permanently delete nodes, change
power policies, expose services and submit tasks. A task may spend quota,
use credentials or modify host files shared through `--fs`. Keep unrelated
files outside writable shares. SSH, custom images and choosing new host
directories remain local operations.

## Unlink the host

Run `kapsulate host unregister` to withdraw local access even when offline.
This stops the agent and remote service streams. Existing local forwards,
nodes and disks remain. Work already started may finish. If Cloud cannot
confirm removal, revoke the remaining host in the dashboard. Protect your
Kapsulate state directory and never share it with a guest.
