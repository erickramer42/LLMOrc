"""The deny rules every dispatcher job runs under: no merge, no ready move, no push to the trunk or a tag, no way past the push guard, merged with the project's job rules."""

import json
import re
from pathlib import Path
from typing import List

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
        *guard_rules(),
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


NO_VERIFY = (r"""(?i)\bgit\b[^\n;&|]*--no-v(?:e(?:r(?:i(?:fy?)?)?)?)?(?![\w-])"""
             r"""|\bgit(?:\s+-[Cc]\s+\S+|\s+-\S+)*\s+commit\b[^\n;&|]*\s-(?-i:[abd-lno-sv-zABDEG-RT-Z]*n[a-zA-Z]*)(?![\w-])""")
HOOKS_PATH = (r"""(?i)\bgit\b[^\n;&|]*(?:\s-c\s*|--config-env[=\s]\s*|\bconfig\b[^\n;&|]*\s)["']?core\.hookspath\b"""
              r"""|\bGIT_CONFIG_(?:KEY_\d+|PARAMETERS)\b[^\n;&|]*\bcore\.hookspath\b"""
              r"""|\bgit\b[^\n;&|]*\s-c\s*(["'])\s+\1""")
RAW_PUSH = r"(?i)\b(?:send-pack|http-push|receive-pack|remote-(?:https?|ftps?|curl|ext|fd))\b"
CONFIG_ENV = r"(?i)\bGIT_CONFIG_(?:COUNT|PARAMETERS|KEY_\w*|VALUE_\w*)\b"
JOB_FILES = r"(?i)\bjob-files\b|\bpush-guard\b"
REF_PATHS = r"(?:git/(?:refs|tags)\b|/releases\b|/merges\b|/merge-upstream\b|/rename\b)"
GUARD = "the push guard hook refuses any pushed ref but the job's own branch, so nothing may skip or move it"


def guard_rules() -> List[dict]:
    """The rules that keep a job's git under its push guard (tasks/dispatch_push_guard.py) and its gh off ref writes: no
    hook skip, no hooks path, no push that runs no hook, no touch of the job's guard folder or of the variables that name
    it, no gh api write on refs, tags, releases or merges, and no gh release or repo write."""
    return [
        {"id": "job-no-no-verify", "tools": ["shell"], "match": NO_VERIFY,
         "message": f"never --no-verify, any abbreviation of it, or git commit -n: fix what the hook refused ({GUARD})"},
        {"id": "job-no-hookspath", "tools": ["shell"], "match": HOOKS_PATH,
         "message": "never point git at another hooks directory (git -c core.hooksPath, git config core.hooksPath, "
                    "GIT_CONFIG_KEY_n, or a quoted git -c value with a space, whose key cannot be read): fix what the "
                    f"hook refused ({GUARD})"},
        {"id": "job-no-raw-push", "tools": ["shell"], "match": RAW_PUSH,
         "message": f"no git send-pack, http-push, receive-pack or remote helper call: each pushes with no hook; push "
                    f"with git push ({GUARD})"},
        {"id": "job-no-git-config-env", "tools": ["shell"], "match": CONFIG_ENV, "unless": GREP_ONLY,
         "message": f"no command naming GIT_CONFIG_COUNT, GIT_CONFIG_KEY_n, GIT_CONFIG_VALUE_n or GIT_CONFIG_PARAMETERS "
                    f"but one grep inside the worktree: they set the job's hooks path ({GUARD})"},
        {"id": "job-no-job-files-shell", "tools": ["shell"], "match": JOB_FILES,
         "message": f"never touch the job's own files outside the worktree (job-files, push-guard): {GUARD}"},
        {"id": "job-no-job-files-edit", "tools": ["edit"], "match": JOB_FILES,
         "message": f"never edit the job's own files outside the worktree (job-files, push-guard): {GUARD}"},
        {"id": "job-no-api-ref-write", "tools": ["shell"],
         "match": r"(?is)\bgh(?:\.exe)?\b[^\n]*\bapi\b(?=[^\n]*" + REF_PATHS + ")(?=[^\n]*" + WRITE_FLAG + ")",
         "message": "no gh api write on refs, tags, releases, merges or a branch rename (a read with no -X, -f, -F or "
                    "--input passes): push only your dispatch branch with git push"},
        {"id": "job-no-release-write", "tools": ["shell"],
         "match": r"(?i)\bgh(?:\.exe)?\b[^\n;&|]*\brelease" + REPO_FLAG + r"\s+(?!(?:list|ls|view|download)\b)[\w-]",
         "message": "no gh release but list, view or download: a job never makes, moves or deletes a release or its tag"},
        {"id": "job-no-repo-write", "tools": ["shell"],
         "match": r"(?i)\bgh(?:\.exe)?\b[^\n;&|]*\brepo" + REPO_FLAG + r"\s+(?:sync|rename|delete|edit|archive)\b",
         "message": "no gh repo sync, rename, delete, edit or archive: a job changes only its own branch, by git push"},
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
    if cfg.deny_file:
        try:
            extra = json.loads(cfg.deny_file.read_text(encoding="utf-8")).get("rules")
        except (OSError, ValueError, AttributeError) as exc:
            raise ValueError(f"cannot read the job deny file {cfg.deny_file}: {exc}; fix the JSON") from None
        if not isinstance(extra, list) or not all(isinstance(r, dict) for r in extra):
            raise ValueError(f"{cfg.deny_file} takes {{\"rules\": [...]}}; fix it")
        taken = {r["id"] for r in rules}
        clash = next((r.get("id") for r in extra if r.get("id") in taken), None)
        if clash:
            raise ValueError(f"{cfg.deny_file}: the id {clash!r} is a built-in job rule; rename it")
        rules += extra
    return {"rules": rules}


def write(cfg: Config, path: Path, safety: bool = False, report: bool = False, batch: bool = False, branch: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(merged(cfg, safety, report, batch, branch), indent=1), encoding="utf-8")
    return path
