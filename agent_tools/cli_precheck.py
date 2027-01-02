"""The precheck command: the range checks, the pre-push hook run and the hook install."""

import sys
from datetime import date
from pathlib import Path

from agent_tools import (
    blast_radius,
    lane_config,
    lane_status,
    open_claims,
    parity,
    parity_config,
    precheck,
    precheck_adr,
    precheck_caps,
    precheck_clone,
    precheck_hook,
    precheck_known,
    precheck_last,
    precheck_pass,
    precheck_quick,
    precheck_skip,
    push_notice,
    review,
    trunk,
)
from agent_tools.cli_lanes import _json, _lane_project
from tasks import dispatch_config, github_host

PUSH_ONLY = ("reuse_only", "kept", "since", "remote")


def refused(args) -> str:
    """Why the flags cannot run, before any check: --reuse-only, --kept, --since and --remote read a pushed ref line,
    so without --pre-push they would be ignored and every check would run again; empty when they can."""
    given = [f"--{name.replace('_', '-')}" for name in PUSH_ONLY if getattr(args, name, None)]
    if given and not args.pre_push:
        return (f"{', '.join(given)} {'is' if len(given) == 1 else 'are'} read only with --pre-push (the hook's pushed "
                "ref lines), and without it every check would run again: to read the last precheck's verdict without a "
                "check, run precheck --last")
    if getattr(args, "last", False) and (args.pre_push or args.install_hook):
        return "--last prints the last precheck's verdict and runs nothing: drop --pre-push and --install-hook"
    return ""


