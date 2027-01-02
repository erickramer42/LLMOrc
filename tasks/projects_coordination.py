"""The coordination block of a project: the rule the plugin's hooks read (ADR-0138) and the parsing of its options."""

import re
from pathlib import Path
from typing import NamedTuple, Optional, Tuple

from tasks import coord_restart_config, projects_ask


def _error(text: str) -> Exception:
    from tasks.projects import ProjectError

    return ProjectError(text)


def _glob(pattern: str) -> re.Pattern:
    from tasks.projects import _glob as glob

    return glob(pattern)


def _texts(value, key: str, name: str) -> Tuple[str, ...]:
    from tasks.projects import _texts as texts

    return texts(value, key, name)

HELD_RE = r"(?i)^(?=.*(?:\bheld\b|\bhold\b|\[ready:)).*?\buntil\s+(v?\d+(?:\.\d+)+)\s+(?:is\s+)?tagged\b"
FOLLOWUP_RE = r"(?i)\bfollow-?ups?\b"
DATE_RE = r"\b(\d{4})-(\d{2})-(\d{2})\b"
RELEASE_RE = r"^#{1,6}\s+(?:[Rr]elease\s+|[Vv]ersion\s+)?(v?\d+\.\d+(?:\.\d+)*)\b"


class RoadmapKeys(NamedTuple):
    """How a notes file that is a markdown roadmap is read: the patterns of a line held until a version is tagged (group 1 the
    version), of a follow-up line or the heading of its section, of the date in a line (groups year, month, day, or month and
    day) and of a release section's heading (group 1 the version), and the days after which an untagged follow-up is named
    (None: never)."""
    stale_days: Optional[int] = None
    held_re: str = HELD_RE
    followup_re: str = FOLLOWUP_RE
    date_re: str = DATE_RE
    release_re: str = RELEASE_RE


class NotesFile(NamedTuple):
    """A file that holds the open work: its path in the state folder, its byte and line-length limits (None: the rule's
    own byte cap, no line limit), the folder, in the state folder, where lines that finished are archived, and, for a
    markdown roadmap, how its items are read (None: the file is notes, not a roadmap)."""
    path: str
    max_bytes: Optional[int] = None
    max_line_chars: Optional[int] = None
    archive: str = "archive"
    roadmap: Optional[RoadmapKeys] = None


