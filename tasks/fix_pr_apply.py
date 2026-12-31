"""fix-pr --apply: the plan run in the project's fix worktree, rules by code and each model step by one capped pool call, then the gate, the commits and a push; never a merge on GitHub, never a force push (ADR-0059)."""

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from agent_tools import changelog, conflicts, fix_pr_plan
from agent_tools.fix_pr import Facts, Hunk, whole_file
from agent_tools.fix_pr_plan import (
    CI,
    MERGE,
    RERUNS,
    REVIEW,
    REVIEW_LINES,
    Step,
    gate_command,
    hunk_rule,
    parse_body,
    same_line,
)
from llmorch import step_journal
from tasks import fix_pr_prompts as prompts
from tasks import fix_pr_resolve as resolve
from tasks import pool_replay, stop_writes

INPUT_CAP = 16384
MAX_MODEL_CALLS = 12
GATE_TIMEOUT_S = 7200
APPLIED, DECLINED, HAND, FAILED = "applied", "declined", "hand", "failed"
SCOPE = re.compile(r"^\w+\(([^)]+)\)")


class Stop(Exception):
    """The run stops before the push; the message names the step and why."""


@dataclass
class Done:
    action: str
    what: str
    rule: str | None
    outcome: str
    note: str = ""
    model: str | None = None
    input_bytes: int = 0
    usd: float = 0.0
    replayed: bool = False
    keep: Callable | None = field(default=None, repr=False)


@dataclass
class Run:
    repo: Path
    facts: Facts
    cfg: dict
    steps: list
    ask: Callable
    shell: list
    log_dir: Path
    done: list = field(default_factory=list)
    calls: int = 0
    run: Callable = subprocess.run
    journal: step_journal.Journal | None = None


def git(repo: Path, args: list, ok=(0,), data: bytes | None = None, run=subprocess.run) -> str:
    out = run(["git", "-C", str(repo), *args], input=data, capture_output=True, check=False)
    if out.returncode not in ok:
        detail = (out.stderr or b"").decode("utf-8", "replace").strip()
        raise Stop(f"git {args[0]} failed: {detail[:300] or out.returncode}")
    return (out.stdout or b"").decode("utf-8", "replace")


def shell_of(cfg: dict) -> list:
    """The shell that runs the config's commands: its "shell", else bash by full path (a
    bare bash on Windows can start WSL's)."""
    if cfg.get("shell"):
        return list(cfg["shell"])
    found = shutil.which("bash")
    if not found:
        raise Stop("no bash on PATH for the config's commands; set shell in the fix-pr config")
    return [found, "-c"]


def prepare(root: Path, cfg: dict, head: str, run=subprocess.run) -> Path:
    """The fix worktree at the head, detached and clean (untracked build trees kept)."""
    if not isinstance(cfg.get("worktree"), str) or not cfg["worktree"]:
        raise Stop("the fix-pr config names no worktree, the folder --apply works in")
    path = (root / cfg["worktree"]).resolve()
    if not (path / ".git").exists():
        git(root, ["worktree", "add", "--detach", str(path), head], run=run)
        return path
    if git(path, ["rev-parse", "-q", "--verify", "MERGE_HEAD"], ok=(0, 1), run=run).strip():
        git(path, ["merge", "--abort"], run=run)
    git(path, ["checkout", "-q", "-f", "--detach", head], run=run)
    git(path, ["clean", "-fdq"], run=run)
    return path


