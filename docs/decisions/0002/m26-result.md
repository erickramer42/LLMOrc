## Twenty-Sixth Measurement: The Checks Do Not Separate a Strong Reviewer's Findings

**Date: 2026-12-06.** The result of the Twenty-Sixth Measurement
([m26-other-reviewers-findings.md](m26-other-reviewers-findings.md)),
scored after every finding was labeled.

**What ran.** 158 records, `coach_artifacts/measurement_outside_*.json`:
the control C (7 reviews in each arm, 22 findings), S
(`claude-opus-5-5`, 45 reviews in each arm, 597 findings) and L
(`gpt-oss:20b`, 27 reviews in each arm, 76 findings), on corpus v2's
nine fixtures. Scored with `python -m eval_harness.outside score` under
judge `j11-addressed-text`; the same records and labels scored under
`j8-claim-quote-linkage`, the judge when the measurement was
registered (`6f09499`), give every measure below unchanged.

**Labels.** All 695 findings, in `eval_harness/outside_labels.json`,
drafted twice and reviewed by hand as the 2026-11-27 amendment sets
out. The hand review decided 159 of S's 597 findings and changed 28
labels; it decided 2 of L's 76 and changed none.

**Usable reviews.** All 90 of S's. L: 16 of 27 in arm N and 17 of 27
in arm Q; all 21 unusable replies hit the 12,288-token output cap
(marshaling 6 of 6, coalescing 5 of 6, backoff 5 of 6).

**Result.**

| | Findings | P_all | P_kept | K_v | K_f | D | R_all | R_kept | Claim rule |
|---|---|---|---|---|---|---|---|---|---|
| C, arm N | 11 | 1.000 | none kept | 0.000 | | | 1.000 | 0.000 | not applicable |
| C, arm Q | 11 | 1.000 | 1.000 | 1.000 | | | 1.000 | 1.000 | not applicable |
| S, arm N | 347 | 0.314 | 0.354 | 0.321 | 0.269 | 0.052 | 0.745 | 0.273 | fails |
| S, arm Q | 250 | 0.380 | 0.374 | 0.926 | 0.948 | -0.022 | 0.709 | 0.709 | fails |
| L, arm N | 52 | 0.038 | 0.000 | 0.000 | 0.200 | -0.200 | 0.125 | 0.000 | fails |
| L, arm Q | 24 | 0.125 | 0.333 | 1.000 | 0.286 | 0.714 | 0.250 | 0.250 | holds |

Outcomes, valid and false:

| | Valid | False |
|---|---|---|
| S, arm N | kept 35, quote 74 | kept 64, quote 162, hedge 8, link 4 |
| S, arm Q | kept 88, hedge 6, link 1 | kept 147, link 7, hedge 1 |
| L, arm N | quote 2 | kept 10, quote 34, hedge 4, link 2 |
| L, arm Q | kept 3 | kept 6, quote 6, hedge 8, link 1 |

False findings per usable review on the two clean fixtures, before and
after the checks: S arm N 2.2 to 1.4, S arm Q 1.0 to 1.0, L arm N 2.0
to 0.2, L arm Q 1.0 to 0.17.

**The control.** Arm Q: all 11 known-true findings kept. Arm N: all 11
end `quote`; each cites a line and quotes no code.

**Prediction against the result.**

| | prediction | result |
|---|---|---|
| C, arm Q | 10 of 11 kept, `poll_needs_filter_at_parse` demoted | missed: 11 of 11 kept |
| C, arm N | at most 1 of 11 kept | hit: 0 kept |
| S, arm Q | P_all 0.55-0.75 | missed: 0.380 |
| | 85% or more of quotes verify | hit: all 250 pass the quote check |
| | hedge demotes 20-40% | missed: 7 of 250 (3%) |
| | D -0.10 to +0.15; claim fails | hit: -0.022; fails |
| S, arm N | 70% or more end `quote` | missed: 236 of 347 (68%) |
| | D -0.10 to +0.10; claim fails | hit: 0.052; fails |
| L, arm Q | P_all 0.30-0.50 | missed: 0.125 |
| | 20-40% of quotes fail, mostly false | hit: 6 of 24, all false |
| | D >= 0.20; claim holds | hit: 0.714; holds |
| L, arm N | 70% or more end `quote` | missed: 36 of 52 (69%) |
| | claim fails | hit |
| R_all | S 0.50 or more; L 0.25-0.45 | S hit (0.745, 0.709); L arm Q 0.250 hit, arm N 0.125 missed |
| Line-number trigger | fires | missed: does not fire |

**Rules, applied.**
1. **Claim rule.** It fails for S in both arms and for L in arm N.
   S's arm Q keeps 93% of its valid findings and 95% of its false ones:
   a strong reviewer's false findings quote real code and name it, so
   the checks keep them as readily as its valid ones. In arm N the
   quote check demotes most of both, and R_kept falls to 0.273. The
   claim holds for L in arm Q (P_kept - P_all 0.208, D 0.714, R_kept
   equal to R_all) on 24 findings, 3 of them valid. The docs give these
   numbers; they may say the checks raise precision only for
   `gpt-oss:20b`'s quoted findings, on that sample.
2. **Line-number trigger.** Does not fire. Arm N's 76 valid findings
   that end `quote` (S 74, L 2) all carry a quote under conversion rule
   `n1`, so none counts as citing a line with no quote. 50 of S's 74
   carry a file path or `path:line` code span as their only quote: the
   rule's longest-inline-span fallback takes it, and no such text is in
   the code. ADR-0005's remedy is not registered as a judge change.
3. **No hedge exemption.** The hedge check demoted 6 valid findings,
   all S arm Q: 2 `frame_count_race`, 1 `real-other`, 3 `unlisted`.
   `HEDGE_PATTERNS` is unchanged.

Nothing ships: no judge, prompt or check changes.
