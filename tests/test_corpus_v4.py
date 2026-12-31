"""Tests of corpus v4's manifest: its shape, its two-model labels and its fix commits against corpus v1 to v3."""

import clean_env  # noqa: F401  # isort: skip
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval_harness import corpus  # noqa: E402
from llmorch.diff_reader import diff_paths  # noqa: E402

FIXTURES = REPO_ROOT / "docs" / "fixtures"
MANIFEST_V4 = FIXTURES / "corpus_v4.json"
MANIFEST_V4_CLEAN = FIXTURES / "corpus_v4_clean.json"
EARLIER = ("corpus.json", "corpus_v2.json", "corpus_v3.json")
V2_KEYS = {"id", "kind", "direction", "commit", "subject", "base_rev", "post_rev", "scope",
           "diff", "index", "proposal", "known_bugs", "leak"}
BUG_KEYS = {"id", "summary", "file", "line", "class", "symbols", "fixed_by", "blame", "labels"}
SHORT_SHA = re.compile(r"^[0-9a-f]{7}$")
ANY_SHA = re.compile(r"\b[0-9a-f]{7,40}\b")


def added_lines(diff: str) -> dict:
    """file -> {line in the file after the change: text} for the diff's added lines."""
    added, path, line = {}, None, 0
    for row in diff.split("\n"):
        if row.startswith("diff --git"):
            path, line = None, 0
        elif not line and row.startswith("+++ "):
            path = row[6:] if row.startswith("+++ b/") else None
        elif row.startswith("@@"):
            line = int(re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", row)[1])
        elif path and line and row[:1] == "+":
            added.setdefault(path, {})[line] = row[1:]
            line += 1
        elif path and line and row[:1] == " ":
            line += 1
    return added


class CorpusV4Tests(unittest.TestCase):
    """The second held-out corpus: Havne bugs mined from merged history,
    each kept only when two models agree it is real and on its class."""

    def setUp(self):
        self.manifest = corpus.load_manifest(MANIFEST_V4)
        self.fixtures = self.manifest["fixtures"]
        self.bugs = [(f, b) for f in self.fixtures for b in f["known_bugs"]]

    def diff(self, fixture):
        return fixture["diff_path"].read_text(encoding="utf-8")

    def test_manifest_loads_with_thirty_agreed_bugs_under_unique_ids(self):
        self.assertEqual(self.manifest["name"], "docs/fixtures/corpus_v4.json")
        self.assertEqual(self.manifest["version"], 4)
        self.assertGreaterEqual(len(self.bugs), 30)
        self.assertEqual(len({f["id"] for f in self.fixtures}), len(self.fixtures))
        self.assertEqual(len({b["id"] for _, b in self.bugs}), len(self.bugs))
        self.assertEqual(len(set(self.manifest["labelers"])), 2)
        self.assertTrue(all(note.strip() for note in self.manifest["notes"]))

    def test_each_fixture_has_corpus_v2s_shape(self):
        for f in self.fixtures:
            self.assertEqual(set(f) - {"diff_path", "index_path"}, V2_KEYS, f["id"])
            self.assertEqual((f["kind"], f["direction"]), ("bug", "forward"), f["id"])
            self.assertRegex(f["commit"], SHORT_SHA, f["id"])
            self.assertRegex(f["base_rev"], SHORT_SHA, f["id"])
            self.assertEqual(f["post_rev"], f["commit"], f["id"])
            self.assertNotEqual(f["base_rev"], f["commit"], f["id"])
            self.assertTrue(f["id"].endswith("_" + f["commit"]), f["id"])
            self.assertEqual(f["proposal"], f["subject"], f["id"])
            self.assertTrue(f["proposal"].strip() and f["leak"].strip(), f["id"])
            self.assertEqual(f["diff"], f"docs/fixtures/corpus_v4/{f['id']}/change.diff")
            self.assertEqual(f["index"], f"docs/fixtures/corpus_v4/{f['id']}/repo_context.json")
            self.assertTrue(f["diff_path"].is_file(), f["id"])
            files = diff_paths(self.diff(f))
            self.assertTrue(files, f["id"])
            if f["scope"] != "all source":
                self.assertEqual(sorted(f["scope"]), sorted(files), f["id"])
            self.assertTrue(f["known_bugs"], f["id"])

    def test_each_bug_names_an_added_line_a_class_and_the_fix(self):
        classes = self.manifest["classes"]
        for f, bug in self.bugs:
            where = f"{f['id']} {bug['id']}"
            self.assertEqual(set(bug), BUG_KEYS, where)
            diff = self.diff(f)
            added = added_lines(diff)
            self.assertIn(bug["file"], diff_paths(diff), where)
            self.assertIn(bug["line"], added.get(bug["file"], {}), where)
            self.assertIn(bug["class"], classes, where)
            self.assertIn(bug["blame"], ("replaced", "adjacent"), where)
            self.assertRegex(bug["fixed_by"], SHORT_SHA, where)
            self.assertNotEqual(bug["fixed_by"], f["commit"], where)
            self.assertTrue(bug["summary"].strip(), where)
            post = " ".join(line[1:] for line in diff.splitlines()
                            if line[:1] in (" ", "+") and not line.startswith("+++"))
            self.assertTrue(bug["symbols"], where)
            for symbol in bug["symbols"]:
                self.assertIn(symbol, post, where)

    def test_each_kept_bug_has_two_labels_that_agree_and_the_rest_are_listed(self):
        labelers = set(self.manifest["labelers"])
        for f, bug in self.bugs:
            where = f"{f['id']} {bug['id']}"
            self.assertEqual(set(bug["labels"]), labelers, where)
            for label in bug["labels"].values():
                self.assertEqual(label, {"real": True, "introduced_here": True,
                                         "class": bug["class"]}, where)
        left = self.manifest["left_out"]
        self.assertEqual(self.manifest["mined"]["labeled"], len(self.bugs) + len(left))
        for entry in left:
            self.assertRegex(entry["fixed_by"], SHORT_SHA)
            self.assertTrue(entry["reason"].strip(), entry["fixed_by"])
            self.assertEqual(set(entry["labels"]), labelers, entry["fixed_by"])

    def test_no_fix_or_commit_is_any_hash_a_v1_to_v3_manifest_names(self):
        earlier = set()
        for name in EARLIER:
            earlier |= set(ANY_SHA.findall((FIXTURES / name).read_text(encoding="utf-8")))
        self.assertGreater(len(earlier), 30)
        fixes = [b["fixed_by"] for _, b in self.bugs]
        self.assertEqual(len(set(fixes)), len(fixes))
        for sha in fixes + [f["commit"] for f in self.fixtures]:
            shared = [e for e in earlier if e.startswith(sha) or sha.startswith(e)]
            self.assertEqual(shared, [], sha)

    def test_the_corpus_is_held_out_of_the_default_manifests(self):
        self.assertNotIn(MANIFEST_V4, corpus.MANIFESTS)
        with self.assertRaises(SystemExit):
            corpus.default_labels(self.manifest, "reviewer")


class CorpusV4CleanTests(unittest.TestCase):
    """The ten refactors read beside corpus v4 as its clean fixtures."""

    def test_ten_clean_diffs_in_corpus_v2s_shape_that_no_corpus_names(self):
        fixtures = corpus.load_manifest(MANIFEST_V4_CLEAN)["fixtures"]
        self.assertEqual(len({f["commit"] for f in fixtures}), 10)
        named = set()
        for name in (*EARLIER, MANIFEST_V4.name):
            named |= set(ANY_SHA.findall((FIXTURES / name).read_text(encoding="utf-8")))
        for f in fixtures:
            self.assertEqual(set(f) - {"diff_path", "index_path"}, V2_KEYS, f["id"])
            self.assertEqual((f["kind"], f["known_bugs"]), ("clean", []), f["id"])
            self.assertEqual((f["proposal"], f["post_rev"]), (f["subject"], f["commit"]), f["id"])
            folder = f"docs/fixtures/corpus_v4_clean/{f['id']}"
            self.assertEqual((f["diff"], f["index"]), (f"{folder}/change.diff", f"{folder}/repo_context.json"))
            self.assertTrue(diff_paths(f["diff_path"].read_text(encoding="utf-8")), f["id"])
            self.assertFalse([e for e in named if e.startswith(f["commit"])], f["id"])


if __name__ == "__main__":
    unittest.main()
