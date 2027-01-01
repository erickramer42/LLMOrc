"""The task board's command line."""

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from llmorch.profiles import ProfileError
from tasks import (
    board_handoff,
    change_land,
    change_record,
    ci_block,
    commit_freeze,
    dispatch,
    escape_loop,
    gh_webhook,
    gh_webhook_service,
    github_host,
    hook_probe,
    job_guard,
    job_install,
    keeper,
    local_ci,
    main_ci,
    merge_review,
    pool_budget,
    post_text,
    pr_actions,
    pr_check_pass,
    pr_ci,
    pr_decide,
    pr_hand_check,
    pr_hold_clear,
    pr_notify,
    pr_reapprove,
    pr_review,
    pr_scorecard,
    pr_service,
    pr_stall,
    pr_verify,
    pr_watch,
    profile_init,
    routes_plan,
    run_queue,
    scratch_run,
    service_restart,
    services_install,
    stop_writes,
    trunk_watch,
    worker_pool,
)
from tasks.board import Board, TaskError
from tasks.board_records import AGING_MINUTES
from tasks.kinds import SECOND_READ
from tasks.pr_github import GitHub
from tasks.projects import ProjectError, rules_for_paths


def _load(path: str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tasks",
                                     description="Post work for another agent and read "
                                                 "its checked answer.")
    sub = parser.add_subparsers(dest="command", required=True)
    _board_parsers(sub)
    _pr_parsers(sub)
    _watch_parsers(sub)
    _session_parsers(sub)
    dispatch.add_parser(sub)
    change_record.add_parser(sub)
    change_land.add_parser(sub)
    hook_probe.add_parser(sub)
    trunk_watch.add_parser(sub)
    commit_freeze.add_parser(sub)
    scratch_run.add_parser(sub)
    run_queue.add_parser(sub)
    _pool_parsers(sub)
    _hand_off_parsers(sub)
    _restart_parser(sub)
    for name in job_install.COMMANDS:
        _install_flags(sub.choices[name])
    pi = sub.add_parser("profile-init", help="Draft a profile, its index and its projects.json "
                        "entry from a repository")
    pi.add_argument("repo", help="the repository's folder")
    pi.add_argument("--name", required=True, help="the profile's and the project's name")
    return parser


