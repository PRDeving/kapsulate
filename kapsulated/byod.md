# Link a host to Kapsulate Cloud

The [public manifest](../manifest.yml) selects the dashboard origin. The
current URL points to a dashboard on the same machine. Changes on `main`
trigger a workflow that adds an increasing revision and publishes the signed
pair on the separate `signed-manifest` branch, independently of releases.
On registration, a configured daemon fetches the [published manifest](https://github.com/PRDeving/kapsulate/blob/signed-manifest/manifest.yml)
and its detached Ed25519 [signature](https://github.com/PRDeving/kapsulate/blob/signed-manifest/manifest.yml.sig).
It verifies the exact bytes with a pinned public key before contacting the
dashboard and rejects older or conflicting revisions. Only literal loopback
addresses may use HTTP. The agent binary has a separate signing key.
Local use and existing connections do not require GitHub discovery.

Local operation requires no account. A build configured for Cloud can
download a separate proprietary Linux agent when you run

```bash
kapsulate host register --name my-pc
```

Read the access notice and type `yes`. If there is no verified cached agent,
the daemon queries [Kapsulate releases](https://github.com/PRDeving/kapsulate/releases)
for the newest stable `agent-v1.0.N` release. It downloads the Linux amd64
binary and its Ed25519 signature from that tag and verifies them before
installation. The signed dashboard URL is used for pairing only. If GitHub
is unavailable or verification fails, registration stops. An already linked
host uses its verified local copy on restart.

Check the code in the terminal and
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
