"""Tests of the combined local-reader setting (M-69, M-72): off is byte-identical, on adds lean facts, the class checklist and the comment-tolerant judge, and the checklist names classes in general words; M-19's removal quotes under it change only the quote field, the quote rule and the prompt version; the removed-line and kept-pack arms are byte-identical off and carry their own suffixes on."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

from llmorch import adjudication, local_reader, pack_facts
from llmorch.adjudication import HEDGE_PATTERNS

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "docs" / "fixtures"
PROBE = """
import hashlib
import json
from llmorch import adjudication, debate, hosted_check, profiles, pack_facts, retrieval, reviewer_prompt
p = profiles.load()
INDEX = {"files": [{"path": "core/x.cpp", "layer": "core", "purpose": "Reads msg and delivers it."}],
         "types": [], "constants": [], "callsites": []}
TEXTS = [p.reviewer_prompt(False), p.reviewer_prompt(True), p.engineer, hosted_check.INSTRUCTIONS,
         retrieval.build_context_pack(FLOW_DIFF, INDEX)[0]]
print(json.dumps({"prompt": reviewer_prompt.PROMPT_VERSION, "pack": retrieval.PACK_FORMAT_VERSION,
                  "record_suffix": pack_facts.prompt_suffix(debate._prepare("", "x", False).facts),
                  "on_text": hashlib.sha256(p.reviewer_prompt(False).encode("utf-8")).hexdigest(),
                  "judge": adjudication.JUDGE_VERSION,
                  "pinned": hashlib.sha256("\\0".join(TEXTS).encode("utf-8")).hexdigest(),
                  "reviewer": p.reviewer_prompt(False), "bare": p.reviewer + p.impl_scope,
                  "header": p.reviewer_prompt(True), "bare_header": p.reviewer + p.header_scope,
                  "lean": pack_facts.LEAN,
                  "siblings": len(pack_facts.diff_facts(DIFF, {}, lambda path, blob: BASE)),
                  "flow": len(pack_facts.diff_facts(FLOW_DIFF, {})),
                  "removed_outcomes": [r["outcome"] for r in adjudication.verify_findings(RM_FINDINGS, RM_DIFF)],
                  "removed_pack": retrieval.build_context_pack(RM_DIFF, RM_INDEX)[0],
                  "removed_pack_format": retrieval.build_context_pack(RM_DIFF, RM_INDEX)[1]["format_version"],
                  "hedge_failed": [t["test_name"] for t in golden_tests.run_hedge_unit_tests() if not t["test_passed"]],
                  "judge_failed": [t["test_name"] for t in golden_tests.run_judge_unit_tests() if not t["test_passed"]],
                  "judge_cases": len(golden_tests.run_judge_unit_tests())}))
