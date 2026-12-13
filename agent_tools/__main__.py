"""The agent_tools command line, one subcommand per tool."""

import argparse
import dataclasses
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

_PACKAGE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _PACKAGE]
sys.path.insert(0, str(_PACKAGE.parent))

from agent_tools import (VERSION, affected, board_rows, brief, build_log, ci, conflicts,  # noqa: E402
                         lane_config, ctest_log, owner, round_digest,
                         findings, fix_pr, flake_history, fix_pr_plan, fuzz, fuzz_rerun, moves, mutants, ninja_state,
                         precheck, precheck_hook, prs, pytest_log, release, release_plan, restack, review, runlog, unittest_log,
                         usage_log, where)
from tasks.board import records_dir  # noqa: E402
from agent_tools.logtext import read_log, shorten  # noqa: E402

_MAX_FAILURES = 15
_MAX_NOT_RUN = 10


def _kb(path: Path) -> str:
    return f"{path.stat().st_size / 1024:.0f} KB"


def _tree(build_dir):
    if not build_dir or not Path(build_dir).is_dir():
        return None
    return ninja_state.load(build_dir)


def _ctest_header(run, log: Path) -> str:
    failed = run.failures()
    parts = [f"{run.total if run.total is not None else '?'} tests",
             f"{len(failed)} failed"]
    if run.not_run:
        parts.append(f"{len(run.not_run)} not run")
    if run.real_secs is not None:
        parts.append(f"{run.real_secs:g} s")
    if run.total is None and not run.results:
        parts = ["no ctest results recognized"]
    return f"ctest {log.name} ({_kb(log)}): " + ", ".join(parts)


def _with_python(out: list[str], runs, pt_runs, failed: bool) -> bool:
    """Appends the log's Python unittest and pytest runs, if any; whether anything failed."""
    if runs:
        out += unittest_log.describe(runs, _MAX_FAILURES)
    if pt_runs:
        out += pytest_log.describe(pt_runs, _MAX_FAILURES)
    return failed or unittest_log.failed(runs) or pytest_log.failed(pt_runs)


def _python_runs(lines: list[str], covered_outputs) -> tuple[list, list]:
    """The log's unittest and pytest runs, less those inside a covered output."""
    covered = [r for output in covered_outputs for r in unittest_log.parse(output)]
    pt_covered = [r for output in covered_outputs for r in pytest_log.parse(output)]
    return ([r for r in unittest_log.parse(lines) if r not in covered],
            [r for r in pytest_log.parse(lines) if r not in pt_covered])


def _runs_named(py_runs, pt_runs) -> str:
    named = ([f"{len(py_runs)} Python unittest runs"] if py_runs else []) + (
        [f"{len(pt_runs)} pytest runs"] if pt_runs else [])
    return ", ".join(named)


def ctest_digest(log: Path, lines: list[str], build_dir, config: str,
                 no_stale: bool) -> tuple[list[str], bool, dict]:
    """A ctest log's digest, whether anything failed, and its JSON answer."""
    run = ctest_log.parse(lines)
    failed = run.failures()
    # A Python test run under ctest is already digested as its ctest failure
    py_runs, pt_runs = _python_runs(lines, [result.output for result in failed])
    tree = None if no_stale else _tree(build_dir or run.project)
    out = [_ctest_header(run, log)]
    stale_found = False
    for result in failed[:_MAX_FAILURES]:
        out += ctest_log.describe(result)
        if tree is not None:
            found, stale = _binary_lines(tree, result.name, config, log)
            stale_found |= stale
            out += found
    if len(failed) > _MAX_FAILURES:
        rest = failed[_MAX_FAILURES:]
        out.append(f"... {len(rest)} more failed: " + ", ".join(r.name for r in rest[:30]))
    if run.not_run:
        names = ", ".join(f"{n} ({why})" for _, n, why in run.not_run[:_MAX_NOT_RUN])
        more = len(run.not_run) - _MAX_NOT_RUN
        out.append(f"not run: {names}" + (f", +{more} more" if more > 0 else ""))
    if failed and tree is None and not no_stale:
        out.append("stale check skipped: no build directory (pass --build-dir)")
    if stale_found:
        out.append("a failed test's binary is stale now: rebuild before reading these failures")
    if tree is not None and failed and ninja_state.build_running(tree):
        out.append("a build is running in this tree: the stale check may change when it ends")
    if (py_runs or pt_runs) and not run.results and run.total is None:
        out = [f"log {log.name} ({_kb(log)}): no ctest results, {_runs_named(py_runs, pt_runs)}"]
    any_failed = _with_python(out, py_runs, pt_runs, bool(failed))
    return out, any_failed, {
        "failed": [dataclasses.asdict(r) | {"first_error": ctest_log.first_error(
            r.output) if r.output else []} for r in failed],
        "unittest": [dataclasses.asdict(r) for r in py_runs],
        "pytest": [dataclasses.asdict(r) for r in pt_runs], "digest": out}


def _answer(args, out: list[str], failed: bool, payload: dict) -> int:
    if args.json:
        return _json(payload, 1 if failed else 0)
    print("\n".join(out))
    return 1 if failed else 0


def ctest_command(args) -> int:
    log = Path(args.log)
    return _answer(args, *ctest_digest(log, read_log(log), args.build_dir, args.config,
                                       args.no_stale))


