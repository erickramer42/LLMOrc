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
INFRA, REFUSAL, REAL, ROLLUP, OTHER = "infra", "refusal", "real", "rollup", "other"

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
class Job:
    name: str
    id: int
    conclusion: str
    step: str | None
    kind: str
    line: str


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


class Gh:
    """GET requests to one repository through gh and the account it is logged in as."""

    def __init__(self, repo: str, run=None):
        if os.path.isdir(repo):
            self._cwd, self._env = repo, None
        elif re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            self._cwd, self._env = None, dict(os.environ, GH_REPO=repo)
        else:
            raise CiError(f"--repo is neither a checkout nor OWNER/NAME: {repo}")
        self._run, self.read_bytes = run or subprocess.run, 0

    def _call(self, args: list[str]):
        try:
            return self._run(args, capture_output=True, cwd=self._cwd, env=self._env, check=False)
        except OSError as exc:
            raise CiError(f"gh could not run: {exc}") from None

    def get(self, path: str, log: bool = False) -> bytes | None:
        """The answer's body; None for a log GitHub no longer has (HTTP 404)."""
        args = ["gh", "api", "-X", "GET", "repos/{owner}/{repo}/" + path]
        out = self._call(args + ["--allow-escape-sequences"] if log else args)
        if log and out.returncode != 0 and b"unknown flag" in (out.stderr or b""):
            out = self._call(args)
        stderr = (out.stderr or b"").decode("utf-8", "replace").strip()
        if out.returncode != 0:
            if log and "HTTP 404" in stderr:
                return None
            raise CiError(f"gh api GET {path} failed: {stderr[:300] or out.returncode}")
        self.read_bytes += len(out.stdout or b"")
        return out.stdout or b""

    def json(self, path: str):
        return json.loads((self.get(path) or b"null").decode("utf-8"))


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


def _test_line(plain: list[str]) -> str | None:
    failed = ctest_log.parse(plain).failures()
    if failed:
        first = failed[0]
        error = ctest_log.first_error(first.output) if first.output else None
        started = ctest_log.last_started(first.output) if first.output else None
        said = [x.strip() for x in first.output if x.strip()]
        detail = (error[0].strip() if error else
                  f"last case started: {started}" if started else said[0] if said else "")
        more = f" (+{len(failed) - 1} more failed tests)" if len(failed) > 1 else ""
        return f"{first.status} {first.name}" + (f": {detail}" if detail else "") + more
    for module in (unittest_log, pytest_log):
        failures = [f for run in module.parse(plain) for f in run.failures]
        if failures:
            first = failures[0]
            error = module.first_error(first.body)
            more = f" (+{len(failures) - 1} more)" if len(failures) > 1 else ""
            return f"{first.kind} {first.test}" + (f": {error[0]}" if error else "") + more
    return None


def first_line(lines: list[str]) -> tuple[str, str]:
    """The job's first telling line and where it came from: a failing test,
    a build error, the CI's own error message, the failing step's first
    error-like line, or the bare exit code."""
    plain = [_MARKER.sub("", x) for x in lines]
    test = _test_line(plain)
    if test:
        return test, "test"
    build = build_log.parse(plain)
    errors = [e for step in build.steps for e in step.errors] + build.loose
    if errors:
        return _RUNNER_ROOT.sub("", errors[0].text()), "build"
    messages = [m.group("msg").strip() for m in map(_ERROR.match, lines) if m]
    specific = [m for m in messages if m and not _EXIT.match(m)]
    if specific:
        return specific[0], "error"
    section = [x.strip() for x in _section(lines) if x.strip()]
    worded = [x for x in section if _ERROR_WORD.search(x)]
    if worded or section:
        return (worded or section[-1:])[0], "step"
    return (messages[0] if messages else ""), "exit"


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
    if lines:
        line, source = first_line(lines)
    else:
        line, source = f"no logs (job {job.get('conclusion')})", "none"
    kind = classify(job, step, lines, line, source, other_failing)
    if not line:
        line = f"job {job.get('conclusion')}" + (f" at step {step}" if step else "")
    return Job(job.get("name") or "?", job.get("id") or 0, job.get("conclusion") or "?",
               step, kind, shorten(line, 220))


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


def report(gh: Gh, number: int, superseded: bool = False) -> Report:
    pull = gh.json(f"pulls/{int(number)}") or {}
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
    return Report(int(number), pull.get("state") or "?", head["ref"], head.get("sha") or "", found)


def _state(run: dict) -> str:
    return (run.get("conclusion") if run.get("status") == "completed" else run.get("status")) or "?"


def _at(run: dict, head: str) -> str:
    sha = run.get("head_sha") or ""
    return "the head" if sha == head else (sha[:8] or "?")


def describe(rep: Report) -> list[str]:
    red = sum(f.red_now for f in rep.flows)
    running = sum(f.newest.get("status") != "completed" for f in rep.flows)
    closed = "" if rep.state == "open" else f" ({rep.state})"
    out = [f"ci #{rep.number}{closed} {rep.branch} at {rep.head[:12]}: {len(rep.flows)} workflows, "
           f"{red} red now, {running} running"]
    for flow in rep.flows:
        new = flow.newest
        line = f"{flow.name}: {_state(new)}, run {new.get('id')} at {_at(new, rep.head)}"
        if flow.superseded:
            line += (f"; red run {flow.red.get('id')} ({_state(flow.red)}, at "
                     f"{_at(flow.red, rep.head)}) is superseded by it")
        out.append(line)
        for job in flow.jobs:
            out.append(f"  [{job.kind}] {job.name}: {job.line}")
        if flow.more_jobs:
            out.append(f"  ... {flow.more_jobs} more failed jobs not read")
        if flow.superseded and not flow.jobs:
            out.append("  (its jobs not read: pass --superseded to read them)")
    return out


def as_json(rep: Report) -> dict:
    return {"pull": rep.number, "state": rep.state, "branch": rep.branch, "head": rep.head,
            "workflows": [{"name": f.name, "newest": _brief(f.newest), "red": _brief(f.red),
                           "superseded": f.superseded, "red_now": f.red_now,
                           "jobs": [vars(j) for j in f.jobs], "more_jobs": f.more_jobs}
                          for f in rep.flows]}


def _brief(run: dict | None) -> dict | None:
    if run is None:
        return None
    return {k: run.get(k) for k in ("id", "head_sha", "status", "conclusion", "created_at", "event")}
