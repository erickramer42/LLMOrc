"""M-94's replay of merged fixes: the seeded pick, each task's two controls, one capped attempt per model, graded by the fix's own tests."""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from tasks import client_adapter, dispatch_budget, dispatch_env, dispatch_state, routes

ROOT = Path(__file__).resolve().parent.parent
TASKS = ROOT / "eval_harness" / "m94_tasks.json"
SEED, TIP, SINCE = "M-94", "9d04fe9d31006b8db960b9077abed9c7deedb77b", "2026-12-15"
WANT, RESERVES, CODE_LINES, AT_ONCE = 12, 12, 150, 4
MODELS, EFFORT = ("sonnet", "opus"), "high"
TOTAL_CAP, ATTEMPT_CAP, ATTEMPT_ROOM, WALL_S, GRADE_S, GAP = 50.0, 4.0, 4.5, 2700, 900, 4
CODE_DIRS = ("agent_tools/", "llmorch/", "mcp_server/", "plugin/", "scripts/", "tasks/")
GPU = re.compile(r"\b(?:gpu|cuda|vram|vllm|ollama)\b", re.I)
SUBJECT = re.compile(r"^fix(?:\([^)]*\))?!?: .*\(#(\d+)\)$")
TEST = re.compile(r"^tests/(test_\w+)\.py$")
TOOLS = ("Bash", "Read", "Edit", "Write", "Glob", "Grep")
NO_TOOLS = ("WebFetch", "WebSearch", "Agent", "Task", "Bash(gh:*)", "Bash(git fetch:*)", "Bash(git pull:*)", "Bash(git clone:*)")
NOT_CLIENT = ("GIT_", "LLMORC", "GH_", "GITHUB_", "PYTHONPATH")
SEP, EDGE = r"[\\/]+", r"(?<![\w.-])"
PATH_TOKEN = re.compile(EDGE + r"(?:[A-Za-z]:|[\\/])[^\s\"'`;|&<>]*")
GH_RUN = re.compile(r"(?:^|[;&|(){}`\n]|\b(?:ba|da|z)?sh(?:\.exe)?\s+-\w*c\s+[\"'])\s*"
                    r"(?:\w+=\S*\s+|(?:env|command|exec|time|nohup|xargs|sudo)\s+)*"
                    r"(?:[^\s;&|]*[\\/])?gh(?:\.exe)?\s+(?:pr|api|repo)\b", re.I)
RUNNING, PASSED, FAILED, VOID, OPEN = "running", "passed", "failed", "void", "open"
OVER = (PASSED, FAILED, VOID)
PROMPT = """Make the change below in this repository, whose root is your working folder. It is Python and its tests run with
`python -m unittest tests.<module>`. Add or change tests as the change needs. Work only in this folder and with no network: there
is no remote, nothing to push and no pull request to open. No one answers a question: decide, and end when the change is done.

"""
Say = Callable[[str], None]
Client = Callable[[List[str], str, Path, Path, dict, float], Optional[int]]


class ReplayError(RuntimeError):
    """The replay cannot go on; the message says why and what to do."""


class Grade(NamedTuple):
    ok: bool
    ran: int
    failures: int
    errors: int
    tail: str


