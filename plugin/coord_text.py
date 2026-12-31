"""The coordination kit's text half: the coordinator and lane skills and the silent-terminal output style, rendered from a project's coordination block (ADR-0138)."""

import os
import re
import subprocess
from pathlib import Path
from typing import Dict, Optional

from tasks import projects_ask
from tasks.projects import CoordinationRule

PLUGIN_DIR = Path(__file__).resolve().parent
MARKER = "Installed by `python plugin coord`; a rerun replaces edits to this file."
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


LANDING = {
    "lane": {
        "check_rule": "Hand-check the diff against the task before you answer: read the changed code and every changed doc claim against the code, then run the targeted checks the change calls for.",
        "land_rule": "Say \"land\" only after your check and a green CI result for the pushed commit. The lane lands; the coordinator never edits a lane's branch.",
        "lane_land_rule": "Push your branch without landing it. {coordinator} hand-checks, then tells you to land.",
        "lane_end_rule": "A task that opens or fixes a pull request ends when the pull request is ready to merge: green checks, no review hold. Its own red checks, review holds and conflicts stay in the task.",
        "lane_status_rule": "Send a status line only when you are blocked or have waited more than 15 minutes on something outside you (CI, a review, the owner), once per wait. A build or check you started is not a block.",
    },
    "coordinator": {
        "check_rule": "Review comes from the project's review path, not from you: read its result, and check the diff only for what it does not cover.",
        "land_rule": "Queue the merge yourself once checks are green and review is clean. A lane never lands, and you write no code and never edit a lane's branch.",
        "lane_land_rule": "Push your branch and stop when it is ready to merge; {coordinator} queues the merge. Never land it yourself.",
        "lane_end_rule": "A task that opens or fixes a pull request ends when the pull request is ready to merge: green checks, no review hold. Its own red checks, review holds and conflicts stay in the task; arming the merge is {coordinator}'s.",
        "lane_status_rule": "Send a status line only when you are blocked or have waited more than 15 minutes on something outside you (CI, a review, the owner), once per wait. A build or check you started is not a block.",
    },
    "merge_ready": {
        "check_rule": "Review comes from the project's review path, not from you: read its result, and check the diff only for what it does not cover.",
        "land_rule": "The lane opens its pull request and arms auto-merge on it unless it is a safety pull request; you arm no merge, write no code and never edit a lane's branch. Send each red, held or conflicted pull request to the lane that owns it.",
        "lane_land_rule": "Open the pull request yourself and arm auto-merge on it unless it is a safety pull request. Fix your own red checks, review holds and conflicts; do not merge by hand.",
        "lane_end_rule": "A task that opens or fixes a pull request ends when the pull request is ready to merge: green checks, no review hold; it does not wait for the merge. Its own red checks, review holds and conflicts stay in the task.",
        "lane_status_rule": "Send {coordinator} one status line per push: the branch and commit, and whether checks are pending, green or red. Beyond that, send one only when you are blocked or have waited more than 15 minutes on something outside you, once per wait.",
    },
}


HAND_CHECK = {
    "check_rule": "Hand-check every diff before it lands, whatever the project's review path reports: read the changed code and every changed doc claim against the code, and run the targeted checks the change calls for.",
    "lane_land_note": " {coordinator} hand-checks every diff before it lands.",
}

HAND_CHECK_THEN_ARM = {
    "land_rule": "The lane opens its pull request and arms auto-merge on it unless it is a safety pull request, but only after you reply that your hand-check of its diff is OK; send that reply when the diff passes, and never before. You write no code and never edit a lane's branch. Send each red, held or conflicted pull request to the lane that owns it.",
    "lane_land_rule": "Open the pull request yourself and arm auto-merge on it unless it is a safety pull request, but only after {coordinator} replies that its hand-check of your diff is OK; until then leave it unarmed. Fix your own red checks, review holds and conflicts; do not merge by hand.",
}

ARMS_NON_SAFETY = {
    "land_rule": "The lane opens its pull request and does not arm it. During your pull request sweep, arm auto-merge on each approved pull request that is not a safety pull request; you write no code and never edit a lane's branch. Send each red, held or conflicted pull request to the lane that owns it.",
    "lane_land_rule": "Open the pull request yourself and do not arm its merge: {coordinator} arms auto-merge on an approved pull request that is not a safety pull request during its sweep. Fix your own red checks, review holds and conflicts; do not merge by hand.",
}


CLEANUP_RULE = "Logs, PR bodies, scratch and drafts go only to {where}, never the repository root or the projects folder. When your pull request merges, remove your task's worktree and scratch."


