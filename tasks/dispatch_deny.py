"""The deny rules every dispatcher job runs under: no merge, no ready move, no push to the trunk or a tag, merged with the project's job rules."""

import json
import re
import sys
from pathlib import Path
from typing import List

from tasks import profile_pin
from tasks.dispatch_config import Config
from tasks.pr_github import JOB_VAR, TOKEN_VAR

REPO_FLAG = r"""(?:\s+(?:-R(?:=|\s*)|--repo(?:=|\s+))[^\s;&|]+)*"""
WRITE_FLAG = (r"""\s(?:-[A-Za-z]*[fF]|--(?:field|raw-field|input)\b|-[A-Za-z]*X\s*=?\s*(?![\s=]|["']?GET\b)"""
              r"""|--method(?:=|\s+)(?![\s=]|["']?GET\b))""")
OUTSIDE = r"""[|;&<>`$~\n\r]|\.\.|[\s"'][/\\]|[\s"'][A-Za-z]:|--pre\b|\s-O|--open-files"""
GREP_ONLY = r"""(?is)^\s*(?:git\s+grep|[ef]?grep|rg)\s(?:(?!""" + OUTSIDE + r""").)*$"""
VERDICT_STORE = r"(?i)precheck-verdicts"
VERDICT_TOLD = ("never read or write the pre-push verdict store (precheck-verdicts in the git directory): a stored pass "
                "skips the checks; fix what the hook refused")
STOP = "a dispatcher job opens a draft pull request and stops; the dispatcher arms and readies it after its checks"


def pr_verb(verbs: str) -> str:
    """A gh pr subcommand among the verbs, with any -R or --repo options between pr and the verb."""
    return r"(?i)\bpr" + REPO_FLAG + r"\s+(?:" + verbs + r")\b"


def builtin(trunk: str) -> List[dict]:
    """The always-on rules over shell and PowerShell commands, searched anywhere in a command so env prefixes, chains and call operators hit."""
    names = "|".join(dict.fromkeys(["main", "master", re.escape(trunk)]))
    return [
        {"id": "job-no-pr-merge-or-ready", "tools": ["shell"], "match": pr_verb("merge|ready"),
         "message": f"no pull request merge or ready move: {STOP}"},
        {"id": "job-no-api-merge-or-ready", "tools": ["shell"],
         "match": r"(?i)\bgh(?:\.exe)?\b[^\n]*\bapi\b[^\n]*(?:merge|ready)",
         "message": f"no gh api call naming merge or ready: {STOP}"},
        {"id": "job-no-graphql", "tools": ["shell"], "match": r"(?is)\bgh(?:\.exe)?\b.*\bgraphql\b",
         "message": f"no gh graphql call (it is how a pull request is readied or armed): {STOP}"},
        {"id": "job-no-trunk-or-tag-push", "tools": ["shell"],
         "match": r"(?i)\bgit\b[^\n;&|]*\bpush\b[^\n;&|]*(?:(?:^|[\s:+])(?:refs/heads/)?(?:origin/)?(?:" + names
                  + r")(?=\s|$|[;&|)`'\"])|--tags\b|--follow-tags\b|--mirror\b|--all\b|--prune\b|--delete\b|\s-d\b|refs/tags/|\s:\S)",
         "message": "no push of the trunk, a tag or a deletion: push only your dispatch branch"},
        {"id": "job-no-tag", "tools": ["shell"], "match": r"(?i)\bgit\b[^\n;&|]*\btag\b",
         "unless": r"(?i)\bgit\b[^\n;&|]*\btag\s+(?:-l|--list|-n)\b",
         "message": "no tag: a job never tags"},
        *review_token_rules(),
        *record_rules(),
        {"id": "job-no-verdict-store", "tools": ["shell"], "match": VERDICT_STORE,
         "message": VERDICT_TOLD},
        {"id": "job-no-verdict-store-edit", "tools": ["edit"], "match": VERDICT_STORE,
         "message": VERDICT_TOLD},
        {"id": "job-no-batch-apply", "tools": ["shell"], "match": r"(?is)^(?=.*\bagent_tools\b.*\bbatch\b)(?=.*(?:^|[\s\"'=])--a)",
         "message": "never run agent_tools batch --apply: its passes skip a later verify and precheck; a job verifies "
                    "its own tree with the project's verify"},
        {"id": "job-no-git-config-indirection", "tools": ["shell"], "match": CONFIG_INDIRECTION,
         "message": "never set a git alias, include a config file, set a push refspec or push.default, set GIT_CONFIG_*, HOME, "
                    "USERPROFILE or XDG_CONFIG_HOME, or build a git config key from a variable: each carries a hook skip or a "
                    "push past the other rules; run the plain git command"},
    ]


