"""The agent_tools command line's parser, one subparser per tool."""

import argparse
import difflib
import textwrap

from agent_tools import check_candidates, ci, conflicts, flake_history, fuzz_rerun, mistakes, usage_log, where_cli

PROG = "python -m agent_tools"
DESCRIPTION = "Short answers about builds, tests, findings, mutants and symbols."
LISTED_CHOICES = 12
HELP_POINTER = f"{PROG} <command> -h prints one command's flags"


def nearest(value: str, choices) -> list[str]:
    """Up to three choices close to the value: by spelling, else the ones that hold it or that it holds."""
    names = [str(c) for c in choices]
    close = difflib.get_close_matches(value, names, n=3, cutoff=0.6)
    return close or [n for n in names if value and (value in n or n in value)][:3]


class Parser(argparse.ArgumentParser):
    """argparse with a long choice list's refusal cut to the nearest names and one help pointer."""

    def _check_value(self, action, value):
        choices = action.choices
        if choices is None or value in choices or len(choices) <= LISTED_CHOICES:
            return super()._check_value(action, value)
        near = nearest(str(value), choices)
        raise argparse.ArgumentError(action, f"unknown {action.dest or 'choice'} {value!r}"
                                     + (f"; nearest: {', '.join(near)}" if near else "; nothing close")
                                     + f"; {self.prog} -h lists them all")


def short_help(names) -> str:
    """The top-level help: the command names in a few lines, not each command's help."""
    listed = textwrap.fill(", ".join(names), width=100, initial_indent="commands: ", subsequent_indent="  ",
                           break_on_hyphens=False, break_long_words=False)
    return f"usage: {PROG} <command> [args]\n{DESCRIPTION}\n{listed}\n{HELP_POINTER}\n"


def _leaves(parent):
    nested = getattr(parent, "nested", None)
    return list(nested.choices.values()) if nested else [parent]


def _add_common(sub) -> None:
    for name, p in ((n, leaf) for n, parent in sub.choices.items() for leaf in _leaves(parent)):
        p.add_argument("--json", action="store_true")
        if name != "usage":
            p.add_argument("--caller", help=f"who calls, for the usage log (default: "
                                            f"${usage_log.CALLER_ENV}, else the git repository's name)")


def _add_log_commands(sub) -> None:
    """The ctest to legibility: logs, findings, mutants and symbols."""
    c = sub.add_parser("ctest", help="What failed in a ctest log, and where")
    c.add_argument("log")
    c.add_argument("--build-dir")
    c.add_argument("--config", default="Release")
    c.add_argument("--no-stale", action="store_true")
    b = sub.add_parser("build", help="What broke in a build log")
    b.add_argument("log")
    b.add_argument("--build-dir")
    t = sub.add_parser("tests", help="What failed in a pytest or unittest log (a ctest log reads as ctest reads it)")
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
    m.add_argument("--recover", action="store_true", help="put back a killed run's backup, even over an edited file")
    m.add_argument("--step", help=argparse.SUPPRESS)
    m.add_argument("--logs", help=argparse.SUPPRESS)
    w = sub.add_parser("where", help="A symbol's definitions, callers and tests at a commit; with --grep and --read, "
                                     "several searches and file ranges in one call under an output cap")
    where_cli.add_arguments(w)
    y = sub.add_parser("why", help="One line's history: its commit, pull request, recorded review and "
                                   "blockers, cited ADRs and later commits")
    y.add_argument("target", help="file:line, the file relative to the checkout")
    y.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    y.add_argument("--at", default="HEAD", help="the revision the line is read at (default HEAD)")
    lg = sub.add_parser("legibility", help="Seven agent-legibility metrics of a checkout, pass or fail from its "
                                           "tracked files, each with the file and the fix")
    lg.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    lg.add_argument("--config", help="a layout config over the default and the checkout's .legibility.json")


def _add_github_commands(sub) -> None:
    """The ci to review: pull requests read through gh, and run."""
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
    cc = sub.add_parser("ci-cost", help="A pull request's CI cost, or a summary of merged ones, through gh, read-only")
    cc.add_argument("pr", nargs="?", help="a pull request as N, #N or its URL, or a workflow run's id or URL")
    cc.add_argument("--since", help="summarize the pull requests merged since this local date (YYYY-MM-DD)")
    cc.add_argument("--limit", type=int, default=20, help="with --since, the newest merged pull requests to read, "
                                                           "1 to 100 (default 20)")
    named = cc.add_mutually_exclusive_group()
    named.add_argument("--repo", help="a checkout, or OWNER/NAME (default: a URL's, else here, "
                                      "then the default project's)")
    named.add_argument("--project", help="the projects.json project")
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
    v.add_argument("--project", help="the projects.json project (default: the one whose repository holds the working directory, else the one with github)")
    v.add_argument("--head", help="the commit to check at (default: the head, through gh)")
    v.add_argument("--holds", action="store_true", help="print only the open holds, each with its whole claim")


