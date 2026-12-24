"""A release's trigger and step plan from the facts release.gather reads, and the plan's state file under the records (ADR-0057)."""

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.logtext import shorten
from agent_tools.release import Facts, Gh, ReleaseError, fill, gather
from agent_tools.runlog import fit

DONE, READY, WAITING, RED, SKIPPED = "done", "ready", "waiting", "red", "skipped"
PENDING = "pending"
SHOWN = 2
ITEM_CHARS = 50
LABELS = {"items": "open roadmap items", "before_tag": "Before the tag follow-ups",
          "pulls": "open pull requests", "green": "the trunk not green"}
BUDGET = 2048
STATE_FORMAT = 1


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


@dataclass
class Step:
    key: str
    title: str
    status: str
    why: str
    would: str
    detail: dict = field(default_factory=dict)


def _some(lines: list[str]) -> str:
    shown = [shorten(x.lstrip("- ").strip(), ITEM_CHARS) for x in lines[:SHOWN]]
    more = f" +{len(lines) - SHOWN} more" if len(lines) > SHOWN else ""
    return "; ".join(shown) + more


def _ci_text(ci: dict | None) -> str:
    if not ci:
        return "no push run"
    if ci["status"] != "completed":
        return f"run {ci['status']}"
    tested = "" if ci.get("tested", True) else ", docs-only (tests skipped)"
    return f"{ci['conclusion']}{tested}"


def _green(ci: dict | None) -> bool:
    return bool(ci) and ci["status"] == "completed" and ci["conclusion"] == "success"


def trigger(f: Facts, trunk: str) -> list[Check]:
    """The release starts when its roadmap section has no open items, no
    "Before the tag" follow-up is left, no pull request to the trunk is
    open but drafts and the release's own, and the trunk's head is green."""
    parked = f" ({len(f.drafts)} drafts parked)" if f.drafts else ""
    return [
        Check("items", not f.items, f"roadmap v{f.version}: {len(f.items)} open items"
              + (f" ({_some(f.items)})" if f.items else "")),
        Check("before_tag", not f.before_tag, f"before the tag: {len(f.before_tag)}"
              + (f" ({_some(f.before_tag)})" if f.before_tag else "")),
        Check("pulls", not f.open_pulls, "open PRs to " + trunk + ": "
              + (", ".join(f"#{n}" for n in f.open_pulls) or "none") + parked),
        Check("green", _green(f.trunk_ci), f"{trunk} {(f.trunk_head or '?')[:8]} "
              + _ci_text(f.trunk_ci)),
    ]


def _run_status(run: dict | None, what: str) -> tuple[str, str]:
    if not run:
        return WAITING, f"no {what} run yet"
    if run.get("status") != "completed":
        return WAITING, f"{what} run {run.get('status')}: {run.get('url')}"
    if run.get("conclusion") == "success":
        return DONE, f"{what} run passed: {run.get('url')}"
    return RED, f"{what} run {run.get('conclusion')}: {run.get('url')}"


def _pr_step(f: Facts, cfg: dict, checks: list[Check]) -> Step:
    v, cmds = f.version, cfg["commands"]
    would = (f"branch {fill(cfg['release_branch'], v)} off {cfg['trunk']}; "
             f"{fill(cmds['prepare'], v)} ({cfg['version_file']} "
             f"{f.current_version or '?'} -> {v}); {cmds['fold']} ({f.fragments} fragments); "
             f"counts by {cmds['counts']}; commit chore(release): v{v}; push; "
             f"open the PR to {cfg['trunk']}")
    pr = f.release_pr
    if pr and pr["state"] == "MERGED":
        return Step("release_pr", "release PR", DONE, f"#{pr['number']} merged at "
                    f"{(pr['merge_sha'] or '?')[:8]}", would, {"pr": pr["number"],
                                                               "sha": pr["merge_sha"]})
    if pr and pr["state"] == "OPEN":
        return Step("release_pr", "release PR", WAITING, f"#{pr['number']} open: "
                    "its review and merge", would)
    failed = [LABELS[c.name] for c in checks if not c.ok]
    if failed:
        return Step("release_pr", "release PR", WAITING, "trigger not met: "
                    + ", ".join(failed), would)
    return Step("release_pr", "release PR", READY, "trigger met", would)


