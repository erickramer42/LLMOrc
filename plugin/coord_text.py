"""The coordination kit's text half: the coordinator and lane skills and the silent-terminal output style, rendered from a project's coordination block (ADR-0138)."""

import re
from pathlib import Path
from typing import Dict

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
    },
    "coordinator": {
        "check_rule": "Review comes from the project's review path, not from you: read its result, and check the diff only for what it does not cover.",
        "land_rule": "Queue the merge yourself once checks are green and review is clean. A lane never lands, and you write no code and never edit a lane's branch.",
        "lane_land_rule": "Push your branch and stop when it is ready to merge; {coordinator} queues the merge. Never land it yourself.",
        "lane_end_rule": "A task that opens or fixes a pull request ends when the pull request is ready to merge: green checks, no review hold. Its own red checks, review holds and conflicts stay in the task; arming the merge is {coordinator}'s.",
    },
}


def values(rule: CoordinationRule, board: str) -> Dict[str, str]:
    given = {"lane_prefix": rule.lane_prefix, "coordinator": rule.coordinator, "board": board,
             "report_lines": str(rule.report_lines)}
    given.update({k: v.replace("{coordinator}", rule.coordinator) for k, v in LANDING[rule.landing].items()})
    given["drafts_rule"] = (f"Write no brief, note, plan or draft file, tracked or local, except in `{rule.scratch_dir}`; keep that folder pruned and delete a file when its task ends."
                            if rule.scratch_dir else "Write no brief, note, plan or draft file, tracked or local.")
    given["answer_rule"] = ("When the owner asks for an explanation or detail, give it in full; the terminal rule limits what you volunteer, never what you are asked."
                            if rule.explain_in_full else "When the owner asks a question, answer it first and briefly, then stop.")
    return given


def render(text: str, given: Dict[str, str]) -> str:
    return PLACEHOLDER.sub(lambda m: given.get(m.group(1), m.group(0)), text)


def planned(spec: dict, root: Path, given: Dict[str, str]) -> Dict[Path, str]:
    """Each file's target path and rendered text: skills under each skills folder, styles under each style folder."""
    kit, where = spec["coordination"], spec["install"]
    out = {}
    for kind, folders, name in (("skills", where["skills_dirs"], lambda n: Path(n) / "SKILL.md"),
                                ("output_styles", where["output_styles_dirs"], lambda n: Path(n + ".md"))):
        for item in kit[kind]:
            text = render((PLUGIN_DIR / item["source"]).read_text(encoding="utf-8"), given).rstrip("\n")
            for folder in folders:
                out[root / folder / name(item["name"])] = f"{text}\n\n{MARKER}\n"
    return out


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