def _add_range_commands(sub) -> None:
    """The affected to weekly-cleanup: git ranges, prose and the cleanup."""
    a = sub.add_parser("affected", help="The tests a git range's changed files name")
    a.add_argument("range", help="base..head, or base...head from their merge base")
    a.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    o = sub.add_parser("moves", help="Whether a git range only moves lines, and its new lines")
    o.add_argument("range", help="base..head, or base...head from their merge base")
    o.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    o.add_argument("--ignore-whitespace", action="store_true",
                   help="match lines with their ends trimmed and inner runs of whitespace as one")
    o.add_argument("--max-new", type=int, help="exit 1 when more added lines than this are new")
    u = sub.add_parser("unslop", help="Generated-text tells in the lines a git range adds, each with its fix")
    u.add_argument("range", help="base..head, or base...head from their merge base")
    u.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    u.add_argument("--project", help="the projects.json project whose prose.ui_sources strings are read (default: the one with github)")
    pc = sub.add_parser("prose-check", help="Report-only prose rules over a range's commit messages and a pull request's text")
    pc.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    pc.add_argument("--range", help="base..head: check each commit message in it")
    pc.add_argument("--pr", type=int, help="a pull request number: check its title and body (fetched with gh)")
    pc.add_argument("--title", help="a pull request title to check")
    pc.add_argument("--body-file", help="a file with a pull request body to check, or - for standard input")
    pc.add_argument("--event", help="a GitHub event payload file: check its pull request's title and body")
    pc.add_argument("--strict", action="store_true", help="exit 1 when a rule hits (CI); the default only reports")
    pc.add_argument("--lines", metavar="RANGE", help="instead: generated-text tells in the lines base..head adds, each with its fix (exit 1 on a hit)")
    pc.add_argument("--docs-only", action="store_true", help="with --lines: skip the commit messages of the range (CI reads them with --range)")
    pc.add_argument("--project", help="with --lines: the projects.json project whose prose.ui_sources strings are read (default: the one with github)")
    pc.add_argument("--create", action="store_true", help="instead: gh pr create after the rules pass over --title and --body-file (the pr-create gate)")
    pc.add_argument("gh_args", nargs="*", help="with --create: more gh pr create flags after --, such as --base dev or --draft")
    prc = sub.add_parser("pr-create", help="gh pr create after the prose rules pass over the title and body, and the docs map check where the repository has scripts/docs_map.py; a hit refuses before anything posts")
    prc.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    prc.add_argument("--edit", nargs="?", const="", metavar="N", help="gh pr edit instead (the pull request N, default the current branch's) behind the same checks")
    prc.add_argument("--title", required=True, help="the pull request title: type(scope): verb ...")
    prc.add_argument("--body-file", required=True, help="a file with the pull request body, or - for standard input")
    prc.add_argument("gh_args", nargs="*", help="more gh pr create flags after --, such as --base dev or --draft")
    wc = sub.add_parser("weekly-cleanup", help="A project's no-model weekly cleanup: prose, stale-pin and doc-check findings, mechanical fixes on one branch, and the pull request body")
    wc.add_argument("project", help="the projects.json project (needs weekly_cleanup.trunk and worktrees)")
    wc.add_argument("--days", type=int, default=0, help="the window in days (default: the project's weekly_cleanup.days, else 7)")
    wc.add_argument("--apply", action="store_true", help="commit the mechanical prose fixes on a new branch in a worktree; never pushes")
    wc.add_argument("--pr", action="store_true", help="with the fixes: push the branch, open the pull request unarmed (skipped while a drift pull request is open), tell the inbox what is left, remove the worktree")
    wc.add_argument("--kind", choices=("prose", "dead-code", "docs"), default="prose", help="the one fix kind on the branch: prose (keyboard characters, renamed pins), docs (a moved path, a renamed flag or subcommand, a drifted count, each only when its finding clears) or dead-code (static functions nothing references and unused includes, kept when the unit still compiles; needs weekly_cleanup.compile_db or compile_cmd)")
    wc.add_argument("--install", action="store_true", help="print the job of a nightly drift pass at 02:00 (task XML, a systemd user timer with a crontab line, or a launchd plist), run nothing; with --apply, register it on this machine")
    wc.add_argument("--os", choices=("windows", "linux", "macos"), help="with --install: the target OS (default: this one)")
    wc.add_argument("--body-file", help="write the pull request body here instead of printing it")
    sw = sub.add_parser("sweeps", help="Scheduled headless cleanup sweeps from the project's sweeps block: run one with its skip rules, open the pull requests of pushed sweep branches, print the per-OS schedule; registers nothing")
    sw.nested = sw.add_subparsers(dest="sweeps_cmd", required=True)
    swr = sw.nested.add_parser("run", help="run one sweep headless unless a skip rule holds, then open the pull requests of unopened sweep branches")
    swr.add_argument("name", help="the sweep's name in the project's sweeps.entries")
    swo = sw.nested.add_parser("open-prs", help="open a pull request for each pushed sweep branch that has none, through sweeps.land")
    swi = sw.nested.add_parser("install", help="print the scheduled jobs for one OS (Windows task XML and schtasks lines, systemd user units and a crontab line, a launchd plist); registers nothing")
    swi.add_argument("--os", choices=("windows", "linux", "macos"), help="the target OS (default: this one)")
    swi.add_argument("--out", help="also write each file here in its OS's encoding (task XML as UTF-16 LE with a BOM)")
    for each in (swr, swo, swi):
        each.add_argument("--project", required=True, help="the projects.json project with a sweeps block")
    br = sub.add_parser("backup-remote", help="Pair a project with a backup git host: a bare repository there mirroring GitHub on a cron line, a backup remote and two push URLs in the clone; a dry run unless --apply")
    br.add_argument("--project", required=True, help="the projects.json project (needs github)")
    br.add_argument("--host", help="the backup host, such as user@backup-host (default: the first hosts.json host lanes.json's hosts.steps.mirror takes)")
    br.add_argument("--path", help="the bare repository under the host's home (default: git/<project>.git)")
    br.add_argument("--remote-name", help="the clone's backup remote (default: the host's first name label, else backup)")
    br.add_argument("--mirror-hook", action="store_true", help="no backup push URL: set precheck.mirror, so the pre-push hook sends each pushed ref (deletes too) to the backup remote in the background once GitHub took it")
    br.add_argument("--apply", action="store_true", help="run each missing step; without it every step is printed with whether it is done")
    sb = sub.add_parser("state-backup", help="Copy the state outside git (projects.json, .claude, mcp_records, the board folders, the memory folder, transcripts) to the backup host over ssh; a dry run unless --apply")
    sb.add_argument("--project", required=True, help="the projects.json project with a state_backup block")
    sb.add_argument("--apply", action="store_true", help="copy (with --install: register the nightly job); without it the files, sizes, refusals and drops are only printed")
    sb.add_argument("--install", action="store_true", help="print the nightly job for one OS and the transcript key setup; --apply registers it on this machine")
    sb.add_argument("--os", choices=("windows", "linux", "macos"), help="with --install, the target OS (default: this one)")
    sr = sub.add_parser("state-restore", help="List the backup host's state archives, print one's contents, or restore one to a new empty folder; never over live state")
    sr.add_argument("--project", required=True, help="the projects.json project with a state_backup block")
    sr.add_argument("--show", metavar="NAME", help="print the files in one archive")
    sr.add_argument("--to", metavar="DIR", help="restore into this new or empty folder (default archive: the newest state archive)")
    sr.add_argument("--name", help="with --to, the archive or transcript to restore")
    sr.add_argument("--key", help="with --to and a transcript, the private key file kept offline")
    hs = sub.add_parser("hosts", help="The registry of machines: hosts.json beside projects.json and the hosts today's keys imply, read only, and a host drained or resumed on this machine (ADR-0242)")
    hs.nested = hs.add_subparsers(dest="hosts_cmd", required=True)
    hs.nested.add_parser("list", help="one line per host from the file and the places folder, an implied host marked with the key it is read from; no network call")
    hc = hs.nested.add_parser("check", help="probe each host read only (up, free memory, src and lock there, tools found); exit 1 when the named host is down")
    hc.add_argument("name", nargs="?", help="the one host to probe (default: every host, exit 0)")
    hd = hs.nested.add_parser("drain", help="place no new step on a hosts.json host while its runs end (a drain-<name> mark beside its places); exit 2 for a name not filed")
    hd.add_argument("name", help="the host, as hosts list names it")
    hr = hs.nested.add_parser("resume", help="remove a host's drain mark, so new steps go there again")
    hr.add_argument("name", help="the host, as hosts list names it")


