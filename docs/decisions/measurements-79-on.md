# Measurements 79 and after

The measurements from M-79: each prediction as registered, the result and the decision.

## M-79: A Screen of Ten Local Reviewer Models on Corpus v2

Status: Registered 2026-12-26, before any sample. The run waits on a GPU night window (23:00 to 04:00) after this entry merges; the
squash commit on origin/dev that lands this entry is cited on the Registered line below in a follow-up once this lands. The design is the one the pull request of `test/corpus-v2-model` (#298) proposed,
with n=5 per fixture and the early stop, as the owner decided 2026-12-26. No sample yet.
Registered: 13f2ac57cd0b282721155e381b5ebe8002031063

Question: does any local model that fits a 12 GB GPU beat laguna-xs-2.1, the current reviewer, on corpus v2 under the combined local
reader, at a lower wall time? Laguna's baseline is the control below (M-76's records). For scale only,
[M-72](measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2)
measured laguna at valid share 48.8%, mean recall 0.309 and 0.489 false blockers per run, with a median wall time of 75 s; it
runs with CPU offload, since its weights (20 GB) do not fit. A model that fits runs faster per sample, so the screen asks which of
the ten, if any, reaches M-72's ship rule.

Models: six already pulled, `laguna-xs-2.1`, `gemma4-12b-ctx24k`, `gpt-oss:20b`, `qwen3-coder:30b`, `qwen3.8` and
`nemotron-3.5-lightning:30b`, and four 12 GB models pulled 2026-12-26, `mimo-v2.6:9b`, `qwen3.5:9b`, `ministral-3:14b` and
`granite4.2:8b`. By `ollama list` on 2026-12-26 only `gemma4-12b-ctx24k` (8.0 GB) of the six fits 12 GB before the 24576-token
cache; the other five offload to CPU (`gpt-oss:20b` 13 GB, `qwen3.8` 17 GB, `qwen3-coder:30b` 18 GB, `laguna-xs-2.1` 20 GB,
`nemotron-3.5-lightning:30b` 25 GB). The four new models were not in that list when this was registered, so their sizes are not
recorded here; the run lists them first. [Usage](../usage.md) has the Modelfile step for each new model's 24576 variant, not run.

Control: the records of
[M-76](measurements-72-on.md#m-76-the-combined-local-reader-with-a-plain-count-claim-and-gates-that-read-the-base-files-on-corpus-v2)
(laguna, combined reader, gates reading the base files), not M-72's, which ran prompt `+combined5`, judge `j35` and gates that read
no files. The screen runs at M-76's commit or later with byte-identical prompt, pack and judge versions, checked from each record's
metadata; a record at another version is not kept.

Configuration: `LLMORCH_LOCAL_READER_COMBINED=1` at the dev commit the run starts from, which holds the prompt, pack and judge
M-76 registers (`+combined6`, `f11-diff-facts-lean-flow-unread-base`, `j37-comment-state-hosted-refuted`); `LLMORCH_PACK_FACTS_REPO`
naming the Havne clone, gates G1+G2, the M-41 first stage, hosted check off, `--reviewer-model NAME` per model, each record
showing `files_read` above 0 and the model under `models_used.code_reviewer`. The 9 corpus v2 fixtures (`docs/fixtures/corpus_v2.json`),
first attempts only, retries excluded. Labels as M-72: an Opus-family model under M-69's rules and classes, from `corpus score`'s
unlabeled listing before the labeled score runs, scored blind to the model: the model name is stripped from the listing before
labeling. Laguna runs in the screen too, so each model is compared with laguna's reads under one prompt, and laguna's screen reads
are checked against the control above. v2 numbers are tuned-on evidence, so the screen ranks; corpus v3 stays unopened.

Sample, in two stages:

1. Smoke, 1 first attempt per fixture (9 reads per model). A model is dropped when more than 2 of its 9 reads fail closed, hit the
   `NUM_PREDICT` cap or are refused, or when its median wall time is over 225 s (3 times laguna's 75 s).
2. Survivors take 5 first attempts per fixture (45 reads, M-72's size); the smoke's reads count toward the 45 as the first
   attempt per fixture, and no smoke read is dropped or redone. After 3 per fixture
   (27 reads) a model is stopped when its mean recall over the eleven known bugs is under 0.20 and its false blockers per run are
   over 0.6; otherwise it runs to 45.

Measures: per model, the number of reads, reads that fail closed, hit the cap or are refused, median wall time, valid share of stored
blockers, mean recall over the eleven known bugs, false blockers per run, stored blockers per run on the two clean fixtures, and
per class the runs whose stored blocker finds the bug (`count_under_error`, `start_before_gui_owns`, `cumulative_gate_freeze`).

Prediction (before any sample): no 12 GB model meets M-72's ship rule. At least one of the four new 12 GB models passes the smoke
with a median wall time under half of laguna's median in the same screen (about 37 s against M-72's 75 s). Basis: a model whose
weights fit 12 GB runs with no CPU offload and so replies faster than laguna, which offloads; an 8 to 14 B model has found fewer of
the checklist-only bugs than laguna did (1, 0 and 0 runs in M-72), so recall is the line it is expected to miss.

Ship rule: M-72's, per model: valid share of stored blockers at least 50%, mean recall over the eleven at least 0.35, false blockers
per run at most 0.6, and at least two of the three checklist-only classes found in 2 or more runs each, on the full 45 reads. A
model that meets all four is a candidate for the one held-out measurement on corpus v3. Selection, named before any sample: at most
one model goes to that run, the one that meets the ship rule with the highest mean recall; a tie goes to the lowest false blockers
per run, then to the lowest median wall time. Nothing ships from this entry and the reviewer stays laguna. Otherwise the result lists, per model, the stage it stopped at and why, so a model that failed the smoke on wall time
and one that failed on recall are told apart.
