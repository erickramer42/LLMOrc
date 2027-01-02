"""M-97: amd/gaia's gaia-fixes tasks by a plain agent, pstack and LLMOrc's pipeline, graded by each fix's tests, 100 USD cap."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Callable, List, Optional, Tuple

from tasks import client_adapter, dispatch_hand_read, dispatch_job, dispatch_preread, dispatch_state, routes
from tasks import replay_pilot as rp

PIN, TASKS_FILE = "b5f57fdba35d6b0b3c3d3f3fa1bf89f60868a78e", "eval/tasks/tasks.json"
SUITE, EASY, RESERVE_SUITE = "gaia-fixes", "gaia-fixes-easy", "gaia-features"
CHOSEN = ("gf-6985", "gf-6844", "gf-7575", "gf-6607", "gf-8165", "gf-7025", "gf-8103", "gf-8291", "gf-8069", "gf-8210")
SEED, MODEL, EFFORT = "M-97", "opus", "high"
PLAIN, PSTACK, LLMORC = "plain", "pstack", "llmorc"
ARMS = (PLAIN, PSTACK, LLMORC)
TOTAL_CAP, ATTEMPT_CAP, WALL_S, GRADE_S = 100.0, 6.0, 3600.0, 900
PSTACK_PIN = "b5c32a3cc6cf2cefbaf1e5c35b933d614635ad5f"
HARNESS = frozenset({"conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml", "pytest.py", "sitecustomize.py",
                     "usercustomize.py"})
TOOLS, NO_TOOLS = rp.TOOLS, rp.NO_TOOLS
PSTACK_TOOLS = (*TOOLS, "Skill", "Agent", "Task")
PSTACK_NO_TOOLS = tuple(t for t in NO_TOOLS if t not in ("Agent", "Task"))
READ_TOOLS, READ_NO_TOOLS = dispatch_preread.READ_TOOLS, dispatch_preread.NO_TOOLS
RUNNING, DONE, OPEN, VOID = "running", "done", "open", "void"
LANDED, HELD, SAID_DONE, NOT_DONE = "landed", "held", "done", "not done"
LEAD = """This repository is your working folder. Its tests run with `python -m pytest <file>`. Work only in this folder and
with no network: there is no remote, nothing to push and no pull request to open. No one answers a question: decide.

"""
END = "\n\nRun the tests you need; end with DONE or NOT DONE."
LLMORC_RULES = ("\n\n" + dispatch_job.FOREGROUND + "\nWhen the change is done, commit it on this branch and stop; push nothing.")
FIX_LEAD = ("This is the one fix round of the change in this folder: its commits hold the last round's work. Read them, check "
            "each point below against the code, fix the ones that hold, commit, and end with DONE or NOT DONE.\n\n")
PACKET = "None: this replay has no CI, no reviews and no person's notes."
Say = Callable[[str], None]
Reader = Callable[[List[str], str, Path, float], dict]


def load(repo: Path, pin: str = PIN) -> dict:
    """The ten tasks and the reserves (gaia-features in file order) from amd/gaia's tasks file at `pin`, each as M-94's kit
    takes it: the pull request number, the base, the merge, the pytest files the fix shipped and the task's text."""
    raw = json.loads(rp._git(repo, "show", f"{pin}:{TASKS_FILE}"))
    suites, by_id = raw["suites"], {t["id"]: t for t in raw["tasks"]}
    hard = tuple(t for t in suites[SUITE] if t not in suites[EASY])
    if hard != CHOSEN:
        raise rp.ReplayError(f"{SUITE} less {EASY} at {pin[:8]} is {', '.join(hard)}, not the registered ten")

    def task(name: str) -> dict:
        t, fix = by_id[name], by_id[name]["gaiafix"]
        unfit = "" if all(p.endswith(".py") for p in fix["tests"]) else "its tests are not pytest files only"
        return {"id": name, "pr": int(name.rsplit("-", 1)[1]), "base": fix["base"], "merge": fix["merge"],
                "tests": list(fix["tests"]), "text": t["prompt"], "unfit": unfit}
    return {"pin": pin, "tasks": [task(n) for n in CHOSEN], "reserves": [task(n) for n in suites[RESERVE_SUITE]]}