def _add_pr_commands(sub) -> None:
    """The conflicts to mistakes: merges, releases, fixes and records."""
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
    h.add_argument("target", nargs="?", help="a ctest case, or a CI job's name (a matrix leg's too); none lists "
                                             "every case a failed job's log names in the window")
    h.add_argument("--branch", default="main")
    h.add_argument("--runs", type=int, default=flake_history.DEFAULT_RUNS,
                   help=f"commits to read, 1 to {flake_history.MAX_RUNS}, more reads {flake_history.MAX_RUNS} "
                        f"(default {flake_history.DEFAULT_RUNS})")
    h.add_argument("--project", help="the projects.json project (default: the one with github)")
    h.add_argument("--kind", choices=("auto", "job", "case"), default="auto")
    r = sub.add_parser("restack", help="Replay a branch onto its target without the commits a squash "
                                       "merge already put there; a dry run unless --apply")
    r.add_argument("branch", help="the stacked branch, pushed to origin or local")
    r.add_argument("--onto", default="main", help="the target branch (default main)")
    r.add_argument("--name", help="the fresh branch --apply pushes (default <branch>-restack)")
    r.add_argument("--project", help="the projects.json project (default: the one with github)")
    r.add_argument("--apply", action="store_true", help="push the fresh branch (no force) and open its pull request")
    ld = sub.add_parser("land", help="Land a lane's branch on dev: merge dev in the commit worktree, run the checks, push, "
                                     "pull the main checkout, mark the roadmap item, delete the branch and restart "
                                     "services; a dry run unless --apply")
    ld.add_argument("branch", help="the lane's branch, pushed to origin")
    ld.add_argument("--project", help="the projects.json project (default: the one with github)")
    ld.add_argument("--item", help="the roadmap item to mark done (default: the one its lane holds)")
    ld.add_argument("--apply", action="store_true", help="land it; without this each step is only printed")
    fu = sub.add_parser("followups", help="Each roadmap follow-up line: likely-landed, maybe or open, from the "
                                          "project's trunk history; no model, nothing written")
    fu.add_argument("--project", help="the projects.json project (default: the one with github)")
    fu.add_argument("--config", help="the followups config (default: profiles/<project>/followups.json)")
    fu.add_argument("--no-fetch", action="store_true", help="read the clone's own trunk without asking the remote")
    mi = sub.add_parser("mistakes", help="Repeated mistakes mined from the project's records (refuted blockers, red "
                                         "CI causes, fix and revert subjects, review follow-ups), grouped by cause, "
                                         "each with a proposed check; no model, nothing written")
    mi.add_argument("--project", help="the projects.json project whose mistakes block names the sources "
                                      "(default: the one with github)")
    mi.add_argument("--since", metavar="DATE", help="only mistakes on or after this local date, YYYY-MM-DD")
    mi.add_argument("--min", type=int, help="the repeats a group needs (default: the block's min, else 3)")
    mi.add_argument("--limit", type=int, default=mistakes.DEFAULT_LIMIT,
                    help=f"the groups the text lists, biggest first (default {mistakes.DEFAULT_LIMIT}); --json lists all")
    cc = sub.add_parser("check-candidates", help="Causes the last week's findings and fix notes repeat in 3 or more pull "
                                                 "requests, from the dispatcher's job records, each a candidate for a "
                                                 "check; no model, nothing written")
    cc.add_argument("--project", action="append", help="a project whose dispatch records are read (repeatable; "
                                                       "default: every project with a dispatch block)")
    cc.add_argument("--days", type=int, default=check_candidates.DEFAULT_DAYS,
                    help=f"the window in days, ending now (default {check_candidates.DEFAULT_DAYS})")
    cc.add_argument("--min", type=int, default=check_candidates.DEFAULT_MIN,
                    help=f"the pull requests a cause needs (default {check_candidates.DEFAULT_MIN}, at least 2)")


def _add_lane_commands(sub) -> None:
    """The brief to health-digest: lanes, worktrees and service health."""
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
    ls = sub.add_parser("lane-status", help="One line on a lane: its worktree's branch, last commit age, push "
                                            "state, verify slot and running precheck, read only")
    ls.add_argument("lane", help="the lane's row in the coordination table")
    ls.add_argument("--project", help="the projects.json project (default: the one with github)")
    lg = sub.add_parser("lane-gate", help="What the start and clear hooks ask: `start` reads the start text on stdin and "
                                          "refuses work another lane holds or several pull requests or branches with no "
                                          "Fold: line; `clear` refuses a lane's unpushed or uncommitted work. Exit 0 passes, "
                                          "2 refuses, 3 could not read the lanes")
    lg.add_argument("gate", choices=("start", "clear"))
    lg.add_argument("--lane", required=True, help="the lane's name")
    lg.add_argument("--project", required=True, help="the projects.json project")
    lg.add_argument("--projects-file", help="the projects.json to read (default: the checkout's)")
    la = sub.add_parser("lanes", help="One line per lane and per worktree no lane names: branch and push "
                                      "state, uncommitted changes, verify slot or queue place, newest log, "
                                      "precheck, pull request and CI, read only")
    la.add_argument("lane", nargs="?", help="one line on this lane instead (its row in the coordination table)")
    la.add_argument("--project", help="the projects.json project (default: the one with github)")
    la.add_argument("--all", action="store_true", help="every worktree no lane holds, the quiet ones too")
    la.add_argument("--cleanup", action="store_true", help="a dry run classing each worktree by merge state, "
                                                           "unpushed and uncommitted work and board row, remove or keep")
    la.add_argument("--apply", action="store_true", help="with --cleanup, remove each worktree the dry run marks; "
                                                         "unpushed work is always kept")
    pr = sub.add_parser("prune", help="Worktrees and local branches whose pull request is merged or closed, "
                                      "or that the trunk holds with no pull request, or detached claim leftovers: a dry run with the reason for each keep, "
                                      "--apply removes them; --install prints the nightly task and a land hook")
    pr.add_argument("--project", help="the projects.json project (default: the one with github)")
    pr.add_argument("--apply", action="store_true", help="remove each worktree and delete each branch the dry run lists")
    pr.add_argument("--branch", help="only this branch")
    pr.add_argument("--orphans", action="store_true", help="with --apply: also remove the synced WSL and Linux-host copies no worktree names (the dry run lists them)")
    pr.add_argument("--remote", action="store_true", help="also delete the origin branch of each branch no pull request names whose tip the trunk holds")
    pr.add_argument("--install", action="store_true", help="print the nightly scheduled task and the land hook line; with --apply, register the task on this machine")
    pr.add_argument("--os", choices=("windows", "linux", "macos"), help="with --install: the target OS (default: this one)")
    td = sub.add_parser("tidy", help="Clutter agents leave: untracked files at the repository root, idle worktrees and "
                                     "expired out folder files, a dry run by default")
    td.add_argument("--project", help="the projects.json project (default: the one with github)")
    td.add_argument("--apply", action="store_true", help="remove what the dry run lists")
    td.add_argument("--days", type=int, help="age in days for root files and idle worktrees (default: lanes.json tidy.days, else 7)")
    td.add_argument("--verbose", action="store_true", help="also list each kept entry and why")
    td.add_argument("--force", action="store_true", help="also remove idle or merged worktrees that hold uncommitted paths; their branches stay")
    td.add_argument("--prune", action="store_true", help="instead: worktrees and local branches whose pull request is merged or closed (the prune command's rules; --apply removes them)")
    td.add_argument("--branch", help="with --prune: only this branch")
    td.add_argument("--remote", action="store_true", help="with --prune: also delete the origin branch of each branch no pull request names whose tip the trunk holds")
    td.add_argument("--install", action="store_true", help="print the nightly scheduled task (tidy --scheduled --apply) and the land hook line; with --apply, register the task on this machine")
    td.add_argument("--os", choices=("windows", "linux", "macos"), help="with --install: the target OS (default: this one)")
    td.add_argument("--scheduled", action="store_true", help="the nightly pass: finished worktrees and their local and origin branches, "
                                                              "kept when dirty, unpushed, stashed or held by a live lane, session, running dispatch job or build lock; "
                                                              "never main, dev or the default branch, never --force, never reap; --apply removes them")
    td.add_argument("--reap", action="store_true", help="with --apply: also stop the processes the reap section lists")
    td.add_argument("--orphans", action="store_true", help="with --apply: also remove the synced WSL and Linux-host copies no worktree names (the dry run lists them)")
    cs = sub.add_parser("clear-stale", help="This worktree's build-win32 link removed as a link (never the files it points at) and its stale index.lock removed when no git process holds it; nothing else")
    cs.add_argument("--repo", default=".", help="the worktree (default: here; inside a dispatcher job, only the job's own)")
    cs.add_argument("--link", default="build-win32", help="the link's name in the worktree (default build-win32; a name starting with build)")
    rp = sub.add_parser("reap", help="Processes a dead session left behind: parentless trees with no coding-agent client, live "
                                     "dispatch job, lock or listed service in them, past the grace; a dry run by default")
    rp.add_argument("--project", help="the projects.json project whose lanes.json reap section applies (default: the one with github)")
    rp.add_argument("--apply", action="store_true", help="stop each listed process by its pid, logged under the records")
    rp.add_argument("--verbose", action="store_true", help="also list each kept parentless tree and why")
    _add_round_command(sub)
    hl = sub.add_parser("health", help="Is the review loop working: each service's last pass, the reads waiting, "
                                       "the keeper STOP, the pool budget and the holds; exit 0 OK, 1 WARN, 2 FAIL")
    hl.add_argument("--project", help="the projects.json project (default: the one with github)")
    hd = sub.add_parser("health-digest", help="The health of every project with a github repository, sent to one project's "
                                              "session inbox only when a verdict or problem set changed since the last "
                                              "send; also checks that each running service has a scheduled task to restart it")
    hd.add_argument("--to", required=True, help="the projects.json project whose notify inbox_file takes the digest")
    hd.add_argument("--dry-run", action="store_true", help="print what would be sent; send nothing and keep no state")


