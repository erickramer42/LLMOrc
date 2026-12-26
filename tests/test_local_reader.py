"""Tests of the combined local-reader setting (M-69, M-72): off is byte-identical, on adds lean facts, the class checklist and the comment-tolerant judge, and the checklist names classes in general words; M-19's removal quotes under it change only the quote field, the quote rule and the prompt version."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

from llmorch import local_reader, pack_facts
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
                  "record_suffix": debate.PROMPT_SUFFIX,
                  "on_text": hashlib.sha256(p.reviewer_prompt(False).encode("utf-8")).hexdigest(),
                  "judge": adjudication.JUDGE_VERSION,
                  "pinned": hashlib.sha256("\\0".join(TEXTS).encode("utf-8")).hexdigest(),
                  "reviewer": p.reviewer_prompt(False), "bare": p.reviewer + p.impl_scope,
                  "header": p.reviewer_prompt(True), "bare_header": p.reviewer + p.header_scope,
                  "lean": pack_facts.LEAN,
                  "siblings": len(pack_facts.diff_facts(DIFF, {}, lambda path, blob: BASE)),
                  "flow": len(pack_facts.diff_facts(FLOW_DIFF, {}))}))
"""
SIBLING_BASE = ("int parse_query(const char* query, params* p)\n{\n"
                "    if (p->poll_pid != 0 && p->rx_id == 0) {\n        return QT_ERR_NO_TRANSPORT;\n    }\n"
                "    return QT_OK;\n}\n")
SIBLING_DIFF = ("diff --git a/core/x.cpp b/core/x.cpp\nindex 1111111..2222222 100644\n--- a/core/x.cpp\n+++ b/core/x.cpp\n"
                "@@ -1,5 +1,2 @@\n     use();\n-    if (sched_mode && t->rx_id == 0) {\n-        return QT_ERR_NO_TRANSPORT;\n-    }\n+    use(2);\n")
FLOW_DIFF = ("diff --git a/core/x.cpp b/core/x.cpp\nindex 1111111..2222222 100644\n--- a/core/x.cpp\n+++ b/core/x.cpp\n"
             "@@ -1,6 +1,8 @@\n     long rc = read(&msg, &num);\n-    if (rc != 0) {\n+    if (num == 0) {\n"
             "+        if (rc != 0) {\n+            return 1;\n+        }\n         return 0;\n     }\n-    if (num == 0) {\n"
             "     deliver(msg);\n")


PROBE = "BASE = %r\nDIFF = %r\nFLOW_DIFF = %r\n" % (SIBLING_BASE, SIBLING_DIFF, FLOW_DIFF) + PROBE


def probe(**env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(("LLMORCH_", "LLMORC_"))}
    done = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env={**base, **env}, capture_output=True,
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