def scratch_folder(rule: CoordinationRule, root: Path, env: Optional[dict] = None) -> Optional[str]:
    """The one folder where drafts may live: scratch_dir, else the last output line of scratch_command run in the repository, else the scratch_env variable; ValueError names the fix."""
    if rule.scratch_command:
        from agent_tools.mutants import PlanError, git_bash
        try:
            done = subprocess.run([git_bash(), "-c", rule.scratch_command], cwd=root, capture_output=True, text=True, timeout=60)
        except (PlanError, OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"coordination.scratch_dir's command could not run ({exc}); fix the command or use a folder") from None
        lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
        if done.returncode != 0 or not lines:
            raise ValueError(f"coordination.scratch_dir's command {rule.scratch_command!r} exited {done.returncode} "
                             "with no folder on its last output line; fix the command or use a folder")
        return lines[-1]
    if rule.scratch_env:
        found = (os.environ if env is None else env).get(rule.scratch_env, "").strip()
        if not found:
            raise ValueError(f"coordination.scratch_dir's variable {rule.scratch_env} is not set; set it before the install or use a folder")
        return found
    return rule.scratch_dir


def safety_what(rule: CoordinationRule) -> str:
    parts = [f"changes a file matching {', '.join(f'`{g}`' for g in rule.safety_globs)}"] if rule.safety_globs else []
    if rule.safety_label:
        parts.append(f"carries the label `{rule.safety_label}`")
    return " or ".join(parts)


def notes_rule(rule: CoordinationRule) -> str:
    """Which file holds the open work and when to write an (until ...) tag on one of its lines."""
    files = rule.notes_files()
    names = ", ".join(f"`{n.path}`" for n in files)
    folders = (f"`{files[0].archive}/`" if len({n.archive for n in files}) == 1
               else "its own folder (" + ", ".join(f"`{n.path}` to `{n.archive}/`" for n in files) + ")")
    limits = "; ".join(f"`{n.path}` holds at most {n.max_line_chars} characters a line" for n in files if n.max_line_chars)
    return (f"The open work is in {names} in the state folder. End a list line that waits on one outside event with its tag: "
            "`(until #N)` for a pull request (merged or closed), `(until item:<id>)` for a roadmap item (done), "
            "`(until YYYY-MM-DD HH:MM)` for a local time or `(until pid:N)` for a process (gone). The tag takes the lines nested under "
            f"that line; `agent_tools notes-sweep` runs at session start and nightly and moves a line whose event is over to "
            f"{folders}, never deleting it. A line with no tag, a table row and a heading never move, so tag a line when you write it."
            + (f" {limits[0].upper()}{limits[1:]}." if limits else ""))


def values(rule: CoordinationRule, board: str, scratch: Optional[str] = None, project: str = "") -> Dict[str, str]:
    scratch = scratch or rule.scratch_dir
    given = {"lane_prefix": rule.lane_prefix, "coordinator": rule.coordinator, "board": board,
             "project": project, "report_lines": str(rule.report_lines)}
    given.update({k: v.replace("{coordinator}", rule.coordinator) for k, v in LANDING[rule.landing].items()})
    given.update(knob_rules(rule, given))
    given.update(safety_rules(rule, given))
    given["drafts_rule"] = (f"Write no brief, note, plan or draft file, tracked or local, except in `{scratch}`; keep that folder pruned and delete a file when its task ends. {CLEANUP_RULE.format(where=f'`{scratch}`')}"
                            if scratch else f"Write no brief, note, plan or draft file, tracked or local. {CLEANUP_RULE.format(where='the project out folder')}")
    given["notes_rule"] = notes_rule(rule)
    given["ask_first_rule"] = "\n\n" + projects_ask.rule_text(rule.ask_first_to or "", rule.ask_first, project) if rule.ask_first else ""
    given["answer_rule"] = ("When the owner asks for an explanation or detail, give it in full; the terminal rule limits what you volunteer, never what you are asked."
                            if rule.explain_in_full else "When the owner asks a question, answer it first and briefly, then stop.")
    return given


def knob_rules(rule: CoordinationRule, given: Dict[str, str]) -> Dict[str, str]:
    """The coordinator knobs' rules, replacing the landing's: hand-checking every diff, and arming auto-merge on approved non-safety pull requests in the sweep."""
    out = {}
    lane = given["lane_land_rule"]
    if rule.coordinator_arms_non_safety:
        out["land_rule"], lane = ARMS_NON_SAFETY["land_rule"], ARMS_NON_SAFETY["lane_land_rule"]
    if rule.coordinator_hand_check:
        out["check_rule"] = HAND_CHECK["check_rule"]
        if rule.landing == "merge_ready" and not rule.coordinator_arms_non_safety:
            out["land_rule"], lane = HAND_CHECK_THEN_ARM["land_rule"], HAND_CHECK_THEN_ARM["lane_land_rule"]
        elif rule.landing != "lane":
            lane += HAND_CHECK["lane_land_note"]
    if lane != given["lane_land_rule"]:
        out["lane_land_rule"] = lane.replace("{coordinator}", rule.coordinator)
    return out


