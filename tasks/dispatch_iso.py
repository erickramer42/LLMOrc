"""`dispatch.run_in`: a job's client in a container or a dedicated distro under WSL, on a clone with no GitHub credential and no remote; the runner brings the commits in and takes them out (ADR-0184)."""

import os
import re
import shutil
import subprocess
import threading
from pathlib import Path, PureWindowsPath
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from tasks import dispatch_client_env, dispatch_scrub
from tasks.dispatch_unpushed import BODY_FILE, scratch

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
SHARED = {"wsl", "secrets", "root", "max_bundle_mb", "inputs", "max_inputs_mb"}
KEYS = {"docker": {*SHARED, "image", "uid"}, "distro": {*SHARED, "user"}}
BUNDLE_MB = 64
INPUTS_MB = 16
PROBLEM = ('dispatch.run_in takes {"docker": {"wsl": <distro> (left out off Windows), "image": <tag>, "secrets": {"<variable>": <file>, ...} '
           '(optional), "root": <clone folder> (optional), "uid": <user id, not 0> (optional), "max_bundle_mb": <whole number> (optional), '
           '"inputs": [<folder>, ...] (optional), "max_inputs_mb": <whole number> (optional)}} '
           'or {"distro": {"wsl": <distro>, "user": <non-root user>, "secrets": {...} (optional), "root": <clone folder> (optional), '
           '"max_bundle_mb": <whole number> (optional), "inputs": [...] (optional), "max_inputs_mb": <whole number> (optional)}}: '
           "each secret an absolute file the runner reads; each inputs folder an absolute folder, no two of one name, under which "
           "a roadmap item's inputs may be copied into the clone; the job gets no GitHub credential unless a secret names one (ADR-0184)")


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
    max_bundle_mb: int = BUNDLE_MB
    inputs: Tuple[str, ...] = ()
    max_inputs_mb: int = INPUTS_MB


class Job(NamedTuple):
    argv: List[str]
    env: Dict[str, str]
    clone: str
    name: str
    names: Tuple[str, ...] = ()
    steps: Optional[Dict[str, str]] = None

    def step_env(self) -> Dict[str, str]:
        """The environment of every step but the client's run: the secrets alone, so a gateway's variables reach the client only
        (`env` when none was set aside)."""
        return self.env if self.steps is None else self.steps


def _secrets(value) -> Tuple[Tuple[str, str], ...]:
    """The secrets as sorted pairs; none is needed, and a project may still name GH_TOKEN."""
    if value is None:
        return ()
    if not isinstance(value, dict):
        raise ValueError(PROBLEM)
    for name, path in value.items():
        if not (SECRET.match(name) and _absolute(path)):
            raise ValueError(PROBLEM)
    return tuple(sorted(value.items()))


def _absolute(path) -> bool:
    return isinstance(path, str) and (Path(path).is_absolute() or PureWindowsPath(path).is_absolute())


def _inputs(value) -> Tuple[str, ...]:
    """The folders a roadmap item's inputs may come from (tasks/dispatch_clone_inputs.py), each absolute and of its own name,
    since the clone keeps each under its folder's name."""
    if value is None:
        return ()
    if not (isinstance(value, list) and all(_absolute(p) for p in value)):
        raise ValueError(PROBLEM)
    names = [PureWindowsPath(p).name.lower() for p in value]
    if not all(names) or len(set(names)) != len(names):
        raise ValueError(PROBLEM)
    return tuple(value)