class CoordinationRule(NamedTuple):
    """What the plugin's coordination hooks read (ADR-0138): lanes are named
    lane_prefix and a number, the coordinator is never gated, state_dir holds
    the board file whose rows say which lane is cleared (status_column names
    the table column that says it, else the row's words do), allowed lists
    the globs of the files kept in state_dir with max_lines, max_bytes and
    file_bytes capping them, deny_file is the project's list of denied
    commands and paths, role_env and role_value name the environment variable
    that marks the coordinator's session, and replaces lists regular
    expressions of a project's own hook commands that an install removes.
    The text half reads report_lines, landing ("lane": the lane lands on the
    coordinator's word; "coordinator": the lane ends merge-ready and the
    coordinator queues the merge; "merge_ready": the lane opens the pull
    request, arms auto-merge on one that is not a safety pull request and
    fixes its own reds, holds and conflicts), scratch_dir (the one folder
    where drafts may live, else none; scratch_command and scratch_env name
    instead a command run in the repository at install, or an environment
    variable read then, that gives the folder), safety_globs and
    safety_label (what marks a safety pull request: a changed file matching
    a glob, or the label) and explain_in_full (an asked-for explanation is
    not cut short), coordinator_hand_check (the coordinator hand-checks every
    diff before it lands, so pr-watch arms and merges an approved pull request
    only at a head with a hand check recorded or a hosted hand read that counts
    as one) and coordinator_arms_non_safety (under merge_ready,
    the coordinator arms auto-merge on approved non-safety pull requests in
    its sweep and the lane does not) and premise_after (the failures of one
    check on one branch before the premise hook speaks, ADR-0151), fold_parts (the
    most parts a start's Fold: line names), start_silent
    (a start and a helper's brief carry the silent-terminal rule) and start_model
    (a start names its model and effort; ADR-0159) and context_warn (the turn
    counts at which a session, hook or dispatch job, gets one line to split its task) and restart (the coordinator's
    save and restart past its context size, ADR-0206; None, the default, runs none of it)."""
    lane_prefix: str
    coordinator: str
    state_dir: Path
    board_file: str = "coordination.md"
    allowed: Tuple[str, ...] = ("coordination.md",)
    max_lines: Tuple[Tuple[str, int], ...] = (("coordination.md", 40),)
    max_bytes: int = 1_000_000
    file_bytes: Tuple[Tuple[str, int], ...] = ()
    status_column: Optional[str] = None
    deny_file: Optional[Path] = None
    role_env: Optional[str] = None
    role_value: Optional[str] = None
    replaces: Tuple[str, ...] = ()
    report_lines: int = 6
    landing: str = "lane"
    scratch_dir: Optional[str] = None
    explain_in_full: bool = False
    scratch_command: Optional[str] = None
    scratch_env: Optional[str] = None
    safety_globs: Tuple[str, ...] = ()
    safety_label: Optional[str] = None
    coordinator_hand_check: bool = False
    coordinator_arms_non_safety: bool = False
    premise_after: int = 3
    fold_parts: int = 3
    start_silent: bool = True
    start_model: bool = False
    clients: Tuple[str, ...] = ()
    ask_first_to: Optional[str] = None
    ask_first: Tuple[str, ...] = ()
    context_warn: Tuple[int, ...] = (150, 300)
    restart: Optional[coord_restart_config.RestartConfig] = None
    notes: Tuple[NotesFile, ...] = ()
    line_chars: Tuple[Tuple[str, int], ...] = ()
    archive: str = "archive"

    def notes_files(self) -> Tuple[NotesFile, ...]:
        """The files that hold the open work: coordination.notes, else the board with its own limits."""
        return self.notes or (NotesFile(self.board_file, self.byte_cap(self.board_file), self.char_cap(self.board_file),
                                        self.archive),)

    def kept(self) -> Tuple[str, ...]:
        """The globs the state folder holds besides `allowed`: each notes file and each archive folder's Markdown files."""
        return tuple(dict.fromkeys([*(n.path for n in self.notes), *(f"{n.archive}/*.md" for n in self.notes_files())]))

    def allows(self, rel: str) -> bool:
        return any(_glob(a).fullmatch(rel) for a in (*self.allowed, *self.kept()))

    def holds(self, parts: Tuple[str, ...]) -> bool:
        """Whether an allowed glob can match a file inside the folder named by parts."""
        for pattern in (*self.allowed, *self.kept()):
            segs = pattern.split("/")
            if "**" not in segs and len(segs) <= len(parts):
                continue
            for seg, part in zip(segs, parts):
                if seg == "**":
                    return True
                if not _glob(seg).fullmatch(part):
                    break
            else:
                return True
        return False

    def line_cap(self, rel: str) -> Optional[int]:
        return dict(self.max_lines).get(rel)

    def byte_cap(self, rel: str) -> int:
        own = next((n.max_bytes for n in self.notes if n.path == rel and n.max_bytes), None)
        return own or dict(self.file_bytes).get(rel, self.max_bytes)

    def char_cap(self, rel: str) -> Optional[int]:
        """The longest line a file may have: its notes entry's max_line_chars, else the board's for that file, else none."""
        own = next((n.max_line_chars for n in self.notes if n.path == rel and n.max_line_chars), None)
        return own or dict(self.line_chars).get(rel)


def _board_names(value, board_file: str, name: str) -> Tuple[str, ...]:
    why = (f"project {name!r}: coordination.board.allowed takes a list of globs of the files kept in the "
           "state folder (* within a folder, ** across folders, no leading / or ..) and must list "
           f"board.file ({board_file!r}) because the start gate reads it")
    if not isinstance(value, list) or not all(
            isinstance(n, str) and n and "\\" not in n and not n.startswith("/") and not n.endswith("/")
            and ".." not in n.split("/") for n in value) or board_file not in value:
        raise _error(why)
    return tuple(dict.fromkeys(value))


def _sizes(value, key: str, allowed: Tuple[str, ...], name: str) -> Tuple[Tuple[str, int], ...]:
    if not isinstance(value, dict) or any(
            not isinstance(k, str) or not any(_glob(a).fullmatch(k) for a in allowed)
            or isinstance(v, bool) or not isinstance(v, int) or v < 1 for k, v in value.items()):
        raise _error(f"project {name!r}: coordination.board.{key} maps a file the board.allowed "
                           "globs match to a whole number, 1 or more")
    return tuple(value.items())


