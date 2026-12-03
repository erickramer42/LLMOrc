"""The task board's worker tools (ADR-0006): list open tasks, claim one,
send its answer, and list the rules that cover a project's paths.
Submitters use the CLI (python -m tasks); the board and its checks are the
core's tasks package, which never imports mcp.
"""

from typing import Any, Literal

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field

from mcp_server.guard import current_caller
from tasks.board import Board, TaskError
from tasks.kinds import MAX_FINDINGS, MAX_NOTE, MAX_TEXT, SEVERITIES, VERDICTS
from tasks.projects import ProjectError
from tasks.projects import rules_for_paths as select_rules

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


async def _run(fn, *args):
    try:
        return await anyio.to_thread.run_sync(fn, *args)
    except (TaskError, ProjectError) as exc:
        raise ToolError(str(exc)) from None


def register(server: MCPServer, board: Board) -> None:

    @server.tool(annotations=READS)
    async def list_tasks(state: str = "open", limit: int = 20) -> dict[str, Any]:
        """Tasks on the board, newest first: id, kind, project, commit, state
        (open, claimed, done, failed or withdrawn). Claim an open one with claim_task.
        Tasks held for other workers are not listed."""
        rows = await _run(board.list, state or None, max(1, min(int(limit), 200)),
                          current_caller.get())
        return {"tasks": rows}

    @server.tool(annotations=WRITES)
    async def claim_task(task_id: str) -> dict[str, Any]:
        """Claim a task and get everything it needs in one result: its
        instructions, the findings or the diff, and the files with the path to
        read each from. Calling it again for a task you hold returns the same
        task, with any items sent back for a retry. Then answer with
        submit_result. A claim with no answer within the project's
        claim_minutes (60 by default) ends and the task reopens."""
        return await _run(board.claim, task_id, current_caller.get())

    @server.tool(annotations=WRITES)
    async def submit_result(task_id: str, items: list[AnswerItem],
                            note: str = "") -> dict[str, Any]:
        """Send the answer to a task you claimed, as its instructions say:
        one item per finding. Each quote is checked against the file it
        names; a failing item comes back once with the reason (status retry:
        resend those items only), then is reported as unverified. A
        large_diff_read answer carries a note naming each changed file read;
        with nothing found it is no items and the note. An answer after the
        claim expired (claim_minutes since the claim or your last answer)
        is refused."""
        if len(items) > MAX_FINDINGS:
            raise ToolError(f"{len(items)} items, over the {MAX_FINDINGS} limit")
        if len(note) > MAX_NOTE:
            raise ToolError(f"the note is over {MAX_NOTE} characters")
        return await _run(board.submit_result, task_id, current_caller.get(),
                          [_fields(i) for i in items], note)


    @server.tool(annotations=READS)
    async def rules_for_paths(project: str, paths: list[str]) -> dict[str, Any]:
        """The project's rule files whose paths: globs match any of the given
        paths (relative to the project's root), each with the paths it
        matched and the path to read it from, and the paths no rule covers.
        Read the rules before changing those files."""
        if len(paths) > MAX_PATHS:
            raise ToolError(f"{len(paths)} paths, over the {MAX_PATHS} limit")
        return await _run(select_rules, project, paths, board.projects_file)


def _fields(item: AnswerItem) -> dict:
    """The item without its empty fields, so the record keeps each kind's own shape."""
    return {k: v for k, v in item.model_dump().items() if v != ""}
