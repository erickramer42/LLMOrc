"""Havne's agent prompts and PROMPT_VERSION, read from profiles/havne (ADR-0016); an edit to a text there bumps the profile's prompt_version."""

from llmorch import pack_facts, profiles, ui_copy_prompt

# v5.1 (2026-10-21): same templates as v5; the retrieved pack changed
# (all identifiers matched, full typedef declarations + doc comments,
# comment-free call-site summaries, word-boundary clipping, no empty pack).
# v5.2 (2026-10-22): pack format f2-sections. Empty section headers are
# dropped, related call sites no longer need a direct call site, and
# truncation measures the real pack length. The bridge fixture's pack is
# byte-identical to v5.1's, so runs on it stay comparable.
# v6 (2026-10-22): the diff is authoritative over the context pack. The
# template and pack no longer say "ground truth" or "verified facts"; pack
# entries the diff removes are omitted and named (pack format f3).
# v7 (2026-10-22, ADR-0002 arm H): the reviewer's ban on hedged language
# in blockers was removed. Not supported (the reviewer did not hedge more),
# so reverted.
# v8 (2026-10-22, ADR-0002 arm G): built on the v6 text. Each reviewer
# blocker quotes its evidence from the diff; adjudication moves blockers
# whose quote is not in the named file to questions (judge j3).
# v9 (2026-10-22, ADR-0002 arm G3): the quote must be code as it reads
# after the change; removed lines are not evidence (judge j4).
# v10 (2026-10-22, ADR-0002 eleventh measurement): the
# transcript protocol, all in debate.py. The diff and context are fenced
# as data, truncated context is marked, and the previous round's replies
# go in a CRITIQUES section instead of the proposal: every channel but nits,
# the last round only, each point kept only if the code shows it.
# Measured, never the default.
# v10.1 (2026-10-22): v10's fence and truncation marker, with v9's
# feedback. The CRITIQUES section kept the race but dropped the in-flight
# gate and ran away more often, so it was not shipped.
# v10.2 (2026-10-23, ADR-0002 "Unknown-Layer Note v10.2"): input with no file path
# gets the unknown-layer note instead of no layer note. Input with a path
# is sent exactly as under v10.1, so the bridge fixture's runs compare.
# v11 (2026-10-23, ADR-0002 twelfth measurement): the
# candidate CRITIQUES section, revised. A reviewer blocker stands unless
# the code contradicts it, its checked quote is not searched for again,
# and a removal-caused defect is quoted from the code left unprotected.
# Only the pair measurement's candidate arm sent it, as the twelfth
# measurement's samples.
# v11.1 (2026-10-23, ADR-0002 twelfth measurement): v11 measured as not
# worse than v9's feedback and shipped. From round 2 on a debate sends
# the previous round's replies in the CRITIQUES section, the last round
# only, engineer blockers included, and the proposal stays the author's
# text. Round 1 is unchanged. The pair measurement's V9_ARM keeps the
# old format for comparison.
# v12 (2026-10-24, ADR-0002 seventeenth measurement; NOT SHIPPED): the
# repair pass. In round 1, a reviewer blocker demoted because its quote
# was not found is offered back in one repair call (REPAIR_TEMPLATE);
# the reviewer may give a new quote, never a new claim. Measured paired on
# archived replies, it recovered 2 of 31 valid items: most calls ran away
# or re-reviewed. Debates never send it and stay v11.1; its code and
# REPAIR_VERSION, which its records carry, are in eval_harness/repair.py.
# v14 (2026-10-25, ADR-0002 nineteenth measurement; NOT SHIPPED): the
# quote rule. The schema no longer asked for "the code that shows it"; a
# quote was post-change lines only, never a removed line or an ellipsis,
# and a removal-caused defect quoted the line that now runs without the
# removed code, with one example. Corpus recall rose 0.05 against the
# 0.10 bar and bridge race recall fell 0.23, so the v11.1 text is back.
# The v14 text is in the ADR.
# v15 (2026-10-26, ADR-0002 twentieth measurement; NOT SHIPPED): the
# v11.1 text with pack format f4, whose FIELD DEFINITIONS AND WRITERS
# section showed member declarations and unchanged writer functions.
# poll_override FPs per review rose 1.33 -> 1.67 and the bridge's 0.18 ->
# 0.60, so pack f3 and the earlier indexes are back. The f4 code is in
# commit d4beb83.
# v16-per-file-layers (2026-10-26, ADR-0002 twenty-first measurement)
# sent each file's layer and each layer's rules for a multi-file diff.
# Not shipped: bridge FPs per review rose 0.105 -> 0.333 against a 0.205
# bar, and poll_override's invariant-elsewhere claims did not fall. The
# v16 code is in commit 56252be.
_HAVNE = profiles.load()


def prompt_version(facts: bool) -> str:
    """PROMPT_VERSION for a read with the pack's computed facts on or off."""
    return _HAVNE.prompt_version + pack_facts.prompt_suffix(facts) + ui_copy_prompt.suffix()


PROMPT_VERSION = prompt_version(pack_facts.ENABLED)
AUTO_ENGINEER_PROMPT = _HAVNE.engineer
REVIEWER_SYSTEM = _HAVNE.reviewer
HEADER_SCOPE_CLAUSE = _HAVNE.header_scope
IMPL_SCOPE_CLAUSE = _HAVNE.impl_scope
