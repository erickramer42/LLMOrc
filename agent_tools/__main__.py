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
    adr_reserve,
    affected,
    asks_count,
    backup_remote,
    build_log,
    changes,
    check_candidates,
    ci,
    ci_cost,
    clear_stale,
    config_check,
    conflicts,
    context_cost,
    coord,
    ctest_log,
    doc_check,
    features,
    findings,
    fix_pr,
    fix_pr_plan,
    flake_history,
    followups,
    fuzz,
    fuzz_rerun,
    gpu_stop,
    grades,
    land,
    lane_gates,
    lane_open,
    legibility,
    measure,
    mistakes,
    moves,
    mutants,
    mutate_changed,
    ninja_state,
    notes_sweep,
    open_claims,
    outcome_report,
    precheck,
    preland,
    prs,
    pytest_log,
    reap,
    release,
    release_plan,
    report_bug,
    restack,
    review,
    roadmap,
    router,
    rule_checks,
    rules_map,
    runlog,
    state_backup,
    state_restore,
    sweeps,
    task_tokens,
    unittest_log,
    usage_log,
    where,
    where_clangd,
    where_multi,
    why,
)
from agent_tools.cli_batch import batch_command  # noqa: E402
from agent_tools.cli_lanes import (  # noqa: E402
    _json,
    _lane_project,
    board_command,
    brief_command,
    health_command,
    health_digest_command,
    lane_status_command,
    lanes_command,
    owner_command,
    prune_command,
    round_command,
    start_command,
    tidy_command,
    turn_command,
    ui_run_command,
)
from agent_tools.cli_parser import build_parser  # noqa: E402
from agent_tools.cli_precheck import precheck_command, trunk_branch  # noqa: E402
from agent_tools.cli_prose import pr_create_command, prose_check_command, unslop_command  # noqa: E402
from agent_tools.logtext import read_log, shorten  # noqa: E402
from agent_tools.weekly_cleanup import main as weekly_cleanup_command  # noqa: E402
from tasks import dispatch_config, github_host, pr_watch  # noqa: E402
from tasks.board import Board, records_dir  # noqa: E402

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
    lines = read_log(log)
    digest = tests_digest(log, lines)
    if digest is None:
        run = ctest_log.parse(lines)
        if run.results or run.total is not None:
            return _answer(args, *ctest_digest(log, lines, None, "Release", True))
        print(f"no pytest, unittest or ctest results in {log.name}: a build log reads with "
              f"agent_tools build {args.log}", file=sys.stderr)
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


def where_multi_command(args) -> int:
    try:
        shown, sections = where_multi.run(args.repo, args.commit, args.symbol, args.grep, args.read, args.paths, args.cap,
                                          args.clangd)
    except where.WhereError as exc:
        print(f"cannot answer where: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(where_multi.as_json(shown, sections, args.cap), shown.status)
    print("\n".join(shown.lines))
    return shown.status


def where_command(args) -> int:
    if len(args.symbol) != 1 or args.grep or args.read:
        if not (args.symbol or args.grep or args.read):
            print("cannot answer where: name a symbol, a --grep pattern or a --read file", file=sys.stderr)
            return 2
        return where_multi_command(args)
    try:
        answer = where.find(args.repo, args.symbol[0], args.commit or "HEAD")
    except where.WhereError as exc:
        print(f"cannot answer where: {exc}", file=sys.stderr)
        return 2
    status = 0 if answer.definitions else 1
    if not (answer.definitions or answer.callers or answer.tests or answer.left_out):
        print(f"no {args.symbol[0]} in the code files at {answer.commit[:12]}", file=sys.stderr)
        return 1
    answer, notes = where_clangd.refine(args.repo, answer, args.clangd)
    if args.json:
        return _json(where.as_json(answer) | {"digest": where.describe(answer) + notes, "clangd": notes}, status)
    print("\n".join(where.describe(answer) + notes))
    return status


def why_command(args) -> int:
    try:
        here = review.project_of_checkout(args.repo)
        answer = why.find(args.repo, args.target, args.at, host=here.github_host if here else github_host.DEFAULT_HOST)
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


def _ci_host(args) -> str:
    """The github_host of the project --project names, else of the one the working folder belongs to; the default host for none."""
    try:
        return review.project(args.project).github_host
    except review.ReviewError:
        return github_host.DEFAULT_HOST


def ci_command(args) -> int:
    ghs = []
    try:
        host = _ci_host(args)
        tgt = ci.target(args.pr, host)
        ghs = [ci.Gh(repo, host=host) for repo in _ci_repos(args, tgt)]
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


def _hold_of(gh, pull: dict) -> str | None:
    if pull.get("state") != "open":
        return None
    try:
        _, proj = prs.resolve(gh.name, None)
        return pr_watch.holds(Board(records_dir() / "tasks"), proj.name).get(int(pull["number"])) if proj else None
    except (prs.PrsError, prs.TaskError, OSError, ValueError):
        return None


def ci_cost_command(args) -> int:
    ghs = []
    if bool(args.pr) == bool(args.since):
        print("pass one pull request, or --since DATE", file=sys.stderr)
        return 2
    if not 1 <= args.limit <= ci_cost.MAX_LIMIT:
        print(f"--limit is 1 to {ci_cost.MAX_LIMIT}", file=sys.stderr)
        return 2
    try:
        host = _ci_host(args)
        ghs = [ci.Gh(repo, host=host) for repo in _ci_repos(args, ci.target(args.pr, host) if args.pr else ci.Target(0))]
        if args.pr:
            gh, pull, notes = ci_cost.target_pull(ghs, args.pr, host)
            cost = ci_cost.read(gh, pull, _hold_of(gh, pull))
            cost.notes = notes
            out, data = ci_cost.describe(cost), ci_cost.as_json(cost)
        else:
            gh = ghs[0]
            pulls, truncated = ci_cost.merged_since(gh, args.since, args.limit)
            costs = [ci_cost.read(gh, pull) for pull in pulls]
            out = ci_cost.describe_summary(costs, args.since, truncated, gh.name)
            data = ci_cost.summary_json(costs, args.since, truncated, gh.name)
    except (ci.CiError, review.ReviewError, json.JSONDecodeError, KeyError, TypeError,
            ValueError) as exc:
        print(f"cannot read the CI cost: {exc}", file=sys.stderr)
        return 2
    finally:
        args.read_bytes = sum(gh.read_bytes for gh in ghs)
    if args.json:
        return _json(data | {"digest": out}, 0)
    print("\n".join(out))
    return 0


def fuzz_command(args) -> int:
    ghs = []
    try:
        proj = review.project(args.project)
        config = fuzz.load_config(proj)
        tgt = ci.target(args.pr, proj.github_host)
        ghs = [ci.Gh(repo, host=proj.github_host) for repo in _ci_repos(args, tgt)]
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
                      "callers": usage_log.as_json(tallies), "misuse": usage_log.misuse_json(tallies),
                      "digest": out}, 0)
    print("\n".join(out))
    return 0