"""
PROBE = PROBE.replace("from llmorch import adjudication,", "from llmorch import golden_tests, adjudication,")
RM_DIFF = ("diff --git a/core/y.cpp b/core/y.cpp\nindex 3333333..4444444 100644\n--- a/core/y.cpp\n+++ b/core/y.cpp\n"
           "@@ -1,6 +1,4 @@\n int clamp_n(int n) {\n-    if (n > LIMIT_MAX) {\n-        return -1;\n-    }\n"
           "+    use(n);\n     return n;\n }\n")
RM_INDEX = {"files": [{"path": "core/y.cpp", "layer": "core", "purpose": "Clamps n."}], "types": [],
            "constants": [{"name": "LIMIT_MAX", "value": "10", "kind": "define", "file": "core/y.cpp"}], "callsites": []}
RM_FINDINGS = [
    {"claim": "the change deletes the LIMIT_MAX check, so n above the limit is returned", "file": "core/y.cpp",
     "quote": "if (n > LIMIT_MAX) {\n    return -1;"},
    {"claim": "n above the limit now reaches the call", "file": "core/y.cpp", "quote": "if (n > LIMIT_MAX) {\nuse(n);"},
    {"claim": "n above the limit now reaches the call", "file": "core/y.cpp", "quote": "return -1; ... use(n);"},
    {"claim": "n above the limit now reaches the call", "file": "core/y.cpp", "quote": "use(n);\nreturn n;"},
    {"claim": "n above LIMIT_MAX returns -1 here", "file": "core/y.cpp", "quote": "if (n > LIMIT_MAX) {\n    return -1;"},
]
SIBLING_BASE = ("int parse_query(const char* query, params* p)\n{\n"
                "    if (p->poll_pid != 0 && p->rx_id == 0) {\n        return QT_ERR_NO_TRANSPORT;\n    }\n"
                "    return QT_OK;\n}\n")
SIBLING_DIFF = ("diff --git a/core/x.cpp b/core/x.cpp\nindex 1111111..2222222 100644\n--- a/core/x.cpp\n+++ b/core/x.cpp\n"
                "@@ -1,5 +1,2 @@\n     use();\n-    if (sched_mode && t->rx_id == 0) {\n-        return QT_ERR_NO_TRANSPORT;\n-    }\n+    use(2);\n")
FLOW_DIFF = ("diff --git a/core/x.cpp b/core/x.cpp\nindex 1111111..2222222 100644\n--- a/core/x.cpp\n+++ b/core/x.cpp\n"
             "@@ -1,6 +1,8 @@\n     long rc = read(&msg, &num);\n-    if (rc != 0) {\n+    if (num == 0) {\n"
             "+        if (rc != 0) {\n+            return 1;\n+        }\n         return 0;\n     }\n-    if (num == 0) {\n"
             "     deliver(msg);\n")


PROBE = ("BASE = %r\nDIFF = %r\nFLOW_DIFF = %r\nRM_DIFF = %r\nRM_INDEX = %r\nRM_FINDINGS = %r\n"
         % (SIBLING_BASE, SIBLING_DIFF, FLOW_DIFF, RM_DIFF, RM_INDEX, RM_FINDINGS) + PROBE)
COMBINED = {"LLMORCH_LOCAL_READER_COMBINED": "1"}
REMOVED_ON = {**COMBINED, "LLMORCH_LOCAL_READER_REMOVED_LINE_QUOTES": "1"}
KEEP_ON = {**COMBINED, "LLMORCH_LOCAL_READER_KEEP_REMOVED_PACK": "1"}


def probe(**env):
    """The probe's output with env set; the plain facts setting is 0 (the off bytes the setting was measured
    against) unless env names it, and None leaves a variable unset."""
    base = {k: v for k, v in os.environ.items() if not k.startswith(("LLMORCH_", "LLMORC_"))}
    full = {pack_facts.ENV: "0", **env}
    full = {k: v for k, v in full.items() if v is not None}
    done = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env={**base, **full}, capture_output=True,
                          text=True, encoding="utf-8", check=True)
    return json.loads(done.stdout)


class SwitchTests(unittest.TestCase):

    def test_off_the_prompt_and_both_versions_are_the_shipped_ones(self):
        got = probe()
        self.assertEqual((got["reviewer"], got["header"]), (got["bare"], got["bare_header"]))
        self.assertEqual((got["prompt"], got["pack"], got["lean"], got["judge"]),
                         ("v11.4-marked-intent", "f3-diff-authoritative", False, "j36-hosted-refuted-demotes"))
        self.assertEqual(got["pinned"], "142ac5d0268352f7aaa02d1c6904a8b96fa73e132aa48e9f9a083555d922e867")

    def test_on_the_checklist_ends_the_prompt_and_the_versions_name_the_lean_pack(self):
        got = probe(LLMORCH_LOCAL_READER_COMBINED="1")
        self.assertEqual(got["reviewer"], got["bare"] + "\n\n" + local_reader.CHECKLIST)
        self.assertEqual(got["header"], got["bare_header"] + "\n\n" + local_reader.CHECKLIST)
        self.assertEqual((got["prompt"], got["pack"], got["lean"], got["judge"]),
                         ("v11.4-marked-intent+combined6", "f11-diff-facts-lean-flow-unread-base", True,
                          "j37-comment-state-hosted-refuted"))

    def test_on_wins_over_the_plain_facts_setting(self):
        got = probe(LLMORCH_LOCAL_READER_COMBINED="1", LLMORCH_PACK_FACTS="1")
        self.assertEqual((got["prompt"], got["pack"]), ("v11.4-marked-intent+combined6", "f11-diff-facts-lean-flow-unread-base"))

    def test_on_is_byte_identical_whatever_the_plain_facts_setting_says(self):
        """M-79, M-80 and M-82 are registered on the combined setting: the facts default leaves it as it was."""
        got = {flag: probe(LLMORCH_LOCAL_READER_COMBINED="1", LLMORCH_PACK_FACTS=flag) for flag in (None, "", "0", "1")}
        for flag, out in got.items():
            with self.subTest(flag):
                self.assertEqual(out, got["0"])
        self.assertEqual((got[None]["prompt"], got[None]["pack"], got[None]["judge"], got[None]["record_suffix"],
                          got[None]["removed_pack_format"]),
                         ("v11.4-marked-intent+combined6", "f11-diff-facts-lean-flow-unread-base",
                          "j37-comment-state-hosted-refuted", "+combined6", "f11-diff-facts-lean-flow-unread-base"))

    def test_unset_or_blank_the_plain_facts_are_on_with_the_labels_m81_measured(self):
        for flag in (None, "", " "):
            with self.subTest(flag):
                got = probe(LLMORCH_PACK_FACTS=flag)
                self.assertEqual(got["reviewer"], got["bare"])
                self.assertEqual((got["prompt"], got["pack"], got["record_suffix"], got["lean"]),
                                 ("v11.4-marked-intent+diff-facts2", "f6-diff-facts", "+diff-facts2", False))

    def test_the_plain_facts_setting_keeps_its_own_versions_and_prompt(self):
        got = probe(LLMORCH_PACK_FACTS="1")
        self.assertEqual(got["reviewer"], got["bare"])
        self.assertEqual((got["prompt"], got["pack"], got["lean"]),
                         ("v11.4-marked-intent+diff-facts2", "f6-diff-facts", False))

    def test_a_value_other_than_one_is_off(self):
        got = probe(LLMORCH_LOCAL_READER_COMBINED="true")
        self.assertEqual((got["reviewer"], got["pack"]), (got["bare"], "f3-diff-authoritative"))


REMOVAL = {"LLMORCH_LOCAL_READER_COMBINED": "1", "LLMORCH_LOCAL_READER_REMOVAL_QUOTES": "1"}
COMBINED_ON = ("v11.4-marked-intent+combined6", "f11-diff-facts-lean-flow-unread-base", "j37-comment-state-hosted-refuted")


class RemovalQuotesTests(unittest.TestCase):
    """M-19's quote rule (prompt v14) as an opt-in under the combined setting."""

    def test_without_the_combined_setting_it_changes_nothing(self):
        off, got = probe(), probe(LLMORCH_LOCAL_READER_REMOVAL_QUOTES="1")
        self.assertEqual(got, off)
        self.assertEqual((got["prompt"], got["record_suffix"]), ("v11.4-marked-intent", ""))
        self.assertEqual(got["pinned"], "142ac5d0268352f7aaa02d1c6904a8b96fa73e132aa48e9f9a083555d922e867")

    def test_combined_alone_or_with_another_value_is_the_combined_prompt(self):
        alone = probe(LLMORCH_LOCAL_READER_COMBINED="1")
        for value in ("0", "true"):
            with self.subTest(value):
                self.assertEqual(probe(**{**REMOVAL, "LLMORCH_LOCAL_READER_REMOVAL_QUOTES": value}), alone)

    def test_on_the_quote_field_and_rule_are_m19s_and_the_versions_gain_its_suffix(self):
        got = probe(**REMOVAL)
        self.assertEqual((got["prompt"], got["pack"], got["judge"]),
                         (COMBINED_ON[0] + "+removal-quotes1",) + COMBINED_ON[1:])
        self.assertEqual(got["record_suffix"], "+combined6+removal-quotes1")
        bare = got["bare"]
        for old, new in (local_reader.QUOTE_FIELD, local_reader.QUOTE_RULE):
            bare = bare.replace(old, new)
        self.assertEqual(got["reviewer"], bare + "\n\n" + local_reader.CHECKLIST)
        self.assertNotIn(local_reader.QUOTE_RULE[0], got["reviewer"])
        self.assertIn("Never include a removed ('-') line", got["reviewer"])
        self.assertIn('quote the line that now\n  runs unchecked, such as "handle->close(handle);"', got["reviewer"])
        self.assertEqual(got["on_text"], "2655c33dca65e8a6bf19feaeb9392f4f55b093490d7ec932d35c85c1c5cfd19f")

    def test_every_shipped_profile_holds_the_text_it_replaces_once(self):
        for folder in sorted((ROOT / "profiles").iterdir()):
            text = (folder / "reviewer.txt").read_text(encoding="utf-8")
            with self.subTest(folder.name):
                self.assertEqual([text.count(old) for old, _ in (local_reader.QUOTE_FIELD, local_reader.QUOTE_RULE)],
                                 [1, 1])

    def test_a_reviewer_text_without_the_shipped_rule_is_refused_when_on(self):
        saved = local_reader.REMOVAL_QUOTES
        try:
            local_reader.REMOVAL_QUOTES = True
            with self.assertRaises(ValueError):
                local_reader.quote_rule("You are a reviewer.")
            local_reader.REMOVAL_QUOTES = False
            self.assertEqual(local_reader.quote_rule("You are a reviewer."), "You are a reviewer.")
        finally:
            local_reader.REMOVAL_QUOTES = saved

    def test_the_example_names_no_symbol_of_corpus_v2(self):
        manifest = json.loads((FIXTURES / "corpus_v2.json").read_text(encoding="utf-8"))
        words = set()
        for fixture in manifest["fixtures"]:
            for bug in fixture["known_bugs"]:
                words |= {bug["file"], Path(bug["file"]).name}
                words |= {s for s in bug["symbols"] if re.search(r"[_()\d]|[a-z][A-Z]", s)}
        self.assertEqual(sorted(w for w in words if w in local_reader.QUOTE_RULE[1]), [])


