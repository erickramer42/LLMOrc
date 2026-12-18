"""PostToolUse hook: the same check failing premise_after times on one branch prints one short block that says to test the premise (ADR-0151)."""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402
from tasks import pipe_inbox  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402

LIMIT = 1000
KEEP = 6
FILES = 40
RUN_HEAD = re.compile(r"^run: (?:exit (\d+)|killed at the [\d.]+ s timeout) after [\d.]+ s: (.+)$", re.M)
CI_LINE = re.compile(r"^CI (\S+) (\S+)@[0-9a-f]{7,40}: (green|red)\b(.*)$", re.M)
RESULT_FLAG = re.compile(r"--result(?:=|\s+)(\"[^\"]+\"|'[^']+'|\S+)")
FAILING = re.compile(r"(?:FAIL|ERROR|FAILED|Failed)\s+[^\s(]")
Try = Dict[str, object]


def texts(data: dict) -> str:
    found = [common.text(data.get("error"))]
    response = data.get("tool_response")
    if isinstance(response, str):
        found.append(response)
    elif isinstance(response, dict):
        found += [common.text(response.get(k)) for k in ("stdout", "stderr", "output", "error")]
    return "\n".join(t for t in found if t)


def signature(line: str) -> str:
    return re.sub(r"[0-9a-f]{7,}|\d+", "#", line)[:120]


def run_outcome(text: str) -> Optional[Tuple[str, str, bool]]:
    """The check (argv), its first failing digest line and whether it failed, from `agent_tools run`'s head line."""
    head = RUN_HEAD.search(text)
    if head is None:
        return None
    ok = head.group(1) == "0"
    body = [ln for ln in text[head.end():].splitlines()[1:] if ln.strip() and not ln.startswith("log:")]
    at = next((i for i, ln in enumerate(body) if FAILING.match(ln)), 0)
    detail = body[at + 1:at + 2] if body[at + 1:at + 2] and body[at + 1][:1] == " " else []
    return "run " + head.group(2).strip(), " ".join(ln.strip() for ln in body[at:at + 1] + detail), not ok


def result_outcome(command: str, cwd: str) -> Optional[Tuple[str, str, bool, str]]:
    """The turn result file's check, its failing step, whether it failed and the file's stamp."""
    flag = RESULT_FLAG.search(command) if re.search(r"\bturn\b", command) else None
    if flag is None:
        return None
    path = Path(os.path.expandvars(flag.group(1).strip("\"'")))
    path = path if path.is_absolute() else Path(cwd) / path
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        stamp = f"{path}:{path.stat().st_mtime_ns}"
    except OSError:
        return None
    fields = [ln.split("=", 1) for ln in lines if "=" in ln]
    mode = next((v for k, v in fields if k == "mode"), "")
    steps = [v for k, v in fields if k == "step"]
    bad = next((s for s in steps if not s.endswith(" rc=0")), "")
    failed = any(k == "status" and v == "fail" for k, v in fields)
    return f"turn {mode}", bad, failed, stamp


