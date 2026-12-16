"""The agent_tools command line, one subcommand per tool."""

import argparse
import dataclasses
import json
import os
import sys
import time
from datetime import date, datetime
from pathlib import Path

_PACKAGE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _PACKAGE]
sys.path.insert(0, str(_PACKAGE.parent))

from agent_tools import (  # noqa: E402
    VERSION,
    affected,
    board_cli,
    board_rows,
    brief,
    build_log,
    ci,
    conflicts,
    ctest_log,
    findings,
    fix_pr,
    fix_pr_plan,
    flake_history,
    followups,
    fuzz,
    fuzz_rerun,
    lane_cleanup,
    lane_config,
    lane_status,
    lanes,
    legibility,
    moves,
    mutants,
    ninja_state,
    open_claims,
    owner,
    precheck,
    precheck_hook,
    preland,
    prs,
    prune,
    prune_install,
    pytest_log,
    release,
    release_plan,
    restack,
    review,
    round_digest,
    runlog,
    turn,
    unittest_log,
    usage_log,
    where,
    why,
)
from agent_tools.cli_parser import build_parser  # noqa: E402
from agent_tools.logtext import read_log, shorten  # noqa: E402
from tasks.board import records_dir  # noqa: E402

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


def why_command(args) -> int:
    try:
        answer = why.find(args.repo, args.target, args.at)
    except (why.WhyError, review.ReviewError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"cannot answer why: {exc}", file=sys.stderr)
        return 2
    status = 2 if answer.failed else 0 if answer.pull else 1
    if args.json:
        return _json(why.as_json(answer) | {"digest": why.describe(answer)}, status)
    print("\n".join(why.describe(answer)))
    return status


def legibility_command(args) -> int:
    try:
        report = legibility.score(args.repo, args.config)
    except legibility.LegibilityError as exc:
        print(f"cannot score legibility: {exc}", file=sys.stderr)
        return 2
    status = 0 if report.passed == len(report.metrics) else 1
    if args.json:
        return _json(legibility.as_json(report) | {"digest": legibility.describe(report)}, status)
    print("\n".join(legibility.describe(report)))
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
        rep = ci.read(ghs, tgt, args.superseded)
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
            plan.pushed = restack.push(str(proj.root), plan, "origin", proj.github)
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