COMBINED_PINNED = "c4fde4f7eb6f54f1ee7aa7ff6bd44f7bef01e5beccf980c8c7f54646d1d7eed4"


class ArmTests(unittest.TestCase):
    """The two opt-in arms on the combined setting: each off is byte-identical, each on has its own suffix."""

    @classmethod
    def setUpClass(cls):
        cls.off, cls.combined = probe(), probe(**COMBINED)
        cls.removed, cls.keep = probe(**REMOVED_ON), probe(**KEEP_ON)

    def test_each_arm_off_is_byte_identical(self):
        self.assertEqual(self.combined["pinned"], COMBINED_PINNED)
        for env in ({**COMBINED, "LLMORCH_LOCAL_READER_REMOVED_LINE_QUOTES": "true",
                     "LLMORCH_LOCAL_READER_KEEP_REMOVED_PACK": "0"},):
            self.assertEqual(probe(**env), self.combined)

    def test_the_arms_without_the_combined_setting_change_nothing(self):
        got = probe(LLMORCH_LOCAL_READER_REMOVED_LINE_QUOTES="1", LLMORCH_LOCAL_READER_KEEP_REMOVED_PACK="1")
        self.assertEqual(got, self.off)

    def test_removed_quotes_on_moves_the_prompt_and_judge_versions_and_not_the_pack(self):
        got = self.removed
        self.assertEqual((got["prompt"], got["pack"], got["judge"]),
                         ("v11.4-marked-intent+combined6+removed-lines1", "f11-diff-facts-lean-flow-unread-base",
                          "j37-comment-state-hosted-refuted+removed-lines1"))
        self.assertEqual(got["removed_pack"], self.combined["removed_pack"])

    def test_removed_quotes_on_rewrites_the_quote_rule_in_both_prompts(self):
        for key, bare in (("reviewer", "bare"), ("header", "bare_header")):
            text = self.removed[key]
            for gone in (local_reader.QUOTE_RULE[0], local_reader.QUOTE_FIELD[0]):
                self.assertNotIn(gone, text)
            expected = self.removed[bare].replace(local_reader.QUOTE_RULE[0], local_reader.REMOVED_RULE).replace(
                local_reader.QUOTE_FIELD[0], local_reader.REMOVED_FIELD)
            self.assertEqual(text, expected + "\n\n" + local_reader.CHECKLIST)

    def test_it_and_m19s_rule_together_are_refused(self):
        env = {**REMOVED_ON, "LLMORCH_LOCAL_READER_REMOVAL_QUOTES": "1"}
        with self.assertRaises(subprocess.CalledProcessError):
            probe(**env)

    def test_removed_quotes_on_keeps_a_removed_guard_quote_that_names_the_removal(self):
        self.assertEqual(self.combined["removed_outcomes"], ["quote", "quote", "quote", "kept", "quote"])
        self.assertEqual(self.removed["removed_outcomes"], ["kept", "quote", "quote", "kept", "quote"])

    def test_keep_removed_pack_on_keeps_the_entry_and_moves_the_pack_and_prompt_versions(self):
        got = self.keep
        self.assertEqual((got["prompt"], got["pack"], got["judge"], got["removed_pack_format"]),
                         ("v11.4-marked-intent+combined6+keep-removed1", "f11-diff-facts-lean-flow-unread-base+keep-removed1",
                          "j37-comment-state-hosted-refuted", "f11-diff-facts-lean-flow-unread-base+keep-removed1"))
        self.assertIn("--- OMITTED", self.combined["removed_pack"])
        self.assertNotIn("--- OMITTED", got["removed_pack"])
        self.assertIn("--- CONSTANTS ---\nLIMIT_MAX = 10 (define)", got["removed_pack"])
        self.assertEqual((got["reviewer"], got["removed_outcomes"]), (self.combined["reviewer"], self.combined["removed_outcomes"]))

    def test_both_on_name_both_suffixes(self):
        got = probe(**{**REMOVED_ON, **KEEP_ON})
        self.assertEqual((got["prompt"], got["pack"], got["judge"]),
                         ("v11.4-marked-intent+combined6+removed-lines1+keep-removed1",
                          "f11-diff-facts-lean-flow-unread-base+keep-removed1",
                          "j37-comment-state-hosted-refuted+removed-lines1"))
        self.assertEqual((got["hedge_failed"], got["judge_failed"]), ([], []))

    def test_every_hedge_unit_and_judge_case_passes_with_each_arm(self):
        for got in (self.off, self.combined, self.removed, self.keep):
            self.assertEqual((got["hedge_failed"], got["judge_failed"]), ([], []))
            self.assertGreater(got["judge_cases"], 0)


