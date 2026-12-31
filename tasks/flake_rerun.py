"""A failed ctest case that flake-history shows flaky on main: its run is rerun once and a root-cause task goes to the project's inbox (ADR-0082); GitHub only through pr_github's client."""

import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from agent_tools import ci, flake_history
from tasks import github_host, pr_notify
from tasks.board import Board, TaskError
from tasks.projects import ProjectError, _glob, load_project, projects_path

MAX_CASES = 5
MAIN = "main"
WINDOW = 20


@dataclass
class Finding:
    cases: List[str]
    runs: List[dict]
    histories: List[flake_history.History]


def _is_flaky(hist: Optional[flake_history.History]) -> bool:
    return hist is not None and flake_history.shape(hist.points).startswith("intermittent")


class Flake:
    """The policy for one project: its safety globs, the repo to read, and where the task goes.
    `jobs_of` reads a run's failed jobs and `history_of` a case's history on main; both default
    to agent_tools' readers."""

    def __init__(self, gh, globs: List[str], inbox: Optional[Path], send: Callable[[Path, List[str]], str],
                 jobs_of: Optional[Callable[[dict], List[ci.Job]]] = None,
                 history_of: Optional[Callable[[str], Optional[flake_history.History]]] = None,
                 today: Optional[Callable[[], datetime.date]] = None):
        self.gh, self.inbox, self.send = gh, inbox, send
        self.patterns = [_glob(g) for g in globs]
        reader = ci.Gh(gh.repo, host=getattr(gh, "host", github_host.DEFAULT_HOST))
        self.jobs_of = jobs_of or (lambda run: ci.run_jobs(reader, run)[0])
        self.history_of = history_of or (lambda case: self._history(reader, case))
        self.today = today or datetime.date.today

    @staticmethod
    def _history(reader: "ci.Gh", case: str) -> Optional[flake_history.History]:
        try:
            return flake_history.find(reader, case, MAIN, WINDOW, kind=flake_history.CASE)
        except (flake_history.FlakeError, ci.CiError):
            return None

    def _files(self, run: dict) -> Optional[List[str]]:
        pulls = run.get("pull_requests") or []
        if pulls:
            return self.gh.pull_files(int(pulls[0]["number"]))
        return self.gh.commit_files(run["head_sha"]) if run.get("head_sha") else None

    def _safe(self, runs: List[dict]) -> bool:
        for run in runs:
            files = self._files(run)
            if not files or any(p.fullmatch(f) for f in files for p in self.patterns):
                return False
        return True

    def check(self, runs: List[dict]) -> Optional[Finding]:
        """The finding when every failed job of the runs is a real one that names failed ctest
        cases, every case is intermittent in main's history, and no run touches a safety glob;
        else None, the runs left as they are."""
        if not self.patterns or not runs or any(r.get("conclusion") == "cancelled" for r in runs):
            return None
        try:
            if not self._safe(runs):
                return None
            jobs = [j for r in runs for j in self.jobs_of(r)]
        except (TaskError, ci.CiError):
            return None
        cases = sorted({t for j in jobs for t in j.tests})
        if not jobs or not cases or len(cases) > MAX_CASES or any(j.kind != ci.REAL or not j.tests for j in jobs):
            return None
        histories = [self.history_of(c) for c in cases]
        if not all(_is_flaky(h) for h in histories):
            return None
        return Finding(cases, runs, [h for h in histories if h])

    def text(self, found: Finding) -> str:
        run = found.runs[0]
        parts = []
        for hist in found.histories:
            red = flake_history.first_red(hist.points)
            parts.append(f"{hist.target}: first red {red.sha[:12] if red else '?'}"
                         f"{f' run {red.run}' if red else ''}, {flake_history.shape(hist.points)}")
        lines = [flake_history.draft(h, self.today()) for h in found.histories]
        ids = ",".join(str(r["id"]) for r in found.runs)
        return (f"flake task: find the root cause of {', '.join(found.cases)}, red in run {ids} on "
                f"{run.get('head_branch') or '?'}@{str(run.get('head_sha') or '')[:12]} and rerun once "
                f"(flake-history on {MAIN}: {'; '.join(parts)}). Add to scripts/known-flakes.txt, "
                f"expiring in {flake_history.EXPIRY_DAYS} days: {' | '.join(x for x in lines if x)}")

    def told(self, found: Finding) -> None:
        if self.inbox is not None:
            self.send(self.inbox, [self.text(found)])


def for_project(board: Board, project: str, github: Callable[[], object], send) -> Optional[Flake]:
    """The project's policy, None unless it names coordination.safety_globs and a notify inbox."""
    try:
        rule = load_project(project, Path(board.projects_file or projects_path())).coordination
        inbox = pr_notify.inbox_file(board, project)
        if rule is None or not rule.safety_globs or inbox is None:
            return None
        return Flake(github(), list(rule.safety_globs), inbox, send)
    except (ProjectError, TaskError, OSError, ValueError):
        return None
