#!/bin/sh
set -eu
if [ "${1:-}" = check ]; then
    root=${2:-/srv/llmorc/clones}
    client=${3:-}
    bad=0
    need() {
        if [ "$1" = ok ]; then echo "ok: $2"; else echo "missing: $2"; bad=1; fi
    }
    have() { if command -v "$1" >/dev/null 2>&1; then echo ok; else echo no; fi; }
    need "$(have python3)" "python3 on the path"
    need "$(have git)" "git on the path"
    need "$(have timeout)" "timeout on the path"
    if [ -n "$client" ]; then need "$(have "$client")" "the client $client on the path"; fi
    need "$([ "$(id -u)" != 0 ] && echo ok || echo no)" "a job user that is not root (this one is $(id -un))"
    need "$(if id -nG | tr ' ' '\n' | grep -qxE 'sudo|wheel|admin|root'; then echo no; else echo ok; fi)" "the job user in no sudo, wheel, admin or root group"
    need "$(if sudo -n true >/dev/null 2>&1; then echo no; else echo ok; fi)" "no sudo for the job user"
    # trap: WSL2 keeps its own 9p mount (/usr/lib/wsl/drivers) with automount off, and the binfmt entry is kernel-wide
    need "$(if awk '$3=="drvfs" || ($3=="9p" && ($2 ~ /^\/mnt\/[a-zA-Z](\/|$)/ || $4 ~ /aname=drvfs/)) {f=1} END {exit !f}' /proc/mounts 2>/dev/null; then echo no; else echo ok; fi)" "no Windows drive mounted (automount off in /etc/wsl.conf)"
    # trap: WSL leaves the /run/WSL/1_interop socket in a distro with interop off, so the setting is read, not the socket (ADR-0184)
    conf=/etc/wsl.conf
    owner=0
    # trap: -w alone passes a mode 0444 file its owner can chmod, and any file in a folder the job user can write can be replaced
    fixed() { [ "$(stat -Lc %u "$1" 2>/dev/null)" = "$owner" ] && [ ! -w "$1" ]; }
    off() {
        # trap: WSL may read a continued line, text after a header or a space inside one otherwise than this does, so each is not ok
        # trap: mawk 1.3.3 reads no [[:space:]], so the blanks are written out
        awk '{ line = tolower($0); gsub(/^[ \t\r]+|[ \t\r]+$/, "", line) }
            line ~ /^#/ { next }
            line ~ /\\$/ { bad = 1 }
            line ~ /^\[/ {
                interop = line ~ /^\[interop\][ \t\r]*(#.*)?$/
                if (line !~ /^\[[^] \t\r]*\][ \t\r]*(#.*)?$/) bad = 1
                next
            }
            interop && line ~ /^enabled[ \t\r]*=/ {
                if (line ~ /^enabled[ \t\r]*=[ \t\r]*false([ \t\r]*#.*)?$/) found = 1; else bad = 1
            }
            END { exit !(found && !bad) }' "$conf" 2>/dev/null
    }
    need "$(if [ -z "${WSL_INTEROP:-}" ] && [ -f "$conf" ] && fixed "$conf" && fixed "${conf%/*}" && off; then echo ok; else echo no; fi)" "no Windows interop (interop off in /etc/wsl.conf, root's file, which the job user cannot write or replace)"
    need "$(if [ -n "${GH_TOKEN:-}${GITHUB_TOKEN:-}" ] || [ -e "$HOME/.config/gh/hosts.yml" ]; then echo no; else echo ok; fi)" "no GitHub login or token for the job user"
    need "$(if [ -n "$(git config --global --get-regexp '^credential\.' 2>/dev/null || true)" ]; then echo no; else echo ok; fi)" "no git credential helper for the job user"
    need "$([ -d "$root" ] && [ -w "$root" ] && echo ok || echo no)" "the clones folder $root there and writable by the job user"
    exit "$bad"
fi
step=$1
dir=$2
shift 2
case "$step" in
prepare)
    branch=$1
    sha=$2
    trunk=$3
    trunk_sha=$4
    name=$5
    email=$6
    shift 6
    mkdir -p "$dir"
    cd "$dir"
    if [ ! -d .git ]; then
        git init --quiet .
    fi
    if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
        echo "llmorc-job: $dir holds uncommitted work of an earlier job: commit it and ask for a push, or drop it there first" >&2
        exit 3
    fi
    tmp=.git/llmorc-in.bundle
    trap 'rm -f "$tmp"' EXIT
    cat > "$tmp"
    if [ -s "$tmp" ]; then
        git bundle unbundle "$tmp" >/dev/null || { echo "llmorc-job: the bundle could not be read" >&2; exit 5; }
    fi
    for want in "$sha" "$trunk_sha"; do
        if ! git cat-file -e "$want^{commit}" 2>/dev/null; then
            echo "llmorc-job: $want is not in the clone and no bundle brought it" >&2
            exit 4
        fi
    done
    git checkout --quiet --force -B "$branch" "$sha"
    git update-ref "$trunk" "$trunk_sha"
    git config user.name "$name"
    git config user.email "$email"
    rm -rf .git/llmorc
    count=$#
    for keep do
        set -- "$@" -e "/$keep/"
    done
    shift "$count"
    git clean -ffdxq "$@"
    ;;
have)
    git -C "$dir" rev-parse --verify --quiet HEAD 2>/dev/null || echo
    for want do
        if git -C "$dir" cat-file -e "$want^{commit}" 2>/dev/null; then echo yes; else echo no; fi
    done
    ;;
run)
    cd "$dir"
    echo $$ > .git/llmorc-job.pid
    LLMORC_CLONE="$dir"
    # trap: the host's settings file, which sets this limit (dispatch_env.CLIENT_TOOL_CEILING_MIN), is not passed in here
    BASH_MAX_TIMEOUT_MS=${BASH_MAX_TIMEOUT_MS:-86400000}
    BASH_DEFAULT_TIMEOUT_MS=${BASH_DEFAULT_TIMEOUT_MS:-86400000}
    export LLMORC_CLONE BASH_MAX_TIMEOUT_MS BASH_DEFAULT_TIMEOUT_MS
    exec "$@"
    ;;
bundle)
    git -C "$dir" bundle create - "refs/heads/$2" "^$1"
    ;;
ask)
    kind=$1
    shift
    d="$dir/.git/llmorc"
    mkdir -p "$d"
    id="$(date +%s)-$$"
    # trap: an ask ended by its shell call's limit never reads the answer that comes after it
    for old in "$d"/answer.*; do
        case "$old" in *.tmp) ;; *) rm -f "$old" ;; esac
    done
    {
        echo "$id"
        echo "$kind"
        for a do echo "$a"; done
    } > "$d/request.tmp"
    mv "$d/request.tmp" "$d/request"
    waited=0
    limit=${LLMORC_ASK_WAIT_S:-7200}
    while [ ! -f "$d/answer.$id" ]; do
        if [ "$waited" -ge "$limit" ]; then
            echo "llmorc-job: the runner gave no answer in $limit s" >&2
            exit 124
        fi
        sleep 2
        waited=$((waited + 2))
    done
    verdict=$(head -n 1 "$d/answer.$id")
    tail -n +2 "$d/answer.$id"
    # trap: a later ask removes an unread answer too, so only this mark says the job read it (Relay.settle)
    echo read > "$d/read.$id"
    rm -f "$d/answer.$id"
    [ "$verdict" = ok ]
    ;;
request)
    f="$dir/.git/llmorc/request"
    if [ -f "$f" ]; then
        head -c 8192 "$f"
    fi
    ;;
answer)
    id=$1
    case "$id" in
    "" | *[!0-9A-Za-z_-]*)
        echo "llmorc-job: not a request id" >&2
        exit 2
        ;;
    esac
    mkdir -p "$dir/.git/llmorc"
    cat > "$dir/.git/llmorc/answer.$id.tmp"
    # trap: after the mv below the ask may already have left the mark of this id
    rm -f "$dir/.git/llmorc"/read.*
    mv "$dir/.git/llmorc/answer.$id.tmp" "$dir/.git/llmorc/answer.$id"
    # trap: the job may have asked again while the runner served this id, and its request is the one in the file now
    pending=$(head -n 1 "$dir/.git/llmorc/request" 2>/dev/null || true)
    if [ "$pending" = "$id" ]; then
        rm -f "$dir/.git/llmorc/request"
    fi
    for old in "$dir/.git/llmorc"/answer.*; do
        case "${old##*/answer.}" in *.tmp | "$id" | "$pending") ;; *) rm -f "$old" ;; esac
    done
    ;;
state)
    git -C "$dir" rev-parse HEAD
    git -C "$dir" status --porcelain --untracked-files=all
    ;;
body)
    if [ -f "$dir/$1" ]; then
        head -c 65537 "$dir/$1"
    fi
    ;;
inside)
    limit=${1:-}
    if [ "$#" -gt 0 ]; then shift; fi
    case "$limit" in
    "" | *[!0-9]* | 0)
        echo "llmorc-job: inside takes its time limit in whole seconds first" >&2
        exit 2
        ;;
    esac
    if ! command -v timeout >/dev/null 2>&1; then
        echo "llmorc-job: no timeout on the path (coreutils): a check does not run without its time limit" >&2
        exit 127
    fi
    cd "$dir"
    mkdir -p .git/llmorc
    # trap: a fixed name (not mktemp) lets two runs at once, even from two containers that share the clone, end one another's output
    script=$(mktemp .git/llmorc/inside.XXXXXX)
    out=$(mktemp .git/llmorc/inside-out.XXXXXX)
    trap 'rm -f "$script" "$out"' EXIT
    cat > "$script"
    set +e
    LLMORC_CLONE="$dir" timeout -k 5 "$limit" sh "$script" "$@" < /dev/null > "$out" 2>&1
    rc=$?
    set -e
    tail -c 4000 "$out"
    if [ "$rc" -eq 124 ]; then
        echo "llmorc-job: the check ran past its limit of $limit s and was ended"
    fi
    exit "$rc"
    ;;
stop)
    pid=$(cat "$dir/.git/llmorc-job.pid" 2>/dev/null || true)
    if [ -n "$pid" ]; then
        pkill -TERM -P "$pid" || true
        kill -TERM "$pid" 2>/dev/null || true
    fi
    ;;
