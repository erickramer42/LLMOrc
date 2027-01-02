"""An accepted outside issue as a roadmap item in the triager's words, its done comment and its close at release; the issue's text is compared, never printed, stored or handed on."""

import json
import re
import sys
import tempfile
from pathlib import Path

from agent_tools import lane_status, roadmap
from tasks.projects import ProjectError, load_project

ACCEPTED = "accepted"
TAGS = ["bug", "reported"]
SIZE = "S-M"
RUN = 12
RELEASE = "origin/main"


def hub_for(project: str):
    """The project's GitHub, on the user's own login (dispatch_hub.Hub keeps the tools' review token out of gh)."""
    from tasks.dispatch_hub import Hub
    try:
        proj = load_project(project)
    except ProjectError as exc:
        raise roadmap.RoadmapError(f"cannot read {project}: {exc}") from None
    if not proj.github:
        raise roadmap.RoadmapError(f"{project} has no github repository in projects.json, so it has no issues to read")
    return Hub(proj.github, host=proj.github_host)


def words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.lower())


def copied(mine: str, theirs: str, run: int = RUN) -> bool:
    """True when mine holds `run` or more words in a row, case and punctuation aside, that theirs holds."""
    seen = words(theirs)
    grams = {tuple(seen[i:i + run]) for i in range(len(seen) - run + 1)}
    own = words(mine)
    return any(tuple(own[i:i + run]) in grams for i in range(len(own) - run + 1))


def from_issue(cfg: roadmap.Config, project: str, number: int, title: str, detail: str, size: str = SIZE, tags=(),
               hub=None, guard=None, warn: list[str] | None = None) -> dict:
    """The new unready item issue-N, last in rank, tagged bug and reported, with source "issue #N". Refused (RoadmapError, which
    never quotes the issue) unless the issue is open with the accepted label, and when the title and detail, as a job reads them,
    share RUN words in a row with the issue's title or body."""
    from tasks.dispatch_hub import HubError
    if not (title.strip() and detail.strip()):
        raise roadmap.RoadmapError("from-issue needs --title and --detail in your own words: a job reads them, never the issue")
    try:
        issue = (hub or hub_for(project)).issue(number)
    except HubError as exc:
        raise roadmap.RoadmapError(f"cannot read issue #{number}: {exc}") from None
    if issue["state"] != "open":
        raise roadmap.RoadmapError(f"issue #{number} is {issue['state']}: only an open issue becomes an item")
    if ACCEPTED not in issue["labels"]:
        raise roadmap.RoadmapError(f"issue #{number} has no {ACCEPTED!r} label: a maintainer adds it once the issue is triaged")
    mine = roadmap.text({"title": title, "detail": detail})
    if copied(mine, issue["title"]) or copied(mine, issue["body"]):
        raise roadmap.RoadmapError(f"the title and detail share a run of {RUN} or more words with issue #{number}: write what to "
                                   "do in your own words, since a job reads them and the issue's author could be anyone")
    extra = {"source": f"issue #{number}", "issue": {"project": project, "number": number}}
    return roadmap.intake(cfg, title.strip(), size, [*TAGS, *(t for t in tags if t not in TAGS)], detail.strip(),
                          f"issue-{number}", 0, extra, guard, warn)


def _issue(item: dict) -> tuple[str, int] | None:
    found = item.get("issue")
    if isinstance(found, dict) and isinstance(found.get("project"), str) and isinstance(found.get("number"), int):
        return found["project"], found["number"]
    return None


def tell_done(item: dict, hub=None) -> None:
    """One comment on the item's issue with the landed commit when the item is done (done runs once per item); a comment that
    cannot be posted is said on stderr and never fails the done."""
    from tasks.dispatch_hub import HubError
    found = _issue(item)
    if found is None or not item.get("sha"):
        return
    project, number = found
    try:
        (hub or hub_for(project)).comment_issue(number, f"The fix for this issue landed as {str(item['sha'])[:12]}. It ships in "
                                                        "the next release, and this issue closes then.")
    except (HubError, roadmap.RoadmapError, OSError) as exc:
        print(f"the done comment for {item['id']} was not posted on issue #{number}: {exc}", file=sys.stderr)


