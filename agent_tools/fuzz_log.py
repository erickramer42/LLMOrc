"""A libFuzzer log's crash: the sanitizer's verdict and the symbolized stack's frames in the harness's own code; pure."""

import re
from dataclasses import dataclass, field

from agent_tools.logtext import shorten

TOP_FRAMES = 5
_ERROR = re.compile(r"^==\d+== ?ERROR: (?P<msg>.*)$")
_SUMMARY = re.compile(r"^SUMMARY: (?P<msg>.*)$")
_RUNTIME_ERROR = re.compile(r"^(?P<where>\S+): runtime error: (?P<msg>.*)$")
_ACCESS = re.compile(r"^(?:READ|WRITE) of size \d+ at \S+")
_FRAME = re.compile(r"^\s*#\d+ 0x[0-9a-f]+(?: in)?\s*(?P<rest>.*)$")
_UNIT = re.compile(r"Test unit written to (?P<path>\S+)")
_BUILD_ID = re.compile(r" \(BuildId: [0-9a-f]+\)")
_MODULE = re.compile(r"(?:^| )\((?P<module>[^()\s]*)\+0x[0-9a-f]+\)$")
_SOURCE = re.compile(r"^(?P<fn>.*?) (?P<loc>\S+\.\w+(?::\d+){0,2})$")
_WORKSPACE = re.compile(r"/home/runner/work/[^/]+/[^/]+/")
_ANONYMOUS = "(anonymous namespace)::"
_RUNTIME_FN = re.compile(r"^(?:fuzzer::|__sanitizer|__asan|__ubsan|__interceptor|__lsan|__msan|__tsan)")
_SYSTEM_MODULE = re.compile(r"^/(?:usr/)?lib")
_LIBC_SOURCE = re.compile(r"(?:^| )(?:\.\./)?(?:nptl|signal|stdlib|sysdeps|csu|string|libio|misc|malloc|elf)/\S+$")
_ENTRY = "LLVMFuzzerTestOneInput"


@dataclass
class Crash:
    kind: str = ""
    detail: list[str] = field(default_factory=list)
    frames: list[str] = field(default_factory=list)
    unit: str = ""

    @property
    def found(self) -> bool:
        return bool(self.kind or self.frames)


def _tidy(text: str) -> str:
    return _WORKSPACE.sub("", _BUILD_ID.sub("", text)).replace(_ANONYMOUS, "").strip()


def _frame(rest: str) -> tuple[str, bool]:
    """A frame's function and place, and whether it is the sanitizer's, libFuzzer's or the system's."""
    rest = _BUILD_ID.sub("", rest or "")
    module = _MODULE.search(rest)
    if module:
        name = _tidy(rest[:module.start()])
        runtime = bool(_RUNTIME_FN.match(name)) or not name or bool(_SYSTEM_MODULE.match(module["module"]))
        return f"{name} ({module['module'].rsplit('/', 1)[-1]})".strip(), runtime
    source = _SOURCE.match(rest)
    name, loc = (source["fn"], _tidy(source["loc"])) if source else (rest, "")
    return _tidy(f"{name} {loc}"), bool(_RUNTIME_FN.match(_tidy(name)) or _LIBC_SOURCE.search(loc)) or not name


def _top(lines: list[str], start: int) -> list[str]:
    """The harness's own frames of the stack at start: those after the sanitizer, libFuzzer and libc
    frames that open it, up to libFuzzer's own caller frames."""
    out, seen = [], False
    for line in lines[start:]:
        match = _FRAME.match(line)
        if not match:
            if seen:
                break
            continue
        seen = True
        text, runtime = _frame(match["rest"])
        if runtime and not out:
            continue
        if runtime or len(out) == TOP_FRAMES:
            break
        out.append(shorten(text, 110))
        if text.startswith(_ENTRY):
            break
    return out


def parse(lines: list[str]) -> Crash:
    """The first crash in a harness's log; empty when it holds no sanitizer or libFuzzer verdict."""
    anchor = next((i for i, x in enumerate(lines) if _ERROR.match(x)), None)
    if anchor is None:
        anchor = next((i for i, x in enumerate(lines) if _RUNTIME_ERROR.match(x)), None)
    crash = Crash()
    units = [m["path"] for m in map(_UNIT.search, lines) if m]
    crash.unit = units[-1].rsplit("/", 1)[-1] if units else ""
    if anchor is None:
        summary = next((_SUMMARY.match(x) for x in lines if _SUMMARY.match(x)), None)
        crash.kind = shorten(_tidy(summary["msg"]), 150) if summary else ""
        return crash
    window = lines[anchor:anchor + 400]
    summary = next((_SUMMARY.match(x) for x in window if _SUMMARY.match(x)), None)
    error = _ERROR.match(window[0]) or _RUNTIME_ERROR.match(window[0])
    crash.kind = shorten(_tidy(summary["msg"] if summary else error["msg"]), 150)
    runtime = _RUNTIME_ERROR.match(window[0])
    if runtime:
        crash.detail.append(shorten(f"runtime error: {_tidy(runtime['msg'])}", 130))
    access = next((x for x in window[1:4] if _ACCESS.match(x)), None)
    if access:
        crash.detail.append(shorten(access.strip(), 100))
    crash.frames = _top(window, 1)
    return crash