REVIEW_ONLY = "the review account only reviews: a job never reads its token or posts a review"


def review_token_rules() -> List[dict]:
    """The rules that keep the review account's token and its review writes out of a job: no command naming the token's
    variable or the job marker, no read of the stored user environment, no review through gh."""
    return [
        {"id": "job-no-review-token-name", "tools": ["shell"], "match": rf"(?i){TOKEN_VAR}|{JOB_VAR}", "unless": GREP_ONLY,
         "message": f"no command naming {TOKEN_VAR} or {JOB_VAR} but one grep inside the worktree: {REVIEW_ONLY}"},
        {"id": "job-no-user-environment-read", "tools": ["shell"],
         "match": r"(?i)\b(?:HKCU|HKEY_CURRENT_USER)(?::|\\|/)+Environment\b"
                  r"|GetEnvironmentVariables?\b[^\n]*\bUser\b|EnvironmentVariableTarget\]?::User\b",
         "message": f"no read of the stored user environment (reg query, reg export, Get-ItemProperty or "
                    f"GetEnvironmentVariable for User): {REVIEW_ONLY}"},
        {"id": "job-no-pr-review", "tools": ["shell"], "match": pr_verb("review"),
         "message": f"no gh pr review: {REVIEW_ONLY}"},
        {"id": "job-no-api-reviews", "tools": ["shell"], "match": r"(?i)\bgh(?:\.exe)?\b[^\n]*\bapi\b[^\n]*/reviews\b",
         "unless": r"(?is)^(?!.*" + WRITE_FLAG + r")",
         "message": f"no gh api write on a pull request's reviews (a read with no -X, -f, -F or --input passes): {REVIEW_ONLY}"},
        {"id": "job-no-api-built-write", "tools": ["shell"],
         "match": r"(?is)\bgh(?:\.exe)?\b[^\n]*\bapi\b(?=[^\n]*[$`%])(?=[^\n]*" + WRITE_FLAG + ")",
         "message": f"no gh api write whose path or fields are built from variables (it may post a review): {REVIEW_ONLY}"},
        {"id": "job-no-user-token-request", "tools": ["shell"],
         "match": r"(?is)(?=.*\bgh(?:\.exe)?\s+auth\s+token\b)(?=.*(?:\bcurl\b|\bwget\b|Invoke-(?:WebRequest|RestMethod)|\birm\b|\biwr\b|authorization))",
         "message": f"no web request carrying the token gh auth token prints: {REVIEW_ONLY}"},
        {"id": "job-no-registry-read", "tools": ["shell"],
         "match": r"(?i)\b(?:HKCU|HKEY_CURRENT_USER|HKEY_USERS|HKU)\b|\bwinreg\b|Microsoft\.Win32|\bRegistry\]?::"
                  r"|\bOpenSubKey\b|GetEnvironmentVariables?\b[^\n]*?[(,]\s*['\"]?(?:1|User)['\"]?\s*\)",
         "message": f"no read of the user registry (reg, Get-ItemProperty, winreg, GetEnvironmentVariables(1)): {REVIEW_ONLY}"},
        {"id": "job-no-cleared-environment", "tools": ["shell"],
         "match": r"(?i)\benv(?:\.exe)?\s+(?:-[^\s;&|]*\s+)*?(?:-i\b|--ignore-environment\b|-(?=\s))",
         "message": f"no env -i: a cleared environment drops the job marker: {REVIEW_ONLY}"},
    ]


