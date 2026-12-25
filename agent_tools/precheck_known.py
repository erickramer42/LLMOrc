"""Pushed refs that need no precheck: deletes, a sha the project's own records name as passed, a sha the remote already holds."""

import os
from pathlib import Path
from typing import List, Optional

from . import precheck, precheck_hook

HEADS = "refs/heads/"


def deleting(lines: List[str]) -> bool:
    """True when stdin holds ref lines and every one deletes a ref."""
    refs = [precheck_hook.parse(line) for line in lines if line.strip()]
    return bool(refs) and all(ref is not None and ref[1] == precheck_hook.ZERO for ref in refs)


def _roots(repo: str, run: precheck.Runner) -> List[Path]:
    roots = []
    for args, up in ((["--show-toplevel"], False), (["--path-format=absolute", "--git-common-dir"], True)):
        code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", *args], repo, None)
        if code == 0 and out.strip():
            roots.append(Path(out.strip()).parent if up else Path(out.strip()))
    return roots


def recorded(repo: str, sha: str, records: List[str], run: precheck.Runner) -> bool:
    """True when a record template names a file for this sha under the checkout or the git directory's parent."""
    if not records:
        return False
    return any(os.path.isfile(root / template.replace("{sha}", sha)) for root in _roots(repo, run)
               for template in records)


def held(repo: str, remote: str, ref: str, sha: str, run: precheck.Runner) -> bool:
    """True when the remote-tracking ref of a pushed branch is already this sha: an earlier push URL took it."""
    if not remote or not ref.startswith(HEADS):
        return False
    code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--verify", "-q",
                     f"refs/remotes/{remote}/{ref[len(HEADS):]}"], repo, None)
    return code == 0 and out.strip() == sha


def known(repo: str, lines: List[str], remote: str, records: List[str],
          run: precheck.Runner = precheck.run_process) -> Optional[str]:
    """Why no precheck is needed, None when any pushed ref is not covered: all deletes, or each ref's sha recorded as
    passed or already held by the remote."""
    if deleting(lines):
        return "only deletes"
    refs = [precheck_hook.parse(line) for line in lines if line.strip()]
    if not refs or any(ref is None for ref in refs):
        return None
    for ref in refs:
        if ref[1] != precheck_hook.ZERO and not (recorded(repo, ref[1], records, run)
                                                 or held(repo, remote, ref[2], ref[1], run)):
            return None
    return "each pushed sha is recorded as passed or already on the remote"
