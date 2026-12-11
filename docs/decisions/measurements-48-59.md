# Measurements 48 and after

The review pipeline's measurements from M-48: each prediction as registered, the result and the decision.

## M-48: Fewer Computed Facts in the Pack on Corpus v2

Status: Registered, not run; the sample needs a separate go, since it holds the GPU.
Registered: the commit that adds this entry; the result entry cites its sha.

Question: [M-46](measurements-37-47.md#m-46-computed-facts-in-the-pack-on-corpus-v2) did not ship the `DIFF FACTS` section.
The length fact (`payload_length_unclamped`) led to finds in 4 of 5 runs and the cap check (`backoff_overshoot`) in 2 of 5. The
loader fact (guard moved deeper) and the scheduler fact (guard demoted) fired in every run they applied to and led to no finds, and
the profile fact named the removed `sched_mode` guard, not the `parse_query` rejection `poll_needs_filter_at_parse` is about.
[ADR-0069](pr-reviews.md#adr-0069-computed-facts-in-the-reviewers-pack-off-by-default) now cuts the moved-deeper and demoted
kinds, and the sibling fact leads with the guard the base file keeps and names its function (pack `f6-diff-facts`, prompt label
`+diff-facts2`). Does the smaller set reach the owner's ship rule? M-41's first stage with `LLMORCH_PACK_FACTS=1` and
`LLMORCH_PACK_FACTS_REPO` naming the Havne clone (the profile fact needs the base file), 9 corpus v2 fixtures by 5 runs; a
fixture is topped up until it has 5 first attempts, since retries are excluded, so 45 first attempts. Targets:
`backoff_overshoot`, `payload_length_unclamped`, `poll_needs_filter_at_parse`. Items are labeled before `corpus score` runs, as in
M-46; restating a fact without its consequence is no find. The labeler is an Opus-family model, a bias the result carries.

Prediction (2026-12-11, before any sample): target recall, the mean over the three targets of the share of their runs with a
stored blocker that finds the bug, 0.25 to 0.55 (M-46: `backoff_overshoot` 2 of 5, `payload_length_unclamped` 4 of 5,
`poll_needs_filter_at_parse` 0); `payload_length_unclamped` found in 0.6 to 1.0 of runs, `backoff_overshoot` 0.2 to 0.6,
`poll_needs_filter_at_parse` 0 to 0.4; mean recall over all eleven known bugs 0.22 to 0.33 (M-46: 0.255; the cut facts found
nothing, so it should not fall for their loss, and `count_under_error` and `poll_ignored` stay near 0); valid share of stored
blockers 35 to 55% (M-46: 46%); false blockers per run, all fixtures, 0.35 to 0.75 (M-46: 0.475); stored blockers per run on the
two clean fixtures 0.4 to 0.8 (M-46: 0.60, no facts there); the cap, length and profile facts fire in every run of their fixture
and the loader and scheduler fixtures get none.

Ship rule (the owner's): target recall at least 0.40, all-bug recall at least 0.25, false blockers per run at most 0.6, and valid
share at least 32%. All four met: facts on by default for the local reviewer, with the `PACK_FORMAT_VERSION` and `PROMPT_VERSION`
change this entry's build already made. Otherwise not shipped, and the result lists per fact kind whether it fired and whether a
run found its bug.
