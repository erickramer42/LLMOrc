"""Short answers for agents about builds, tests and findings. Text on
stdout (JSON with --json). Exit status: 0 nothing failed (or nothing stale,
no mutant survived), 1 failures, stale binaries or survivors found, 2 usage
error or unreadable input, 3 a mutated file could not be restored.

    python -m agent_tools ctest <log> [--build-dir B] [--config Release] [--no-stale]
    python -m agent_tools build <log> [--build-dir B]
    python -m agent_tools tests <log>
    python -m agent_tools stale --build-dir B [--config Release] [target ...]
    python -m agent_tools findings <file or -> --repo R [--commit HEAD]
    python -m agent_tools mutants <plan.json> --worktree W [--no-baseline]
    python -m agent_tools mutants --recover --worktree W
    python -m agent_tools where <symbol> [--repo R] [--commit HEAD]
    python -m agent_tools ci <pr> [--repo .] [--superseded] [--errors]
    python -m agent_tools usage [--since YYYY-MM-DD]

ctest reads the build directory from the log's "Test project" line unless
--build-dir is given, and checks each failed test's binary for staleness.
ctest and build also digest any Python unittest and pytest runs in the log;
tests reads those alone, for a project without ctest, and exits 2 when the
log holds none.
stale takes test names or binary paths; with none, every test binary of the
config. findings checks each finding's quote and backticked names against
the repository at the commit (text whose cites read path:line followed by
a backticked quote, or a JSON list of {claim, file, line, quote}). mutants
runs a plan (agent_tools/mutants.py says its format and rules) and is the
one command that writes in the project: the mutated file, always restored.
where names a symbol's definitions, callers and tests with file:line at the
commit (C, C++, QML and Python, from git objects, no checkout needed); it
exits 1 when nothing at the commit defines the symbol, and 2 when the
repository or commit cannot be read.
ci reads a pull request's CI through gh, GET only: each workflow's newest
run, and for a red one each failing job with its first error line and a
class (infra, refusal, real, rollup, other); a red run a newer run
superseded is named, its jobs read only with --superseded or while the
newer run is still running. With --errors each such job also names its
failing step and gives a few lines of context around its first error,
about 1 KB in all. It exits 1 when a workflow's newest run is red, and 2
when gh fails or the branch has no workflow runs.
Each call but usage appends one line to a local usage log (usage_log.py
says where and what); usage counts it.
From any directory, `python <repo>/agent_tools` works the same.
"""

import argparse
import dataclasses
import json
import os
import sys
import time
from pathlib import Path

_PACKAGE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _PACKAGE]
sys.path.insert(0, str(_PACKAGE.parent))

from agent_tools import (VERSION, build_log, ci, ctest_log, findings, mutants,  # noqa: E402
                         ninja_state, pytest_log, unittest_log, usage_log, where)
from agent_tools.logtext import read_log  # noqa: E402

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


def ctest_command(args) -> int:
    log = Path(args.log)
    lines = read_log(log)
    run = ctest_log.parse(lines)
    failed = run.failures()
    # A Python test run under ctest is already digested as its ctest failure
    py_runs, pt_runs = _python_runs(lines, [result.output for result in failed])
    tree = None if args.no_stale else _tree(args.build_dir or run.project)
    out = [_ctest_header(run, log)]
    stale_found = False
    for result in failed[:_MAX_FAILURES]:
        out += ctest_log.describe(result)
        if tree is not None:
            lines, stale = _binary_lines(tree, result.name, args.config, log)
            stale_found |= stale
            out += lines
    if len(failed) > _MAX_FAILURES:
        rest = failed[_MAX_FAILURES:]
        out.append(f"... {len(rest)} more failed: " + ", ".join(r.name for r in rest[:30]))
    if run.not_run:
        names = ", ".join(f"{n} ({why})" for _, n, why in run.not_run[:_MAX_NOT_RUN])
        more = len(run.not_run) - _MAX_NOT_RUN
        out.append(f"not run: {names}" + (f", +{more} more" if more > 0 else ""))
    if failed and tree is None and not args.no_stale:
        out.append("stale check skipped: no build directory (pass --build-dir)")
    if stale_found:
        out.append("a failed test's binary is stale now: rebuild before reading these failures")
    if tree is not None and failed and ninja_state.build_running(tree):
        out.append("a build is running in this tree: the stale check may change when it ends")
    if (py_runs or pt_runs) and not run.results and run.total is None:
        out = [f"log {log.name} ({_kb(log)}): no ctest results, {_runs_named(py_runs, pt_runs)}"]
    any_failed = _with_python(out, py_runs, pt_runs, bool(failed))
    if args.json:
        return _json({"failed": [dataclasses.asdict(r) | {"first_error": ctest_log.first_error(
            r.output) if r.output else []} for r in failed],
            "unittest": [dataclasses.asdict(r) for r in py_runs],
            "pytest": [dataclasses.asdict(r) for r in pt_runs], "digest": out},
            1 if any_failed else 0)
    print("\n".join(out))
    return 1 if any_failed else 0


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


