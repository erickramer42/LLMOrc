"""The task board's worker tools (ADR-0006): list open tasks, claim one,
send its answer, and list the rules that cover a project's paths.
Submitters use the CLI (python -m tasks); the board and its checks are the
core's tasks package, which never imports mcp. Each call runs under the
board code on disk (board_code.BoardCode).
"""

from typing import Any, Literal

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field

from mcp_server.board_code import BoardCode
from mcp_server.guard import current_caller
from tasks.kinds import MAX_FINDINGS, MAX_NOTE, MAX_TEXT, SEVERITIES, VERDICTS

MAX_PATHS = 500

READS = ToolAnnotations(read_only_hint=True, destructive_hint=False,
                        idempotent_hint=True, open_world_hint=False)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=False,
                         idempotent_hint=False, open_world_hint=False)


class AnswerItem(BaseModel):
    """One item of an answer: a second_read item gives a verdict and a
    reason, a large_diff_read item a severity and a claim."""
    finding: int = Field(ge=0, description="second_read: the finding's index; "
                                           "large_diff_read: your own number for the finding")
    verdict: Literal[VERDICTS + ("",)] = Field(
        "", description="second_read: supported, refuted or unclear")
    severity: Literal[SEVERITIES + ("",)] = Field(
        "", description="large_diff_read: blocker or concern")
    file: str = Field("", max_length=1000, description="the listed path the quote is from")
    quote: str = Field("", max_length=MAX_TEXT,
                       description="code copied exactly from that file, whole lines")
    reason: str = Field("", max_length=MAX_TEXT,
                        description="second_read: one plain sentence on what the quote shows, "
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


async def _run(code: BoardCode, step):
    """step(loaded) in a worker thread, under the board code as on disk."""
    def call():
        loaded = code.current()
        try:
            return step(loaded)
        except (loaded.board_module.TaskError, loaded.projects_module.ProjectError) as exc:
            raise ToolError(str(exc)) from None
    return await anyio.to_thread.run_sync(call)


def register(server: MCPServer, code: BoardCode) -> None:

    @server.tool(annotations=READS)
    async def list_tasks(state: str = "open", limit: int = 20, claimable_by: str = "",
                         finished_since: str = "", poster: str = "") -> dict[str, Any]:
        """Tasks on the board, newest first; the tasks you may claim come pull
        request reads first, then oldest first: id, kind, project, commit, state
        (open, claimed, done, failed or withdrawn), poster, the worker
        patterns a held task is held for, a paired task's side, and a part
        of a split read (2 of 5 of its read's id). Claim an open one with
        claim_task. Only the tasks you may claim are listed;
        claimable_by names another worker to list the tasks that worker may
        claim. finished_since (UTC, YYYY-MM-DDTHH:MM:SSZ) lists instead the
        tasks done, failed or withdrawn at or after it, each with its
        finished_utc, whoever may claim them; state is then ignored. poster
        keeps only the tasks whose poster matches it (a shell glob)."""
        since = finished_since.strip() or None
        worker = claimable_by.strip() or (None if since else current_caller.get())
        limit = max(1, min(int(limit), 200))
        rows = await _run(code, lambda b: b.board.list(
            None if since else state or None, limit, worker, since, poster.strip() or None))
        return {"tasks": rows}

    @server.tool(annotations=WRITES)
    async def claim_task(task_id: str) -> dict[str, Any]:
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
        parts of a few files each, each a task held for you: you get part
        1, and the next part lists first once you answer. Claiming the
        split read again gives the part you hold, else its next part. Parts
        left with no claim or answer for your lease go to the pool."""
        caller = current_caller.get()
        return await _run(code, lambda b: b.board.claim(task_id, caller))

    @server.tool(annotations=WRITES)
    async def submit_result(task_id: str, items: list[AnswerItem],
                            note: str = "") -> dict[str, Any]:
        """Send the answer to a task you claimed, as its instructions say:
        one item per finding. Each quote is checked against the file it
        names; a failing item comes back once with the reason (status retry:
        resend those items only), then is reported as unverified. A
        large_diff_read answer carries a note naming each changed file read;
        with nothing found it is no items and the note. An answer after the
        claim expired (its lease since the claim or your last answer) is
        refused. An answer sent to a split read goes to the part you hold."""
        if len(items) > MAX_FINDINGS:
            raise ToolError(f"{len(items)} items, over the {MAX_FINDINGS} limit")
        if len(note) > MAX_NOTE:
            raise ToolError(f"the note is over {MAX_NOTE} characters")
        caller, sent = current_caller.get(), [_fields(i) for i in items]
        return await _run(code, lambda b: b.board.submit_result(task_id, caller, sent, note))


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
    return {k: v for k, v in item.model_dump().items() if v != ""}
