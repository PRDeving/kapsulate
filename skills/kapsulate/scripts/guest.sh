#!/usr/bin/env bash
# Execute one text-mode command with literal arguments over a one-use console.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
source "$here/common.bash"
(( $# >= 2 )) || fail 'Usage: guest.sh NODE COMMAND [ARG ...]'
node=$(identity "$1")
shift
[[ -n $1 ]] || fail 'Expected a guest command.'
umask 077
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
mark="KAPSULATE_${RANDOM}_${RANDOM}_$$"
# The login shell is interactive even over a pipe. Replace it before sending
# the payload to avoid echo, history expansion and terminal line editing.
{
    printf '%s\n' 'unset HISTFILE; set +o history; set +H; exec bash --noprofile --norc -s'
    printf 'echo %s; echo %s >&2; exec --' "$mark" "$mark"
    LC_ALL=C printf ' %q' "$@"
    printf ' </dev/null\n'
} > "$tmp/input"
rc=0
"$cli" node ssh "$node" < "$tmp/input" > "$tmp/out" 2> "$tmp/err" || rc=$?
if ! grep -Fxq "$mark" "$tmp/out" || ! grep -Fxq "$mark" "$tmp/err"; then
    cat "$tmp/err" >&2
    fail 'Guest output could not be verified. Check node status before retrying.'
fi
sed "0,/^$mark$/d" "$tmp/err" >&2
sed "0,/^$mark$/d" "$tmp/out"
exit "$rc"
