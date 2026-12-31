"""A release's facts from the project's release config, its roadmap and GitHub, read through gh GET-only (ADR-0057)."""

import fnmatch
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import followups
from tasks import github_host
from tasks.projects import profile_dir

VERSION_RE = re.compile(r"\d+\.\d+\.\d+")
MAX_LIST = 100
REQUIRED = ("trunk", "roadmap", "section", "open_item", "before_tag", "ci_workflow",
            "release_workflow", "release_branch", "rc_tag", "tag", "version_file",
            "version_pattern", "fragments", "apk", "commands")
COMMANDS = ("prepare", "fold", "counts", "verify", "phone_install", "device_check")
READ_PAIRS = {("pr", "list"), ("pr", "view"), ("run", "list")}
WRITE_FLAGS = ("-f", "-F", "--field", "--raw-field", "--input")


class ReleaseError(Exception):
    """The config, the roadmap, gh or the state could not answer."""


class WriteRefused(ReleaseError):
    """A command that writes was reached; this slice only reads."""


def is_read(argv: list[str]) -> bool:
    """Whether a gh command line only reads: gh api -X GET with no fields,
    gh pr list, gh pr view or gh run list."""
    if argv[:1] != ["gh"]:
        return False
    rest = argv[1:]
    if rest[:1] == ["api"]:
        return rest[1:3] == ["-X", "GET"] and not any(
            a in WRITE_FLAGS or a.startswith(("--field=", "--raw-field=", "--input="))
            for a in rest)
    return tuple(rest[:2]) in READ_PAIRS


def _expand(text: str) -> str:
    return os.path.expandvars(text)


def config_path(project: str, given: str | None = None) -> Path:
    return Path(given) if given else profile_dir(project) / "release.json"


def load_config(project: str, given: str | None = None) -> dict:
    """The project's release config; refuses one missing a key or whose phone
    install may uninstall."""
    path = config_path(project, given)
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"no release config for {project}: {exc}") from None
    if isinstance(cfg, dict):
        cfg[followups.PROJECT_KEY] = project
    missing = [k for k in REQUIRED if k not in cfg] + [
        f"commands.{k}" for k in COMMANDS if k not in cfg.get("commands", {})]
    if missing:
        raise ReleaseError(f"{path.name} lacks {', '.join(missing)}")
    if "--uninstall" in cfg["commands"]["phone_install"]:
        raise ReleaseError(f"{path.name}: the phone install never uninstalls (drop --uninstall)")
    if not isinstance(cfg["commands"]["device_check"], list):
        raise ReleaseError(f"{path.name}: commands.device_check is an argument list")
    return cfg


def roadmap_text(cfg: dict) -> str:
    path = followups.roadmap_path(cfg)
    if "$" in path:
        raise ReleaseError(f"the roadmap path {cfg['roadmap']} names an unset variable")
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ReleaseError(f"cannot read the roadmap: {exc}") from None


@dataclass
class Section:
    version: str
    heading: str
    items: list[str]


def sections(text: str, cfg: dict) -> list[Section]:
    """Each release section in the roadmap's order with its open items: the
    lines from its heading to the next heading of its level or above that
    match open_item."""
    head = re.compile(cfg["section"])
    item = re.compile(cfg["open_item"])
    out, level = [], 0
    for line in text.splitlines():
        hashes = len(line) - len(line.lstrip("#"))
        found = head.match(line)
        if found:
            out.append(Section(found.group("version"), line.lstrip("# ").strip(), []))
            level = hashes
        elif out and hashes and line[hashes:hashes + 1] == " " and hashes <= level:
            level = 0
        elif out and level and item.match(line):
            out[-1].items.append(line)
    return out


def before_tag(text: str, cfg: dict) -> list[str]:
    pattern = re.compile(cfg["before_tag"], re.I)
    return [line for line in text.splitlines() if pattern.match(line)]


def fill(template: str, version: str, **extra) -> str:
    """A config template with {version}, {tag}, {tag_version} and the rest filled."""
    return template.format(version=version, **extra)


