"""Project.git and Project.patch_id reads named only by full commit ids, run once per test and then reused."""

import re
from unittest import mock

from tasks.projects import Project, ProjectError

FIXED = ("diff", "show", "cat-file", "rev-parse", "merge-base", "ls-tree")
COMMIT = re.compile(r"[0-9a-f]{40}(\^\{commit\}|\^\{tree\}|:.+)?")


def _fixed(args) -> bool:
    if not args or args[0] not in FIXED:
        return False
    named = []
    for arg in args[1:]:
        if arg == "--":
            break
        if not arg.startswith("-"):
            named.append(arg)
    if args[0] == "diff" and len(named) < 2:
        return False
    return bool(named) and all(COMMIT.fullmatch(a) for a in named)


def _once(answers: dict, key, read, refusal_holds: bool):
    if key not in answers:
        try:
            answers[key] = (read(), None)
        except ProjectError as exc:
            if not refusal_holds:
                raise
            answers[key] = (None, exc)
    value, refused = answers[key]
    if refused is not None:
        raise ProjectError(str(refused))
    return value


def answer_once(case) -> None:
    """Patches Project for the test case: a fixed read that succeeds is run once and its output reused, and a
    cat-file -e of a path a fixed commit lacks is refused again without git."""
    real_git, real_patch_id = Project.git, Project.patch_id
    answers = {}

    def git(self, *args, cwd=None, ok=(0,), **kw):
        if tuple(ok) != (0,) or not _fixed(args):
            return real_git(self, *args, cwd=cwd, ok=ok, **kw)
        return _once(answers, (str(self.root), str(cwd), args),
                     lambda: real_git(self, *args, cwd=cwd, ok=ok, **kw), args[:2] == ("cat-file", "-e"))

    def patch_id(self, base, head):
        if not (COMMIT.fullmatch(base) and COMMIT.fullmatch(head)) or ":" in base + head or "^" in base + head:
            return real_patch_id(self, base, head)
        value = _once(answers, (str(self.root), "patch-id", base, head),
                      lambda: real_patch_id(self, base, head), False)
        return value[0], list(value[1])

    for name, fake in (("git", git), ("patch_id", patch_id)):
        patch = mock.patch.object(Project, name, fake)
        patch.start()
        case.addCleanup(patch.stop)
