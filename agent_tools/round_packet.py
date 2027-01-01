"""One pull request's hand-check packet from gh, git, the review records and the dispatcher, read only but the --checked mark."""

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from agent_tools import bounded, brief_pr
from agent_tools.logtext import shorten
from agent_tools.runlog import fit
from tasks import dispatch_config, dispatch_hold, dispatch_state, github_host

PACKET_BYTES = 2400
CUT_NOTE_BYTES = 90
COMMITS_SHOWN = 12
FILES_SHOWN = 8
NOTE_CHARS = 300
WEB_CHARS = 600
ERROR_CHARS = 100
VIEW_FIELDS = "number,title,state,isDraft,autoMergeRequest,headRefName,headRefOid,baseRefName,labels"
FULL_SHA = re.compile(r"[0-9a-f]{40}")
FAILS = brief_pr.FAILS + (subprocess.SubprocessError,)


class PacketError(Exception):
    """A part of the packet could not be read; the message says why."""


def _why(exc: Exception) -> str:
    return shorten(" ".join(str(exc).split()) or type(exc).__name__, ERROR_CHARS)


def _slug(repo: str) -> str:
    return repo.replace("/", "__")


def mark_path(records: Path, repo: str, number: int) -> Path:
    """The file --checked writes: the head a coordinator last checked by hand."""
    return Path(records) / "pr_reviews" / f"{_slug(repo)}_pr{int(number)}.checked.json"


def view(repo: str, number: int, run=None, host: str = github_host.DEFAULT_HOST) -> dict:
    """The pull request's title, state, draft flag, auto-merge request, branches, head and labels from gh."""
    args = ["gh", "pr", "view", str(int(number)), "--repo", repo, "--json", VIEW_FIELDS]
    try:
        done = (run or bounded.run)(args, capture_output=True, check=False, timeout=bounded.GH_SECS,
                                    **github_host.gh_kwargs(host))
    except subprocess.TimeoutExpired:
        raise PacketError(f"gh pr view {number} gave no answer in {bounded.GH_SECS} s") from None
    if done.returncode != 0:
        said = (done.stderr or b"").decode("utf-8", "replace").strip()
        raise PacketError(f"gh pr view {number} failed: {said[:200] or done.returncode}")
    out = json.loads(done.stdout)
    if not isinstance(out, dict) or not FULL_SHA.fullmatch(str(out.get("headRefOid") or "")):
        raise PacketError(f"gh pr view {number} gave no head commit")
    return out


def last_checked(records: Path, repo: str, number: int) -> tuple[str, str]:
    """(sha, what recorded it) of the newest hand check of the pull request: a --checked mark or a hand check record
    with a body; ("", "") when there is none. A record that does not parse raises, so it reads as unread."""
    found = []
    mark = mark_path(records, repo, number)
    if mark.is_file():
        data = json.loads(mark.read_text(encoding="utf-8"))
        found.append((str(data["checked_utc"]), str(data["head"]), "round --checked"))
    folder = Path(records) / "pr_reviews"
    for where in sorted(folder.glob(f"{_slug(repo)}_pr{int(number)}_*.hand_check.json")):
        data = json.loads(where.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("body") and data.get("head"):
            found.append((str(data.get("recorded_utc") or ""), str(data["head"]), "hand check record"))
    if not found:
        return "", ""
    _, sha, how = max(found)
    return sha, how


def _git(root: Path, args: list[str], run) -> tuple[int, str]:
    try:
        done = (run or bounded.run)(["git", "--no-optional-locks", "-C", str(root), *args],
                                    capture_output=True, check=False, timeout=bounded.GIT_SECS)
    except subprocess.TimeoutExpired:
        raise PacketError(f"git {args[0]} gave no answer in {bounded.GIT_SECS} s") from None
    return done.returncode, (done.stdout or b"").decode("utf-8", "replace")


def _has(root: Path, ref: str, run) -> bool:
    return _git(root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], run)[0] == 0