def _green_step(f: Facts, cfg: dict, sha: str | None) -> Step:
    would = f"wait for {cfg['ci_workflow']}'s push run on the release commit"
    ci = f.release_ci
    if not sha or not ci:
        return Step("main_green", f"{cfg['trunk']} green", WAITING,
                    "no release commit yet" if not sha else "no push run yet", would)
    if ci["status"] != "completed":
        return Step("main_green", f"{cfg['trunk']} green", WAITING, _ci_text(ci), would)
    status = DONE if _green(ci) else RED
    return Step("main_green", f"{cfg['trunk']} green", status,
                f"{sha[:8]} {_ci_text(ci)}: {ci.get('url')}", would, {"sha": sha})


def _tag_step(key: str, title: str, tag: str, have: str | None, want: str | None,
              would: str) -> Step:
    if have and want and have != want:
        return Step(key, title, RED, f"{tag} is at {have[:8]}, not {want[:8]}", would)
    if have:
        return Step(key, title, DONE, f"{tag} at {have[:8]}", would, {"sha": have})
    return Step(key, title, PENDING, f"no {tag} yet", would)


def _recorded(key: str, title: str, would: str) -> Step:
    return Step(key, title, PENDING, "not recorded as done", would)


def steps(f: Facts, cfg: dict, state: dict, checks: list[Check]) -> list[Step]:
    """Each step in order, a step recorded done in the state staying done."""
    v, cmds = f.version, cfg["commands"]
    rc, tag = fill(cfg["rc_tag"], v), fill(cfg["tag"], v)
    done = state.get("done", {})
    sha = f.release_pr and f.release_pr.get("merge_sha") or done.get("release_pr", {}).get("sha")
    rc_sha = f.rc_sha or done.get("rc_tag", {}).get("sha")
    apk = fill(cfg["apk"], v, tag=rc, tag_version=rc.lstrip("v"))
    retest = cfg.get("retest")
    parked = sorted(state.get("parked", []))
    plan = [
        _pr_step(f, cfg, checks),
        _green_step(f, cfg, sha),
        _tag_step("rc_tag", "rc tag", rc, f.rc_sha, sha,
                  f"git tag {rc} {sha[:12] if sha else '<release commit>'} && git push origin {rc}"),
        Step("rc_run", "rc release run", *_run_status(f.rc_run, cfg["release_workflow"]),
             f"wait for {cfg['release_workflow']} on {rc}"),
        _recorded("rc_verify", "rc verify", fill(cmds["verify"], v, tag=rc)),
        _recorded("phone", "phone install", fill(cmds["phone_install"], v, apk=apk)
                  + " (never --uninstall; skipped with no device)"),
        _tag_step("final_tag", "final tag", tag, f.tag_sha, rc_sha,
                  f"gh release delete {rc} --cleanup-tag --yes; git tag -d {rc}; "
                  f"git tag {tag} {rc_sha[:12] if rc_sha else '<rc commit>'} && git push origin {tag}"),
        Step("final_run", "release run", *_run_status(f.tag_run, cfg["release_workflow"]),
             f"wait for {cfg['release_workflow']} on {tag}"),
        _recorded("final_verify", "verify", fill(cmds["verify"], v, tag=tag)),
        _recorded("post", "post steps", "; ".join(filter(None, [
            retest and f"comment {retest['comment']} on {retest['repo']}#{retest['issue']}",
            "reopen parked: " + (", ".join(f"#{n}" for n in f.closed_parked) or "none closed")
            + (f" (parked: {', '.join(f'#{n}' for n in parked)})" if parked else ""),
            "delete branches: " + (", ".join(f.stale_branches) or "none")]))),
    ]
    return _order(plan, done, f.device_count)


def _order(plan: list[Step], done: dict, device_count: int | None) -> list[Step]:
    """A step recorded done is done; a step neither done nor red is skipped
    when a later step is done. The first step neither done nor
    skipped is ready when only a record can say it is done, else it keeps
    what its facts say; the phone install there is skipped with no device
    and red when the device check cannot run.
    Each later step neither done nor red waits on it."""
    for step in plan:
        if step.key in done and step.status != RED:
            step.status, step.why = DONE, done[step.key].get("why", step.why)
    last = max((i for i, s in enumerate(plan) if s.status == DONE), default=-1)
    first = None
    for index, step in enumerate(plan):
        if step.status not in (DONE, RED) and index < last:
            step.status, step.why = SKIPPED, "a later step is done"
        if step.status in (DONE, SKIPPED):
            continue
        if first is not None:
            if step.status != RED:
                step.status, step.why = WAITING, f"after {first.title}"
            continue
        if step.key == "phone" and device_count == 0:
            step.status, step.why = SKIPPED, "no device"
            continue
        if step.key == "phone" and device_count is None:
            step.status, step.why = RED, "the device check could not run"
        if step.status == PENDING:
            step.status, step.why = READY, "the steps before it are done"
        first = step
    return plan