def _add_round_command(sub) -> None:
    """The round digest and its one-pull-request packet."""
    rd = sub.add_parser("round", help="One digest of a coordinator round: the coordination file, the action "
                                      "queue, each open pull request, main's CI and the file's drift")
    rd.add_argument("--project", help="the projects.json project (default: the one with github)")
    rd.add_argument("--board", action="store_true", help="also print the coordination file's Now lines and Sessions rows")
    rd.add_argument("--pr", type=int, metavar="N", help="instead: one pull request's packet for a hand check: the fix "
                                                         "note, its own commits since the last hand-checked head (no "
                                                         "merges, no trunk commits) and their diff stat, red checks "
                                                         "with their error lines, the review items that hold, and the "
                                                         "draft, armed and hold state; capped at 2400 bytes")
    rd.add_argument("--checked", action="store_true", help="with --pr: record the head as hand-checked, so the next "
                                                           "packet lists only the commits after it")
    ch = sub.add_parser("changes", help="Only the rows of round, pr-actions and dispatch status that differ from this "
                                        "caller's last call; round and dispatch are read now, the action file's age is printed")
    ch.add_argument("--project", help="the projects.json project (default: the one with github)")
    ch.add_argument("--full", action="store_true", help="print every row, not only the changed ones, and keep them as the "
                                                        "baseline of the next call")


def _add_report_commands(sub) -> None:
    """The grades to rule-check: grades, costs and rule checks."""
    gr = sub.add_parser("grades", help="One quality grade per area from the stored records and git, fixed "
                                       "thresholds, no model: blockers refuted or dropped, escape candidates, "
                                       "churn and reverts; --explain AREA lists the records and commits")
    gr.add_argument("--project", help="the projects.json project (default: the one with github)")
    gr.add_argument("--since", metavar="YYYY-MM-DD", help="local date the window starts (default: window_days ago)")
    gr.add_argument("--ref", default="origin/main", help="the branch whose log is graded (default: origin/main)")
    gr.add_argument("--config", metavar="FILE", help="thresholds, areas and window (default: agent_tools/grades.json)")
    gr.add_argument("--explain", metavar="AREA", help="list the records and commits behind one area's numbers")
    gr.add_argument("--write", nargs="?", const="", metavar="FILE",
                    help="also write the rows as JSON (default: grades/<project>.json beside the records)")
    gr.add_argument("--no-fetch", action="store_true", help="skip git fetch of the ref (offline)")
    ro = sub.add_parser("router", help="Which reader each diff class would get from measured data: per class and "
                                       "reader the reads, valid blockers, escape candidates and cost, and the "
                                       "pick for each today's reader; --explain CLASS lists the records behind it")
    ro.add_argument("--project", help="the projects.json project (default: the one with github)")
    ro.add_argument("--since", metavar="YYYY-MM-DD", help="local date the window starts (default: every record)")
    ro.add_argument("--ref", default="origin/main", help="the branch whose log shows the fixes (default: origin/main)")
    ro.add_argument("--grades", metavar="FILE", help="the grades file for the area guard (default: grades/<project>.json)")
    ro.add_argument("--explain", metavar="CLASS", help="list the records, blockers and fixes behind one class's cells")
    ro.add_argument("--write", nargs="?", const="", metavar="FILE",
                    help="also write the table as JSON (default: router/<project>.json beside the records)")
    ro.add_argument("--no-fetch", action="store_true", help="skip git fetch of the ref (offline)")
    rm = sub.add_parser("rules-map", help="Every rule in the project's agent doc and rules folder and what enforces it: "
                                          "list shows each rule's enforcer, check exits 1 on a rule with no entry or a "
                                          "prose entry with no reason")
    rm.add_argument("action", nargs="?", choices=("list", "check"), default="list")
    rm.add_argument("--project", help="the projects.json project (default: the one with github)")
    cc = sub.add_parser("context-cost", help="The bytes and estimated tokens a session loads before its first turn, per role "
                                              "and source, biggest first, then the total; a source it cannot read is "
                                              "unread, never zero; no model")
    cc.add_argument("--project", help="the projects.json project whose context_cost block sets the sources "
                                      "(default: the one with github)")
    cc.add_argument("--config", metavar="FILE", help="a JSON file with the same object instead of the project's block")
    cc.add_argument("--root", help="the folder relative paths start from (default: the project's root, with --config "
                                   "the current folder)")
    cc.add_argument("--role", help="one role only (default: every role in the config)")
    tt = sub.add_parser("task-tokens", help="Tokens per lane task read from the session transcripts, no model: a task runs "
                                            "from a start message that opens with the project's lane opener to the lane's "
                                            "last SendMessage to its coordinator; a task cut off by a clear is listed, not counted")
    tt.add_argument("--project", help="the projects.json project whose task_tokens block sets the transcripts, opener and "
                                      "coordinator (default: the one with github)")
    tt.add_argument("--config", metavar="FILE", help="a JSON file with the same object instead of the project's block")
    tt.add_argument("--repo", metavar="OWNER/NAME", help="the GitHub repository for --quality (default: the project's)")
    tt.add_argument("--lane", help="one lane only, as the opener names it (default: every lane)")
    tt.add_argument("--since", metavar="TIME", help="tasks that start at or after a local time, YYYY-MM-DD or 'YYYY-MM-DD HH:MM'")
    tt.add_argument("--days", type=float, help="tasks that start within this many days of now (--since wins)")
    tt.add_argument("--until", metavar="TIME", help="tasks that start at or before a local time")
    tt.add_argument("--ended-since", metavar="TIME", help="counted tasks that end at or after a local time")
    tt.add_argument("--first", type=int, metavar="N", help="stop after the first N counted tasks in the window")
    tt.add_argument("--warn-turns", type=int, metavar="N", help="count the tasks that ran more than N turns (default: the project's first "
                                                                "coordination.context_warn threshold)")
    tt.add_argument("--quality", action="store_true", help="add pushes and red CI runs of each task's branch (reads gh)")
    oc = sub.add_parser("outcome-report", help="One page of quality, time and tokens per merged pull request for a window, no model: "
                                               "start to merge split into model, build, queue and wait; cost and tokens per merged "
                                               "item for jobs and for main checkout sessions; fix rounds and what started them; "
                                               "fix commits by scope; candidate escapes; refused commands by rule id; the exit-2 share; "
                                               "a part that cannot be read says so, never zero. The row is stored and the next run prints the change")
    oc.add_argument("--project", help="the projects.json project with a dispatch block and a github repository (default: the one with github)")
    oc.add_argument("--since", metavar="TIME", default="7d", help="the window's start: YYYY-MM-DD, 'YYYY-MM-DD HH:MM' or Nd for N days back (default 7d)")
    oc.add_argument("--until", metavar="TIME", help="the window's end, same forms (default: now)")
    oc.add_argument("--base", metavar="BRANCH", help="the branch merged pull requests and commits are read from (default: the dispatch block's trunk)")
    oc.add_argument("--repo", metavar="DIR", help="the checkout git reads run in (default: the dispatch block's repo)")
    oc.add_argument("--transcripts", metavar="DIR", help="the folder of the main checkout's session transcripts (default: the client's folder for the project's root path)")
    oc.add_argument("--store", metavar="FILE", help="the JSON rows file (default: outcome_report/<project>.jsonl under the records folder)")
    oc.add_argument("--no-store", action="store_true", help="print only: store no row")
    oc.add_argument("--install", action="store_true", help="print the weekly job (task XML, a systemd user timer with a crontab line, or a launchd plist), run nothing; with --apply, register it on this machine")
    oc.add_argument("--apply", action="store_true", help="with --install: register the weekly job on this machine")
    oc.add_argument("--os", choices=("windows", "linux", "macos"), help="with --install: the target OS (default: this one)")
    rc = sub.add_parser("rule-check", help="A deterministic check for a rule the agent docs only state in prose, run "
                                           "on a checkout with no model: list names them, all runs each, exit 1 "
                                           "on a finding (each line names the fix)")
    rc.add_argument("name", nargs="?", default="list", help="a check name, list or all (default: list)")
    rc.add_argument("--project", help="the projects.json project whose rule_checks module sets the checks "
                                      "(default: the one whose root is --root or the current folder)")
    rc.add_argument("--root", help="the checkout to read (default: the project's root with --project, else the "
                                   "current folder)")
    rc.add_argument("--commits", help="commit-subject: the git range to read (default: origin/main..HEAD)")