def _profile_init(args) -> int:
    try:
        out = profile_init.init(args.repo, args.name)
    except profile_init.NameTaken as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    except (profile_init.InitError, job_guard.JobRefused, ProjectError, ProfileError, OSError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def _restart_parser(sub) -> None:
    sr = sub.add_parser("service-restart", help="Start a service of a project again through its own scheduled task (its run "
                        "ended, then run again) and say whether it answers; a dry run unless --apply with --reason; refused "
                        "to a dispatcher job; logged with who, when and why")
    sr.add_argument("--project", required=True)
    sr.add_argument("--service", required=True, metavar="NAME", help="one of " + ", ".join(service_restart.NAMES))
    sr.add_argument("--apply", action="store_true", help="restart it; needs --reason")
    sr.add_argument("--reason", metavar="WHY", help="why, kept in mcp_records/recovery_log.jsonl with who and when")


def _board_parsers(sub) -> None:
    s = sub.add_parser("submit", help="Post a task")
    s.add_argument("--project", required=True)
    s.add_argument("--kind", default=SECOND_READ)
    s.add_argument("--commit", required=True, help="the work branch's commit")
    s.add_argument("--findings", help="a JSON file: the findings (second_read)")
    s.add_argument("--base", help="the commit the diff starts from (large_diff_read)")
    s.add_argument("--files", nargs="+", default=[],
                   help="more files to list beyond the findings' own")
    s.add_argument("--question", default="")
    s.add_argument("--caller", default="cli")
    s.add_argument("--workers", nargs="+", default=None, metavar="PATTERN",
                   help="only workers whose names match one of these may claim it")
    s.add_argument("--pair", nargs=2, metavar="PATTERN",
                   help="post it twice: side A held for the first pattern, side B for the second")
    rv = sub.add_parser("reserve", help="Hold open tasks for workers matching a pattern")
    rv.add_argument("task_ids", nargs="+")
    rv.add_argument("--workers", nargs="+", required=True, metavar="PATTERN")
    ls = sub.add_parser("list", help="List tasks, newest first; for a worker, pull request "
                        f"reads and tasks posted {AGING_MINUTES // 60} hours ago or more "
                        "first, then the rest, each oldest first")
    ls.add_argument("--state")
    ls.add_argument("--limit", type=int, default=20)
    ls.add_argument("--claimable-by", metavar="WORKER",
                    help="only the tasks this worker may claim")
    ls.add_argument("--finished-since", metavar="UTC",
                    help="only the tasks finished at or after this time, YYYY-MM-DDTHH:MM:SSZ")
    ls.add_argument("--poster", metavar="PATTERN",
                    help="only the tasks whose submit --caller matches this pattern")
    g = sub.add_parser("get", help="A task's state and, once done, its checked result")
    g.add_argument("task_id")
    g.add_argument("--wait", type=float, default=0, help="seconds to wait for it to finish")
    g.add_argument("--caller-tokens", type=int, help="tokens this session spent on the task")
    w = sub.add_parser("withdraw", help="Take open or claimed tasks off the board")
    w.add_argument("task_ids", nargs="+")
    w.add_argument("--reason", required=True, help="why, kept in each record")
    c = sub.add_parser("claim", help="Claim a task as its worker")
    c.add_argument("task_id")
    c.add_argument("--worker", default="cli")
    r = sub.add_parser("submit-result", help="Send a claimed task's answer")
    r.add_argument("task_id")
    r.add_argument("items", help="a JSON file: the answer's items")
    r.add_argument("--worker", default="cli")
    r.add_argument("--note", default="", help="one line naming each changed file read (large_diff_read)")


def _pr_parsers(sub) -> None:
    ps = sub.add_parser("pr-submit", help="Post a read of a pull request's change")
    pv = sub.add_parser("pr-review", help="Post a pull request's checked read as a review")
    pa = sub.add_parser("pr-reapprove", help="Approve fix commits that touch only an approval's concern files, "
                        "or a head the approval carries to across a merge of main")
    pd = sub.add_parser("pr-decide", help="Record an owner decision on a review item (ADR-0158): it joins the "
                        "pr-decide record and the decisions log and stops holding; nothing is written to the board or posted to GitHub")
    pd.add_argument("--item", type=int, required=True, help="the item's number in agent_tools review")
    pd.add_argument("--why", required=True, help="the decision, in one or two sentences")
    pc = sub.add_parser("pr-hold-clear", help="Clear a review item the coordinator refuted by hand at the head (ADR-0165); "
                        "a new head reopens it, a safety pull request is refused")
    pc.add_argument("--item", type=int, required=True, help="the item's number in agent_tools review")
    pc.add_argument("--reason", required=True, help="why it does not hold, one line")
    pc.add_argument("--quote", required=True, help="the refuting text, verbatim from the file at the head")
    pc.add_argument("--file", help="the file the quote is in, the item's own by default")
    pk = sub.add_parser("pr-check-pass", help="Pass one of LLMOrc's own checks that refused a non-safety pull request "
                        "wrongly, at one head (ADR-0204): logged, shown in its status, sent to the LLMOrc coordinator as "
                        "a bug report; a new head ends it")
    pk.add_argument("--check", required=True, help=f"the check: {', '.join(pr_check_pass.PASSABLE)}")
    pk.add_argument("--head", required=True, help="the head the check refused, 7 or more characters of its SHA")
    pk.add_argument("--reason", required=True, help="why the refusal is wrong, one line")
    for p in (ps, pv, pa, pd, pc, pk):
        p.add_argument("--project", required=True)
        p.add_argument("--pr", type=int, required=True)
    ps.add_argument("--pair", action="store_true",
                    help="post a pair even when the project's pair rule does not cover it")
    ps.add_argument("--fresh", action="store_true",
                    help="replace a read at the head that failed or was withdrawn")
    pv.add_argument("--wait", type=float, default=0, help="seconds to wait for the answer")
    pv.add_argument("--confirmed", action="append", default=[], metavar="N=HOW",
                    help="an unverified concern checked by hand at the head, and how (ADR-0013)")
    pv.add_argument("--refuted", action="append", default=[], metavar="N=HOW",
                    help="a blocker or concern refuted by hand at the head, and how (ADR-0013)")
    pv.add_argument("--comment", metavar="REASON",
                    help="post an approval as a COMMENT giving this reason (ADR-0013)")
    pv.add_argument("--require-checks", action="store_true",
                    help="post an APPROVE only once every check at the head passed")
    pv.add_argument("--read-in-full", metavar="FILE,...|all",
                    help="files read in full by hand at the head with nothing found "
                         "(ADR-0013, ADR-0054)")
    pv.add_argument("--how", metavar="TEXT", help="how --read-in-full read them")
    hc = sub.add_parser("pr-hand-check", help="Record a hand check at a head for approve_at_green")
    hb = sub.add_parser("pr-hand-check-blocker",
                        help="Record a blocker pr-watch holds as confirmed or refuted by hand")
    hw = sub.add_parser("pr-hand-check-waiting",
                        help="List the blockers pr-watch holds for a hand check")
    for p in (hc, hb, hw):
        p.add_argument("--project", required=True)
    for p in (hc, hb):
        p.add_argument("--pr", type=int, required=True)
        p.add_argument("--head", required=True, help="the full commit id the hand check read")
    hc.add_argument("--body-file", type=Path, required=True, help="the approval's body")
    hc.add_argument("--blocker", action="append", default=[], metavar="TEXT",
                    help="a blocker the hand check leaves open (ADR-0063)")
    hc.add_argument("--unsettled", type=int, action="append", default=[], metavar="N",
                    help="a held blocker left with no confirm or refute row, named on purpose")
    hb.add_argument("--finding", type=int, required=True, help="the blocker's number")
    verdict = hb.add_mutually_exclusive_group(required=True)
    verdict.add_argument("--confirm", dest="verdict", action="store_const",
                         const=pr_hand_check.CONFIRMED)
    verdict.add_argument("--refute", dest="verdict", action="store_const",
                         const=pr_hand_check.REFUTED)
    hb.add_argument("--reason", required=True, help="why, in one line (ADR-0013)")
    hb.add_argument("--quote", required=True, help="code found verbatim in --file at the head")
    hb.add_argument("--file", help="the quote's file (default: the blocker's)")


def _install_flags(p) -> None:
    p.add_argument("--install", action="store_true", help="print the scheduled job that runs this command (task XML "
                   "and its schtasks line, a systemd user timer with a crontab line, or a launchd plist) and run nothing")
    p.add_argument("--os", choices=("windows", "linux", "macos"), help="with --install: the target OS (default: this one)")
    p.add_argument("--apply", action="store_true", help="with --install: register the job on this machine")


def _watch_parsers(sub) -> None:
    pw = sub.add_parser("pr-watch", help="Take the next safe step for each open pull request")
    pw.add_argument("--project", required=True)
    pw.add_argument("--once", action="store_true", help="one pass, then exit")
    pw.add_argument("--every", type=float, default=120, help="seconds between passes")
    pw.add_argument("--drafts", action="store_true", help="also act on draft pull requests")
    ph = sub.add_parser("pr-hold", help="Keep a pull request out of pr-watch, or release it")
    ph.add_argument("--project", required=True)
    ph.add_argument("--pr", type=int, required=True)
    held = ph.add_mutually_exclusive_group(required=True)
    held.add_argument("--reason", help="why it is held; a reason that opens with `fix:` names work a dispatch fix round may do "
                                       "(pr-watch's stale fix starts one after an hour), any other reason starts none")
    held.add_argument("--release", action="store_true")
    sv = sub.add_parser("pr-watch-service",
                        help="One fetched, locked, logged pr-watch pass for a scheduled task")
    sv.add_argument("--project", required=True)
    sv.add_argument("--drafts", action="store_true", help="also act on draft pull requests")
    hc = sub.add_parser("pr-watch-health", help="Exit 1 and say why when the service needs attention")
    hc.add_argument("--project", required=True)
    hc.add_argument("--stale-minutes", type=float, default=pr_service.STALE_MINUTES,
                    help="alert when the last good pass is older than this")
    hc.add_argument("--errors", type=int, default=pr_service.ERRORS_IN_A_ROW,
                    help="alert after this many failed passes in a row")
    hc.add_argument("--expiry-days", type=float, default=pr_service.EXPIRY_DAYS,
                    help="alert when the token expires within this many days")
    hc.add_argument("--running-minutes", type=float, default=pr_stall.RUNNING_MINUTES,
                    help="alert when one pass has run longer than this (it is never ended)")
    hc.add_argument("--silent-minutes", type=float, default=pr_stall.SILENT_MINUTES,
                    help="end and rerun a pass that has logged no step for this long")
    ac = sub.add_parser("pr-actions", help="Whose move each open pull request and read waits on")
    ac.add_argument("--project", required=True)
    ac.add_argument("--move", nargs="+", choices=pr_actions.MOVES, default=None,
                    help="only these moves")
    ac.add_argument("--red", action="store_true", help="only the actions past their limit")
    sc = sub.add_parser("pr-scorecard", help="Posted reviews, blockers, cost and waits from the "
                        "stored records")
    sc.add_argument("--project", required=True)
    sc.add_argument("--since", metavar="YYYY-MM-DD", help="a local date; earlier events are left out")
    sc.add_argument("--json", action="store_true", help="every figure and its source as JSON")
    sc.add_argument("--main-ref", default=pr_scorecard.MAIN_REF, metavar="REF",
                    help="the branch whose later fix commits are escape candidates; origin/<branch> is fetched first")
    sc.add_argument("--escape-labels", metavar="FILE",
                    help='JSON {"escaped": [{"pr": N, "fix": sha}], "not_escaped": [...]}; only '
                    "these make an escaped count")
    el = sub.add_parser("escape-loop", help="Nightly escape candidates and labels, weekly scorecard")
    el.add_argument("--project", required=True)
    el.add_argument("pass_name", choices=("nightly", "weekly"))
    el.add_argument("--main-ref", default=pr_scorecard.MAIN_REF, metavar="REF")


def _pool_parsers(sub) -> None:
    wp = sub.add_parser("worker-pool", help="One pass of the headless worker pool")
    wp.add_argument("--project", required=True)
    wp.add_argument("--max", type=int, default=worker_pool.MAX_READS,
                    help="reads answered at once")
    wp.add_argument("--timeout", type=float, default=worker_pool.CALL_TIMEOUT_S,
                    help="seconds one model call may take")
    wh = sub.add_parser("worker-pool-health", help="Exit 1 and say why when the pool needs attention")
    wh.add_argument("--project", required=True)
    wh.add_argument("--stale-minutes", type=float, default=worker_pool.STALE_MINUTES,
                    help="alert when the last good pass is older than this")
    wh.add_argument("--errors", type=int, default=pr_service.ERRORS_IN_A_ROW,
                    help="alert after this many failed passes in a row")
    tw = sub.add_parser("tribunal-worker", help="Answer one read held for a tribunal worker "
                        "with a local debate")
    tw.add_argument("--project", required=True)
    mr = sub.add_parser("merge-review", help="Read each commit merged to the main line in the "
                        "window once, through the pool's side route under its own day cap")
    mr.add_argument("--project", required=True)
    mr.add_argument("--since", type=datetime.fromisoformat, metavar="ISO",
                    help=f"the window's start (default: {merge_review.WINDOW_HOURS} hours ago)")
    mr.add_argument("--ref", default=merge_review.REF,
                    help="the main line, fetched first when origin/<branch>")
    mr.add_argument("--dry-run", action="store_true",
                    help="say what would be read; no read, record, ledger row or digest")
    mr.add_argument("--timeout", type=float, default=worker_pool.CALL_TIMEOUT_S,
                    help="seconds one model call may take")
    ru = sub.add_parser("rules", help="The rule files that cover the given paths")
    ru.add_argument("--project", required=True)
    ru.add_argument("paths", nargs="+", help="paths relative to the project's root")
    sub.add_parser("routes", help="Per project, the projects.json routes block that covers every model route it sends to "
                   "now, the lines its block lacks, each source that could not be read (exit 1) and why it is refused; "
                   "no model, nothing written")


def _hand_off_parsers(sub) -> None:
    st = sub.add_parser("stranded", help="Claims and split parts no worker is moving")
    ho = sub.add_parser("hand-off", help="Hand a pull request read's unfinished tasks to "
                        "named workers, with a brief each")
    for p in (st, ho):
        p.add_argument("--minutes", type=float, default=board_handoff.MINUTES,
                       help="idle this long counts as stranded")
    ho.add_argument("read", help="the read's task id, or one of its parts'")
    ho.add_argument("--to", required=True, metavar="PREFIX",
                    help="workers are named PREFIX-<pr>a, PREFIX-<pr>b, ...")
    ho.add_argument("--reason", help="why each idle claim is withdrawn, kept in its record")
    ho.add_argument("--scratch", metavar="DIR", help="where each task's scratch file goes")


def _hand_off(board: Board, args) -> int:
    try:
        if args.command == "stranded":
            lines = board_handoff.stranded_lines(board_handoff.stranded(board, args.minutes))
        else:
            lines = board_handoff.hand_off_lines(board_handoff.hand_off(
                board, args.read, args.to, args.minutes, args.reason,
                Path(args.scratch) if args.scratch else None))
    except (TaskError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print("\n".join(lines))
    return 0


def _stop_writes(args) -> int:
    from tasks import stop_reach
    if (args.disarm or args.dry_run) and args.mode != "on":
        print(json.dumps({"error": "--disarm and --dry-run go with stop-writes on"}))
        return 2
    try:
        if args.mode == "status":
            print(chr(10).join(stop_writes.status()))
        elif args.mode == "on":
            return stop_reach.on(args.project, args.reason or "", args.disarm, print, args.dry_run)
        else:
            return stop_reach.off(args.project, print)
    except OSError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    return 0


def _session_parsers(sub) -> None:
    sw = sub.add_parser("stop-writes", help="Stop or allow every outward write at once (ADR-0103)")
    sw.add_argument("mode", choices=["on", "off", "status"])
    sw.add_argument("--project", help="stop or allow this project alone; without it, every project")
    sw.add_argument("--reason", help="text kept in the switch file and shown with each refused write")
    sw.add_argument("--disarm", action="store_true",
                    help="on: also turn auto-merge off on every open pull request of the project (every project without "
                         "--project) and read it back, naming each one still armed")
    sw.add_argument("--dry-run", action="store_true",
                    help="on: print the running jobs the switch would end and the pull requests --disarm would disarm; "
                         "change nothing")
    ni = sub.add_parser("pr-notify-inbox",
                        help="Save this agent session's messaging socket for pr-watch")
    ni.add_argument("--project", required=True)
    ni.add_argument("--to", metavar="INBOX_FILE",
                    help="save it to this absolute path instead of notify.inbox_file")
    cw = sub.add_parser("ci-wait", help="Wait on the CI of a pushed commit (ADR-0013)")
    cw.add_argument("--project", required=True)
    cw.add_argument("--session", metavar="INBOX_FILE",
                    help="the waiting session's inbox file, as pr-notify-inbox --to saved it (required unless --block)")
    cw.add_argument("--block", action="store_true",
                    help="wait in this command and print the result, for a session with no inbox: exit 0 green, 1 red, 2 open")
    cw.add_argument("--timeout-min", type=float, default=ci_block.TIMEOUT_MIN,
                    help="--block: give up after this many minutes (default %(default)g)")
    cw.add_argument("--branch", required=True)
    cw.add_argument("--sha", required=True, help="the full commit pushed")
    cw.add_argument("--run-id", type=int, help="wait on this workflow run alone")
    cw.add_argument("--dispatch", action="store_true",
                    help="wait on the workflow_dispatch runs at the commit, run right after gh workflow run")
    cv = sub.add_parser("ci-watch", help="One pass sending finished CI to its waiters")
    cv.add_argument("--project", required=True)
    gw = sub.add_parser("gh-webhook", help="Listen for the events gh webhook forward delivers (ADR-0085)")
    gw.add_argument("--project", required=True)
    gw.add_argument("--port", type=int, default=gh_webhook.PORT, help="the loopback port to listen on (8765 is the MCP server's)")
    gw.add_argument("--secret-env", default=gh_webhook.SECRET_VAR, metavar="NAME",
                    help="the environment variable holding the signing secret; unset means unsigned")
    gs = sub.add_parser("gh-webhook-service", help="Keep the listener and gh webhook forward running (ADR-0085)")
    gs.add_argument("--project", required=True)
    gs.add_argument("--port", type=int, default=gh_webhook.PORT, help="the loopback port the listener takes")
    gs.add_argument("--install", action="store_true", help="print the job that starts it at logon and every 10 minutes (schtasks, a systemd user timer or crontab line, a launchd plist)")
    gs.add_argument("--apply", action="store_true", help="with --install, register it on this machine")
    gs.add_argument("--os", choices=("windows", "linux", "macos"), help="with --install: the target OS (default: this one)")
    lk = sub.add_parser("lumo-keeper", help="Keep the Lumo desktop app working the board: launch it with a loopback debug port, watch, nudge (ADR-0089)")
    lk.add_argument("mode", choices=("launch", "status", "once", "watch", "shortcut"))
    lk.add_argument("--config", help="the keeper's JSON config (default lumo_keeper.json beside the repo)")
    lk.add_argument("--dry-run", action="store_true", help="decide and log, never act")
    lk.add_argument("--passes", type=int, help="with watch, stop after this many passes")
    si = sub.add_parser("services-install", help="Print the scheduled tasks that run the Lumo keeper, the MCP HTTP server and each dispatch project's fill, restarted on failure, one instance, no window (ADR-0089, ADR-0143)")
    si.add_argument("--config", help="the keeper's JSON config passed to its task")
    si.add_argument("--apply", action="store_true", help="register the jobs on this machine: schtasks, systemd user timers (crontab without systemctl) or launchd")
    si.add_argument("--os", choices=("windows", "linux", "macos"), help="the target OS of the printed jobs (default: this one)")
    vf = sub.add_parser("verify", help="Post a second model's check of each stored blocker")
    vf.add_argument("--project", required=True)
    vf.add_argument("task_ids", nargs="+", help="done large diff reads")
    vf.add_argument("--caller", default="verify")


def _watch(board: Board, args) -> int:
    """Prints each pass's lines; with --once, exits 1 when a line is an error."""
    while True:
        try:
            with pr_service.lock(pr_service.paths(board, args.project).lock):
                lines = pr_watch.watch_once(board, args.project, drafts=args.drafts)
        except pr_service.Busy as exc:
            lines = [f"busy: {exc}; nothing posted"]
        except (TaskError, OSError, json.JSONDecodeError) as exc:
            lines = [f"error: {exc}"]
        print("\n".join(lines), flush=True)
        if args.once:
            return 1 if any(" error: " in f" {line}" for line in lines) else 0
        try:
            time.sleep(max(1.0, args.every))
        except KeyboardInterrupt:
            return 0


def _service(board: Board, args) -> int:
    try:
        health = pr_service.run_pass(board, args.project, drafts=args.drafts)
    except pr_service.Busy as exc:
        print(json.dumps({"skipped": str(exc)}))
        return 0
    except OSError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(health, indent=2, ensure_ascii=False))
    return 0 if health["last_pass"]["result"] == pr_service.OK else 1


def _pool(board: Board, args) -> int:
    try:
        health = worker_pool.run_pass(board, args.project, max_reads=args.max,
                                      timeout=args.timeout)
    except pr_service.Busy as exc:
        print(json.dumps({"skipped": str(exc)}))
        return 0
    except OSError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(health, indent=2, ensure_ascii=False))
    return 0 if health["last_pass"]["result"] == pr_service.OK else 1