class Gh:
    """gh through argument lists, refusing any command is_read does not pass."""

    def __init__(self, repo: str, run=None, host: str = github_host.DEFAULT_HOST):
        self.repo, self._run, self.read_bytes, self.host = repo, run or subprocess.run, 0, host

    def call(self, args: list[str], missing_ok: bool = False) -> bytes | None:
        argv = ["gh", *args]
        if not is_read(argv):
            raise WriteRefused(f"release only reads: refused gh {' '.join(args[:3])}")
        try:
            out = self._run(argv, capture_output=True, check=False, **github_host.gh_kwargs(self.host))
        except OSError as exc:
            raise ReleaseError(f"gh could not run: {exc}") from None
        self.read_bytes += len(out.stdout or b"")
        if out.returncode != 0:
            detail = (out.stderr or b"").decode("utf-8", "replace").strip()
            if missing_ok and "404" in detail:
                return None
            raise ReleaseError(f"gh {' '.join(args[:3])} failed: {detail[:300] or out.returncode}")
        return out.stdout or b""

    def json(self, args: list[str], missing_ok: bool = False):
        out = self.call(args, missing_ok)
        return None if out is None else json.loads(out.decode("utf-8") or "null")

    def api(self, path: str, missing_ok: bool = False):
        return self.json(["api", "-X", "GET", path], missing_ok)

    def file(self, path: str, ref: str) -> str | None:
        out = self.call(["api", "-X", "GET", "-H", "Accept: application/vnd.github.raw+json",
                         f"repos/{self.repo}/contents/{path}?ref={ref}"], missing_ok=True)
        return None if out is None else out.decode("utf-8", "replace")

    def ref_sha(self, ref: str) -> str | None:
        """The commit a branch (heads/x) or tag (tags/x) names, or None."""
        rows = self.api(f"repos/{self.repo}/git/matching-refs/{ref}") or []
        exact = [r for r in rows if r.get("ref") == f"refs/{ref}"]
        if not exact:
            return None
        obj = exact[0]["object"]
        if obj.get("type") == "tag":
            obj = self.api(f"repos/{self.repo}/git/tags/{obj['sha']}")["object"]
        return obj["sha"]

    def pulls(self, state: str, base: str, head: str | None = None,
              search: str | None = None) -> list[dict]:
        args = ["pr", "list", "--repo", self.repo, "--state", state, "--base", base,
                "--limit", str(MAX_LIST), "--json",
                "number,headRefName,isDraft,state,mergeCommit,title"]
        args += ["--head", head] if head else []
        return self.json(args + (["--search", search] if search else [])) or []

    def pull_state(self, number: int) -> str:
        return self.json(["pr", "view", str(number), "--repo", self.repo, "--json",
                          "state"])["state"]

    def run_for(self, workflow: str, sha: str | None = None, branch: str | None = None):
        """The workflow's newest run on a commit's push, or on a tag or branch."""
        args = ["run", "list", "--repo", self.repo, "--workflow", workflow, "--limit", "20",
                "--json", "status,conclusion,databaseId,url,headBranch,headSha,event"]
        if sha:
            args += ["--event", "push", "--commit", sha]
        rows = self.json(args) or []
        rows = [r for r in rows if branch is None or r.get("headBranch") == branch]
        return rows[0] if rows else None

    def job_passed(self, run_id: int, job: str) -> bool:
        jobs = self.api(f"repos/{self.repo}/actions/runs/{run_id}/jobs?per_page={MAX_LIST}")
        return any(j.get("name") == job and j.get("conclusion") == "success"
                   for j in (jobs or {}).get("jobs", []))

    def branches(self) -> list[str]:
        rows = self.api(f"repos/{self.repo}/branches?per_page={MAX_LIST}") or []
        return [r["name"] for r in rows]

    def file_count(self, folder: str, ref: str, pattern: str = "*.txt") -> int:
        rows = self.api(f"repos/{self.repo}/contents/{folder}?ref={ref}", missing_ok=True) or []
        return sum(fnmatch.fnmatch(r.get("name", ""), pattern) for r in rows)


