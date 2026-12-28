"""The combined local-reader setting (M-69, M-72) and its opt-in arms (ADR-0166): lean computed facts, a class checklist, comment-tolerant quotes; M-19's quote rule, removed-line quotes, kept removed-only pack entries, question 2 without its plain-claim clause (M-82); off unless LLMORCH_LOCAL_READER_COMBINED=1."""

import os

ENV = "LLMORCH_LOCAL_READER_COMBINED"
ENABLED = os.environ.get(ENV, "") == "1"
REMOVED_LINES_ENV = "LLMORCH_LOCAL_READER_REMOVED_LINE_QUOTES"
KEEP_REMOVED_PACK_ENV = "LLMORCH_LOCAL_READER_KEEP_REMOVED_PACK"
REMOVED_LINE_QUOTES = ENABLED and os.environ.get(REMOVED_LINES_ENV, "") == "1"
KEEP_REMOVED_PACK = ENABLED and os.environ.get(KEEP_REMOVED_PACK_ENV, "") == "1"
REMOVED_LINES_SUFFIX = "+removed-lines1"
KEEP_REMOVED_PACK_SUFFIX = "+keep-removed1"
HEDGE_BAN_OFF_ENV = "LLMORCH_LOCAL_READER_HEDGE_BAN_OFF"
HEDGE_BAN_OFF = ENABLED and os.environ.get(HEDGE_BAN_OFF_ENV, "") == "1"
HEDGE_BAN_OFF_SUFFIX = "+hedge-ban-off1"
PROMPT_SUFFIX_TEXT = ("+combined6" + (HEDGE_BAN_OFF_SUFFIX if HEDGE_BAN_OFF else "")
                      + (REMOVED_LINES_SUFFIX if REMOVED_LINE_QUOTES else "")
                      + (KEEP_REMOVED_PACK_SUFFIX if KEEP_REMOVED_PACK else ""))
PACK_FORMAT = "f11-diff-facts-lean-flow-unread-base" + (KEEP_REMOVED_PACK_SUFFIX if KEEP_REMOVED_PACK else "")
JUDGE_SUFFIX = REMOVED_LINES_SUFFIX if REMOVED_LINE_QUOTES else ""
REMOVED_FIELD = ('"the code that shows it, copied exactly from the CODE DIFF from one side of one hunk: as it reads '
                 'after the change, or the removed lines"')
REMOVED_RULE = """- Every blocker quotes the code that shows the violation, copied exactly,
  without the leading '+', '-' or space, from one side of one hunk: either as it
  reads AFTER the change (unchanged or added lines), or, when the problem is
  caused by a removal, the removed lines themselves (with unchanged lines around
  them if needed), such as a check or guard the change deletes, and then the
  claim says the change removes or deletes them. Never mix removed and added
  lines in one quote. Blockers are checked mechanically: a blocker whose quote
  is not found on one side of that file's diff, or that quotes removed lines in
  a claim that does not say they are removed, is moved to questions."""
CHECKLIST = """CLASS CHECKLIST:
Ask these five questions of the changed code. Report a defect as a blocker only when added or kept code shows it, and quote that code; when the code does not show it, say nothing about the question. Questions 2, 4 and 5 apply only where a DIFF FACTS line names their pattern; with no such line, skip them.
1. Scaling past a limit: where a value is scaled up (doubled, multiplied, stepped) and a limit is tested, is the test made before the scaling, so the scaled value can pass the limit for one step?
2. Count before status (DIFF FACTS "count before status"): the fact line shows the order, so state a defect here plainly, as what the code does with the count under an error status, with no potentially, may, might or could. Is the count acted on before the status is checked, so a count left unset or stale under an error status is read as data?
3. Started before owned: where a worker, session or callback is started on one thread for an owner that lives on another, can the owner be destroyed before it has taken the worker over, leaving the worker running against a freed owner?
4. Total that never resets (DIFF FACTS "running total against a cap"): once the total reaches the cap, is every later item dropped until the total is set to 0 again, including the code that would report the drops?
5. Length from input (DIFF FACTS "unchecked length"): can that length make the read or copy run past the fixed-size buffer?"""
PLAIN_CLAIM_CLAUSE = (", so state a defect here plainly, as what the code does with the count under an error status, "
                      "with no potentially, may, might or could")


