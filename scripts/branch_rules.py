"""Prints the main and dev rulesets a job's credential cannot bypass and checks the live ones through gh; applies nothing (ADR-0182)."""

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Callable, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tasks import github_host  # noqa: E402

BRANCHES = ("main", "dev")
PREFIX = "job-isolation-"
CHECKS = ("ci-ok", "prose")
ACTIONS_APP_ID = 15368
ADMIN_ROLE_ID = 5
GH_TIMEOUT_S = 60
LOOSER_IF_TRUE = ("do_not_enforce_on_create",)
BYPASS = [{"actor_id": ADMIN_ROLE_ID, "actor_type": "RepositoryRole", "bypass_mode": "always"}]
PR_PARAMS = {"required_approving_review_count": 0, "dismiss_stale_reviews_on_push": False,
             "require_code_owner_review": False, "require_last_push_approval": False,
             "required_review_thread_resolution": False}


def name(branch: str) -> str:
    return PREFIX + branch


def ruleset(branch: str) -> dict:
    """The ruleset for one branch: no deletion, no force push, a pull request with the required checks, each check pinned to
    the GitHub Actions app so a status a job's credential posts does not pass it, and the repository admin role, the
    coordinator's, as the only bypass."""
    if branch not in BRANCHES:
        raise ValueError(f"no ruleset for branch {branch!r}: one of {', '.join(BRANCHES)}")
    checks = [{"context": c, "integration_id": ACTIONS_APP_ID} for c in CHECKS]
    return {
        "name": name(branch),
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": [f"refs/heads/{branch}"], "exclude": []}},
        "bypass_actors": [dict(a) for a in BYPASS],
        "rules": [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            {"type": "pull_request", "parameters": dict(PR_PARAMS)},
            {"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": False, "do_not_enforce_on_create": False,
                "required_status_checks": checks}},
        ],
    }


def api_args(host: str = github_host.DEFAULT_HOST) -> List[str]:
    """The gh api arguments naming the server: none for the default host, else --hostname HOST."""
    return [] if host == github_host.DEFAULT_HOST else ["--hostname", host]


def apply_command(repo: str, branch: str, host: str = github_host.DEFAULT_HOST) -> str:
    """The command a person runs to create the ruleset; this script never runs it."""
    named = "".join(f" {a}" for a in api_args(host))
    return f"python scripts/branch_rules.py json --branch {branch} | gh api{named} --method POST repos/{repo}/rulesets --input -"


def origin_repo(run: Callable = subprocess.run, host: str = github_host.DEFAULT_HOST) -> Optional[str]:
    """owner/name of the origin remote when it names the host, else None."""
    try:
        out = run(["git", "remote", "get-url", "origin"], capture_output=True, text=True, timeout=GH_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    return github_host.remote_repo(out.stdout, host) if out.returncode == 0 else None


def gh_json(args: List[str], run: Callable, host: str = github_host.DEFAULT_HOST):
    """The parsed output of one read-only gh api call; RuntimeError naming the call when it fails or is not JSON."""
    try:
        out = run(["gh", "api", *api_args(host), *args], capture_output=True, text=True, encoding="utf-8",
                  timeout=GH_TIMEOUT_S, **github_host.gh_kwargs(host))
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"gh api {' '.join(args)}: {exc}") from None
    if out.returncode != 0:
        raise RuntimeError(f"gh api {' '.join(args)}: {(out.stderr or out.stdout).strip()[:300]}")
    try:
        return json.loads(out.stdout)
    except ValueError:
        raise RuntimeError(f"gh api {' '.join(args)}: output is not JSON") from None