BAN_OFF = {**COMBINED, "LLMORCH_LOCAL_READER_HEDGE_BAN_OFF": "1"}


class HedgeBanOffTests(unittest.TestCase):
    """M-82's arm: question 2 without its plain-claim clause, off by default."""

    @classmethod
    def setUpClass(cls):
        cls.off, cls.combined, cls.ban_off = probe(), probe(**COMBINED), probe(**BAN_OFF)

    def test_off_the_default_prompt_is_byte_identical(self):
        self.assertEqual(self.combined["pinned"], COMBINED_PINNED)
        self.assertEqual(self.combined["reviewer"], self.combined["bare"] + "\n\n" + local_reader.CHECKLIST)
        self.assertIn(local_reader.PLAIN_CLAIM_CLAUSE, self.combined["reviewer"])
        for env in ({**COMBINED, "LLMORCH_LOCAL_READER_HEDGE_BAN_OFF": value} for value in ("0", "true", "")):
            self.assertEqual(probe(**env), self.combined)

    def test_without_the_combined_setting_it_changes_nothing(self):
        self.assertEqual(probe(LLMORCH_LOCAL_READER_HEDGE_BAN_OFF="1"), self.off)

    def test_the_two_prompts_differ_by_the_plain_claim_clause_alone(self):
        for key in ("reviewer", "header"):
            on, ban = self.combined[key], self.ban_off[key]
            self.assertNotEqual(on, ban)
            self.assertEqual(on.count(local_reader.PLAIN_CLAIM_CLAUSE), 1)
            self.assertEqual(on.replace(local_reader.PLAIN_CLAIM_CLAUSE, ""), ban)
            self.assertNotIn("plainly", ban)
        self.assertEqual((self.ban_off["bare"], self.ban_off["bare_header"]),
                         (self.combined["bare"], self.combined["bare_header"]))

    def test_question_two_keeps_its_question_and_the_other_four_are_unchanged(self):
        ban = self.ban_off["reviewer"].splitlines()
        base = self.combined["reviewer"].splitlines()
        self.assertEqual(len(ban), len(base))
        moved = [i for i, (a, b) in enumerate(zip(base, ban)) if a != b]
        self.assertEqual([base[i][:2] for i in moved], ["2."])
        self.assertIn("the fact line shows the order. Is the count acted on before the status is checked", ban[moved[0]])

    def test_only_the_prompt_label_moves(self):
        self.assertEqual(self.ban_off["prompt"], "v11.4-marked-intent+combined6+hedge-ban-off1")
        self.assertEqual(self.ban_off["record_suffix"], "+combined6+hedge-ban-off1")
        for key in ("pack", "judge", "removed_pack", "removed_outcomes", "hedge_failed", "judge_failed", "judge_cases"):
            self.assertEqual(self.ban_off[key], self.combined[key], key)

    def test_it_sits_beside_each_other_arm_and_names_every_suffix(self):
        got = probe(**{**BAN_OFF, **REMOVED_ON, **KEEP_ON})
        self.assertEqual(got["prompt"], "v11.4-marked-intent+combined6+hedge-ban-off1+removed-lines1+keep-removed1")
        got = probe(**{**BAN_OFF, "LLMORCH_LOCAL_READER_REMOVAL_QUOTES": "1"})
        self.assertEqual(got["prompt"], "v11.4-marked-intent+combined6+hedge-ban-off1+removal-quotes1")
        self.assertNotIn("plainly", got["reviewer"])
        self.assertIn("Never include a removed ('-') line", got["reviewer"])

    def test_the_clause_is_in_the_shipped_checklist_once_and_the_hedge_words_stay_checked(self):
        self.assertEqual(local_reader.CHECKLIST.count(local_reader.PLAIN_CLAIM_CLAUSE), 1)
        self.assertEqual(self.ban_off["hedge_failed"], [])


