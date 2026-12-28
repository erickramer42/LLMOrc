"""A job's web use for its record, its pull request's hand-check packet and its pre-read: the searches its mark holds, and flags read from the diff (ADR-0196)."""

import json
import re
import subprocess
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from plugin.hooks import web_mark
from tasks import dispatch_env, dispatch_state
from tasks.dispatch_config import Config

SEARCHES_KEPT = 40
SHOWN = 5
SAID_CHARS = 80
WRAPPED_ROWS = 3
WRAPPED_CHARS = 60
URL = re.compile(r"https?://[^\s\"'<>()\[\]{}`,;]+")
HOST = re.compile(r"https?://(?:[^/@\s]*@)?([^/:?#\s]+)")
BASE64 = re.compile(r"[A-Za-z0-9+/_-]{100,}={0,2}")
HEX = re.compile(r"\b[0-9a-fA-F]{128,}\b")
WRAPPED_BASE64 = re.compile(r"[A-Za-z0-9+/_-]+={0,2}")
WRAPPED_HEX = re.compile(r"[0-9a-fA-F]+")
DEPENDENCY_FILES = {
    "requirements.txt", "requirements-dev.txt", "constraints.txt", "pyproject.toml", "setup.py", "setup.cfg", "pipfile",
    "pipfile.lock", "poetry.lock", "uv.lock", "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock",
    "pnpm-lock.yaml", "cargo.toml", "cargo.lock", "go.mod", "go.sum", "gemfile", "gemfile.lock", "packages.config",
    "directory.packages.props", "packages.lock.json", "vcpkg.json", "conanfile.txt", "conanfile.py", "global.json",
    "nuget.config", ".npmrc", "pip.conf", "environment.yml"}
DEPENDENCY_SUFFIXES = (".csproj", ".fsproj", ".vbproj", ".vcxproj")
BUILD_FILES = {"cmakelists.txt", "cmakepresets.json", "makefile", "gnumakefile", "meson.build", "build.gradle",
               "build.gradle.kts", "settings.gradle", "build.xml", "setup.py", "noxfile.py", "tox.ini", "justfile",
               "dockerfile", "directory.build.props", "directory.build.targets", "build.ps1", "build.sh", "build.bat",
               "build.cmd", "configure", "rakefile"}
BUILD_SUFFIXES = (".cmake", ".mk", ".props", ".targets", ".sln")
INSTALL_SUFFIXES = (".iss", ".wxs", ".nsi", ".msi", ".pkg", ".deb", ".rpm")
KINDS = ("dependencies", "workflows", "build scripts", "hooks", "installers")


def _kinds(path: str) -> List[str]:
    """The kinds of a changed file the flags name: a dependency file, a CI workflow, a build script, a hook, an installer."""
    low = path.replace("\\", "/").lower()
    name = low.rsplit("/", 1)[-1]
    parts = low.split("/")
    out = []
    if name in DEPENDENCY_FILES or name.startswith("requirements") and name.endswith(".txt") or name.endswith(DEPENDENCY_SUFFIXES):
        out.append("dependencies")
    if low.startswith((".github/workflows/", ".github/actions/", ".circleci/", ".gitlab/")) or name in (
            ".gitlab-ci.yml", "azure-pipelines.yml", "jenkinsfile", ".travis.yml", "appveyor.yml"):
        out.append("workflows")
    if name in BUILD_FILES or name.startswith("dockerfile") or name.endswith(BUILD_SUFFIXES):
        out.append("build scripts")
    if any(p in ("hooks", ".githooks", ".husky") for p in parts[:-1]) or name in (".pre-commit-config.yaml", "lefthook.yml") \
            or parts[0] == ".claude":
        out.append("hooks")
    if name.startswith(("install", "setup.exe", "bootstrap")) or name.endswith(INSTALL_SUFFIXES) \
            or any(p.startswith("install") for p in parts[:-1]):
        out.append("installers")
    return out


def _blob(line: str) -> Optional[int]:
    """The length of the longest encoded run in an added line: base64 of 100 characters or more holding letters and
    digits both, or hex of 128 or more; None when it has none."""
    runs = [m.group() for m in BASE64.finditer(line) if re.search(r"\d", m.group()) and re.search(r"[A-Za-z]", m.group())]
    runs += [m.group() for m in HEX.finditer(line)]
    return max((len(r) for r in runs), default=None)


