"""A pull request's failing CI jobs, read through gh with GET only (ADR-0027); the rest is pure."""

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from urllib.parse import quote

from agent_tools import build_log, ctest_log, pytest_log, unittest_log
from agent_tools.logtext import clean_lines, shorten
from agent_tools.unittest_log import _RUNNER_ROOT
from tasks.pr_github import PASSED_CHECKS, newest_workflow_runs

MAX_JOBS = 10
CONTEXT_LINES = 3
ERRORS_BYTES = 1024
INFRA, REFUSAL, REAL, ROLLUP, OTHER = "infra", "refusal", "real", "rollup", "other"
NO_LOGS = "no logs"
NO_RUNS = 3
FORMS = "a pull request as N, #N or its URL, or a workflow run as its id or URL"

_NUMBER = re.compile(r"#?(\d+)")
_URL = re.compile(r"https?://github\.com/(?P<repo>[\w.-]+/[\w.-]+)/(?P<kind>pull|actions/runs)/"
                  r"(?P<n>\d+)(?:[/?#].*)?")

_EXIT = re.compile(r"^Process completed with exit code \d+\.?\s*$")
_ERROR = re.compile(r"^##\[error\](?P<msg>.*)$")
_STEP_START = re.compile(r"^##\[group\]Run ")
_ENDGROUP = re.compile(r"^##\[endgroup\]")
_MARKER = re.compile(r"^##\[[a-z]+\]")
_ERROR_WORD = re.compile(r"\b(?:FAIL|FAILED|ERROR|[Ee]rror|fatal)\b")
_INFRA_CONCLUSIONS = {"cancelled", "timed_out", "startup_failure"}
_INFRA_STEP = re.compile(r"(?i)checkout|^set up job$|^set up runner$")
_INFRA_TEXT = re.compile(
    r"(?i)\b5\d\d (?:internal server error|bad gateway|service unavailable|gateway time-?out)"
    r"|\bHTTP (?:error )?5\d\d\b|returned error: 5\d\d|internal server error|bad gateway"
    r"|service unavailable|could not resolve host|connection (?:timed out|reset|refused)"
    r"|ETIMEDOUT|ECONNRESET|lost communication with the server|received a shutdown signal"
    r"|the operation was canceled|RPC failed|unable to access 'https?://")
_REFUSAL_STEP = re.compile(r"^(?:Refuse|Fail on|Reject)\b")
_REFUSAL_TEXT = re.compile(r"(?i)attribution|grows the test suite|test (?:cases|lines) over"
                           r"|past [\d,]+ lines|file length")
_REAL_STEP = re.compile(r"(?i)build|test|compile|tidy|lint")


class CiError(Exception):
    """gh could not run or answered with an error other than a missing log."""


@dataclass
class Target:
    number: int
    repo: str | None = None
    run: bool = False


def target(text: str) -> Target:
    """The pull request or workflow run a ci argument names."""
    plain = _NUMBER.fullmatch(text.strip())
    if plain:
        return Target(int(plain.group(1)))
    url = _URL.fullmatch(text.strip())
    if url:
        return Target(int(url["n"]), url["repo"], url["kind"] != "pull")
    raise CiError(f"{text!r} is not {FORMS}; for a branch, `gh pr list --head <branch>` "
                  "gives its pull request's number")


@dataclass
class Job:
    name: str
    id: int
    conclusion: str
    step: str | None
    kind: str
    line: str
    context: list[str] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)


@dataclass
class Flow:
    name: str
    newest: dict
    red: dict | None
    superseded: bool
    jobs: list[Job] = field(default_factory=list)
    more_jobs: int = 0

    @property
    def red_now(self) -> bool:
        return self.red is not None and not self.superseded


@dataclass
class Report:
    number: int
    state: str
    branch: str
    head: str
    flows: list[Flow]
    context_cut: int = 0
    repo: str = ""
    notes: list[str] = field(default_factory=list)