def _folder(value, key: str, name: str) -> str:
    """A folder inside the state folder: plain names joined by /, no leading or trailing /, no .. and no backslash or colon (a
    drive path such as X:/a leaves the state folder)."""
    if (not isinstance(value, str) or not value or "\\" in value or ":" in value or value.startswith("/") or value.endswith("/")
            or ".." in value.split("/") or "." in value.split("/")):
        raise _error(f"project {name!r}: coordination.{key} takes a folder inside the state folder, written with / "
                     "and no .. (for example \"archive\")")
    return value


def _roadmap_keys(value, name: str) -> Optional[RoadmapKeys]:
    """coordination.notes.roadmap: true (the defaults) or an object of RoadmapKeys' keys, each optional; false or left out: not a roadmap."""
    if value is None or value is False:
        return None
    fields = RoadmapKeys._fields
    if value is True:
        value = {}
    if not isinstance(value, dict) or set(value) - set(fields):
        raise _error(f"project {name!r}: coordination.notes.roadmap takes true or an object with {', '.join(fields)}, each optional")
    days = value.get("stale_days")
    if days is not None and (isinstance(days, bool) or not isinstance(days, int) or days < 1):
        raise _error(f"project {name!r}: coordination.notes.roadmap.stale_days takes a whole number of days, 1 or more")
    groups = {"held_re": 1, "followup_re": 0, "date_re": 2, "release_re": 1}
    for key, need in groups.items():
        text = value.get(key, getattr(RoadmapKeys(), key))
        try:
            ok = isinstance(text, str) and re.compile(text).groups >= need
        except re.error:
            ok = False
        if not ok:
            raise _error(f"project {name!r}: coordination.notes.roadmap.{key} takes a regular expression"
                         + (f" with at least {need} group{'s' * (need > 1)}" if need else ""))
    return RoadmapKeys(**value)


def _notes(value, name: str) -> Tuple[NotesFile, ...]:
    """coordination.notes: one object or a list of them, each {path, max_bytes, max_line_chars, archive, roadmap}; path is the
    file's place in the state folder (ending .md) and the only required key."""
    keys = ("path", "max_bytes", "max_line_chars", "archive", "roadmap")
    entries = [] if value is None else value if isinstance(value, list) else [value]
    if value is not None and not entries:
        raise _error(f"project {name!r}: coordination.notes takes an object or a non-empty list of objects with {', '.join(keys)}; "
                     "leave it out and the board holds the open work")
    out = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - set(keys) or "path" not in entry:
            raise _error(f"project {name!r}: coordination.notes takes objects with path and optional {', '.join(keys[1:])}")
        path = _folder(entry["path"], "notes.path", name)
        if not path.endswith(".md"):
            raise _error(f"project {name!r}: coordination.notes.path takes a file in the state folder, ending .md")
        limits = {}
        for key in keys[1:3]:
            got = entry.get(key)
            if got is not None and (isinstance(got, bool) or not isinstance(got, int) or got < 1):
                raise _error(f"project {name!r}: coordination.notes.{key} takes a whole number, 1 or more")
            limits[key] = got
        out.append(NotesFile(path, **limits, archive=_folder(entry.get("archive", "archive"), "notes.archive", name),
                             roadmap=_roadmap_keys(entry.get("roadmap"), name)))
    if len({n.path for n in out}) != len(out):
        raise _error(f"project {name!r}: coordination.notes names a path twice")
    return tuple(out)


def _board_limits(board, name: str) -> dict:
    keys = ("file", "allowed", "status_column", "max_lines", "max_bytes", "file_bytes", "max_line_chars", "archive")
    if not isinstance(board, dict) or set(board) - set(keys):
        raise _error(f"project {name!r}: coordination.board takes {', '.join(keys)}, each optional")
    file = board.get("file", "coordination.md")
    if not isinstance(file, str) or not file.endswith(".md") or "/" in file or "\\" in file:
        raise _error(f"project {name!r}: coordination.board.file takes the board's file name in "
                           "the state folder, ending .md")
    allowed = _board_names(board.get("allowed", [file]), file, name)
    column = board.get("status_column")
    if column is not None and (not isinstance(column, str) or not column.strip()):
        raise _error(f"project {name!r}: coordination.board.status_column takes the board table's "
                           "header name for the column that says cleared")
    size = board.get("max_bytes", 1_000_000)
    if isinstance(size, bool) or not isinstance(size, int) or size < 1:
        raise _error(f"project {name!r}: coordination.board.max_bytes takes a whole number, 1 or more")
    return {"board_file": file, "allowed": allowed, "status_column": column and column.strip(),
            "max_lines": _sizes(board.get("max_lines", {file: 40}), "max_lines", allowed, name),
            "max_bytes": size, "file_bytes": _sizes(board.get("file_bytes", {}), "file_bytes", allowed, name),
            "line_chars": _sizes(board.get("max_line_chars", {}), "max_line_chars", allowed, name),
            "archive": _folder(board.get("archive", "archive"), "board.archive", name)}


