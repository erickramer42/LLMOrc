"""`dispatch.run_in`: a job's client in a container or a dedicated distro under WSL, on a clone, with only its credentials (ADR-0184)."""

import os
import re
import shutil
import subprocess
from pathlib import Path, PureWindowsPath
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from tasks.dispatch_unpushed import BODY_FILE

MODES = ("docker", "distro")
WSL: Tuple[str, ...] = ("wsl.exe",)
ENTRY = "llmorc-job"
WORK = "/work"
CLONES = "/srv/llmorc/clones"
PREPARE_S = 900
STOP_S = 60
SECRET = re.compile(r"[A-Z_][A-Z0-9_]*\Z")
DISTRO = re.compile(r"[\w.-]+\Z")
USER = re.compile(r"[a-z_][a-z0-9_-]*\Z")
KEEP_ENV = ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "HOME", "LANG", "DOCKER_HOST")
KEYS = {"docker": {"wsl", "image", "secrets", "root", "uid"}, "distro": {"wsl", "user", "secrets", "root"}}
PROBLEM = ('dispatch.run_in takes {"docker": {"wsl": <distro> (left out off Windows), "image": <tag>, "secrets": {"GH_TOKEN": <file>, ...}, '
           '"root": <clone folder> (optional), "uid": <user id, not 0> (optional)}} or {"distro": {"wsl": <distro>, "user": <non-root '
           'user>, "secrets": {...}, "root": <clone folder> (optional)}}: each secret an absolute file the runner reads, GH_TOKEN the '
           "job's write-role token (ADR-0182)")


class IsoError(RuntimeError):
    """The isolated job could not start; the message says why."""


class RunIn(NamedTuple):
    mode: str
    wsl: Optional[str]
    secrets: Tuple[Tuple[str, str], ...]
    root: str
    image: Optional[str] = None
    user: Optional[str] = None
    uid: int = 1000


class Job(NamedTuple):
    argv: List[str]
    env: Dict[str, str]
    clone: str
    name: str


def _secrets(value) -> Tuple[Tuple[str, str], ...]:
    if not (isinstance(value, dict) and "GH_TOKEN" in value):
        raise ValueError(PROBLEM)
    for name, path in value.items():
        if not (SECRET.match(name) and isinstance(path, str) and (Path(path).is_absolute() or PureWindowsPath(path).is_absolute())):
            raise ValueError(PROBLEM)
    return tuple(sorted(value.items()))


def parse(value) -> Optional[RunIn]:
    """The block checked; None when absent. A ValueError names the shape."""
    if value is None:
        return None
    if not (isinstance(value, dict) and len(value) == 1 and next(iter(value)) in MODES):
        raise ValueError(PROBLEM)
    mode, inner = next(iter(value.items()))
    if not isinstance(inner, dict) or set(inner) - KEYS[mode]:
        raise ValueError(PROBLEM)
    wsl, root = inner.get("wsl"), inner.get("root")
    if (wsl is not None or mode == "distro") and not (isinstance(wsl, str) and DISTRO.match(wsl)):
        raise ValueError(PROBLEM)
    if root is not None and not (isinstance(root, str) and root.startswith("/") and ".." not in root.split("/")):
        raise ValueError(PROBLEM)
    secrets = _secrets(inner.get("secrets"))
    if mode == "distro":
        user = inner.get("user")
        if not (isinstance(user, str) and USER.match(user) and user != "root"):
            raise ValueError(PROBLEM)
        return RunIn(mode, wsl, secrets, root or CLONES, user=user)
    image, uid = inner.get("image"), inner.get("uid", 1000)
    if not (isinstance(image, str) and image.strip() and not re.search(r"\s", image)):
        raise ValueError(PROBLEM)
    if isinstance(uid, bool) or not isinstance(uid, int) or uid < 1:
        raise ValueError(PROBLEM)
    return RunIn(mode, wsl, secrets, root or CLONES, image=image, uid=uid)


def clone_dir(run_in: RunIn, tree: Path) -> str:
    """The job's clone inside the distro or container host: the host tree's name under the root, so a pool slot
    `<lane>-pool.<n>` is the clone of the same name and keeps its build folders between jobs (ADR-0172)."""
    return f"{run_in.root.rstrip('/')}/{tree.name}"


def container(project: str, rec: dict) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "-", f"llmorc-{project}-{rec['item']}-{rec['round']}")


def _host(run_in: RunIn) -> List[str]:
    """The prefix that runs a command in the distro (as the job user in the fallback), or none for Docker off Windows."""
    if not run_in.wsl:
        return []
    return [*WSL, "-d", run_in.wsl, *(["-u", run_in.user] if run_in.mode == "distro" else []), "--cd", "/", "--exec"]


