# Measurements 72 and after

The measurements from M-72: each prediction as registered, the result and the decision.

## M-72: The Combined Local Reader With Flow Facts and a Comment-Tolerant Quote Match on Corpus v2

Status: Registered 2026-12-23 and amended once on 2026-12-23, before any sample: the count-before-status line quotes the call's
code with its comments and strings blanked, so pack and prompt label move to `f9-diff-facts-lean-flow-code` and `+combined3`;
prediction and ship rule are unchanged. No sample yet.
Registered: db97ead368c42058f54b8d6c08ebf72ccca190ad
Amended: 9fc1bff3db205a86d711abbc01f1bd46d94b089a

Question: do the fixes for [M-69](measurements-61-on.md#m-69-the-combined-local-reader-on-corpus-v2)'s miss lift the combined local reader to M-69's
ship rule on corpus v2? M-69's causes, from its records and labels: (1) the checklist questions with a DIFF FACTS line (1 and 5)
found their bug in 5 of 5 runs, the three without one in at most 1 (`count_under_error` 0, `start_before_gui_owns` 1,
`cumulative_gate_freeze` 0); (2) question 5, asked of every diff, drew 3 stored false blockers on `ecu_support` (`request[0]` of a
fixed-size array) and 2 evidence-demoted ones on `scheduler`; (3) three valid items were evidence-demoted only for a comment their
quote left out, added or rewrote (c34dc2 #e1 `count_under_error`, 098384 #e1 `start_before_gui_owns`, bf77a6 #e1
`frame_count_race`).

One configuration, `LLMORCH_LOCAL_READER_COMBINED=1` as
[ADR-0166](pr-reviews.md#adr-0166-one-setting-combines-lean-computed-facts-a-class-checklist-and-a-comment-tolerant-quote-match-for-the-local-reader-off-by-default)
reads: pack `f9-diff-facts-lean-flow-code`, which adds a count-before-status line and a running-total line (on corpus v1 and v2 they
appear on `loader_count` and `marshaling` only); prompt label `+combined3`, where questions 2, 4 and 5 apply only where their fact
line appears; judge `j16-comment-tolerant-quotes`. The rest as M-69: `LLMORCH_PACK_FACTS_REPO` naming the Havne clone, gates G1+G2,
the M-41 first stage, 9 corpus v2 fixtures topped up to 5 first attempts each (retries excluded), 45 in all. Items are labeled from
`corpus score`'s unlabeled listing before the labeled score runs, by an Opus-family model under M-69's rules, a bias the result
carries. Every fix is fitted on v2, so a v2 number is tuned-on evidence, not held-out; corpus v3 stays unopened.

Tuning (no model, exploratory): j16 replayed on the 819 labeled first attempts of corpus v1, M-41, M-46, M-48 and M-69 keeps 28
more items past the evidence check, 7 valid (2 of them then hedge-demoted) and 21 false (3 hedge-demoted). On M-69's records alone
it adds one valid stored blocker (098384, `start_before_gui_owns`) and one false one (f449ba): valid share 19 of 33 to 20 of 35,
stored mean recall 0.291 to 0.309. The hedge units and judge cases pass with it on, 20 of 20.

Prediction (before any sample): valid share of stored blockers, pooled, 50 to 75% (M-69 58%); mean recall over the eleven known
bugs 0.32 to 0.45 (M-69 0.291); false blockers per run 0.15 to 0.45 (M-69 0.311); stored blockers per run on the two clean fixtures
0.0 to 0.4 (M-69 0.40); per class, runs of 5 whose stored blocker finds the bug: `count_under_error` 1 to 4, `cumulative_gate_freeze`
2 to 5, `start_before_gui_owns` 1 to 3, `backoff_overshoot` and `payload_length_unclamped` 4 or 5 each, `decode_length_8` and
`frame_count_race` no lower than M-69's 3 and 2 minus one run each; stored blockers raising question 5 off `marshaling` in 0 to 2
runs; the count-before-status line in every `loader_count` record, the running-total line in every `marshaling` record, and neither
in any other record.

Ship rule: M-69's: valid share at least 50%, mean recall over eleven at least 0.35, false blockers per run at most 0.6 and at least
two of the three checklist-only classes (`count_under_error`, `start_before_gui_owns`, `cumulative_gate_freeze`) found in 2 or more
runs each. All met: the setting is a candidate for one measurement on corpus v3 (held out), nothing ships from this entry, and j16
stays inside the setting. Otherwise not a candidate, and the result says per cause (the two fact lines, question 5's gating, j16)
what it changed against M-69, so a fix that did not work can be cut alone.
