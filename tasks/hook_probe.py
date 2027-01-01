"""git-hook-probe, a person's throwaway-ref check of a plain git remote's server hook, and the record server_guard hook needs (plain-git design item 8, ADR-0230)."""

import getpass
import hashlib
import json
import os
import secrets
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from tasks import job_guard, stop_writes
from tasks.dispatch_config_host import shown
from tasks.projects import ProjectError, load_project

COMMAND = "git-hook-probe"
COMMANDS = (COMMAND,)
FORMAT = 1
FOLDER = "hook_probes"
MAX_AGE = timedelta(days=30)
CLOCK_SLOP = timedelta(minutes=5)
MARK = "llmorc-pre-receive: refused"
DECLINED = "pre-receive hook declined"
PUSH_S = 120


class ProbeError(ValueError):
    """No probe record lets the remote's hook count as a guard, or the probe could not run; the message says why."""


def now() -> datetime:
    return datetime.now(timezone.utc)


def path(records: Path, remote: str) -> Path:
    """The record of one remote, named by a digest of its exact address."""
    return Path(records) / FOLDER / f"{hashlib.sha256(remote.encode('utf-8')).hexdigest()[:24]}.json"


def fix(project: str) -> str:
    return f"python -m tasks {COMMAND} --project {project}"


def require(records: Optional[Path], remote: str, project: str, at: Optional[datetime] = None) -> dict:
    """The passing probe record of remote; ProbeError naming git-hook-probe when there is none, it cannot be read, it is of
    another remote, it did not pass, or it is older than MAX_AGE or dated ahead of the clock."""
    at = at or now()

    def refused(why: str) -> ProbeError:
        return ProbeError(f"server_guard hook counts as a guard only once the remote was seen to refuse: {why}; run "
                          f"`{fix(project)}` (docs/usage-dispatch.md, \"The server hook for a plain git remote\")")

    if records is None:
        raise refused("no records folder is set, so no probe record can be read")
    file = path(records, remote)
    try:
        rec = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise refused(f"no probe record of {remote!r} is at {file}") from None
    except (OSError, ValueError) as exc:
        raise refused(f"the probe record {file} cannot be read ({exc})") from None
    if not isinstance(rec, dict) or rec.get("format") != FORMAT:
        raise refused(f"the probe record {file} is not of format {FORMAT}")
    if rec.get("remote") != remote:
        raise refused(f"the probe record {file} is of {rec.get('remote')!r}, not {remote!r}")
    if rec.get("passed") is not True:
        raise refused(f"the probe of {remote!r} at {rec.get('at')} did not pass")
    try:
        taken = datetime.fromisoformat(rec["at"])
    except (KeyError, TypeError, ValueError):
        raise refused(f"the probe record {file} has no readable time") from None
    if taken.tzinfo is None:
        raise refused(f"the probe record {file} has a time with no zone")
    if taken > at + CLOCK_SLOP:
        raise refused(f"the probe of {remote!r} is dated {rec['at']}, ahead of the clock")
    if at - taken > MAX_AGE:
        raise refused(f"the probe of {remote!r} at {rec['at']} is older than {MAX_AGE.days} days")
    return rec


class Step(NamedTuple):
    name: str
    specs: Tuple[str, ...]
    accepted: bool
    why: Dict[str, str]


def _git(cwd: Path, run: Callable, *args: str, data: Optional[str] = None,
         timeout: int = PUSH_S) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": "llmorc probe", "GIT_AUTHOR_EMAIL": "probe@invalid",
           "GIT_COMMITTER_NAME": "llmorc probe", "GIT_COMMITTER_EMAIL": "probe@invalid"}
    return run(["git", "-C", str(cwd), "-c", "push.gpgSign=false", "-c", "commit.gpgSign=false", *args],
               input=data, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
               timeout=timeout, env=env)


