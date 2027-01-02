"""`agent_tools hosts check`: each host probed read only, one line per host (ADR-0242)."""

import base64
import os
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from agent_tools import build_lock, remote_slot
from agent_tools.hosts import Host

Run = Callable[[list, float], tuple]
TOOL_COMMANDS = {"msvc": "cl", "qt6": "qmake6", "cuda": "nvcc"}
VSWHERE = "C:/Program Files (x86)/Microsoft Visual Studio/Installer/vswhere.exe"
PROBE_S = 15


def run_probe(argv: list, timeout: float) -> tuple:
    """(exit, output) of a read-only probe with stdin from /dev/null; 124 on a timeout, 127 when the program is missing."""
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, check=False)
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""
    return done.returncode, done.stdout


@dataclass
class Found:
    """What a probe read: free memory in GB (None unread) and each path and tool, present or not."""
    free_gb: float | None = None
    paths: dict = field(default_factory=dict)
    tools: dict = field(default_factory=dict)
    image: bool | None = None


def paths_of(host: Host, projects: tuple, environ) -> list:
    """(label, path) of each path the probe looks for: the copy of each project (`src` with {project}), then the lock."""
    src = host.src or ((environ.get(host.src_env) or "").strip() if host.src_env else "")
    out = []
    if src:
        named = host.projects or projects
        out += [(f"src {p}", src.replace("{project}", p)) for p in named] if "{project}" in src and named else [("src", src)]
    if host.lock:
        lock = host.lock
        out += [(f"lock {p}", lock.replace("{project}", p)) for p in (host.projects or projects)] if "{project}" in lock else [("lock", lock)]
    return out


def _sh_path(path: str) -> str:
    """A path for sh with $HOME left to the host and every other character quoted."""
    text = path.replace("~/", "$HOME/", 1) if path.startswith("~/") else path
    return '"$HOME"'.join(shlex.quote(part) if part else "" for part in text.split("$HOME"))


def _ps_path(path: str) -> str:
    parts = ["'" + part.replace("'", "''") + "'" for part in path.split("$HOME")]
    return "(" + "+$HOME+".join(parts) + ")"


def posix_script(paths: list, tools: tuple) -> str:
    lines = ["awk '/^MemAvailable:/ {print \"mem\", $2}' /proc/meminfo 2>/dev/null"]
    lines += [f'if [ -e {_sh_path(p)} ]; then echo "path ok {i}"; else echo "path missing {i}"; fi' for i, (_, p) in enumerate(paths)]
    lines += [f'if command -v {TOOL_COMMANDS.get(t, t)} >/dev/null 2>&1; then echo "tool ok {t}"; else echo "tool missing {t}"; fi'
              for t in tools]
    return "; ".join(lines + ["exit 0"])


def windows_script(paths: list, tools: tuple) -> str:
    lines = ['"mem " + (Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory']
    lines += [f'if (Test-Path -LiteralPath {_ps_path(p)}) {{"path ok {i}"}} else {{"path missing {i}"}}' for i, (_, p) in enumerate(paths)]
    for t in tools:
        test = f"Test-Path -LiteralPath '{VSWHERE}'" if t == "msvc" else f"Get-Command {TOOL_COMMANDS.get(t, t)} -ErrorAction SilentlyContinue"
        lines.append(f'if ({test}) {{"tool ok {t}"}} else {{"tool missing {t}"}}')
    return "; ".join(lines + ["exit 0"])


def powershell(script: str) -> str:
    return "powershell -NoProfile -NonInteractive -EncodedCommand " + base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def read_output(text: str, paths: list) -> Found:
    found = Found()
    for line in text.splitlines():
        words = line.split()
        if len(words) == 2 and words[0] == "mem" and words[1].isdigit():
            found.free_gb = int(words[1]) / 1024 ** 2
        elif len(words) == 3 and words[0] == "path" and words[2].isdigit() and int(words[2]) < len(paths):
            found.paths[paths[int(words[2])][0]] = words[1] == "ok"
        elif len(words) == 3 and words[0] == "tool":
            found.tools[words[2]] = words[1] == "ok"
    return found


