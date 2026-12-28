"""Named-screen grabs for ui-run: the grab contract, the artifact path per revision, and the precheck result for UI changes."""

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable, List, Optional

from agent_tools import ui_copy, ui_run

NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
SHAPE = "screens is a non-empty list of {name, paths: [globs], optional uri: a mock:// or replay:// URI}, names unique"
REV_CHARS = 12
SIZE_VAR = "HAVNE_GRAB_SIZE"
SIZE = re.compile(r"^[1-9][0-9]{0,4}x[1-9][0-9]{0,4}$")


def problem(screens) -> str:
    """Why a precheck.screens value cannot be used, or an empty string."""
    if not isinstance(screens, list) or not screens:
        return SHAPE
    names = set()
    for item in screens:
        ok = (isinstance(item, dict) and {"name", "paths"} <= set(item) <= {"name", "paths", "uri"}
              and isinstance(item["name"], str) and bool(NAME.match(item["name"])) and isinstance(item["paths"], list)
              and bool(item["paths"]) and all(isinstance(g, str) and g.strip() for g in item["paths"])
              and isinstance(item.get("uri", ""), str))
        if not ok or item["name"] in names:
            return SHAPE
        try:
            ui_run.offline_only([item.get("uri", "")])
        except ui_run.UiRunError as exc:
            return f"{SHAPE}: {exc}"
        names.add(item["name"])
    return ""


def artifact(folder: Path, rev: str, name: str, size: str = "") -> Path:
    """Where the grab of one screen at one revision lives under the worktree's scratch folder; a grab at a set
    HAVNE_GRAB_SIZE goes in a folder of that size below it, so grabs at two sizes keep two files."""
    at = folder / "screens" / rev[:REV_CHARS]
    return (at / size if size else at) / f"{name}.png"


def grab_size(env: dict) -> str:
    """HAVNE_GRAB_SIZE from the environment, checked (<width>x<height>); empty when it is unset or empty."""
    size = env.get(SIZE_VAR, "")
    if size and not SIZE.match(size):
        raise ui_run.UiRunError(f"{SIZE_VAR}={size!r} is refused: <width>x<height> in pixels, such as 412x915")
    return size


def touched(screens: List[dict], changed: List[str]) -> List[dict]:
    """The screens whose path globs match a changed file."""
    return [s for s in screens if any(ui_copy.glob_re(g).match(p) for g in s["paths"] for p in changed)]


def command(repo: str, screen: dict) -> str:
    uri = f" --uri {screen['uri']}" if screen.get("uri") else ""
    return f"python -m agent_tools ui-run --repo {repo} --screen {screen['name']}{uri}"


def check(repo: str, head: str, screens: Optional[List[dict]], changed: List[str], make: Callable,
          base: Optional[Path] = None) -> List[object]:
    """One result for the changed UI files: pass when every screen they touch has a grab at this head, else a warning
    naming the command that makes it; nothing when the range touches no screen's files."""
    hit = touched(screens or [], changed)
    if not hit:
        return []
    folder = ui_run.scratch_path(Path(repo), base)
    missing = [s for s in hit if not artifact(folder, head, s["name"]).is_file()]
    found = [f"{s['name']}: {artifact(folder, head, s['name'])}" for s in hit if s not in missing]
    if not missing:
        return [make("ui-screens", "pass", found)]
    fix = [f"no grab at {head[:REV_CHARS]} for {s['name']}: {command(repo, s)}" for s in missing]
    return [make("ui-screens", "warn", found + fix)]


def run_screen(plan: "ui_run.Plan", name: str, rev: str, uri: Optional[str], timeout: float, popen=subprocess.Popen,
               clock=time.monotonic, sleep=time.sleep, kill=None, base: Optional[Path] = None,
               environ: Optional[dict] = None) -> dict:
    """Starts the app offscreen with HAVNE_GRAB_DIR and HAVNE_GRAB_SCREEN set, waits for the screen's PNG to appear
    (the app's grab hook writes it), then stops the app by PID; rc 0 with the PNG's path, else 1."""
    if not NAME.match(name):
        raise ui_run.UiRunError(f"screen name {name!r} is refused: a letter, then letters, digits, - or _")
    environ = dict(os.environ) if environ is None else environ
    size = grab_size(environ)
    exe = plan.repo / plan.build_dir / ui_run.APP
    if not exe.exists():
        raise ui_run.UiRunError(f"{exe} is not built: run ui-run --build first")
    args = [uri] if uri else []
    ui_run.offline_only(args)
    plugins = ui_run.plugin_path(plan, environ)
    folder = ui_run.scratch(plan.repo, base)
    png = artifact(folder, rev, name, size)
    png.parent.mkdir(parents=True, exist_ok=True)
    png.unlink(missing_ok=True)
    env = ui_run.app_env(folder, environ, plugins) | {"HAVNE_GRAB_DIR": str(png.parent), "HAVNE_GRAB_SCREEN": name}
    log = folder / (f"screen-{name}-{size}.log" if size else f"screen-{name}.log")
    with log.open("wb") as out:
        proc = popen([str(exe), *args], cwd=str(plan.repo), env=env, stdout=out, stderr=subprocess.STDOUT)
        (folder / "app.pid").write_text(f"{proc.pid}\n", encoding="utf-8")
        deadline = clock() + timeout
        try:
            while clock() < deadline and not (png.is_file() and png.stat().st_size) and proc.poll() is None:
                sleep(0.2)
        finally:
            if proc.poll() is None:
                ui_run.stop(proc.pid, kill)
            (folder / "app.pid").unlink(missing_ok=True)
    got = png.is_file() and png.stat().st_size > 0
    return {"screen": name, "png": str(png) if got else "", "log": str(log), "rc": 0 if got else 1,
            **({} if got else {"why": ui_run.GRAB_MISSING})}
