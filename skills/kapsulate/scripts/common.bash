# Shared by the host-side helpers. Resolve paths from the caller's directory.
set -euo pipefail
cli=${KAPSULATE_BIN:-kapsulate}
uuid_re='^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'

fail() {
    printf '%s\n' "$*" >&2
    exit 2
}

command -v "$cli" >/dev/null || fail "Cannot find $cli. Check PATH or set KAPSULATE_BIN."
command -v jq >/dev/null || fail 'The Kapsulate skill requires jq on the host.'

status() {
    [[ -n $1 ]] || fail 'Expected a node UUID or shared directory.'
    "$cli" node status --json -- "$1"
}

# Resolve a shared directory just once before a multi-step operation.
identity() {
    local id
    if [[ $1 =~ $uuid_re ]]; then
        printf '%s\n' "${1,,}"
    else
        id=$(status "$1" | jq -er '.uuid') || return 1
        [[ $id =~ $uuid_re ]] || fail 'Missing node UUID in status.'
        printf '%s\n' "$id"
    fi
}
