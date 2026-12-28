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
OFFSCREEN = "qoffscreen.dll"
CLI = Path("cli/Release/havne-cli.exe")
GRAB_MISSING = ("no screen file appeared: the app must write HAVNE_GRAB_DIR/<HAVNE_GRAB_SCREEN>.png for the "
                "named screen (its grab hook is missing or the screen name is unknown to it)")


class UiRunError(Exception):
    """The run cannot start or is refused; the message names the fix."""


@dataclass
class Plan:
    repo: Path
    build_dir: str = "build"
    x86_dir: str = "build-win32"
    options: list = field(default_factory=list)
    config: str = "Release"
    envs: dict = field(default_factory=dict)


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


def scratch_path(repo: Path, base: Path | None = None) -> Path:
    tag = hashlib.sha1(str(repo.resolve()).lower().encode("utf-8")).hexdigest()[:10]
    return (base or Path(tempfile.gettempdir())) / f"ui-run-{tag}"


def scratch(repo: Path, base: Path | None = None) -> Path:
    """This worktree's own folder for settings, AppData, logs, screen grabs and the PID file, never the owner's instance."""
    folder = scratch_path(repo, base)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def plugin_path(plan: Plan, env: dict) -> str | None:
    """The folder holding qoffscreen.dll when the build does not ship it (None when it does): the environment's own
    QT_QPA_PLATFORM_PLUGIN_PATH, else the Qt kit the build tree's CMakeCache names. Without the plugin the app
    opens a fatal-error dialog on the desktop, so a run without one is refused."""
    have = plan.repo / plan.build_dir / APP.parent / "platforms" / OFFSCREEN
    if have.exists():
        return None
    cache = plan.repo / plan.build_dir / "CMakeCache.txt"
    text = cache.read_text(encoding="utf-8", errors="replace") if cache.exists() else ""
    kit = re.search(r"^Qt6_DIR:\w+=(.+)$", text, re.MULTILINE)
    options = [env.get("QT_QPA_PLATFORM_PLUGIN_PATH", "")] + ([str(Path(kit.group(1)).parents[2] / "plugins" / "platforms")] if kit else [])
    for folder in options:
        if folder and (Path(folder) / OFFSCREEN).exists():
            return folder
    raise UiRunError(f"no {OFFSCREEN} beside the app or in its Qt kit: set QT_QPA_PLATFORM_PLUGIN_PATH to a Qt "
                     f"platforms folder that has it (without it the app opens an error dialog on the desktop)")


def font_dir(env: dict, windows: bool = os.name == "nt") -> dict:
    """QT_QPA_FONTDIR from the environment when it is set, else the Windows fonts folder on Windows; off Windows Qt reads fontconfig, so none."""
    if env.get("QT_QPA_FONTDIR"):
        return {"QT_QPA_FONTDIR": env["QT_QPA_FONTDIR"]}
    return {"QT_QPA_FONTDIR": "C:/Windows/Fonts"} if windows else {}


def app_env(folder: Path, env: dict, plugins: str | None = None) -> dict:
    out = {k: v for k, v in env.items() if not k.startswith("ECUIO_FAKE_")}
    appdata = folder / "appdata"
    for sub in ("settings", "appdata", "local"):
        (folder / sub).mkdir(exist_ok=True)
    extra = {"QT_QPA_PLATFORM_PLUGIN_PATH": plugins} if plugins else {}
    return out | extra | {"HAVNE_SETTINGS_DIR": str(folder / "settings"), "APPDATA": str(appdata),
                  "LOCALAPPDATA": str(folder / "local"), "QT_QPA_PLATFORM": "offscreen",
                  "QT_QUICK_BACKEND": "software"} | font_dir(env)


def stop(pid: int, kill=None, windows: bool = os.name == "nt") -> None:
    """Ends one process tree by PID, never by name."""
    if kill is not None:
        kill(pid)
    elif windows:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
    else:
        os.kill(pid, 15)


def step_tree(argv: list[str]) -> str:
    """The build folder a build step works in: the one after --build or -B."""
    flag = "--build" if "--build" in argv else "-B"
    return argv[argv.index(flag) + 1]