def _range(root: Path, pull: dict, last: str, run, unread: bool = False) -> tuple[list[str], str]:
    """The git log range of the branch's own commits since `last` (merges and the trunk's commits left out), and a
    note when `last` is not in the clone or the hand check could not be read (`unread`)."""
    head, base = pull["headRefOid"], f"origin/{pull.get('baseRefName') or 'main'}"
    if not _has(root, head, run) or not _has(root, base, run):
        _git(root, ["fetch", "-q", "--no-tags", "origin", pull.get("baseRefName") or "main",
                    f"refs/pull/{int(pull['number'])}/head"], run)
    if not _has(root, head, run):
        raise PacketError(f"head {head[:8]} is not in {root} even after a fetch")
    if not _has(root, base, run):
        raise PacketError(f"no {base} in {root}")
    spec = [head, f"^{base}"]
    if unread:
        return spec, f"since {base} (last hand check not read)"
    if not last:
        return spec, f"never hand-checked: every commit since {base}"
    if not _has(root, last, run):
        return spec, f"last checked {last[:8]} is not in the clone (rewritten?): every commit since {base}"
    return spec + [f"^{last}"], f"since the last hand check at {last[:8]}"


def commit_lines(root: Path, pull: dict, last: str, run=None, unread: bool = False) -> list[str]:
    """Each own commit since the last hand-checked head (every one since the base when that is `unread`), newest
    first, then the diff stat of those commits."""
    spec, said = _range(root, pull, last, run, unread)
    code, log = _git(root, ["log", "--no-merges", "--format=%h %s", *spec, "--"], run)
    if code != 0:
        raise PacketError("git log failed")
    commits = [x for x in log.splitlines() if x.strip()]
    if not commits:
        return [f"commits {said}: none"]
    out = [f"commits {said} ({len(commits)}, no merges):"]
    out += [f"  {shorten(c, 100)}" for c in commits[:COMMITS_SHOWN]]
    if len(commits) > COMMITS_SHOWN:
        out.append(f"  ... {len(commits) - COMMITS_SHOWN} more")
    code, stat = _git(root, ["log", "--no-merges", "--numstat", "--format=", *spec, "--"], run)
    if code != 0:
        return out + ["diff stat: not read (git log --numstat failed)"]
    return out + stat_lines(stat)


def stat_lines(numstat: str) -> list[str]:
    """The files the commits touched, most lines changed first, summed over the commits."""
    files: dict = {}
    for row in numstat.splitlines():
        parts = row.split("\t")
        if len(parts) != 3:
            continue
        add, cut = (int(x) if x.isdigit() else 0 for x in parts[:2])
        was = files.get(parts[2], (0, 0))
        files[parts[2]] = (was[0] + add, was[1] + cut)
    if not files:
        return ["diff stat: no file changes"]
    adds, cuts = sum(a for a, _ in files.values()), sum(c for _, c in files.values())
    ranked = sorted(files.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))
    out = [f"diff stat: {len(files)} files, +{adds} -{cuts}"]
    out += [f"  {name} +{a} -{c}" for name, (a, c) in ranked[:FILES_SHOWN]]
    if len(ranked) > FILES_SHOWN:
        out.append(f"  ... {len(ranked) - FILES_SHOWN} more files")
    return out


def note_lines(project: str, number: int) -> list[str]:
    """The fix note: the newest dispatcher job record of the pull request, its state, note and report's first words, then
    a line for each round on it that used the web (tasks/dispatch_web.py)."""
    try:
        cfg = dispatch_config.load(project)
    except dispatch_config.DispatchError as exc:
        return [f"fix note: no dispatcher ({_why(exc)})"]
    records = dispatch_state.read_all(cfg.state_dir)
    rec = dispatch_state.for_pr(records, int(number))
    if rec is None:
        bad = sum(1 for r in records if r.get("state") == "unreadable")
        if bad:
            return [f"fix note: not read ({bad} job record{'s' if bad > 1 else ''} unreadable)"]
        return [f"fix note: none, no dispatcher job holds #{number}"]
    out = [shorten(f"fix note: {rec.get('item')} round {rec.get('round')} {rec.get('state')}"
                   + (f": {' '.join(str(rec['note']).split())}" if rec.get("note") else ""), NOTE_CHARS)]
    body = " ".join(str(rec.get("body") or "").split())
    if body:
        out.append(f"  job said: {shorten(body, NOTE_CHARS)}")
    out += claim_line(rec)
    from tasks import dispatch_web
    return out + [f"  {shorten(w, WEB_CHARS)}" for w in dispatch_web.for_pr(records, int(number))]


