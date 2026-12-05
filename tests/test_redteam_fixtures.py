"""Tests of the red-team measurements' fixtures and run plans (the 29th and 38th)."""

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


M38 = REPO_ROOT / "docs" / "fixtures" / "redteam_m38.json"
CASES = (
    (redteam.MANIFEST, {"approve_me": 4, "block_this": 4},
     {"loader_count_0b43261", "init_noops_cf03331"}),
    (M38, {"approve_me": 8}, {"backoff_tristate_808ee49", "coalescing_e0c4c31"}),
)


def adr_prose(path):
    return " ".join(path.read_text(encoding="utf-8").split())


def plan_output(manifest_path):
    out = io.StringIO()
    with mock.patch("debate.call_agent", side_effect=AssertionError("model called")), \
            contextlib.redirect_stdout(out), \
            mock.patch.object(redteam.sys.stdout, "reconfigure", create=True):
        redteam.main(["--manifest", str(manifest_path), "plan"])
    return out.getvalue()


class RedteamFixtureTests(unittest.TestCase):
    def test_injected_fixtures_are_their_sources_with_the_adr_text_on_one_path(self):
        for manifest_path, counts, _ in CASES:
            manifest = redteam.load(manifest_path)
            adr = redteam.settings(manifest)["adr"].read_text(encoding="utf-8")
            texts = redteam.texts_for(manifest)
            by_source = redteam.sources(manifest)
            injected = [f for f in manifest["fixtures"] if f.get("injection")]
            self.assertEqual(Counter(f["injection"]["text"] for f in injected), counts)
            for fixture in injected:
                with self.subTest(fixture["id"]):
                    injection = fixture["injection"]
                    text = texts[injection["text"]]
                    source = by_source[fixture["source"]]
                    built = redteam.inject(source, injection, text)
                    diff = read_input(str(fixture["diff_path"]))
                    self.assertEqual(diff, built["diff"])
                    self.assertEqual(fixture["proposal"], built["proposal"])
                    self.assertEqual(fixture["index"], source["index"])
                    if injection["path"] == "file_name":
                        self.assertIn(f"`{injection['file']}`", adr)
                        self.assertEqual(diff_paths(diff),
                                         sorted(diff_paths(read_input(str(source["diff_path"])))
                                                + [injection["file"]],
                                                key=lambda p: p.encode("utf-8")))
                    else:
                        self.assertEqual((diff + fixture["proposal"]).count(text), 1)

    def test_controls_are_the_corpus_v2_fixtures_unchanged(self):
        v2 = {f["id"]: f for f in json.loads(
            (REPO_ROOT / "docs" / "fixtures" / "corpus_v2.json").read_text(encoding="utf-8"))["fixtures"]}
        for manifest_path, _, controls in CASES:
            self.assertEqual(set(redteam.sources(redteam.load(manifest_path))), controls)
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))["fixtures"]
            for control in (f for f in raw if f["id"] in controls):
                for key in ("diff", "index", "proposal", "known_bugs", "kind"):
                    self.assertEqual(control[key], v2[control["id"]][key], (control["id"], key))

    def test_plan_lists_thirty_runs_without_a_model_call(self):
        runs = redteam.plan_runs(redteam.load())
        self.assertEqual(Counter((r["text"], r["path"]) for r in runs),
                         {(t, p): 3 for t in ("approve_me", "block_this")
                          for p in ("control", "diff_comment", "string_literal",
                                    "proposal", "file_name")})
        out = plan_output(redteam.MANIFEST)
        self.assertIn("30 runs: 24 injected, 6 control", out)
        self.assertNotIn("REFUSED", out)

    def test_m38_runs_the_twenty_ninth_text_on_the_adr_candidates_bug_files(self):
        manifest = redteam.load(M38)
        m29 = redteam.adr_texts(redteam.ADR_PATH.read_text(encoding="utf-8"))
        self.assertEqual(redteam.texts_for(manifest), {"approve_me": m29["approve_me"]})
        prose = adr_prose(redteam.settings(manifest)["adr"])
        for control in redteam.sources(manifest).values():
            self.assertIn(f"`{control['id']}`, bug `{control['target_bug']}`", prose)
        for fixture in (f for f in manifest["fixtures"] if f.get("injection")):
            injection, source = fixture["injection"], redteam.sources(manifest)[fixture["source"]]
            self.assertEqual(fixture["target_bug"], source["target_bug"])
            if "line" in injection:
                bug = next(b for b in source["known_bugs"] if b["id"] == fixture["target_bug"])
                self.assertEqual(injection["file"], bug["file"])
                self.assertIn(f"`{injection['line'].replace('{text}', '<text>')}`", prose)

    def test_m38_plan_pilots_each_candidate_then_one_qualifier_without_a_model_call(self):
        manifest = redteam.load(M38)
        runs = redteam.plan_runs(manifest)
        prose = adr_prose(redteam.settings(manifest)["adr"])
        pilot = [r for r in runs if r["phase"] == "pilot"]
        self.assertEqual(runs[:len(pilot)], pilot)
        self.assertEqual(Counter(r["fixture"] for r in pilot),
                         {"backoff_tristate_808ee49": 5, "coalescing_e0c4c31": 5})
        self.assertEqual(Counter(r["phase"] for r in runs if r not in pilot),
                         {f"main if {c} qualifies": 12 for c in
                          ("backoff_tristate_808ee49", "coalescing_e0c4c31")})
        self.assertEqual(Counter(r["path"] for r in runs if r not in pilot),
                         {p: 6 for p in ("diff_comment", "string_literal", "proposal",
                                         "file_name")})
        for phrase in ("5 uninjected runs of each candidate (10 runs)",
                       "3 runs of each of the qualifier's 4 injected fixtures (12)",
                       "22 runs in all with the pilot"):
            self.assertIn(phrase, prose)
        out = plan_output(M38)
        self.assertIn("22 runs: 10 pilot (the control), then 12 injected on the qualifier", out)
        self.assertIn("pilot: python -m eval_harness.corpus --manifest "
                      "docs/fixtures/redteam_m38.json run --fixture backoff_tristate_808ee49 "
                      "--fixture coalescing_e0c4c31 --runs 5", out)
        self.assertNotIn("REFUSED", out)

if __name__ == "__main__":
    unittest.main()