def git(cwd: str, *args: str) -> str:
    try:
        done = subprocess.run(["git", "--no-optional-locks", "-C", cwd, *args], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""


def branch_of(cwd: str) -> str:
    where = pipe_inbox.git_dir(Path(cwd))
    try:
        head = (where / "HEAD").read_text(encoding="utf-8").strip() if where else ""
    except OSError:
        return "detached"
    return head.removeprefix("ref: refs/heads/") if head.startswith("ref: refs/heads/") else "detached"


def fingerprint(cwd: str) -> Tuple[str, Dict[str, str]]:
    """The checkout's HEAD and a short hash of each changed or untracked file."""
    names = set(git(cwd, "diff", "HEAD", "--name-only").splitlines()) | set(
        git(cwd, "ls-files", "-o", "--exclude-standard").splitlines())
    files = {}
    for name in sorted(names)[:FILES]:
        try:
            files[name] = hashlib.sha1((Path(cwd) / name).read_bytes()).hexdigest()[:8]
        except OSError:
            files[name] = "gone"
    return git(cwd, "rev-parse", "HEAD"), files


def between(cwd: str, a: Try, b: Try) -> str:
    if a["head"] == b["head"] and a["files"] == b["files"]:
        return "nothing changed"
    old, new = a["files"], b["files"]
    names = {n for n in set(old) | set(new) if old.get(n) != new.get(n)}
    if a["head"] != b["head"] and a["head"] and b["head"]:
        names |= set(git(cwd, "diff", "--name-only", str(a["head"]), str(b["head"])).splitlines())
    shown = [n[-40:] for n in sorted(names)[:3]]
    return "changed " + (", ".join(shown) + (f" +{len(names) - 3}" if len(names) > 3 else "") if shown else "code")


def stamp(at: float) -> str:
    return time.strftime("%H:%M", time.localtime(at))


def block(cwd: str, branch: str, check: str, count: int, tries: List[Try]) -> str:
    """The premise block, its rows narrowed until it is within LIMIT bytes."""
    shown = tries[-4:]
    for width in (90, 60, 40, 20):
        rows = [f"{stamp(float(t['at']))} {str(t['head'])[:7]} {str(t['line'])[:width]}" for t in shown]
        steps = [f"{i + 1}>{i + 2} {between(cwd, shown[i], shown[i + 1])}" for i in range(len(shown) - 1)]
        out = [f"test the premise: {check[:70]} failed {count} times on {branch[:40]}, no pass between.", *rows,
               "Between tries: " + "; ".join(steps) if steps else "",
               "Stop retrying. Write down what you assume about this check, test that assumption alone "
               "(the input, the expected value, the tool), then change code."]
        text = "\n".join(line for line in out if line)
        if len(text.encode("utf-8")) <= LIMIT:
            return text
    return text


def record(state: dict, check: str, sig: str, failed: bool, entry: Try, ident: str) -> int:
    """Updates the branch's history; the failing streak of this check, 0 when it passed or was seen."""
    if ident in state["seen"]:
        return 0
    state["seen"] = (state["seen"] + [ident])[-10:]
    if not failed:
        state["checks"].pop(check, None)
        return 0
    old = state["checks"].get(check)
    if old and old["sig"] == sig:
        old["count"] += 1
        old["tries"] = (old["tries"] + [entry])[-KEEP:]
    else:
        state["checks"][check] = {"sig": sig, "count": 1, "tries": [entry]}
    return state["checks"][check]["count"]


def load_state(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(state.get("checks"), dict) and isinstance(state.get("seen"), list):
            return state
    except (OSError, ValueError, AttributeError):
        pass
    return {"checks": {}, "seen": []}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(state), encoding="utf-8")
    os.replace(part, path)


def events(data: dict, cwd: str) -> List[Tuple[str, str, bool, str, str]]:
    """Each (check, failing line, failed, id, branch override) the call's command and output show."""
    command = common.text(common.tool_input(data).get("command"))
    text = texts(data)
    found = []
    turned = result_outcome(command, cwd)
    if turned:
        found.append((turned[0], turned[1], turned[2], turned[3], ""))
    ran = run_outcome(text)
    if ran:
        found.append((ran[0], ran[1], ran[2], common.text(data.get("tool_use_id")) or str(time.time_ns()), ""))
    for ids, branch, verdict, rest in CI_LINE.findall(text):
        culprit = rest.rsplit(": ", 1)[-1].strip() if verdict == "red" else ""
        found.append((f"ci {branch}", culprit, verdict == "red", f"ci {ids}:{verdict}", branch))
    return found


def main(argv=None, home: Optional[Path] = None, now: Optional[float] = None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    if common.text(data.get("tool_name")) not in ("Bash", "PowerShell"):
        return 0
    cwd = common.text(data.get("cwd")) or os.getcwd()
    found = events(data, cwd)
    if not found:
        return 0
    try:
        rule = common.load(ns)
    except ProjectError as exc:
        print(f"premise_loop: {exc}", file=sys.stderr)
        return 0
    here = branch_of(cwd)
    head, files = fingerprint(cwd) if any(f[2] for f in found) else ("", {})
    folder = (home or Path.home()) / ".claude" / f"{ns.project}-premise"
    spoke = []
    for check, line, failed, ident, named in found:
        branch = named or here
        path = folder / pipe_inbox.inbox_name(branch)
        state = load_state(path)
        entry = {"at": time.time() if now is None else now, "head": head, "files": files, "line": line}
        count = record(state, check, signature(line), failed, entry, ident)
        save_state(path, state)
        if count >= rule.premise_after and count % rule.premise_after == 0:
            spoke.append(block(cwd, branch, check, count, state["checks"][check]["tries"]))
    if spoke:
        print("\n".join(spoke), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
