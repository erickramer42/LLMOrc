"""The backup host over ssh: list, free space, a part file sent then tested and renamed, deletes and fetches."""

import errno
import re
import shlex
import shutil
import subprocess
from typing import IO, Callable, List

from agent_tools.backup_remote import SSH_FAILED, Result
from agent_tools.state_backup_config import StateBackupError
from agent_tools.state_retention import Remote

SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30")
RUN_TIMEOUT_S = 300
KINDS = ("state", "transcripts")
SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._~-]*")


class PipeClosed(Exception):
    """ssh closed its stdin (a failed login, a dead host): its exit code and message say why."""


class PipeIn:
    """ssh's stdin for a sender. Its errors never leave as OSError, so none is taken for an error reading the local file:
    a pipe ssh closed (BrokenPipeError on POSIX, OSError EINVAL on Windows) raises PipeClosed, any other StateBackupError."""

    def __init__(self, pipe: IO[bytes]):
        self.pipe = pipe

    def call(self, fn: Callable, *args):
        try:
            return fn(*args)
        except OSError as exc:
            if isinstance(exc, ConnectionError) or exc.errno == errno.EINVAL:
                raise PipeClosed() from None
            raise StateBackupError(f"writing to ssh failed: {exc}") from None

    def write(self, data: bytes) -> int:
        return self.call(self.pipe.write, data)

    def flush(self) -> None:
        self.call(self.pipe.flush)


class SshTransport:
    """One ssh call per command; the archive goes in on stdin, a fetched file comes out on stdout."""

    def __init__(self, host: str, ssh: tuple = SSH):
        self.host, self.ssh = host, tuple(ssh)

    def argv(self, command: str) -> List[str]:
        return [*self.ssh, self.host, command]

    def result(self, rc: int, out: bytes, err: bytes) -> Result:
        got = Result(rc, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace"))
        if rc == SSH_FAILED:
            raise StateBackupError(f"ssh to {self.host} failed: {got.err.strip()[:200] or 'no answer'}")
        return got

    def run(self, command: str) -> Result:
        try:
            done = subprocess.run(self.argv(command), capture_output=True, timeout=RUN_TIMEOUT_S, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise StateBackupError(f"ssh to {self.host} could not run: {exc}") from None
        return self.result(done.returncode, done.stdout, done.stderr)

    def send(self, command: str, write: Callable[[IO[bytes]], None]) -> Result:
        try:
            proc = subprocess.Popen(self.argv(command), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as exc:
            raise StateBackupError(f"ssh to {self.host} could not run: {exc}") from None
        try:
            write(PipeIn(proc.stdin))
        except PipeClosed:
            pass
        except BaseException as exc:
            proc.kill()
            proc.communicate()
            if isinstance(exc, OSError):
                raise StateBackupError(f"reading the local file to send to {self.host} failed: {exc}") from None
            raise
        out, err = proc.communicate()
        return self.result(proc.returncode, out, err)

    def fetch(self, command: str, sink: IO[bytes]) -> Result:
        try:
            with subprocess.Popen(self.argv(command), stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                shutil.copyfileobj(proc.stdout, sink)
                err = proc.stderr.read()
                code = proc.wait()
        except OSError as exc:
            raise StateBackupError(f"ssh to {self.host} could not run: {exc}") from None
        return self.result(code, b"", err)


class Counting:
    def __init__(self, out: IO[bytes]):
        self.out, self.count = out, 0

    def write(self, data: bytes) -> int:
        self.out.write(data)
        self.count += len(data)
        return len(data)

    def flush(self) -> None:
        self.out.flush()


class Host:
    def __init__(self, transport, folder: str):
        self.transport, self.folder = transport, folder
        self.home = f'"$HOME"/{folder}'

    def base(self) -> str:
        return f"umask 077 && mkdir -p {self.home}/state {self.home}/transcripts && cd {self.home}"

    def run(self, command: str, what: str) -> Result:
        got = self.transport.run(command)
        if got.rc != 0:
            raise StateBackupError(f"{what} on the backup host failed: {got.err.strip()[:200] or got.rc}")
        return got

    def listing(self) -> List[Remote]:
        """Every archive and transcript there (read only: nothing is created); part files are not listed."""
        got = self.run(f'if [ -d {self.home} ]; then cd {self.home} && find state transcripts -type f -printf "%p\\t%s\\t%T@\\n" '
                       f'2>/dev/null; fi; true', "listing")
        out = []
        for line in got.out.splitlines():
            parts = line.split("\t")
            if len(parts) != 3 or not parts[1].isdigit() or parts[0].endswith(".part"):
                continue
            kind, _, name = parts[0].partition("/")
            if kind in KINDS and SAFE_NAME.fullmatch(name):
                out.append(Remote(kind, name, int(parts[1]), float(parts[2])))
        return out

    def free_bytes(self) -> int:
        got = self.run(f'df -Pk {self.home} 2>/dev/null || df -Pk "$HOME"', "df")
        rows = [r.split() for r in got.out.splitlines() if r.strip()]
        if not rows or len(rows[-1]) < 4 or not rows[-1][3].isdigit():
            raise StateBackupError("df on the backup host gave no free space figure")
        return int(rows[-1][3]) * 1024

    def clear_parts(self) -> None:
        self.run(f"{self.base()} && find state transcripts -name '*.part' -type f -delete", "clearing part files")

    def put(self, kind: str, name: str, write: Callable[[IO[bytes]], None]) -> int:
        """Sends one file as name.part with owner-only rights; returns the bytes sent."""
        counter: List[Counting] = []

        def feed(out: IO[bytes]) -> None:
            counter.append(Counting(out))
            write(counter[0])

        got = self.transport.send(f"{self.base()} && cat > {kind}/{shlex.quote(name)}.part", feed)
        if got.rc != 0 or not counter:
            raise StateBackupError(f"sending {name} failed: {got.err.strip()[:200] or got.rc}")
        return counter[0].count

    def commit(self, kind: str, name: str, size: int, archive: bool) -> None:
        """Tests name.part (its size, and for an archive gzip and tar) and only then renames it; a part that fails is deleted."""
        part = f"{kind}/{shlex.quote(name)}.part"
        tests = f'[ "$(wc -c < {part})" -eq {size} ]' + (f" && gzip -t {part} && tar -tzf {part} > /dev/null" if archive else "")
        got = self.transport.run(f"{self.base()} && if {tests}; then mv {part} {kind}/{shlex.quote(name)}; "
                                 f"else rm -f {part}; exit 1; fi")
        if got.rc != 0:
            raise StateBackupError(f"{name} did not pass its test on the backup host and was deleted there: "
                                   f"{got.err.strip()[:200] or 'size or archive check failed'}")

    def drop(self, remotes: List[Remote]) -> None:
        if remotes:
            paths = " ".join(f"{r.kind}/{shlex.quote(r.name)}" for r in remotes)
            self.run(f"{self.base()} && rm -f -- {paths}", "deleting")

    def fetch(self, kind: str, name: str, sink: IO[bytes]) -> None:
        got = self.transport.fetch(f"cd {self.home} && cat -- {kind}/{shlex.quote(name)}", sink)
        if got.rc != 0:
            raise StateBackupError(f"fetching {name} failed: {got.err.strip()[:200] or got.rc}")