*)
    echo "llmorc-job: no step $step; the steps (ADR-0184):" >&2
    echo "  check [<clones folder> [<client>]]                        what this machine lacks for a job" >&2
    echo "  prepare <clone> <branch> <sha> <trunk ref> <trunk sha> <name> <email> [<folder>...]" >&2
    echo "                                                            make or move the clone onto <branch> at <sha> from a bundle on stdin, set <trunk ref> to <trunk sha>, cleaned but for the build folders" >&2
    echo "  have <clone> <sha>...                                     the clone's HEAD, then yes or no for each <sha>" >&2
    echo "  run <clone> <client> [<argument>...]                      the client in the clone" >&2
    echo "  ask <clone> push|text|wait [<argument>...]                a request the runner answers" >&2
    echo "  request <clone>, answer <clone> <id>                      the runner's side of ask" >&2
    echo "  bundle <clone> <base> <branch>                            the branch's commits after <base> as a bundle on stdout" >&2
    echo "  state <clone>                                             the clone's HEAD, then its changed and untracked paths" >&2
    echo "  body <clone> <file>                                       the file at the clone's top, nothing when it is absent" >&2
    echo "  inside <clone> <seconds> [<argument>...]                  the shell script on stdin saved and run in the clone with no stdin, ended" >&2
    echo "                                                            with all it started past <seconds>; the last 4000 bytes of its output and its exit code" >&2
    echo "  stop <clone>                                              the clone's running client ended" >&2
    exit 2
    ;;
esac