def _add_asks_command(sub) -> None:
    ac = sub.add_parser("asks-count", help="What a project still needs its outside coordinator for, counted with no model: the messages "
                                           "its coordinator session sent that coordinator and the commands that coordinator's sessions ran "
                                           "on the project's pull requests over a window, by kind, each with the self-serve command that "
                                           "answers it or none, and the total; a source that cannot be read says so, never zero")
    ac.add_argument("--project", help="the projects.json project with a coordination.ask_first block (default: the one with github)")
    ac.add_argument("--days", type=float, default=14.0, help="the window's length in days, ending now (default 14)")
    ac.add_argument("--since", metavar="TIME", help="the window's start instead of --days: YYYY-MM-DD, 'YYYY-MM-DD HH:MM' or Nd")
    ac.add_argument("--from-transcripts", action="append", metavar="DIR", help="the project's coordinator sessions' transcripts, a folder or glob, repeatable (default: its task_tokens block); replaces only the block's transcripts, so the block's opener and coordinator are still needed")
    ac.add_argument("--peer-transcripts", action="append", metavar="DIR", help="the outside coordinator's sessions' transcripts, a folder or glob, repeatable (default: the task_tokens block of the project with that coordinator)")


def _add_notes_sweep_command(sub) -> None:
    ns = sub.add_parser("notes-sweep", help="Moves the coordinator's finished notes lines to a dated archive file: a list line "
                                            "ending (until #N), (until item:ID), (until YYYY-MM-DD HH:MM) or (until pid:N) moves, with "
                                            "the lines nested under it, once the pull request merged or closed, the roadmap item is "
                                            "done, the time passed or the process is gone; nothing is deleted and an unread fact moves "
                                            "nothing. Also lists untagged lines that name a finished fact and each line or file over "
                                            "its limit. A dry run unless --apply; exits 1 on findings, 2 on a bad config")
    ns.add_argument("--project", help="the projects.json project with a coordination block (default: the one with github)")
    ns.add_argument("--apply", action="store_true", help="make the moves (default: only say them)")


def _add_gpu_command(sub) -> None:
    gs = sub.add_parser("gpu-stop", help="Who holds the GPU now: each run marker in <temp>/gpu-run with its pid, start time and "
                                         "process tree, and each Ollama model loaded; a dry run unless --apply, which with --reason "
                                         "ends each live run's whole process tree (a pid another process took since is never ended) "
                                         "and unloads each model, keeps the run's marker so its holder can start it again, and logs "
                                         "who, when and why; refused to a dispatcher job")
    gs.add_argument("--apply", action="store_true", help="end the live runs' process trees and unload the models; needs --reason")
    gs.add_argument("--reason", metavar="WHY", help="why, kept in mcp_records/recovery_log.jsonl with who and when")


def _add_report_bug(sub) -> None:
    rb = sub.add_parser("report-bug", help="Report a defect in these tools from a project that uses them: adds one open roadmap item "
                                           "(tags bug, reported; never ready or ranked up) to the tools' own project, which the "
                                           "reporting project's `report_bug` key in projects.json names; off with no key; a repeat "
                                           "of an open item adds nothing; a secret shape, a control character or an oversized "
                                           "field is refused")
    rb.add_argument("--title", help="the defect in one line")
    rb.add_argument("--command", dest="bug_command", help="the command that showed it")
    rb.add_argument("--expected", help="what it should have given")
    rb.add_argument("--actual", help="what it gave")
    rb.add_argument("--record", help="a path to the job record or log that shows it (kept as text, never read)")
    rb.add_argument("--sha", help="the commit of the tools the command ran against")
    rb.add_argument("--project", help="the reporting project (default: the one whose folder this is)")
    rb.add_argument("--dry-run", action="store_true", help="run every check and say what would be added; write and send nothing")
    rb.add_argument("--export", nargs="?", const="", metavar="PATH",
                    help="for a user outside the project: write the report as a redacted file (default bug-report-<key>.md here) "
                         "and print it whole with the tracker's link; needs no key, login, coordinator or network")


def _add_roadmap(sub) -> None:
    rp = sub.add_parser("roadmap", help="The open-work list as data: list, take <id> --lane L, done <id> --sha S "
                                        "(a commit on the trunk), check (exit 1 on a vanished item, a reworded one "
                                        "or a duplicate id or rank); stale (exit 1 on an open line or board row a merge left behind); add, intake, rank, ready, gate and snapshot are the "
                                        "coordinator's; list shows an item gated by a date, another item or a person's decision apart from open work; "
                                        "from-issue N (coordinator) adds an accepted issue as an unready item in your own --title and --detail, "
                                        "refused when they copy 12 words in a row from the issue; released (coordinator) closes the issue of each "
                                        "done item the release branch holds")
    rp.add_argument("action", choices=("list", "take", "done", "check", "stale", "add", "intake", "rank", "ready", "gate", "snapshot",
                                       "from-issue", "released"))
    rp.add_argument("id", nargs="?", help="the item's id (take, done, add, rank, ready, gate; intake: default from the title; "
                                          "from-issue: the issue's number)")
    rp.add_argument("--ref", help="released: the release branch a done item's commit must be on (default origin/main)")
    rp.add_argument("--gate", help="add, intake, gate: hold the item back from open work until a date (date:YYYY-MM-DD), another item is done "
                                   "(item:<id>) or a person decides (person:<name>, opened by gate --clear)")
    rp.add_argument("tag", nargs="?", help="ready: the dispatcher's tag, <model> <effort> [safety] [report] [docs] [area=..] "
                                           "[slug=..] [after=..] [size=..]")
    rp.add_argument("--run", help="add, intake: a long local run the run queue starts (python -m tasks run-queue), JSON as "
                                  '{"cmd": "...", "resource": "gpu", "not_before": "YYYY-MM-DDTHH:MM:SSZ", "cwd": "..."}; '
                                  "the item's rank is its place in the queue")
    rp.add_argument("--clear", action="store_true", help="ready: take the item out of the dispatcher's queue (needs --why); gate: drop the item's gate")
    rp.add_argument("--why", help="ready --clear: the reason the item leaves the queue; a drop with no reason is refused")
    rp.add_argument("--source", help="add, intake, ready: where the ask came from, with the names and decisions the text rules "
                                     "refuse in a commit; the brief a job gets leaves it out")
    rp.add_argument("--moves", help="add, intake, ready: the Havne number a new feature item should move: time to merge, cost "
                                    "per item, defects or refusals, then ': how' (required for llmorch features until 2027-01-25)")
    rp.add_argument("--inputs", action="append", help="add, intake, ready: a local file or folder a run_in job gets copied into "
                                                      "its clone, once per path (the item's inputs; ready replaces them)")
    rp.add_argument("--lane", help="take: the lane taking the item")
    rp.add_argument("--sha", help="done: the landed commit, on the trunk")
    rp.add_argument("--state", choices=("open", "doing", "done", "all"), help="list: only items in this state")
    rp.add_argument("--title", help="add, intake, from-issue: the item's one-line title")
    rp.add_argument("--rank", type=int, help="add, rank, intake: the item's place; others at or after it move down one "
                                             "(intake: default last)")
    rp.add_argument("--size", help="add, intake: S, S-M, M, M-L or L (from-issue: default S-M)")
    rp.add_argument("--tags", default="", help="add, intake: comma-separated tags")
    rp.add_argument("--detail", help="add, intake, from-issue: the item's longer text")
    rp.add_argument("--coordinator", action="store_true", help="the caller is the coordinator (add, intake, rank, ready, gate, snapshot)")
    rp.add_argument("--project", help="the projects.json project (default: the one with github)")