def precheck_command(args) -> int:
    why = refused(args)
    if why:
        print(f"cannot precheck: {why}", file=sys.stderr)
        return 2
    try:
        proj = _precheck_project(args)
        repo = args.repo or precheck.checkout_here(proj.root, proj.github or "")
        if getattr(args, "last", False):
            return _last(args, proj, repo)
        if args.install_hook:
            return _install_hook(args, repo, proj.name)
        if args.owner_skip is not None or args.owner_skip_clear:
            return precheck_skip.command(repo, args.owner_skip, args.why or "", args.owner_skip_clear)
        section = lane_config.precheck(proj) if proj else {}
        compile_db = args.compile_db or section.get("compile_db", "")
        if args.pre_push and args.reuse_only:
            scope, _ = pre_push_check(proj, repo, args.compile_db)
            return _reuse(repo, scope, args.remote or "", section.get("passed_records", []), getattr(args, "kept", False),
                          getattr(args, "since", None) or 0)
        clone = bool(_clone_trunk(proj))
        section, absent = precheck_clone.trim(section) if clone else (section, [])
        test_paths = tuple(section.get("test_paths", ()))
        shown = Path(repo).resolve().as_posix()
        if args.parity_report:
            print("\n".join(parity.describe_rows(parity.rows(section.get("parity") or {}, proj.github or "", _gh_for(proj)))))
            return 0
        if getattr(args, "fix_round_report", False):
            print("\n".join(precheck_quick.report(section, proj.github or "", _gh_for(proj), parity.ci_result)))
            return 0
        if args.pre_push:
            client = push_notice.client_pid()
            scope, checked = pre_push_check(proj, repo, args.compile_db)
            pushed = precheck_hook.main_stdin()
            with lane_status.marked(repo, "push", ""):
                before = precheck_last.of_push(repo, pushed, scope)
                status, lines = precheck_pass.guarded(repo, pushed, checked, scope=scope)
                after = precheck_last.of_push(repo, pushed, scope)
                shown_lines = lines + precheck_last.tail(precheck_last.logs(repo, lines, after))
                precheck_last.keep(before, after, "pre-push", status, shown_lines)
            push_notice.after(proj.name, repo, status, lines, client)
            return _print_unless_closed("\n".join([f"repo: {shown}"] + shown_lines), status)
        generated, extra, ui, flows, check_set = plan(proj, section, repo)
        scope = precheck_pass.scope(proj.name if proj else "", section, compile_db, precheck_hook.own_root(), check_set)
        spec, trunk_notes = trunk.range_spec(precheck.run_process, repo, args.range)
        with lane_status.marked(repo, "range", spec):
            before, kept = precheck_pass.ranged(repo, spec, checker=scope), precheck_last.of_range(repo, spec, scope)
            results = [precheck.Result("trunk", "note", [n]) for n in trunk_notes]
            results += precheck.check(repo, spec, compile_db=compile_db, test_paths=test_paths,
                                      generated=generated, checks=section.get("checks"), ui_sources=ui, ui_flows=flows,
                                      screens=section.get("screens"), caps=precheck_caps.options(section),
                                      trunk=precheck.trunk_ref(precheck.run_process, repo, trunk_branch(proj, "")),
                                      host=proj.github_host if proj else github_host.DEFAULT_HOST, **tidy_hosts(proj))
            results += extra(repo, spec, results) if extra else []
            results += precheck_adr.results(repo, spec, trunk=trunk_branch(proj, ""))
            results += open_claims.precheck_results(
                repo, spec, proj.github if proj else repo, host=proj.github_host if proj else github_host.DEFAULT_HOST)
            results += _blast_radius(repo, spec, proj)
            results += precheck_clone.results(repo, spec, absent) if clone else []
            precheck_pass.settle(before, precheck_pass.ranged(repo, spec, checker=scope),
                                 1 if precheck.failed(results) else 0, precheck.describe(results))
            status, verdict = _verdict(repo, spec, scope, kept, results)
    except (precheck.PrecheckError, lane_config.LaneConfigError) as exc:
        print(f"cannot precheck: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json({"repo": shown} | verdict["checks"], status)
    print("\n".join([f"repo: {shown}"] + verdict["lines"]))
    return status


def _verdict(repo: str, spec: str, scope: dict, before, results: list) -> tuple:
    """(exit, {lines, checks}) of a finished range run, its failed steps' logs written and named at the end, kept as
    this HEAD and base's verdict for precheck --last when the key read the same before the run."""
    status = 1 if precheck.failed(results) else 0
    after = precheck_last.of_range(repo, spec, scope)
    lines = precheck.describe(results)
    found = precheck_last.logs(repo, lines, after)
    lines += precheck_last.tail(found)
    checks = precheck.as_json(results) | {"failed_logs": [{"name": name, "log": path} for name, path in found]}
    precheck_last.keep(before, after, "range", status, lines, checks)
    return status, {"lines": lines, "checks": checks}


def _last(args, proj, repo: str) -> int:
    """The kept verdict of the newest finished precheck of this clean HEAD and base (the range's, else the pre-push
    run's), under the check set each would choose now; exits as that run did, 2 when none is kept. Runs no check."""
    section = lane_config.precheck(proj) if proj else {}
    compile_db = args.compile_db or section.get("compile_db", "")
    trimmed = precheck_clone.trim(section)[0] if _clone_trunk(proj) else section
    scope = precheck_pass.scope(proj.name if proj else "", trimmed, compile_db, precheck_hook.own_root(),
                                plan(proj, trimmed, repo)[4])
    spec, _ = trunk.range_spec(precheck.run_process, repo, args.range)
    push_scope, _ = pre_push_check(proj, repo, args.compile_db)
    record = precheck_last.last([precheck_last.of_range(repo, spec, scope),
                                 precheck_last.of_range(repo, f"{precheck_hook.DEFAULT_BASE}..HEAD", push_scope)])
    shown = Path(repo).resolve().as_posix()
    if args.json:
        found = {"kept": True, "heading": precheck_last.heading(record)} | record if record else {
            "kept": False, "heading": precheck_last.NONE}
        return _json({"repo": shown} | found, record["status"] if record else 2)
    if record is None:
        return _print_unless_closed(f"repo: {shown}\n{precheck_last.NONE}", 2)
    return _print_unless_closed("\n".join([f"repo: {shown}", precheck_last.heading(record)] + record["lines"]),
                                int(record.get("status", 1)))


def _offline(argv):
    return 1, "no network in the pre-push hook"


def _checks(proj, section: dict, repo: str = "", gh=None, push: bool = False):
    """(generated, extra, ui sources, ui flows) of plan."""
    return plan(proj, section, repo, gh, push)[:4]


def plan(proj, section: dict, repo: str = "", gh=None, push: bool = False):
    """(generated, extra, ui sources, ui flows, check set) of the project's precheck, the parity mode deciding the
    generated files; while the owner's skip holds for the repo, extra is its note in place of the parity build and test
    steps; `gh` answers the parity log's CI reads; `push` is the pre-push run, the only one a fix round's log records.
    The check set holds what this run decided beyond the project's config (the parity mode, the runner's quick push, the
    owner's skip), so a pass a standalone precheck stores serves a push only when both chose the same checks."""
    generated, extra, ui = section.get("generated"), None, lane_config.ui_sources(proj) if proj else []
    flows = lane_config.ui_flows(proj) if proj else []
    parity_section = section.get("parity")
    mode, quick = "", None
    if parity_section:
        mode, why = parity_config.decide(parity_section, date.today(), lambda: parity.evidence(
            parity_section, proj.github or "", gh or _gh_for(proj)))
        generated = parity_config.generated_for(generated or {}, mode)

        def extra(r, spec, prior):
            return parity.for_range(proj, r, spec, parity_section, prior, mode, why)
    if repo and precheck_quick.on(section):
        def by_steps(r, spec, prior, steps):
            return parity.for_range(proj, r, spec, {**parity_section, "steps": steps}, prior, mode, why)
        trunk, safety, label = (_trunk_and_safety(proj) if precheck_quick.quick_for(section, precheck_quick.DEFAULT)
                                else ("", (), ""))

        def labels(branch):
            return precheck_quick.pr_labels(gh or _gh_for(proj), proj.github or "", branch)
        extra = precheck_quick.extra(section, repo, by_steps if parity_section else None, push=push, trunk=trunk,
                                     safety=safety, label=label, labels=labels, mode=mode)
        found, _ = precheck_quick.decide(section, repo, trunk=trunk, safety=safety, label=label, labels=labels)
        quick = [found.push, found.since] if found else None
    skip = precheck_skip.read_repo(repo) if repo else None
    if skip is not None:
        def extra(r, spec, prior):
            return [precheck_skip.note(skip)]
    return generated, extra, ui, flows, {"parity": mode, "quick": quick, "skip": skip is not None}


def pre_push_check(proj, repo: str, compile_db: str | None = None):
    """(scope, check): the scope `precheck --pre-push` keys its pass by and its checks over pushed ref lines in repo."""
    section = lane_config.precheck(proj) if proj else {}
    compile_db = compile_db or section.get("compile_db", "")
    generated, extra, ui, flows, check_set = plan(proj, section, repo, _offline, push=True)
    scope = precheck_pass.scope(proj.name if proj else "", section, compile_db, precheck_hook.own_root(), check_set)

    def checked(pushed):
        return precheck_hook.pre_push(repo, pushed, compile_db, test_paths=tuple(section.get("test_paths", ())),
                                      generated=generated, checks=section.get("checks"), extra=with_adr(extra, trunk_branch(proj, "")), ui_sources=ui,
                                      ui_flows=flows, screens=section.get("screens"), caps=precheck_caps.options(section),
                                      trunk=trunk_branch(proj, ""), **tidy_hosts(proj))

    return scope, checked


def tidy_hosts(proj) -> dict:
    """The check's lanes and project when the project has a lanes.json, whose hosts.steps.tidy may put clang-tidy on
    a hosts.json host; none without one."""
    path = proj.profile / "lanes.json" if proj is not None and getattr(proj, "profile", None) is not None else None
    return {"lanes": path, "project": proj.name} if path is not None and path.is_file() else {}


def trunk_branch(proj, default: str = "main") -> str:
    """The project's trunk from its dispatch config, else `default`: main for adr-next and adr-reserve, empty for the
    precheck's ADR check, which then reads the range's left side."""
    if proj is None:
        return default
    if _clone_trunk(proj):
        return _clone_trunk(proj)
    try:
        return dispatch_config.load(proj.name).trunk
    except (dispatch_config.DispatchError, OSError, ValueError, KeyError):
        return default


def _clone_trunk(proj) -> str:
    """The trunk a run_in clone's reduced projects file names, empty for any other project."""
    trunk = getattr(proj, "clone_trunk", "")
    return trunk if isinstance(trunk, str) else ""


def _trunk_and_safety(proj):
    """(the project's trunk, its safety globs, its safety label) from its dispatch config, the default push's safety
    rule; empty when the config cannot be read, which keeps the push full."""
    if proj is None:
        return "", (), ""
    try:
        cfg = dispatch_config.load(proj.name)
    except (dispatch_config.DispatchError, OSError, ValueError, KeyError):
        return "", (), ""
    return cfg.trunk, tuple(cfg.safety_globs), cfg.safety_label or ""


def with_adr(extra, trunk: str = ""):
    """`extra` (or nothing) followed by the new-ADR-number check against the dispatch `trunk` branch, so the pre-push
    run, whose pushed ranges all start at origin/main, names adr-reserve too."""
    def both(r, spec, prior):
        return (extra(r, spec, prior) if extra else []) + precheck_adr.results(r, spec, trunk=trunk)
    return both


def _reuse(repo: str, scope: dict, remote: str = "", records: list | None = None, kept: bool = False,
           since: float = 0) -> int:
    """0 when the pushed refs need no check: known (precheck_known) or a pass of them in the window, which `kept` widens
    from 15 minutes to any pass still kept (a day), stamped at or after `since` (epoch seconds); else 1."""
    lines = precheck_hook.main_stdin()
    shown = Path(repo).resolve().as_posix()
    why = precheck_known.known(repo, lines, remote, records or [])
    if why:
        return _print_unless_closed(f"repo: {shown}\nprecheck: not run, {why}", 0)
    if not precheck_pass.reuse(repo, lines, scope=scope, window=precheck_pass.KEEP if kept else precheck_pass.WINDOW,
                               since=since):
        return 1
    since = "the last day" if kept else "the last 15 minutes"
    return _print_unless_closed(f"repo: {shown}\nprecheck: this HEAD passed at this base and check set in {since} "
                                "(a precheck or an earlier push); not checked again", 0)


def _blast_radius(repo: str, spec: str, proj) -> list:
    if proj is None:
        return []
    try:
        base, head, _ = precheck.resolve_range(precheck.run_process, repo, spec)
        found = blast_radius.block(proj.name, precheck.changed_files(precheck.run_process, repo, base, head),
                                   precheck.Result)
    except precheck.PrecheckError:
        return []
    return [found] if found else []


def _print_unless_closed(text: str, status: int) -> int:
    try:
        print(text)
    except OSError:
        pass
    return status


def _gh(argv, host: str = github_host.DEFAULT_HOST):
    return precheck.run_process(argv, ".", github_host.gh_overlay(host) or None)


def _gh_for(proj):
    """The gh runner for the project's github_host."""
    return lambda argv: _gh(argv, proj.github_host)


def _precheck_project(args):
    if args.project:
        return _lane_project(args.project, github=False)
    try:
        here = review.project_of_checkout(args.repo or ".")
    except review.ReviewError as exc:
        raise lane_config.LaneConfigError(str(exc)) from None
    if here is not None:
        return here
    skipping = getattr(args, "owner_skip", None) is not None or getattr(args, "owner_skip_clear", False)
    if args.repo and skipping and not getattr(args, "install_hook", False):
        return None
    if args.repo:
        raise lane_config.LaneConfigError(f"{args.repo} is in no projects.json project: pass --project")
    return _lane_project(None, github=False)


def _install_hook(args, repo: str, project: str) -> int:
    done = precheck_hook.install(repo, project, args.apply)
    if args.json:
        return _json({"path": str(done.path), "written": done.written, "hook": done.text, "note": done.note}, 0)
    print(done.text if not done.written else "", end="")
    print(done.note)
    return 0