def build_command(args) -> int:
    log = Path(args.log)
    lines = read_log(log)
    run = build_log.parse(lines)
    py_runs, pt_runs = _python_runs(lines, [])
    failed = bool(run.steps or run.loose)
    head = (f"build {log.name} ({_kb(log)}): {len(run.steps)} failed steps, "
            f"{run.warnings} warning lines")
    out = [head] + build_log.describe(run)
    if run.stopped:
        out.append(run.stopped)
    tree = _tree(args.build_dir)
    if tree is not None:
        for step in run.steps[:5]:
            target = tree.path(step.target)
            if target in tree.edges and "LINKER" in tree.edges[target].rule:
                out += ninja_state.describe(tree, ninja_state.check(tree, target))
    failed = _with_python(out, py_runs, pt_runs, failed)
    if args.json:
        return _json({"steps": [dataclasses.asdict(s) for s in run.steps],
                      "other_errors": [dataclasses.asdict(e) for e in run.loose[:50]],
                      "warnings": run.warnings,
                      "unittest": [dataclasses.asdict(r) for r in py_runs],
                      "pytest": [dataclasses.asdict(r) for r in pt_runs], "digest": out},
                     1 if failed else 0)
    print("\n".join(out))
    return 1 if failed else 0


def tests_command(args) -> int:
    log = Path(args.log)
    py_runs, pt_runs = _python_runs(read_log(log), [])
    if not (py_runs or pt_runs):
        print(f"no pytest or unittest results in {log.name}", file=sys.stderr)
        return 2
    out = [f"tests {log.name} ({_kb(log)}): {_runs_named(py_runs, pt_runs)}"]
    failed = _with_python(out, py_runs, pt_runs, False)
    if args.json:
        return _json({"unittest": [dataclasses.asdict(r) for r in py_runs],
                      "pytest": [dataclasses.asdict(r) for r in pt_runs], "digest": out},
                     1 if failed else 0)
    print("\n".join(out))
    return 1 if failed else 0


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


def ci_command(args) -> int:
    try:
        gh = ci.Gh(args.repo)
    except ci.CiError as exc:
        print(f"cannot read CI: {exc}", file=sys.stderr)
        return 2
    try:
        rep = ci.report(gh, args.pr, args.superseded)
    except (ci.CiError, json.JSONDecodeError, KeyError, TypeError) as exc:
        print(f"cannot read CI: {exc}", file=sys.stderr)
        return 2
    finally:
        args.read_bytes = gh.read_bytes
    if not rep.flows:
        print(f"no workflow runs on {rep.branch}", file=sys.stderr)
        return 2
    if args.errors:
        ci.fit_context(rep, ci.ERRORS_BYTES)
    out = ci.describe(rep, args.errors)
    status = 1 if any(f.red_now for f in rep.flows) else 0
    if args.json:
        return _json(ci.as_json(rep, args.errors) | {"digest": out}, status)
    print("\n".join(out))
    return status


def usage_command(args) -> int:
    path = usage_log.log_path()
    if path is None:
        print(f"the usage log is off ({usage_log.ENV}=off)", file=sys.stderr)
        return 2
    if not path.is_file():
        print(f"usage {path}: no calls logged")
        return 0
    try:
        tallies, bad = usage_log.read(path, args.since)
    except OSError as exc:
        print(f"cannot read the usage log: {exc}", file=sys.stderr)
        return 2
    out = usage_log.describe(tallies, bad, path, args.since)
    if args.json:
        return _json({"log": str(path), "unreadable_lines": bad,
                      "commands": usage_log.as_json(tallies), "digest": out}, 0)
    print("\n".join(out))
    return 0


def _json(payload: dict, status: int) -> int:
    payload["version"] = VERSION
    print(json.dumps(payload, indent=1, default=str))
    return status


def parse(argv=None) -> argparse.Namespace:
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
    g.add_argument("pr", type=int)
    g.add_argument("--repo", default=".", help="a checkout, or OWNER/NAME (default: here)")
    g.add_argument("--superseded", action="store_true",
                   help="also read the jobs of a red run a newer run superseded")
    g.add_argument("--errors", action="store_true",
                   help="each failed job's step and a few lines around its first error")
    u = sub.add_parser("usage", help="Calls counted in the local usage log")
    u.add_argument("--since", default="", help="a UTC date, YYYY-MM-DD")
    for p in (c, b, t, s, f, m, w, g, u):
        p.add_argument("--json", action="store_true")
    return parser.parse_args(argv)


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
            "where": where_command, "ci": ci_command, "usage": usage_command}[args.command](args)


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


def run(argv=None) -> int:
    """main, with one usage log line per call; the log never changes the output or the status."""
    argv = sys.argv[1:] if argv is None else list(argv)
    if (argv[:1] == ["usage"] or "--step" in argv or not all(
            hasattr(stream, "write") for stream in (sys.stdout, sys.stderr))):
        return main(argv)
    streams = (sys.stdin, sys.stdout, sys.stderr)
    counted = [usage_log.Counted(stream) if stream is not None else None for stream in streams]
    sys.stdin, sys.stdout, sys.stderr = (c or s for c, s in zip(counted, streams))
    command, args, raised, started = (argv[:1] or [None])[0], None, None, time.monotonic()
    try:
        args = parse(argv)
        command = args.command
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
            counted[2].bytes, status, time.monotonic() - started, VERSION, raised),
            usage_log.log_path())
    return status


if __name__ == "__main__":
    sys.exit(run())
