"""`stop-writes on|off` reaching what runs (ADR-0103): `on --disarm` turns auto-merge off and reads it back, `off` names each stopped job's resume, `on --dry-run` prints what a stop would end and disarm."""

import json
import subprocess
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from tasks import (
    dispatch_config,
    dispatch_retry,
    dispatch_state,
    dispatch_stop,
    github_host,
    services_install,
    stop_writes,
)
from tasks.dispatch_budget import SWITCH_BY
from tasks.dispatch_config import Config, DispatchError, NoDispatch
from tasks.projects import projects_path

Say = Callable[[str], None]
LIMIT = 500
GH_S = 60
SHOWN = 200
ENDS = ("stopped", "unfinished", "blocked")


def repos(project: Optional[str], path: Optional[Path] = None) -> List[Tuple[str, str]]:
    """(project, GitHub repository) for the named project, or for each project with a `github` key; none when the
    projects file cannot be read."""
    try:
        entries = json.loads(Path(path or projects_path()).read_text(encoding="utf-8"))["projects"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [(n, e["github"]) for n, e in entries.items()
            if isinstance(e, dict) and e.get("github") and (project is None or n == project)]


def configs(project: Optional[str], load: Callable[[str], Config] = dispatch_config.load,
            names: Callable[[], List[str]] = services_install.dispatch_projects, say: Optional[Say] = None) -> List[Config]:
    """The dispatch config of the named project, or of each project with a dispatch block; a project with none is left
    out, and one that would not load is named to `say` and left out."""
    out = []
    for name in [project] if project else names():
        try:
            out.append(load(name))
        except NoDispatch:
            continue
        except (DispatchError, OSError, ValueError) as exc:
            if say:
                say(f"{name}: dispatch config not read, its jobs not listed: {exc}")
    return out


def _host(project: str, path: Optional[Path] = None) -> str:
    """The project's github_host from the projects file; the default host when it names none. HostError when it names a bad one."""
    try:
        entry = json.loads(Path(path or projects_path()).read_text(encoding="utf-8"))["projects"][project]
    except (OSError, ValueError, KeyError, TypeError):
        return github_host.DEFAULT_HOST
    return github_host.parse(entry.get(github_host.SETTING) if isinstance(entry, dict) else None, f"{project}: {github_host.SETTING}")


def _gh(run: Callable, *args: str, host: str = github_host.DEFAULT_HOST) -> subprocess.CompletedProcess:
    try:
        return run(["gh", *args], capture_output=True, text=True, encoding="utf-8", timeout=GH_S, check=False,
                   **github_host.gh_kwargs(host))
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(list(args), 1, "", str(exc))


def _said(out: subprocess.CompletedProcess) -> str:
    return " ".join(((out.stderr or "") + " " + (out.stdout or "")).split())[:SHOWN] or f"gh exited {out.returncode}"


def armed(repo: str, run: Callable = subprocess.run, host: str = github_host.DEFAULT_HOST) -> List[int]:
    """The open pull requests of the repository with auto-merge on, by number; OSError when gh cannot list them."""
    out = _gh(run, "pr", "list", "--repo", repo, "--state", "open", "--json", "number,autoMergeRequest", "--limit", str(LIMIT),
              host=host)
    if out.returncode != 0:
        raise OSError(_said(out))
    try:
        rows = json.loads(out.stdout or "[]")
        return sorted(int(r["number"]) for r in rows if isinstance(r, dict) and r.get("autoMergeRequest"))
    except (ValueError, TypeError, KeyError) as exc:
        raise OSError(f"gh printed no pull request list ({type(exc).__name__})") from None


def _disable(repo: str, number: int, run: Callable, records: Optional[Path] = None,
             host: str = github_host.DEFAULT_HOST) -> Optional[str]:
    """Auto-merge turned off on one pull request, the one write the switch lets through; what gh said when it refused."""
    stop_writes.check("stop-writes disarm", repo=repo, records=records, disarm=True)
    out = _gh(run, "pr", "merge", str(number), "--repo", repo, "--disable-auto", host=host)
    return None if out.returncode == 0 else _said(out)


def _numbers(numbers: List[int]) -> str:
    return ", ".join(f"#{n}" for n in numbers)


def disarm(repo: str, say: Say, run: Callable = subprocess.run, dry: bool = False, records: Optional[Path] = None,
           host: str = github_host.DEFAULT_HOST) -> List[str]:
    """Each open pull request of the repository with auto-merge on turned off, then the list read again; one line for each
    that is still armed or could not be read, naming it. Dry lists them and turns nothing off."""
    try:
        numbers = armed(repo, run, host)
    except OSError as exc:
        return [f"{repo}: the open pull requests could not be listed: {exc}"]
    if dry:
        say(f"{repo}: would turn auto-merge off on " + (_numbers(numbers) or "nothing (no open pull request has it on)"))
        return []
    refused = {n: why for n in numbers if (why := _disable(repo, n, run, records, host))}
    try:
        left = armed(repo, run, host)
    except OSError as exc:
        return [f"{repo} {_numbers(numbers) or '(none armed at the first list)'}: the read-back failed, so each counts as "
                f"still armed and one armed since is unseen: {exc}"]
    say(f"{repo}: auto-merge off on " + (_numbers([n for n in numbers if n not in left]) or "nothing (none had it on)"))
    return [f"{repo} #{n}: still armed" + (f", gh said: {refused[n]}" if n in refused else "") for n in left]


def _job(rec: dict) -> str:
    return f"{rec['item']} {rec['kind']}{rec['round']}"


def ends(cfgs: List[Config], say: Say, verb: str) -> None:
    """One line per running job the switch ends at its runner's next poll."""
    for cfg in cfgs:
        try:
            jobs = dispatch_stop.running(cfg)
        except (OSError, ValueError) as exc:
            say(f"{cfg.project}: job records not read, its running jobs not listed: {exc}")
            continue
        for rec in jobs:
            say(f"{cfg.project}: {verb} {_job(rec)} (runner pid {rec.get('runner_pid')}) at its runner's next poll")
        if not jobs:
            say(f"{cfg.project}: no running job")


def on(project: Optional[str], why: str, with_disarm: bool, say: Say, dry: bool = False, run: Callable = subprocess.run,
       cfgs: Optional[List[Config]] = None, targets: Optional[List[Tuple[str, str]]] = None,
       records: Optional[Path] = None) -> int:
    """The switch set for the project (every project without one), the jobs it ends named, and with `with_disarm` every
    open pull request's auto-merge turned off and read back; 1 when one is still armed, each named. Dry prints the same
    and changes nothing."""
    if not dry:
        say(stop_writes.set_switch(True, project, why, records))
    cfgs = configs(project, say=say) if cfgs is None else cfgs
    ends(cfgs, say, "would end" if dry else "ends")
    bad: List[str] = []
    if with_disarm:
        found = repos(project) if targets is None else targets
        if not found:
            bad.append(f"{project or 'every project'}: no repository found (projects file unreadable or no github key)")
        for name, repo in found:
            try:
                host = _host(name)
            except github_host.HostError as exc:
                bad.append(f"{repo}: {exc}")
                continue
            bad += disarm(repo, say, run, dry, records, host)
    for line in bad:
        say(f"not disarmed: {line}")
    if dry:
        say("dry run: no switch set, no job ended, nothing disarmed")
    return 1 if bad else 0


def stopped(cfg: Config) -> List[dict]:
    """The latest round of each item when the switch stopped it and it has not run again; blocked when its run_in clone
    held work origin lacks."""
    return [r for r in dispatch_state.latest_per_item(dispatch_state.read_all(cfg.state_dir))
            if r.get("stopped_by") == SWITCH_BY and r["state"] in ENDS]


def resume_line(cfg: Config, rec: dict, run: Callable = subprocess.run) -> str:
    """The command that resumes a job the switch stopped: resume for kept work, fix for a pull request, else a drop and a
    requeue, which put the item back in the queue."""
    base = f"python -m tasks dispatch %s --project {cfg.project}"
    if rec["state"] == "unfinished":
        return base % f"resume {rec['item']}"
    said = dispatch_retry.restart_command(cfg, rec, run)
    if " drop " not in said:
        return said
    return f"{base % ('drop ' + rec['item'] + ' --why <reason>')}, then {base % ('requeue ' + rec['item'] + ' --why <reason>')}"


def off(project: Optional[str], say: Say, run: Callable = subprocess.run, cfgs: Optional[List[Config]] = None,
        records: Optional[Path] = None) -> int:
    """The switch cleared, then each job it stopped named with the command that resumes it; nothing resumes by itself."""
    say(stop_writes.set_switch(False, project, "", records))
    found = 0
    for cfg in configs(project, say=say) if cfgs is None else cfgs:
        for rec in stopped(cfg):
            found += 1
            kept = f"; blocked: {rec.get('note')}" if rec["state"] == "blocked" else ""
            say(f"{cfg.project}: {_job(rec)} stopped by the switch ({rec.get('stopped_why') or 'no reason kept'}){kept}; "
                f"resume: {resume_line(cfg, rec, run)}")
    say("no job was stopped by the switch" if not found else "nothing resumes by itself: run each resume line above")
    still = stop_writes.reason(project, records=records)
    if still:
        say(f"writes still stopped: {still}")
    return 0
