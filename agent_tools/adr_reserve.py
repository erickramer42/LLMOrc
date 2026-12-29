"""A number for each job's ADR: the next one free on the trunk, on every dispatch branch and in the dispatch state folder's reservations, taken under a lock and given again to the item that asked."""

import json
import subprocess
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from agent_tools import board_edit, open_claims
from agent_tools.precheck import Runner, run_process

FILE = "adr-reservations.json"
PREFIX = "dispatch/"
COMMAND = "python -m agent_tools adr-reserve"
FETCH_SECONDS = 60


class ReserveError(Exception):
    """The number cannot be reserved; the message says why and the fix."""


class Reservation(NamedTuple):
    item: str
    number: int
    again: bool
    trunk: str
    on_trunk: int
    held_by: Dict[int, str]


def _git(run: Runner, repo: str, args: List[str]) -> Tuple[int, str]:
    return run(["git", "--no-optional-locks", "-C", repo, *args], repo, None)


def numbers_at(run: Runner, repo: str, ref: str, adr_dir=open_claims.ADR_DIR) -> Set[int]:
    """The ADR numbers whose heading `ref` holds (empty when it holds none or cannot be read: a branch that is gone
    holds nothing; the trunk is read with `trunk_numbers`)."""
    code, out = _git(run, repo, ["grep", "-h", "-E", r"^## ADR-[0-9]{4}", ref, "--", *open_claims.as_dirs(adr_dir)])
    return {int(n) for n in open_claims.MAIN_HEADING.findall(out)} if code == 0 else set()


def trunk_numbers(run: Runner, repo: str, ref: str, adr_dir=open_claims.ADR_DIR) -> Set[int]:
    """The ADR numbers the trunk `ref` holds; ReserveError when it holds none or cannot be read (quoting git's error),
    as no number can be chosen or compared against what is not seen."""
    code, out = _git(run, repo, ["grep", "-h", "-E", r"^## ADR-[0-9]{4}", ref, "--", *open_claims.as_dirs(adr_dir)])
    if code not in (0, 1):
        raise ReserveError(f"git grep of {ref} failed in {repo} (exit {code}): {out.strip()[:200]}")
    found = {int(n) for n in open_claims.MAIN_HEADING.findall(out)} if code == 0 else set()
    if not found:
        raise ReserveError(f"no '## ADR-NNNN' heading on {ref} in {repo}: git -C {repo} fetch origin to refresh it")
    return found


def branch_refs(run: Runner, repo: str) -> List[str]:
    """Each dispatch branch, local and on origin: the work no pull request has merged yet."""
    code, out = _git(run, repo, ["for-each-ref", "--format=%(refname)", f"refs/heads/{PREFIX}",
                                 f"refs/remotes/origin/{PREFIX}"])
    return sorted(set(out.split())) if code == 0 else []


def fetch(repo: str) -> str:
    """Refresh origin's branches; a note when that failed (the reservation then reads what the clone last saw)."""
    try:
        done = subprocess.run(["git", "-C", repo, "fetch", "--quiet", "--prune", "origin"], capture_output=True,
                              text=True, check=False, timeout=FETCH_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"git fetch origin did not run ({exc}): the number reads the branches this clone last saw"
    if done.returncode != 0:
        return f"git fetch origin failed ({done.stderr.strip()[:120]}): the number reads the branches this clone last saw"
    return ""


def read_book(path: Path) -> Dict[str, int]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ReserveError(f"cannot read {path}: {exc}: fix or delete the file") from None
    if not isinstance(raw, dict) or not all(isinstance(k, str) and isinstance(v, int) for k, v in raw.items()):
        raise ReserveError(f"{path} is not an {{item: number}} object: fix or delete the file")
    return raw


def reserve(repo: str, item: str, trunk_ref: str, state_dir: Path, run: Runner = run_process,
            adr_dir=open_claims.ADR_DIR) -> Reservation:
    """The item's number: the one it holds while neither the trunk nor another dispatch branch has it, else one past the
    highest on the trunk, on any dispatch branch and in any reservation, written to the state folder before the lock
    is let go. The trunk and the branches are read before the lock, which covers only the book's read and write."""
    if not item.strip():
        raise ReserveError("no item to reserve for: pass --item <name>, or run it on the job's branch")
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ReserveError(f"cannot use the dispatch state folder {state_dir}: {exc}") from None
    path = state_dir / FILE
    try:
        on_trunk = trunk_numbers(run, repo, trunk_ref, adr_dir)
    except ReserveError as exc:
        raise ReserveError(f"{exc}, or pass the trunk with --branch and the clone with --repo") from None
    own = {f"refs/heads/{item}", f"refs/remotes/origin/{item}"}
    on_branch: Dict[int, List[str]] = {}
    for ref in branch_refs(run, repo):
        for number in numbers_at(run, repo, ref, adr_dir) - on_trunk:
            on_branch.setdefault(number, []).append(ref)
    elsewhere = {n for n, refs in on_branch.items() if not own.issuperset(refs)}
    try:
        with board_edit.locked(path):
            book = read_book(path)
            if item in book and book[item] not in on_trunk and book[item] not in elsewhere:
                return Reservation(item, book[item], True, trunk_ref, max(on_trunk), {})
            held = {n: refs[0].split("refs/", 1)[-1] for n, refs in on_branch.items()}
            for who, number in book.items():
                if who != item:
                    held.setdefault(number, f"reserved for {who}")
            number = max(on_trunk | set(held)) + 1
            board_edit.write(path, json.dumps({**book, item: number}, indent=2, sort_keys=True) + "\n", "\n")
    except BlockingIOError as exc:
        raise ReserveError(f"{exc}: run it again") from None
    except OSError as exc:
        raise ReserveError(f"cannot write {path}: {exc}") from None
    return Reservation(item, number, False, trunk_ref, max(on_trunk), held)


def describe(found: Reservation, note: str = "") -> List[str]:
    how = "already reserved" if found.again else "reserved"
    out = [f"ADR-{found.number:04d} {how} for {found.item} (trunk {found.trunk} ends at ADR-{found.on_trunk:04d}"
           + ("" if found.again else f"; {len(found.held_by)} more held by dispatch branches or reservations") + ")"]
    out += [f"  ADR-{n:04d}: {who}" for n, who in sorted(found.held_by.items())]
    return out + ([f"  note: {note}"] if note else [])


def as_json(found: Reservation, note: str = "") -> dict:
    return {"item": found.item, "number": found.number, "again": found.again, "trunk": found.trunk,
            "trunk_highest": found.on_trunk, "held": [{"adr": n, "by": who} for n, who in sorted(found.held_by.items())],
            "note": note}


def item_of(run: Runner, repo: str, given: Optional[str]) -> str:
    """The item asking: the name given, else the checkout's branch (a job's branch is its own)."""
    if given:
        return given
    code, out = _git(run, repo, ["symbolic-ref", "--short", "-q", "HEAD"])
    return out.strip() if code == 0 else ""