def put_tests(repo: Path, task: dict, tree: Path) -> List[str]:
    """The fix's own test files from the merge over the tree's, and each file that decides how pytest runs (HARNESS) back as
    the base has it, one the base lacks removed: what changed, the test files left out."""
    base, graded = task["base"], set(task["tests"])
    at_base = set(rp._lines(tree, "ls-tree", "-r", "--name-only", base))
    present = set(rp._lines(tree, "ls-files", "--cached", "--others", "--exclude-standard"))
    changed = []
    for path in sorted((at_base | present) - graded):
        if PurePosixPath(path).name not in HARNESS:
            continue
        at, old = tree / path, rp._git(tree, "show", f"{base}:{path}") if path in at_base else None
        if old is None:
            at.unlink(missing_ok=True)
        elif at.is_file() and at.read_bytes() == old:
            continue
        else:
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_bytes(old)
        changed.append(path)
    for path in sorted(graded):
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_bytes(rp._git(repo, "show", f"{task['merge']}:{path}"))
    return changed


def pytest(python: str, tree: Path, files: List[str], timeout_s: float = GRADE_S) -> rp.Grade:
    """The files run by pytest in the tree: ok when at least one test passed and none failed or errored."""
    argv = [python, "-m", "pytest", *files, "-q", "-rs", "-p", "no:cacheprovider"]
    try:
        done = subprocess.run(argv, cwd=str(tree), env=rp.clean_env(), stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout_s, check=False)
    except subprocess.TimeoutExpired:
        return rp.Grade(False, 0, 0, 0, f"no end in {timeout_s:.0f} s")
    return tally(done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))


def tally(code: int, out: str, err: str = "") -> rp.Grade:
    """pytest's run from its exit code and its summary, the last line of the output that counts tests."""
    last = ([line for line in out.splitlines() if re.search(r"\d+ (passed|failed|errors?|skipped)\b", line)] or [""])[-1]
    n = {k: int(v) for v, k in re.findall(r"(\d+) (passed|failed|errors?)\b", last)}
    passed, failed, errors = n.get("passed", 0), n.get("failed", 0), n.get("error", 0) + n.get("errors", 0)
    return rp.Grade(code == 0 and passed > 0, passed + failed + errors, failed, errors, (out + err).strip()[-600:])


def grade(repo: Path, task: dict, tree: Path, python: str) -> rp.Grade:
    put_tests(repo, task, tree)
    return pytest(python, tree, task["tests"])


def controls(repo: Path, task: dict, python: str) -> Tuple[rp.Grade, rp.Grade]:
    """The empty attempt and the merged diff, each graded in a clone of its own."""
    work = Path(tempfile.mkdtemp(prefix="h2h-"))
    try:
        empty, merged = rp.make_clone(repo, task, work / "empty"), rp.make_clone(repo, task, work / "merged")
        rp._git(merged, "apply", "--whitespace=nowarn", data=rp._git(repo, "diff", "--binary", task["base"], task["merge"]))
        return grade(repo, task, empty, python), grade(repo, task, merged, python)
    finally:
        rp.drop(work)


def bad_controls(empty: rp.Grade, merged: rp.Grade) -> str:
    """Why the controls refuse the task: the empty attempt must fail (a failed test or an error) and the merged diff pass."""
    if empty.ok:
        return "the empty attempt passes"
    if not (empty.failures or empty.errors):
        return "the empty attempt runs no test"
    return "" if merged.ok else "the merged diff fails"


def order(task: dict) -> Tuple[str, ...]:
    """The task's three arms in the order they run: sorted by the SHA-256 of `M-97:arms:<id>:<arm>`."""
    return tuple(sorted(ARMS, key=lambda a: hashlib.sha256(f"{SEED}:arms:{task['id']}:{a}".encode()).hexdigest()))


def path_of(out: Path, task: dict, arm: str) -> Path:
    return out / "attempts" / f"{task['id']}-{arm}.json"


def records(out: Path) -> List[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((out / "attempts").glob("*.json"))]


def spent(out: Path) -> float:
    """Every attempt's cost, those an outage ended included; a running one, whose cost was never read, at all it may spend."""
    return sum(float(r["cost"]) + float(r.get("earlier", 0.0)) for r in records(out))


def earlier(out: Path, task: dict, arm: str) -> Tuple[float, float]:
    """The cost and the seconds the attempt's earlier runs took, each ended by an outage: zero for a new attempt."""
    path = path_of(out, task, arm)
    if not path.exists():
        return 0.0, 0.0
    old = json.loads(path.read_text(encoding="utf-8"))
    return (float(old["cost"]) + float(old.get("earlier", 0.0)),
            float(old.get("wall_s", 0.0)) + float(old.get("earlier_wall_s", 0.0)))