def problems(want: dict, live: dict) -> List[str]:
    """What makes the live ruleset looser than the wanted one: an extra or missing bypass, enforcement off, the branch not
    matched, a rule missing or with other parameters, a required check missing or not pinned to its app. Extra checks and
    extra rules are stricter and pass."""
    out = []
    label = want["name"]
    if live.get("enforcement") != "active":
        out.append(f"{label}: enforcement is {live.get('enforcement')!r}, not 'active'")
    ref = want["conditions"]["ref_name"]["include"][0]
    cond = (live.get("conditions") or {}).get("ref_name") or {}
    if ref not in (cond.get("include") or []) or ref in (cond.get("exclude") or []):
        out.append(f"{label}: does not match {ref}")
    key = lambda a: (a.get("actor_type"), a.get("actor_id"), a.get("bypass_mode"))  # noqa: E731
    if sorted(map(key, live.get("bypass_actors") or [])) != sorted(map(key, want["bypass_actors"])):
        out.append(f"{label}: bypass actors are {live.get('bypass_actors')}, want only the repository admin role")
    rules = {r.get("type"): r.get("parameters") or {} for r in live.get("rules") or []}
    for rule in want["rules"]:
        kind = rule["type"]
        if kind not in rules:
            out.append(f"{label}: no {kind} rule")
            continue
        for k, v in (rule.get("parameters") or {}).items():
            have = rules[kind].get(k)
            if k == "required_status_checks":
                pairs = {(c.get("context"), c.get("integration_id")) for c in have or [] if isinstance(c, dict)}
                out.extend(f"{label}: required check {c['context']} from app {c['integration_id']} is missing"
                           for c in v if (c["context"], c["integration_id"]) not in pairs)
            elif k == "required_approving_review_count":
                if not isinstance(have, int) or have < v:
                    out.append(f"{label}: {kind}.{k} is {have!r}, want at least {v}")
            elif k in LOOSER_IF_TRUE:
                if have is not False:
                    out.append(f"{label}: {kind}.{k} is {have!r}, want False")
            elif v is False:
                continue
            elif have != v:
                out.append(f"{label}: {kind}.{k} is {have!r}, want {v!r}")
    return out


def check(repo: str, run: Callable = subprocess.run, host: str = github_host.DEFAULT_HOST) -> List[str]:
    """Every problem with the live rulesets and the admin role on the host; empty when both rulesets stand as wanted. A
    read that fails is a problem, never a pass."""
    try:
        listed = gh_json([f"repos/{repo}/rulesets"], run, host)
        by_name = {r.get("name"): r.get("id") for r in listed if isinstance(r, dict)}
        out = []
        for branch in BRANCHES:
            want = ruleset(branch)
            if want["name"] not in by_name:
                out.append(f"{want['name']}: missing; the owner applies it with: {apply_command(repo, branch, host)}")
                continue
            out.extend(problems(want, gh_json([f"repos/{repo}/rulesets/{by_name[want['name']]}"], run, host)))
        owner = repo.split("/")[0].lower()
        admins = gh_json([f"repos/{repo}/collaborators?permission=admin&affiliation=all&per_page=100"], run, host)
        extra = sorted(a.get("login", "?") for a in admins if isinstance(a, dict) and a.get("login", "").lower() != owner)
        if extra:
            out.append(f"admin role, the bypass, is also held by {', '.join(extra)}: a job credential must not be an admin")
        return out
    except RuntimeError as exc:
        return [f"cannot read the live rulesets: {exc}"]


def main(argv: Optional[List[str]] = None, run: Callable = subprocess.run) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    show = sub.add_parser("show", help="print each ruleset's JSON and the gh api command that applies it")
    one = sub.add_parser("json", help="print one ruleset's JSON alone, for the apply command's pipe")
    one.add_argument("--branch", required=True, choices=BRANCHES)
    chk = sub.add_parser("check", help="read the live rulesets; exit 1 when one is missing, looser, or unreadable")
    for p in (show, chk):
        p.add_argument("--repo", help="owner/name (default: the origin remote)")
        p.add_argument("--host", default=github_host.DEFAULT_HOST,
                       help="the server's bare host name (default: %(default)s)")
    args = ap.parse_args(argv)
    if args.cmd == "json":
        print(json.dumps(ruleset(args.branch), indent=2))
        return 0
    try:
        host = github_host.parse(args.host, "--host")
    except github_host.HostError as exc:
        print(exc, file=sys.stderr)
        return 2
    repo = args.repo or origin_repo(run, host)
    if not repo:
        print(f"no --repo and the origin remote is not a {host} URL", file=sys.stderr)
        return 2
    if args.cmd == "show":
        for branch in BRANCHES:
            print(f"# {name(branch)}")
            print(json.dumps(ruleset(branch), indent=2))
            print(f"# apply (the owner, not a job): {apply_command(repo, branch, host)}")
        return 0
    found = check(repo, run, host)
    for line in found:
        print(line)
    if not found:
        print(f"ok: {', '.join(name(b) for b in BRANCHES)} stand on {repo}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
