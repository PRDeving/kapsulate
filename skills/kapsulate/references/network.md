# Services and networking

`"$S/node.sh" network "$N"` returns `services` and `ports` without waking
the VM. A null services sample is missing or stale. Empty `entries` means
a fresh sample with no reported listeners. A truncated sample can omit
ports. Check guest bind addresses and Docker publications when necessary.

To reach guest port 3000 on host port 8080, first check for existing
forwards. For an authorized tunnel run the following command.

```bash
"$S/node.sh" forward "$N" 8080:3000
```

Use a single number for identical ports. Multiple mappings can be opened
together. The helper returns the updated mapping list. Verify `local` and
`remote`. Active means the listener is available. Verify the application
separately using a known safe endpoint. The guest application must accept
guest loopback connections. Port 22 is reserved for SSH.

The listener binds to 127.0.0.1 on the **daemon host**. Other processes
there can reach it. Remove only the intended local mapping with
`"$S/node.sh" unforward "$N" 8080`. Sleep keeps listeners, explicit stop
and restart remove them.

Inspect `.internet` in node status. Use `"$S/node.sh" internet "$N" off`
or `on` when requested. This affects outbound connectivity and model APIs.
SSH, host messages, tunnels and shares still work offline. A successful
send on an offline node does not imply the model can run.