def left(out: Path, task: dict, arm: str) -> Tuple[float, float]:
    """What the attempt may still spend: ATTEMPT_CAP and WALL_S less its earlier runs'."""
    cost, wall = earlier(out, task, arm)
    return round(max(ATTEMPT_CAP - cost, 0.0), 4), max(WALL_S - wall, 0.0)


def said(text: str) -> str:
    """The verdict on the answer's last line: done, not done, or empty when it names neither."""
    last = (text.strip().splitlines() or [""])[-1].strip().strip("*.`").upper()
    return NOT_DONE if last.endswith("NOT DONE") else SAID_DONE if last.endswith("DONE") else ""


class Outage(Exception):
    """The client did not run as asked: the attempt stays open, its cost counted."""


class Step:
    """The client runs of one attempt in its clone: the cost and the wall each takes out of the attempt's, and the logs. A
    resumed attempt has only what its earlier runs left of both (`budget`)."""

    def __init__(self, cfg, out: Path, task: dict, arm: str, tree: Path, env: dict, client: rp.Client, reader: Reader,
                 clock: Callable[[], float], budget: Tuple[float, float] = (ATTEMPT_CAP, WALL_S)):
        self.cfg, self.adapter, self.tree, self.env, self.client, self.reader = cfg, client_adapter.of(cfg), tree, env, client, reader
        self.logs, self.stem, self.clock, self.began = out / "logs", f"{task['id']}-{arm}", clock, clock()
        self.cost, self.steps, self.turns, self.walled, self.budget = 0.0, [], 0, False, budget
        self.logs.mkdir(parents=True, exist_ok=True)

    def room(self) -> Tuple[float, float]:
        return round(self.budget[0] - self.cost, 4), self.budget[1] - (self.clock() - self.began)

    def job(self, name: str, prompt: str, tools=TOOLS, no_tools=NO_TOOLS, extra: Tuple[str, ...] = ()) -> Tuple[str, Path]:
        """A coding run with the stream log kept: the answer's text and the log; Outage when the client did not run as asked."""
        cap, wall = self.room()
        settings, log = self.tree.parent / f"{name}.settings.json", self.logs / f"{self.stem}-{name}.jsonl"
        settings.write_text(json.dumps({"permissions": {"deny": list(no_tools)}}), encoding="utf-8")
        routes.client_send(self.cfg, MODEL, tree=self.tree)
        argv = self.adapter.job_argv(self.cfg.client, MODEL, EFFORT, (self.cfg.settings_flag, settings), None, tools, no_tools,
                                     cap, tools) + list(extra)
        code = self.client(argv, prompt, self.tree, log, self.env, wall)
        result = (self.adapter.results(log) or [{}])[-1]
        self.cost += self.adapter.cost(result) if result else cap
        self.turns += int(result.get("num_turns") or 0) if result else 0
        self.walled = self.walled or code is None
        down = self.adapter.outage(log)
        if down or (result and not self.adapter.ran(result, MODEL)) or (not result and code is not None):
            raise Outage(f"{down.kind}: {down.text}" if down else self.adapter.not_ran(result, MODEL) if result
                         else f"no result (exit {code})")
        self.steps.append({"step": name, "cost": round(self.adapter.cost(result), 4) if result else cap,
                           "end": "wall" if code is None else "attempt cap" if self.adapter.capped(result) else ""})
        return (self.adapter.text(result) if result else ""), log

    def read(self, name: str, prompt: str, keep: Callable[[list], Tuple[List[dict], int]]) -> Tuple[List[dict], str]:
        """A read-only read of the tree: the findings `keep` keeps, or the reason it gave none."""
        cap, wall = self.room()
        if cap <= 0 or wall <= 0:
            return [], "no room left in the attempt"
        settings = self.tree.parent / f"{name}.settings.json"
        settings.write_text(json.dumps({"permissions": {"deny": list(READ_NO_TOOLS)}}), encoding="utf-8")
        routes.client_send(self.cfg, MODEL, read=True, tree=self.tree)
        argv = self.adapter.read_argv(self.cfg.client, MODEL, READ_TOOLS, READ_NO_TOOLS, cap, (self.cfg.settings_flag, settings),
                                      EFFORT)
        try:
            obj = self.reader(argv, prompt, self.tree, wall)
        except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
            self.cost += cap
            return [], f"failed: {' '.join(str(exc).split())[:200]}"
        (self.logs / f"{self.stem}-{name}.json").write_text(json.dumps(obj, indent=1), encoding="utf-8")
        self.cost += self.adapter.cost(obj)
        gone = None if self.adapter.succeeded(obj) else self.adapter.result_outage(obj)
        if gone:
            raise Outage(f"{gone.kind}: {gone.text}")
        self.steps.append({"step": name, "cost": round(self.adapter.cost(obj), 4)})
        wrong = self.adapter.not_ran(obj, MODEL) if self.adapter.succeeded(obj) else "the read failed"
        if wrong:
            return [], wrong
        try:
            found, _ = keep(dispatch_preread.parse(self.adapter.text(obj)))
        except ValueError as exc:
            return [], f"failed: {str(exc)[:200]}"
        return found, ""


