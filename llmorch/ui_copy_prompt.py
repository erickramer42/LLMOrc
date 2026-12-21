"""The UI-copy reviewer note (M-67): off unless LLMORCH_UI_COPY_PROMPT=1, and then appended to the reviewer prompt with a version suffix."""

import os

ENV = "LLMORCH_UI_COPY_PROMPT"
SUFFIX_TEXT = "+ui-copy1"
NOTE = """UI COPY:
If the change adds or edits text the user reads (a message, label, warning or consent line), check it for two problems and report each as a nit that quotes the added line:
- It repeats a warning already shown in the same screen or flow, in the diff or in its unchanged lines. Name the line it repeats.
- It reads as legal boilerplate: "hereby", a stacked "at your own risk", "you acknowledge that", or a disclaimer that restates another.
Copy that says something new in plain words is fine. Raise neither problem for any other code."""


def enabled() -> bool:
    return os.environ.get(ENV, "") == "1"


def suffix() -> str:
    return SUFFIX_TEXT if enabled() else ""


def addendum() -> str:
    return "\n\n" + NOTE if enabled() else ""
