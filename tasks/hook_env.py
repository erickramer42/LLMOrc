"""The shell function a git hook starts each child command through, with none of git's repository variables set."""

from typing import List

NAME = "git_clean"


def lines() -> List[str]:
    """`git_clean <command> [args]`: runs the command in a subshell from the checkout's top folder, or the hook's folder
    when there is no work tree, with every variable `git rev-parse --local-env-vars` lists unset, and the
    GIT_CONFIG_KEY_<n> and GIT_CONFIG_VALUE_<n> pairs that GIT_CONFIG_COUNT counts, so git finds the checkout by its
    folder: with GIT_DIR set, a suite's `git init` in a scratch folder re-inits the shared repository instead
    (core.bare=true for every worktree). The hook's own shell keeps them all: git's push runs in the process that
    started the hook, with the settings it read before."""
    return [
        f"{NAME}() (",
        '    TOP=$(git rev-parse --show-toplevel 2>/dev/null) && [ -n "$TOP" ] && cd "$TOP"',
        "    unset $(git rev-parse --local-env-vars 2>/dev/null) \\",
        "        $(env | sed -n -e 's/^\\(GIT_CONFIG_KEY_[0-9][0-9]*\\)=.*/\\1/p' -e 's/^\\(GIT_CONFIG_VALUE_[0-9][0-9]*\\)=.*/\\1/p')",
        '    exec "$@"',
        ")"]
