"""The task board's worker tools (ADR-0006): list open tasks, claim one,
send its answer, and list the rules that cover a project's paths.
Submitters use the CLI (python -m tasks); the board and its checks are the
core's tasks package, which never imports mcp. Each call runs under the
board code on disk (board_code.BoardCode).
"""

import re
import uuid
from typing import Any, Literal

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field

from llmorch.adjudication import MAX_REPRO_COMMAND, MAX_REPRO_CWD
from mcp_server.board_code import BoardCode
from mcp_server.guard import (
    STDIO_CALLER,
    STDIO_WORKER,
    current_admin,
    current_caller,
    current_transport,
    note_audit,
)
from tasks import stop_writes as switch
from tasks.kinds import EARLIER_VERDICTS, MAX_FINDINGS, MAX_NOTE, MAX_TEXT, SEVERITIES, VERDICTS

MAX_PATHS = 500
NAMED = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
WORKER_NAME = re.compile(rf"(?:{STDIO_CALLER}-)?([A-Za-z0-9][A-Za-z0-9._-]{{0,39}})")

READS = ToolAnnotations(read_only_hint=True, destructive_hint=False,
                        idempotent_hint=True, open_world_hint=False)
NAMES = ToolAnnotations(read_only_hint=True, destructive_hint=False,
                        idempotent_hint=False, open_world_hint=False)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=False,
                         idempotent_hint=False, open_world_hint=False)


class Repro(BaseModel):
    """A blocker's command, which fails at the task's commit because of the defect."""
    command: str = Field(max_length=MAX_REPRO_COMMAND,
                         description="one command, one line, that fails at the task's commit "
                                     "because of the defect")
    cwd: str = Field("", max_length=MAX_REPRO_CWD,
                     description="optional: the folder to run it in, relative to the repository "
                                 "root")


class AnswerItem(BaseModel):
    """One item of an answer: a second_read item gives a verdict and a
    reason, a large_diff_read item a severity and a claim, and an earlier
    finding's item its index as earlier, a verdict and a reason."""
    finding: int | None = Field(None, ge=0,
                                description="second_read: the finding's index; "
                                            "large_diff_read: your own number for the finding; "
                                            "none on an earlier finding's item")
    earlier: int | None = Field(None, ge=0,
                                description="an earlier finding's item: the earlier finding's "
                                            "index")
    verdict: Literal[tuple(dict.fromkeys(VERDICTS + EARLIER_VERDICTS)) + ("",)] = Field(
        "", description="second_read: supported, refuted or unclear; an earlier finding's "
                        "item: fixed, refuted or stands")
    severity: Literal[SEVERITIES + ("",)] = Field(
        "", description="large_diff_read: blocker or concern")
    file: str = Field("", max_length=1000, description="the listed path the quote is from")
    quote: str = Field("", max_length=MAX_TEXT,
                       description="code copied exactly from that file, whole lines")
    reason: str = Field("", max_length=MAX_TEXT,
                        description="second_read or an earlier finding's item: one plain "
                                    "sentence on what the quote shows, "
                                    "no hedge words; for an unclear item, what the listed "
                                    "files leave open")
    claim: str = Field("", max_length=MAX_TEXT,
                       description="large_diff_read: one plain sentence on what is wrong and "
                                   "what the quote shows; a blocker's has no hedge words")
    cause_file: str = Field("", max_length=1000,
                            description="large_diff_read, a blocker: the listed path of the "
                                        "changed file the cause is from")
    cause: str = Field("", max_length=MAX_TEXT,
                       description="large_diff_read, a blocker: the code that makes the quoted "
                                   "line wrong, copied exactly from that file, whole lines")
    repro: Repro | None = Field(None, description="large_diff_read, a blocker, optional: one "
                                                  "command that fails at the task's commit "
                                                  "because of the defect")


def _worker(name: str) -> str:
    """The worker a call acts as: over stdio, stdio-<name> or else this
    server process's own name; over HTTP, the token's id (ADR-0029). A
    name already starting stdio- is taken as given (ADR-0030)."""
    name = name.strip()
    if current_transport.get() != STDIO_CALLER:
        if name:
            _refuse_http()
        return current_caller.get()
    named = WORKER_NAME.fullmatch(name)
    if name and not named:
        raise ToolError("worker is 1 to 40 letters, digits, '.', '_' or '-', starting with "
                        "a letter or digit")
    worker = f"{STDIO_CALLER}-{named[1]}" if name else STDIO_WORKER
    note_audit(worker=worker)
    return worker


def _refuse_http():
    raise ToolError("worker is for local (stdio) clients; over HTTP you work as "
                    "your token's id")


async def _run(code: BoardCode, step):
    """step(loaded) in a worker thread, under the board code as on disk."""
    def call():
        loaded = code.current()
        try:
            return step(loaded)
        except (loaded.board_module.TaskError, loaded.projects_module.ProjectError) as exc:
            raise ToolError(str(exc)) from None
        except Exception as exc:  # noqa: BLE001
            # trap: the client sees only "Error executing tool"; the audit row keeps what raised
            note_audit(exception=f"{type(exc).__name__}: {str(exc)[:200]}")
            raise
    return await anyio.to_thread.run_sync(call)


def register(server: MCPServer, code: BoardCode) -> None:
    _register_board_tools(server, code)
    _register_support_tools(server, code)