def safety_rules(rule: CoordinationRule, given: Dict[str, str]) -> Dict[str, str]:
    """The safety pull request sentences, appended to the landing rules; empty without safety_globs or safety_label."""
    if not (rule.safety_globs or rule.safety_label):
        return {"safety_start_rule": ""}
    what = safety_what(rule)
    return {"safety_start_rule": f" A task that will open a safety pull request (one that {what}) carries \"Design intent:\" in its start: what the change must keep true, and why.",
            "land_rule": given["land_rule"] + " A safety pull request (defined in Hand out a task) is armed by the owner, never by you or a lane; it needs \"Design intent:\" in its start and its body and an independent cold read before the lane's first push. A dispatcher job's safety pull request is different: the runner opens it and writes both lines from the queue line and pr-watch's record, and the owner arms it.",
            "lane_land_rule": given["lane_land_rule"] + f" A safety pull request (one that {what}) is different: put \"Design intent:\" in its body, get an independent cold read of the diff from a reader who did not write it before your first push, and never arm its merge; the owner arms it. A dispatcher job writes neither line: the runner writes both."}


def render(text: str, given: Dict[str, str]) -> str:
    return PLACEHOLDER.sub(lambda m: given.get(m.group(1), m.group(0)), text)


ROLES = ("coordinator", "lane")


def skill_text(item: dict, given: Dict[str, str], config: Dict[str, Dict[str, str]]) -> Optional[str]:
    """A skill's rendered text, its optional `extra` value closing it as a paragraph; None for a config skill whose project gave no block, ValueError naming the keys a block lacks."""
    text = (PLUGIN_DIR / item["source"]).read_text(encoding="utf-8")
    key = item.get("config")
    if key is None:
        return render(text, given).rstrip("\n")
    if key not in config:
        return None
    extra = config[key].get("extra", "")
    filled = {**{k: v for k, v in config[key].items() if k != "extra"}, **given}
    lacking = sorted(set(PLACEHOLDER.findall(text)) - set(filled))
    if lacking:
        raise ValueError(f"skills.{key} lacks {', '.join(lacking)}; add each as text under \"skills\" in the projects file (docs/usage.md)")
    return render(text, filled).rstrip("\n") + (f"\n\n{extra}" if extra else "")


def planned(spec: dict, root: Path, given: Dict[str, str], role: Optional[str] = None,
            config: Optional[Dict[str, Dict[str, str]]] = None, every: bool = False,
            skills_dirs: Optional[list] = None) -> Dict[Path, str]:
    """Each file's target path and rendered text: skills under each skills folder, styles under each style folder; with a role, only the items that name no role or that one; a skill with a config key is written only for a project that has that block (ADR-0160), and every adds the others with empty text so an install can remove a file it wrote."""
    kit, where = spec["coordination"], spec["install"]
    out = {}
    for kind, folders, name in (("skills", skills_dirs or where["skills_dirs"], lambda n: Path(n) / "SKILL.md"),
                                ("output_styles", where["output_styles_dirs"], lambda n: Path(n + ".md"))):
        for item in kit[kind]:
            if role and item.get("role") not in (None, role):
                continue
            text = skill_text(item, given, config or {})
            if text is None and not every:
                continue
            text = text or ""
            for folder in folders:
                out[root / folder / name(item["name"])] = f"{text}\n\n{MARKER}\n" if text else ""
    return out


def unconfigured(spec: dict, config: Dict[str, Dict[str, str]]) -> list:
    """The config skills a project gave no block for, which an install skips."""
    return [i["config"] for i in spec["coordination"]["skills"] if "config" in i and i["config"] not in config]


def state(path: Path, text: str, uninstall: bool = False) -> str:
    """What a write does: created, unchanged, updated (a file the plugin wrote that differs) or kept (a file it did not write); an uninstall removes the files it wrote."""
    if uninstall:
        return "removed" if owned(path) else "kept" if path.exists() else "unchanged"
    if not path.exists():
        return "created"
    have = path.read_text(encoding="utf-8", errors="replace")
    return "unchanged" if have == text else "updated" if MARKER in have else "kept"


def owned(path: Path) -> bool:
    return path.is_file() and MARKER in path.read_text(encoding="utf-8", errors="replace")