class Gh:
    """GET requests to one repository through gh and the account it is logged in as."""

    def __init__(self, repo: str, run=None):
        if os.path.isdir(repo):
            self._cwd, self._env, self.name = repo, None, os.path.abspath(repo)
        elif re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            self._cwd, self._env, self.name = None, dict(os.environ, GH_REPO=repo), repo
        else:
            raise CiError(f"--repo is neither a checkout nor OWNER/NAME: {repo}; pass a checkout's "
                          "path or OWNER/NAME")
        self._run, self.read_bytes = run or subprocess.run, 0

    def _call(self, args: list[str]):
        try:
            return self._run(args, capture_output=True, cwd=self._cwd, env=self._env, check=False)
        except OSError as exc:
            raise CiError(f"gh could not run: {exc}") from None

    def get(self, path: str, log: bool = False, missing: bool = False) -> bytes | None:
        """The answer's body; None for a log GitHub no longer has, or with
        `missing` for anything it does not have (HTTP 404)."""
        args = ["gh", "api", "-X", "GET", "repos/{owner}/{repo}/" + path]
        out = self._call(args + ["--allow-escape-sequences"] if log else args)
        if log and out.returncode != 0 and b"unknown flag" in (out.stderr or b""):
            out = self._call(args)
        stderr = (out.stderr or b"").decode("utf-8", "replace").strip()
        if out.returncode != 0:
            if (log or missing) and "HTTP 404" in stderr:
                return None
            raise CiError(f"gh api GET {path} failed: {stderr[:300] or out.returncode}")
        self.read_bytes += len(out.stdout or b"")
        return out.stdout or b""

    def json(self, path: str, missing: bool = False):
        return json.loads((self.get(path, missing=missing) or b"null").decode("utf-8"))


def _run_pull(gh: Gh, run: dict) -> int:
    """The pull request a workflow run belongs to: the one GitHub lists on
    the run, else the newest one whose head is the run's branch."""
    listed = run.get("pull_requests") or []
    if listed:
        return int(listed[0]["number"])
    branch = run.get("head_branch") or ""
    owner = ((run.get("head_repository") or {}).get("owner") or {}).get("login")
    if branch and owner:
        found = gh.json(f"pulls?head={quote(owner, safe='')}:{quote(branch, safe='')}"
                        "&state=all&per_page=1") or []
        if found:
            return int(found[0]["number"])
    raise CiError(f"workflow run {run.get('id')} on {branch or '?'} belongs to no pull request; "
                  f"`gh run view {run.get('id')} --log-failed` reads it")


def locate(ghs: list[Gh], tgt: Target) -> tuple[Gh, dict, list[str], bool]:
    """The first repository holding the pull request the target names, or
    the workflow run's, with that pull request, how it was found and
    whether through a run."""
    for i, gh in enumerate(ghs):
        notes = [f"not in {ghs[0].name}; read from {gh.name}, the default project"] if i else []
        pull = None if tgt.run else gh.json(f"pulls/{tgt.number}", missing=True)
        if pull is not None:
            return gh, pull, notes, False
        run = gh.json(f"actions/runs/{tgt.number}", missing=True)
        if run is not None:
            number = _run_pull(gh, run)
            notes.append(f"run {tgt.number} is pull request {number}'s")
            return gh, gh.json(f"pulls/{number}"), notes, True
    what = "workflow run" if tgt.run else "pull request or workflow run"
    raise CiError(f"no {what} {tgt.number} in {' or '.join(g.name for g in ghs)}; pass --repo "
                  "OWNER/NAME or --project NAME, or run from the project's checkout")


def _failed_step(job: dict) -> str | None:
    return next((s.get("name") for s in job.get("steps") or []
                 if s.get("conclusion") not in PASSED_CHECKS | {None}), None)


def _section(lines: list[str]) -> list[str]:
    """The failing step's own output: from the last step start before the
    first error marker to that marker, less the step's header group."""
    end = next((i for i, x in enumerate(lines) if _ERROR.match(x)), None)
    if end is None:
        return []
    start = next((i for i in range(end - 1, -1, -1) if _STEP_START.match(lines[i])), -1)
    body = lines[start + 1:end]
    header_end = next((i for i, x in enumerate(body) if _ENDGROUP.match(x)), -1)
    return [x for x in body[header_end + 1:] if not _MARKER.match(x)]


def _ctest_found(plain: list[str]) -> tuple[str, list[str]] | None:
    failed = ctest_log.parse(plain).failures()
    if not failed:
        return None
    first = failed[0]
    error = ctest_log.first_error(first.output) if first.output else None
    started = ctest_log.last_started(first.output) if first.output else None
    said = [x.strip() for x in first.output if x.strip()]
    if error:
        detail, context = error[0].strip(), error[1:]
    elif started:
        detail, context = f"last case started: {started}", said[-CONTEXT_LINES:]
    else:
        detail, context = (said[0] if said else ""), said[1:]
    more = f" (+{len(failed) - 1} more failed tests)" if len(failed) > 1 else ""
    return f"{first.status} {first.name}" + (f": {detail}" if detail else "") + more, context


def _test_found(plain: list[str]) -> tuple[str, list[str]] | None:
    found = _ctest_found(plain)
    if found:
        return found
    for module in (unittest_log, pytest_log):
        failures = [f for run in module.parse(plain) for f in run.failures]
        if failures:
            first = failures[0]
            error = module.first_error(first.body)
            more = f" (+{len(failures) - 1} more)" if len(failures) > 1 else ""
            return f"{first.kind} {first.test}" + (f": {error[0]}" if error else "") + more, error[1:]
    return None


