# Node lifecycle

`"$S/node.sh" list` shows UUIDs, names, sharing mode, source and readiness.
Use `"$S/node.sh" status "$N"` for resources, power, connectivity, usage and
errors. Paths refer to host directories previously shared with the VM.
Prefix UUID-shaped directory names with `./`.

## Provision

Default to private storage. Every private creation allocates a new disk.
Check inventory first. Use one of the following alternatives.

```bash
"$S/node.sh" create --name backend --cpu 4 --ram 8G --storage 64G
"$S/node.sh" create --name sandbox --internet off
"$S/node.sh" create --fs "$PWD" --name frontend
```

A private node starts with an empty `/project`. A shared node mounts the
specified directory there with **write access**, including hidden files,
ignored credentials and Git history. Share only the intended directory.
Keep the path stable and outside the host registry and image store.
Reusing a share keeps omitted settings and rejects conflicting options.

The defaults are 2 vCPUs, 4 GiB RAM and 32 GiB disk. Bare sizes are GiB.
The first boot may download an image even for offline nodes.
`--image /absolute/path.qcow2` imports a trusted local image.

The helper prints the creation receipt on stderr and status JSON on stdout.
Save `.uuid` as `N`. If verification fails, inspect inventory before creating
another VM. Use `"$S/node.sh" wait "$N" 60` for a bounded readiness check.

## Access and startup

- Use `kapsulate node ssh "$N"` for interactive sign-in, cloning into an
  empty private project or a terminal. Each session gets a one-use key.
- For one text command with literal arguments use
  `"$S/guest.sh" "$N" git status --short`. The bridge runs in the guest,
  buffers output and closes stdin. Use interactive SSH for streaming,
  passwords or a TTY. Never interpolate task text into shell programs.
- `"$S/node.sh" start "$N"`, `stop` and `restart` read back state.
  A restart starts stopped VMs too. Stop and restart remove forwards.
- `"$S/node.sh" resize "$N" --cpu 4 --ram 8G --storage 64G` preserves
  omitted values. Stop first, or add `--restart` for an authorized restart
  of a running VM. Stop a sleeping node before resizing. Disks only grow.

## Power and deletion

```bash
"$S/node.sh" power "$N"
"$S/node.sh" power "$N" auto --idle 15m --wake-on-demand on
"$S/node.sh" power "$N" always-on
"$S/node.sh" power "$N" manual
```

Choose one policy. Auto defaults to ten idle minutes. Private VMs hibernate,
shared VMs shut down. Demand wake can be disabled. Scheduled checks and
retries can still wake auto nodes. An explicit stop requires a start.

For authorized permanent removal, inspect the UUID, source, pending work
and backup needs first. `"$S/node.sh" destroy "$N"` requires the full UUID
and checks its removal. This deletes disk data, pending events and host-side
history. Files already written to shared directories remain.
