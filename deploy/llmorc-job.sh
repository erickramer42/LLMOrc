#!/bin/sh
set -eu
step=$1
dir=$2
shift 2
case "$step" in
prepare)
    url=$1
    branch=$2
    sha=$3
    shift 3
    mkdir -p "$dir"
    if [ ! -d "$dir/.git" ]; then
        git clone --quiet "$url" "$dir"
    fi
    cd "$dir"
    if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
        echo "llmorc-job: $dir holds uncommitted work of an earlier job: commit and push it or drop it there first" >&2
        exit 3
    fi
    git fetch --quiet --prune origin
    if ! git cat-file -e "$sha^{commit}" 2>/dev/null; then
        echo "llmorc-job: $sha is not on origin: push it before the job starts" >&2
        exit 4
    fi
    git checkout --quiet --force -B "$branch" "$sha"
    count=$#
    for keep do
        set -- "$@" -e "/$keep/"
    done
    shift "$count"
    git clean -ffdxq "$@"
    ;;
run)
    cd "$dir"
    echo $$ > .git/llmorc-job.pid
    exec "$@"
    ;;
push)
    git -C "$dir" push --quiet origin "HEAD:refs/heads/$1"
    ;;
state)
    git -C "$dir" rev-parse HEAD
    git -C "$dir" status --porcelain --untracked-files=all
    ;;
body)
    if [ -f "$dir/$1" ]; then
        cat "$dir/$1"
    fi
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
    echo "  prepare <clone> <url> <branch> <sha> [<build folder>...]  clone or move onto <branch> at <sha>, cleaned but for the build folders" >&2
    echo "  run <clone> <client> [<argument>...]                      the client in the clone" >&2
    echo "  push <clone> <branch>                                     the clone's HEAD pushed to <branch>" >&2
    echo "  state <clone>                                             the clone's HEAD, then its changed and untracked paths" >&2
    echo "  body <clone> <file>                                       the file at the clone's top, nothing when it is absent" >&2
    echo "  stop <clone>                                              the clone's running client ended" >&2
    exit 2
    ;;
esac