def _local(host: Host, paths: list, which) -> Found:
    found = Found(build_lock.system_free_gb())
    for label, path in paths:
        found.paths[label] = Path(os.path.expandvars(os.path.expanduser(path))).exists()
    for t in host.tools:
        found.tools[t] = Path(VSWHERE).is_file() if t == "msvc" and os.name == "nt" else bool(which(TOOL_COMMANDS.get(t, t)))
    return found


def summary(found: Found) -> str:
    parts = ["free ?" if found.free_gb is None else f"free {found.free_gb:.1f} GB"]
    if found.image is not None:
        parts.append("image ok" if found.image else "image missing")
    for kind in ("src", "lock"):
        mine = {k: v for k, v in found.paths.items() if k.split()[0] == kind}
        if mine:
            gone = [k.split(" ", 1)[1] if " " in k else k for k, v in mine.items() if not v]
            parts.append(f"{kind} ok" if not gone else f"{kind} missing" + ("" if gone == [kind] else f" ({', '.join(gone)})"))
    if found.tools:
        gone = [t for t, ok in found.tools.items() if not ok]
        parts.append("tools ok" if not gone else f"tools missing {','.join(gone)}")
    return ", ".join(parts)


def _why_down(tool: str, code: int, wait: int) -> str:
    if code == 127:
        return f"down: no {tool} on this machine"
    if code in (remote_slot.LOST, 124):
        return f"down: {tool} exit {code}, no answer in {wait} s"
    return f"down: {tool} exit {code}"


def probe(host: Host, projects: tuple, environ, run: Run, clock=time.monotonic, which=shutil.which) -> tuple:
    """(up, the host's line) from one read-only probe."""
    paths = paths_of(host, projects, environ)
    start = clock()
    if host.transport == "local":
        return True, f"{host.name} up 0.0 s, {summary(_local(host, paths, which))}"
    if host.transport == "ssh":
        where = host.address or ((environ.get(host.address_env) or "").strip() if host.address_env else "")
        if not where:
            return False, f"{host.name} down: {host.address_env} is not set"
        script = windows_script(paths, host.tools) if host.os == "windows" else posix_script(paths, host.tools)
        code, out = run(remote_slot.ssh(host, where, powershell(script) if host.os == "windows" else script),
                        host.connect_timeout_s + PROBE_S)
        tool = "ssh"
    elif host.transport == "wsl":
        code, out = run(["wsl.exe", "-d", host.distro, "--exec", "sh", "-c", posix_script(paths, host.tools)],
                        host.connect_timeout_s + PROBE_S)
        tool = "wsl"
    else:
        inside = ["wsl.exe", "-d", host.distro, "--exec"] if host.distro else []
        code, out = run([*inside, "docker", "image", "inspect", "--format", "{{.Id}}", host.image], host.connect_timeout_s + PROBE_S)
        if code == 0:
            return True, f"{host.name} up {clock() - start:.1f} s, " + summary(Found(build_lock.system_free_gb(), image=True))
        tool = "docker"
    if code != 0:
        return False, f"{host.name} {_why_down(tool, code, host.connect_timeout_s)}"
    return True, f"{host.name} up {clock() - start:.1f} s, {summary(read_output(out, paths))}"


def check(hosts: list, names: list, projects: tuple, environ=None, run: Run = run_probe, clock=time.monotonic,
          which=shutil.which) -> tuple:
    """(exit, lines): 1 when a host the names name is down, 2 for a name no host has, else 0."""
    environ = os.environ if environ is None else environ
    known = {h.name: h for h in hosts}
    missing = [n for n in names if n not in known]
    if missing:
        return 2, [f"hosts check: no host named {missing[0]}: the hosts are {', '.join(known) or 'none'}"]
    chosen = [known[n] for n in dict.fromkeys(names)] if names else hosts
    lines, down = [], False
    for host in chosen:
        up, line = probe(host, projects, environ, run, clock, which)
        lines.append(line + ("" if host.on else " (off)"))
        down = down or not up
    return (1 if names and down else 0), lines
