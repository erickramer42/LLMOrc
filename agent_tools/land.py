"""The coordinator's landing in one command: merge dev into a lane's branch, check, push to dev, pull the main checkout, mark the roadmap item, clean up, restart services (ADR-0164)."""

import json
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import affected, health, importers, owner, posix_ps, review, roadmap, schedule_os
from tasks import github_host, profile_pin, stop_writes
from tasks.board import records_dir
from tasks.projects import projects_path

TIMEOUT_S = 1800
HEALTH_WAIT_S = 45.0
HEALTH_POLL_S = 3.0
RESTART_ON = ("tasks/", "llmorch/")
ALWAYS = ("tests.test_00_clean_env", "tests.test_coord_state", "tests.test_main_pull")
CI_LINE = "tests.test_ci_line"
TEST_DIRS = ("tests", "tests_mcp")
WINDOWS = os.name == "nt"
Run = Callable[[List[str], str, Optional[dict]], Tuple[int, str]]


class LandError(Exception):
    """A config or request that cannot be used; the message names the fix."""


class Stop(Exception):
    """A step that stops the land; dev is untouched unless the message says it moved."""


@dataclass(frozen=True)
class Config:
    worktree: str
    services: Tuple[Tuple[str, str, str], ...]
    restart_on: Tuple[str, ...]


def config(proj) -> Config:
    """The project's land block in projects.json: worktree, the commit worktree's folder, services, each {name, match, task} (a command-line fragment to stop and the scheduled task that starts it again), and restart_on, the path prefixes whose change restarts them."""
    try:
        entry = json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8"))["projects"][proj.name]
    except (OSError, ValueError, KeyError):
        raise LandError(f"cannot read {proj.name}'s entry in projects.json") from None
    block = entry.get("land")
    fix = (f'{proj.name} needs a land block in projects.json: {{"worktree": "<the detached commit worktree>", '
           '"services": [{"name": "...", "match": "<command-line fragment>", "task": "<schtasks name>"}], '
           '"restart_on": ["tasks/", "llmorch/"]}')
    if not isinstance(block, dict) or set(block) - {"worktree", "services", "restart_on"}:
        raise LandError(fix)
    services, prefixes = block.get("services", []), block.get("restart_on", list(RESTART_ON))
    if (not isinstance(block.get("worktree"), str) or not block["worktree"].strip() or not isinstance(services, list)
            or not isinstance(prefixes, list) or not all(isinstance(p, str) and p for p in prefixes)
            or not all(isinstance(s, dict) and all(isinstance(s.get(k), str) and s[k].strip()
                                                  for k in ("name", "match", "task")) for s in services)):
        raise LandError(fix)
    return Config(block["worktree"], tuple((s["name"], s["match"], s["task"]) for s in services), tuple(prefixes))


def _run(argv: List[str], cwd: str, env: Optional[dict] = None) -> Tuple[int, str]:
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, f"{argv[0]} could not run: {exc}"
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def _last(out: str) -> str:
    lines = [ln for ln in out.strip().splitlines() if ln.strip()]
    return lines[-1].strip() if lines else "no output"


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def main_hold(root: str) -> str:
    """Why the hold `scripts/main_pull.py --to` left (main_pull.hold_path) keeps the checkout at root from a pull, or "".
    A hold naming another checkout leaves this one alone; one that cannot be read, or names none, holds (fail closed)."""
    path = records_dir() / "main_pull" / "hold.json"
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ""
    except (OSError, ValueError) as exc:
        return f"the hold {path} cannot be read ({type(exc).__name__})"
    if not isinstance(row, dict):
        return f"{path} is not a hold"
    if isinstance(row.get("root"), str) and row["root"] and not _same(row["root"], root):
        return ""
    return (f"the checkout went back to {str(row.get('to', ''))[:12]} from {str(row.get('from', ''))[:12]} "
            f"at {row.get('at')} and later pulls are held ({path})")


def _names(key: str, names) -> bool:
    def flat(text: str) -> str:
        return "-" + re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") + "-"
    return any(flat(key) in flat(n) for n in names)