ACTS_NAME = r"(?i)own-actions\.(?:jsonl|lock)\b"


def record_rules() -> List[dict]:
    """The rules that keep a job off the dispatcher's action record (dispatch_acts): a line written there would read an arm
    of the dispatcher's as a person's."""
    message = "never touch the dispatcher's action record own-actions.jsonl: only the dispatcher writes it"
    return [{"id": "job-no-action-record-shell", "tools": ["shell"], "match": ACTS_NAME, "message": message},
            {"id": "job-no-action-record-edit", "tools": ["edit"], "match": ACTS_NAME, "message": message}]


CONFIG_READ = r"(?:--get(?:-all|-regexp|-urlmatch|-color|-colorbool)?|--list|-l|get|list)(?![\w-])"
CONFIG_KEY = r"""(?:\s-c\s*|--config-env[=\s]\s*|\bconfig\b(?:\s+(?!""" + CONFIG_READ + r""")[^\s;&|]+)*?\s+)["']?"""
GIT_VALUE = r"""(?:"[^"\n]*"|'[^'\n]*'|\$\((?:[^()\n]|\([^()\n]*\))*\)|`[^`\n]*`|[^\s;&|()"'`])+"""
GIT_LONG = r"--(?:git-dir|work-tree|namespace|super-prefix|attr-source|config-env)"
GIT_HEAD = (r"""\bgit(?:\.exe)?["']?(?:\s+-[Cc]\s*""" + GIT_VALUE + r"|\s+" + GIT_LONG + r"(?:=|\s+)" + GIT_VALUE
            + r"|\s+-(?![Cc]|" + GIT_LONG + r"(?![\w-]))(?:" + GIT_VALUE + r")?)*")
CONFIG_VARS = r"\bGIT_CONFIG(?:_(?:GLOBAL|SYSTEM|COUNT|PARAMETERS|KEY_\w+|VALUE_\w+))?\b"
HOME_VARS = r"(?-i:HOME|USERPROFILE|XDG_CONFIG_HOME)"
CONFIG_INDIRECTION = (
    r"(?i)\bgit\b[^\n;&|]*" + CONFIG_KEY + r"(?:alias\.|include\.path\b|includeif\.|remote\.[^\s=]*\.(?:push|mirror)\b|push\.default\b)"
    + "|" + GIT_HEAD + r"""\s+(?-i:-c)\s*["']?[\w.-]*[$`]"""
    + r"""|\bgit\b[^\n;&|]*(?:--config-env[=\s]\s*["']?|\bconfig\b(?:\s+(?!""" + CONFIG_READ + r""")-[-\w]+(?:=\S*)?)*\s+["']?)[\w.-]*[$`]"""
    + "|" + CONFIG_VARS + r"\s*="
    + r"|\b(?:export|set|setx|declare|typeset|readonly)\b[^\n;&|]*" + CONFIG_VARS
    + r"|\benv\b[^\n;&|]*(?<!-u\s)(?<!--unset[=\s])" + CONFIG_VARS
    + r"|\benv:[\\/]?GIT_CONFIG|SetEnvironmentVariable\b[^\n;&|]*GIT_CONFIG"
    + r"""|(?<![\w$"'-])""" + HOME_VARS + r"""\s*=|\b(?:export|env|declare|typeset|readonly|local)\b[^\n;&|]*["']""" + HOME_VARS
    + r"\s*=|\benv:(?:HOME|USERPROFILE|XDG_CONFIG_HOME)\s*=")
END = r"(?=[\s;&|)'\"]|$)"


def own_branch(branch: str) -> dict:
    """The rule that refuses a push naming a branch other than the job's own: a refspec's destination after the colon, a
    refs/heads/ name or a bare dispatch/ name. The runner looks for the pull request by the job's branch name only, so a
    push to any other name ends the job with no pull request found."""
    own = re.escape(branch)
    other = rf"(?!(?:refs/heads/)?{own}{END})[^\s;&|:)'\"]+"
    return {"id": "job-own-branch", "tools": ["shell"],
            "match": rf"\bgit\b[^\n;&|]*\bpush\b[^\n;&|]*?(?::(?!//){other}|(?<![\w/:-])(?=refs/heads/|dispatch/){other})",
            "message": f"push only this job's own branch {branch}: git push -u origin HEAD:refs/heads/{branch}; the runner "
                       "finds the pull request by that name alone"}