REMOVAL_ENV = "LLMORCH_LOCAL_READER_REMOVAL_QUOTES"
REMOVAL_QUOTES = ENABLED and os.environ.get(REMOVAL_ENV, "") == "1"
REMOVAL_SUFFIX_TEXT = "+removal-quotes1"
QUOTE_FIELD = ('"the code that shows it, copied exactly from the CODE DIFF as it reads after the change"',
               '"the code as it reads after the change, one line or adjacent lines, copied exactly from the CODE DIFF"')
QUOTE_RULE = ("""- Every blocker quotes the code that shows the violation as it reads AFTER the
  change: unchanged or added lines, copied exactly, without the leading '+' or
  space. Removed lines no longer exist and are not evidence; if the problem is
  caused by a removal, quote the code after the change that the removal leaves
  broken or unprotected. Blockers are checked mechanically: a blocker whose
  quote is not found in that file's code after the change is moved to
  questions.""", """- Every blocker quotes the code AFTER the change: an unchanged or added line,
  copied exactly, without the leading '+' or space. Quote one line, or lines
  that are adjacent after the change. Never include a removed ('-') line, and
  never shorten a quote with '...'.
- A removal can be the violation. Then the claim names what was removed, and
  the quote is the line after the change that now runs without it: the call,
  use or path the removed code checked or protected. A removed line is never
  the quote, even when its removal is the problem. For example, if the diff
  removes "if (handle == NULL) return ERR_INVALID;", quote the line that now
  runs unchecked, such as "handle->close(handle);".
- Blockers are checked mechanically: a blocker whose quote is not found in
  that file's code after the change is moved to questions.""")


def suffix() -> str:
    if not ENABLED:
        return ""
    return PROMPT_SUFFIX_TEXT + (REMOVAL_SUFFIX_TEXT if REMOVAL_QUOTES else "")


def quote_rule(reviewer: str) -> str:
    """The reviewer text, with M-19's removal-quote field and rule, or the removed-line ones, in place of the shipped ones when that setting is on."""
    if REMOVAL_QUOTES and REMOVED_LINE_QUOTES:
        raise ValueError(f"{REMOVAL_ENV}=1 and {REMOVED_LINES_ENV}=1 each replace the quote rule: set one")
    if not (REMOVAL_QUOTES or REMOVED_LINE_QUOTES):
        return reviewer
    pairs = ((QUOTE_FIELD, QUOTE_RULE) if REMOVAL_QUOTES
             else ((QUOTE_FIELD[0], REMOVED_FIELD), (QUOTE_RULE[0], REMOVED_RULE)))
    env = REMOVAL_ENV if REMOVAL_QUOTES else REMOVED_LINES_ENV
    for old, new in pairs:
        if reviewer.count(old) != 1:
            raise ValueError(f"{env}=1 needs the shipped quote text once in the reviewer prompt: {old[:60]!r}")
        reviewer = reviewer.replace(old, new)
    return reviewer


def checklist() -> str:
    """The class checklist; with the hedge-ban-off setting (M-82), question 2 without its plain-claim clause and nothing else changed."""
    if not HEDGE_BAN_OFF:
        return CHECKLIST
    if CHECKLIST.count(PLAIN_CLAIM_CLAUSE) != 1:
        raise ValueError(f"{HEDGE_BAN_OFF_ENV}=1 needs the plain-claim clause once in the checklist")
    return CHECKLIST.replace(PLAIN_CLAIM_CLAUSE, "")


def addendum() -> str:
    return "\n\n" + checklist() if ENABLED else ""
