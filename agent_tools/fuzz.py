"""A pull request's fuzz crash from CI's uploaded artifact, read through gh with GET only (ADR-0049, ADR-0083); the rest is pure."""

import io
import json
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from agent_tools import ci, fuzz_log
from agent_tools.logtext import clean_lines

BYTES = 1300
HEX_BYTES = 24
MAX_RUNS = 6
MAX_ZIP = 40 * 1024 * 1024
MAX_LOG = 8 * 1024 * 1024
MAX_UNIT = 1024 * 1024
ALSO = 3
KEYS = ("job", "artifact", "unit_dir", "log_dir", "failed_file", "build", "run")
_UNIT = re.compile(r"^(?P<harness>\w+)-(?P<kind>crash|leak|timeout|oom|slow-unit)-[0-9a-f]{40}$")
_HARNESS = re.compile(r"\w+")
_DRIVE = re.compile(r"^([A-Za-z]):/")
_RED = {"failure", "timed_out"}


class FuzzError(Exception):
    """The crash cannot be read; the message names the fix."""


class NoRedFuzz(FuzzError):
    """The pull request has no run with a red fuzz job: nothing to dig."""


@dataclass
class Found:
    harness: str
    kind: str = ""
    unit: str = ""
    size: int = 0
    head: bytes = b""
    crash: fuzz_log.Crash = field(default_factory=fuzz_log.Crash)
    saved: str = ""


@dataclass
class Report:
    number: int
    run: dict
    head: str
    artifact_bytes: int
    founds: list[Found]
    folder: str
    config: dict