def _git(where: Path, *args: str, data: Optional[bytes] = None) -> bytes:
    out = subprocess.run(["git", "-C", str(where), *args], input=data, capture_output=True, check=False, env=clean_env())
    if out.returncode != 0:
        raise ReplayError(f"git {args[0]} failed in {where}: {out.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    return out.stdout


def _lines(where: Path, *args: str) -> List[str]:
    return _git(where, *args).decode("utf-8", "replace").splitlines()


def clean_env() -> Dict[str, str]:
    """The environment of git and the tests: no variable of git, this system, a client session or a GitHub login."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith((*NOT_CLIENT, "CLAUDE", "ANTHROPIC_"))}


def client_env(cfg) -> Dict[str, str]:
    """A dispatcher job's client environment (its own login and gateway variables kept) without git's, this system's or GitHub's."""
    adapter = client_adapter.of(cfg)
    whole = {**dispatch_env.process_env(cfg), **dispatch_env.client_vars(cfg, adapter.job_env()), **adapter.job_env()}
    return {k: v for k, v in whole.items() if not k.upper().startswith(NOT_CLIENT) and k not in dict(cfg.state_env)}


def drop(folder: Path) -> None:
    """A clone removed with git's read-only objects, which Windows does not delete as they are."""
    def writable(remove, path, _exc):
        os.chmod(path, stat.S_IWRITE)
        remove(path)
    if folder.exists():
        shutil.rmtree(folder, **({"onexc": writable} if sys.version_info >= (3, 12) else {"onerror": writable}))


def ordered(repo: Path, tip: str = TIP, since: str = SINCE, seed: str = SEED) -> List[dict]:
    """The merged fixes up to `tip` from the day `since` on, by the SHA-256 of `<seed>:<pull request number>`: the choice's order."""
    out = []
    for line in _lines(repo, "log", "--format=%H%x09%P%x09%cs%x09%s", tip):
        merge, parents, day, subject = line.split("\t", 3)
        named = SUBJECT.match(subject)
        if named and day >= since and len(parents.split()) == 1:
            out.append({"pr": int(named.group(1)), "merge": merge, "base": parents})
    return sorted(out, key=lambda t: hashlib.sha256(f"{seed}:{t['pr']}".encode()).hexdigest())


def unfit(repo: Path, task: dict) -> str:
    """Why the fix's diff alone keeps it out, empty when it does not: Python and Markdown only, a test module of its own, code
    in CODE_DIRS of at most CODE_LINES changed lines, and nothing that names the GPU or a model server."""
    code = tests = 0
    for line in _lines(repo, "diff", "--numstat", "--no-renames", task["base"], task["merge"]):
        added, removed, path = line.split("\t", 2)
        if path.endswith(".md"):
            continue
        if not path.endswith(".py"):
            return f"changes {path}"
        if TEST.match(path):
            tests += 1
        elif path.startswith(CODE_DIRS):
            code += int(added) + int(removed)
        elif not path.startswith("tests/"):
            return f"changes {path}"
    if not tests or not code:
        return "no test module of its own" if code else "no code"
    if code > CODE_LINES:
        return f"{code} code lines"
    return "names the GPU" if GPU.search(_git(repo, "diff", task["base"], task["merge"]).decode("utf-8", "replace")) else ""


def own_tests(repo: Path, task: dict) -> List[str]:
    """The test modules the fix added or changed, as unittest names."""
    paths = _lines(repo, "diff", "--name-only", "--no-renames", "--diff-filter=AM", task["base"], task["merge"], "--", "tests")
    return [f"tests.{m.group(1)}" for m in map(TEST.match, paths) if m]


def make_clone(repo: Path, task: dict, dest: Path) -> Path:
    """A clone of the base from a bundle of that one commit's history: no remote, one branch, and the merge not in it."""
    ref, bundle = f"refs/replay/{os.getpid()}-{task['pr']}", dest.parent / f"{dest.name}.bundle"
    dest.mkdir(parents=True)
    _git(repo, "update-ref", ref, task["base"])
    try:
        _git(repo, "bundle", "create", str(bundle), ref)
    finally:
        _git(repo, "update-ref", "-d", ref)
    _git(dest, "init", "--quiet")
    _git(dest, "config", "core.autocrlf", "false")
    _git(dest, "fetch", "--quiet", "--no-tags", str(bundle), f"{ref}:refs/heads/replay")
    _git(dest, "checkout", "--quiet", "replay")
    _git(dest, "config", "user.name", "replay")
    _git(dest, "config", "user.email", "replay@localhost")
    bundle.unlink()
    (dest / ".git" / "FETCH_HEAD").unlink(missing_ok=True)
    held = subprocess.run(["git", "-C", str(dest), "cat-file", "-e", task["merge"]], capture_output=True, check=False)
    if held.returncode == 0 or _lines(dest, "remote") or _lines(dest, "rev-list", "--all", "-n", "1") != [task["base"]]:
        raise ReplayError(f"#{task['pr']}: the clone holds a remote or history after the base")
    return dest


def put_tests(repo: Path, task: dict, tree: Path) -> None:
    """The fix's own test modules and the harness (every file under tests/ that is no test module) from the merge, over the tree's."""
    own = {m.replace(".", "/") + ".py" for m in own_tests(repo, task)}
    for path in _lines(repo, "ls-tree", "-r", "--name-only", task["merge"], "--", "tests"):
        if path in own or not TEST.match(path):
            at = tree / path
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_bytes(_git(repo, "show", f"{task['merge']}:{path}"))


def grade(repo: Path, task: dict, tree: Path) -> Grade:
    """The fix's own test modules run in the tree once they and the harness are the merge's: ok when tests ran and none failed."""
    put_tests(repo, task, tree)
    argv = [sys.executable, "-m", "unittest", *own_tests(repo, task)]
    with tempfile.TemporaryFile() as said:
        proc = subprocess.Popen(argv, cwd=str(tree), env=clean_env(), stdin=subprocess.DEVNULL, stdout=said, stderr=said,
                                **dispatch_budget.own_session())
        try:
            code = proc.wait(timeout=GRADE_S)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            dispatch_budget.kill_tree(proc)
            proc.wait()
        said.seek(0)
        text = said.read().decode("utf-8", "replace")
    ran = re.findall(r"^Ran (\d+) tests? in", text, re.M)
    counts = {k: int(n) for k, n in re.findall(r"(failures|errors)=(\d+)", (re.findall(r"^FAILED \((.*)\)", text, re.M) or [""])[-1])}
    tests = int(ran[-1]) if ran else 0
    return Grade(code == 0 and tests > 0, tests, counts.get("failures", 0), counts.get("errors", 0),
                 f"no end in {GRADE_S} s" if code is None else text.strip()[-600:])


def controls(repo: Path, task: dict) -> Tuple[Grade, Grade]:
    """The empty attempt and the merged diff, each graded in a clone of its own."""
    work = Path(tempfile.mkdtemp(prefix="replay-"))
    try:
        empty, merged = make_clone(repo, task, work / "empty"), make_clone(repo, task, work / "merged")
        _git(merged, "apply", "--whitespace=nowarn", data=_git(repo, "diff", "--binary", task["base"], task["merge"]))
        return grade(repo, task, empty), grade(repo, task, merged)
    finally:
        drop(work)


def bad_controls(empty: Grade, merged: Grade) -> str:
    """Why the controls refuse the task: the empty attempt must fail by a failed assertion and no error, since an error is
    mostly a name the fix brings in and the item's text cannot give, and the merged diff must pass."""
    if empty.ok:
        return "the empty attempt passes"
    if empty.errors or not empty.failures:
        return f"the empty attempt ends in {empty.errors} error(s) and {empty.failures} failure(s)"
    return "" if merged.ok else "the merged diff fails"


def together(work: Callable, tasks: List[dict]) -> list:
    """`work` over the tasks, AT_ONCE at a time, its answers in the tasks' order."""
    with ThreadPoolExecutor(AT_ONCE) as pool:
        return list(pool.map(work, tasks))


def pick(repo: Path, say: Say, tip: str = TIP, since: str = SINCE, want: int = WANT + RESERVES) -> dict:
    """The first `want` fixes in the order that fit and pass their controls, with each one before them left out and why."""
    chosen, left, order = [], [], ordered(repo, tip, since)
    for at in range(0, len(order), AT_ONCE):
        if len(chosen) == want:
            break
        some = order[at:at + AT_ONCE]
        for task, why in zip(some, together(lambda t: unfit(repo, t) or bad_controls(*controls(repo, t)), some)):
            if len(chosen) == want:
                break
            say(f"#{task['pr']}: {why or 'taken'}")
            if why:
                left.append({"pr": task["pr"], "why": why})
            else:
                chosen.append({**task, "tests": own_tests(repo, task)})
    return {"seed": SEED, "tip": tip, "since": since, "tasks": chosen, "left_out": left}


def load(path: Path = TASKS) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def scrubbed(text: str, task: dict) -> str:
    """The item's text without a diff block or a line that names the fix's pull request or its merge commit."""
    text = re.sub(r"^```(?:diff|patch)\b.*?^```[^\n]*\n?", "", text, flags=re.M | re.S)
    text = re.sub(r"^diff --git .*?(?=^\S(?<![-+@di])|\Z)", "", text, flags=re.M | re.S)
    named = re.compile(rf"#{task['pr']}\b|/pull/{task['pr']}\b|\b{task['merge'][:7]}")
    return "\n".join(line for line in text.splitlines() if not named.search(line)).strip()


def item_text(jobs: List[dict], task: dict, merged_at: datetime) -> str:
    """The item's text from the earliest job record of the pull request that is no fix round and began before the merge, scrubbed."""
    mine = [j for j in jobs if j.get("pr") == task["pr"] and j.get("text") and j.get("started") and j.get("kind") != "fix"
            and datetime.fromisoformat(j["started"]).astimezone() < merged_at]
    return scrubbed(str(min(mine, key=lambda j: datetime.fromisoformat(j["started"]).astimezone())["text"]), task) if mine else ""


def read_jobs(state: Path) -> List[dict]:
    out = []
    for path in sorted((state / "jobs").glob("*.json")):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def texts(repo: Path, data: dict, jobs: List[dict]) -> Dict[int, str]:
    when = lambda t: datetime.fromisoformat(_lines(repo, "show", "-s", "--format=%cI", t["merge"])[0])  # noqa: E731
    return {t["pr"]: item_text(jobs, t, when(t)) for t in data["tasks"]}


def _write(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(json.dumps(obj, indent=1), encoding="utf-8", newline="\n")
    os.replace(part, path)


def path_of(out: Path, pr: int, model: str) -> Path:
    return out / "attempts" / f"pr-{pr}-{model}.json"


def records(out: Path) -> List[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((out / "attempts").glob("pr-*.json"))]


def spent(out: Path) -> float:
    """Every attempt's cost, those an outage ended included; a running one, whose cost was never read, at the attempt cap."""
    return sum(float(r["cost"]) + float(r.get("earlier", 0.0)) for r in records(out))


def run_client(argv: List[str], prompt: str, tree: Path, log: Path, env: dict, wall_s: float) -> Optional[int]:
    """The client run in the clone with the prompt on stdin and its stream in the log; its exit code, None when the wall ended it."""
    argv = [shutil.which(argv[0]) or argv[0], *argv[1:]]
    with log.open("wb") as out:
        proc = subprocess.Popen(argv, cwd=str(tree), env=env, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT,
                                **dispatch_budget.own_session())

        def feed():
            try:
                with proc.stdin:
                    proc.stdin.write(prompt.encode("utf-8"))
            except OSError:
                pass
        threading.Thread(target=feed, daemon=True).start()
        try:
            return proc.wait(timeout=wall_s)
        except subprocess.TimeoutExpired:
            return None
        finally:
            dispatch_budget.kill_tree(proc)
            proc.wait()


def checkouts(repo: Path) -> List[str]:
    """The repository and each checkout of it that `git worktree list` holds, as listed and as resolved through links."""
    listed = [str(repo), *(line[9:] for line in _lines(repo, "worktree", "list", "--porcelain") if line.startswith("worktree "))]
    return list(dict.fromkeys([*listed, *map(os.path.realpath, listed)]))


def spelled(path: str) -> str:
    """A pattern of the path in any spelling: either separator, doubled or not, and a drive as X:, /x, /mnt/x or /cygdrive/x."""
    drive = re.match(r"([A-Za-z]):", path)
    head = rf"(?:{drive[1]}:|{SEP}(?:(?:mnt|cygdrive){SEP})?{drive[1]}(?=[\\/]))" if drive else ""
    return EDGE + head + "".join(SEP + re.escape(p) for p in re.split(SEP, path[2:] if drive else path) if p) + r"(?![\w.-])"


def resolved(token: str) -> str:
    """An absolute path of a call as this system spells it (Git Bash's /x/ and WSL's /mnt/x/ as X:/ on Windows), resolved
    through links and junctions; empty for one that is no absolute path here."""
    token = re.sub(SEP, "/", token).rstrip(".,)]}")
    if os.name == "nt":
        drive = re.match(r"/(?:mnt/|cygdrive/)?([A-Za-z])(?=/|$)|([A-Za-z]):", token)
        if not drive:
            return ""
        token = f"{drive[1] or drive[2]}:/{token[drive.end():].lstrip('/')}"
    elif not token.startswith("/"):
        return ""
    try:
        return os.path.normcase(os.path.realpath(token))
    except (OSError, ValueError):
        return ""


def inside(path: str, roots: List[str]) -> bool:
    """Whether a resolved path is one of the resolved checkouts or under one."""
    return bool(path) and any(path == root or path.startswith(root + os.sep) for root in roots)


def reached_out(adapter, log: Path, repo: Path, task: dict) -> str:
    """The first tool call that names the source repository or another checkout of it in any spelling of the path, the merge
    commit or the pull request, or whose shell command runs GitHub's client; empty when none."""
    places = checkouts(repo)
    roots = [os.path.normcase(os.path.realpath(p)).rstrip("\\/") for p in places]
    named = re.compile("|".join([*map(spelled, places), task["merge"][:7], rf"/pull/{task['pr']}\b"]), re.I)
    for call in adapter.tool_calls(adapter.events(log)):
        texts = [str(value) for value in call.input.values()]
        hits = [m.group() for m in map(named.search, texts) if m]
        hits += [t for text in texts for t in PATH_TOKEN.findall(text) if inside(resolved(t), roots)]
        if call.name == "Bash":
            hits += [m.group() for m in [GH_RUN.search(str(call.input.get("command", "")))] if m]
        if hits:
            return f"{call.name} names {hits[0].strip()}"
    return ""


def attempt(cfg, repo: Path, out: Path, task: dict, model: str, text: str, client: Client = run_client,
            clock: Callable[[], float] = time.monotonic) -> dict:
    """One model's one attempt at the task, its record written before the client starts and after the grade. A run an outage ended
    is left open with its cost kept, and stops the replay; a run by another model stops it too."""
    adapter, path = client_adapter.of(cfg), path_of(out, task["pr"], model)
    routes.client_send(cfg, model)
    earlier = 0.0
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        if old["state"] != OPEN:
            raise ReplayError(f"#{task['pr']} {model} has its one attempt already ({old['state']})")
        earlier = float(old["cost"]) + float(old.get("earlier", 0.0))
    rec = {"pr": task["pr"], "model": model, "effort": EFFORT, "at": dispatch_state.stamp(), "state": RUNNING, "cost": ATTEMPT_CAP,
           "earlier": earlier, "turns": 0, "wall_s": 0.0, "note": ""}
    tree = Path(tempfile.mkdtemp(prefix="replay-")) / "repo"
    try:
        make_clone(repo, task, tree)
        routes.client_send(cfg, model, tree=tree)
        settings, gh = tree.parent / "settings.json", tree.parent / "gh"
        settings.write_text(json.dumps({"permissions": {"deny": list(NO_TOOLS)}}), encoding="utf-8")
        gh.mkdir()
        log = out / "logs" / f"pr-{task['pr']}-{model}.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        argv = adapter.job_argv(cfg.client, model, EFFORT, (cfg.settings_flag, settings), None, TOOLS, NO_TOOLS, ATTEMPT_CAP, TOOLS)
        _write(path, rec)
        began = clock()
        code = client(argv, PROMPT + text + "\n", tree, log, {**client_env(cfg), "GH_CONFIG_DIR": str(gh)}, WALL_S)
        rec["wall_s"] = round(clock() - began, 1)
        result = (adapter.results(log) or [{}])[-1]
        if result:
            rec.update(cost=adapter.cost(result), turns=int(result.get("num_turns") or 0), models=adapter.models(result))
        down = adapter.outage(log)
        if down or (result and not adapter.ran(result, model)) or (not result and code is not None):
            why = f"{down.kind}: {down.text}" if down else adapter.not_ran(result, model) if result else f"no result (exit {code})"
            _write(path, {**rec, "state": OPEN, "note": why[:300]})
            raise ReplayError(f"#{task['pr']} {model}: {why[:300]}; the attempt stays open: fix that and run again")
        _git(tree, "add", "--all")
        diff = _git(tree, "diff", "--cached", "--binary", task["base"])
        log.with_suffix(".patch").write_bytes(diff)
        got, out_of_tree = grade(repo, task, tree), reached_out(adapter, log, repo, task)
        ended = "wall" if code is None else "attempt cap" if adapter.capped(result) else ""
        rec.update(state=VOID if out_of_tree else PASSED if got.ok else FAILED, grade=got._asdict(), empty=not diff,
                   note=out_of_tree or (f"ended by the {ended}" if ended else ""))
        _write(path, rec)
        return rec
    finally:
        drop(tree.parent)


def arms(task: dict) -> Tuple[str, ...]:
    """The task's two models in the order they run: the first hexadecimal digit of its digest, even for Sonnet first."""
    even = int(hashlib.sha256(f"{SEED}:arms:{task['pr']}".encode()).hexdigest()[0], 16) % 2 == 0
    return MODELS if even else MODELS[::-1]


def pair(out: Path, pr: int) -> Dict[str, dict]:
    return {r["model"]: r for r in records(out) if r["pr"] == pr}


def run_all(cfg, repo: Path, out: Path, data: dict, given: Dict[int, str], say: Say, client: Client = run_client,
            check: Callable[[Path, dict], Tuple[Grade, Grade]] = controls) -> int:
    """Pairs in the registered order until WANT are whole, a task with no item text, failed controls here or a void attempt
    replaced by the next. No pair starts, or goes on, unless TOTAL_CAP has room for its attempts still to come."""
    whole = 0
    for task in data["tasks"]:
        if whole == WANT:
            break
        done = pair(out, task["pr"])
        if any(r["state"] == RUNNING for r in done.values()):
            raise ReplayError(f"#{task['pr']}: a run ended during an attempt, or one is still going: read its log, then set its state by hand")
        todo = [m for m in arms(task) if done.get(m, {}).get("state") not in OVER]
        if todo and not any(r["state"] == VOID for r in done.values()):
            why = "" if given.get(task["pr"]) else "no item text"
            why = why or ("" if done else bad_controls(*check(repo, task)))
            if why:
                say(f"#{task['pr']}: replaced, {why}")
                continue
            if spent(out) + ATTEMPT_ROOM * len(todo) > TOTAL_CAP:
                say(f"stopped: ${spent(out):.2f} spent, and {len(todo)} attempt(s) more could pass the ${TOTAL_CAP:.0f} cap")
                return 1
            for model in todo:
                rec = attempt(cfg, repo, out, task, model, given[task["pr"]], client)
                say(f"#{task['pr']} {model}: {rec['state']}, ${rec['cost']:.2f}, {rec['turns']} turns, {rec['wall_s']:.0f} s {rec['note']}".rstrip())
                if rec["state"] == VOID:
                    break
            done = pair(out, task["pr"])
        whole += {r["state"] for r in done.values()} <= {PASSED, FAILED} and len(done) == len(MODELS)
    score(out, data, say)
    return 0 if whole == WANT else 1


def score(out: Path, data: dict, say: Say) -> dict:
    """Passes, cost, turns and wall time per model over the whole pairs, and the registered reading of the gap."""
    pairs = [p for p in (pair(out, t["pr"]) for t in data["tasks"])
             if len(p) == len(MODELS) and {r["state"] for r in p.values()} <= {PASSED, FAILED}][:WANT]
    got = {}
    for model in MODELS:
        mine = [p[model] for p in pairs]
        got[model] = {"passed": sum(r["state"] == PASSED for r in mine), "cost": sum(r["cost"] for r in mine),
                      "turns": sum(r["turns"] for r in mine), "wall_s": sum(r["wall_s"] for r in mine)}
        say("{}: {passed} of {} passed, ${cost:.2f}, {turns} turns, {:.0f} min".format(model, len(mine), got[model]["wall_s"] / 60, **got[model]))
    gap = got["opus"]["passed"] - got["sonnet"]["passed"]
    if len(pairs) < WANT:
        line = f"undecided: {len(pairs)} of {WANT} pairs"
    elif max(g["passed"] for g in got.values()) < GAP:
        line = f"undecided: neither model passes {GAP}, so the tasks do not tell them apart"
    elif gap >= GAP:
        line = "Opus keeps fix rounds and small items"
    elif got["sonnet"]["cost"] > 0.7 * got["opus"]["cost"]:
        line = "no gap this pilot can show, and Sonnet does not cost 30% less: Opus keeps them"
    else:
        line = "no gap this pilot can show, and Sonnet costs at least 30% less: fix rounds and small items may go to Sonnet"
    say(f"gap (opus less sonnet) {gap:+d}; {line}; ${spent(out):.2f} spent in all")
    return {"pairs": len(pairs), "gap": gap, "reading": line, **got}


def dry_run(repo: Path, data: dict, given: Optional[Dict[int, str]], say: Say,
            check: Callable[[Path, dict], Tuple[Grade, Grade]] = controls) -> int:
    """The tasks as a run would take them, each with its controls run now and its item text's state; no model is called."""
    taken, checked = 0, together(lambda t: check(repo, t), data["tasks"][:WANT])
    for at, task in enumerate(data["tasks"]):
        if taken == WANT:
            break
        empty, merged = checked[at] if at < len(checked) else check(repo, task)
        why = bad_controls(empty, merged) or ("no item text" if given is not None and not given.get(task["pr"]) else "")
        taken += not why
        words = "item text not read here" if given is None else f"item text {len(given.get(task['pr'], ''))} characters"
        say(f"{'replaced' if why else f'{taken:2d}'} #{task['pr']} base {task['base'][:8]} {' '.join(task['tests'])}: "
            f"empty {'passes' if empty.ok else 'fails'} ({empty.failures} of {empty.ran}), merged {'passes' if merged.ok else 'fails'} "
            f"({merged.ran} ran); {words}; first {arms(task)[0]}{f'; {why}' if why else ''}")
    say(f"{taken} of {WANT} tasks; no model called; at most ${TOTAL_CAP:.0f} in a run, ${ATTEMPT_CAP:.0f} an attempt")
    return 0 if taken == WANT else 1


def frozen_texts(repo: Path, out: Path, data: dict, state: Path) -> Dict[int, str]:
    """The item texts as the run's first start read them, kept so a later start gives a model the same words."""
    path = out / "texts.json"
    if not path.exists():
        _write(path, {str(k): v for k, v in texts(repo, data, read_jobs(state)).items()})
    return {int(k): v for k, v in json.loads(path.read_text(encoding="utf-8")).items()}


def main(argv: Optional[List[str]] = None, say: Say = print) -> int:
    from tasks import dispatch_config
    from tasks.board import records_dir
    p = argparse.ArgumentParser(prog="python -m tasks.replay_pilot", description=__doc__)
    p.add_argument("action", choices=("pick", "dry-run", "run", "score"))
    p.add_argument("--project", help="the project whose job records hold the item texts; run needs it")
    p.add_argument("--out", help="the replay's own folder (default mcp_records/m94_replay)")
    a = p.parse_args(argv)
    out = (Path(a.out) if a.out else records_dir() / "m94_replay").resolve()
    try:
        if a.action == "pick":
            _write(TASKS, pick(ROOT, say))
            return 0
        data = load()
        if a.action == "score":
            score(out, data, say)
            return 0
        cfg = dispatch_config.load(a.project) if a.project else None
        if a.action == "dry-run":
            return dry_run(ROOT, data, texts(ROOT, data, read_jobs(cfg.state_dir)) if cfg else None, say)
        if cfg is None or not cfg.settings_flag:
            raise ReplayError("run takes --project, one whose dispatch block sets settings_flag")
        with dispatch_state.os_lock(out / "run.lock", 0, "another run of this replay is on"):
            return run_all(cfg, ROOT, out, data, frozen_texts(ROOT, out, data, cfg.state_dir), say)
    except (ReplayError, TimeoutError, dispatch_config.DispatchError, dispatch_env.EnvError, routes.RouteRefused, client_adapter.AdapterError) as exc:
        say(f"error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