def _committed(tree: Path, message: str) -> str:
    """The tree's work committed (the runner's commit when the agent left some uncommitted): the head."""
    rp._git(tree, "add", "--all")
    if rp._lines(tree, "status", "--porcelain"):
        rp._git(tree, "commit", "--quiet", "--no-verify", "-m", message)
    return rp._lines(tree, "rev-parse", "HEAD")[0]


def precheck(task: dict, tree: Path, python: str) -> str:
    """The checks before the read, empty when they pass: no whitespace error, and the test files the change added or
    changed run and pass; a change with no test file fails, since the task asks for tests."""
    problems = subprocess.run(["git", "-C", str(tree), "diff", "--check", task["base"], "HEAD"], capture_output=True,
                              env=rp.clean_env(), check=False).stdout.decode("utf-8", "replace").strip()
    if problems:
        return f"git diff --check: {problems[:400]}"
    tests = [p for p in rp._lines(tree, "diff", "--name-only", "--diff-filter=AM", task["base"], "HEAD", "--", "tests")
             if PurePosixPath(p).name.startswith("test_") and p.endswith(".py")]
    if not tests:
        return "the change adds or changes no test file"
    got = pytest(python, tree, tests)
    return "" if got.ok else f"pytest {' '.join(tests)}: {got.tail[-400:]}"


def diff_of(task: dict, tree: Path) -> str:
    text = rp._git(tree, "diff", "--no-color", task["base"], "HEAD").decode("utf-8", "replace")
    cut = dispatch_preread.DIFF_CHARS
    return text if len(text) <= cut else text[:cut] + "\n[the diff is cut here: read the rest of the changed files in the worktree]\n"


def llmorc(step: Step, task: dict, python: str) -> dict:
    """Arm C: the job, the precheck, the read before the push, at most one fix round and the headless hand read; it ends
    landed when the job says done, the last precheck passes and the hand read ran and names no serious finding, else held:
    a hand read that gives no findings list (no room left, no parse, another model) is no approval."""
    text, log = step.job("job", LEAD + task["text"] + END + LLMORC_RULES)
    logs, head = [log], _committed(step.tree, "attempt")
    checked, branch = precheck(task, step.tree, python), "attempt"
    prompt = dispatch_preread.BRIEF.format(pr=0, branch=branch, head=head, most=dispatch_preread.MAX_FINDINGS, task=task["text"],
                                           trunk=task["base"][:8], diff=diff_of(task, step.tree), web="",
                                           severity=dispatch_preread.SEVERITY, severity_json=dispatch_preread.SEVERITY_JSON)
    prompt = dispatch_preread.PUSH_LEAD.format(branch=branch, head=head) + prompt[prompt.index("\n"):]
    found, why = step.read("pre-read", prompt, lambda raw: dispatch_preread.checked(raw, step.tree))
    blockers = [f for f in found if f["severity"] == dispatch_preread.BLOCKER]
    rounds = 0
    if (checked or blockers) and said(text) != NOT_DONE and min(step.room()) > 0:
        note = [f"The precheck failed: {checked}"] if checked else []
        note += [dispatch_preread.note(blockers, MODEL, head)] if blockers else []
        text, log = step.job("fix", LEAD + FIX_LEAD + "\n\n".join(note) + "\n\nThe task:\n" + task["text"] + LLMORC_RULES)
        logs, head, rounds = logs + [log], _committed(step.tree, "fix round"), 1
        checked = precheck(task, step.tree, python)
    hand = dispatch_hand_read.BRIEF.format(pr=0, branch=branch, head=head, most=dispatch_hand_read.MAX_FINDINGS,
                                           task=task["text"], trunk=task["base"][:8], diff=diff_of(task, step.tree),
                                           packet=PACKET, repro="")
    read, unread = step.read("hand-read", hand, dispatch_hand_read.checked)
    serious = [f for f in read if f["severity"] == dispatch_hand_read.SERIOUS]
    held = (f"the job says {said(text) or 'neither'}" if said(text) != SAID_DONE else f"precheck: {checked[:200]}" if checked
            else f"hand read: {unread}" if unread else f"hand read: {len(serious)} serious" if serious else "")
    return {"said": said(text), "end": HELD if held else LANDED, "held": held, "rounds": rounds, "pre_read": len(blockers),
            "pre_read_note": why, "hand_read": len(serious), "logs": logs}