def _add_project_commands(sub) -> None:
    """The roadmap to features: roadmap, measurements, docs and features."""
    _add_roadmap(sub)
    _add_report_bug(sub)
    ms = sub.add_parser("measure", help="The measurement playbook: next names the next M-NN, the file with room for its "
                                         "entry and the index section to add to; check M-NN verifies the registration "
                                         "commit holds only that entry and its index bullet, that a sample file does "
                                         "not predate it and that a result names its decision; exit 1 on a problem")
    ms.add_argument("action", choices=("next", "check"))
    ms.add_argument("id", nargs="?", help="check: the entry, such as M-58")
    ms.add_argument("--root", help="the checkout to read (default: the current folder)")
    st = sub.add_parser("start", help="The first command of a session: where this checkout stands, stale claims in the "
                                      "project's notes (shas, branches, pull requests, paths), a smoke run and the "
                                      "health verdict; exit 0 OK, 1 WARN, 2 FAIL")
    st.add_argument("--project", help="the projects.json project (default: the one whose root is this repository)")
    st.add_argument("--health", action="store_true", help="instead: only the review loop's health (each service's last pass, the reads waiting, the keeper STOP, the pool budget and the holds); exit 0 OK, 1 WARN, 2 FAIL")
    st.add_argument("--no-fetch", action="store_true", help="skip git fetch origin (offline)")
    st.add_argument("--pause", action="store_true", help="before /clear: list each open worktree and unlanded branch the "
                                                         "notes section does not name, leaving out (and counting) the "
                                                         "worktrees the dispatcher or the run queue has a record of; exit 1 "
                                                         "when any, 0 when none (silent only when nothing was left out "
                                                         "either)")
    dc = sub.add_parser("doc-check", help="Claims in a project's committed docs that no longer match its code or records: "
                                           "links, cited paths, commands and flags, cited ADRs, symbols, versions and counts; "
                                           "each finding gives file:line, the claim, what is true now and the fix; exit 1 on any")
    dc.add_argument("paths", nargs="*", help="only these docs or folders, relative to the project root")
    dc.add_argument("--project", help="the projects.json project (default: the one whose root is this directory)")
    dc.add_argument("--root", help="check this checkout (a worktree) instead of the project's root")
    cc = sub.add_parser("config-check", help="Every project of projects.json loaded with the main checkout's own loader, no model: "
                                             "the error it gives, the key it does not know, any key no code there reads "
                                             "and what it takes but the hooks cannot use; "
                                             "run it after editing projects.json; exit 1 on any finding, 2 when it could not run")
    cc.add_argument("project", nargs="*", help="only these projects (default: every one)")
    cc.add_argument("--projects-file", metavar="FILE", help="the projects.json to check (default: the checkout's)")
    cc.add_argument("--main", metavar="DIR", help="load with this checkout's code instead of the main checkout's")
    cc.add_argument("--egress", action="store_true", help="instead, list every way each project's text can leave the machine "
                                                          "(client and model routes, code host, non-loopback reader URLs, hosted, shadow and verify "
                                                          "commands, tracing endpoint, state backup host, webhook, web tools, arm, client telemetry), "
                                                          "each on, off or unknown with its setting, from the config and environment alone; "
                                                          "exit 1 when a project with local_only true has one on")
    ft = sub.add_parser("features", help="The project's feature index read from a git ref with no model: each feature "
                                         "(command or page), its user-facing entry point, files, tests and docs; "
                                         "--write stores it, --check exits 1 when the stored index is stale against the ref")
    ft.add_argument("--project", help="the projects.json project (default: the one with github)")
    ft.add_argument("--ref", default="origin/main", help="the ref whose tree is read, never fetched (default: origin/main)")
    ft.add_argument("--root", help="read this clone instead of the project's root")
    ft.add_argument("--file", metavar="FILE", help="the stored index (default: features/<project>.json beside the records)")
    ft.add_argument("--write", action="store_true", help="store the index as JSON")
    ft.add_argument("--check", action="store_true", help="exit 1 when the stored index differs from the ref's tree")
    ft.add_argument("--touching", nargs="+", metavar="PATH", help="print the features whose files or core files include these paths, own files first")


def _add_board_commands(sub) -> None:
    """The board and precheck: the coordination table, then the local checks (_add_precheck_command)."""
    d = sub.add_parser("board", help="Edit the project's coordination table")
    d.nested = d.add_subparsers(dest="board_command")
    sr = d.nested.add_parser("set-row", help="Replace one row, found by its first cell, in place and print "
                                             "nothing; a tracked file is a dry run that prints the diff")
    sr.add_argument("key", help="the row's first cell, the lane name exactly")
    sr.add_argument("text", help="the Task cell's new text, or a whole row starting with |")
    sr.add_argument("--project", help="the projects.json project (default: the one with github)")
    sr.add_argument("--field", help="the column to set (default: the last); a text past the line cap is cut at a clause")
    sr.add_argument("--apply", action="store_true", help="write a tracked file too")
    sr.add_argument("--dry-run", action="store_true", help="show the diff and write nothing")
    bc = d.nested.add_parser("check", help="The board against its lanes.json limits: lines, bytes, line length, "
                                           "headings, the dated section's age, the table's columns and each named "
                                           "branch; exit 2 with each problem")
    bc.add_argument("--hook", action="store_true", help="read an edit hook's JSON on stdin and check only "
                                                        "when it edited the board")
    bs = d.nested.add_parser("session", help="Set a row's last cell, adding the row when it is missing; trims the "
                                             "trim section to fit, refuses an edit that breaks a limit")
    bs.add_argument("key", help="the row's first cell")
    bs.add_argument("text", help="the last cell's new text")
    bs.add_argument("--cell", action="append", help="COLUMN=TEXT for a middle column, repeatable")
    br = d.nested.add_parser("replace", help="Replace a text found exactly once; trims and refuses as session does")
    br.add_argument("old")
    br.add_argument("new")
    ba = d.nested.add_parser("add-line", help="Append one line under a section; trims and refuses as session does")
    ba.add_argument("text", help="the line to add")
    ba.add_argument("--section", required=True, help="the section's name, such as Owner or ## Owner")
    bp = d.nested.add_parser("pr", help="Set, add or drop a pull request's line by its number: the line that starts "
                                         "with #N (after an optional bullet), never a table row; refuses a board over "
                                         "its lanes.json limits and prints each one it breaks")
    bp.add_argument("number", type=int, help="the pull request's number")
    bp.add_argument("text", nargs="?", help="the line's new text; #N goes first when it does not start with it")
    bp.add_argument("--section", help="where to add the line when the board has none, such as Open or ## Open")
    bp.add_argument("--drop", action="store_true", help="instead: take the pull request's line out")
    bp.add_argument("--merged", action="store_true", help="instead: once GitHub says it merged, take its line out and "
                                                          "settle its roadmap line; every cited item is checked "
                                                          "before any changes, and a failed board write after the "
                                                          "roadmap settles says so: rerun to drop the line")
    for p in (bc, bs, br, ba, bp):
        p.add_argument("--project", help="the projects.json project (default: the one with github)")
    _add_precheck_command(sub)