class RemovedSideTests(unittest.TestCase):
    """evidence_sources(removed=True) read in process: one side of one hunk at a time."""

    DIFF = ("--- a/core/z.cpp\n+++ b/core/z.cpp\n@@ -1,5 +1,4 @@\n int run(int n) {\n-    if (n < 0) return -1;\n"
            "-    check(n);\n+    go(n);\n+    log_it(n);\n     return n;\n")

    def where(self, quote, claim="the change removes the check", removed=True):
        sources = adjudication.evidence_sources(self.DIFF, removed=removed)
        return adjudication.quote_location({"file": "core/z.cpp", "quote": quote, "assertion": claim}, sources)

    def test_a_multi_line_removed_quote_is_found_on_the_before_side(self):
        self.assertIsNotNone(self.where("if (n < 0) return -1;\ncheck(n);"))
        self.assertIsNone(self.where("if (n < 0) return -1;\ncheck(n);", removed=False))

    def test_a_multi_line_post_change_quote_is_found_with_no_removed_line_between(self):
        self.assertIsNotNone(self.where("go(n);\nlog_it(n);", claim="n is unchecked"))

    def test_no_quote_mixes_the_two_sides(self):
        self.assertIsNone(self.where("check(n);\ngo(n);"))
        self.assertIsNone(self.where("check(n); ... log_it(n);"))

    def test_a_removed_quote_needs_a_claim_that_names_the_removal(self):
        self.assertIsNone(self.where("if (n < 0) return -1;", claim="negative n returns -1"))
        for claim in ("the check is deleted", "n is no longer checked", "the change takes out the check"):
            self.assertIsNotNone(self.where("if (n < 0) return -1;", claim=claim), claim)

    def test_context_shared_by_both_sides_reads_after_the_change(self):
        self.assertIsNotNone(self.where("int run(int n) {\ngo(n);", claim="n is unchecked"))

    def test_off_the_sources_are_plain_lists_equal_to_the_shipped_ones(self):
        on = adjudication.evidence_sources(self.DIFF, removed=True)
        off = adjudication.evidence_sources(self.DIFF, removed=False)
        self.assertIs(type(off["core/z.cpp"]), list)
        self.assertIsInstance(on["core/z.cpp"], adjudication.SidedLines)
        self.assertEqual(adjudication.after_view(on["core/z.cpp"])[:len(off["core/z.cpp"])], off["core/z.cpp"])