def followups_command(args) -> int:
    try:
        proj = review.project(args.project)
        cfg = followups.load_config(proj.name, args.config)
        answer = followups.build(str(proj.root), followups.roadmap_text(cfg), cfg, date.today(),
                                 fetch=not args.no_fetch, cache=followups.cache_path(proj.name))
    except (followups.FollowupsError, review.ReviewError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"cannot check the follow-ups: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(followups.as_json(answer) | {"digest": followups.describe(answer)}, 0)
    print("\n".join(followups.describe(answer)))
    return 0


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
    if args.board_command not in ("set-row", "check", "session", "replace"):
        print("board takes a subcommand: set-row, check, session or replace", file=sys.stderr)
        return 2
    try:
        proj = _lane_project(args.project)
        if args.board_command != "set-row":
            return (board_cli.check if args.board_command == "check" else board_cli.edit)(args, proj)
        edit = board_rows.plan(proj.root, lane_config.board(lane_config.load(proj)), args.key, args.text)
        if args.apply or not (args.dry_run or edit.tracked):
            board_rows.write(edit)
    except (lane_config.LaneConfigError, OSError, UnicodeDecodeError) as exc:
        what = "set the row" if args.board_command == "set-row" else f"{args.board_command} the board"
        print(f"cannot {what}: {exc}", file=sys.stderr)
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
        repo = args.repo or precheck.checkout_here(proj.root, proj.github or "")
        if args.install_hook:
            return _install_hook(args, repo, proj.name)
        compile_db = args.compile_db or (lane_config.precheck(proj).get("compile_db", "") if proj else "")
        shown = Path(repo).resolve().as_posix()
        if args.pre_push:
            with lane_status.marked(repo, "push", ""):
                status, lines = precheck_hook.pre_push(repo, precheck_hook.main_stdin(), compile_db)
            print("\n".join([f"repo: {shown}"] + lines))
            return status
        with lane_status.marked(repo, "range", args.range):
            results = precheck.check(repo, args.range, compile_db=compile_db)
            results += open_claims.precheck_results(repo, args.range, proj.github if proj else repo)
    except (precheck.PrecheckError, lane_config.LaneConfigError) as exc:
        print(f"cannot precheck: {exc}", file=sys.stderr)
        return 2
    status = 1 if precheck.failed(results) else 0
    if args.json:
        return _json({"repo": shown} | precheck.as_json(results), status)
    print("\n".join([f"repo: {shown}"] + precheck.describe(results)))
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


def adr_next_command(args) -> int:
    gh = None
    try:
        proj = review.project(args.project)
        gh = ci.Gh(proj.github)
        answer = open_claims.adr_next(gh, args.repo or str(proj.root), args.branch, args.dir.rstrip("/") + "/")
    except (open_claims.ClaimsError, ci.CiError, review.ReviewError, json.JSONDecodeError, KeyError,
            TypeError, ValueError) as exc:
        print(f"cannot find the next ADR number: {exc}", file=sys.stderr)
        return 2
    finally:
        args.read_bytes = gh.read_bytes if gh else 0
    out, status = open_claims.describe_adr(answer), open_claims.adr_status(answer)
    if args.json:
        return _json(open_claims.adr_json(answer) | {"digest": out}, status)
    print("\n".join(out))
    return status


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


def lane_status_command(args) -> int:
    try:
        proj = review.project(args.project)
        status = lane_status.find(proj, args.lane, branch_of=lane_status.gh_branch(proj.github))
    except (lane_status.LaneStatusError, lane_config.LaneConfigError, owner.OwnerError, review.ReviewError,
            OSError, UnicodeDecodeError) as exc:
        print(f"cannot read the lane: {exc}", file=sys.stderr)
        return 2
    code = 0 if status.tree else 1
    if args.json:
        return _json(lane_status.as_json(status), code)
    print(lane_status.describe(status))
    return code


def lanes_command(args) -> int:
    if args.cleanup or args.apply:
        return lane_cleanup.main(args, review.project)
    try:
        answer = lanes.read(review.project(args.project), show_all=args.all)
    except (lane_status.LaneStatusError, lane_config.LaneConfigError, owner.OwnerError, review.ReviewError,
            OSError, UnicodeDecodeError) as exc:
        print(f"cannot read the lanes: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(lanes.as_json(answer), 0)
    print("\n".join(lanes.describe(answer)))
    return 0


def prune_command(args) -> int:
    try:
        proj = review.project(args.project)
        if args.install:
            print("\n".join(prune_install.describe(proj.name)))
            return 0
        answer = prune.plan(proj, only=args.branch)
        lines = prune.describe(answer, args.apply)
        failed = 0
        if args.apply:
            done, failed = prune.apply(answer)
            lines += done
            prune.log(proj.name, done)
    except (prune.PruneError, review.ReviewError, OSError, UnicodeDecodeError) as exc:
        print(f"cannot prune: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json({"project": proj.name, "lines": lines, "failed": failed}, 1 if failed else 0)
    print("\n".join(lines))
    return 1 if failed else 0


def turn_command(args) -> int:
    try:
        return turn.command(args, _lane_project(args.project))
    except (turn.TurnError, lane_config.LaneConfigError, OSError) as exc:
        print(f"cannot take a turn: {exc}", file=sys.stderr)
        return 2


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
            "where": where_command, "why": why_command, "ci": ci_command,
            "legibility": legibility_command,
            "fuzz": fuzz_command, "usage": usage_command, "run": run_command,
            "review": review_command,
            "affected": affected_command, "moves": moves_command,
            "conflicts": conflicts_command, "prs": prs_command,
            "release": release_command, "fix-pr": fix_pr_command,
            "flake-history": flake_history_command, "restack": restack_command,
            "followups": followups_command,
            "brief": brief_command, "board": board_command,
            "precheck": precheck_command, "pre-land": lambda a: preland.main(a, _lane_project), "owner": owner_command, "adr-next": adr_next_command,
            "lane-status": lane_status_command, "lanes": lanes_command, "prune": prune_command,
            "round": round_command, "turn": turn_command}[args.command](args)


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