def state_path(records: Path, project: str, version: str) -> Path:
    return records / "releases" / project / f"v{version}.json"


def load_state(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"cannot read the release state {path}: {exc}") from None
    if state.get("format") != STATE_FORMAT:
        raise ReleaseError(f"{path} is state format {state.get('format')}, not {STATE_FORMAT}")
    return state


def next_state(old: dict, f: Facts, plan: list[Step], now: str) -> dict:
    """The state after this plan: the drafts seen parked, each step done with
    when it was first seen done, and every step's status; updated_utc moves
    only when something else changed."""
    done = dict(old.get("done", {}))
    for step in plan:
        if step.status == DONE and step.key not in done:
            done[step.key] = {"why": step.why, "seen_utc": now} | step.detail
    state = {"format": STATE_FORMAT, "project": f.project, "repo": f.repo,
             "version": f.version,
             "parked": sorted(set(old.get("parked", [])) | set(f.drafts)),
             "done": done, "steps": {s.key: s.status for s in plan}}
    unchanged = {k: v for k, v in old.items() if k != "updated_utc"} == state
    state["updated_utc"] = old.get("updated_utc", now) if unchanged else now
    return state


def save_state(path: Path, state: dict, old: dict) -> bool:
    """Writes the state when it changed; whether it wrote."""
    if state == old:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    return True


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Plan:
    facts: Facts
    checks: list[Check]
    steps: list[Step]
    state_file: Path
    wrote: bool


def build(gh: Gh, cfg: dict, project: str, version: str | None, records: Path,
          device_run=None, now: str | None = None) -> Plan:
    """Reads the facts, plans the steps and writes the state when it changed."""
    states: dict = {}

    def parked(v: str) -> list[int]:
        states[v] = load_state(state_path(records, project, v))
        return states[v].get("parked", [])

    facts = gather(gh, cfg, project, version, parked, device_run)
    path = state_path(records, project, facts.version)
    old = states.get(facts.version, {})
    checks = trigger(facts, cfg["trunk"])
    plan = steps(facts, cfg, old, checks)
    state = next_state(old, facts, plan, now or utc_now())
    return Plan(facts, checks, plan, path, save_state(path, state, old))


def exit_status(plan: Plan) -> int:
    """0 when a step is ready or every step is done or skipped, else 1."""
    statuses = [s.status for s in plan.steps]
    return 0 if READY in statuses or set(statuses) <= {DONE, SKIPPED} else 1


def describe(plan: Plan) -> list[str]:
    f = plan.facts
    met = all(c.ok for c in plan.checks)
    nxt = next((s for s in plan.steps if s.status not in (DONE, SKIPPED)), None)
    head = [f"release {f.project} v{f.version} ({shorten(f.heading, 60)}): trigger "
            + ("met" if met else "not met") + "; next: "
            + (f"{nxt.title} ({nxt.status})" if nxt else "nothing, every step done"),
            "trigger: " + " | ".join(("ok " if c.ok else "NO ") + c.detail for c in plan.checks)]
    body = []
    for n, step in enumerate(plan.steps, 1):
        body.append(f"{n} {step.title} [{step.status}]: {step.why}")
        if step.status not in (DONE, SKIPPED):
            body.append(f"  would: {step.would}")
    out, cut = fit(head, body, BUDGET)
    if cut:
        out.append(f"... {cut} more lines (--json lists each step)")
    out.append(f"state: {plan.state_file} ({'written' if plan.wrote else 'unchanged'}); "
               "dry run: nothing written to git or GitHub")
    return out


def as_json(plan: Plan) -> dict:
    return {"facts": asdict(plan.facts), "trigger": [asdict(c) for c in plan.checks],
            "steps": [asdict(s) for s in plan.steps], "state_file": str(plan.state_file),
            "state_written": plan.wrote}