def _merge_review(board: Board, args) -> int:
    try:
        out = merge_review.run_pass(board, args.project, args.since, args.ref, args.dry_run,
                                    timeout=args.timeout)
    except pr_service.Busy as exc:
        print(json.dumps({"skipped": str(exc)}))
        return 0
    except (TaskError, ProjectError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 1 if merge_review.failed(out) else 0


def _health(board: Board, args) -> int:
    pool = args.command == "worker-pool-health"
    where = (worker_pool if pool else pr_service).paths(board, args.project).health
    health = pr_service.read_health(where)
    actions = None if pool else pr_actions.read(pr_actions.path(board, args.project))
    now = datetime.now().astimezone()
    stall = None if pool else pr_stall.check(board, args.project, health, now, args.stale_minutes,
                                             args.running_minutes,
                                             silent_minutes=args.silent_minutes)
    found = pr_service.problems(health, now, args.stale_minutes, args.errors,
                                getattr(args, "expiry_days", pr_service.EXPIRY_DAYS), actions,
                                in_progress=bool(stall) and stall["state"] == pr_stall.RUNNING)
    found = (stall["problems"] if stall else []) + found
    stuck = None if pool else main_ci.unsent_problem(board, args.project)
    found += [stuck] if stuck else []
    forwarder = None if pool else gh_webhook_service.forwarder_problem(
        board, args.project, datetime.now().astimezone())
    found += [forwarder] if forwarder else []
    out = {"healthy": not found, "problems": found, "health": health}
    if stall:
        out["pass"] = {k: v for k, v in stall.items() if k != "problems"}
    if pool and (health or {}).get("budget"):
        out["budget_line"] = pool_budget.describe(health["budget"])
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 1 if found else 0


def _confirmed(pairs: list, flag: str = "--confirmed") -> dict:
    out = {}
    for pair in pairs:
        finding, sep, how = pair.partition("=")
        if not sep or not finding.strip().isdigit():
            raise TaskError(f"{flag} takes N=HOW, not {pair!r}")
        out[int(finding)] = how
    return out


def _read_in_full(files, how):
    if files is None:
        if how is not None:
            raise TaskError("--how goes with --read-in-full")
        return None
    names = [f.strip() for f in files.split(",") if f.strip()]
    if not names:
        raise TaskError("--read-in-full takes FILE,... or all")
    return names, how or ""


def _withdraw(board: Board, task_ids: list, reason: str) -> dict:
    out = {"withdrawn": [], "refused": []}
    for task_id in task_ids:
        try:
            out["withdrawn"].append(board.withdraw(task_id, reason)["task_id"])
        except TaskError as exc:
            out["refused"].append({"task_id": task_id, "error": str(exc)})
    return out


def _github_host_of(board: Board, project: "str | None") -> str:
    """The project's github_host; the default host when the project cannot be read, which the call that needs it then reports."""
    try:
        return pr_review.github_project(board, project).github_host
    except (TaskError, ProjectError, OSError):
        return github_host.DEFAULT_HOST


def _ci_watch(board: Board, project: str) -> int:
    began = datetime.now().astimezone()
    why = gh_webhook_service.covered(board, project, began, gh_webhook_service.last_pass(board, project))
    if why:
        print(json.dumps({"lines": [], "skipped": [why]}, indent=2))
        return 0
    host = _github_host_of(board, project)
    secret = pr_service.token(host)

    def github() -> GitHub:
        return GitHub(pr_review.github_project(board, project).github, secret, host=host)
    told = gh_webhook_service.tell_outage(board, project, began)
    lines, skipped = [told] if told else [], []
    for poll in (pr_ci.poll, main_ci.poll):
        try:
            lines += [pr_service.redact(line, secret) for line in poll(board, project, github)]
        except pr_service.Busy as exc:
            skipped.append(str(exc))
        except OSError as exc:
            print(json.dumps({"error": str(exc)}))
            return 1
    if lines:
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        pr_service.append_log(pr_ci.log_path(board, project), [f"{stamp} {x}" for x in lines])
    print(json.dumps({"lines": lines, **({"skipped": skipped} if skipped else {})}, indent=2,
                     ensure_ascii=False))
    failed = any(x.startswith("error: ") for x in lines)
    if not failed and not skipped:
        pr_ci.write_file(gh_webhook_service.pass_path(board, project),
                         json.dumps({"last": began.isoformat(timespec="seconds")}))
    return 1 if failed else 0


def _ci_block(board: Board, args) -> int:
    if not pr_ci.SHA.match(args.sha) or not args.branch.strip():
        print(json.dumps({"error": "--branch and the full 40-character lowercase --sha are needed"}))
        return 1
    try:
        git = local_ci.git_project(board.projects_file, args.project)
    except local_ci.LocalCiError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    if git is not None:
        code, line = local_ci.block(board.dir.parent, git[0], git[1], args.branch, args.sha, args.timeout_min)
        print(line)
        return code
    host = _github_host_of(board, args.project)
    secret = pr_service.token(host)
    try:
        repo = pr_review.github_project(board, args.project).github
    except (TaskError, ProjectError, OSError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    job = pr_service.in_job()
    code, line = ci_block.block(lambda: GitHub(repo, user=True, host=host) if job else GitHub(repo, secret, host=host),
                                args.branch, args.sha,
                                args.run_id, args.dispatch, args.timeout_min)
    print(pr_service.redact(line, secret))
    return code


def _ci(board: Board, args) -> int:
    if args.command == "ci-watch":
        return _ci_watch(board, args.project)
    if args.block:
        return _ci_block(board, args)
    try:
        if not args.session:
            raise TaskError("ci-wait needs --session <inbox file>, or --block to wait in the command")
        if local_ci.git_project(board.projects_file, args.project) is not None:
            raise TaskError("a plain git project's CI is its change record's local result: wait on it with --block")
        line = pr_ci.waiter(args.session, args.branch, args.sha, args.run_id, datetime.now(), args.dispatch)
        where = pr_ci.register(board, args.project, line)
    except (TaskError, OSError, local_ci.LocalCiError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    found, _ = pr_notify.read_inbox(Path(args.session))
    print(json.dumps({"waiting": line, "file": str(where),
                      **({} if found else {"session_file": "unreadable; the result goes to "
                                                           "the project's notify inbox"})}))
    return 0


def _inbox(board: Board, project: str, to=None) -> int:
    try:
        if to is not None and not Path(to).is_absolute():
            raise ProjectError(f"--to takes an absolute path, not {to!r}")
        where = Path(to) if to is not None else pr_notify.inbox_file(board, project)
        if where is None:
            raise ProjectError(f"project {project!r} has no notify.inbox_file")
        pr_notify.write_inbox(where, dict(os.environ), datetime.now())
    except (ProjectError, OSError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps({"inbox_file": str(where)}))
    return 0


def _tribunal(board: Board, project: str) -> int:
    from llmorch import gpu_guard, gpu_run
    from tasks import tribunal_worker
    try:
        folder = tribunal_worker.profile_of(board, project).folder
    except ValueError:
        folder = None
    try:
        with gpu_run.live_run(folder, patient=False, quiet_exit=False):
            out = tribunal_worker.run_once(board, project)
    except gpu_guard.NotQuiet as exc:
        print(json.dumps({"project": project, "left": [], "read": None,
                          "quiet": False, "why": f"the GPU is not quiet: {exc}"}))
        return 0
    print(json.dumps(out, indent=2, ensure_ascii=False))
    read = out["read"] or {}
    return 1 if out.get("error") or read.get("outcome") in ("released", "skipped") else 0


def _hand_check(board: Board, args) -> dict:
    proj = pr_review.github_project(board, args.project)
    if args.command == "pr-hand-check-waiting":
        actions = pr_actions.read(pr_actions.path(board, args.project))
        if actions is None:
            raise TaskError("no action list yet: no pr-watch-service pass has written one")
        return {"as_of_utc": actions["written_utc"],
                "waiting": pr_hand_check.waiting(board, proj.github, actions)}
    if args.command == "pr-hand-check-blocker":
        return pr_hand_check.check_blocker(board, proj, args.pr, args.head, args.finding,
                                           args.verdict, args.reason, args.quote, args.file)
    return pr_hand_check.record(board, proj.github, args.pr, args.head,
                                args.body_file.read_text(encoding="utf-8"), args.blocker,
                                tuple(args.unsettled))


def _board_command(board: Board, args) -> dict:
    job_guard.refuse_command(args.command, args)
    if args.command == "submit":
        payload = {"files": args.files, "question": args.question}
        if args.findings:
            payload["findings"] = _load(args.findings)
        if args.base:
            payload["base"] = args.base
        if args.pair and args.workers:
            raise TaskError("--pair names each side's workers; leave out --workers")
        if args.pair:
            out = board.submit_pair(args.kind, args.project, args.commit, payload,
                                    [[w] for w in args.pair], caller=args.caller)
        else:
            out = board.submit(args.kind, args.project, args.commit, payload,
                               caller=args.caller, workers=args.workers)
    elif args.command == "list":
        out = {"tasks": board.list(args.state, max(1, args.limit), args.claimable_by,
                                   args.finished_since, args.poster)}
    elif args.command == "get":
        if args.wait:
            board.wait(args.task_id, args.wait)
        out = board.get(args.task_id, args.caller_tokens)
    elif args.command == "reserve":
        out = {"reserved": [board.reserve(t, args.workers) for t in args.task_ids]}
    elif args.command == "withdraw":
        out = _withdraw(board, args.task_ids, args.reason)
    elif args.command == "claim":
        out = board.claim(args.task_id, args.worker)
    elif args.command == "pr-submit":
        out = pr_review.submit(board, args.project, args.pr, pair=args.pair or None,
                               fresh=args.fresh)
    elif args.command.startswith("pr-hand-check"):
        out = _hand_check(board, args)
    elif args.command == "pr-decide":
        out = pr_decide.decide(args.project, args.pr, args.item, args.why)
    elif args.command == "pr-hold-clear":
        out = pr_hold_clear.clear(args.project, args.pr, args.item, args.reason, args.quote, args.file)
    elif args.command == "pr-check-pass":
        out = pr_check_pass.grant(board, args.project, args.pr, args.check, args.reason, args.head)
    elif args.command == "pr-reapprove":
        out = pr_reapprove.reapprove(board, args.project, args.pr)
    elif args.command == "pr-review":
        out = pr_review.review(board, args.project, args.pr, wait=args.wait,
                               confirmed=_confirmed(args.confirmed), comment=args.comment,
                               require_checks=args.require_checks,
                               refuted=_confirmed(args.refuted, "--refuted"),
                               read_by_hand=_read_in_full(args.read_in_full, args.how))
        out = {**out, "worktrees": pr_review.prune_worktrees(
            board, pr_review.github_project(board, args.project))}
    elif args.command == "verify":
        out = pr_verify.replay(board, args.project, args.task_ids, args.caller)
    elif args.command == "rules":
        out = rules_for_paths(args.project, args.paths, board.projects_file)
    elif args.command == "pr-hold":
        held = pr_watch.hold(board, args.project, args.pr,
                             None if args.release else args.reason)
        out = {"held": {str(n): why for n, why in held.items()}}
    else:
        out = board.submit_result(args.task_id, args.worker, _load(args.items), args.note)
    return out


def _tolerant_streams() -> None:
    """A character the console's code page (cp1252 for a detached fill) cannot hold is written escaped, never raised."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass


def main(argv=None) -> int:
    _tolerant_streams()
    args = _parser().parse_args(argv)
    if args.command == "profile-init":
        return _profile_init(args)

    if args.command == "stop-writes":
        return _stop_writes(args)
    if args.command == "dispatch":
        return dispatch.command(args)
    if args.command == "commit-freeze":
        return commit_freeze.command(args)
    if args.command == "run-queue":
        return run_queue.main(args)
    if args.command == "scratch-run":
        return scratch_run.command(args.script, args.args)
    if args.command == "service-restart":
        return service_restart.command(args)
    if args.command in job_install.COMMANDS and args.install:
        key = f"escape-loop {args.pass_name}" if args.command == "escape-loop" else args.command
        return job_install.command(key, args.project, args.apply, args.os)

    board = Board()
    for mod in (change_record, change_land, hook_probe, trunk_watch):
        if args.command in mod.COMMANDS:
            return mod.command(board, args)
    if args.command == "pr-watch":
        return _watch(board, args)
    if args.command == "pr-watch-service":
        return _service(board, args)
    if args.command in ("pr-watch-health", "worker-pool-health"):
        return _health(board, args)
    if args.command == "worker-pool":
        return _pool(board, args)
    if args.command == "tribunal-worker":
        return _tribunal(board, args.project)
    if args.command == "merge-review":
        return _merge_review(board, args)
    if args.command == "pr-notify-inbox":
        return _inbox(board, args.project, args.to)
    if args.command == "gh-webhook":
        try:
            return gh_webhook.serve(board, args.project, args.port, args.secret_env)
        except (TaskError, ProjectError, OSError) as exc:
            print(json.dumps({"error": str(exc)}))
            return 1
    if args.command == "lumo-keeper":
        try:
            return keeper.command(board, args.mode, args.config, args.dry_run, args.passes)
        except (ValueError, OSError) as exc:
            print(json.dumps({"error": str(exc)}))
            return 1
    if args.command == "services-install":
        try:
            return services_install.command(args.config, args.apply, args.os)
        except (TaskError, OSError) as exc:
            print(json.dumps({"error": str(exc)}))
            return 1
    if args.command == "gh-webhook-service":
        return gh_webhook_service.command(board, args.project, args.port, args.install, args.apply, args.os)
    if args.command in ("ci-wait", "ci-watch"):
        return _ci(board, args)
    if args.command in ("stranded", "hand-off"):
        return _hand_off(board, args)
    if args.command in REPORTS:
        return _report(board, args)
    if args.command == "routes":
        return routes_plan.command(board)
    try:
        out = _board_command(board, args)
    except post_text.TextHeld as exc:
        if exc.at:
            pr_watch.note_held(board, exc)
        print(json.dumps({"error": str(exc), "held": [f._asdict() for f in exc.findings]}, indent=2, ensure_ascii=False))
        return 1
    except (TaskError, ProjectError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 1 if out.get("state") == "failed" or out.get("refused") else 0


REPORTS = ("pr-scorecard", "escape-loop", "pr-actions")


def _report(board: Board, args) -> int:
    if args.command == "pr-scorecard":
        try:
            print(pr_scorecard.run(board, args.project, args.since, args.json,
                                  args.main_ref, args.escape_labels))
        except (TaskError, OSError, ValueError) as exc:
            print(json.dumps({"error": str(exc)}))
            return 1
        return 0
    if args.command == "escape-loop":
        try:
            run = escape_loop.nightly if args.pass_name == "nightly" else escape_loop.weekly
            print(chr(10).join(run(board, args.project, args.main_ref)))
        except (TaskError, ProjectError, OSError, ValueError) as exc:
            print(json.dumps({"error": str(exc)}))
            return 1
        return 0
    actions = pr_actions.read(pr_actions.path(board, args.project))
    now = datetime.now().astimezone()
    pool = pool_budget.current(board, args.project, now)
    print("\n".join(pr_actions.show(actions, now, args.move, args.red,
                                    pr_service.STALE_MINUTES,
                                    main_ci.red_on_main(board, args.project))
                    + ([pool_budget.describe(pool)] if pool else [])))
    return 0 if actions else 1


if __name__ == "__main__":
    sys.exit(main())