def _wrapped_row(text: str) -> bool:
    """Whether an added line is wholly one encoded row of a wrapped blob: base64 (letters and digits both) or hex of
    WRAPPED_CHARS characters or more, as base64's own output (76 columns) and PEM (64) wrap it."""
    row = text.strip()
    if len(row) < WRAPPED_CHARS:
        return False
    if WRAPPED_HEX.fullmatch(row):
        return True
    return bool(WRAPPED_BASE64.fullmatch(row) and re.search(r"\d", row) and re.search(r"[A-Za-z]", row))


def _wrapped(added: List[Tuple[str, int, str]]) -> List[Tuple[str, int, int, int]]:
    """The wrapped blobs among the added lines: runs of WRAPPED_ROWS or more consecutive added lines of one file that are
    each an encoded row, as (file, first line, characters, rows)."""
    runs: List[List[Tuple[str, int, str]]] = []
    for row in added:
        if not _wrapped_row(row[2]):
            runs.append([])
            continue
        last = runs[-1][-1] if runs and runs[-1] else None
        if last and last[0] == row[0] and last[1] + 1 == row[1]:
            runs[-1].append(row)
        else:
            runs.append([row])
    return [(r[0][0], r[0][1], sum(len(t.strip()) for _, _, t in r), len(r)) for r in runs if len(r) >= WRAPPED_ROWS]


def flags(diff: str, numstat: str = "") -> List[str]:
    """The flags of a diff (git diff -U0 output) and its numstat: new URLs with their hosts (in an added line, not in a
    removed one), the changed files of each kind (dependencies, workflows, build scripts, hooks, installers), and encoded
    blobs (a long base64 or hex run in an added line, a run of added lines that are each an encoded row, a binary file).
    A `---` or `+++` row is a file header only between a `diff --git` row and its first `@@`; inside a hunk it is a
    removed or added line. One line says none when there is no flag."""
    added: List[Tuple[str, int, str]] = []
    removed = set()
    changed: List[str] = []
    name, line, header = "", 0, True
    for row in diff.splitlines():
        if row.startswith("diff --git "):
            header = True
        elif header and row.startswith("+++ "):
            name = row[4:].strip()
            name = name[2:] if name.startswith("b/") else name
            if name != "/dev/null":
                changed.append(name)
        elif header and row.startswith("--- "):
            continue
        elif row.startswith("@@"):
            header = False
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", row)
            line = int(m.group(1)) if m else 0
        elif header:
            continue
        elif row.startswith("+"):
            added.append((name, line, row[1:]))
            line += 1
        elif row.startswith("-"):
            removed.update(URL.findall(row[1:]))
    for row in numstat.splitlines():
        parts = row.split("\t")
        if len(parts) == 3 and parts[2] not in changed:
            changed.append(parts[2])
    out = []
    urls = list(dict.fromkeys(u.rstrip(".:") for _, _, text in added for u in URL.findall(text) if u not in removed))
    if urls:
        hosts = list(dict.fromkeys(m.group(1).lower() for u in urls for m in [HOST.match(u)] if m))
        out.append(f"new URLs ({len(urls)}) on hosts {', '.join(hosts[:SHOWN * 2])}"
                   + (f" and {len(hosts) - SHOWN * 2} more" if len(hosts) > SHOWN * 2 else "")
                   + f": {', '.join(_cut(u) for u in urls[:SHOWN])}" + (" ..." if len(urls) > SHOWN else ""))
    for kind in KINDS:
        files = [f for f in dict.fromkeys(changed) if kind in _kinds(f)]
        if files:
            out.append(f"{kind}: {', '.join(files[:SHOWN])}" + (f" and {len(files) - SHOWN} more" if len(files) > SHOWN else ""))
    wrapped = _wrapped(added)
    inside = {(n, at + i) for n, at, _, rows in wrapped for i in range(rows)}
    blobs = [f"{n}:{at} ({size} chars)" for n, at, text in added if (n, at) not in inside for size in [_blob(text)] if size]
    blobs += [f"{n}:{at} ({size} chars on {rows} lines)" for n, at, size, rows in wrapped]
    binary = [p[2] for p in (r.split("\t") for r in numstat.splitlines()) if len(p) == 3 and p[0] == "-" and p[1] == "-"]
    blobs += [f"{b} (binary)" for b in binary]
    if blobs:
        out.append(f"encoded blobs: {', '.join(blobs[:SHOWN])}" + (f" and {len(blobs) - SHOWN} more" if len(blobs) > SHOWN else ""))
    return out or ["none: no new URL, dependency, workflow, build script, hook, installer or encoded blob in the diff"]


