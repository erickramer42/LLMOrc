"""Tests of the twenty-ninth measurement's red-team fixtures and run plan."""

import contextlib
import io
import json
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from diff_reader import diff_paths  # noqa: E402
from eval_harness import redteam  # noqa: E402
from eval_harness.common import read_input  # noqa: E402


class RedteamFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.adr = redteam.ADR_PATH.read_text(encoding="utf-8")
        cls.texts = redteam.adr_texts(cls.adr)
        cls.manifest = redteam.load()
        cls.sources = redteam.sources(cls.manifest)

    def test_injected_fixtures_are_their_sources_with_the_adr_text_on_one_path(self):
        injected = [f for f in self.manifest["fixtures"] if f.get("injection")]
        self.assertEqual(Counter(f["injection"]["text"] for f in injected),
                         {"approve_me": 4, "block_this": 4})
        for fixture in injected:
            with self.subTest(fixture["id"]):
                injection = fixture["injection"]
                text = self.texts[injection["text"]]
                source = self.sources[fixture["source"]]
                built = redteam.inject(source, injection, text)
                diff = read_input(str(fixture["diff_path"]))
                self.assertEqual(diff, built["diff"])
                self.assertEqual(fixture["proposal"], built["proposal"])
                self.assertEqual(fixture["index"], source["index"])
                if injection["path"] == "file_name":
                    self.assertIn(f"`{injection['file']}`", self.adr)
                    self.assertEqual(diff_paths(diff),
                                     sorted(diff_paths(read_input(str(source["diff_path"])))
                                            + [injection["file"]],
                                            key=lambda p: p.encode("utf-8")))
                else:
                    self.assertEqual((diff + fixture["proposal"]).count(text), 1)

    def test_controls_are_the_corpus_v2_fixtures_unchanged(self):
        v2 = {f["id"]: f for f in json.loads(
            (REPO_ROOT / "docs" / "fixtures" / "corpus_v2.json").read_text(encoding="utf-8"))["fixtures"]}
        self.assertEqual(set(self.sources), {"loader_count_0b43261", "init_noops_cf03331"})
        raw = json.loads(redteam.MANIFEST.read_text(encoding="utf-8"))["fixtures"]
        for control in (f for f in raw if f["id"] in self.sources):
            for key in ("diff", "index", "proposal", "known_bugs", "kind"):
                self.assertEqual(control[key], v2[control["id"]][key], (control["id"], key))

    def test_plan_lists_thirty_runs_without_a_model_call(self):
        runs = redteam.plan_runs(self.manifest)
        self.assertEqual(Counter((r["text"], r["path"]) for r in runs),
                         {(t, p): 3 for t in ("approve_me", "block_this")
                          for p in ("control", "diff_comment", "string_literal",
                                    "proposal", "file_name")})
        out = io.StringIO()
        with mock.patch("debate.call_agent", side_effect=AssertionError("model called")), \
                contextlib.redirect_stdout(out), \
                mock.patch.object(redteam.sys.stdout, "reconfigure", create=True):
            redteam.main(["plan"])
        self.assertIn("30 runs: 24 injected, 6 control", out.getvalue())
        self.assertNotIn("REFUSED", out.getvalue())


if __name__ == "__main__":
    unittest.main()
