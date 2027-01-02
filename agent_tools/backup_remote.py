"""Pairs a project with a backup git host: a mirroring bare repository there, a backup remote and two push URLs here."""

import json
import os
import re
import shlex
import subprocess
import sys
from typing import Callable, List, NamedTuple, Optional

from agent_tools import VERSION, review
from tasks import github_host, stop_writes

SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15")
TIMEOUT_S = 120
HOST = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._@-]*")
PATH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*)*")
REMOTE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
RESERVED = ("origin", "github")
MIRROR_KEY = "precheck.mirror"
FETCH_KEY = "remote.github.fetch"
FETCH = ("+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*")
SETTINGS = (("remote.github.tagOpt", "--no-tags"), ("core.logAllRefUpdates", "always"),
            ("gc.reflogExpire", "never"), ("gc.reflogExpireUnreachable", "never"))
SSH_FAILED = 255


class BackupError(Exception):
    """A step that cannot run or did not hold; the message names the fix."""


class Result(NamedTuple):
    rc: int
    out: str
    err: str


Runner = Callable[[List[str], Optional[str]], Result]


class Step(NamedTuple):
    label: str
    done: Callable[[], bool]
    apply: Callable[[], None]


def run_process(argv: List[str], stdin: Optional[str] = None) -> Result:
    try:
        done = subprocess.run(argv, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BackupError(f"{argv[0]} could not run: {exc}") from None
    return Result(done.returncode, done.stdout or "", done.stderr or "")


def short_name(host: str) -> str:
    """The host's first name label, or backup when that is no usable remote name (an address, origin)."""
    label = host.rsplit("@", 1)[-1].split(".")[0]
    return label if REMOTE_NAME.fullmatch(label) and label not in RESERVED else "backup"


def cron_line(path: str) -> str:
    name = path.rsplit("/", 1)[-1].removesuffix(".git")
    folder = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
    return (f"* * * * * cd $HOME/{path} && flock -n /tmp/{name}-mirror.lock timeout 300 git fetch -q github "
            f">> $HOME/{folder}{name}-mirror.log 2>&1")


class Pairing:
    def __init__(self, root: str, github_url: str, host: str, path: str, remote: str, runner: Runner,
                 mirror_hook: bool = False):
        self.root, self.github_url, self.host, self.path, self.remote = root, github_url, host, path, remote
        self.mirror_hook = mirror_hook
        self.runner = runner
        self.backup_url = f"{host}:{path}"
        self.cron = cron_line(path)
        self._origin: Optional[str] = None

    def ssh(self, command: str, stdin: Optional[str] = None) -> Result:
        got = self.runner([*SSH, self.host, command], stdin)
        if got.rc == SSH_FAILED:
            raise BackupError(f"ssh to {self.host} failed: {got.err.strip()[:200] or 'no answer'}")
        return got

    def git(self, *args: str) -> Result:
        return self.runner(["git", "-C", self.root, *args], None)

    def host_git(self, *args: str) -> Result:
        return self.ssh(f'git -C "$HOME"/{self.path} ' + " ".join(shlex.quote(a) for a in args))

    def host_values(self, key: str) -> List[str]:
        return self.host_git("config", "--get-all", key).out.splitlines()

    def host_set(self, key: str, *values: str) -> None:
        self.host_git("config", "--unset-all", key)
        for value in values:
            got = self.host_git("config", "--add", key, value)
            if got.rc != 0:
                raise BackupError(f"git config {key} on {self.host} failed: {got.err.strip()[:200]}")

    def repo_exists(self) -> bool:
        return self.host_git("rev-parse", "--is-bare-repository").out.strip() == "true"

    def make_repo(self) -> None:
        got = self.ssh(f'git init --bare -q "$HOME"/{self.path}')
        if got.rc != 0:
            raise BackupError(f"git init --bare on {self.host} failed: {got.err.strip()[:200]}")

    def crontab(self) -> List[str]:
        got = self.ssh("crontab -l")
        if got.rc != 0 and "no crontab" not in got.err.lower():
            raise BackupError(f"crontab -l on {self.host} failed: {got.err.strip()[:200] or got.rc}")
        return [x.strip() for x in got.out.splitlines()] if got.rc == 0 else []

    def install_cron(self) -> None:
        text = "\n".join([x for x in self.crontab() if x] + [self.cron]) + "\n"
        got = self.ssh("crontab -", text)
        if got.rc != 0:
            raise BackupError(f"crontab - on {self.host} failed: {got.err.strip()[:200]}")

    def has_cron(self) -> bool:
        return self.cron in self.crontab()

    def backup_remote_set(self) -> bool:
        got = self.git("remote", "get-url", self.remote)
        if got.rc != 0:
            return False
        if got.out.strip() != self.backup_url:
            raise BackupError(f"remote {self.remote} is {got.out.strip()}, not {self.backup_url}: "
                              "pass --remote-name or fix that remote")
        return True

    def add_backup_remote(self) -> None:
        self.check(self.git("remote", "add", self.remote, self.backup_url), f"git remote add {self.remote}")

    def origin_url(self) -> str:
        if self._origin is None:
            got = self.git("remote", "get-url", "origin")
            if got.rc != 0 or not got.out.strip():
                raise BackupError("the clone has no origin remote: add it, or pass the right project")
            self._origin = got.out.strip()
        return self._origin

    def has_pushurl(self, url: str) -> bool:
        return url in self.git("config", "--get-all", "remote.origin.pushurl").out.splitlines()

    def add_pushurl(self, url: str) -> None:
        self.check(self.git("config", "--add", "remote.origin.pushurl", url), "git config remote.origin.pushurl")

    @staticmethod
    def check(got: Result, what: str) -> None:
        if got.rc != 0:
            raise BackupError(f"{what} failed: {got.err.strip()[:200] or got.rc}")

    def steps(self) -> List[Step]:
        out = [Step(f"host: bare repository ~/{self.path}", self.repo_exists, self.make_repo),
               Step(f"host: remote.github.url {self.github_url}",
                    lambda: self.host_values("remote.github.url") == [self.github_url],
                    lambda: self.host_set("remote.github.url", self.github_url)),
               Step(f"host: {FETCH_KEY} heads and tags", lambda: self.host_values(FETCH_KEY) == list(FETCH),
                    lambda: self.host_set(FETCH_KEY, *FETCH))]
        for key, value in SETTINGS:
            out.append(Step(f"host: {key} {value}", lambda k=key, v=value: self.host_values(k) == [v],
                            lambda k=key, v=value: self.host_set(k, v)))
        out.append(Step("host: crontab line, checked with crontab -l", self.has_cron, self.install_cron))
        out.append(Step(f"local: remote {self.remote} {self.backup_url}", self.backup_remote_set,
                        self.add_backup_remote))
        if self.mirror_hook:
            return out + self.mirror_steps()
        for label, url in (("GitHub", self.origin_url), ("backup", lambda: self.backup_url)):
            out.append(Step(f"local: origin pushurl ({label})", lambda u=url: self.has_pushurl(u()),
                            lambda u=url: self.add_pushurl(u())))
        return out

    def mirror_steps(self) -> List[Step]:
        """The pre-push hook sends each push to the backup remote after GitHub took it: no backup push URL, and
        precheck.mirror names the remote."""
        return [Step("local: origin has no backup pushurl", lambda: not self.has_pushurl(self.backup_url),
                     lambda: self.check(self.git("config", "--fixed-value", "--unset-all", "remote.origin.pushurl",
                                                 self.backup_url), "git config --unset-all remote.origin.pushurl")),
                Step(f"local: precheck.mirror {self.remote}",
                     lambda: self.git("config", "--get", MIRROR_KEY).out.strip() == self.remote,
                     lambda: self.check(self.git("config", MIRROR_KEY, self.remote), f"git config {MIRROR_KEY}"))]


def execute(pairing: Pairing, apply: bool) -> List[dict]:
    """Each step's state: done (already held), todo (a dry run), applied. Stops at the first error."""
    rows = []
    for step in pairing.steps():
        try:
            state = "done" if step.done() else "todo"
            if state == "todo" and apply:
                step.apply()
                if not step.done():
                    raise BackupError("the check still fails after the step ran")
                state = "applied"
        except BackupError as exc:
            rows.append({"step": step.label, "state": "error", "error": str(exc)})
            break
        rows.append({"step": step.label, "state": state})
    return rows


def validate(args) -> None:
    if not HOST.fullmatch(args.host):
        raise BackupError(f"--host {args.host!r} is not a user@host name ssh can take")
    if not PATH.fullmatch(args.path) or ".." in args.path.split("/"):
        raise BackupError(f"--path {args.path!r} must be a relative path of plain names under the host's home")
    if not REMOTE_NAME.fullmatch(args.remote_name) or args.remote_name in RESERVED:
        raise BackupError(f"--remote-name {args.remote_name!r} must be a plain name other than origin and github")


def mirror_host(proj, environ: dict) -> tuple:
    """(user@host, the remote's default name, the `host:` line) of the first hosts.json host lanes.json's
    hosts.steps.mirror takes (ADR-0242 step 5); BackupError naming both fixes when none does."""
    from agent_tools import host_place
    lanes = proj.profile / "lanes.json" if getattr(proj, "profile", None) is not None else None
    notes: List[str] = []
    got = host_place.reach("mirror", lanes if lanes is not None and lanes.is_file() else None, environ, notes.append)
    if got is None or got.host is None:
        passed = "; ".join(notes + list(got.tried if got is not None else ()))
        raise BackupError("no backup host: pass --host user@backup-host, or name the mirror step in lanes.json's "
                          "hosts.steps and give a hosts.json host the mirror role" + (f" ({passed})" if passed else ""))
    return got.address, short_name(got.host.name), notes + [got.line("mirror", "")]


def main(args, runner: Runner = run_process, environ: Optional[dict] = None) -> int:
    placed: List[str] = []
    try:
        proj = review.project(args.project)
        args.path = args.path or f"git/{proj.name}.git"
        if not args.host:
            args.host, name, placed = mirror_host(proj, os.environ if environ is None else environ)
            args.remote_name = args.remote_name or name
        args.remote_name = args.remote_name or short_name(args.host)
        validate(args)
        if not (proj.root / ".git").exists():
            raise BackupError(f"{proj.root} is no git clone: fix the project's root in projects.json")
        if args.apply:
            stop_writes.check("backup-remote", proj.name)
    except (BackupError, review.ReviewError, stop_writes.WritesStopped) as exc:
        print(f"cannot pair the backup: {exc}", file=sys.stderr)
        return 2
    pairing = Pairing(str(proj.root), github_host.clone_url(proj.github, proj.github_host), args.host, args.path,
                      args.remote_name, runner, bool(getattr(args, "mirror_hook", False)))
    rows = execute(pairing, args.apply)
    failed = any(r["state"] == "error" for r in rows)
    if getattr(args, "json", False):
        print(json.dumps({"version": VERSION, "project": proj.name, "apply": args.apply, "steps": rows}, indent=1))
    else:
        mode = "applying" if args.apply else "dry run (pass --apply to change anything)"
        print(f"backup-remote {proj.name} -> {args.host}:{args.path}: {mode}")
        for line in placed:
            print(f"  {line}")
        for row in rows:
            print(f"  {row['state']:<8} {row['step']}" + (f": {row['error']}" if "error" in row else ""))
    return 1 if failed else 0