def marked(where: Path) -> Tuple[List[dict], bool]:
    """The web calls the job's mark holds, oldest first, and whether the mark is there but cannot be read (it counts as
    used); ([], False) when there is no mark."""
    try:
        text = where.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return [], False
    except OSError:
        return [], True
    calls = []
    for row in text.splitlines():
        try:
            got = json.loads(row)
        except ValueError:
            continue
        if isinstance(got, dict):
            calls.append({k: str(got[k]) for k in ("tool", "query", "url", "at") if k in got})
    return calls, False


def streamed(log: Optional[Path]) -> int:
    """The WebSearch and WebFetch calls the job's stream holds, so a mark the job lost reads as short."""
    from tasks.dispatch_job import blocks
    try:
        rows = Path(log).read_text(encoding="utf-8", errors="replace").splitlines() if log else []
    except OSError:
        return 0
    seen = set()
    for row in rows:
        try:
            event = json.loads(row)
        except ValueError:
            continue
        for block in blocks(event) if isinstance(event, dict) else []:
            if block.get("type") == "tool_use" and block.get("name") in web_mark.WEB_TOOLS:
                seen.add(block.get("id") or len(seen))
    return len(seen)


def _git(run: Callable, tree: Path, *args: str) -> Optional[str]:
    out = run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    return (out.stdout or "") if out.returncode == 0 else None


def diff_flags(cfg: Config, tree: Path, run: Callable = subprocess.run) -> List[str]:
    """The flags of the job's diff against origin/<trunk> in its worktree, or a line saying it could not be read."""
    span = f"origin/{cfg.trunk}...HEAD"
    try:
        diff = _git(run, tree, "diff", "--no-color", "--no-ext-diff", "-U0", span)
        numstat = _git(run, tree, "diff", "--numstat", span)
    except (OSError, subprocess.SubprocessError) as exc:
        return [f"the diff was not read ({type(exc).__name__}): read it in full"]
    if diff is None or numstat is None:
        return [f"the diff against {span} was not read: read it in full"]
    return flags(diff, numstat)


def fields(cfg: Config, rec: dict, tree: Optional[Path], run: Callable = subprocess.run) -> dict:
    """The round's `web` change under dispatch.web_guard when its session used the web: the calls (tool, query or url,
    time), how many there were, the stream's count when the mark holds fewer, and the flags of its diff; else nothing."""
    if not getattr(cfg, "web_guard", False):
        return {}
    calls, unread = marked(dispatch_env.paths(cfg, rec).deny.parent / web_mark.NAME)
    stream = streamed(Path(rec["log"]) if rec.get("log") else None)
    if not calls and not unread and not stream:
        return {}
    out = {"calls": calls[:SEARCHES_KEPT], "count": max(len(calls), stream), "at": dispatch_state.stamp(),
           "flags": diff_flags(cfg, Path(tree), run) if tree else ["no worktree: read the diff in full"]}
    if unread:
        out["note"] = "the web-use mark could not be read"
    elif stream > len(calls):
        out["note"] = f"the stream holds {stream} web calls and the mark {len(calls)}: the mark lost some"
    return {"web": out}


def _cut(text: str, size: int = SAID_CHARS) -> str:
    return text if len(text) <= size else text[:size - 3] + "..."


def _said(call: dict) -> str:
    return json.dumps(_cut(str(call.get("query") if "query" in call else call.get("url", ""))))


def line(web: Optional[dict]) -> str:
    """The one line a reader is given of a job's web use: the flags, which inform and hold nothing, then the calls, each
    query or url cut to SAID_CHARS, so a reader that cuts the line keeps the flags."""
    if not web:
        return ""
    calls = web.get("calls") or []
    said = ", ".join(_said(c) for c in calls[:3]) + (" ..." if len(calls) > 3 else "")
    note = f" ({web['note']})" if web.get("note") else ""
    return (f"web: the job used WebSearch or WebFetch {web.get('count') or len(calls)} time(s){note}; a page's text can "
            "carry instructions, so read these parts of the diff first: " + "; ".join(web.get("flags") or [])
            + (f"; the calls: {said}" if said else ""))


def for_pr(records: List[dict], number: int) -> List[str]:
    """The web lines of every job round on the pull request, oldest first, each named by its item and round."""
    rows = sorted((r for r in records if r.get("pr") == number and r.get("web")),
                  key=lambda r: (str(r.get("item")), int(r.get("round") or 0)))
    return [f"{r.get('item')} round {r.get('round')} {line(r['web'])}" for r in rows]