def _docker(run_in: RunIn, clone: str, name: str, interactive: bool) -> List[str]:
    """`docker run` as the image's non-root user with no capabilities, no Docker socket and no host folder but the clone;
    each secret passed by name, its value taken from the environment, never the command line."""
    out = ["docker", "run", "--rm", "--name", name, "--user", f"{run_in.uid}:{run_in.uid}", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges", "--mount", f"type=bind,src={clone},dst={WORK}", "--workdir", WORK]
    for secret, _ in run_in.secrets:
        out += ["-e", secret]
    return out + (["-i"] if interactive else []) + [run_in.image]


def entry(run_in: RunIn, clone: str, name: str, step: str, *args: str, interactive: bool = False) -> List[str]:
    """One step of the job-side script (prepare, run, push, stop) on the clone, in the container or the distro."""
    if run_in.mode == "docker":
        return [*_host(run_in), *_docker(run_in, clone, name, interactive), ENTRY, step, WORK, *args]
    return [*_host(run_in), ENTRY, step, clone, *args]


def read_secrets(run_in: RunIn) -> Dict[str, str]:
    out = {}
    for secret, path in run_in.secrets:
        try:
            text = Path(path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise IsoError(f"run_in: the {secret} file {path} cannot be read: {exc}") from exc
        if not text:
            raise IsoError(f"run_in: the {secret} file {path} is empty")
        out[secret] = text
    return out


def environ(run_in: RunIn, values: Dict[str, str], base: Optional[dict] = None) -> Dict[str, str]:
    """The environment of the wsl or docker process: what the program itself needs to start, the secrets, and under WSL a
    WSLENV naming the secrets alone, so nothing else of the runner's environment (the owner's own tokens) crosses."""
    base = os.environ if base is None else base
    out = {k: v for k, v in base.items() if k.upper() in KEEP_ENV}
    out.update(values)
    if run_in.wsl:
        out["WSLENV"] = ":".join(f"{secret}/u" for secret in values)
    return out


def inner(command: List[str], client: str, flags: Tuple[Optional[str], ...]) -> List[str]:
    """The client's command line for inside: the client by its bare name, and the host's settings and MCP files left out, since
    their hooks and tools run on the host against the owner's records."""
    out = [re.sub(r"\.(exe|cmd|bat)\Z", "", PureWindowsPath(client).name, flags=re.I)]
    skip = False
    for word in command[1:]:
        if skip:
            skip = False
        elif word in [f for f in flags if f]:
            skip = True
        else:
            out.append(word)
    return out


def _call(argv: List[str], env: dict, run: Callable, timeout: int) -> subprocess.CompletedProcess:
    argv = [shutil.which(argv[0]) or argv[0], *argv[1:]]
    return run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, env=env, timeout=timeout)


def start(cfg, rec: dict, tree: Path, command: List[str], run: Callable = subprocess.run) -> Job:
    """The clone made or moved onto the job's branch at the host tree's head (refused when it holds uncommitted work), and the
    command line and environment that run the client in it."""
    run_in = cfg.run_in
    env = environ(run_in, read_secrets(run_in))
    clone, name = clone_dir(run_in, tree), container(cfg.project, rec)
    head = run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    sha = (head.stdout or "").strip()
    if head.returncode != 0 or not sha:
        raise IsoError(f"run_in: the host tree {tree} has no head to start the clone from")
    keep = cfg.warm_pool.build_dirs if cfg.warm_pool else ()
    steps = [[*_host(run_in), "mkdir", "-p", clone]] if run_in.mode == "docker" else []
    steps.append(entry(run_in, clone, f"{name}-prepare", "prepare", f"https://github.com/{cfg.github}.git", rec["branch"], sha, *keep))
    for step in steps:
        try:
            out = _call(step, env, run, PREPARE_S)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise IsoError(f"run_in: the clone {clone} could not be prepared: {exc}") from exc
        if out.returncode != 0:
            said = ((out.stderr or "") + (out.stdout or "")).strip()[-400:]
            raise IsoError(f"run_in: the clone {clone} could not be prepared (exit {out.returncode}): {said}")
    argv = entry(run_in, clone, name, "run", *inner(command, cfg.client, (cfg.settings_flag, cfg.mcp_flag)), interactive=True)
    return Job([shutil.which(argv[0]) or argv[0], *argv[1:]], env, clone, name)


def push(cfg, job: Job, branch: str, run: Callable = subprocess.run) -> bool:
    """The clone's commits pushed to the job branch from inside, under the job's own token; False when it fails."""
    argv = entry(cfg.run_in, job.clone, f"{job.name}-push", "push", branch)
    try:
        return _call(argv, job.env, run, PREPARE_S).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _step(cfg, job: Job, step: str, run: Callable, *args: str) -> Tuple[Optional[subprocess.CompletedProcess], str]:
    """One read-only step of the job-side script on the clone, and why it failed ('' when it ran and exited 0)."""
    try:
        out = _call(entry(cfg.run_in, job.clone, f"{job.name}-{step}", step, *args), job.env, run, STOP_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    said = ((out.stderr or "") + (out.stdout or "")).strip()[-200:]
    return out, "" if out.returncode == 0 else f"exit {out.returncode}: {said}"


def _ancestor(tree: Path, sha: str, ref: str, run: Callable) -> bool:
    return run(["git", "-C", str(tree), "merge-base", "--is-ancestor", sha, ref], capture_output=True, text=True, check=False).returncode == 0


def left(cfg, job: Job, tree: Path, pushed: Optional[str], run: Callable = subprocess.run) -> Optional[str]:
    """The note naming the job's clone when it holds work origin's branch lacks, or None when it holds none. The runner's ends
    read the host tree, which under run_in stays at the job's start head, so a job that committed in its clone and never pushed
    would end as no change: the clone's HEAD counts when it is neither the pushed head's ancestor nor the host tree's, and so
    do its changed and untracked paths but the runner's body file, which is brought into the host tree for the ends to read
    there; a state or a body that cannot be read counts too, so the work is looked at before the job is settled."""
    where = f"the job's clone {job.clone}" + (f" in {cfg.run_in.wsl}" if cfg.run_in.wsl else "")
    out, why = _step(cfg, job, "state", run)
    lines = (out.stdout or "").splitlines() if out else []
    head = lines[0].strip() if lines else ""
    if why or not re.fullmatch(r"[0-9a-f]{40}", head):
        return f"{where} could not be read ({why or 'no HEAD'}): look there before the job is settled"
    if f"?? {BODY_FILE}" in (x.rstrip() for x in lines[1:]):
        body, why = _step(cfg, job, "body", run, BODY_FILE)
        if why or not body or not (body.stdout or "").strip():
            return f"{where} holds {BODY_FILE}, which could not be brought into the host tree ({why or 'empty'}): look there"
        (tree / BODY_FILE).write_text(body.stdout, encoding="utf-8")
    held = [] if any(_ancestor(tree, head, ref, run) for ref in (pushed, "HEAD") if ref) else [f"commit {head[:7]}, which origin's branch lacks"]
    paths = [x[3:] for x in lines[1:] if x.strip() and x.rstrip() != f"?? {BODY_FILE}"]
    if paths:
        held.append(f"uncommitted work in {len(paths)} path(s) ({', '.join(paths[:5])})")
    if not held:
        return None
    return f"{where} holds {' and '.join(held)}, which the host tree {tree} does not: push it from the clone or drop it there, then settle the job"


class Isolate:
    """run_client's popen, kill and wall push for a job under run_in: the popen prepares the clone and starts the client in it
    with the job's environment alone, the kill stops the job inside first, and the push runs from the clone."""

    def __init__(self, cfg, rec: dict, tree: Path, popen: Callable, kill: Callable, run: Callable = subprocess.run):
        self.cfg, self.rec, self.tree, self._popen, self._kill, self.run = cfg, rec, tree, popen, kill, run
        self.job: Optional[Job] = None

    def popen(self, command: List[str], **kw):
        self.job = start(self.cfg, self.rec, self.tree, command, self.run)
        return self._popen(self.job.argv, **{**kw, "env": self.job.env})

    def kill(self, proc) -> None:
        (killer(self.cfg, self.job, self._kill, self.run) if self.job else self._kill)(proc)

    def push(self) -> bool:
        return bool(self.job) and push(self.cfg, self.job, self.rec["branch"], self.run)

    def left(self, pushed: Optional[str]) -> Optional[str]:
        return left(self.cfg, self.job, self.tree, pushed, self.run) if self.job else None

    def client_args(self) -> dict:
        return {"popen": self.popen, "kill": self.kill, "push": self.push}


def killer(cfg, job: Job, kill: Callable, run: Callable = subprocess.run) -> Callable:
    """The runner's kill, with the job inside stopped first: `docker kill` of its container, or the script's stop in the distro,
    since ending wsl.exe alone may leave it running."""
    stop = [*_host(cfg.run_in), "docker", "kill", job.name] if cfg.run_in.mode == "docker" else entry(cfg.run_in, job.clone, job.name, "stop")

    def end(proc) -> None:
        try:
            _call(stop, job.env, run, STOP_S)
        except (OSError, subprocess.TimeoutExpired):
            pass
        kill(proc)
    return end