def _binary_lines(tree, test_name: str, config: str, log: Path) -> tuple[list[str], bool]:
    exe = ninja_state.test_binary(tree, test_name, config)
    if exe is None:
        return ["  binary: not in this build tree's test lists (renamed or removed?)"], False
    report = ninja_state.check(tree, exe)
    if report.not_built_here:
        return [], False
    lines = ninja_state.describe(tree, report, log.stat().st_mtime)
    if test_name not in tree.tests:
        lines[0] += " (by its suite: the test is no longer listed)"
    return ["  " + x for x in lines], bool(report.stale or report.missing)


def build_digest(log: Path, lines: list[str], build_dir) -> tuple[list[str], bool, dict]:
    """A build log's digest, whether anything failed, and its JSON answer."""
    run = build_log.parse(lines)
    py_runs, pt_runs = _python_runs(lines, [])
    failed = bool(run.steps or run.loose)
    head = (f"build {log.name} ({_kb(log)}): {len(run.steps)} failed steps, "
            f"{run.warnings} warning lines")
    out = [head] + build_log.describe(run)
    if run.stopped:
        out.append(run.stopped)
    tree = _tree(build_dir)
    if tree is not None:
        for step in run.steps[:5]:
            target = tree.path(step.target)
            if target in tree.edges and "LINKER" in tree.edges[target].rule:
                out += ninja_state.describe(tree, ninja_state.check(tree, target))
    failed = _with_python(out, py_runs, pt_runs, failed)
    return out, failed, {"steps": [dataclasses.asdict(s) for s in run.steps],
                         "other_errors": [dataclasses.asdict(e) for e in run.loose[:50]],
                         "warnings": run.warnings,
                         "unittest": [dataclasses.asdict(r) for r in py_runs],
                         "pytest": [dataclasses.asdict(r) for r in pt_runs], "digest": out}


def build_command(args) -> int:
    log = Path(args.log)
    return _answer(args, *build_digest(log, read_log(log), args.build_dir))


def tests_digest(log: Path, lines: list[str]) -> tuple[list[str], bool, dict] | None:
    """A pytest or unittest log's digest, whether anything failed, and its JSON answer;
    None when the log holds no such run."""
    py_runs, pt_runs = _python_runs(lines, [])
    if not (py_runs or pt_runs):
        return None
    out = [f"tests {log.name} ({_kb(log)}): {_runs_named(py_runs, pt_runs)}"]
    failed = _with_python(out, py_runs, pt_runs, False)
    return out, failed, {"unittest": [dataclasses.asdict(r) for r in py_runs],
                         "pytest": [dataclasses.asdict(r) for r in pt_runs], "digest": out}


def tests_command(args) -> int:
    log = Path(args.log)
    digest = tests_digest(log, read_log(log))
    if digest is None:
        print(f"no pytest or unittest results in {log.name}", file=sys.stderr)
        return 2
    return _answer(args, *digest)


def _stale_targets(tree, names, config) -> list[str]:
    if not names:
        exes = {ninja_state.test_binary(tree, n, config) for n in tree.tests}
        return sorted(e for e in exes if e in tree.edges)
    targets = []
    for name in names:
        exe = ninja_state.test_binary(tree, name, config)
        targets.append(exe or tree.path(name))
    return targets


def stale_command(args) -> int:
    if not Path(args.build_dir).is_dir():
        print(f"no such build directory: {args.build_dir}", file=sys.stderr)
        return 2
    tree = ninja_state.load(args.build_dir)
    reports = [ninja_state.check(tree, t) for t in _stale_targets(tree, args.targets, args.config)]
    bad = [r for r in reports if r.stale or r.missing]
    out = [f"stale {args.build_dir}: {len(reports)} binaries checked, {len(bad)} stale"]
    if args.targets:
        for report in reports[:_MAX_FAILURES]:
            out += ninja_state.describe(tree, report)
    else:
        out += [ninja_state.summary(tree, r) for r in bad[:_MAX_FAILURES * 2]]
    if ninja_state.build_running(tree):
        out.append("a build is running in this tree: check again when it ends")
    if args.json:
        return _json({"stale": [dataclasses.asdict(r) for r in bad], "digest": out}, 1 if bad else 0)
    print("\n".join(out))
    return 1 if bad else 0


def findings_command(args) -> int:
    text = sys.stdin.read() if args.source == "-" else Path(args.source).read_text(
        encoding="utf-8")
    try:
        repo = findings.Repo(args.repo, args.commit)
        items = findings.parse(text)
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"cannot check findings: {exc}", file=sys.stderr)
        return 2
    checked = [findings.check(f, repo) for f in items]
    failed = sum(not ok for _, ok in checked)
    out = [f"findings at {repo.commit[:12]}: {len(items)} checked, {failed} with a failed check"]
    out += [line for line, _ in checked]
    if args.json:
        return _json({"commit": repo.commit, "findings": [
            dataclasses.asdict(f) | {"facts": line, "ok": ok}
            for f, (line, ok) in zip(items, checked)], "digest": out}, 1 if failed else 0)
    print("\n".join(out))
    return 1 if failed else 0