def _add_precheck_command(sub) -> None:
    """precheck: the local checks, the pre-push hook run and its hook, the last kept verdict and the owner's skip."""
    pc = sub.add_parser("precheck", allow_abbrev=False, help="A project's cheap CI checks run locally on a git range, "
                                                             "and clang-tidy on its changed C++")
    pc.add_argument("range", nargs="?", default=None,
                    help="base..head; head is the checkout's HEAD (default: the trunk to HEAD, origin/main, "
                         "else the local main or master when there is no origin)")
    pc.add_argument("--project", help="the projects.json project (default: the one with github)")
    pc.add_argument("--repo", help="a clone or worktree of the project (default: the one here, else the "
                                     "project's root)")
    pc.add_argument("--compile-db", help="a compile_commands.json outside the checkout, such as a WSL build's "
                                         "(default: the project's lanes.json precheck.compile_db)")
    pc.add_argument("--install-hook", action="store_true",
                    help="print the pre-push hook for the project; with --apply, write it")
    pc.add_argument("--apply", action="store_true", help="write the hook")
    pc.add_argument("--pre-push", action="store_true",
                    help="what the hook runs: read git's pushed refs on stdin; clang-tidy that cannot run warns with its fix")
    pc.add_argument("--reuse-only", action="store_true",
                    help="with --pre-push: exit 0 when a pass from the last 15 minutes holds these refs at this HEAD "
                         "and base, a push only of deletes, or a sha the project's passed_records name or --remote "
                         "already holds, else 1; checks nothing. It, --kept, --since and --remote without --pre-push "
                         "exit 2 before any check, naming --last")
    pc.add_argument("--last", action="store_true",
                    help="print the kept verdict of the last finished precheck of this clean HEAD and base (the range's, "
                         "else the pre-push run's), failures included, with its age, and exit as that run did; 2 and "
                         "a none-kept line when there is none (an uncommitted change or another HEAD has none); runs "
                         "no check")
    pc.add_argument("--remote", help="with --reuse-only: the remote git is pushing to; a branch whose remote-tracking "
                                     "ref already holds the pushed sha is not checked again")
    pc.add_argument("--kept", action="store_true",
                    help="with --reuse-only: any pass still kept (a day) serves, not only one from the last 15 minutes; "
                         "the dispatcher's read of a lost job's checked head")
    pc.add_argument("--since", type=float, default=0,
                    help="with --reuse-only: a pass serves only when stamped at or after this time (epoch seconds), "
                         "the dispatcher's lost round's start")
    pc.add_argument("--parity-report", action="store_true",
                    help="each logged local parity result beside CI's for the same sha, and how many agree")
    pc.add_argument("--fix-round-report", action="store_true",
                    help="each logged quick push (a fix round or a first push) with its skipped steps' CI results, then "
                         "the count of quick pushes and the reds a skipped step would have caught, each by kind, and "
                         "the minutes saved")
    skip = pc.add_mutually_exclusive_group()
    skip.add_argument("--owner-skip", metavar="UNTIL",
                      help="owner only, at a console after a typed yes: every precheck of this repository skips its "
                           "build and test steps until UNTIL (HH:MM, or an ISO time) and says so; needs --why")
    skip.add_argument("--owner-skip-clear", action="store_true", help="remove the owner's skip: every step runs again")
    pc.add_argument("--why", help="with --owner-skip: the reason every skipped precheck prints")


def _add_verify_commands(sub) -> None:
    """The turn to ui-run: verify, mutation, landing, ADR numbers and the app."""
    tu = sub.add_parser("turn", help="A project's verify commands through its per-machine test lock: the build "
                                     "in the machine's build slot, then the test command locked, first come first served")
    tu.add_argument("--queue", help="the turn.queues entry in lanes.json (default: the first)")
    tu.add_argument("--project", help="the projects.json project (default: the one with github)")
    tu.add_argument("--repo", help="the tree to verify (default: the current folder)")
    tm = tu.add_mutually_exclusive_group()
    for flag, mode, text in (("--whole", "whole", "the whole command (else test) under the lock"),
                             ("--build-only", "build", "the build command in the machine's build slot"),
                             ("--tests-only", "tests", "the test command under the lock"),
                             ("--run", "run", "the command after -- under the lock"),
                             ("--build-lock", "build-lock", "the command after -- alone in the machine's build slot, "
                                                            "passing through inside a held one")):
        tm.add_argument(flag, dest="mode", action="store_const", const=mode, help=text)
    tu.add_argument("--result", help="write sha, tree, dirty, mode, status, rc and steps here, key=value a line")
    tu.add_argument("extra", nargs=argparse.REMAINDER, help="-- then arguments added to each command, or "
                                                            "--run's command")
    mc = sub.add_parser("mutate-changed", help="A project's CI mutation gate on the branch's changed lines before a push: "
                                               "its own mut_gate and mut_lines scripts, the mutation on the Linux host's "
                                               "ssh slot when its place is free, else in WSL under the test lock; exit 0 clean, 1 a judged survivor, 2 cannot run")
    mc.add_argument("--project", help="the projects.json project (default: the one with github)")
    mc.add_argument("--repo", help="the checkout to mutate (default: the one here, else the project's root)")
    mc.add_argument("--base", help="the trunk ref the branch's merge base is taken against (default: lanes.json mutate.base)")
    pl = sub.add_parser("pre-land", help="Before a land: precheck against the trunk, then the branch's last merge "
                                          "of it rebuilt (its conflicted files' targets, through the project's "
                                          "build command) and the cases those files name run; never pushes")
    pl.add_argument("--base", help="the trunk ref (default origin/main, else the local main or master when there "
                                   "is no origin)")
    pl.add_argument("--project", help="the projects.json project (default: the one with github)")
    pl.add_argument("--repo", help="the checkout to land (default: the one here, else the project's root)")
    pl.add_argument("--compile-db", help="a compile_commands.json naming each source's target (default: the "
                                         "project's lanes.json precheck.compile_db)")
    an = sub.add_parser("adr-next", help="The next free ADR number: the highest on main or claimed by an open "
                                         "pull request's diff, plus one, and who claims which")
    an.add_argument("--project", help="the projects.json project (default: the one with github)")
    an.add_argument("--repo", help="the project's clone, holding GitHub's main (default: the project's root)")
    an.add_argument("--branch", help="the branch whose ADRs are taken (default: the project's dispatch trunk, else main)")
    an.add_argument("--dir", action="append", help="a folder of ADR files, repeatable (default docs/decisions and "
                                               "docs/adr)")
    ar = sub.add_parser("adr-reserve", help="Reserve the job's own ADR number: the next free on the trunk, on every "
                                            "dispatch branch and in the dispatch state folder's reservations, taken under "
                                            "a lock; the same item asking again gets the same number")
    ar.add_argument("--project", help="the projects.json project (default: the one with github)")
    ar.add_argument("--repo", help="the checkout whose branches are read (default: the current folder)")
    ar.add_argument("--item", help="who the number is for (default: the checkout's branch)")
    ar.add_argument("--branch", help="the trunk branch (default: the project's dispatch trunk, else main)")
    ar.add_argument("--state-dir", help="the folder holding the reservations (default: the project's dispatch state_dir)")
    ar.add_argument("--no-fetch", action="store_true", help="read the branches this clone has, without a git fetch first")
    ur = sub.add_parser("ui-run", help="Build an app tree in its worktree, run its desktop app offscreen or its CLI on "
                                       "mock:// and replay:// (never a real adapter), with per-worktree settings, "
                                       "stopped by PID")
    ur.add_argument("--repo", help="the worktree (default: the current folder)")
    ur.add_argument("--project", help="the projects.json project whose build slot the build takes (default: none)")
    ur.add_argument("--build", action="store_true", help="build the x86 surrogate, then the main tree, each in the "
                                                          "environment its lanes.json ui_run.env command prints, if any")
    ur.add_argument("--cmake-option", action="append", metavar="-DNAME=VALUE",
                    help="reconfigure the main tree with this option first (repeatable), e.g. a test-only grab hook")
    ur.add_argument("--build-dir", default="build", help="the main build folder (default build)")
    ur.add_argument("--x86-dir", default="build-win32", help="the x86 surrogate's build folder (default build-win32)")
    ur.add_argument("--app", action="store_true", help="start the app offscreen, wait for its startup line, stop it by PID")
    ur.add_argument("--uri", help="the mock:// or replay:// URI passed to the app")
    ur.add_argument("--ready", help="a regex for the startup line in the app's output (default: the app has run --seconds)")
    ur.add_argument("--timeout", type=float, default=30.0, help="seconds to wait for the startup line (default 30)")
    ur.add_argument("--seconds", type=float, default=2.0, help="seconds the app must stay up after it (default 2)")
    ur.add_argument("--screen", action="append", metavar="NAME",
                    help="a named screen to grab (repeatable): the app runs offscreen with HAVNE_GRAB_DIR and HAVNE_GRAB_SCREEN "
                         "set and must write <NAME>.png; the path is printed (a run with no file exits 1)")
    ur.add_argument("extra", nargs=argparse.REMAINDER, help="-- then havne-cli arguments, run on the offline transport")


