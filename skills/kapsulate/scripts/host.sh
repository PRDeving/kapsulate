#!/usr/bin/env bash
# Keep registration interactive. Never accept access on the user's behalf.
set -euo pipefail
cli=${KAPSULATE_BIN:-kapsulate}
usage='Usage: host.sh status|start|stop|restart|uninstall|unregister | register [--name NAME] [--no-browser]'
(( $# )) || { echo "$usage" >&2; exit 2; }
action=$1
shift
if [[ $action != register && $# != 0 ]]; then echo "$usage" >&2; exit 2; fi
case "$action" in
    status) exec "$cli" host status ;;
    start|stop|uninstall|unregister) "$cli" host "$action" ;;
    restart)
        "$cli" host stop
        "$cli" host start
        ;;
    register)
        [[ -t 0 ]] || { echo 'Registration requires an interactive terminal.' >&2; exit 2; }
        for arg in "$@"; do
            if [[ $arg == --accept-agent ]]; then echo "$usage" >&2; exit 2; fi
        done
        "$cli" host register "$@"
        ;;
    *) echo "$usage" >&2; exit 2 ;;
esac
"$cli" host status
