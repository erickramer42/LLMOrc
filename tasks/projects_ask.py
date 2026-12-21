"""The coordination block's ask_first option: what a session tries before it messages an outside coordinator."""

import re
from typing import Tuple


def parse(entry: dict, name: str) -> dict:
    """{"ask_first_to": ..., "ask_first": (...)} from the block's ask_first, or nothing when it is left out."""
    from tasks.projects import ProjectError

    value = entry.get("ask_first")
    if value is None:
        return {}
    to, answers = (value.get("to"), value.get("answers")) if isinstance(value, dict) and set(value) == {"to", "answers"} else (None, None)
    if not isinstance(to, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", to):
        raise ProjectError(f"project {name!r}: coordination.ask_first takes {{\"to\": \"<the session's name>\", "
                           "\"answers\": [\"`<command>`: <what it answers>\", ...]}")
    if not isinstance(answers, list) or not answers or not all(isinstance(a, str) and a.strip() for a in answers):
        raise ProjectError(f"project {name!r}: coordination.ask_first.answers takes a list of non-empty strings, "
                           "each a command and what it answers; {project} stands for the project's name")
    return {"ask_first_to": to, "ask_first": tuple(answers)}


def rule_text(to: str, answers: Tuple[str, ...], project: str) -> str:
    if not answers:
        return ""
    lines = "\n".join(f"- {a.replace('{project}', project)}" for a in answers)
    return (f"## Before you message {to}\n\nRun the command that answers the ask; a message to {to} is for "
            f"what none of them answers.\n\n{lines}")
