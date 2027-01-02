"""What a run_in job's clone is given for its arms (ADR-0184): dispatch.multi_read's one-call `where` command and single-reads hint, and dispatch.light_start's settings, written into the clone after each prepare through `llmorc-job inside`, with no secret, mount or network added."""

import ast
import base64
import json
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List

from tasks import dispatch_iso, dispatch_light, dispatch_multi_read, job_guard

FOLDER = ".git/llmorc/aids"
TOOLS = f"{FOLDER}/tools"
SETTINGS = f"{FOLDER}/settings.json"
REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("agent_tools", "llmorch", "plugin", "tasks")
WHERE = "agent_tools.where_cli"
HINT = "plugin.hooks.single_reads"
END = "LLMORC_AIDS"
WRITE_S = 120
MAIN = ('"""The clone\'s agent_tools, which answers `where` alone (tasks/dispatch_clone_aids.py)."""\n\n'
        "import sys\nfrom pathlib import Path\n\n"
        "_PACKAGE = Path(__file__).resolve().parent\n"
        "sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _PACKAGE]\n"
        "sys.path.insert(0, str(_PACKAGE.parent))\n\n"
        "from agent_tools import where_cli  # noqa: E402\n\n"
        "sys.exit(where_cli.main())\n")


def root(cfg, tree: Path) -> str:
    """The clone's top as its client sees it: the container's work folder, or the clone's path in the distro."""
    return dispatch_iso.WORK if cfg.run_in.mode == "docker" else dispatch_iso.clone_dir(cfg.run_in, tree)


def tools(cfg, tree: Path) -> str:
    """The folder the brief names for the one-call command: `python <it>/agent_tools where ...`."""
    return f"{root(cfg, tree)}/{TOOLS}"


def _module_file(name: str, base: Path) -> str:
    rel = Path(*name.split("."))
    for path in (rel.with_suffix(".py"), rel / "__init__.py"):
        if (base / path).is_file():
            return path.as_posix()
    return ""


def closure(*names: str, base: Path = REPO_ROOT) -> List[str]:
    """The repository files the modules import, theirs and their packages', read by their import statements: what a copy
    of them needs to run with nothing else of the runner's code beside it."""
    seen: Dict[str, None] = {}
    todo = list(names)
    while todo:
        name = todo.pop()
        if name.split(".")[0] not in PACKAGES:
            continue
        parts = name.split(".")
        todo += [".".join(parts[:i]) for i in range(1, len(parts))]
        path = _module_file(name, base)
        if not path or path in seen:
            continue
        seen[path] = None
        for node in ast.walk(ast.parse((base / path).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                todo += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                todo += [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
    return sorted(seen)


def hint_hook(cfg, tree: Path) -> dict:
    """The clone's client's PostToolUse hook: the single-reads hint from the copy in the clone, as the host's job hook runs it."""
    script = f"{tools(cfg, tree)}/plugin/hooks/single_reads.py"
    return {"hooks": [{"type": "command", "command": f"python3 {shlex.quote(script)} --project {shlex.quote(cfg.project)}"}]}


def files(cfg, rec: dict, tree: Path, base: Path = REPO_ROOT) -> Dict[str, str]:
    """The files the clone gets, by path under FOLDER, for the job's arms: an armed multi_read job the `where` command's
    modules, the hint hook's and MAIN as the copy's agent_tools/__main__.py, and a settings file holding the hint's switch
    and hook; a light job that file with dispatch_light.SETTINGS. None for a job armed for neither."""
    multi, light = bool(rec.get(dispatch_multi_read.FIELD)), bool(rec.get(dispatch_light.FIELD))
    out: Dict[str, str] = {}
    settings: dict = dict(dispatch_light.settings(light))
    if multi:
        for path in closure(WHERE, HINT, base=base):
            out[f"tools/{path}"] = (base / path).read_text(encoding="utf-8")
        out["tools/agent_tools/__main__.py"] = MAIN
        settings["env"] = {job_guard.MULTI_READ_ENV: "1"}
        settings["hooks"] = {"PostToolUse": [hint_hook(cfg, tree)]}
    if settings:
        out["settings.json"] = json.dumps(settings, indent=2)
    return out


def script(found: Dict[str, str]) -> str:
    """The shell text `llmorc-job inside` runs in the clone: FOLDER made anew, each file written by the clone's python3
    from the one base64 JSON payload the text holds, so the shell reads no file's text."""
    payload = base64.encodebytes(json.dumps(found).encode("utf-8")).decode("ascii")
    unpack = ("import base64, json, pathlib, sys\n"
              "top = pathlib.Path(sys.argv[1])\n"
              "kept = top / 'payload'\n"
              "for rel, text in json.loads(base64.b64decode(kept.read_text(encoding='ascii'))).items():\n"
              "    path = top / rel\n"
              "    path.parent.mkdir(parents=True, exist_ok=True)\n"
              "    path.write_text(text, encoding='utf-8')\n"
              "kept.unlink()\n")
    return (f"set -eu\nrm -rf {FOLDER}\nmkdir -p {FOLDER}\ncat > {FOLDER}/payload <<'{END}'\n{payload}{END}\n"
            f"python3 - {FOLDER} <<'{END}_PY'\n{unpack}{END}_PY\n")


def write(cfg, rec: dict, tree: Path, clone: str, name: str, env: dict, run: Callable = subprocess.run) -> List[str]:
    """The job's aids written into its prepared clone; the client's extra arguments, the settings flag and the clone's
    settings file, when that file was written; none for a job with no aid, or when the write failed, which is said on
    stderr and starts the job without them (they are optional, as on the host)."""
    found = files(cfg, rec, tree)
    if not found:
        return []
    argv = dispatch_iso.entry(cfg.run_in, clone, f"{name}-aids", "inside", str(WRITE_S), interactive=True)
    try:
        out = dispatch_iso._call(argv, env, run, WRITE_S + 20, script(found).encode("utf-8"))
        why = "" if out.returncode == 0 else f"exit {out.returncode}: {dispatch_iso.said(out, 200)}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        why = str(exc)
    if why:
        print(f"dispatch: the job's aids were not written into {clone}: {why}", file=sys.stderr)
        return []
    return [cfg.settings_flag, f"{root(cfg, tree)}/{SETTINGS}"] if "settings.json" in found else []