def devices(argv: list[str], run=None) -> int | None:
    """How many devices the configured check lists as ready, None when it
    cannot run; the one local command the plan runs."""
    argv = [_expand(a) for a in argv]
    try:
        out = (run or subprocess.run)(argv, capture_output=True, check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    text = (out.stdout or b"").decode("utf-8", "replace")
    return sum(line.rstrip().endswith("\tdevice") for line in text.splitlines())


@dataclass
class Facts:
    """What the roadmap, GitHub and the device check say about one release."""
    project: str
    repo: str
    version: str
    heading: str
    items: list[str]
    before_tag: list[str]
    open_pulls: list[int]
    drafts: list[int]
    trunk_head: str | None
    trunk_ci: dict | None
    current_version: str | None
    fragments: int
    release_pr: dict | None
    release_ci: dict | None
    rc_sha: str | None
    tag_sha: str | None
    rc_run: dict | None
    tag_run: dict | None
    device_count: int | None
    stale_branches: list[str] = field(default_factory=list)
    closed_parked: list[int] = field(default_factory=list)


def pick_section(gh: Gh, cfg: dict, found: list[Section], version: str | None) -> Section:
    """The named version's section, else the first whose final tag is not on GitHub."""
    if version:
        if not VERSION_RE.fullmatch(version):
            raise ReleaseError(f"{version} is not X.Y.Z")
        named = [s for s in found if s.version == version]
        if not named:
            raise ReleaseError(f"the roadmap has no section for {version}")
        return named[0]
    for sec in found:
        if gh.ref_sha("tags/" + fill(cfg["tag"], sec.version)) is None:
            return sec
    raise ReleaseError("every release section in the roadmap is tagged")


def ci_answer(gh: Gh, cfg: dict, sha: str | None) -> dict | None:
    run = gh.run_for(cfg["ci_workflow"], sha=sha) if sha else None
    if not run:
        return None
    answer = {"status": run.get("status"), "conclusion": run.get("conclusion"),
              "url": run.get("url"), "sha": sha}
    if cfg.get("tested_job") and answer["conclusion"] == "success":
        answer["tested"] = gh.job_passed(run["databaseId"], cfg["tested_job"])
    return answer


def _release_pr(gh: Gh, cfg: dict, version: str) -> dict | None:
    """The newest pull request from the release branch, else the newest whose
    title is release_title's exactly."""
    rows = gh.pulls("all", cfg["trunk"], fill(cfg["release_branch"], version))
    if not rows and cfg.get("release_title"):
        title = fill(cfg["release_title"], version)
        rows = [r for r in gh.pulls("all", cfg["trunk"], search=f'"{title}" in:title')
                if r.get("title") == title]
    if not rows:
        return None
    row = sorted(rows, key=lambda r: r["number"])[-1]
    merge = (row.get("mergeCommit") or {}).get("oid")
    return {"number": row["number"], "state": row["state"], "merge_sha": merge}


def _stale_branches(gh: Gh, cfg: dict) -> list[str]:
    merged = {r["headRefName"] for r in gh.pulls("merged", cfg["trunk"])}
    keep = set(cfg.get("keep_branches", [])) | {cfg["trunk"]}
    return sorted(b for b in gh.branches() if b in merged and b not in keep)


def gather(gh: Gh, cfg: dict, project: str, version: str | None, parked,
           device_run=None) -> Facts:
    """Every fact the trigger and the steps read; parked(version) gives the
    drafts the release's state recorded."""
    text = roadmap_text(cfg)
    sec = pick_section(gh, cfg, sections(text, cfg), version)
    v, trunk = sec.version, cfg["trunk"]
    branch = fill(cfg["release_branch"], v)
    rows = gh.pulls("open", trunk)
    head = gh.ref_sha("heads/" + trunk)
    pr = _release_pr(gh, cfg, v)
    rc, tag = fill(cfg["rc_tag"], v), fill(cfg["tag"], v)
    current = None
    if head:
        found = re.search(cfg["version_pattern"], gh.file(cfg["version_file"], head) or "")
        current = found.group(1) if found else None
    open_now = {r["number"] for r in rows}
    return Facts(
        project=project, repo=gh.repo, version=v, heading=sec.heading, items=sec.items,
        before_tag=before_tag(text, cfg),
        open_pulls=sorted(r["number"] for r in rows
                          if not r.get("isDraft") and r["headRefName"] != branch),
        drafts=sorted(r["number"] for r in rows if r.get("isDraft")),
        trunk_head=head, trunk_ci=ci_answer(gh, cfg, head), current_version=current,
        fragments=gh.file_count(cfg["fragments"], head) if head else 0,
        release_pr=pr,
        release_ci=ci_answer(gh, cfg, pr["merge_sha"]) if pr and pr["merge_sha"] else None,
        rc_sha=gh.ref_sha("tags/" + rc), tag_sha=gh.ref_sha("tags/" + tag),
        rc_run=gh.run_for(cfg["release_workflow"], branch=rc),
        tag_run=gh.run_for(cfg["release_workflow"], branch=tag),
        device_count=devices(cfg["commands"]["device_check"], device_run),
        stale_branches=_stale_branches(gh, cfg),
        closed_parked=sorted(n for n in parked(v) if n not in open_now
                             and gh.pull_state(n) == "CLOSED"))