def _role(entry: dict, coordinator: str, name: str) -> dict:
    env, value = entry.get("role_env"), entry.get("role_value", coordinator)
    if env is None and "role_value" not in entry:
        return {}
    if not isinstance(env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env) \
            or not isinstance(value, str) or not value:
        raise _error(f"project {name!r}: coordination.role_env takes the name of an environment "
                           "variable and role_value the text it holds in the coordinator's session "
                           "(default: coordinator); role_value needs role_env")
    return {"role_env": env, "role_value": value}


def _replaces(value, name: str) -> Tuple[str, ...]:
    out = _texts(value, "coordination.replaces", name)
    for pattern in out:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise _error(f"project {name!r}: coordination.replaces entry {pattern!r} is not a "
                               f"regular expression ({exc}); it matches a hook command to remove") from None
    return out


def _coordination_rule(entry, name: str, base: Path) -> Optional[CoordinationRule]:
    if entry is None:
        return None
    keys = ("lane_prefix", "coordinator", "state_dir", "board", "deny_file", "role_env", "role_value", "replaces",
            "report_lines", "landing", "scratch_dir", "explain_in_full", "safety_globs", "safety_label",
            "coordinator_hand_check", "coordinator_arms_non_safety", "premise_after", "fold_parts", "start_silent", "start_model", "clients", "ask_first", "context_warn", "restart", "notes")
    if not isinstance(entry, dict) or set(entry) - set(keys) or not {"lane_prefix", "coordinator", "state_dir"} <= set(entry):
        raise _error(f"project {name!r}: coordination takes lane_prefix, coordinator and state_dir, "
                           "and optional board, deny_file, role_env, role_value, replaces, report_lines, landing, "
                           "scratch_dir, explain_in_full, safety_globs, safety_label, coordinator_hand_check, "
                           "coordinator_arms_non_safety, premise_after, fold_parts, start_silent, start_model, clients, ask_first, context_warn, restart and notes")
    clients = entry.get("clients", [])
    if not isinstance(clients, list) or not all(isinstance(c, str) and c for c in clients):
        raise _error(f"project {name!r}: coordination.clients takes a list of client names, for example [\"mcp-json\"]; "
                           "the coordinator and lane skills are written only into those clients' skill folders (default: every client's)")
    after = entry.get("premise_after", 3)
    if isinstance(after, bool) or not isinstance(after, int) or after < 2:
        raise _error(f"project {name!r}: coordination.premise_after takes a whole number, 2 or more, "
                           "the failures of one check on one branch before the premise hook speaks (default 3)")
    parts = entry.get("fold_parts", 3)
    if isinstance(parts, bool) or not isinstance(parts, int) or parts < 1:
        raise _error(f"project {name!r}: coordination.fold_parts takes a whole number, 1 or more, "
                     "the most parts a start's Fold: line names (default 3)")
    lines = entry.get("report_lines", 6)
    if isinstance(lines, bool) or not isinstance(lines, int) or lines < 1:
        raise _error(f"project {name!r}: coordination.report_lines takes a whole number, 1 or more, "
                           "the most lines a lane's report to the coordinator has (default 6)")
    warn = entry.get("context_warn", [150, 300])
    if (not isinstance(warn, list) or not all(isinstance(w, int) and not isinstance(w, bool) and w >= 1 for w in warn)
            or warn != sorted(set(warn))):
        raise _error(f"project {name!r}: coordination.context_warn takes a list of turn counts, whole numbers 1 or more, "
                     "rising, at which a session is told to split its task; [] turns the warning off (default [150, 300])")
    texts = _coordination_text_options(entry, name)
    prefix, coordinator = entry["lane_prefix"], entry["coordinator"]
    if not isinstance(prefix, str) or not re.fullmatch(r"[a-z]+", prefix):
        raise _error(f"project {name!r}: coordination.lane_prefix takes lower-case letters, "
                           "\"lane\" for lanes named lane1, lane2")
    if not isinstance(coordinator, str) or not re.fullmatch(prefix + r"\d*", coordinator):
        raise _error(f"project {name!r}: coordination.coordinator takes the coordinator's lane "
                           f"name, {prefix!r} and an optional number, for example \"{prefix}1\"")
    for key in ("state_dir", "deny_file"):
        value = entry.get(key, "x")
        if not isinstance(value, str) or not value.strip():
            raise _error(f"project {name!r}: coordination.{key} takes a path, relative to the "
                               "projects file or absolute")
    deny = entry.get("deny_file")
    return CoordinationRule(prefix, coordinator, (base / Path(entry["state_dir"]).expanduser()).resolve(),
                            **_board_limits(entry.get("board", {}), name),
                            deny_file=(base / Path(deny).expanduser()).resolve() if deny else None,
                            replaces=_replaces(entry.get("replaces", []), name), report_lines=lines, premise_after=after, fold_parts=parts, clients=tuple(dict.fromkeys(clients)), context_warn=tuple(warn),
                            restart=coord_restart_config.parse(entry.get("restart"), name), notes=_notes(entry.get("notes"), name), **texts, **projects_ask.parse(entry, name),
                            **_role(entry, coordinator, name))


