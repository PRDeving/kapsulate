#!/usr/bin/env bash
# Host checks are passive. Only --guest opens an SSH connection.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
source "$here/common.bash"
usage='Usage: diagnose.sh [NODE [--guest]]'
(( $# <= 2 )) && [[ $# -lt 2 || $2 == --guest ]] || fail "$usage"
"$cli" host status >&2
if (( $# == 0 )); then
    exec "$here/node.sh" list
fi
info=$("$here/node.sh" status "$1")
if (( $# == 1 )); then
    printf '%s\n' "$info"
    exit 0
fi
node=$(jq -er .uuid <<< "$info")
# Keep potentially large logs, comments and prompts out of this summary.
"$here/guest.sh" "$node" bash -euo pipefail -c '
    runtime=$(kapsulate-runtime status --json)
    active=$(kapsulate-runtime runs --active --json | jq "map({run_id,hook,status})")
    pending=$(bd list --label awaiting-human --status open --limit 0 --json | jq "map({id,title,issue_type})")
    jq -n --argjson runtime "$runtime" --argjson active "$active" --argjson pending "$pending" \
        "{runtime:\$runtime, active:\$active, awaiting_human:\$pending}"
' | jq --argjson node "$info" '. + {node:$node}'
