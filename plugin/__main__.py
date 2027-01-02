"""The plugin's command line: install into a target repository, or check an install."""

import argparse
import json
import sys
from pathlib import Path

_PACKAGE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _PACKAGE]
sys.path.insert(0, str(_PACKAGE.parent))

from plugin import coord_text, install  # noqa: E402
from tasks import job_guard  # noqa: E402


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="plugin", description="Install LLM Orchestrator into a git repository, or check an install")
    sub = p.add_subparsers(dest="command", required=True)
    i = sub.add_parser("install", help="Name the repository in projects.json (drafting its profile), then write "
                                       "its skills and MCP entry; keeps every entry and file that exists")
    i.add_argument("repo", help="the target git repository")
    i.add_argument("--name", help="the project name (default: the repository folder's name)")
    i.add_argument("--client", action="append", help="a client whose MCP config gets the llmorch entry; repeat or "
                   "separate with commas (default: mcp-json); see the manifest's clients table")
    i.add_argument("--projects-file", type=Path, help="the projects.json to write (default: this checkout's)")
    i.add_argument("--commit", action="store_true", help="leave the written files for the repository to commit "
                   "(default: add them to .git/info/exclude so nothing shows in git status)")
    i.add_argument("--apply", action="store_true", help="also write the commit-msg hook that refuses attribution "
                   "trailers (an existing hook is kept as commit-msg.local and runs first)")
    i.add_argument("--user-attribution-off", action="store_true", help="also merge the attribution-off setting into "
                   "your own user settings file, after copying it to a backup (never done without this flag)")
    i.add_argument("--adopt", action="store_true", help="also rewrite each unmarked file at a skill path of the plugin "
                   "with the marker line, so a later install refreshes it (a file elsewhere is never touched)")
    i.add_argument("--no-local-review", action="store_true", help="draft the profile with no reviewer or engineer text, "
                   "for a repository that is reviewed only by a hosted model")
    h = sub.add_parser("hooks", help="Merge the project's coordination hooks into the repository's "
                                     "settings file under .claude (a dry run unless --apply); --uninstall removes them")
    h.add_argument("repo", help="the target git repository")
    h.add_argument("--project", help="the project name (default: the entry whose root is the repository)")
    h.add_argument("--projects-file", type=Path, help="the projects.json to read (default: this checkout's)")
    h.add_argument("--apply", action="store_true", help="write the settings; without it, print what would change")
    h.add_argument("--replace", action="append", metavar="PATTERN", help="also remove each hook command in the "
                   "settings and the local settings that matches this regular expression (repeat; with the "
                   "project's coordination.replaces); it never removes the plugin's own hooks")
    h.add_argument("--uninstall", action="store_true", help="take out the hooks this plugin installed, keeping any other")
    k = sub.add_parser("coord", help="Write the coordinator and lane skills and the silent-terminal output style "
                                     "from the project's coordination block (a dry run unless --apply)")
    k.add_argument("repo", help="the target git repository")
    k.add_argument("--project", help="the project name (default: the entry whose root is the repository)")
    k.add_argument("--projects-file", type=Path, help="the projects.json to read (default: this checkout's)")
    k.add_argument("--apply", action="store_true", help="write the files; without it, print what would change")
    k.add_argument("--uninstall", action="store_true", help="remove the files this plugin wrote, keeping any other")
    k.add_argument("--role", choices=coord_text.ROLES, help="write only this role's skill and remove the other role's "
                   "skill this plugin wrote (default: both skills)")
    k.add_argument("--client", action="append", metavar="NAME", help="write the skills only into this client's skill folders "
                   "(repeat or comma-separate; default: the block's coordination.clients, else every client's)")
    s = sub.add_parser("setup", help="Detect the repository's language, test command and trunk, then write its project "
                                     "entry, precheck check and first skills under it, asking before each file")
    s.add_argument("repo", nargs="?", default=".", help="the target git repository (default: here)")
    s.add_argument("--name", help="the project name (default: the repository folder's name)")
    s.add_argument("--client", action="append", help="a client whose skill folders get the skills; repeat or separate "
                   "with commas (default: mcp-json, or the clients the last setup chose)")
    s.add_argument("--test-command", help="the command line that runs the tests, in place of the detected one")
    s.add_argument("--enable", action="append", metavar="NAME", help="also write this skill setup leaves off (repeat); "
                   "the answer's off list names each part left off and its command")
    s.add_argument("--commit", action="store_true", help="leave the written files for the repository to commit "
                   "(default: add them to .git/info/exclude so nothing shows in git status)")
    s.add_argument("--dry-run", action="store_true", help="list the files it would write or remove, and write nothing")
    s.add_argument("--yes", action="store_true", help="answer yes to every question (no terminal needed)")
    s.add_argument("--uninstall", action="store_true", help="remove the files setup wrote and its exclude lines, "
                   "keeping any file changed since")
    c = sub.add_parser("check", help="Run the installed skills' commands and the installed MCP entry on a "
                                     "fixture, no model")
    c.add_argument("repo", help="the target git repository")
    c.add_argument("--project", help="the project name (default: the entry whose root is the repository)")
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "install":
            answer = install.install(args.repo, args.name, args.projects_file,
                                    client_names=[c for a in args.client or [] for c in a.split(",") if c],
                                    commit=args.commit, local_review=not args.no_local_review,
                                    apply=args.apply, user_attribution_off=args.user_attribution_off,
                                    adopt=args.adopt)
        elif args.command == "setup":
            from plugin import setup_repo
            ask = (lambda _q: False) if args.dry_run else setup_repo.terminal_ask(args.yes)
            answer = (setup_repo.uninstall(args.repo, ask, args.dry_run) if args.uninstall else
                      setup_repo.setup(args.repo, ask, args.name, [c for a in args.client or [] for c in a.split(",") if c],
                                       args.enable, args.test_command, args.commit, args.dry_run))
        elif args.command == "hooks":
            answer = install.hooks(args.repo, args.project, args.projects_file, args.apply, args.uninstall, args.replace)
        elif args.command == "coord":
            answer = install.coord(args.repo, args.project, args.projects_file, args.apply, args.uninstall,
                                  args.role, [c for a in args.client or [] for c in a.split(",") if c])
        else:
            from plugin import check
            try:
                answer = check.check(args.repo, args.project)
            except check.CheckFailed as exc:
                print(f"check failed: {exc}", file=sys.stderr)
                return 1
    except install.UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (install.InstallError, job_guard.JobRefused) as exc:
        print(f"cannot install: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(answer, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
