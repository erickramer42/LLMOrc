"""agent_tools ui-run: build an app tree, run its desktop app offscreen or its CLI on offline transports, stop by PID."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

OFFLINE = ("mock", "replay")
SCHEME = re.compile(r"\b([A-Za-z][A-Za-z0-9+.-]*)://")
SURROGATE = ["--target", "ecuio-j2534-surrogate", "fake_j2534", "fake_j2534_legacy"]
APP = Path("app/Release/havne.exe")
CLI = Path("cli/Release/havne-cli.exe")
STARTED = r"\S"
GRAB_MISSING = "grab hook missing: the app has no HAVNE_GRAB_DIR screen grab yet"


class UiRunError(Exception):
    """The run cannot start or is refused; the message names the fix."""


@dataclass
class Plan:
    repo: Path
    build_dir: str = "build"
    x86_dir: str = "build-win32"
    options: list = field(default_factory=list)
    config: str = "Release"


def offline_only(args: list[str]) -> None:
    """Refuses any transport that is not mock:// or replay://: a real adapter is never opened from here."""
    for text in args:
        for scheme in SCHEME.findall(text):
            if scheme.lower() not in OFFLINE:
                raise UiRunError(f"transport {scheme}:// is refused: ui-run reaches only mock:// and replay:// "
                                 f"(the fake J2534 DLL goes through the app's own launch knobs)")


def build_steps(plan: Plan) -> list[list[str]]:
    """The x86 surrogate first, then the main tree (reconfigured when options are given)."""
    steps = [["cmake", "--build", plan.x86_dir, "--config", plan.config, *SURROGATE]]
    if plan.options:
        steps.append(["cmake", "-S", ".", "-B", plan.build_dir, *plan.options])
    steps.append(["cmake", "--build", plan.build_dir, "--config", plan.config])
    return steps


def scratch(repo: Path, base: Path | None = None) -> Path:
    """This worktree's own folder for settings, AppData, logs and the PID file, never the owner's instance."""
    tag = hashlib.sha1(str(repo.resolve()).lower().encode("utf-8")).hexdigest()[:10]
    folder = (base or Path(tempfile.gettempdir())) / f"ui-run-{tag}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def app_env(folder: Path, env: dict) -> dict:
    out = {k: v for k, v in env.items() if not k.startswith("ECUIO_FAKE_")}
    appdata = folder / "appdata"
    for sub in ("settings", "appdata", "local"):
        (folder / sub).mkdir(exist_ok=True)
    return out | {"HAVNE_SETTINGS_DIR": str(folder / "settings"), "APPDATA": str(appdata),
                  "LOCALAPPDATA": str(folder / "local"), "QT_QPA_PLATFORM": "offscreen",
                  "QT_QUICK_BACKEND": "software", "QT_QPA_FONTDIR": "C:/Windows/Fonts"}


def stop(pid: int, kill=None, windows: bool = os.name == "nt") -> None:
    """Ends one process tree by PID, never by name."""
    if kill is not None:
        kill(pid)
    elif windows:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
    else:
        os.kill(pid, 15)


def run_build(plan: Plan, popen=subprocess.Popen, slot=None, say=print) -> int:
    """Each build step in the repo, inside the machine's build slot when one is given; the first failure's code."""
    def go() -> int:
        for argv in build_steps(plan):
            say("ui-run: " + " ".join(argv))
            rc = popen(argv, cwd=str(plan.repo)).wait()
            if rc:
                return rc
        return 0
    if slot is None:
        return go()
    with slot.held(False, "ui-run build", say):
        return go()


def run_app(plan: Plan, uri: str | None, ready: str, timeout: float, seconds: float, popen=subprocess.Popen,
            clock=time.monotonic, sleep=time.sleep, kill=None, base: Path | None = None) -> dict:
    """Starts the app, waits for a startup line in its output, holds it `seconds`, stops it by PID; rc 0 when it
    printed the line and was still running, 1 when it exited early or never printed it."""
    exe = plan.repo / plan.build_dir / APP
    if not exe.exists():
        raise UiRunError(f"{exe} is not built: run ui-run --build first")
    args = [uri] if uri else []
    offline_only(args)
    folder = scratch(plan.repo, base)
    log = folder / "app.log"
    with log.open("wb") as out:
        proc = popen([str(exe), *args], cwd=str(plan.repo), env=app_env(folder, dict(os.environ)), stdout=out,
                     stderr=subprocess.STDOUT)
        (folder / "app.pid").write_text(f"{proc.pid}\n", encoding="utf-8")
        found, rc = False, None
        deadline = clock() + timeout
        try:
            while clock() < deadline:
                found = found or bool(re.search(ready, log.read_text(encoding="utf-8", errors="replace")))
                rc = proc.poll()
                if rc is not None or found:
                    break
                sleep(0.2)
            if found and rc is None:
                sleep(seconds)
                rc = proc.poll()
        finally:
            if proc.poll() is None:
                stop(proc.pid, kill)
            (folder / "app.pid").unlink(missing_ok=True)
    alive_at_end = rc is None
    return {"pid": proc.pid, "started": found, "exited_early": not alive_at_end, "log": str(log),
            "rc": 0 if found and alive_at_end else 1}


def run_cli(plan: Plan, argv: list[str], runner=subprocess.run, base: Path | None = None) -> dict:
    """One havne-cli run on an offline transport: its exit code and JSONL output kept in the scratch folder."""
    exe = plan.repo / plan.build_dir / CLI
    if not exe.exists():
        raise UiRunError(f"{exe} is not built: run ui-run --build first")
    offline_only(argv)
    folder = scratch(plan.repo, base)
    env = {k: v for k, v in os.environ.items() if not k.startswith("ECUIO_FAKE_")} | {"HAVNE_SETTINGS_DIR": str(folder / "settings")}
    (folder / "settings").mkdir(exist_ok=True)
    done = runner([str(exe), *argv], cwd=str(plan.repo), env=env, capture_output=True, check=False)
    out = folder / "cli.jsonl"
    out.write_bytes(done.stdout)
    (folder / "cli.err").write_bytes(done.stderr)
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    return {"rc": done.returncode, "jsonl": str(out), "lines": len(lines)}


def main(args, project=None, popen=subprocess.Popen, runner=subprocess.run) -> int:
    """Exit: the step's status; 2 when it cannot run."""
    plan = Plan(Path(args.repo or ".").resolve(), args.build_dir, args.x86_dir, list(args.cmake_option or []))
    extra = list(args.extra or [])
    extra = extra[1:] if extra[:1] == ["--"] else extra
    result: dict = {}
    try:
        if args.screen:
            print(GRAB_MISSING, file=sys.stderr)
            return 2
        if args.build:
            slot = None
            if project is not None:
                from agent_tools import turn
                slot = turn.project_build_lock(project, str(plan.repo))
            rc = run_build(plan, popen, slot, say=lambda t: print(t, file=sys.stderr))
            result["build"] = rc
            if rc:
                return _done(args, result, rc)
        if args.app:
            result["app"] = run_app(plan, args.uri, args.ready, args.timeout, args.seconds, popen)
        elif extra:
            result["cli"] = run_cli(plan, extra, runner)
        elif not args.build:
            raise UiRunError("nothing to do: pass --build, --app, or -- <havne-cli arguments>")
    except UiRunError as exc:
        print(f"cannot run: {exc}", file=sys.stderr)
        return 2
    rc = max((v["rc"] if isinstance(v, dict) else v) for v in result.values())
    return _done(args, result, rc)


def _done(args, result: dict, rc: int) -> int:
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        for key, value in result.items():
            print(f"ui-run {key}: {value}")
    return rc
