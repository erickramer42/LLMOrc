## Hedge Check j6 (2026-10-22)

**Decision:** the hedge check reads a reviewer blocker without its
quote. Since v9 a blocker carries the code it quotes, and through j5
the regex read the whole flattened blocker. So a hedge word in quoted
code, such as a `// may be null` comment, demoted a verified blocker.
From j6 the regex reads every field but the quote. Plain-string
blockers, the engineer's included, are read whole as before. This is
the minimum of backlog #12: the hedge check reads the claim, not the quote.

**Replay over the records with quoted blockers** (arms G and G3):
- **No kept blocker can change.** The check reads less text than
  before, so it can only demote fewer blockers.
- **G has no hedge demotions.**
- **G3 has one,** 2eb07e #h1: "...potentially accessed from QML/GUI
  thread...". The hedge word is in the claim, so j6 demotes it too.

No recorded result changes.

**Decision on the rest of #12 (2026-10-22): no exemption.** If the
reviewer hedges, the claim is not a blocker. A verified quote does not
change that, and neither does a line citation, so the citation-gated
rule checked on 2026-10-10 is not adopted either. The reasons:
- **A quote proves the code exists, not that the claim holds.** The
  hedge is the reviewer saying it has not shown the violation.
- **The data agrees.** An exemption would have kept 2eb07e #h1, a
  false `m_guiNotifyCount` race between two GUI-thread accesses (tenth
  measurement). It is the only hedge demotion under v9.

**The cost is accepted.** A true claim stated with a hedge, like the
one in the N=3 measurement, becomes a question. It stays in the
record, and the verdict is APPROVED_WITH_OPEN_QUESTIONS, not a clean
approval. Backlog #12 is closed.
