# Security policy

See the [security model and permissions](docs/security.md) for node isolation,
agent access, data flows and how to revoke access.

## Reporting a vulnerability

Use [Report a vulnerability](https://github.com/PRDeving/kapsulate/security/advisories/new)
to contact the maintainer privately when GitHub private reporting is enabled.
If the form is unavailable, contact the [maintainer](https://github.com/PRDeving)
through a private channel listed on the profile. If no channel is listed,
open an issue asking only for a private contact method. Keep vulnerability
details out of public issues, discussions and pull requests.

Include the Kapsulate release or commit, runtime version, host OS, affected
component, impact and minimal steps using a disposable node. Describe any
shared folders, port forwards or host registration needed to reproduce the
issue. Remove credentials, host identifiers and private project content.
Never attach a node disk, seed ISO, home directory or raw registration logs.

## Scope and updates

Report problems with the installer, CLI, daemon, node image, host isolation
or protocols here. For an upstream flaw, also follow the upstream project's
disclosure policy. Check the [latest host release](https://github.com/PRDeving/kapsulate/releases/latest)
and its pinned runtime when testing fixes. Upgrading the host does not replace
existing node disks. Back up your work before recreating an affected node.