def review_command(args) -> int:
    try:
        proj = review.project(args.project)
        head, state = (args.head, "head given") if args.head else review.pull_head(
            proj.github, args.pr, None, proj.github_host)
        repo = review.repo_at(proj, head)
        rep = review.report(proj.github, args.pr, state, repo)
    except (review.ReviewError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"cannot list review items: {exc}", file=sys.stderr)
        return 2
    status = 1 if any(i.state in review.UNSETTLED for i in rep.items) else 0
    running = args.pr in prs.fixing(proj)
    if args.json:
        return _json(review.as_json(rep) | {"fix_running": running, "digest": review.describe(rep)}, status)
    if args.holds:
        print("\n".join(review.describe_holds(rep)))
        return status
    print("\n".join(review.describe(rep) + ([prs.FIX_RUNNING] if running else [])))
    return status


def prs_command(args) -> int:
    gh = None
    try:
        github, proj = prs.resolve(args.repo, args.project)
        gh = prs.Gh(github, None, proj.github_host if proj else github_host.DEFAULT_HOST)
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
        gh = release.Gh(proj.github, None, proj.github_host)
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
        run.journal = apply.journal_for(records_dir() / "fix_pr", proj.name, facts)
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
    if not stopped:
        run.journal.remove()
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
        gh = ci.Gh(proj.github, host=proj.github_host)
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


def _failed_cases(args, rows, read: int, unread_runs: int) -> int:
    """Exit 1 with a failed case or a red run whose logs went unread: the window is not shown clean."""
    out = flake_history.describe_failed(rows, read, args.branch, unread_runs)
    status = 1 if rows or unread_runs else 0
    if args.json:
        return _json({"branch": args.branch, "commits": read, "unread_runs": unread_runs,
                      "cases": [dataclasses.asdict(r) for r in rows], "digest": out}, status)
    print("\n".join(out))
    return status