def _add_batch_command(sub) -> None:
    ba = sub.add_parser("batch", allow_abbrev=False,
                        help="One local integration verify for several ready changes on disjoint areas: a dry run "
                             "names what it would batch and why; --apply merges pull requests onto the trunk in a "
                             "local worktree, verifies once through turn, and never pushes or arms")
    ba.add_argument("--project", help="the projects.json project (default: the one with github)")
    src = ba.add_mutually_exclusive_group()
    src.add_argument("--prs", help="the pull requests, N,M (default: 2 to 4 picked from the open ones)")
    src.add_argument("--lanes", action="store_true",
                     help="lanes waiting in the verify or build queue with committed, unpushed work (a dry run only)")
    ba.add_argument("--changed", action="store_true", help="verify with --changed over the union (default: full)")
    ba.add_argument("--apply", action="store_true", help="merge and verify (default: a dry run)")


def _add_lane_open_command(sub) -> None:
    ln = sub.add_parser("lane", help="`open` runs the start gate on the start file, sets the lane's row, opens the "
                                     "session in a terminal tab from lanes.json launch (wt.exe on Windows) and records "
                                     "its pid; `close` refuses unless the row reads idle and the lane holds nothing "
                                     "unpushed or uncommitted, then stops only the recorded pid and marks the row cleared")
    ln.add_argument("action", choices=("open", "close"))
    ln.add_argument("lane", help="the lane's row in the coordination table")
    ln.add_argument("--project", help="the projects.json project (default: the one with github)")
    ln.add_argument("--model", help="open: the session's model, as the client takes it")
    ln.add_argument("--effort", help="open: the session's effort level")
    ln.add_argument("--start-file", help="open: the start text, opening 'You are <lane>'")
    ln.add_argument("--task", help="open: the row's task cell (default: the start's text after 'one task:')")
    ln.add_argument("--cwd", help="open: the session's folder (default: the project root)")
    ln.add_argument("--dry-run", action="store_true", help="print the gate's answer, the row diff and the launch; "
                                                           "write, launch and stop nothing")


def _add_coord_command(sub) -> None:
    co = sub.add_parser("coord", help="`open` opens the coordinator as `lane open` opens a lane, its record named to the "
                                      "session; `saved` confirms the save the Stop hook asks for past "
                                      "coordination.restart.context_tokens; `restart` sweeps for a confirmed save "
                                      "to carry out, --run carries out the hook's request (ADR-0206)")
    co.add_argument("action", choices=("open", "saved", "restart"))
    co.add_argument("--project", help="the projects.json project (default: the one with github)")
    co.add_argument("--model", help="open: the session's model, as the client takes it")
    co.add_argument("--effort", help="open: the session's effort level")
    co.add_argument("--start-file", help="open: the start text, opening 'You are <coordinator>'")
    co.add_argument("--task", help="open: the row's task cell (default: the start's text after 'one task:')")
    co.add_argument("--cwd", help="open: the session's folder (default: the project root)")
    co.add_argument("--dry-run", action="store_true", help="open: print the gate's answer, the row diff and the launch")
    co.add_argument("--question", action="append", help="saved: one open question to the owner, its full text and "
                                                         "context (repeat for each)")
    co.add_argument("--running", action="append", help="saved: one piece of running work and how to find it "
                                                        "(repeat for each)")
    co.add_argument("--run", action="store_true", help="restart: carry out the request the Stop hook wrote (the "
                                                       "detached run); without it, the 10-minute sweep")
    co.add_argument("--clear-hold", action="store_true", help="restart: clear the hold a failed restart set")
    co.add_argument("--install", action="store_true", help="restart: print the 10-minute sweep's job; with --apply, "
                                                           "register it on this machine")
    co.add_argument("--apply", action="store_true", help="restart --install: register the job")
    co.add_argument("--os", choices=("windows", "linux", "macos"), help="restart --install: the target OS (default: "
                                                                        "this one)")


def build_parser() -> tuple[argparse.ArgumentParser, tuple[str, ...]]:
    """The command line's parser and its subcommands' names."""
    parser = Parser(prog=PROG, usage="%(prog)s <command> [args]", description=DESCRIPTION)
    # trap: without prog, argparse before 3.14 builds each command's prog from the custom usage above
    sub = parser.add_subparsers(dest="command", required=True, prog=PROG)
    _add_log_commands(sub)
    _add_github_commands(sub)
    _add_range_commands(sub)
    _add_pr_commands(sub)
    _add_lane_commands(sub)
    _add_lane_open_command(sub)
    _add_coord_command(sub)
    _add_report_commands(sub)
    _add_asks_command(sub)
    _add_notes_sweep_command(sub)
    _add_gpu_command(sub)
    _add_project_commands(sub)
    _add_board_commands(sub)
    _add_verify_commands(sub)
    _add_batch_command(sub)
    _add_common(sub)
    names = tuple(sub.choices)
    parser.full_help = parser.format_help
    parser.format_help = lambda: short_help(names)
    return parser, names