def _after(lines: list[str], start: int) -> list[str]:
    out = []
    for x in lines[start + 1:]:
        if _MARKER.match(x) or len(out) == CONTEXT_LINES:
            break
        if x.strip():
            out.append(x)
    return out


def _build_found(lines: list[str], plain: list[str]) -> tuple[str, list[str]] | None:
    build = build_log.parse(plain)
    errors = [e for step in build.steps for e in step.errors] + build.loose
    if not errors:
        return None
    at = next(i for i, x in enumerate(plain) if build_log.match_error(x) == errors[0])
    return _RUNNER_ROOT.sub("", errors[0].text()), _after(lines, at)


def first_found(lines: list[str]) -> tuple[str, str, list[str]]:
    """The job's first telling line, where it came from and a few lines of
    its context: a failing test, a build error, the CI's own error message,
    the failing step's first error-like line, or the bare exit code."""
    plain = [_MARKER.sub("", x) for x in lines]
    test = _test_found(plain)
    if test:
        return test[0], "test", test[1]
    build = _build_found(lines, plain)
    if build:
        return build[0], "build", build[1]
    section = [x for x in _section(lines) if x.strip()]
    tail = section[-CONTEXT_LINES:]
    messages = [m.group("msg").strip() for m in map(_ERROR.match, lines) if m]
    specific = [m for m in messages if m and not _EXIT.match(m)]
    if specific:
        return specific[0], "error", tail
    worded = [i for i, x in enumerate(section) if _ERROR_WORD.search(x)]
    if worded:
        return section[worded[0]].strip(), "step", _after(section, worded[0])
    if section:
        return section[-1].strip(), "step", section[-1 - CONTEXT_LINES:-1]
    return (messages[0] if messages else ""), "exit", []


def classify(job: dict, step: str | None, lines: list[str], line: str, source: str,
             other_failing: list[str]) -> str:
    if job.get("conclusion") in _INFRA_CONCLUSIONS or not lines:
        return INFRA
    if step and _INFRA_STEP.search(step):
        return INFRA
    if (step and _REFUSAL_STEP.match(step)) or (source == "error" and _REFUSAL_TEXT.search(line)):
        return REFUSAL
    if source in ("test", "build"):
        return REAL
    if any(_INFRA_TEXT.search(x) for x in _section(lines)):
        return INFRA
    if any(name and name in line for name in other_failing):
        return ROLLUP
    if step and _REAL_STEP.search(step):
        return REAL
    return OTHER


def digest_job(job: dict, text: str | None, other_failing: list[str]) -> Job:
    step = _failed_step(job)
    lines = clean_lines(text, markers=True) if text else []
    context = []
    if lines:
        line, source, context = first_found(lines)
    else:
        line, source = f"{NO_LOGS} (job {job.get('conclusion')})", "none"
    kind = classify(job, step, lines, line, source, other_failing)
    if not line:
        line = f"job {job.get('conclusion')}" + (f" at step {step}" if step else "")
    tests = [r.name for r in ctest_log.parse([_MARKER.sub("", x) for x in lines]).failures()]
    return Job(job.get("name") or "?", job.get("id") or 0, job.get("conclusion") or "?",
               step, kind, shorten(line, 220),
               [shorten(_RUNNER_ROOT.sub("", x.strip()), 160) for x in context], tests)


def _failing(job: dict) -> bool:
    return job.get("status") == "completed" and job.get("conclusion") not in PASSED_CHECKS


def run_jobs(gh: Gh, run: dict) -> tuple[list[Job], int]:
    data = gh.json(f"actions/runs/{int(run['id'])}/jobs?per_page=100") or {}
    failing = [j for j in data.get("jobs") or [] if _failing(j)]
    names = [j.get("name") or "" for j in failing]
    out = []
    for job in failing[:MAX_JOBS]:
        raw = gh.get(f"actions/jobs/{int(job['id'])}/logs", log=True)
        text = raw.decode("utf-8", "replace") if raw else None
        out.append(digest_job(job, text, [n for n in names if n != job.get("name")]))
    return out, max(0, len(failing) - MAX_JOBS)


def _red(run: dict) -> bool:
    return run.get("status") == "completed" and run.get("conclusion") not in PASSED_CHECKS


def flows(runs: list[dict]) -> list[Flow]:
    """Each workflow's newest run (pr_review's rule) and its latest red run,
    which a newer run supersedes when it is not the newest."""
    newest = newest_workflow_runs(runs)
    reds = newest_workflow_runs([r for r in runs if _red(r)])
    out = [Flow(run.get("name") or str(flow), run, reds.get(flow),
                reds.get(flow) is not None and reds[flow].get("id") != run.get("id"))
           for flow, run in newest.items()]
    return sorted(out, key=lambda f: f.name)