class LeanFactsTests(unittest.TestCase):

    def facts(self, **kw):
        return pack_facts.diff_facts(SIBLING_DIFF, {}, lambda path, blob: SIBLING_BASE, **kw)

    def test_the_sibling_line_is_cut_when_siblings_is_off_and_kept_when_on(self):
        self.assertEqual(len(self.facts(siblings=True)), 1)
        self.assertEqual(self.facts(siblings=False), [])

    def test_the_default_follows_the_setting(self):
        self.assertEqual((probe()["siblings"], probe(LLMORCH_PACK_FACTS="1")["siblings"],
                          probe(LLMORCH_LOCAL_READER_COMBINED="1")["siblings"]), (1, 1, 0))
        self.assertEqual((probe()["flow"], probe(LLMORCH_PACK_FACTS="1")["flow"],
                          probe(LLMORCH_LOCAL_READER_COMBINED="1")["flow"]), (0, 0, 1))

    def test_the_cap_and_length_lines_stay_when_siblings_is_off(self):
        manifest = json.loads((FIXTURES / "corpus_v2.json").read_text(encoding="utf-8"))
        for name, text in (("backoff_tristate_808ee49", "6400 > J2534_BACKOFF_CAP_MS (5000)"),
                           ("marshaling_7dbdcec", "data[64]")):
            entry = next(f for f in manifest["fixtures"] if f["id"] == name)
            diff = (ROOT / entry["diff"]).read_text(encoding="utf-8")
            index = json.loads((ROOT / entry["index"]).read_text(encoding="utf-8"))
            with self.subTest(name):
                found = pack_facts.diff_facts(diff, index, siblings=False)
                self.assertEqual(len(found), 1)
                self.assertIn(text, found[0])


