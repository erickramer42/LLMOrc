## Fortieth Measurement: F5 Run; It Does Not Ship

**Date: 2026-12-06.** The F5 run of the
[Fortieth Measurement](m40-read-accuracy.md): a failing test for each
code-file blocker.

**What ran.** For each of the 12 code-file blockers in
[the fixture](../../fixtures/m40_audit/findings.json), one reader, a
fresh session, was given the finding (file, line, quoted code, claim)
and a read-only checkout at its head, and no label. It wrote one test
that asserts what the claim says is correct, so that the test fails at
the head if the defect is there, and named the test executable it
belongs to. It could not build or run the test. Each test was built
once at its head, without edits, and run there:
- **C++.** Havne configured core only (`HAVNE_BUILD_CORE_ONLY`), the
  test file appended to its executable's source list, built in Release
  and run through ctest by its GoogleTest name.
- **QML.** a52's file is in the app, so its head is configured with Qt
  and its test is a `tests/qml/tst_*.qml` case of `test_qml`, run
  offscreen.
- **Build notes.** a48's reader asked for the `havne-cli` sources in
  `test_cli` to link the function it calls; that was added as asked.
  GoogleTest's sources sit under each checkout's `third_party/`, which
  Havne's warnings check requires.

A blocker is demonstrated when its test compiles and fails on an
assertion. These rules were set before the first build. The outcomes
and each first failing assertion, verbatim, are in
[the results](../../fixtures/m40_f5/results.json).

**Result.**

| Label | Blockers | Compile | Fail on an assertion | Demonstrated |
|---|---|---|---|---|
| `real` | 9: a4, a5, a26, a27, a28, a47, a48, a49, a52 | 9 | 9 | 9 |
| `false` | 3: a20, a23, a24 | 3 | 2: a20, a23 | 2 |

- **`real`.** All 9 tests fail on an assertion that names the claimed
  defect: for example a4's `vehicle_for("serial:SN1", ...)` returns
  `refused` where the test expects `ok`, and a52's panel enables the
  start of a kernel-assisted read before the parked tick.
- **`false`, demonstrated.** Both tests assert the claim's idea of the
  right behavior where the code does otherwise on purpose. a20's test
  expects no backups folder after `cli::pick_journal_folder(true, ...)`,
  but a flash makes its folder at connect by design and an existing
  test pins that. a23's test expects `span_us` to move to a refused
  reply's time, but `sim_recording.h` documents `span_us` as "the last
  kept reply's time". A failing test shows that the code differs from
  the claim, not that the claim is right.
- **`false`, not demonstrated.** a24's test, a new store file under
  umask 002, expects mode 0600 and passes at the head.

**Prediction against the result.** (4) F5 demonstrates 2 of the 3
`false` blockers, against at most 1: missed. It demonstrates 9 of the
9 `real` ones, within at least 5.

**Ship rule, applied.** (4) F5 demonstrates 2 `false` blockers, more
than 1: it does not ship. No `real` blocker went undemonstrated, so
none is reported with why. The board judge and `JUDGE_VERSION`
(`j11-addressed-text`) are unchanged; no gate is written.

**What this cannot say.** Three `false` blockers are a small sample: one
fewer demonstrated would have shipped F5. A test written from the claim
encodes the claim's expectation, so F5 separates a claim from the code
but not a defect from a design choice; a gate would need the expected
behavior checked against the project's stated rules, which F5 does
not do. The 9 `real` tests were not run at a head with the fix, so a
test that fails for a reason beside the defect would still count.