class Lander:
    def __init__(self, proj, cfg: Config, branch: str, item: str, apply: bool, run: Run = _run,
                 find_affected: Callable = affected.find, say: Callable[[str], None] = print,
                 webhook_line: Optional[Callable[[], str]] = None, sleep: Callable[[float], None] = time.sleep,
                 health_wait: float = HEALTH_WAIT_S, ps: Callable = posix_ps.pids_matching,
                 kill: Callable[[int], None] = lambda pid: os.kill(pid, signal.SIGTERM),
                 scheduler: Callable = schedule_os.default_scheduler):
        self.sleep, self.health_wait = sleep, health_wait
        self.ps, self.kill, self.scheduler = ps, kill, scheduler
        self.proj, self.cfg, self.branch, self.item = proj, cfg, branch, item
        self.apply, self.run, self.find, self.say = apply, run, find_affected, say
        self.webhook_line = webhook_line or self.health_line
        self.root, self.tree = str(proj.root), cfg.worktree
        self.n, self.sha, self.head, self.changed, self.landed = 0, "", "", [], False

    def step(self, text: str) -> None:
        self.n += 1
        self.say(f"{self.n}. {text}")

    def git(self, *args: str, cwd: Optional[str] = None, env: Optional[dict] = None) -> Tuple[int, str]:
        return self.run(["git", *args], cwd or self.tree, env)

    def need(self, what: str, result: Tuple[int, str]) -> str:
        if result[0] != 0:
            raise Stop(f"{what} failed: {_last(result[1])}")
        return result[1].strip()

    def merge(self) -> None:
        if not self.apply:
            return self.step(f"would fetch, check out origin/{self.branch} in {self.tree}, merge origin/dev (stop on conflict)")
        if self.need("git status", self.git("status", "--porcelain")):
            raise Stop(f"{self.tree} has uncommitted changes: clean the commit worktree")
        self.need("git fetch", self.git("fetch", "origin"))
        self.need(f"checkout of origin/{self.branch}", self.git("checkout", "--detach", f"origin/{self.branch}"))
        code, out = self.git("merge", "--no-edit", "origin/dev")
        if code != 0:
            files = self.git("diff", "--name-only", "--diff-filter=U")[1].split()
            self.git("merge", "--abort")
            raise Stop(f"merging origin/dev conflicts in {', '.join(files) or _last(out)}: merge it by hand")
        self.changed = self.need("git diff", self.git("diff", "--name-only", "origin/dev", "HEAD")).splitlines()
        if not self.changed:
            return self.resume()
        self.sha = self.need("git rev-parse", self.git("rev-parse", "HEAD"))
        self.step(f"merged origin/dev into origin/{self.branch}: {len(self.changed)} files, head {self.sha[:12]}")

    def pull_merged(self) -> bool:
        code, out = self.run(["gh", "pr", "list", "--repo", self.proj.github, "--head", self.branch, "--state", "merged",
                              "--json", "number"], self.root, github_host.gh_env(self.proj.github_host))
        try:
            return code == 0 and bool(json.loads(out))
        except ValueError:
            return False

    def resume(self) -> None:
        if self.git("merge-base", "--is-ancestor", f"origin/{self.branch}", "origin/dev")[0] != 0 or not self.pull_merged():
            raise Stop(f"{self.branch} adds nothing to origin/dev")
        self.landed = True
        self.sha = self.need("git rev-parse", self.git("rev-parse", f"origin/{self.branch}"))
        self.head = self.need("git rev-parse", self.git("rev-parse", "origin/dev"))
        self.changed = self.need("git diff", self.git("diff", "--name-only", "origin/main", f"origin/{self.branch}")).splitlines()
        self.step(f"origin/{self.branch} is already on dev at {self.sha[:12]}: resuming after the push")

    def test_run(self, label: str, names: List[str]) -> None:
        mcp = [n for n in names if n.startswith("tests_mcp.")]
        rest = [n for n in names if n not in mcp]
        calls = [[sys.executable, "-m", "unittest", *rest]] if rest else []
        calls += [[sys.executable, "-m", "unittest", "discover", "-s", "tests_mcp", "-p", n.split(".", 1)[1] + ".py"] for n in mcp]
        for argv in calls:
            code, out = self.run(argv, self.tree, None)
            if code != 0:
                raise Stop(f"{label} failed: {_last(out)}")

    def affected_tests(self) -> List[str]:
        imported, skipped = importers.importing_capped(self.tree, self.changed, TEST_DIRS)
        if skipped:
            self.say(f"{skipped} importers skipped; CI runs the full suite")
        found = self.find(self.tree, "origin/dev..HEAD").pytest + imported
        names = [p[:-3].replace("/", ".") for p in found if p.endswith(".py") and p.split("/")[0] in TEST_DIRS]
        return [n for n in dict.fromkeys(names) if (Path(self.tree) / (n.replace(".", "/") + ".py")).is_file()]

    def checks(self) -> None:
        if not self.apply:
            return self.step("would run the affected tests, test_00_clean_env, test_coord_state and test_main_pull, test_ci_line and "
                             "test_dispatch* when tasks/ changed, docs_size check and comment_check over the range")
        named = self.affected_tests()
        if named:
            self.test_run("affected tests", named)
        always = list(ALWAYS)
        if any(p.startswith("tasks/") for p in self.changed):
            always += [CI_LINE] + sorted(f"tests.{p.stem}" for p in (Path(self.tree) / "tests").glob("test_dispatch*.py"))
        self.test_run("the always tests", always)
        for label, argv in (("docs_size", ["scripts/docs_size.py", "check"]),
                            ("comment_check", ["scripts/comment_check.py", "check", "origin/dev", "HEAD"])):
            code, out = self.run([sys.executable, *argv], self.tree, None)
            if code != 0:
                raise Stop(f"{label} failed: {_last(out)}")
        self.step(f"checks passed: {len(named)} affected modules, {len(always)} always, docs_size, comment_check")

    def push(self) -> None:
        if not self.apply:
            return self.step(f"would push HEAD to origin dev, then fast-forward {self.root} (LLMORC_MAIN_PULL=1)")
        try:
            stop_writes.check("land push", self.proj.name, repo=self.proj.github)
        except stop_writes.WritesStopped as exc:
            raise Stop(str(exc)) from None
        code, out = self.git("push", "origin", "HEAD:refs/heads/dev")
        if code != 0:
            raise Stop(f"push to dev failed, dev untouched: {_last(out)}; run land again")
        self.pull()

    def pull(self) -> None:
        if not self.apply:
            return self.step(f"would fast-forward {self.root} to dev")
        held = main_hold(self.root)
        if held:
            raise Stop(f"dev holds {self.sha[:12]} but {self.root} is not pulled: {held}; once origin/dev is fixed a person "
                       "runs python scripts/main_pull.py --clear-hold, then run land again to pull, mark, clean up and restart")
        env = dict(os.environ, LLMORC_MAIN_PULL="1")
        code, out = self.git("pull", "--ff-only", "origin", "dev", cwd=self.root, env=env)
        if code != 0:
            raise Stop(f"dev holds {self.sha[:12]} but the pull in {self.root} failed: {_last(out)}; fix it, then run land again to mark, clean up and restart")
        self.step(f"fast-forwarded {self.root} to {self.sha[:12]}" if self.landed
                  else f"pushed {self.sha[:12]} to dev and fast-forwarded {self.root}")

    def lane_item(self, cfg: roadmap.Config) -> str:
        if self.item:
            return self.item
        trees = owner.parse_trees(self.git("worktree", "list", "--porcelain", cwd=self.root)[1])
        lanes = {self.branch} | {Path(t.path).name for t in trees if t.branch == self.branch}
        rule = getattr(self.proj, "coordination", None)
        if rule:
            lanes |= {m.group(1) for n in lanes if (m := re.match(rf"({re.escape(rule.lane_prefix)}-?\d+)-", n))}
        items = [i for i in roadmap.read(cfg.file) if i.get("lane") in lanes]
        landed = max((i.get("done_utc") or "" for i in items if i.get("state") == "done"), default="")
        held = [i["id"] for i in items if i.get("state") == "doing" and (i.get("taken_utc") or "") >= landed]
        if not held and landed and any(i.get("state") == "doing" for i in items):
            raise roadmap.RoadmapError("no roadmap item marked: pass --item")
        named = [key for key in held if _names(key, lanes)]
        if len(named) != 1:
            raise roadmap.RoadmapError(f"{len(named)} doing items of {', '.join(sorted(lanes))} match the branch {self.branch}: pass --item")
        return named[0]

    def mark(self) -> None:
        if not self.apply:
            return self.step(f"would mark the roadmap item {self.item or 'the lane holds'} done at the head")
        try:
            cfg = roadmap.config(self.proj)
            key = self.lane_item(cfg)
            roadmap.done(cfg, key, self.sha)
        except roadmap.RoadmapError as exc:
            return self.step(f"roadmap not marked: {exc}")
        self.step(f"roadmap item {key} done at {self.sha[:12]}")

    def cleanup(self) -> None:
        if not self.apply:
            return self.step(f"would delete the worktree of {self.branch}, the local branch and origin/{self.branch}")
        try:
            stop_writes.check("land delete", self.proj.name, repo=self.proj.github)
        except stop_writes.WritesStopped as exc:
            return self.step(f"nothing deleted: {exc}")
        out = []
        trees = owner.parse_trees(self.git("worktree", "list", "--porcelain", cwd=self.root)[1])
        for tree in (t for t in trees if t.branch == self.branch):
            code, text = self.git("worktree", "remove", tree.path, cwd=self.root)
            out.append(f"worktree {Path(tree.path).name} removed" if code == 0
                       else f"worktree {tree.path} stays ({_last(text)}): remove it by hand")
        code, text = self.git("branch", "-D", self.branch, cwd=self.root)
        out.append("local branch deleted" if code == 0 else f"local branch stays ({_last(text)})")
        code, text = self.git("push", "origin", "--delete", self.branch, cwd=self.root)
        out.append("remote branch deleted" if code == 0 else f"remote branch stays ({_last(text)})")
        self.step("; ".join(out))

    def pids(self, match: str) -> Optional[List[int]]:
        """The PIDs whose command line holds match; None when the process list could not be read."""
        if not WINDOWS:
            return self.ps(match)
        quoted = match.replace("'", "''")
        script = ("(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*" + quoted
                  + f"*' -and $_.ProcessId -ne $PID -and $_.ProcessId -ne {os.getpid()} }}).ProcessId")
        code, out = self.run(["powershell", "-NoProfile", "-Command", script], self.root, None)
        return [int(w) for w in out.split() if w.isdigit()] if code == 0 else None

    def end(self, pid: int) -> bool:
        if WINDOWS:
            return self.run(["taskkill", "/PID", str(pid), "/F"], self.root, None)[0] == 0
        try:
            self.kill(pid)
        except OSError:
            return False
        return True

    def start(self, task: str) -> Tuple[bool, str]:
        """Starts the service's scheduled task: schtasks /Run on Windows, else the OS scheduler's run now."""
        if WINDOWS:
            code, text = self.run(["schtasks", "/Run", "/TN", task], self.root, None)
            return code == 0, _last(text)
        try:
            self.scheduler().rerun(task)
        except schedule_os.ScheduleError as exc:
            return False, str(exc)
        return True, ""

    def restart(self) -> None:
        names = ", ".join(s[0] for s in self.cfg.services)
        how = "by PID and schtasks /Run" if os.name == "nt" else "by PID and the scheduler's run now"
        if not self.apply:
            return self.step(f"would restart {names or 'no service'} {how} when {' or '.join(self.cfg.restart_on)} changed")
        hit = [p for p in self.changed if p.startswith(self.cfg.restart_on)]
        if not hit or not self.cfg.services:
            return self.step("no service restart" + ("" if hit else ": no restart path changed"))
        head = self.git("rev-parse", "HEAD", cwd=self.root)
        want = self.head or self.sha
        if head[0] != 0 or head[1].strip() != want:
            return self.step(f"no service restart: {self.root} is at {head[1].strip()[:12] or 'unknown'}, not the pushed {want[:12]}")
        stopped = []
        for service in self.cfg.services:
            pids = self.pids(service[1])
            if pids is None:
                stopped.append("process list unreadable")
                continue
            killed = [p for p in pids if self.end(p)]
            stopped.append(len(killed) if len(killed) == len(pids)
                           else f"{'taskkill' if WINDOWS else 'the stop'} refused for {len(pids) - len(killed)} of {len(pids)} processes")
        out = []
        for (name, _match, task), count in zip(self.cfg.services, stopped):
            if isinstance(count, str):
                out.append(f"{name}: not restarted, {count}: restart it by hand")
                continue
            started, why = self.start(task)
            out.append(f"{name}: stopped {count}, " + ("started" if started else f"task {task} did not start ({why})"))
        self.step("; ".join(out))
        self.step(self.webhook_line())

    def health_row(self):
        rows = health.build(self.proj.name, records_dir()).rows
        return next((r for r in rows if r.service == health.WEBHOOK), None)

    def health_line(self) -> str:
        """The webhook row once the restarted supervisor has registered, or its last reading after HEALTH_WAIT_S."""
        deadline = time.monotonic() + self.health_wait
        while True:
            try:
                row = self.health_row()
            except Exception as exc:
                return f"webhook health unread: {exc}"
            if row is None:
                return "webhook health: no webhook row"
            if row.state == health.STATE_OK or time.monotonic() >= deadline:
                return f"webhook health: {row.state} {row.result}" + (f" ({row.detail})" if row.detail else "")
            self.sleep(HEALTH_POLL_S)

    def land(self) -> str:
        try:
            self.merge()
            for part in ((self.pull,) if self.landed else (self.checks, self.push)) + (self.mark, self.cleanup, self.restart):
                part()
        except Stop as exc:
            self.step(f"stopped: {exc}")
            return f"not landed: {exc}"
        if not self.apply:
            return f"dry run of {self.branch}: nothing changed; add --apply to land it"
        return f"landed {self.branch} at {self.sha[:12]} on dev"


def main(args, run: Run = _run, find_affected: Callable = affected.find) -> int:
    try:
        proj = review.project(args.project)
        cfg = config(proj)
    except (review.ReviewError, LandError) as exc:
        print(f"cannot land: {exc}", file=sys.stderr)
        return 2
    last = Lander(proj, cfg, args.branch, args.item or "", args.apply, run, find_affected).land()
    print(last)
    return 0 if last.startswith(("landed", "dry run")) else 1