def ledger(cfg: roadmap.Config) -> Path:
    return cfg.file.with_name(f"{cfg.file.stem}.issues.json")


def closed(cfg: roadmap.Config) -> list[str]:
    """The ids of the items whose issue `released` closed: a reporter who reopens one is not closed on again."""
    try:
        data = json.loads(ledger(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [k for k in data.get("closed", []) if isinstance(k, str)] if isinstance(data, dict) else []


def _mark(cfg: roadmap.Config, key: str, on: bool = True) -> None:
    """Adds key to the ledger, or takes it out; raises RoadmapError or OSError when the ledger cannot be written."""
    with roadmap.locked(cfg.file):
        keys = [k for k in closed(cfg) if k != key] + ([key] if on else [])
        path = ledger(cfg)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent, delete=False,
                                         prefix=f".{path.name}.") as handle:
            handle.write(json.dumps({"closed": keys}, indent=1) + "\n")
        roadmap.replace(handle.name, path)


def released(cfg: roadmap.Config, ref: str = RELEASE, hub=None, run=None) -> list[str]:
    """Closes, once, the issue of each done item whose commit the release ref holds (the dev-to-main merge); a line per issue.
    The ledger mark goes in before the close and comes out when the close fails, so a close is never made twice; a ledger that
    cannot be written stops the run before that close."""
    from tasks.dispatch_hub import HubError
    if lane_status._git(cfg.root, ["rev-parse", "--verify", "--quiet", ref], run)[0] != 0:
        raise roadmap.RoadmapError(f"no ref {ref}: fetch first, or pass --ref")
    done = set(closed(cfg))
    lines = []
    for item in roadmap.read(cfg.file):
        found = _issue(item) if isinstance(item, dict) and item.get("state") == "done" and item.get("sha") else None
        if found is None or item["id"] in done:
            continue
        if lane_status._git(cfg.root, ["merge-base", "--is-ancestor", str(item["sha"]), ref], run)[0] != 0:
            continue
        project, number = found
        try:
            _mark(cfg, item["id"])
        except (roadmap.RoadmapError, OSError) as exc:
            lines.append(f"issue #{number} ({item['id']}) not closed, and no issue after it: {ledger(cfg).name} cannot be "
                         f"written, so a close would be made again at the next run: {exc}")
            break
        try:
            (hub or hub_for(project)).close_issue(number, f"Released: the fix ({str(item['sha'])[:12]}) is on "
                                                          f"{ref.removeprefix('origin/')}.")
        except (HubError, roadmap.RoadmapError, OSError) as exc:
            line = f"issue #{number} ({item['id']}) not closed: {exc}"
            try:
                _mark(cfg, item["id"], on=False)
            except (roadmap.RoadmapError, OSError) as undo:
                line += (f"; {ledger(cfg).name} still names {item['id']}, so no run closes it: take {item['id']} out of it "
                         f"by hand ({undo})")
            lines.append(line)
            continue
        lines.append(f"issue #{number} ({item['id']}) closed")
    return lines or [f"no issue to close: no done item with an issue is newly on {ref}"]


def run(args, cfg: roadmap.Config, project: str, warn: list[str] | None) -> tuple[object, list[str]]:
    if args.action == "released":
        lines = released(cfg, args.ref or RELEASE)
        return lines, lines
    try:
        number = int(str(args.id).removeprefix("#"))
    except ValueError:
        raise roadmap.RoadmapError(f"from-issue takes the issue's number, not {args.id!r}") from None
    item = from_issue(cfg, project, number, args.title or "", args.detail or "", args.size or SIZE,
                      [t.strip() for t in (args.tags or "").split(",") if t.strip()], guard=roadmap.intake_guard(cfg, project),
                      warn=warn)
    return item, [f"added {roadmap.line(item)}", "it is open and unready: ready it once the intake checks pass"]