def _register_board_tools(server: MCPServer, code: BoardCode) -> None:
    """list_tasks, claim_task and submit_result."""

    @server.tool(annotations=READS)
    async def list_tasks(state: str = "open", limit: int = 20, claimable_by: str = "",
                         finished_since: str = "", poster: str = "",
                         worker: str = "") -> dict[str, Any]:
        """Tasks on the board, newest first; the tasks you may claim come pull
        request reads and tasks posted 4 hours ago or more first, then the
        rest, each oldest first: id, kind, project, commit, state
        (open, claimed, done, failed or withdrawn), poster, the worker
        patterns a held task is held for, a paired task's side, and a part
        of a split read (2 of 5 of its read's id). Claim an open one with
        claim_task. Only the tasks you may claim are listed;
        claimable_by names another worker to list the tasks that worker may
        claim. finished_since (UTC, YYYY-MM-DDTHH:MM:SSZ) lists instead the
        tasks done, failed or withdrawn at or after it, each with its
        finished_utc, whoever may claim them; state is then ignored. poster
        keeps only the tasks whose poster matches it (a shell glob). worker
        is the name you claim under, as claim_task says."""
        since = finished_since.strip() or None
        me = _worker(worker)
        worker = claimable_by.strip() or (None if since else me)
        limit = max(1, min(int(limit), 200))
        rows = await _run(code, lambda b: b.board.list(
            None if since else state or None, limit, worker, since, poster.strip() or None))
        return {"tasks": rows}

    @server.tool(annotations=WRITES)
    async def claim_task(task_id: str, worker: str = "") -> dict[str, Any]:
        """Claim a task and get everything it needs in one result: its
        instructions, the findings or the diff, and the files with the path to
        read each from. Calling it again for a task you hold returns the same
        task, with any items sent back for a retry. Then answer with
        submit_result. You hold one claim at a time: answer it before
        claiming another. A claim with no answer within its lease (the
        project's claim_minutes, 60 by default, or its worker_claim_minutes
        for you) ends and the task reopens; a pull request read reopened so
        may go to the project's worker pool. A pull request read whose diff
        passes the project's size line for you splits at your claim into
        parts of a few files each, each a task held for the workers the
        split rule names: you get part 1, and the next part lists first
        once you answer. Claiming the split read again gives the part you
        hold, else its next open part, also when another worker split it.
        Parts left with no claim or answer for the splitter's lease go to
        the pool. A
        local client works as this server's own name (stdio-<id>, new each
        time the server starts) or, given worker, as stdio-<worker>: pass
        the same worker to list_tasks, claim_task and submit_result, since
        a claim is held by its name."""
        caller = _worker(worker)
        return await _run(code, lambda b: b.board.claim(task_id, caller))

    @server.tool(annotations=WRITES)
    async def submit_result(task_id: str, items: list[AnswerItem],
                            note: str = "", worker: str = "") -> dict[str, Any]:
        """Send the answer to a task you claimed, as its instructions say:
        one item per finding. Each quote is checked against the file it
        names; a failing item comes back once with the reason (status retry:
        resend those items only), then is reported as unverified. A
        large_diff_read answer carries a note naming each changed file read;
        with nothing found it is no items and the note. An answer after the
        claim expired (its lease since the claim or your last answer) is
        refused. An answer sent to a split read goes to the part you hold.
        worker is the one you claimed with."""
        if len(items) > MAX_FINDINGS:
            raise ToolError(f"{len(items)} items, over the {MAX_FINDINGS} limit")
        if len(note) > MAX_NOTE:
            raise ToolError(f"the note is over {MAX_NOTE} characters")
        caller, sent = _worker(worker), [_fields(i) for i in items]
        return await _run(code, lambda b: b.board.submit_result(task_id, caller, sent, note))


def _register_support_tools(server: MCPServer, code: BoardCode) -> None:
    """stop_writes, new_worker_name and rules_for_paths."""

    @server.tool(annotations=WRITES)
    async def stop_writes(mode: Literal["on", "off", "status"] = "status", project: str = "",
                          reason: str = "") -> dict[str, Any]:
        """Stop every outward write of this server's tools (reviews posted to GitHub,
        pushes, labels, the keeper's typing, session messages) or allow them again;
        reads keep running. mode on stops all writes, or one project's when project
        is given; off allows them again and needs an admin token; status lists the
        switches set. reason is kept with the switch."""
        if mode == "off" and not current_admin.get():
            raise ToolError("stop_writes off needs an admin token")
        project = project.strip() or None
        if project is not None and not NAMED.fullmatch(project):
            raise ToolError("project is a project name")

        def step(b):
            root = b.board.dir.parent
            if mode == "status":
                return {"switches": switch.status(root)}
            return {"result": switch.set_switch(mode == "on", project, reason.strip()[:200], root)}
        return await _run(code, step)

    @server.tool(annotations=NAMES)
    async def new_worker_name() -> dict[str, str]:
        """A new worker name for a local client, unique to this call. Call it
        once at the start of your work and pass the worker it returns,
        unchanged, as worker on every list_tasks, claim_task and
        submit_result call after it."""
        if current_transport.get() != STDIO_CALLER:
            _refuse_http()
        worker = f"{STDIO_CALLER}-{uuid.uuid4().hex[:16]}"
        note_audit(worker=worker)
        return {"worker": worker}

    @server.tool(annotations=READS)
    async def rules_for_paths(project: str, paths: list[str]) -> dict[str, Any]:
        """The project's rule files whose paths: globs match any of the given
        paths (relative to the project's root), each with the paths it
        matched and the path to read it from, and the paths no rule covers.
        Read the rules before changing those files."""
        if len(paths) > MAX_PATHS:
            raise ToolError(f"{len(paths)} paths, over the {MAX_PATHS} limit")
        return await _run(code, lambda b: b.projects_module.rules_for_paths(
            project, paths, code.projects_file))


def _fields(item: AnswerItem) -> dict:
    """The item without its empty fields, so the record keeps each kind's own shape."""
    return {k: v for k, v in item.model_dump().items() if v != "" and v is not None}
