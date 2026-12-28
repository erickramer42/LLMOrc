"""The runner's precheck mode for a job's push, written into its guard folder (ADR-0192)."""

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

from agent_tools import lane_config, precheck_quick
from tasks import dispatch_end
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError, Pull


def with_mode(cfg: Config, proj, rec: dict, hub: Hub, files):
    """The job's files, after the mode file is written into their push guard folder and its line said on stderr."""
    said = write(cfg, proj, rec, hub, getattr(files, "hooks", None))
    if said:
        print(f"dispatch: {said}", file=sys.stderr)
    return files


def write(cfg: Config, proj, rec: dict, hub: Hub, folder: Optional[Path]) -> str:
    """The mode file written for a quick round; one line naming the mode the job's push gets and why, empty when the
    project does not set fix_rounds quick, so nothing is read or written then."""
    if not isinstance(getattr(proj, "profile", None), Path):
        return ""
    try:
        section = lane_config.precheck(proj)
    except lane_config.LaneConfigError:
        return ""
    if not precheck_quick.on(section):
        return ""
    why = _job_full(cfg, rec, folder)
    if why:
        return f"precheck: full, {why}"
    try:
        pull = hub.view(int(rec["pr"]))
    except (HubError, ValueError, TypeError) as exc:
        return f"precheck: full, #{rec['pr']} cannot be read ({exc})"
    why = _pull_full(cfg, rec, pull)
    if why:
        return f"precheck: full, {why}"
    body = {"mode": "quick", "pr": pull["number"], "branch": pull["branch"], "since": pull["head"],
            "safety_globs": list(cfg.safety_globs), "item": rec.get("item"), "round": rec.get("round"),
            "set": datetime.now().astimezone().isoformat(timespec="seconds")}
    try:
        (folder / precheck_quick.FILE).write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        return f"precheck: full, the mode file cannot be written ({exc})"
    return f"precheck: quick for #{pull['number']}'s fix round since {pull['head'][:12]}"


def _job_full(cfg: Config, rec: dict, folder: Optional[Path]) -> str:
    if rec.get("kind") != "fix" or not rec.get("pr"):
        return "a job's first push"
    if rec.get("report") or rec.get("batch"):
        return "not a fix round's push"
    if rec.get("safety"):
        return "a safety task"
    if not isinstance(folder, Path) or not folder.is_dir():
        return "the job has no push guard folder"
    if not cfg.safety_label and not cfg.safety_globs:
        return "the project names no safety label or paths, so the safety rule cannot be read"
    return ""


def _pull_full(cfg: Config, rec: dict, pull: Pull) -> str:
    number = pull.get("number")
    if str(pull.get("state") or "").lower() != "open":
        return f"#{number} is {str(pull.get('state') or 'unread').lower()}, not open"
    if not rec.get("branch") or pull.get("branch") != rec.get("branch"):
        return f"#{number}'s head branch is not the job's"
    if not isinstance(pull.get("head"), str) or not precheck_quick.SHA.fullmatch(pull["head"]):
        return f"#{number}'s head cannot be read"
    if dispatch_end.is_safety(cfg, pull):
        return f"#{number} carries the safety label or changes a file on a safety path"
    return ""