def run_build(plan: Plan, popen=subprocess.Popen, slot=None, say=print, run=subprocess.run, which=None,
              windows: bool = os.name == "nt", base: dict | None = None, bash=None, block=None) -> int:
    """Each build step in the repo, inside the machine's build slot when one is given; the first failure's code. A tree
    the project gives an environment command (plan.envs) configures and builds in that command's environment alone."""
    from agent_tools import ui_build_env

    def go() -> int:
        envs: dict = {}
        for argv in build_steps(plan):
            tree = step_tree(argv)
            if tree not in envs:
                envs[tree] = ui_build_env.tree_env(plan, tree, dict(os.environ) if base is None else base, run,
                                                   which, windows, bash, block)
                command = ui_build_env.command_for(plan, tree)
                if envs[tree] is not None:
                    say(f"ui-run: {tree} builds in the environment {' '.join(command)} prints")
                elif windows and plan.envs and not command:
                    say(f"ui-run: {tree} has no ui_run.env command (set for {', '.join(sorted(plan.envs))}); it builds "
                        "in the caller's environment")
            say("ui-run: " + " ".join(argv))
            extra = {} if envs[tree] is None else {"env": envs[tree]}
            rc = popen(argv, cwd=str(plan.repo), **extra).wait()
            if rc:
                return rc
        return 0
    if slot is None:
        return go()
    with slot.held(False, "ui-run build", say):
        return go()


def visible_windows(pid: int) -> int:
    """How many visible top-level windows the process owns (0 off Windows: nothing to count)."""
    if os.name != "nt":
        return 0
    import ctypes
    from ctypes import wintypes
    user32, count = ctypes.windll.user32, [0]

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        count[0] += owner.value == pid and bool(user32.IsWindowVisible(hwnd))
        return True

    user32.EnumWindows(each, 0)
    return count[0]


def run_app(plan: Plan, uri: str | None, ready: str | None, timeout: float, seconds: float, popen=subprocess.Popen,
            clock=time.monotonic, sleep=time.sleep, kill=None, base: Path | None = None,
            windows=visible_windows) -> dict:
    """Starts the app and holds it `seconds` once it is up (its output matches `ready`, or with no `ready` once it
    has run that long), then stops it by PID; rc 0 when it was up, still running and showed no window, else 1."""
    exe = plan.repo / plan.build_dir / APP
    if not exe.exists():
        raise UiRunError(f"{exe} is not built: run ui-run --build first")
    args = [uri] if uri else []
    offline_only(args)
    plugins = plugin_path(plan, dict(os.environ))
    folder = scratch(plan.repo, base)
    log = folder / "app.log"
    with log.open("wb") as out:
        proc = popen([str(exe), *args], cwd=str(plan.repo), env=app_env(folder, dict(os.environ), plugins), stdout=out,
                     stderr=subprocess.STDOUT)
        (folder / "app.pid").write_text(f"{proc.pid}\n", encoding="utf-8")
        found, rc, shown = False, None, 0
        deadline = clock() + timeout
        try:
            while clock() < deadline:
                found = found or bool(ready and re.search(ready, log.read_text(encoding="utf-8", errors="replace")))
                rc = proc.poll()
                if rc is not None or found or ready is None:
                    break
                sleep(0.2)
            if rc is None:
                sleep(seconds)
                shown = windows(proc.pid)
                rc = proc.poll()
                found = found or ready is None
        finally:
            if proc.poll() is None:
                stop(proc.pid, kill)
            (folder / "app.pid").unlink(missing_ok=True)
    alive_at_end = rc is None
    return {"pid": proc.pid, "started": found, "exited_early": not alive_at_end, "windows": shown,
            "log": str(log), "rc": 0 if found and alive_at_end and not shown else 1}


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


def main(args, project=None, popen=subprocess.Popen, runner=subprocess.run, envs: dict | None = None) -> int:
    """Exit: the step's status; 2 when it cannot run. `envs` maps a build folder to its environment command."""
    plan = Plan(Path(args.repo or ".").resolve(), args.build_dir, args.x86_dir, list(args.cmake_option or []),
                envs=dict(envs or {}))
    extra = list(args.extra or [])
    extra = extra[1:] if extra[:1] == ["--"] else extra
    result: dict = {}
    try:
        if args.build:
            slot = None
            if project is not None:
                from agent_tools import turn
                slot = turn.project_build_lock(project, str(plan.repo))
            rc = run_build(plan, popen, slot, say=lambda t: print(t, file=sys.stderr))
            result["build"] = rc
            if rc:
                return _done(args, result, rc)
        if args.screen:
            from agent_tools import ui_screens
            rev = subprocess.run(["git", "-C", str(plan.repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                                 check=False).stdout.strip() or "norev"
            for name in args.screen:
                result[f"screen {name}"] = ui_screens.run_screen(plan, name, rev, args.uri, args.timeout, popen)
        if args.app:
            result["app"] = run_app(plan, args.uri, args.ready, args.timeout, args.seconds, popen)
        elif extra:
            result["cli"] = run_cli(plan, extra, runner)
        elif not (args.build or args.screen):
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