def merged(cfg: Config, safety: bool = False, report: bool = False, batch: bool = False, branch: str = "") -> dict:
    """The built-in rules (a safety job's and a batch job's add no pull request create: the runner opens it; a report job's
    add no push and no pull request create; a job with a branch adds a push to its branch only) plus the project's
    job-only deny file, whose ids may not repeat a built-in one."""
    rules = builtin(cfg.trunk)
    if branch and not report:
        rules.append(own_branch(branch))
    if safety or batch:
        rules.append({"id": "job-no-pr-create", "tools": ["shell"], "match": r"(?i)\bpr\s+create\b",
                      "message": f"a {'safety' if safety else 'batch'} job never opens its pull request: write the body to the body file and stop; the runner opens the draft"})
    if report:
        rules += [{"id": "job-report-no-push", "tools": ["shell"], "match": r"(?i)\bgit\b[^\n;&|]*\bpush\b",
                   "message": "a report job pushes nothing: put the report in the final message"},
                  {"id": "job-report-no-pr-create", "tools": ["shell"], "match": r"(?i)\bpr\s+create\b",
                   "message": "a report job opens no pull request: put the report in the final message"}]
    where = getattr(cfg, "projects_file", None)
    named = profile_pin.live_deny_name(where, cfg.project, "dispatch") if where else None
    taken = {r["id"] for r in rules}
    for path in dict.fromkeys(p for p in (cfg.deny_file, named) if p):
        for rule in _project_rules(path, taken):
            if rule not in rules:
                rules.append(_unique(rule, {r.get("id") for r in rules}))
    return {"rules": rules}


def _unique(rule: dict, ids: set) -> dict:
    """The rule, under an id no rule before it has: a second version of one id is `<id>-pinned`, a third `<id>-pinned-2`."""
    name = rule.get("id")
    if name not in ids:
        return rule
    n, new = 1, f"{name}-pinned"
    while new in ids:
        n += 1
        new = f"{name}-pinned-{n}"
    return {**rule, "id": new}


class NewerFormat(ValueError):
    """A job deny file that is JSON but whose shape this code rejects, as a newer format may be."""


def _project_rules(path: Path, taken: set) -> List[dict]:
    """The project's job rules from path: in a runtime snapshot that holds a copy of it, the live file's and the copy's,
    and the copy's alone, with a line on stderr, when the live one is JSON of a newer format; a live one missing,
    unreadable or not JSON raises, as outside a snapshot (tasks/profile_pin.py)."""
    live, *pinned = profile_pin.deny_versions(path)
    if not pinned:
        return _file_rules(live, taken)
    try:
        kept = _file_rules(pinned[0], taken)
    except ValueError:
        return _file_rules(live, taken)
    try:
        return _file_rules(live, taken) + kept
    except NewerFormat as exc:
        print(f"deny: the live job deny file {live} is of a format this code does not read ({exc}), so its snapshot copy's "
              "rules apply", file=sys.stderr)
        return kept


def _file_rules(path: Path, taken: set) -> List[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read the job deny file {path}: {exc}; fix the JSON") from None
    extra = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(extra, list) or not all(isinstance(r, dict) for r in extra):
        raise NewerFormat(f"{path} takes {{\"rules\": [...]}}; fix it")
    clash = next((r.get("id") for r in extra if r.get("id") in taken), None)
    if clash:
        raise NewerFormat(f"{path}: the id {clash!r} is a built-in job rule; rename it")
    return extra


def write(cfg: Config, path: Path, safety: bool = False, report: bool = False, batch: bool = False, branch: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(merged(cfg, safety, report, batch, branch), indent=1), encoding="utf-8")
    return path