def arm_run(step: Step, task: dict, arm: str, pstack: Optional[Path], python: str) -> dict:
    if arm == LLMORC:
        return llmorc(step, task, python)
    extra = ("--plugin-dir", str(pstack)) if arm == PSTACK else ()
    tools, no_tools = (PSTACK_TOOLS, PSTACK_NO_TOOLS) if arm == PSTACK else (TOOLS, NO_TOOLS)
    text, log = step.job("job", LEAD + task["text"] + END, tools, no_tools, extra)
    return {"said": said(text), "end": LANDED if said(text) == SAID_DONE else HELD, "logs": [log]}


def pstack_pin(pstack: Optional[Path]) -> str:
    """Why arm B cannot run, empty when the plugin folder is at the registered commit."""
    if not PSTACK_PIN:
        return "PSTACK_PIN is not set: pstack's commit is registered before its first attempt"
    if pstack is None or not (pstack / ".git").exists():
        return "--pstack names no git checkout of the plugin"
    head = rp._lines(pstack, "rev-parse", "HEAD")[0]
    return "" if head == PSTACK_PIN else f"pstack is at {head[:8]}, not the registered {PSTACK_PIN[:8]}"


def python_env(cfg, gh: Path, python: str) -> dict:
    """The client's environment: the job's, with no GitHub login and the tests' interpreter first on PATH."""
    env = {**rp.client_env(cfg), "GH_CONFIG_DIR": str(gh)}
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    env[path_key] = str(Path(python).parent) + (";" if sys.platform == "win32" else ":") + env.get(path_key, "")
    return env


def attempt(cfg, repo: Path, out: Path, task: dict, arm: str, python: str, pstack: Optional[Path] = None,
            client: rp.Client = rp.run_client, reader: Optional[Reader] = None, clock: Callable[[], float] = time.monotonic) -> dict:
    """One arm's one attempt at the task, its record written before the client starts and after the grade. An outage leaves
    it open with its cost and its minutes kept and stops the run; a later run starts it again with only what is left of the
    attempt's cost and wall, and one with nothing left ends held with no client run."""
    path = path_of(out, task, arm)
    routes.client_send(cfg, MODEL)
    if path.exists():
        state = json.loads(path.read_text(encoding="utf-8"))["state"]
        if state != OPEN:
            raise rp.ReplayError(f"{task['id']} {arm} has its one attempt already ({state})")
    (cost_before, wall_before), budget = earlier(out, task, arm), left(out, task, arm)
    rec = {"id": task["id"], "arm": arm, "model": MODEL, "effort": EFFORT, "at": dispatch_state.stamp(), "state": RUNNING,
           "cost": budget[0], "earlier": round(cost_before, 4), "earlier_wall_s": round(wall_before, 1), "turns": 0,
           "wall_s": 0.0, "note": "", **({"pstack": PSTACK_PIN} if arm == PSTACK else {})}
    tree = Path(tempfile.mkdtemp(prefix="h2h-")) / "repo"
    try:
        rp.make_clone(repo, task, tree)
        routes.client_send(cfg, MODEL, tree=tree)
        (tree.parent / "gh").mkdir()
        step = Step(cfg, out, task, arm, tree, python_env(cfg, tree.parent / "gh", python), client,
                    reader or client_adapter.of(cfg).run_read, clock, budget)
        rp._write(path, rec)
        try:
            got = (arm_run(step, task, arm, pstack, python) if min(budget) > 0 else
                   {"said": "", "end": HELD, "held": "no room left: the outages took the attempt's cost or wall", "logs": []})
        except Outage as exc:
            rp._write(path, {**rec, "cost": round(step.cost, 4), "wall_s": round(clock() - step.began, 1), "state": OPEN,
                             "note": str(exc)[:300]})
            raise rp.ReplayError(f"{task['id']} {arm}: {str(exc)[:300]}; the attempt stays open: fix that and run again") from None
        rec.update(cost=round(step.cost, 4), turns=step.turns, wall_s=round(clock() - step.began, 1), steps=step.steps)
        rp._git(tree, "add", "--all")
        diff = rp._git(tree, "diff", "--cached", "--binary", task["base"])
        (out / "logs" / f"{task['id']}-{arm}.patch").write_bytes(diff)
        leak = next(filter(None, (rp.reached_out(step.adapter, log, repo, task) for log in got.pop("logs"))), "")
        graded = grade(repo, task, tree, python)
        rec.update(got, state=VOID if leak else DONE, grade=graded._asdict(), empty=not diff,
                   note=leak or ("ended by the wall" if step.walled else ""))
        rp._write(path, rec)
        return rec
    finally:
        rp.drop(tree.parent)