def _coordination_text_options(entry: dict, name: str) -> dict:
    landing, scratch, full = entry.get("landing", "lane"), entry.get("scratch_dir"), entry.get("explain_in_full", False)
    if landing not in ("lane", "coordinator", "merge_ready"):
        raise _error(f"project {name!r}: coordination.landing takes \"lane\" (the lane lands on the "
                           "coordinator's word), \"coordinator\" (the lane ends merge-ready) or \"merge_ready\" "
                           "(the lane opens the pull request and arms auto-merge on a non-safety one)")
    if not isinstance(full, bool):
        raise _error(f"project {name!r}: coordination.explain_in_full takes true or false")
    return {"landing": landing, "explain_in_full": full, **_scratch_option(scratch, name), **_safety_options(entry, name),
            **_coordinator_knobs(entry, landing, name)}


def _coordinator_knobs(entry: dict, landing: str, name: str) -> dict:
    out = {}
    for key, default in (("coordinator_hand_check", False), ("coordinator_arms_non_safety", False),
                         ("start_silent", True), ("start_model", False)):
        value = entry.get(key, default)
        if not isinstance(value, bool):
            raise _error(f"project {name!r}: coordination.{key} takes true or false")
        out[key] = value
    if out["coordinator_arms_non_safety"] and landing != "merge_ready":
        raise _error(f"project {name!r}: coordination.coordinator_arms_non_safety takes true only with "
                           "landing \"merge_ready\"; set landing to \"merge_ready\" or leave the knob out")
    return out


def _scratch_option(scratch, name: str) -> dict:
    why = (f"project {name!r}: coordination.scratch_dir takes the one folder where drafts may live, "
           "{\"command\": \"<shell command run in the repository at install, whose last output line is the "
           "folder>\"} or {\"env\": \"<variable read at install>\"}, or is left out for none")
    if scratch is None:
        return {}
    if isinstance(scratch, dict):
        kind, value = next(iter(scratch.items())) if len(scratch) == 1 else (None, None)
        if kind not in ("command", "env") or not isinstance(value, str) or not value.strip():
            raise _error(why)
        return {"scratch_command" if kind == "command" else "scratch_env": value.strip()}
    if not isinstance(scratch, str) or not scratch.strip():
        raise _error(why)
    return {"scratch_dir": scratch}


def _safety_options(entry: dict, name: str) -> dict:
    globs, label = entry.get("safety_globs", []), entry.get("safety_label")
    if not isinstance(globs, list) or not all(isinstance(g, str) and g.strip() for g in globs):
        raise _error(f"project {name!r}: coordination.safety_globs takes a list of globs, each a path "
                           "pattern that marks a pull request touching it as a safety pull request")
    if label is not None and (not isinstance(label, str) or not label.strip()):
        raise _error(f"project {name!r}: coordination.safety_label takes the pull request label that "
                           "marks a safety pull request, or is left out")
    return {"safety_globs": tuple(globs), "safety_label": label}
