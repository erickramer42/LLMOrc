"""The pull requests a pass saw merged settle the project's markdown roadmap: each line whose ready slug is one of its names is marked done in place, and the coordinator is told once what was marked, which open lines only cite a number and which merge no line marked (ADR-0143)."""

from typing import Callable, List, NamedTuple, Optional

from agent_tools import followups, md_roadmap, roadmap, roadmap_stale
from tasks import pr_followups, pr_notify
from tasks.board import Board

BRANCH_PREFIX = "dispatch/"


class Merged(NamedTuple):
    number: int
    sha: str
    branch: str


def names_of(merged: Merged, records: List[dict]) -> frozenset:
    """The job names a merge answers to: its branch name (less dispatch/) and the item of each job record on its number."""
    names = {merged.branch, merged.branch.removeprefix(BRANCH_PREFIX)} if merged.branch else set()
    names |= {r["item"] for r in records if r.get("pr") == merged.number}
    return frozenset(n for n in names if n)


def step(board: Board, project: str, merges: List[Merged], records: Optional[Callable[[str], List[dict]]] = None,
         config: Optional[Callable[[str], dict]] = None) -> List[str]:
    """Marks the merged pull requests' lines in the project's markdown roadmap under its lock and sends the coordinator one
    message for the pass; nothing for a project whose roadmap is the json file or that has no followups config. Raises
    pr_followups.Retry when the roadmap or the send cannot be done now, so the pass keeps the numbers; marking twice is a
    no-op and the message is the same, so a retry says what the first try did."""
    if not merges:
        return []
    try:
        cfg = (config or followups.load_config)(project)
    except followups.FollowupsError:
        return []
    if cfg.get("source", followups.MARKDOWN) != followups.MARKDOWN:
        return []
    try:
        rules = md_roadmap.settings(cfg)
        held = (records or roadmap_stale.records_of)(project)
        result = md_roadmap.settle_file(md_roadmap.config_path(cfg), [md_roadmap.Merge(m.number, names_of(m, held)) for m in merges], rules,
                                        roadmap_stale.other_projects(project))
    except (followups.FollowupsError, roadmap.RoadmapError) as exc:
        raise pr_followups.Retry(str(exc)) from None
    text = md_roadmap.report(result)
    if not text:
        return []
    key = "settle " + ", ".join(f"#{m.number} {m.sha}" for m in merges)
    got = pr_notify.note(board, project, key, f"pr-watch {project}: {text}")
    if pr_notify.unsent(got):
        raise pr_followups.Retry(got)
    cited = f", {len(result.cited)} cited, not marked" if result.cited else ""
    return [f"roadmap: {len(result.marked)} marked, {len(result.unplaced)} placed on no line{cited}"] if got else []
