#!/bin/sh
MARKER="main-ref-guard v1"
ZERO=0000000000000000000000000000000000000000

install_hook() {
    apply=0
    case "$1" in
        "") ;;
        --apply) apply=1 ;;
        *) echo "usage: main_ref_guard.sh install [--apply]" >&2; return 2 ;;
    esac
    common=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || {
        echo "not inside a git repository" >&2; return 2; }
    gitdir=$(git rev-parse --path-format=absolute --git-dir)
    [ "$gitdir" = "$common" ] || {
        echo "run install from the main checkout, not a linked worktree" >&2; return 2; }
    hooks=$(git rev-parse --path-format=absolute --git-path hooks)
    target="$hooks/reference-transaction"
    self=$0
    if [ -e "$target" ]; then
        if cmp -s "$self" "$target"; then
            echo "up to date: $target"
            return 0
        fi
        if ! grep -q "^MARKER=\"$MARKER\"\$" "$target"; then
            echo "refused: $target is a foreign hook; move it aside first" >&2
            return 1
        fi
    fi
    if [ "$apply" = 1 ]; then
        mkdir -p "$hooks" && cp "$self" "$target" && chmod +x "$target" || return 1
        echo "installed: $target"
    else
        echo "dry run: would write $target (add --apply)"
    fi
}

new_worktree_head() {
    [ -n "$gitdir" ] && [ -n "$common" ] || return 1
    [ -e "$gitdir/HEAD.lock" ] && return 1
    case "$1" in
        ref:*) want="ref: ${1#ref:}" ;;
        *) want="$1" ;;
    esac
    for lock in "$common"/worktrees/*/HEAD.lock; do
        [ -f "$lock" ] || continue
        [ -e "${lock%/HEAD.lock}/locked" ] || continue
        [ "$(cat "$lock")" = "$want" ] && return 0
    done
    return 1
}

guarded() {
    for branch in $(git config --get mainRefGuard.branches || echo "dev main"); do
        [ "$1" = "refs/heads/$branch" ] && return 0
    done
    return 1
}

restore_tree() {
    gitdir=$(git rev-parse --path-format=absolute --git-dir 2>/dev/null) || return 0
    marker="$gitdir/main-ref-guard.refused"
    [ -e "$marker" ] || return 0
    rm -f "$marker"
    top=$(git rev-parse --show-toplevel 2>/dev/null) || return 0
    if (cd "$top" && git restore --source=HEAD --staged --worktree :/); then
        echo "main-ref-guard: restored the index and working tree to HEAD after the refused move" >&2
    else
        echo "main-ref-guard: could not restore the tree; run git restore --source=HEAD --staged --worktree :/" >&2
    fi
    return 0
}

run_hook() {
    if [ "$1" = "aborted" ]; then restore_tree; return 0; fi
    [ "$1" = "prepared" ] || return 0
    [ "$LLMORC_MAIN_PULL" = "1" ] && return 0
    gitdir=$(git rev-parse --path-format=absolute --git-dir 2>/dev/null)
    common=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
    in_main=0
    [ -n "$gitdir" ] && [ "$gitdir" = "$common" ] && in_main=1
    while read -r old new ref; do
        if [ "$ref" != "HEAD" ]; then
            [ "$new" = "$ZERO" ] && continue
            [ "$new" = "$(git rev-parse -q --verify "$ref" 2>/dev/null)" ] && continue
        fi
        if guarded "$ref"; then
            echo "refused: $ref is the main checkout's branch; only the pull moves it (LLMORC_MAIN_PULL=1)" >&2
            [ "$in_main" = 1 ] && : > "$gitdir/main-ref-guard.refused"
            return 1
        fi
        if [ "$ref" = "HEAD" ] && [ "$in_main" = 1 ]; then
            new_worktree_head "$new" && continue
            echo "refused: HEAD of the main checkout moves only in the pull (LLMORC_MAIN_PULL=1)" >&2
            : > "$gitdir/main-ref-guard.refused"
            return 1
        fi
    done
    return 0
}

case "$1" in
    install) install_hook "$2"; exit $? ;;
    preparing | prepared | committed | aborted) run_hook "$1"; exit $? ;;
    *) echo "usage: main_ref_guard.sh install [--apply]" >&2; exit 2 ;;
esac
