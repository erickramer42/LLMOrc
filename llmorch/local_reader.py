"""The combined local-reader setting (M-69): one switch for lean computed facts and a class checklist at the end of the reviewer prompt; off unless LLMORCH_LOCAL_READER_COMBINED=1."""

import os

ENV = "LLMORCH_LOCAL_READER_COMBINED"
ENABLED = os.environ.get(ENV, "") == "1"
PROMPT_SUFFIX_TEXT = "+combined1"
PACK_FORMAT = "f7-diff-facts-lean"
CHECKLIST = """CLASS CHECKLIST:
Ask these five questions of the changed code. Report a defect as a blocker only when added or kept code shows it, and quote that code; when the code does not show it, say nothing about the question.
1. Scaling past a limit: where a value is scaled up (doubled, multiplied, stepped) and a limit is tested, is the test made before the scaling, so the scaled value can pass the limit for one step?
2. Count before status: where a call returns both a status and a count, is the count acted on before the status is checked, so a count left unset or stale under an error status is read as data?
3. Started before owned: where a worker, session or callback is started on one thread for an owner that lives on another, can the owner be destroyed before it has taken the worker over, leaving the worker running against a freed owner?
4. Total that never resets: where a limit is tested against a running total that resets only when a session begins, does every later item get dropped once the total reaches the limit, including the code that would report the drops?
5. Length from input: where a length read from input sizes a read or copy of a fixed-size buffer, is it compared with the buffer's size first?"""


def suffix() -> str:
    return PROMPT_SUFFIX_TEXT if ENABLED else ""


def addendum() -> str:
    return "\n\n" + CHECKLIST if ENABLED else ""