def mutants_command(args) -> int:
    try:
        if args.recover:
            print(mutants.recover(args.worktree))
            return 0
        if not args.plan:
            print("mutants needs a plan file (or --recover)", file=sys.stderr)
            return 2
        plan = mutants.load_plan(args.plan, args.worktree)
        if args.step:
            return mutants.step_command(plan, args.step, Path(args.logs))
        out, status = mutants.run_plan(plan, Path(args.plan).resolve(), not args.no_baseline)
    except mutants.RestoreError as exc:
        print(f"RESTORE FAILED: {exc}", file=sys.stderr)
        return 3
    except (mutants.PlanError, OSError, json.JSONDecodeError) as exc:
        print(f"cannot run mutants: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json({"digest": out}, status)
    print("\n".join(out))
    return status


def where_command(args) -> int:
    try:
        answer = where.find(args.repo, args.symbol, args.commit)
    except where.WhereError as exc:
        print(f"cannot answer where: {exc}", file=sys.stderr)
        return 2
    status = 0 if answer.definitions else 1
    if not (answer.definitions or answer.callers or answer.tests or answer.left_out):
        print(f"no {args.symbol} in the code files at {answer.commit[:12]}", file=sys.stderr)
        return 1
    if args.json:
        return _json(where.as_json(answer) | {"digest": where.describe(answer)}, status)
    print("\n".join(where.describe(answer)))
    return status


def _ci_repos(args, tgt) -> list[str]:
    if args.repo or args.project:
        return [args.repo or review.project(args.project).github]
    if tgt.repo:
        return [tgt.repo]
    try:
        return [".", review.project(None).github]
    except review.ReviewError:
        return ["."]


def ci_command(args) -> int:
    ghs = []
    try:
        tgt = ci.target(args.pr)
        ghs = [ci.Gh(repo) for repo in _ci_repos(args, tgt)]
        gh, pull, notes, by_run = ci.locate(ghs, tgt)
        rep = ci.report(gh, pull.get("number") or tgt.number, args.superseded or by_run, pull, notes)
    except (ci.CiError, review.ReviewError, json.JSONDecodeError, KeyError, TypeError,
            ValueError) as exc:
        print(f"cannot read CI: {exc}", file=sys.stderr)
        return 2
    finally:
        args.read_bytes = sum(gh.read_bytes for gh in ghs)
    if args.errors:
        ci.fit_context(rep, ci.ERRORS_BYTES)
    out = ci.describe(rep, args.errors)
    status = ci.status(rep)
    if args.json:
        return _json(ci.as_json(rep, args.errors) | {"digest": out}, status)
    print("\n".join(out))
    return status


def fuzz_command(args) -> int:
    ghs = []
    try:
        proj = review.project(args.project)
        config = fuzz.load_config(proj)
        tgt = ci.target(args.pr)
        ghs = [ci.Gh(repo) for repo in _ci_repos(args, tgt)]
        rep, notes = fuzz.collect(ghs, tgt, config, args.harness, args.out)
        extra = fuzz_rerun.rerun(rep, args.checkout or str(proj.root), args.timeout) if args.rerun else []
    except fuzz.NoRedFuzz as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (fuzz.FuzzError, ci.CiError, review.ReviewError, json.JSONDecodeError, KeyError, TypeError,
            ValueError, OSError) as exc:
        print(f"cannot read the fuzz crash: {exc}", file=sys.stderr)
        return 2
    finally:
        args.read_bytes = sum(gh.read_bytes for gh in ghs)
    out = fuzz.describe(rep) + extra
    if args.json:
        return _json(fuzz.as_json(rep, out) | {"notes": notes}, 0)
    print("\n".join(out))
    return 0


def usage_command(args) -> int:
    path = usage_log.log_path()
    if path is None:
        print(f"the usage log is off ({usage_log.ENV}=off)", file=sys.stderr)
        return 2
    if not path.is_file():
        print(f"usage {path}: no calls logged")
        return 0
    try:
        tallies, bad = usage_log.read(path, args.since, args.caller or "")
    except OSError as exc:
        print(f"cannot read the usage log: {exc}", file=sys.stderr)
        return 2
    out = usage_log.describe(tallies, bad, path, args.since)
    if args.json:
        return _json({"log": str(path), "unreadable_lines": bad,
                      "callers": usage_log.as_json(tallies), "digest": out}, 0)
    print("\n".join(out))
    return 0


def review_command(args) -> int:
    try:
        proj = review.project(args.project)
        head, state = (args.head, "head given") if args.head else review.pull_head(
            proj.github, args.pr)
        repo = review.repo_at(proj, head)
        rep = review.report(proj.github, args.pr, state, repo)
    except (review.ReviewError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"cannot list review items: {exc}", file=sys.stderr)
        return 2
    status = 1 if any(i.state == review.HOLDS for i in rep.items) else 0
    if args.json:
        return _json(review.as_json(rep) | {"digest": review.describe(rep)}, status)
    print("\n".join(review.describe(rep)))
    return status


def prs_command(args) -> int:
    gh = None
    try:
        github, proj = prs.resolve(args.repo, args.project)
        gh = prs.Gh(github)
        rep = prs.report(gh, proj)
    except (prs.PrsError, review.ReviewError, prs.TaskError, OSError, ValueError, KeyError,
            TypeError) as exc:
        print(f"cannot list pull requests: {exc}", file=sys.stderr)
        return 2
    finally:
        args.read_bytes = gh.read_bytes if gh else 0
    if args.json:
        return _json(prs.as_json(rep) | {"digest": prs.describe(rep)}, 0)
    print("\n".join(prs.describe(rep)))
    return 0


def release_command(args) -> int:
    gh = None
    try:
        proj = review.project(args.project)
        cfg = release.load_config(proj.name, args.config)
        gh = release.Gh(proj.github)
        plan = release_plan.build(gh, cfg, proj.name, args.version, records_dir())
    except (release.ReleaseError, review.ReviewError, OSError, ValueError, KeyError,
            TypeError) as exc:
        print(f"cannot plan the release: {exc}", file=sys.stderr)
        return 2
    finally:
        args.read_bytes = gh.read_bytes if gh else 0
    status = release_plan.exit_status(plan)
    if args.json:
        return _json(release_plan.as_json(plan) | {"digest": release_plan.describe(plan)}, status)
    print("\n".join(release_plan.describe(plan)))
    return status


def _apply_fix(proj, cfg, facts, steps, args) -> int:
    from tasks import fix_pr_apply as apply
    from tasks.projects import ProjectError

    try:
        run = apply.Run(Path(proj.root), facts, cfg, steps, apply.pool_ask(records_dir(), proj.name),
                        [], records_dir() / "fix_pr" / "logs")
        run.shell = apply.shell_of(cfg)
        run.repo = apply.prepare(Path(proj.root), cfg, facts.head)
    except (apply.Stop, ProjectError, OSError) as exc:
        print(f"cannot apply the fix: {exc}", file=sys.stderr)
        return 2
    pushed = stopped = None
    try:
        pushed = apply.apply(run, proj.github)
    except apply.Stop as exc:
        stopped = str(exc)
    apply.log(records_dir() / "fix_pr", proj.name, run, pushed, stopped, datetime.now())
    out = apply.describe(run, pushed, stopped)
    if args.json:
        return _json({"pr": facts.pr, "head": facts.head, "pushed": pushed, "stopped": stopped,
                      "model_calls": run.calls, "digest": out}, 1 if stopped else 0)
    print("\n".join(out))
    return 1 if stopped else 0


def fix_pr_command(args) -> int:
    gh = None
    try:
        proj = review.project(args.project)
        cfg = fix_pr.load_config(proj.name, args.config)
        gh = ci.Gh(proj.github)
        facts = fix_pr.gather(gh, cfg, proj, args.pr, records_dir())
        steps, note = fix_pr_plan.plan(facts, cfg, datetime.now().strftime("%Y-%m-%d"))
        fix_pr_plan.log(records_dir() / "fix_pr", proj.name, facts, steps, datetime.now())
    except (fix_pr.FixPrError, ci.CiError, review.ReviewError, OSError, ValueError, KeyError,
            TypeError) as exc:
        print(f"cannot plan the fix: {exc}", file=sys.stderr)
        return 2
    finally:
        args.read_bytes = gh.read_bytes if gh else 0
    if args.apply:
        return _apply_fix(proj, cfg, facts, steps, args)
    status = fix_pr_plan.exit_status(steps)
    out = fix_pr_plan.describe(facts, steps, note)
    if args.json:
        return _json(fix_pr_plan.as_json(facts, steps, note) | {"digest": out}, status)
    print("\n".join(out))
    return status


def affected_command(args) -> int:
    try:
        answer = affected.find(args.repo, args.range)
    except affected.AffectedError as exc:
        print(f"cannot list affected tests: {exc}", file=sys.stderr)
        return 2
    status = 1 if affected.unmapped(answer) else 0
    head, body = affected.describe(answer)
    out, cut = runlog.fit(head, body)
    if cut:
        out.append(f"... {cut} more files (--json lists each)")
    if args.json:
        return _json(affected.as_json(answer) | {"digest": out}, status)
    print("\n".join(out))
    return status


def moves_command(args) -> int:
    if args.max_new is not None and args.max_new < 0:
        print("--max-new must be 0 or more", file=sys.stderr)
        return 2
    try:
        answer = moves.find(args.repo, args.range, args.ignore_whitespace)
    except moves.MovesError as exc:
        print(f"cannot check moves: {exc}", file=sys.stderr)
        return 2
    status = 1 if moves.failed(answer, args.max_new) else 0
    head, body = moves.describe(answer, args.max_new)
    out, cut = runlog.fit(head, body)
    if cut:
        out.append(f"... {cut} more lines (--json lists each)")
    if args.json:
        return _json(moves.as_json(answer, args.max_new) | {"digest": out}, status)
    print("\n".join(out))
    return status


def conflicts_command(args) -> int:
    try:
        head, onto = conflicts.sides(args.repo, args.target, args.onto, args.remote)
        answer = conflicts.dry_run(args.repo, head, onto)
        if args.resolve_changelog:
            conflicts.resolve_changelogs(args.repo, answer, Path(args.out_dir))
    except (conflicts.ConflictsError, where.WhereError, OSError) as exc:
        print(f"cannot dry-run the merge: {exc}", file=sys.stderr)
        return 2
    status = 1 if answer.conflicts else 0
    head_lines, body = conflicts.describe(answer)
    out, cut = runlog.fit(head_lines, body, 1536)
    if cut:
        out.append(f"... {cut} more lines (--json lists each file)")
    if args.json:
        return _json(conflicts.as_json(answer) | {"digest": out}, status)
    print("\n".join(out))
    return status


def _run_digest(log: Path, lines: list[str], ok: bool) -> tuple[str, list[str], bool]:
    """The digest command that fits the log, its lines, and whether they name a failure."""
    ctest_run = ctest_log.parse(lines)
    if ctest_run.results or ctest_run.total is not None:
        out, failed, _ = ctest_digest(log, lines, None, "Release", True)
        return "ctest", out, failed
    build = build_log.parse(lines)
    tests = tests_digest(log, lines)
    if tests is not None and not build.steps:
        return "tests", tests[0], tests[1]
    if not ok and (build.steps or build.loose):
        out, failed, _ = build_digest(log, lines, None)
        return "build", out, failed
    if not ok:
        last = runlog.tail(lines)
        return "", ["no build errors or test results recognized; " + (
            "the log's last lines:" if last else "the log is empty")] + last, False
    return "", [], False


def run_command(args) -> int:
    argv = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    if not argv:
        print("run needs a command: run [options] -- <command> [arguments]", file=sys.stderr)
        return 2
    log = (Path(args.log) if args.log else runlog.DEFAULT_DIR / runlog.log_name(argv)).absolute()
    try:
        ran = runlog.run_to_file(argv, log, args.cwd, args.timeout)
    except OSError as exc:
        print(f"cannot run {argv[0]}: {exc}", file=sys.stderr)
        return 2
    if not args.log:
        runlog.prune(log.parent)
    args.log = str(log)
    kind, body, failed = _run_digest(log, read_log(log), ran.status == 0)
    failed = failed or ran.status != 0
    ended = (f"exit {ran.status}" if ran.status is not None
             else f"killed at the {args.timeout:g} s timeout")
    head = [shorten(f"run: {ended} after {ran.secs:.1f} s: {' '.join(argv)}", runlog.LINE_CHARS),
            f"log: {log} ({_kb(log)})"]
    out, cut = runlog.fit(head, body)
    if cut:
        out.append(f"... {cut} more lines: python -m agent_tools {kind} {log}" if kind
                   else f"... {cut} more lines in the log")
    if args.json:
        return _json({"argv": argv, "exit": ran.status, "timed_out": ran.status is None,
                      "secs": round(ran.secs, 3), "log": str(log),
                      "log_bytes": log.stat().st_size, "digest_kind": kind or None,
                      "cut": cut, "digest": out}, 1 if failed else 0)
    print("\n".join(out))
    return 1 if failed else 0


def flake_history_command(args) -> int:
    gh = None
    if not 1 <= args.runs <= flake_history.MAX_RUNS:
        print(f"--runs is 1 to {flake_history.MAX_RUNS}", file=sys.stderr)
        return 2
    try:
        gh = ci.Gh(review.project(args.project).github)
        hist = flake_history.find(gh, args.target, args.branch, args.runs, args.kind)
    except (flake_history.FlakeError, ci.CiError, review.ReviewError, json.JSONDecodeError,
            KeyError, TypeError) as exc:
        print(f"cannot read the history: {exc}", file=sys.stderr)
        return 2
    finally:
        args.read_bytes = gh.read_bytes if gh else 0
    today = datetime.now().date()
    status = 1 if flake_history.first_red(hist.points) else 0
    out = flake_history.describe(hist, today)
    if args.json:
        return _json(flake_history.as_json(hist, today) | {"digest": out}, status)
    print("\n".join(out))
    return status


def restack_command(args) -> int:
    gh = None
    try:
        proj = review.project(args.project)
        gh = ci.Gh(proj.github)
        plan = restack.build(str(proj.root), gh, proj.github, args.branch, args.onto, args.name, "origin")
        if args.apply and plan.tip:
            plan.pushed = restack.push(str(proj.root), plan, "origin")
            try:
                plan.opened = restack.open_pull(proj.github, plan) if plan.old else ""
            except restack.RestackError as exc:
                plan.opened_error = str(exc)
    except (restack.RestackError, ci.CiError, review.ReviewError, OSError, KeyError, TypeError,
            json.JSONDecodeError) as exc:
        print(f"cannot restack: {exc}", file=sys.stderr)
        return 2
    finally:
        args.read_bytes = gh.read_bytes if gh else 0
    out = restack.describe(plan, args.apply)
    if args.json:
        return _json(restack.as_json(plan) | {"digest": out}, restack.status(plan))
    print("\n".join(out))
    return restack.status(plan)


def _lane_project(name):
    try:
        return review.project(name)
    except review.ReviewError as exc:
        raise lane_config.LaneConfigError(str(exc)) from None


def brief_command(args) -> int:
    try:
        footer = brief.build(_lane_project(args.project), args.lane, args.task_file, args.pr)
    except lane_config.LaneConfigError as exc:
        print(f"cannot brief: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json({"lane": args.lane, "footer": footer} | ({"pr": args.pr} if args.pr else {}), 0)
    print(footer)
    return 0


def board_command(args) -> int:
    if args.board_command != "set-row":
        print("board takes a subcommand: set-row <key> <text>", file=sys.stderr)
        return 2
    try:
        proj = _lane_project(args.project)
        edit = board_rows.plan(proj.root, lane_config.board(lane_config.load(proj)), args.key, args.text)
        if args.apply or not (args.dry_run or edit.tracked):
            board_rows.write(edit)
    except (lane_config.LaneConfigError, OSError, UnicodeDecodeError) as exc:
        print(f"cannot set the row: {exc}", file=sys.stderr)
        return 2
    held = "" if edit.written else (
        "dry run: nothing written" + ("" if args.dry_run else "; the file is tracked, pass --apply to write it"))
    if args.json:
        return _json({"key": edit.key, "line": edit.line_no, "old": edit.old, "new": edit.new,
                      "written": edit.written, "diff": board_rows.diff(edit), "note": held}, 0)
    print("\n".join(board_rows.diff(edit) + ([held] if held else [])))
    return 0


def precheck_command(args) -> int:
    try:
        proj = _precheck_project(args)
        repo = args.repo or str(proj.root)
        if args.install_hook:
            return _install_hook(args, repo, proj.name)
        compile_db = args.compile_db or (lane_config.precheck(proj).get("compile_db", "") if proj else "")
        if args.pre_push:
            status, lines = precheck_hook.pre_push(repo, precheck_hook.main_stdin(), compile_db)
            print("\n".join(lines))
            return status
        results = precheck.check(repo, args.range, compile_db=compile_db)
    except (precheck.PrecheckError, lane_config.LaneConfigError) as exc:
        print(f"cannot precheck: {exc}", file=sys.stderr)
        return 2
    status = 1 if precheck.failed(results) else 0
    if args.json:
        return _json(precheck.as_json(results), status)
    print("\n".join(precheck.describe(results)))
    return status


def _precheck_project(args):
    try:
        return _lane_project(args.project)
    except lane_config.LaneConfigError:
        if args.repo and not (args.install_hook or args.pre_push):
            return None
        raise


def _install_hook(args, repo: str, project: str) -> int:
    done = precheck_hook.install(repo, project, args.apply)
    if args.json:
        return _json({"path": str(done.path), "written": done.written, "hook": done.text, "note": done.note}, 0)
    print(done.text if not done.written else "", end="")
    print(done.note)
    return 0


def owner_command(args) -> int:
    try:
        answer = owner.find(review.project(args.project), args.pr)
    except (owner.OwnerError, review.ReviewError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"cannot find the owner: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(owner.as_json(answer) | {"digest": owner.describe(answer)}, 0)
    print("\n".join(owner.describe(answer)))
    return 0


def round_command(args) -> int:
    try:
        proj = review.project(args.project)
        digest = round_digest.build(proj, records_dir())
    except (review.ReviewError, OSError) as exc:
        print(f"cannot start the round: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(round_digest.as_json(digest), 0)
    print("\n".join(digest.lines()))
    return 0


def _json(payload: dict, status: int) -> int:
    payload["version"] = VERSION
    print(json.dumps(payload, indent=1, default=str))
    return status


def _leaves(parent):
    nested = getattr(parent, "nested", None)
    return list(nested.choices.values()) if nested else [parent]


def _add_common(sub) -> None:
    for name, p in ((n, leaf) for n, parent in sub.choices.items() for leaf in _leaves(parent)):
        p.add_argument("--json", action="store_true")
        if name != "usage":
            p.add_argument("--caller", help=f"who calls, for the usage log (default: "
                                            f"${usage_log.CALLER_ENV}, else the git repository's name)")


def build_parser() -> tuple[argparse.ArgumentParser, tuple[str, ...]]:
    """The command line's parser and its subcommands' names."""
    parser = argparse.ArgumentParser(prog="python -m agent_tools",
                                     description="Short answers about builds, tests, findings, "
                                                 "mutants and symbols.")
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("ctest", help="What failed in a ctest log, and where")
    c.add_argument("log")
    c.add_argument("--build-dir")
    c.add_argument("--config", default="Release")
    c.add_argument("--no-stale", action="store_true")
    b = sub.add_parser("build", help="What broke in a build log")
    b.add_argument("log")
    b.add_argument("--build-dir")
    t = sub.add_parser("tests", help="What failed in a pytest or unittest log")
    t.add_argument("log")
    s = sub.add_parser("stale", help="Test binaries older than their sources")
    s.add_argument("--build-dir", required=True)
    s.add_argument("--config", default="Release")
    s.add_argument("targets", nargs="*")
    f = sub.add_parser("findings", help="Check findings' quotes and names at a commit")
    f.add_argument("source", help="a file of findings, or - for stdin")
    f.add_argument("--repo", required=True, help="a clone or worktree")
    f.add_argument("--commit", default="HEAD")
    m = sub.add_parser("mutants", help="Run a mutant plan: apply, build, test, restore")
    m.add_argument("plan", nargs="?")
    m.add_argument("--worktree", required=True)
    m.add_argument("--no-baseline", action="store_true")
    m.add_argument("--recover", action="store_true", help="put back a dead run's backup")
    m.add_argument("--step", help=argparse.SUPPRESS)
    m.add_argument("--logs", help=argparse.SUPPRESS)
    w = sub.add_parser("where", help="A symbol's definitions, callers and tests at a commit")
    w.add_argument("symbol", help="a name, Class::name or Class.name")
    w.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    w.add_argument("--commit", default="HEAD")
    g = sub.add_parser("ci", help="A pull request's failing CI jobs, through gh, read-only")
    g.add_argument("pr", help=ci.FORMS)
    named = g.add_mutually_exclusive_group()
    named.add_argument("--repo", help="a checkout, or OWNER/NAME (default: a URL's, else here, "
                                      "then the default project's)")
    named.add_argument("--project", help="the projects.json project")
    g.add_argument("--superseded", action="store_true",
                   help="also read the jobs of a red run a newer run superseded")
    g.add_argument("--errors", action="store_true",
                   help="each failed job's step and a few lines around its first error")
    fz = sub.add_parser("fuzz", help="A pull request's fuzz crash from CI's artifact, through gh, read-only")
    fz.add_argument("pr", help=ci.FORMS)
    fz.add_argument("--project", help="the projects.json project (default: the one with github)")
    fz.add_argument("--repo", help="a checkout, or OWNER/NAME (default: the project's github)")
    fz.add_argument("--harness", help="read this failed harness first (default: the first failed)")
    fz.add_argument("--out", help="the folder the unit and log are saved to (default: a new temp folder)")
    fz.add_argument("--rerun", action="store_true",
                    help="build the harness in --checkout on WSL or Linux and run the unit there; "
                         "reports what is missing instead of building a toolchain")
    fz.add_argument("--checkout", help="the clone at the run's commit for --rerun (default: the project's root)")
    fz.add_argument("--timeout", type=int, default=fuzz_rerun.TIMEOUT,
                    help=f"seconds before --rerun is stopped (default {fuzz_rerun.TIMEOUT})")
    u = sub.add_parser("usage", help="Calls counted in the local usage log")
    u.add_argument("--since", default="", help="a UTC date, YYYY-MM-DD")
    u.add_argument("--caller", help="count this caller's calls alone")
    r = sub.add_parser("run", help="Run a build or test command: its log to a file, a summary")
    r.add_argument("--log", help="the log file (default: a new file under logs/agent_tools_run)")
    r.add_argument("--cwd", help="the directory to run in (default: here)")
    r.add_argument("--timeout", type=float, default=1800,
                   help="seconds before the process tree is killed; 0 for none (default 1800)")
    r.add_argument("cmd", nargs=argparse.REMAINDER, help="-- then the command and its arguments")
    v = sub.add_parser("review", help="A pull request's open review items, checked at its head")
    v.add_argument("pr", type=int)
    v.add_argument("--project", help="the projects.json project (default: the one with github)")
    v.add_argument("--head", help="the commit to check at (default: the head, through gh)")
    a = sub.add_parser("affected", help="The tests a git range's changed files name")
    a.add_argument("range", help="base..head, or base...head from their merge base")
    a.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    o = sub.add_parser("moves", help="Whether a git range only moves lines, and its new lines")
    o.add_argument("range", help="base..head, or base...head from their merge base")
    o.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    o.add_argument("--ignore-whitespace", action="store_true",
                   help="match lines with their ends trimmed and inner runs of whitespace as one")
    o.add_argument("--max-new", type=int, help="exit 1 when more added lines than this are new")
    k = sub.add_parser("conflicts", help="A merge's conflicts, dry-run with git merge-tree")
    k.add_argument("target", help="a pull request number (fetched) or a local branch or commit")
    k.add_argument("--onto", default="main", help="the branch merged in (default: main)")
    k.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    k.add_argument("--remote", default="origin")
    k.add_argument("--resolve-changelog", action="store_true",
                   help="write each conflicted CHANGELOG.md's Unreleased union to a file")
    k.add_argument("--out-dir", default=str(conflicts.DEFAULT_DIR))
    q = sub.add_parser("prs", help="Each open pull request's checks, review, hold and whose move")
    where = q.add_mutually_exclusive_group()
    where.add_argument("--repo", help="OWNER/NAME (default: the project's)")
    where.add_argument("--project", help="the projects.json project (default: the one with github)")
    e = sub.add_parser("release", help="A release's trigger and steps, a dry run: no git or GitHub "
                                       "writes")
    e.add_argument("--project", help="the projects.json project (default: the one with github)")
    e.add_argument("--version", help="X.Y.Z (default: the roadmap's first untagged release)")
    e.add_argument("--config", help="the release config (default: profiles/<project>/release.json)")
    x = sub.add_parser("fix-pr", help="A pull request's fix plan, a dry run: each step's rule "
                                      "or model input, no model call and no push")
    x.add_argument("pr", type=int)
    x.add_argument("--project", help="the projects.json project (default: the one with github)")
    x.add_argument("--config", help="the fix-pr config (default: profiles/<project>/fix_pr.json)")
    x.add_argument("--apply", action="store_true", help="run the plan, gate it and push (ADR-0059)")
    h = sub.add_parser("flake-history", help="A ctest case's or CI job's pass or fail on each recent "
                                             "commit of a branch, and a drafted flake line")
    h.add_argument("target", help="a ctest case, or a CI job's name (a matrix leg's too)")
    h.add_argument("--branch", default="main")
    h.add_argument("--runs", type=int, default=flake_history.DEFAULT_RUNS,
                   help=f"commits to read, 1 to {flake_history.MAX_RUNS} (default "
                        f"{flake_history.DEFAULT_RUNS})")
    h.add_argument("--project", help="the projects.json project (default: the one with github)")
    h.add_argument("--kind", choices=("auto", "job", "case"), default="auto")
    r = sub.add_parser("restack", help="Replay a branch onto its target without the commits a squash "
                                       "merge already put there; a dry run unless --apply")
    r.add_argument("branch", help="the stacked branch, pushed to origin or local")
    r.add_argument("--onto", default="main", help="the target branch (default main)")
    r.add_argument("--name", help="the fresh branch --apply pushes (default <branch>-restack)")
    r.add_argument("--project", help="the projects.json project (default: the one with github)")
    r.add_argument("--apply", action="store_true", help="push the fresh branch (no force) and open its pull request")
    b = sub.add_parser("brief", help="A lane's start footer from the project's lanes.json and a task file "
                                     "or a pull request")
    b.add_argument("--lane", required=True, help="the lane's name, one word")
    task = b.add_mutually_exclusive_group(required=True)
    task.add_argument("--task-file", help="a file holding the lane's task")
    task.add_argument("--pr", type=int, help="a pull request to fix: its branch, head, worktree, holding "
                                             "review items and red CI jobs, read only")
    b.add_argument("--project", help="the projects.json project (default: the one with github)")
    ow = sub.add_parser("owner", help="The lane and worktree holding a pull request's branch, read-only")
    ow.add_argument("pr", type=int)
    ow.add_argument("--project", help="the projects.json project (default: the one with github)")
    rd = sub.add_parser("round", help="One digest of a coordinator round: the coordination file, the action "
                                      "queue, each open pull request, main's CI and the file's drift")
    rd.add_argument("--project", help="the projects.json project (default: the one with github)")
    d = sub.add_parser("board", help="Edit the project's coordination table")
    d.nested = d.add_subparsers(dest="board_command")
    sr = d.nested.add_parser("set-row", help="Replace one row, found by its first cell, in place; a dry "
                                             "run when the file is tracked")
    sr.add_argument("key", help="the row's first cell, the lane name exactly")
    sr.add_argument("text", help="the Task cell's new text, or a whole row starting with |")
    sr.add_argument("--project", help="the projects.json project (default: the one with github)")
    sr.add_argument("--apply", action="store_true", help="write a tracked file too")
    sr.add_argument("--dry-run", action="store_true", help="show the diff and write nothing")
    pc = sub.add_parser("precheck", help="A project's cheap CI checks run locally on a git range, "
                                         "and clang-tidy on its changed C++")
    pc.add_argument("range", nargs="?", default="origin/main..HEAD",
                    help="base..head; head is the checkout's HEAD (default origin/main..HEAD)")
    pc.add_argument("--project", help="the projects.json project (default: the one with github)")
    pc.add_argument("--repo", help="a clone or worktree of the project (default: the project's root)")
    pc.add_argument("--compile-db", help="a compile_commands.json outside the checkout, such as a WSL build's "
                                         "(default: the project's lanes.json precheck.compile_db)")
    pc.add_argument("--install-hook", action="store_true",
                    help="print the pre-push hook for the project; with --apply, write it")
    pc.add_argument("--apply", action="store_true", help="write the hook")
    pc.add_argument("--pre-push", action="store_true",
                    help="what the hook runs: read git's pushed refs on stdin; clang-tidy that cannot run is skipped")
    _add_common(sub)
    return parser, tuple(sub.choices)


def parse(argv=None) -> argparse.Namespace:
    return build_parser()[0].parse_args(argv)


def dispatch(args) -> int:
    if args.command == "mutants":
        return mutants_command(args)
    if args.command == "findings" and args.source != "-" and not os.path.isfile(args.source):
        print(f"no such file: {args.source}", file=sys.stderr)
        return 2
    if args.command in ("ctest", "build", "tests") and not os.path.isfile(args.log):
        print(f"no such log: {args.log}", file=sys.stderr)
        return 2
    return {"ctest": ctest_command, "build": build_command, "tests": tests_command,
            "stale": stale_command, "findings": findings_command,
            "where": where_command, "ci": ci_command, "fuzz": fuzz_command, "usage": usage_command,
            "run": run_command, "review": review_command,
            "affected": affected_command, "moves": moves_command,
            "conflicts": conflicts_command, "prs": prs_command,
            "release": release_command, "fix-pr": fix_pr_command,
            "flake-history": flake_history_command, "restack": restack_command,
            "brief": brief_command, "board": board_command,
            "precheck": precheck_command, "owner": owner_command,
            "round": round_command}[args.command](args)


def main(argv=None) -> int:
    return dispatch(parse(argv))


def _input_bytes(args) -> int:
    if args is None:
        return 0
    read = getattr(args, "read_bytes", 0)
    name = getattr(args, "log", None) or getattr(args, "source", None) or getattr(args, "plan", None)
    try:
        return read + (os.path.getsize(name) if name and name != "-" else 0)
    except OSError:
        return read


def _exit_status(code) -> int:
    if code is None:
        return 0
    return code if isinstance(code, int) else 1


def _caller_flag(argv: list[str]) -> str | None:
    words = argv[:argv.index("--")] if "--" in argv else argv
    for i, word in enumerate(words):
        if word == "--caller" and i + 1 < len(words):
            return words[i + 1]
        if word.startswith("--caller="):
            return word.split("=", 1)[1]
    return None


def run(argv=None) -> int:
    """main, with one usage log line per call; the log never changes the output or the status."""
    argv = sys.argv[1:] if argv is None else list(argv)
    if (argv[:1] == ["usage"] or "--step" in argv or not all(
            hasattr(stream, "write") for stream in (sys.stdout, sys.stderr))):
        return main(argv)
    streams = (sys.stdin, sys.stdout, sys.stderr)
    counted = [usage_log.Counted(stream, keep) if stream is not None else None
               for stream, keep in zip(streams, (0, 0, usage_log.KEEP_ERR_CHARS))]
    sys.stdin, sys.stdout, sys.stderr = (c or s for c, s in zip(counted, streams))
    parser, names = build_parser()
    command = argv[0] if argv[:1] and argv[0] in names else None
    args, raised, started = None, None, time.monotonic()
    try:
        args = parser.parse_args(argv)
        status = dispatch(args)
    except SystemExit as exc:
        status = _exit_status(exc.code)
        raise
    except BaseException as exc:
        status, raised = 1, type(exc).__name__
        raise
    finally:
        sys.stdin, sys.stdout, sys.stderr = streams
        usage_log.append(usage_log.entry(
            command, _input_bytes(args) + (counted[0].bytes if counted[0] else 0), counted[1].bytes,
            counted[2].bytes, status, time.monotonic() - started, VERSION, raised,
            usage_log.caller(_caller_flag(argv)), counted[2].head),
            usage_log.log_path())
    return status


if __name__ == "__main__":
    sys.exit(run())