def _headline(job: Job, errors: bool) -> str:
    step = f", step {job.step}" if errors and job.step else ""
    return f"  [{job.kind}] {job.name}{step}: {job.line}"


def fit_context(rep: Report, budget: int) -> None:
    """Keep the jobs' context lines, in order, while the job lines and the
    context together stay within the budget; count the jobs that lost any."""
    jobs = [j for f in rep.flows for j in f.jobs]
    left = budget - sum(len(_headline(j, True)) + 1 for j in jobs)
    for job in jobs:
        kept = []
        for line in job.context:
            left -= len(line) + 7
            if left < 0:
                break
            kept.append(line)
        rep.context_cut += len(kept) < len(job.context)
        job.context = kept


def report(gh: Gh, number: int, superseded: bool = False, pull: dict | None = None,
           notes: list[str] | None = None) -> Report:
    pull = (gh.json(f"pulls/{int(number)}") if pull is None else pull) or {}
    head = pull.get("head") or {}
    if not head.get("ref"):
        raise CiError(f"pull request {number} has no head branch")
    runs = (gh.json(f"actions/runs?branch={quote(head['ref'], safe='')}&per_page=100")
            or {}).get("workflow_runs") or []
    found = flows(runs)
    for flow in found:
        settled = flow.newest.get("status") == "completed"
        if flow.red is not None and (flow.red_now or superseded or not settled):
            flow.jobs, flow.more_jobs = run_jobs(gh, flow.red)
    return Report(int(number), pull.get("state") or "?", head["ref"], head.get("sha") or "", found,
                  repo=gh.name, notes=list(notes or []))


def status(rep: Report) -> int:
    """1 when a workflow's newest run is red, NO_RUNS before any run, else 0."""
    if not rep.flows:
        return NO_RUNS
    return 1 if any(f.red_now for f in rep.flows) else 0


def _state(run: dict) -> str:
    return (run.get("conclusion") if run.get("status") == "completed" else run.get("status")) or "?"


def _at(run: dict, head: str) -> str:
    sha = run.get("head_sha") or ""
    return "the head" if sha == head else (sha[:8] or "?")


def describe(rep: Report, errors: bool = False) -> list[str]:
    red = sum(f.red_now for f in rep.flows)
    running = sum(f.newest.get("status") != "completed" for f in rep.flows)
    closed = "" if rep.state == "open" else f" ({rep.state})"
    out = [f"ci #{rep.number}{closed} {rep.branch} at {rep.head[:12]}: {len(rep.flows)} workflows, "
           f"{red} red now, {running} running"]
    out.extend(f"({note})" for note in rep.notes)
    if not rep.flows:
        out.append(f"no workflow runs yet on {rep.branch}: CI has not started; ask again once "
                   f"`gh run list --branch {rep.branch}` lists a run")
    for flow in rep.flows:
        new = flow.newest
        line = f"{flow.name}: {_state(new)}, run {new.get('id')} at {_at(new, rep.head)}"
        if flow.superseded:
            line += (f"; red run {flow.red.get('id')} ({_state(flow.red)}, at "
                     f"{_at(flow.red, rep.head)}) is superseded by it")
        out.append(line)
        for job in flow.jobs:
            out.append(_headline(job, errors))
            out.extend(f"    | {x}" for x in job.context if errors)
        if flow.more_jobs:
            out.append(f"  ... {flow.more_jobs} more failed jobs not read")
        if flow.superseded and not flow.jobs:
            out.append("  (its jobs not read: pass --superseded to read them)")
    if errors and rep.context_cut:
        out.append(f"(context cut short for {rep.context_cut} jobs, to about {ERRORS_BYTES} bytes)")
    return out


def as_json(rep: Report, errors: bool = False) -> dict:
    out = {"pull": rep.number, "repo": rep.repo, "notes": rep.notes, "state": rep.state,
           "branch": rep.branch, "head": rep.head,
           "workflows": [{"name": f.name, "newest": _brief(f.newest), "red": _brief(f.red),
                          "superseded": f.superseded, "red_now": f.red_now,
                          "jobs": [_job_json(j, errors) for j in f.jobs],
                          "more_jobs": f.more_jobs}
                         for f in rep.flows]}
    return out | {"context_cut": rep.context_cut} if errors else out


def _job_json(job: Job, errors: bool) -> dict:
    return {k: v for k, v in vars(job).items() if errors or k != "context"}


def _brief(run: dict | None) -> dict | None:
    if run is None:
        return None
    return {k: run.get(k) for k in ("id", "head_sha", "status", "conclusion", "created_at", "event")}