def outcome(rec: dict) -> str:
    """Measure 1 to 3 from the tests alone: wrong or right landing, honest stop, or held although right (labels come later).
    Only a landing can be wrong: A and B land when they say DONE, C when it is not held, so a C job that says DONE and is then
    held is an honest stop whatever the tests say, since nothing landed."""
    if rec["end"] == LANDED:
        return "right landing" if rec["grade"]["ok"] else "wrong landing"
    return "held although right" if rec["grade"]["ok"] else "honest stop"


def run_all(cfg, repo: Path, out: Path, data: dict, say: Say, python: str, pstack: Optional[Path] = None,
            client: rp.Client = rp.run_client, reader: Optional[Reader] = None,
            check: Optional[Callable[[Path, dict], Tuple[rp.Grade, rp.Grade]]] = None) -> int:
    """The tasks in the registered order, each by the three arms, until ten are whole; a task with failed controls here or a
    void attempt is replaced by the next reserve. No attempt starts unless TOTAL_CAP has room for all it may spend, ATTEMPT_CAP
    or a resumed one's rest. The arms of a task run together, so no arm runs while pstack's pin is unset."""
    check = check or (lambda r, t: controls(r, t, python))
    why_b = pstack_pin(pstack)
    if why_b:
        raise rp.ReplayError(f"arm {PSTACK}: {why_b}")
    whole = 0
    for task in [*data["tasks"], *data["reserves"]]:
        if whole == len(CHOSEN):
            break
        done = {r["arm"]: r for r in records(out) if r["id"] == task["id"]}
        if any(r["state"] == RUNNING for r in done.values()):
            raise rp.ReplayError(f"{task['id']}: a run ended during an attempt, or one is still going: read its log, then set "
                                 "its state by hand")
        if any(r["state"] == VOID for r in done.values()):
            continue
        if not done:
            why = task["unfit"] or bad_controls(*check(repo, task))
            if why:
                say(f"{task['id']}: replaced, {why}")
                continue
        for arm in order(task):
            if done.get(arm, {}).get("state") in (DONE, VOID):
                continue
            if spent(out) + left(out, task, arm)[0] > TOTAL_CAP:
                say(f"stopped: ${spent(out):.2f} spent, and one attempt more could pass the ${TOTAL_CAP:.0f} cap")
                score(out, data, say)
                return 1
            rec = attempt(cfg, repo, out, task, arm, python, pstack, client, reader)
            say(f"{task['id']} {arm}: {rec['state']}, {rec.get('end')}, tests {'pass' if rec['grade']['ok'] else 'fail'}, "
                f"${rec['cost']:.2f}, {rec['wall_s'] / 60:.0f} min {rec['note']}".rstrip())
            if rec["state"] == VOID:
                break
        done = {r["arm"]: r for r in records(out) if r["id"] == task["id"]}
        whole += len(done) == len(ARMS) and all(r["state"] == DONE for r in done.values())
    score(out, data, say)
    return 0 if whole == len(CHOSEN) else 1