def _whole(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 1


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
    secrets, inputs = _secrets(inner.get("secrets")), _inputs(inner.get("inputs"))
    cap, inputs_cap = inner.get("max_bundle_mb", BUNDLE_MB), inner.get("max_inputs_mb", INPUTS_MB)
    if not (_whole(cap) and _whole(inputs_cap)):
        raise ValueError(PROBLEM)
    caps = {"max_bundle_mb": cap, "inputs": inputs, "max_inputs_mb": inputs_cap}
    if mode == "distro":
        user = inner.get("user")
        if not (isinstance(user, str) and USER.match(user) and user != "root"):
            raise ValueError(PROBLEM)
        return RunIn(mode, wsl, secrets, root or CLONES, user=user, **caps)
    image, uid = inner.get("image"), inner.get("uid", 1000)
    if not (isinstance(image, str) and image.strip() and not re.search(r"\s", image)):
        raise ValueError(PROBLEM)
    if not _whole(uid):
        raise ValueError(PROBLEM)
    return RunIn(mode, wsl, secrets, root or CLONES, image=image, uid=uid, **caps)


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


def _docker(run_in: RunIn, clone: str, name: str, interactive: bool, names: Tuple[str, ...] = ()) -> List[str]:
    """`docker run` as the image's non-root user with no capabilities, no Docker socket and no host folder but the clone;
    each secret and each of the client's variables (`names`, for the step that runs the client) passed by name, its value
    taken from the environment, never the command line."""
    out = ["docker", "run", "--rm", "--name", name, "--user", f"{run_in.uid}:{run_in.uid}", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges", "--mount", f"type=bind,src={clone},dst={WORK}", "--workdir", WORK]
    for secret in dict.fromkeys([*(s for s, _ in run_in.secrets), *names]):
        out += ["-e", secret]
    return out + (["-i"] if interactive else []) + [run_in.image]


def entry(run_in: RunIn, clone: str, name: str, step: str, *args: str, interactive: bool = False, names: Tuple[str, ...] = ()) -> List[str]:
    """One step of the job-side script (prepare, run, push, stop) on the clone, in the container or the distro; `names` are
    the client variables the container is passed besides the secrets."""
    if run_in.mode == "docker":
        return [*_host(run_in), *_docker(run_in, clone, name, interactive, names), ENTRY, step, WORK, *args]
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
    if run_in.wsl and values:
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


def _call(argv: List[str], env: dict, run: Callable, timeout: int, data: Optional[bytes] = None) -> subprocess.CompletedProcess:
    """One program run with the job's environment; `data` goes to its stdin as bytes (a bundle), and then its output is bytes too."""
    argv = [shutil.which(argv[0]) or argv[0], *argv[1:]]
    if data is not None:
        return run(argv, input=data, capture_output=True, check=False, env=env, timeout=timeout)
    return run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, env=env, timeout=timeout)


def said(out: subprocess.CompletedProcess, size: int = 400) -> str:
    """The tail of a run's stderr then stdout as text, whether the run gave text or bytes."""
    return "".join(x.decode("utf-8", "replace") if isinstance(x, bytes) else x or "" for x in (out.stderr, out.stdout)).strip()[-size:]


def identity(tree: Path, run: Callable = subprocess.run) -> Tuple[str, str]:
    """The owner's configured git user.name and user.email as the host tree reads them: what the job's own git carries, and the
    only author and committer the runner takes a commit from (ADR-0184)."""
    got = []
    for key in ("user.name", "user.email"):
        out = run(["git", "-C", str(tree), "config", "--get", key], capture_output=True, text=True, check=False)
        got.append((out.stdout or "").strip() if out.returncode == 0 else "")
    if not all(got):
        raise IsoError(f"run_in: git user.name and user.email are not both set for {tree}: the job's commits carry the owner's, so set them there")
    return got[0], got[1]


def _text(value) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value or ""


def trunk_ref(trunk: str) -> str:
    """The trunk's remote-tracking ref: the host tree's own, which the clone is given at each prepare so a job can merge the trunk with no remote."""
    return f"refs/remotes/origin/{trunk}"


def trunk_head(tree: Path, trunk: str, run: Callable = subprocess.run) -> str:
    """The commit the host tree's origin/<trunk> names, empty when it has none; read in the host tree, never from a bundle."""
    out = run(["git", "-C", str(tree), "rev-parse", "--verify", "--quiet", f"{trunk_ref(trunk)}^{{commit}}"],
              capture_output=True, text=True, check=False)
    sha = (out.stdout or "").strip() if out.returncode == 0 else ""
    return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else ""


def bundle(tree: Path, have: str, trunk: str, run: Callable = subprocess.run) -> bytes:
    """The host tree's HEAD and its origin/<trunk> as a git bundle for the clone, less what the clone already holds at `have`
    when the host tree has that commit too; the clone gets its commits from the host's repository, never from a login."""
    argv = ["git", "-C", str(tree), "bundle", "create", "-", "HEAD", trunk_ref(trunk)]
    if have and run(["git", "-C", str(tree), "cat-file", "-e", f"{have}^{{commit}}"], capture_output=True, check=False).returncode == 0:
        argv.append(f"^{have}")
    out = run(argv, capture_output=True, check=False)
    data = out.stdout if isinstance(out.stdout, bytes) else (out.stdout or "").encode("utf-8")
    if out.returncode != 0 or not data:
        raise IsoError(f"run_in: the host tree {tree} could not be bundled for the clone: {said(out, 200) or 'empty bundle'}")
    return data


def _held(run_in: RunIn, clone: str, name: str, shas: Tuple[str, ...], env: dict, run: Callable) -> Tuple[str, bool]:
    """The clone's HEAD (empty when it has none) and whether it holds every one of `shas`."""
    try:
        out = _call(entry(run_in, clone, f"{name}-have", "have", *shas), env, run, STOP_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise IsoError(f"run_in: the clone {clone} could not be read: {exc}") from exc
    lines = (out.stdout or "").splitlines() if out.returncode == 0 else []
    head = lines[0].strip() if lines and re.fullmatch(r"[0-9a-f]{40}", lines[0].strip()) else ""
    answers = [x.strip() for x in lines[1:]]
    return head, len(answers) == len(shas) and all(x == "yes" for x in answers)


def start(cfg, rec: dict, tree: Path, command: List[str], run: Callable = subprocess.run) -> Job:
    """The clone made or moved onto the job's branch at the host tree's head from a bundle of the host's repository (refused when
    it holds uncommitted work), with the host's origin/<trunk> set there each time, carrying the owner's git identity, the
    item's inputs copied there (tasks/dispatch_clone_inputs.py, checked before the clone is touched), the job's aids written there (tasks/dispatch_clone_aids.py, whose settings file the client is started with), and the
    command line and environment that run the client in it."""
    run_in = cfg.run_in
    try:
        client = dispatch_client_env.read(cfg.client_env, (*KEEP_ENV, "WSLENV")) if cfg.client_env else {}
    except ValueError as exc:
        raise IsoError(str(exc)) from None
    secrets = read_secrets(run_in)
    values = {**client, **secrets}
    run_env, env, names = environ(run_in, values), environ(run_in, secrets), tuple(sorted(values))
    clone, name = clone_dir(run_in, tree), container(cfg.project, rec)
    head = run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    sha = (head.stdout or "").strip()
    if head.returncode != 0 or not sha:
        raise IsoError(f"run_in: the host tree {tree} has no head to start the clone from")
    trunk = trunk_head(tree, cfg.trunk, run)
    if not trunk:
        raise IsoError(f"run_in: the host tree {tree} has no origin/{cfg.trunk} for the clone to merge: fetch it there")
    who = identity(tree, run)
    from tasks import dispatch_clone_inputs
    wanted = dispatch_clone_inputs.names(rec)
    inputs = dispatch_clone_inputs.gather(run_in, wanted, dispatch_clone_inputs.known(cfg, values))[1] if wanted else {}
    keep = cfg.warm_pool.build_dirs if cfg.warm_pool else ()
    try:
        if run_in.mode == "docker":
            _call([*_host(run_in), "mkdir", "-p", clone], env, run, PREPARE_S)
        have, held = _held(run_in, clone, name, (sha, trunk), env, run)
        data = b"" if held else bundle(tree, have, cfg.trunk, run)
        out = _call(entry(run_in, clone, f"{name}-prepare", "prepare", rec["branch"], sha, trunk_ref(cfg.trunk), trunk, *who, *keep,
                          interactive=True), env, run, PREPARE_S, data)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise IsoError(f"run_in: the clone {clone} could not be prepared: {exc}") from exc
    if out.returncode != 0:
        raise IsoError(f"run_in: the clone {clone} could not be prepared (exit {out.returncode}): {said(out)}")
    dispatch_clone_inputs.write(cfg, clone, name, inputs, env, run)
    from tasks import dispatch_clone_aids
    aids = dispatch_clone_aids.write(cfg, rec, tree, clone, name, env, run)
    argv = entry(run_in, clone, name, "run", *inner(command, cfg.client, (cfg.settings_flag, cfg.mcp_flag)), *aids,
                 interactive=True, names=names)
    return Job([shutil.which(argv[0]) or argv[0], *argv[1:]], run_env, clone, name, names, env)


def job_secrets(cfg, job: Optional[Job]) -> List[str]:
    """The values the job's stream log and branch must not hold: each run_in secret, and each client variable but a model's
    (dispatch_scrub.client_secrets); none before the clone is started."""
    if not job:
        return []
    kept = [s for s, _ in cfg.run_in.secrets]
    client = {name: job.env.get(name, "") for name in job.names if name not in kept}
    return [*(job.env.get(name, "") for name in kept), *dispatch_scrub.client_secrets(client)]


def _step(cfg, job: Job, step: str, run: Callable, *args: str) -> Tuple[Optional[subprocess.CompletedProcess], str]:
    """One read-only step of the job-side script on the clone, and why it failed ('' when it ran and exited 0)."""
    try:
        out = _call(entry(cfg.run_in, job.clone, f"{job.name}-{step}", step, *args), job.step_env(), run, STOP_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    said = ((out.stderr or "") + (out.stdout or "")).strip()[-200:]
    return out, "" if out.returncode == 0 else f"exit {out.returncode}: {said}"


def write_body(tree: Path, text: str) -> None:
    """The clone's body file written at the host tree's top, for the ends and the state-table gate to read there; an IsoError,
    and nothing written, when that path is a link or not a file, so a link a job's commits left there never takes its text
    into a file of the owner's (ADR-0184)."""
    path = tree / BODY_FILE
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise IsoError(f"{BODY_FILE} in the host tree {tree} is a link or not a file, so no body is written through it: remove it there")
    path.write_text(text, encoding="utf-8")


def clear_body(tree: Path) -> None:
    """The body file an earlier push wrote at the host tree's top removed, for a clone that has none now, so the state-table
    gate reads no stale one; a link there is removed itself, never the file it names (os.unlink does not follow it), and
    an IsoError, with nothing removed, when the path is a folder (ADR-0184)."""
    path = tree / BODY_FILE
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        raise IsoError(f"{BODY_FILE} in the host tree {tree} is not a file, so it is not removed: remove it there")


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
        try:
            write_body(tree, body.stdout)
        except IsoError as exc:
            return f"{where} holds {BODY_FILE}, which could not be brought into the host tree ({exc}): look there"
    held = [] if any(_ancestor(tree, head, ref, run) for ref in (pushed, "HEAD") if ref) else [f"commit {head[:7]}, which origin's branch lacks"]
    paths = [x[3:] for x in lines[1:] if x.strip() and not scratch(x)]
    if paths:
        held.append(f"uncommitted work in {len(paths)} path(s) ({', '.join(paths[:5])})")
    if not held:
        return None
    return f"{where} holds {' and '.join(held)}, which the host tree {tree} does not: push it from the clone or drop it there, then settle the job"


class Isolate:
    """run_client's popen, kill and wall push for a job under run_in: the popen prepares the clone and starts the client in it
    with the job's environment alone and a relay that answers the job's requests while it runs, the kill stops the job inside
    first, and the push and the end take the clone's commits out and push them from the host (tasks/dispatch_relay.py)."""

    def __init__(self, cfg, rec: dict, tree: Path, popen: Callable, kill: Callable, run: Callable = subprocess.run, hub=None,
                 hooks: Optional[Path] = None):
        self.cfg, self.rec, self.tree, self._popen, self._kill, self.run, self.hub = cfg, rec, tree, popen, kill, run, hub
        self.hooks = hooks
        self.job: Optional[Job] = None
        self.relay = None
        self.refused = ""
        self._over = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def popen(self, command: List[str], **kw):
        from tasks import dispatch_clone_precheck, dispatch_relay
        self.job = start(self.cfg, self.rec, self.tree, command, self.run)
        dispatch_clone_precheck.write(self.cfg, self.tree, self.job, self.run)
        proc = self._popen(self.job.argv, **{**kw, "env": self.job.env})
        self.relay = dispatch_relay.Relay(self.cfg, self.rec, self.tree, self.job, self.hub, self.run, self.hooks)
        self._thread = threading.Thread(target=self._serve, args=(proc,), daemon=True)
        self._thread.start()
        return proc

    def _serve(self, proc) -> None:
        """The relay answers the job's requests once a poll until the client has ended; one that fails is kept as the refusal."""
        from tasks import dispatch_relay
        while not self._over.wait(dispatch_relay.POLL_S) and proc.poll() is None:
            try:
                self.relay.serve_once()
            except Exception as exc:  # noqa: BLE001  # the thread outlives one bad request
                self.refused = f"a request could not be answered ({type(exc).__name__}: {exc})"

    def kill(self, proc) -> None:
        (killer(self.cfg, self.job, self._kill, self.run) if self.job else self._kill)(proc)

    def push(self) -> bool:
        """The wall push: the clone's commits taken out and pushed under the short limit, or false when that is busy or refused."""
        return bool(self.relay) and self.relay.sync(quick=True, wait_s=1) == ""

    def end(self) -> None:
        """The client has ended: the relay stops, and the clone's commits are taken out and pushed (what the job asked for or
        not); a refusal is kept for left(). Once."""
        if not self.relay or self._over.is_set():
            return
        self._over.set()
        if self._thread:
            self._thread.join(timeout=5)
        self.refused = self.relay.end() or self.refused

    def left(self, pushed: Optional[str]) -> Optional[str]:
        """The job's end: its commits taken out and pushed first (end), then the note for what the clone still holds."""
        self.end()
        note = left(self.cfg, self.job, self.tree, pushed, self.run) if self.job else None
        if note:
            return f"{note} (the runner did not take it: {self.refused})" if self.refused else note
        held = self.relay.unpushed() if self.refused and self.relay else ""
        return f"{held}: {self.refused}" if held else None

    def secret_values(self) -> List[str]:
        """The values of the job's secrets, read once the clone is started: the stream log scrubs them (ADR-0222)."""
        return job_secrets(self.cfg, self.job)

    def client_args(self) -> dict:
        return {"popen": self.popen, "kill": self.kill, "push": self.push, "secrets": self.secret_values}


def killer(cfg, job: Job, kill: Callable, run: Callable = subprocess.run) -> Callable:
    """The runner's kill, with the job inside stopped first: `docker kill` of its container, or the script's stop in the distro,
    since ending wsl.exe alone may leave it running."""
    stop = [*_host(cfg.run_in), "docker", "kill", job.name] if cfg.run_in.mode == "docker" else entry(cfg.run_in, job.clone, job.name, "stop")

    def end(proc) -> None:
        try:
            _call(stop, job.step_env(), run, STOP_S)
        except (OSError, subprocess.TimeoutExpired):
            pass
        kill(proc)
    return end