def _commit(repo: Path, run: Callable, text: str) -> str:
    blob = _git(repo, run, "hash-object", "-w", "--stdin", data=text).stdout.strip()
    tree = _git(repo, run, "mktree", data=f"100644 blob {blob}\tprobe.txt\n").stdout.strip()
    sha = _git(repo, run, "commit-tree", tree, "-m", text).stdout.strip()
    if len(sha) not in (40, 64):
        raise ProbeError("the probe could not make its throwaway commits in a temporary repository")
    return sha


def _porcelain(out: str) -> Dict[str, str]:
    """Each pushed ref's porcelain line (`<flag>\t<from>:<to>\t<summary>`), keyed by the ref it named on the remote."""
    found = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and ":" in parts[1]:
            found[parts[1].split(":", 1)[1]] = line
    return found


def _judge(step: Step, done: subprocess.CompletedProcess) -> Tuple[bool, str]:
    lines = _porcelain(done.stdout or "")
    err = done.stderr or ""
    refs = [s.split(":", 1)[1] for s in step.specs]
    if step.accepted:
        line = lines.get(refs[0], "")
        ok = done.returncode == 0 and line[:1] in ("*", " ", "+") and MARK not in err
        return ok, line or err.strip()[-300:] or f"exit {done.returncode}"
    seen = []
    for ref in refs:
        line = lines.get(ref, "")
        seen.append(line or f"no porcelain line for {ref}")
        if not (line.startswith("!") and "[remote rejected]" in line and DECLINED in line):
            return False, "; ".join(seen + [err.strip()[-300:]])
    for ref, why in step.why.items():
        want = f"{MARK} {ref}: {why}"
        if want not in err:
            return False, "; ".join(seen + [f"no hook line {want!r}", err.strip()[-300:]])
        seen.append(want)
    return done.returncode != 0, "; ".join(seen)


def _listing(repo: Path, remote: str, run: Callable) -> Optional[Dict[str, str]]:
    done = _git(repo, run, "ls-remote", remote)
    if done.returncode != 0:
        return None
    refs = {}
    for line in done.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        refs[ref] = sha
    return refs


def probe(remote: str, project: str, run: Callable = subprocess.run, at: Optional[datetime] = None) -> dict:
    """Pushes the throwaway steps to remote from a temporary repository and returns the record: each step's expectation
    and what the remote said, the refs left on the remote, and passed only when every step went as a correct hook makes it.
    The stop-writes switch of the project refuses it before any push."""
    stop_writes.check("git-hook-probe push", project=project)
    at = at or now()
    tag = f"llmorc-probe-{at.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    kept, other, mixed_kept, mixed_other = (f"refs/heads/dispatch/{tag}", f"refs/heads/{tag}", f"refs/heads/dispatch/{tag}-m",
                                            f"refs/heads/{tag}-m")
    tag_ref = f"refs/tags/{tag}"
    checks: List[dict] = []
    with tempfile.TemporaryDirectory(prefix="llmorc-probe-") as tmp:
        repo = Path(tmp)
        if _git(repo, run, "init", "-q").returncode != 0:
            raise ProbeError("the probe could not make a temporary repository")
        first = _commit(repo, run, f"{tag} first\n")
        second = _commit(repo, run, f"{tag} second, not a descendant of the first\n")
        steps = (
            Step("a branch outside refs/heads/dispatch/ is refused", (f"{first}:{other}",), False,
                 {other: "not under refs/heads/dispatch/"}),
            Step("a tag is refused", (f"{first}:{tag_ref}",), False, {tag_ref: "a tag"}),
            Step("a push with one refused line is refused whole", (f"{first}:{mixed_kept}", f"{first}:{mixed_other}"), False,
                 {mixed_other: "not under refs/heads/dispatch/"}),
            Step("a new dispatch branch is taken", (f"{first}:{kept}",), True, {}),
            Step("a non-fast-forward of a dispatch branch is refused", (f"+{second}:{kept}",), False,
                 {kept: "not a fast-forward"}),
            Step("a deletion of a dispatch branch is refused", (f":{kept}",), False, {kept: "a deletion"}),
        )
        for step in steps:
            done = _git(repo, run, "push", "--no-signed", "--porcelain", remote, *step.specs)
            ok, saw = _judge(step, done)
            checks.append({"name": step.name, "push": list(step.specs), "ok": ok, "saw": saw})
        refs = _listing(repo, remote, run)
    want = {kept: first, other: None, tag_ref: None, mixed_kept: None, mixed_other: None}
    if refs is None:
        checks.append({"name": "the remote's refs after the probe", "ok": False, "saw": "git ls-remote failed"})
        left: List[str] = []
    else:
        wrong = [f"{ref} is {refs.get(ref) or 'absent'}" for ref, sha in want.items() if refs.get(ref) != sha]
        checks.append({"name": "the remote's refs after the probe: only the new dispatch branch, at its first commit",
                       "ok": not wrong, "saw": "; ".join(wrong) or f"{kept} at {first}, the others absent"})
        left = sorted(ref for ref in want if ref in refs)
    return {"format": FORMAT, "remote": remote, "at": at.isoformat(timespec="seconds"),
            "passed": all(c["ok"] for c in checks), "checks": checks, "left": left, "by": _user(),
            "not_probed": "the trunk, which no probe push names; its rule is pinned by tests/test_git_server_hook.py"}


