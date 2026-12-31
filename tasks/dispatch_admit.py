"""Admission before a queued item starts, with no model: a line short of the project's ask or claimed by an open pull request waits, and a dated line the trunk took is stale (ADR-0143); with `dispatch.premise_check` the trunk check holds the item in the plan too, and a check that could not be read holds it, never passing as clear."""

import re
from datetime import date, timedelta
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from agent_tools import followups
from tasks import routes
from tasks.dispatch_config import SIZES, Config
from tasks.dispatch_hub import Hub, HubError
from tasks.dispatch_queue import Item

DONE_WHEN = re.compile(r"\bDone when:\s*\S", re.I)
HISTORY = "trunk-history.z"
PREMISE = "premise: "


def shape(cfg: Config, item: Item) -> Optional[str]:
    """What the line lacks of the project's admission block, with the fix; None when it has it all or the block asks nothing."""
    if cfg.done_when and not DONE_WHEN.search(item.text):
        return "not admitted: its line has no 'Done when: <text>', add what ends the job"
    if cfg.max_size and not item.size:
        return f"not admitted: its tag has no size, add size=<{'|'.join(SIZES[:SIZES.index(cfg.max_size) + 1])}>"
    if cfg.max_size and SIZES.index(item.size) > SIZES.index(cfg.max_size):
        return f"not admitted: size {item.size} is over max_size {cfg.max_size}, split the line or give it to a lane"
    return None


def route(cfg: Config, item: Item) -> Optional[str]:
    """The refusal of the item's model on the project's client by its routes block (tasks/routes.py), with the line to
    add; None when the block lists it. The job's start asks again (dispatch_job.route_check), since the block is read live."""
    refused = routes.client_refused(cfg, item.model)
    return f"not admitted: {refused}" if refused else None


def read_trunk(cfg: Config, since: date) -> Optional[Tuple[list, str]]:
    """The trunk's commits since a day, read at the remote's head, and that head; None when the clone or the remote cannot be read."""
    try:
        tip, _ = followups.trunk_tip(str(cfg.repo), cfg.trunk, "origin", True)
        return followups.history(str(cfg.repo), tip, since, cfg.state_dir / HISTORY), tip
    except followups.FollowupsError:
        return None


def _names(name: str, path: str) -> bool:
    return path == name or path.endswith("/" + name) or ("/" not in name and path.rsplit("/", 1)[-1] == name)


