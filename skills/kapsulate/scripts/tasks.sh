#!/usr/bin/env bash
# Host messages go through the supported CLI. Board queries run inside the node.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
source "$here/common.bash"
usage='Usage: tasks.sh NODE {board|questions|search TEXT|show ID|children ID|comments ID|explain ID|runs [all]|logs RUN_ID|send [FILE]|answer ID TEXT}'
(( $# >= 2 )) || fail "$usage"
node=$(identity "$1")
action=$2
shift 2
guest() {
    "$here/guest.sh" "$node" "$@"
}
check_id() {
    [[ $1 =~ ^[[:alnum:]][[:alnum:]_.-]*$ ]] || fail 'Use an exact ID without @.'
}

case "$action" in
    send)
        (( $# <= 1 )) || fail "$usage"
        if (( $# )); then
            [[ -f $1 ]] || fail 'Expected a regular message file.'
            exec < "$1"
        fi
        [[ ! -t 0 ]] || fail 'Supply a message file or pipe the text to stdin.'
        receipt=$("$cli" node send "$node" --stdin)
        # Keep the original receipt even for a newer runtime format.
        case "$receipt" in
            'Task created · '*) key=task_id ;;
            'Message sent · Run '*) key=run_id ;;
            'Answer saved · '*) key=answered ;;
            *) key=unknown ;;
        esac
        jq -n --arg node "$node" --arg receipt "$receipt" --arg key "$key" --arg id "${receipt##* }" '
            {node:$node,receipt:$receipt} +
            (if $key == "unknown" then {} else {($key):$id} end)'
        ;;
    board|questions|search)
        filter=()
        case "$action" in
            board) (( $# == 0 )) || fail "$usage" ;;
            questions)
                (( $# == 0 )) || fail "$usage"
                filter=(--type question --status open)
                ;;
            search)
                (( $# == 1 )) && [[ -n $1 ]] || fail "$usage"
                filter=(--all)
                ;;
        esac
        guest bd list "${filter[@]}" --limit 0 --json |
            jq --arg text "${1-}" '($text | ascii_downcase) as $q |
                map(select(([.id,.title,.description] | join(" ") | ascii_downcase) | contains($q)) |
                    {id,title,issue_type,status,labels,assignee})'
        ;;
    show|children|comments|explain|logs)
        (( $# == 1 )) || fail "$usage"
        check_id "$1"
        case "$action" in
            explain|logs) guest kapsulate-runtime "$action" "$1" --json ;;
            *) guest bd "$action" "$1" --json ;;
        esac
        ;;
    runs)
        if (( $# == 0 )); then
            guest kapsulate-runtime runs --active --json
        elif (( $# == 1 )) && [[ $1 == all ]]; then
            guest kapsulate-runtime runs --json
        else
            fail "$usage"
        fi
        ;;
    answer)
        (( $# == 2 )) && [[ $2 =~ [^[:space:]] ]] || fail "$usage"
        check_id "$1"
        # Verify the full ID in the same guest session. Beads accepts prefixes.
        guest bash -euo pipefail -c '
            bd show "$1" --json | jq -e --arg id "$1" "
                length == 1 and .[0].id == \$id and .[0].issue_type == \"question\" and .[0].status == \"open\"
            " >/dev/null || { echo "Expected an exact open question." >&2; exit 1; }
            bd close "$1" --reason="$2" --json >/dev/null
            bd show "$1" --json | jq -e --arg id "$1" --arg answer "$2" "
                .[0] | select(.id == \$id and .status == \"closed\" and .close_reason == \$answer)
                | {id,status,close_reason}
            "
        ' answer "$@"
        ;;
    *) fail "$usage" ;;
esac