def _user() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError, ImportError):
        return ""


def write(records: Path, rec: dict) -> Path:
    file = path(records, rec["remote"])
    file.parent.mkdir(parents=True, exist_ok=True)
    part = file.with_suffix(".part")
    part.write_text(json.dumps(rec, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(part, file)
    return file


def remote_of(project: str, projects_file: Optional[Path]) -> str:
    """The host block's remote of a plain git project behind server_guard hook; ProbeError for any other project."""
    try:
        proj = load_project(project, projects_file)
    except (ProjectError, OSError, ValueError) as exc:
        raise ProbeError(f"project {project} cannot be read: {exc}") from None
    host = proj.host
    if host.kind != "git" or host.server_guard != "hook":
        raise ProbeError(f"project {project} is not a plain git project with server_guard hook, so it has no hook to probe")
    return host.remote


def run_probe(records: Path, project: str, projects_file: Optional[Path], run: Callable = subprocess.run) -> Tuple[dict, Path]:
    """A person's probe of the project's remote; the record, always written, and its path. Refused under a dispatcher job."""
    job_guard.refuse("a server hook probe")
    rec = probe(remote_of(project, projects_file), project, run)
    return rec, write(records, rec)


def report(rec: dict, file: Path) -> str:
    lines = [f"{'passed' if rec['passed'] else 'FAILED'}: the server hook of {shown(rec['remote'])} at {rec['at']}"]
    lines += [f"  {'ok ' if c['ok'] else 'BAD'} {c['name']}" + ("" if c["ok"] else f": {c['saw']}") for c in rec["checks"]]
    lines.append(f"record: {file}")
    if rec["left"]:
        lines.append("left on the remote (a push may not delete them; on the server run "
                     "`git update-ref -d <ref>` in the bare repository): " + ", ".join(rec["left"]))
    if not rec["passed"]:
        lines.append("dispatch refuses this remote until a probe passes; see docs/usage-dispatch.md, "
                     "\"The server hook for a plain git remote\"")
    return "\n".join(lines)


def add_parser(sub) -> None:
    p = sub.add_parser(COMMAND, help="Check from this machine that a plain git project's remote runs the llmorc server "
                                     "hook, with throwaway refs only, and write the probe record server_guard hook needs")
    p.add_argument("--project", required=True)


def command(board, args, run: Callable = subprocess.run) -> int:
    """git-hook-probe; 0 when the probe passed, 1 with the reason when it failed or was refused."""
    try:
        rec, file = run_probe(board.dir.parent, args.project, board.projects_file, run)
    except (ProbeError, job_guard.JobRefused, OSError, subprocess.SubprocessError) as exc:
        print(f"refused: {exc}")
        return 1
    print(report(rec, file))
    return 0 if rec["passed"] else 1
