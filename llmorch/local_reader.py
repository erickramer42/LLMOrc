"""The combined local-reader setting (M-69, M-72): one switch for lean computed facts, a class checklist at the end of the reviewer prompt and comment-tolerant quote matching; off unless LLMORCH_LOCAL_READER_COMBINED=1."""

import os

ENV = "LLMORCH_LOCAL_READER_COMBINED"
ENABLED = os.environ.get(ENV, "") == "1"
PROMPT_SUFFIX_TEXT = "+combined6"
PACK_FORMAT = "f11-diff-facts-lean-flow-unread-base"
CHECKLIST = """CLASS CHECKLIST:
Ask these five questions of the changed code. Report a defect as a blocker only when added or kept code shows it, and quote that code; when the code does not show it, say nothing about the question. Questions 2, 4 and 5 apply only where a DIFF FACTS line names their pattern; with no such line, skip them.
1. Scaling past a limit: where a value is scaled up (doubled, multiplied, stepped) and a limit is tested, is the test made before the scaling, so the scaled value can pass the limit for one step?
2. Count before status (DIFF FACTS "count before status"): the fact line shows the order, so state a defect here plainly, as what the code does with the count under an error status, with no potentially, may, might or could. Is the count acted on before the status is checked, so a count left unset or stale under an error status is read as data?
3. Started before owned: where a worker, session or callback is started on one thread for an owner that lives on another, can the owner be destroyed before it has taken the worker over, leaving the worker running against a freed owner?
4. Total that never resets (DIFF FACTS "running total against a cap"): once the total reaches the cap, is every later item dropped until the total is set to 0 again, including the code that would report the drops?
5. Length from input (DIFF FACTS "unchecked length"): can that length make the read or copy run past the fixed-size buffer?"""


def suffix() -> str:
    return PROMPT_SUFFIX_TEXT if ENABLED else ""


def addendum() -> str:
    return "\n\n" + CHECKLIST if ENABLED else ""