class Admission:
    """One fill's admission reads, each made once and only when an item with nothing else in its way needs it."""

    def __init__(self, cfg: Config, hub: Optional[Hub] = None, read: Callable[[Config, date], Optional[Tuple[list, str]]] = read_trunk,
                 today: Optional[date] = None, limits: Optional[dict] = None):
        self.cfg, self.hub, self.read, self.today = cfg, hub, read, today or date.today()
        self._limits = limits
        self._pulls: Optional[List[dict]] = None
        self._down = ""
        self._trunk: list = []
        self.premise = cfg.premise_check and hub is not None
        self.held: Dict[str, str] = {}
        self.asked: set = set()

    def limits(self) -> dict:
        """The project's follow-ups config (the files too ordinary to count, the window); empty when it cannot be read."""
        if self._limits is None:
            try:
                self._limits = followups.load_config(self.cfg.project)
            except followups.FollowupsError:
                self._limits = {}
        return self._limits

    def hold(self, item: Item, peers: Sequence[Tuple[str, str]] = ()) -> Optional[str]:
        """Why the item waits: what its line lacks, or the open pull request or peer job that changes a file the line names. With
        `dispatch.premise_check` (and the reads fill makes, so a GitHub client) the trunk is asked too, an unreadable trunk
        holds the item, and each such hold is kept in `held` by item id for fill to put in `dispatch status`; `asked` names
        each item the plan asked, which it does only for an item with nothing else in its way."""
        self.asked.add(item.id)
        lacks = shape(self.cfg, item) or route(self.cfg, item)
        if lacks:
            return lacks
        why = self.claimed(item, peers) or (self.on_trunk(item) if self.premise else None)
        if self.premise:
            if why:
                self.held[item.id] = why
            else:
                self.held.pop(item.id, None)
        return why

    def on_trunk(self, item: Item) -> Optional[str]:
        """The premise's trunk check: that the trunk took the line already, or that it could not be read, so no pass as clear;
        None when the trunk was read and has not, or the line names no date, file and symbol to look for."""
        text, unread = self._look(item)
        if text:
            return f"{PREMISE}{text}"
        return f"{PREMISE}not checked, {unread}, so whether {self.cfg.trunk} already has this line is not known" if unread else None

    def named(self, text: str) -> List[str]:
        ignore = self.limits().get("ignore_files", [])
        return [f for f in followups.extract(text, self.today).files if f.rsplit("/", 1)[-1] not in ignore]

    def claimed(self, item: Item, peers: Sequence[Tuple[str, str]] = ()) -> Optional[str]:
        """The peer job (running, or started earlier in this fill) or the open pull request, other than one on the item's own
        branch, that holds a file the line names; GitHub is read once, only for a line that names a file, and an unreadable
        answer holds the item."""
        files = self.named(item.text)
        for peer, text in peers if files else ():
            hit = next((f for f in files for g in self.named(text) if _names(f, g) or _names(g, f)), None)
            if hit:
                return f"waits for {peer}, which runs or starts in this fill: its line names {hit}, which this line names"
        if self.hub is None or not files:
            return None
        if self._pulls is None and not self._down:
            try:
                self._pulls = self.hub.open_pulls(self.cfg.trunk)
            except HubError as exc:
                self._down = str(exc)
        if self._pulls is None:
            return f"not admitted: the open pull requests could not be read ({self._down})"
        for pull in self._pulls:
            hit = next((f for f in files if any(_names(f, p) for p in pull["files"])), None)
            if hit and pull["branch"] != f"dispatch/{item.id}":
                return f"waits for #{pull['number']} ({pull['branch']}): it changes {hit}, which the line names"
        return None

    def landed(self, item: Item) -> Optional[str]:
        """Why the item is stale: the trunk commit after its line's date that touches a file the line names and names a symbol
        of it, and that names the item's slug or id or touches most of the files the line names (a sibling pull request of
        the same audit that touches one named file and symbol is not the item's work). A line with no date, file or symbol is never read against the trunk, and an unreadable trunk says nothing."""
        return self._look(item)[0]

    def _look(self, item: Item) -> Tuple[Optional[str], Optional[str]]:
        """(the landed text, why the trunk could not be read): at most one is set, and neither for a line with no date, file or
        symbol or one the trunk has not taken."""
        cites, limits = followups.extract(item.text, self.today), self.limits()
        if cites.day is None or not cites.files or not cites.symbols:
            return None, None
        if not limits:
            return None, f"the follow-ups config of {self.cfg.project} could not be read"
        floor = self.today - timedelta(days=limits["max_days"])
        if not self._trunk:
            self._trunk.append(self.read(self.cfg, floor))
        if self._trunk[0] is None:
            return None, f"{self.cfg.trunk} could not be read"
        commits, tip = self._trunk[0]
        row = followups.judge(str(self.cfg.repo), item.text, cites, max(cites.day + timedelta(days=1), floor), commits, tip,
                              limits["common"], limits["ignore_files"], tuple(dict.fromkeys(i for i in (item.id, item.key) if i)))
        if row.verdict != followups.LANDED:
            return None, None
        hit = row.evidence[0]
        return (f"likely landed on {self.cfg.trunk} as {hit.sha}{f' (#{hit.pr})' if hit.pr else ''}, which {hit.why} after the line's "
                f"date {cites.day.isoformat()} (a line that still holds takes a new slug and today's date)"), None
