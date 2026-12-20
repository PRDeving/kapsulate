#!/usr/bin/env bash
# Inspect without waking nodes. Apply requested changes once and read back.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
source "$here/common.bash"
usage='Usage: node.sh list | create [OPTIONS] | status NODE | network NODE | wait NODE [SECONDS] | ACTION NODE [ARGS ...]'
(( $# )) || fail "$usage"
action=$1
shift
ready='.state == "running" and .connected == true and .usage.runtime_active == true
       and (.usage.age_seconds | type == "number" and . >= 0 and . < 15)'
case "$action" in
    list)
        (( $# == 0 )) || fail "$usage"
        "$cli" node list --json | jq "map({uuid,name,mode,source,state,internet,connected,ready: ($ready)})"
        ;;
    status)
        (( $# == 1 )) || fail "$usage"
        status "$1" | jq ". + {ready: ($ready)}"
        ;;
    wait)
        (( $# == 1 || $# == 2 )) || fail "$usage"
        seconds=${2-60}
        [[ $seconds =~ ^[1-9][0-9]{0,2}$ ]] || fail 'Wait must be 1 to 999 seconds.'
        id=$(identity "$1")
        deadline=$((SECONDS + seconds))
        while :; do
            info=$(status "$id")
            if jq -e "$ready" >/dev/null <<< "$info"; then
                printf '%s\n' "$info"
                exit 0
            fi
            if (( SECONDS >= deadline )) || jq -e '.state == "stopped" or .state == "sleeping" or .state == "unavailable"' >/dev/null <<< "$info"; then
                jq '{uuid,state,connected,usage,error}' >&2 <<< "$info"
                exit 1
            fi
            sleep 1
        done
        ;;
    create)
        receipt=$("$cli" node create "$@")
        printf '%s\n' "$receipt" >&2
        id=$(sed -n 's/^UUID: //p' <<< "$receipt")
        [[ $id =~ $uuid_re ]] || fail 'No unique UUID in receipt. Inspect node list before trying again.'
        status "$id"
        ;;
    network)
        (( $# == 1 )) || fail "$usage"
        id=$(identity "$1")
        services=$("$cli" node services "$id" --json)
        ports=$("$cli" node ports "$id" --json)
        jq -n --arg uuid "$id" --argjson services "$services" --argjson ports "$ports" '{uuid:$uuid,services:$services,ports:$ports}'
        ;;
    start|stop|restart|resize|power|internet|forward|unforward)
        (( $# )) || fail "$usage"
        id=$(identity "$1")
        shift
        "$cli" node "$action" "$id" "$@" >&2
        case "$action" in
            forward|unforward) "$cli" node ports "$id" --json ;;
            *) status "$id" ;;
        esac
        ;;
    destroy)
        (( $# == 1 )) && [[ $1 =~ $uuid_re ]] || fail 'Destruction requires one explicit UUID.'
        "$cli" node destroy "$1" >&2
        "$cli" node list --json | jq -e --arg id "${1,,}" 'if any(.[]; .uuid == $id) then error("Node still listed") else {removed:$id} end'
        ;;
    *) fail "$usage" ;;
esac