def flake_history_command(args) -> int:
    gh = None
    if args.runs < 1:
        print(f"--runs is 1 to {flake_history.MAX_RUNS}", file=sys.stderr)
        return 2
    if args.runs > flake_history.MAX_RUNS:
        print(f"--runs {args.runs} is past {flake_history.MAX_RUNS}: reading {flake_history.MAX_RUNS}", file=sys.stderr)
        args.runs = flake_history.MAX_RUNS
    if args.target is None and args.kind == flake_history.JOB:
        print("--kind job needs a job's name: agent_tools ci <pr> names the failed ones", file=sys.stderr)
        return 2
    try:
        proj = review.project(args.project)
        gh = ci.Gh(proj.github, host=proj.github_host)
        if args.target is None:
            return _failed_cases(args, *flake_history.failed_cases(gh, args.branch, args.runs))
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
        gh = ci.Gh(proj.github, host=proj.github_host)
        plan = restack.build(str(proj.root), gh, proj.github, args.branch, args.onto, args.name, "origin")
        if args.apply and plan.tip:
            plan.pushed = restack.push(str(proj.root), plan, "origin", proj.github)
            try:
                plan.opened = restack.open_pull(proj.github, plan, None, proj.github_host) if plan.old else ""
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
        answer = followups.build_lines(str(proj.root), followups.read_lines(proj.name, cfg), cfg, date.today(),
                                       fetch=not args.no_fetch, cache=followups.cache_path(proj.name))
    except (followups.FollowupsError, review.ReviewError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"cannot check the follow-ups: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(followups.as_json(answer) | {"digest": followups.describe(answer)}, 0)
    print("\n".join(followups.describe(answer)))
    return 0


def adr_next_command(args) -> int:
    gh = None
    try:
        proj = review.project(args.project)
        gh = ci.Gh(proj.github, host=proj.github_host)
        answer = open_claims.adr_next(gh, args.repo or str(proj.root), args.branch or trunk_branch(proj),
                                      tuple(d.rstrip("/") + "/" for d in args.dir) if args.dir else open_claims.ADR_DIR)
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


def adr_reserve_command(args) -> int:
    try:
        proj = review.project(args.project)
        repo = args.repo or os.getcwd()
        state = Path(args.state_dir) if args.state_dir else dispatch_config.load(proj.name).state_dir
        branch = args.branch or trunk_branch(proj)
        note = "" if args.no_fetch else adr_reserve.fetch(repo)
        found = adr_reserve.reserve(repo, adr_reserve.item_of(precheck.run_process, repo, args.item), f"origin/{branch}",
                                    state)
    except (adr_reserve.ReserveError, dispatch_config.DispatchError, review.ReviewError, OSError, ValueError,
            KeyError) as exc:
        print(f"cannot reserve an ADR number: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(adr_reserve.as_json(found, note) | {"digest": adr_reserve.describe(found, note)}, 0)
    print("\n".join(adr_reserve.describe(found, note)))
    return 0


def parse(argv=None) -> argparse.Namespace:
    return build_parser()[0].parse_args(argv)


ALIASES = {"lane-status": "lanes <lane>", "prune": "tidy --prune", "unslop": "prose-check --lines RANGE",
           "health": "start --health"}


def dispatch(args) -> int:
    if args.command in ALIASES:
        print(f"agent_tools: {args.command} is now `{ALIASES[args.command]}`; the old name stays an alias", file=sys.stderr)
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
            "where": where_command, "why": why_command, "ci": ci_command, "ci-cost": ci_cost_command,
            "legibility": legibility_command,
            "fuzz": fuzz_command, "usage": usage_command, "run": run_command,
            "review": review_command,
            "affected": affected_command, "moves": moves_command, "unslop": unslop_command,
            "prose-check": prose_check_command, "pr-create": pr_create_command, "weekly-cleanup": weekly_cleanup_command, "backup-remote": backup_remote.main, "state-backup": state_backup.main, "state-restore": state_restore.main, "sweeps": sweeps.main,
            "conflicts": conflicts_command, "prs": prs_command,
            "release": release_command, "fix-pr": fix_pr_command,
            "flake-history": flake_history_command, "restack": restack_command, "land": land.main,
            "followups": followups_command,
            "brief": brief_command, "board": board_command,
            "precheck": precheck_command, "pre-land": lambda a: preland.main(a, lambda name: _lane_project(name, github=False)), "mutate-changed": lambda a: mutate_changed.main(a, _lane_project), "owner": owner_command, "adr-next": adr_next_command, "adr-reserve": adr_reserve_command,
            "lane-gate": lane_gates.main, "lane": lane_open.main, "coord": coord.main, "lane-status": lane_status_command, "lanes": lanes_command, "prune": prune_command, "tidy": tidy_command,
            "round": round_command, "changes": changes.main, "turn": turn_command, "ui-run": ui_run_command, "health": health_command, "health-digest": health_digest_command,
            "rules-map": rules_map.main, "context-cost": context_cost.main, "rule-check": rule_checks.main, "roadmap": roadmap.main, "report-bug": report_bug.main, "measure": measure.main, "task-tokens": task_tokens.main, "mistakes": mistakes.main, "check-candidates": check_candidates.main, "grades": grades.main, "router": router.main, "doc-check": doc_check.main, "config-check": config_check.main, "features": features.main,
            "reap": reap.main, "clear-stale": clear_stale.main, "start": start_command, "batch": batch_command,
            "outcome-report": outcome_report.main, "asks-count": asks_count.main, "notes-sweep": notes_sweep.main, "gpu-stop": gpu_stop.main}[args.command](args)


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