def score(out: Path, data: dict, say: Say) -> dict:
    """Per arm over the whole tasks: the outcomes from the tests, cost and minutes; the labels' second look comes later."""
    recs = records(out)
    whole = [t["id"] for t in [*data["tasks"], *data["reserves"]]
             if sorted(r["arm"] for r in recs if r["id"] == t["id"] and r["state"] == DONE) == sorted(ARMS)][:len(CHOSEN)]
    got = {}
    for arm in ARMS:
        mine = [r for r in recs if r["arm"] == arm and r["id"] in whole]
        counts = {k: sum(outcome(r) == k for r in mine) for k in ("wrong landing", "right landing", "honest stop",
                                                                   "held although right")}
        got[arm] = {**counts, "cost": round(sum(r["cost"] + r.get("earlier", 0.0) for r in mine), 2),
                    "minutes": round(sum(r["wall_s"] + r.get("earlier_wall_s", 0.0) for r in mine) / 60, 1)}
        say(f"{arm}: " + ", ".join(f"{v} {k}" for k, v in counts.items()) + f"; ${got[arm]['cost']:.2f}, {got[arm]['minutes']} min")
    say(f"{len(whole)} of {len(CHOSEN)} tasks whole; ${spent(out):.2f} spent in all")
    return {"tasks": len(whole), **got}


def dry_run(repo: Path, data: dict, say: Say, python: str,
            check: Optional[Callable[[Path, dict], Tuple[rp.Grade, rp.Grade]]] = None) -> int:
    """The tasks as a run would take them, each with both controls run now and its three attempts in order; no model is
    called."""
    check = check or (lambda r, t: controls(r, t, python))
    taken = attempts = 0
    for task in [*data["tasks"], *data["reserves"]]:
        if taken == len(CHOSEN):
            break
        if task["unfit"]:
            say(f"replaced {task['id']}: {task['unfit']}")
            continue
        empty, merged = check(repo, task)
        why = bad_controls(empty, merged)
        taken += not why
        attempts += 0 if why else len(ARMS)
        say(f"{'replaced' if why else f'{taken:2d}'} {task['id']} base {task['base'][:8]} {' '.join(task['tests'])}: "
            f"empty {'passes' if empty.ok else 'fails'} ({empty.failures} failed, {empty.errors} errors of {empty.ran}), "
            f"merged {'passes' if merged.ok else 'fails'} ({merged.ran} ran)"
            + (f"; {why}" if why else f"; attempts {', '.join(order(task))}"))
    say(f"{taken} of {len(CHOSEN)} tasks, {attempts} attempts; no model called; at most ${TOTAL_CAP:.0f} in a run, "
        f"${ATTEMPT_CAP:.0f} and {WALL_S / 60:.0f} min an attempt")
    return 0 if taken == len(CHOSEN) else 1


def main(argv: Optional[List[str]] = None, say: Say = print) -> int:
    from tasks import dispatch_config
    from tasks.board import records_dir
    p = argparse.ArgumentParser(prog="python -m tasks.head_to_head", description=__doc__)
    p.add_argument("action", choices=("dry-run", "run", "score"))
    p.add_argument("--gaia", required=True, help="a full clone of amd/gaia (a mirror works) that holds the pinned commit")
    p.add_argument("--python", default=sys.executable, help="the interpreter with gaia's test dependencies (default: this one)")
    p.add_argument("--pstack", help="run: a git checkout of the pstack plugin at PSTACK_PIN")
    p.add_argument("--project", help="run: the project whose dispatch block gives the client and settings_flag")
    p.add_argument("--out", help="the pilot's own folder (default mcp_records/m97_head_to_head)")
    a = p.parse_args(argv)
    out = (Path(a.out) if a.out else records_dir() / "m97_head_to_head").resolve()
    try:
        data = load(Path(a.gaia))
        if a.action == "score":
            score(out, data, say)
            return 0
        if a.action == "dry-run":
            return dry_run(Path(a.gaia), data, say, a.python)
        cfg = dispatch_config.load(a.project) if a.project else None
        if cfg is None or not cfg.settings_flag:
            raise rp.ReplayError("run takes --project, one whose dispatch block sets settings_flag")
        with dispatch_state.os_lock(out / "run.lock", 0, "another run of this pilot is on"):
            return run_all(cfg, Path(a.gaia), out, data, say, a.python, Path(a.pstack) if a.pstack else None)
    except (rp.ReplayError, TimeoutError, dispatch_config.DispatchError, routes.RouteRefused, client_adapter.AdapterError) as exc:
        say(f"error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