def _sh(r: Run, command: str, what: str, timeout: float | None = 900) -> str:
    try:
        out = r.run([*r.shell, command], cwd=str(r.repo), capture_output=True, check=False,
                    timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Stop(f"{what}: {command} timed out after {timeout:g}s") from None
    text = ((out.stdout or b"") + (out.stderr or b"")).decode("utf-8", "replace")
    if out.returncode != 0:
        tail = "\n".join(text.strip().splitlines()[-15:])
        raise Stop(f"{what}: {command} exited {out.returncode}\n{tail}")
    return text


def _read(r: Run, path: str) -> str:
    with (r.repo / path).open(encoding="utf-8", newline="") as handle:
        return handle.read()


def _write(r: Run, path: str, text: str) -> None:
    target = r.repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def model(r: Run, step: Step, prompt: str, path: str) -> tuple[str, Done]:
    """One pool call for a model step: refused over INPUT_CAP or past MAX_MODEL_CALLS,
    hand-flagged (a Done marked hand, then Stop)."""
    size = len(prompt.encode("utf-8"))
    cap = int(r.cfg.get("input_cap", INPUT_CAP))
    if size > cap:
        r.done.append(Done(step.action, step.what, None, HAND, f"input {size} bytes, over the {cap} cap",
                           input_bytes=size))
        raise Stop(f"{step.what}: its input is {size} bytes, over the {cap} cap: by hand")
    key = _key(r, step, prompt, path)
    kept = step_journal_lookup(r, key)
    done = Done(step.action, step.what, None, FAILED, input_bytes=size)
    if kept:
        reply, usage = kept
        done.model, done.replayed = usage.get("model"), True
        done.keep = None
        r.done.append(done)
        return reply, done
    if r.calls >= int(r.cfg.get("max_model_calls", MAX_MODEL_CALLS)):
        raise Stop(f"{step.what}: past {r.calls} model calls in one run")
    r.calls += 1
    r.done.append(done)
    try:
        reply, usage = r.ask(prompt, path)
    except Stop:
        raise
    except Exception as exc:
        usage = getattr(exc, "usage", None) or {}
        done.usd, done.note = float(usage.get("total_cost_usd") or 0), str(exc)[:300]
        raise Stop(f"{step.what}: the model call failed: {exc}") from None
    done.model, done.usd = usage.get("model"), float(usage.get("total_cost_usd") or 0)
    if r.journal is not None:
        done.keep = lambda: r.journal.put(pool_replay.STEP, key, {"reply": reply, "usage": usage})
    return reply, done


def _key(r: Run, step: Step, prompt: str, path: str) -> str:
    identity = getattr(r.ask, "identity", lambda _path: ())(path)
    return pool_replay.key_of("fix-pr", r.facts.pr, r.facts.head, step.action, step.what, path,
                              prompts.FIX_PR_PROMPT_VERSION, identity, prompt)


def step_journal_lookup(r: Run, key: str):
    if r.journal is None:
        return None
    return pool_replay.lookup(r.journal, key, lambda reply: True)


def _keep(done: Done) -> None:
    if done.keep is not None:
        done.keep()
        done.keep = None


def _rule(r: Run, step: Step, outcome: str = APPLIED, note: str = "") -> None:
    r.done.append(Done(step.action, step.what, step.rule, outcome, note or step.would))


def _stages(r: Run, item: conflicts.Conflict) -> tuple:
    return tuple(git(r.repo, ["cat-file", "blob", item.stages[s]], run=r.run)
                 if s in item.stages else None for s in (1, 2, 3))


def _parsed(done: Done, read: Callable):
    try:
        return read()
    except resolve.ReplyError as exc:
        done.note = str(exc)
        raise Stop(f"{done.what}: {exc}") from None


def _why(reply: str) -> str:
    try:
        why = resolve.reply_json(reply).get("why")
    except resolve.ReplyError:
        return ""
    return why[:200] if isinstance(why, str) else ""


def _step(r: Run, action: str, what: str) -> Step:
    found = [s for s in r.steps if s.action == action and s.what == what]
    if not found:
        raise Stop(f"{what}: the worktree's merge differs from the plan; plan again")
    return found[0]


def _whole(r: Run, item: conflicts.Conflict) -> None:
    path, step = item.path, _step(r, MERGE, item.path)
    base, head, onto = _stages(r, item)
    if step.rule == "regenerate":
        _write(r, path, onto)
        _sh(r, r.cfg["generated"][path], step.what)
    elif step.rule == "changelog-union":
        _write(r, path, changelog.merge(base, head, onto).text)
    elif step.rule == "append-only-union":
        _write(r, path, resolve.append_only(base, head, onto))
    elif None in (base, head, onto):
        r.done.append(Done(MERGE, path, None, HAND, step.would))
        raise Stop(f"{path}: {step.would}: by hand")
    else:
        prompt = resolve.whole_prompt(path, r.facts.merge.onto.label, step.would, (base, head, onto))
        reply, done = model(r, step, prompt, path)
        eol = resolve.eol_of(onto.splitlines(keepends=True))
        _write(r, path, "".join(_parsed(done, lambda: resolve.merged_lines(reply, eol))))
        done.outcome, done.note = APPLIED, _why(reply)
        _keep(done)
    if step.rule:
        _rule(r, step)
    git(r.repo, ["add", "--", path], run=r.run)


def _model_hunk(r: Run, step: Step, parts: list, n: int, path: str, subjects: tuple) -> list:
    block = resolve.blocks(parts)[n]
    win = resolve.window(block)
    prompt = resolve.hunk_prompt(parts, n, win, path, r.facts.merge.onto.label, subjects)
    reply, done = model(r, step, prompt, path)
    eol = resolve.eol_of(block.onto or block.head)
    merged = _parsed(done, lambda: resolve.merged_lines(reply, eol))
    done.outcome, done.note = APPLIED, _why(reply)
    _keep(done)
    return block.onto[:win.onto[0]] + merged + block.onto[win.onto[1]:]


def _hunks(r: Run, item: conflicts.Conflict) -> None:
    path, st = item.path, item.stages
    text = git(r.repo, ["merge-file", "-p", "--diff3", "-q", f"--marker-size={resolve.MARKER_SIZE}",
                        "--object-id", st[2], st[1], st[3]], ok=range(0, 128), run=r.run)
    parts = resolve.segments(text)
    found = resolve.blocks(parts)
    subjects = (item.head.subject if item.head else "", item.onto.subject if item.onto else "")
    answers, formatted = [], False
    for n, block in enumerate(found):
        step = _step(r, MERGE, f"{path} hunk {n + 1}/{len(found)}")
        rule, _ = hunk_rule(path, Hunk(*(resolve._bare(x) for x in (block.head, block.base, block.onto))),
                            r.cfg)
        if rule != step.rule:
            raise Stop(f"{step.what}: its rule is {rule}, the plan's {step.rule}; plan again")
        if rule == "same-change":
            answers.append(block.head)
        elif rule == "clang-format":
            answers.append(block.onto)
            formatted = True
        else:
            answers.append(_model_hunk(r, step, parts, n, path, subjects))
            continue
        _rule(r, step)
    _write(r, path, resolve.join(parts, answers))
    if formatted:
        _sh(r, r.cfg["format"]["command"].format(file=path), path)
    git(r.repo, ["add", "--", path], run=r.run)


def _holders(r: Run, diff: str) -> list:
    """The files at the trunk holding a line the pull request removed or changed."""
    gone = [x[1:] for x in diff.splitlines() if x.startswith("-") and not x.startswith("---")]
    lines = list(dict.fromkeys(x for x in gone if len(x.strip()) >= 12))[:5]
    found: dict = {}
    for line in lines:
        out = git(r.repo, ["grep", "-l", "-F", "-e", line, r.facts.merge.onto.commit, "--"],
                  ok=(0, 1), run=r.run)
        for row in out.splitlines():
            found.setdefault(row.split(":", 1)[1], line)
    return list(found.items())[:3]


def _deleted(r: Run, item: conflicts.Conflict) -> None:
    path, step, f = item.path, _step(r, MERGE, item.path), r.facts
    if not (2 in item.stages and 3 not in item.stages):
        r.done.append(Done(MERGE, path, None, HAND, step.would))
        raise Stop(f"{path}: {step.would}: by hand")
    diff = git(r.repo, ["diff", f.merge.base, f.head, "--", path], run=r.run)
    holders = _holders(r, diff)
    texts = {p: _read(r, p) for p, _ in holders}
    shown = [prompts.FILE.format(path=p, text=resolve.excerpt(
        texts[p], next((i for i, x in enumerate(texts[p].splitlines(), 1) if line in x), 1), 10))
        for p, line in holders]
    trunk = f.merge.onto.label
    prompt = prompts.DELETED.format(
        trunk=trunk, path=path, onto_subject=item.onto.subject if item.onto else "", diff=diff,
        files="\n".join(shown) or prompts.NO_FILE.format(trunk=trunk))
    reply, done = model(r, step, prompt, path)
    if _parsed(done, lambda: resolve.reply_json(reply)).get("drop") is not True:
        found, _ = _parsed(done, lambda: resolve.edits(reply, set(texts)))
        for p, text in _parsed(done, lambda: resolve.apply_edits(texts, found)).items():
            _write(r, p, text)
            git(r.repo, ["add", "--", p], run=r.run)
    git(r.repo, ["rm", "-q", "--", path], run=r.run)
    done.outcome, done.note = APPLIED, _why(reply)
    _keep(done)


def _unmerged(r: Run) -> set:
    out = git(r.repo, ["diff", "--name-only", "-z", "--diff-filter=U"], run=r.run)
    return {p for p in out.split("\0") if p}


def merge(r: Run) -> bool:
    """Merges the trunk into the head, each conflict by its planned rule or model step;
    commits it. False when the plan has no merge step."""
    f = r.facts
    if not any(s.action == MERGE for s in r.steps):
        return False
    git(r.repo, ["merge", "--no-ff", "--no-commit", f.merge.onto.commit], ok=(0, 1), run=r.run)
    planned = {c.path for c in f.merge.conflicts}
    if _unmerged(r) != planned:
        raise Stop(f"the worktree's merge conflicts in {sorted(_unmerged(r))}, the plan in "
                   f"{sorted(planned)}; plan again")
    for item in f.merge.conflicts:
        if whole_file(item.path, r.cfg):
            _whole(r, item)
        elif f.hunks.get(item.path) is None:
            _deleted(r, item)
        else:
            _hunks(r, item)
    marked = [p for p in planned if (r.repo / p).is_file() and resolve.MARKERS.search(_read(r, p))]
    if _unmerged(r) or marked:
        raise Stop(f"conflicts left after the merge steps: {sorted(_unmerged(r)) or marked}")
    for step in r.steps:
        if step.rule == "clean-merge":
            _rule(r, step)
    body = "\n".join(f"- {d.what}: {d.rule or d.note or 'merged'}" for d in r.done
                     if d.action == MERGE)
    git(r.repo, ["commit", "-q", "-m", f"chore(merge): merge {f.merge.onto.label} into {f.branch}"]
        + (["-m", body] if body else []), run=r.run)
    return True


def _diff(r: Run, path: str, cap: int = 6000) -> str:
    text = git(r.repo, ["diff", r.facts.merge.base, r.facts.head, "--", path], run=r.run)
    return text if len(text) <= cap else text[:cap] + f"\n... {len(text) - cap} more characters cut"


def _review(r: Run, step: Step, item) -> str | None:
    event = r.facts.record["review"]["event"]
    if not (r.repo / item.file).is_file():
        r.done.append(Done(REVIEW, step.what, None, HAND, f"{item.file} is not in the merged tree"))
        raise Stop(f"{step.what}: {item.file} is not in the merged tree: by hand")
    text = _read(r, item.file)
    prompt = prompts.REVIEW.format(
        event_text="asks for a change" if event == "REQUEST_CHANGES" else "raises a concern",
        where=step.what, file=item.file, trunk=r.facts.merge.onto.label,
        claims="\n".join(f"- {c}" for c in item.claims), quote=item.quote or "(none)",
        lines=REVIEW_LINES, excerpt=resolve.excerpt(text, item.line, REVIEW_LINES),
        diff=_diff(r, item.file))
    reply, done = model(r, step, prompt, item.file)
    found, why = _parsed(done, lambda: resolve.edits(reply, {item.file}))
    done.note = why[:200]
    if not found:
        done.outcome = DECLINED
        _keep(done)
        return None
    _write(r, item.file, _parsed(done, lambda: resolve.apply_edits({item.file: text}, found))[item.file])
    git(r.repo, ["add", "--", item.file], run=r.run)
    done.outcome = APPLIED
    _keep(done)
    return f"{step.what}: {done.note}"


def _job(r: Run, name: str):
    return next(j for flow in r.facts.ci.flows if flow.red_now for j in flow.jobs if j.name == name)


def _ci_model(r: Run, step: Step) -> str | None:
    job, f = _job(r, step.what), r.facts
    changed = [p for p in git(r.repo, ["diff", "--name-only", "-z", f.merge.base, f.head],
                              run=r.run).split("\0") if p and (r.repo / p).is_file()]
    texts = {p: _read(r, p) for p in changed}
    excerpt = "\n".join([f"step: {job.step}", job.line, *job.context])
    prompt = prompts.CI.format(job=job.name, excerpt=excerpt, files="\n".join(
        prompts.FILE.format(path=p, text=t) for p, t in texts.items()))
    reply, done = model(r, step, prompt, changed[0] if changed else "")
    found, why = _parsed(done, lambda: resolve.edits(reply, set(texts)))
    done.note = why[:200]
    if not found:
        done.outcome = DECLINED
        _keep(done)
        return None
    for p, text in _parsed(done, lambda: resolve.apply_edits(texts, found)).items():
        _write(r, p, text)
        git(r.repo, ["add", "--", p], run=r.run)
    done.outcome = APPLIED
    _keep(done)
    return f"{job.name}: {done.note}"


def fixes(r: Run) -> list:
    """Runs the CI and review steps on the merged tree; the commit body's lines."""
    notes = []
    for step in (s for s in r.steps if s.action == CI):
        if step.rule == "autofix":
            for command in fix_pr_plan.fixes_for(_job(r, step.what), r.cfg):
                _sh(r, command, step.what)
            git(r.repo, ["add", "-A"], run=r.run)
            _rule(r, step)
            notes.append(f"{step.what}: {step.would}")
        elif step.rule is None:
            notes.append(_ci_model(r, step))
        else:
            _rule(r, step)
    reviewing = [s for s in r.steps if s.action == REVIEW]
    items = {(f"{i.file}:{i.line}" if i.line else i.file): i for i in same_line(
        parse_body(r.facts.record["review"].get("body") or ""))} if reviewing else {}
    for step in reviewing:
        notes.append(_review(r, step, items[step.what]))
    return [n for n in notes if n]


def _scope(title: str) -> str:
    found = SCOPE.match(title or "")
    return found[1] if found else "review"


def commit_fixes(r: Run, notes: list) -> bool:
    if git(r.repo, ["diff", "--cached", "--name-only"], run=r.run).strip() == "":
        return False
    f = r.facts
    kinds = [k for k, a in (("the review", REVIEW), ("the red CI", CI))
             if any(d.action == a and d.outcome == APPLIED for d in r.done)]
    subject = f"fix({_scope(f.title)}): answer {' and '.join(kinds) or 'the plan'} at {f.head[:8]}"
    git(r.repo, ["commit", "-q", "-m", subject, "-m", "\n".join(f"- {n}" for n in notes)],
        run=r.run)
    return True


def gate(r: Run) -> None:
    """Runs the config's prepare commands where their file is missing, then the gate."""
    for entry in r.cfg.get("prepare") or []:
        if not (r.repo / entry["unless"]).exists():
            _sh(r, entry["command"], "prepare", timeout=GATE_TIMEOUT_S)
    command, why = gate_command(r.facts, r.cfg)
    step = next(s for s in r.steps if s.rule == "gate")
    sha = git(r.repo, ["rev-parse", "HEAD"], run=r.run).strip()
    r.log_dir.mkdir(parents=True, exist_ok=True)
    log = r.log_dir / f"{r.facts.pr}-{sha[:12]}-gate.log"
    try:
        out = _sh(r, command, "the gate", timeout=float(r.cfg.get("gate_timeout_s", GATE_TIMEOUT_S)))
    except Stop as exc:
        log.write_text(str(exc), encoding="utf-8")
        r.done.append(Done("gate", step.what, "gate", FAILED, f"{command} ({why}); log {log}"))
        raise
    log.write_text(out, encoding="utf-8")
    r.done.append(Done("gate", step.what, "gate", APPLIED, f"{command} ({why}); log {log}"))


def _remote_head(r: Run, remote: str) -> str:
    out = git(r.repo, ["ls-remote", remote, f"refs/heads/{r.facts.branch}"], run=r.run)
    return out.split("\t", 1)[0].strip()


def push(r: Run, github: str) -> str:
    """Pushes HEAD to the pull request's branch, no force: refused when the branch is in
    another repository or moved since the plan; the pushed sha, read back."""
    stop_writes.check("fix-pr push", repo=github)
    f, remote = r.facts, r.cfg.get("remote", "origin")
    step = next(s for s in r.steps if s.rule == "push")
    if (f.head_repo or "").lower() != github.lower():
        raise Stop(f"the branch is in {f.head_repo or 'an unknown repository'}, not {github}")
    if _remote_head(r, remote) != f.head:
        raise Stop(f"{f.branch} moved since the plan; plan again")
    sha = git(r.repo, ["rev-parse", "HEAD"], run=r.run).strip()
    git(r.repo, ["push", "-q", remote, f"HEAD:refs/heads/{f.branch}"], run=r.run)
    if _remote_head(r, remote) != sha:
        raise Stop(f"the push of {sha[:12]} did not land on {f.branch}")
    r.done.append(Done("push", step.what, "push", APPLIED, f"{f.head[:12]}..{sha[:12]}"))
    return sha


def apply(r: Run, github: str) -> str | None:
    """Runs the plan; the pushed sha, or None when nothing changed. Raises Stop."""
    if not any(s.rule == "push" for s in r.steps):
        for step in r.steps:
            _rule(r, step, HAND if step.rule in RERUNS else APPLIED,
                  "nothing to push: rerun by hand" if step.rule in RERUNS else "")
        return None
    merged = merge(r)
    fixed = commit_fixes(r, fixes(r))
    if not (merged or fixed):
        return None
    gate(r)
    return push(r, github)


def pool_ask(records: Path, project: str) -> Callable:
    """A model call through the project's pool command: its strong model for a strong path,
    else its light one; (reply, usage with the model), sent for the project (routes.sending_for)."""
    from tasks import pool_budget, routes, worker_pool
    from tasks.board import Board

    spec = pool_budget.pool_spec(Board(records / "tasks"), project)

    def ask(text: str, path: str) -> tuple:
        chosen = spec.strong if any(path.startswith(p) for p in spec.strong_paths) else spec.light
        with routes.sending_for(project):
            reply, usage = worker_pool.ask(spec, chosen, text)
        return reply, {**usage, "model": chosen}

    def identity(path: str) -> tuple:
        chosen = spec.strong if any(path.startswith(p) for p in spec.strong_paths) else spec.light
        return (chosen, list(spec.command), spec.max_output_tokens, spec.prefix)

    ask.identity = identity
    return ask


def journal_for(folder: Path, project: str, facts: Facts) -> step_journal.Journal:
    """The run's journal, one file per pull request and head; the files of its other heads are deleted."""
    where = folder / "journals"
    mine = f"{project}-pr{facts.pr}-"
    for stale in (where.glob(f"{mine}*.jsonl") if where.is_dir() else []):
        if stale.name != f"{mine}{facts.head}.jsonl":
            step_journal.Journal(stale).remove()
    return step_journal.Journal(where / f"{mine}{facts.head}.jsonl")


def log(folder: Path, project: str, r: Run, pushed: str | None, stopped: str | None,
        now: datetime) -> Path:
    """Appends the run's line: its rule steps and its model steps apart, each with its
    outcome; each model step with its model, input size and spend."""
    rules = [{"action": d.action, "what": d.what, "rule": d.rule, "outcome": d.outcome,
              "note": d.note[:300]} for d in r.done if d.rule]
    models = [{"action": d.action, "what": d.what, "outcome": d.outcome, "model": d.model,
               "input_bytes": d.input_bytes, "usd": d.usd, "note": d.note[:300],
               **({"replayed": True} if d.replayed else {})}
              for d in r.done if not d.rule]
    line = {"utc": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "apply",
            "pr": r.facts.pr, "head": r.facts.head, "pushed": pushed, "stopped": stopped,
            "prompt_version": prompts.FIX_PR_PROMPT_VERSION, "model_calls": r.calls,
            "usd": round(sum(d.usd for d in r.done), 4), "rule_steps": rules, "model_steps": models}
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{project}.jsonl"
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(line) + "\n")
    return path


def describe(r: Run, pushed: str | None, stopped: str | None) -> list:
    f = r.facts
    head = (f"fix-pr #{f.pr} {f.branch} at {f.head[:12]} (apply): "
            + (f"pushed {pushed[:12]}" if pushed else "stopped before the push" if stopped
               else "nothing pushed")
            + f"; {sum(1 for d in r.done if d.rule)} rule steps, {r.calls} model calls, "
            f"${sum(d.usd for d in r.done):.2f}")
    body = [f"- {d.action} {d.what} [{('rule ' + d.rule) if d.rule else d.model or 'model'}]: "
            f"{d.outcome}{': ' + d.note.splitlines()[0][:160] if d.note else ''}" for d in r.done]
    return [head, *body] + ([f"stopped: {stopped}"] if stopped else [])