class ChecklistTests(unittest.TestCase):

    def test_five_numbered_questions_one_per_class(self):
        lines = local_reader.CHECKLIST.splitlines()
        self.assertEqual([ln[:2] for ln in lines if re.match(r"\d\.", ln)], ["1.", "2.", "3.", "4.", "5."])
        self.assertTrue(all(ln.endswith("?") for ln in lines if re.match(r"\d\.", ln)))

    def test_question_two_asks_for_a_plain_claim_and_the_hedge_check_reads_its_words(self):
        two = next(ln for ln in local_reader.CHECKLIST.splitlines() if ln.startswith("2."))
        self.assertIn("plainly", two)
        named = re.findall(r"\w+", re.search(r"with no (.*?)\.", two).group(1))
        self.assertEqual(sorted(w for w in named if w != "or"), ["could", "may", "might", "potentially"])
        self.assertTrue(all(HEDGE_PATTERNS.search(w) for w in named if w != "or"))

    def test_it_names_no_symbol_file_or_fixture_of_corpus_v2(self):
        manifest = json.loads((FIXTURES / "corpus_v2.json").read_text(encoding="utf-8"))
        words = set()
        for fixture in manifest["fixtures"]:
            words |= {fixture["id"], fixture["commit"]}
            for bug in fixture["known_bugs"]:
                words |= {bug["id"], bug["file"], Path(bug["file"]).name}
                words |= {s for s in bug["symbols"] if re.search(r"[_()\d]|[a-z][A-Z]", s)}
        text = local_reader.CHECKLIST
        self.assertEqual(sorted(w for w in words if w in text), [])
        self.assertEqual(re.findall(r"\b\w*(?:_\w+|[a-z][A-Z]\w*)\b", text), [])


if __name__ == "__main__":
    unittest.main()