def load_config(proj) -> dict:
    """The project's fuzz.json: the CI job and artifact to read and the commands that rebuild and rerun a harness."""
    if proj.profile is None:
        raise FuzzError(f"project {proj.name!r} names no profile: add a \"profile\" folder to its projects.json "
                        "entry and create fuzz.json in it")
    path = proj.profile / "fuzz.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise FuzzError(f"no fuzz.json in {proj.profile.name}: create it with {', '.join(KEYS[:2])}, "
                        f"{KEYS[5]} and {KEYS[6]}") from None
    except json.JSONDecodeError as exc:
        raise FuzzError(f"{path.name} is not JSON: {exc}") from None
    config = {"unit_dir": "artifacts", "log_dir": "fuzz-logs", "failed_file": "failed"} | (
        config if isinstance(config, dict) else {})
    for key in ("job", "artifact"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise FuzzError(f"{path.name}: {key} is the CI job or artifact name, a non-empty string")
    build = config.get("build")
    if not (isinstance(build, list) and build and all(isinstance(x, str) and x for x in build)):
        raise FuzzError(f"{path.name}: build is a list of shell commands, each naming {{harness}} at most")
    if not (isinstance(config.get("run"), str) and "{harness}" in config["run"] and "{unit}" in config["run"]):
        raise FuzzError(f"{path.name}: run is the command that reruns a unit, naming {{harness}} and {{unit}}")
    return config


def _newest_first(runs: list[dict]) -> list[dict]:
    done = [r for r in runs if r.get("status") == "completed" and r.get("conclusion") in _RED | {"cancelled"}]
    return sorted(done, key=lambda r: r.get("created_at") or "", reverse=True)


def red_fuzz_run(gh: ci.Gh, pull: dict, by_run: int | None, config: dict) -> dict:
    """The newest run of the pull request's branch whose fuzz job is red; the named run alone when one is named."""
    head = pull.get("head") or {}
    if by_run:
        candidates = [gh.json(f"actions/runs/{by_run}") or {}]
    else:
        if not head.get("ref"):
            raise FuzzError(f"pull request {pull.get('number')} has no head branch")
        runs = (gh.json(f"actions/runs?branch={quote(head['ref'], safe='')}&per_page=100") or {}).get(
            "workflow_runs") or []
        candidates = _newest_first(runs)[:MAX_RUNS]
    for run in candidates:
        jobs = (gh.json(f"actions/runs/{int(run['id'])}/jobs?per_page=100") or {}).get("jobs") or []
        if any(j.get("name") == config["job"] and j.get("conclusion") in _RED for j in jobs):
            return run
    where = f"run {by_run}" if by_run else f"the newest {len(candidates)} red runs of {head.get('ref')}"
    raise NoRedFuzz(f"no red {config['job']} job in {where}: `agent_tools ci` lists the red jobs")


def fetch_zip(gh: ci.Gh, run: dict, config: dict) -> tuple[zipfile.ZipFile, int]:
    listed = (gh.json(f"actions/runs/{int(run['id'])}/artifacts?per_page=100") or {}).get("artifacts") or []
    art = next((a for a in listed if a.get("name") == config["artifact"]), None)
    if art is None:
        raise FuzzError(f"run {run['id']} uploaded no {config['artifact']}: its {config['job']} job failed "
                        f"before a harness found anything; `agent_tools ci {run['id']} --errors` reads why")
    if art.get("expired"):
        raise FuzzError(f"{config['artifact']} of run {run['id']} has expired: rerun the job and ask again")
    size = int(art.get("size_in_bytes") or 0)
    if size > MAX_ZIP:
        raise FuzzError(f"{config['artifact']} is {size} bytes, past the {MAX_ZIP} the tool reads: "
                        f"`gh run download {run['id']} -n {config['artifact']}` takes it")
    data = gh.get(f"actions/artifacts/{int(art['id'])}/zip") or b""
    try:
        return zipfile.ZipFile(io.BytesIO(data)), size
    except zipfile.BadZipFile:
        raise FuzzError(f"{config['artifact']} of run {run['id']} is not a zip file") from None


def _member(zf: zipfile.ZipFile, directory: str, name: str, limit: int) -> bytes | None:
    info = next((i for i in zf.infolist() if i.filename in (f"{directory}/{name}", name)), None)
    if info is None or info.is_dir() or info.file_size > limit * 8:
        return None
    return zf.read(info)[-limit:]


def _harnesses(zf: zipfile.ZipFile, config: dict) -> dict[str, Found]:
    """Each failed harness: those the failed file names and those with a unit, in that order."""
    out: dict[str, Found] = {}
    failed = _member(zf, config["log_dir"], config["failed_file"], 4096) or b""
    for name in failed.decode("utf-8", "replace").split():
        if _HARNESS.fullmatch(name):
            out.setdefault(name, Found(name))
    for info in zf.infolist():
        base = info.filename.rsplit("/", 1)[-1]
        m = _UNIT.match(base)
        if m is None or info.is_dir() or info.file_size > MAX_UNIT:
            continue
        found = out.setdefault(m["harness"], Found(m["harness"]))
        if not found.unit:
            data = zf.read(info)
            found.kind, found.unit, found.size, found.head = m["kind"], base, len(data), data[:HEX_BYTES]
    return out


def read_crashes(zf: zipfile.ZipFile, config: dict, only: str | None) -> list[Found]:
    founds = _harnesses(zf, config)
    if only is not None and only not in founds:
        raise FuzzError(f"{only} did not fail in this run: the failed harnesses are {', '.join(founds) or 'none'}")
    for found in founds.values():
        raw = _member(zf, config["log_dir"], f"{found.harness}.log", MAX_LOG)
        found.crash = fuzz_log.parse(clean_lines(raw.decode("utf-8", "replace"))) if raw else fuzz_log.Crash()
        named = _UNIT.match(found.crash.unit)
        data = _member(zf, config["unit_dir"], found.crash.unit, MAX_UNIT) if named and not found.unit else None
        if data is not None:
            found.kind, found.unit, found.size, found.head = named["kind"], found.crash.unit, len(data), data[:HEX_BYTES]
    return [founds[only]] + [f for n, f in founds.items() if n != only] if only else list(founds.values())


def save(zf: zipfile.ZipFile, config: dict, found: Found, folder: Path, log: bool) -> None:
    """Writes the harness's unit, and its log when asked, into the folder under names matched to a pattern."""
    folder.mkdir(parents=True, exist_ok=True)
    wanted = [(found.unit, config["unit_dir"], MAX_UNIT)]
    if log:
        wanted.append((f"{found.harness}.log", config["log_dir"], MAX_LOG))
    for name, directory, limit in wanted:
        data = _member(zf, directory, name, limit) if name else None
        if data is not None:
            (folder / name).write_bytes(data)
            if name == found.unit:
                found.saved = (folder / name).as_posix()


def collect(ghs: list[ci.Gh], tgt: ci.Target, config: dict, only: str | None,
            out: str | None) -> tuple[Report, list[str]]:
    if tgt.sha:
        raise ci.CiError("fuzz reads a pull request's crash: pass the pull request as N, #N or its URL, "
                         "or a workflow run of it as its id or URL")
    gh, pull, notes, by_run = ci.locate(ghs, tgt)
    run = red_fuzz_run(gh, pull, tgt.number if by_run else None, config)
    zf, size = fetch_zip(gh, run, config)
    founds = read_crashes(zf, config, only)
    folder = Path(out) if out else Path(tempfile.mkdtemp(prefix="fuzz-"))
    for i, found in enumerate(founds):
        save(zf, config, found, folder, log=i == 0)
    head = (pull.get("head") or {}).get("sha") or ""
    return Report(int(pull.get("number") or tgt.number), run, head, size, founds, folder.as_posix(),
                  config), notes


def repro(config: dict, found: Found) -> str:
    """The commands that rebuild the harness and run the saved unit on a Linux checkout of the run's commit; a Windows path is given as WSL's /mnt path."""
    steps = [x.format(harness=found.harness) for x in config["build"]]
    unit = _DRIVE.sub(lambda m: f"/mnt/{m[1].lower()}/", found.saved or found.unit)
    return " && ".join(steps + [config["run"].format(harness=found.harness, unit=unit)])


def _hex(found: Found) -> str:
    more = f" (+{found.size - len(found.head)} B)" if found.size > len(found.head) else ""
    return " ".join(f"{b:02x}" for b in found.head) + more


def _block(rep: Report, found: Found, frames: int) -> list[str]:
    crash = found.crash
    kind = f"{found.kind} {found.size} B" if found.unit else "no unit uploaded"
    out = [f"{found.harness}: {kind}" + (f", {found.unit.rsplit('-', 1)[-1][:12]}" if found.unit else "")]
    out.append(f"  {crash.kind or 'no sanitizer or libFuzzer verdict in its log'}")
    out.extend(f"  {x}" for x in crash.detail)
    if found.head:
        out.append(f"  hex: {_hex(found)}")
    out.extend(f"  {x}" for x in crash.frames[:frames])
    if found.unit:
        out.append(f"repro: {repro(rep.config, found)}")
    return out


def describe(rep: Report) -> list[str]:
    run = rep.run
    sha = (run.get("head_sha") or "")[:8]
    lead = (f"fuzz #{rep.number} run {run.get('id')} at {sha}"
            f"{'' if run.get('head_sha') == rep.head else ' (not the head)'}: {rep.config['job']} red, "
            f"{rep.config['artifact']} {rep.artifact_bytes // 1024} KB, saved {rep.folder}")
    if not rep.founds:
        return [lead, "no harness named a failure: the artifact holds no unit and no failed list"]
    for frames in range(fuzz_log.TOP_FRAMES, -1, -1):
        out = [lead] + _block(rep, rep.founds[0], frames)
        rest = rep.founds[1:]
        out.extend(f"also: {f.harness} {f.kind or 'failed'}: {_verdict(f)}" for f in rest[:ALSO])
        if len(rest) > ALSO:
            out.append(f"also: +{len(rest) - ALSO} more failed harnesses; --harness NAME reads one")
        if len("\n".join(out).encode("utf-8")) <= BYTES:
            return out
    return ["\n".join(out).encode("utf-8")[:BYTES - 12].decode("utf-8", "ignore") + " (cut)"]


def _verdict(found: Found) -> str:
    return (found.crash.kind or "no verdict in its log")[:70]


def as_json(rep: Report, digest: list[str]) -> dict:
    return {"pull": rep.number, "run": rep.run.get("id"), "head_sha": rep.run.get("head_sha"),
            "folder": rep.folder, "digest": digest,
            "harnesses": [{"harness": f.harness, "kind": f.kind, "unit": f.unit, "size": f.size,
                           "head_hex": f.head.hex(), "verdict": f.crash.kind, "detail": f.crash.detail,
                           "frames": f.crash.frames, "saved": f.saved} for f in rep.founds]}