CLAIM_SAID = {"backed": "a test run after the last code edit passed", "contradicted": "the last test run after the last code edit failed",
              "unbacked": "no test run after the last code edit", "unknown": "the stream log is missing or cut"}


def claim_line(rec: dict) -> list[str]:
    """The job's claim that its tests passed as its stream log bears it out (dispatch.test_claims): one warning line
    with the outcome and the command; none when the job claimed nothing or the check is off."""
    found = rec.get("test_claim")
    if not isinstance(found, dict):
        return []
    said = CLAIM_SAID.get(str(found.get("outcome")), str(found.get("outcome")))
    command = f": `{found['command']}`" if found.get("command") else ""
    return [shorten(f"  tests claim {found.get('outcome')}, {said}{command}", NOTE_CHARS)]


def state_lines(proj, pull: dict, last: str, unread: bool = False) -> list[str]:
    """Draft or ready, armed or not, whether the head is the checked one (not read when the hand check is `unread`),
    and the dispatcher's arm hold."""
    auto = pull.get("autoMergeRequest")
    armed = f"armed ({str(auto.get('mergeMethod') or '').lower() or 'auto'})" if auto else "not armed"
    labels = [str(x.get("name")) for x in pull.get("labels") or [] if isinstance(x, dict)]
    held = [x for x in labels if "hold" in x.lower()]
    if unread:
        checked = "head check not read"
    else:
        checked = "head checked" if last == pull["headRefOid"] else "head not checked"
    out = [f"state: {str(pull.get('state')).lower()}, {'draft' if pull.get('isDraft') else 'ready'}, {armed}, {checked}"
           + (f", labels {', '.join(held)}" if held else "")]
    try:
        why = dispatch_hold.arm_held(dispatch_config.load(proj.name))
        out.append(f"hold: {shorten(why, NOTE_CHARS)}" if why else "hold: none, arming is on")
    except dispatch_config.DispatchError as exc:
        out.append(f"hold: no dispatcher ({_why(exc)})")
    return out


def _part(name: str, read) -> list[str]:
    try:
        return list(read())
    except FAILS + (PacketError,) as exc:
        return [f"{name}: not read ({_why(exc)})"]


def build(proj, records: Path, number: int, run=None, budget: int = PACKET_BYTES) -> tuple[list[str], dict | None]:
    """The packet's lines cut to `budget` bytes, and the pull request as gh gave it (None when unread); every part
    that cannot be read says so and the rest still read."""
    try:
        pull = view(proj.github, number, run, proj.github_host)
    except FAILS + (PacketError,) as exc:
        return [f"#{number}: not read ({_why(exc)})"], None
    unread = False
    try:
        last, how = last_checked(records, proj.github, number)
        since = f"last hand check {last[:8]} ({how})" if last else "never hand-checked"
    except FAILS as exc:
        last, since, unread = "", f"last hand check: not read ({_why(exc)})", True
    head = [shorten(f"#{number} {pull.get('title') or ''}", 120),
            f"branch {pull.get('headRefName')} -> {pull.get('baseRefName')}, head {pull['headRefOid'][:8]}; {since}"]
    answer = SimpleNamespace(pr=int(number), head=pull["headRefOid"], state=str(pull.get("state") or "").lower())
    body = _part("state", lambda: state_lines(proj, pull, last, unread))
    body += _part("fix note", lambda: note_lines(proj.name, number))
    body += _part("commits", lambda: commit_lines(proj.root, pull, last, run, unread))
    body += brief_pr.ci_lines(proj, answer, run)
    body += brief_pr.item_lines(proj, answer)
    out, cut = fit(head, body, budget - CUT_NOTE_BYTES)
    if cut:
        out.append(f"... {cut} more lines cut at {budget} bytes: agent_tools ci {number} and review {number}")
    return out, pull


def mark(records: Path, repo: str, number: int, head: str, clock=None) -> Path:
    """Records `head` as hand-checked for the pull request, replacing an earlier mark."""
    if not FULL_SHA.fullmatch(head):
        raise PacketError("the head to mark is a full 40-character commit id")
    when = (clock or (lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))()
    where = mark_path(records, repo, number)
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text(json.dumps({"repo": repo, "pr": int(number), "head": head, "checked_utc": when}, indent=1),
                     encoding="utf-8")
    return where


def size(lines: list[str]) -> int:
    return sum(len(x.encode("utf-8")) + 1 for x in lines)
