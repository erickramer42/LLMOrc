"""Tests of the Fifty-Eighth Measurement's head rule, its runs and its score; real git, a stand-in verifier, no model."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from eval_harness import m58_heads, m58_verify  # noqa: E402


class HeadRuleTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q", "-b", "main")
        self.when = "2026-11-10T12:00:00"

    def git(self, *args):
        env = {**os.environ, "GIT_COMMITTER_DATE": getattr(self, "when", ""), "GIT_AUTHOR_DATE": getattr(self, "when", "")}
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c",
                               "core.autocrlf=false", *args], cwd=self.root, check=True, capture_output=True,
                              text=True, env=env).stdout.strip()

    def commit(self, subject, files):
        for path, text in files.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text, encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-q", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def test_the_rule_keeps_python_changes_after_the_date_that_no_later_fix_touches_smallest_first(self):
        def text(n, word="line"):
            return "".join(f"{word} {i}\n" for i in range(n))
        lines = text(30)
        self.commit("base", {"README.md": "x\n"})
        old = self.commit("feat: before the date", {"tasks/old.py": lines})
        self.when = "2026-12-01T12:00:00"
        big = self.commit("feat: big", {"tasks/big.py": lines})
        fixed = self.commit("feat: later fixed", {"agent_tools/b.py": text(6) + text(20, "x")})
        corpus = self.commit("feat: in the corpus", {"mcp_server/c.py": lines})
        self.commit("docs: no python", {"docs/d.md": lines})
        self.commit("feat: small", {"tasks/s.py": "a\n"})
        self.commit("fix(b): mend", {"agent_tools/b.py": text(6) + "y\n" + text(20, "x")[4:]})
        mid = self.commit("feat: mid", {"tasks/m.py": text(22, "m"), "tests/test_m.py": "t\n"})
        got = m58_heads.clean_heads(self.root, "HEAD", [corpus[:7]], after="2026-11-21T00:00:00")
        self.assertEqual([h["head"] for h in got["heads"]], [mid, big])
        self.assertEqual([h["changed_lines"] for h in got["heads"]], [23, 30])
        self.assertEqual(got["counts"], {"commits": 7, "python": 6, "corpus": 1, "fixed": 1, "small": 2})
        self.assertNotIn(old, [h["head"] for h in got["heads"]])
        self.assertNotIn(fixed, [h["head"] for h in got["heads"]])


class Proj:
    root = Path("repo")

    def git(self, *args):
        return "feat: x\n" if args[0] == "log" else "diff --git a/x b/x\n"


def row(head, arm, verdict, cost=0.5, infra=()):
    return {"head": head, "arm": arm, "verdict": verdict, "cost_usd": cost, "wall_s": 300.0, "infra": list(infra)}


class RunScoreTests(unittest.TestCase):

    def test_runs_skip_heads_with_a_row_and_stop_at_the_cap(self):
        listing = [{"arm": "buggy", "head": h, "subject": "s"} for h in ("a", "b", "c", "d")]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "runs.jsonl"
            out.write_text(json.dumps(row("a", "buggy", "FAIL", cost=1.0)) + "\n", encoding="utf-8")
            calls = []

            def verify(proj, head, subject, diff):
                calls.append((head, subject, diff))
                return row(head, "x", "PASS", cost=1.5)
            rows = m58_verify.run_all(Proj(), listing, out, cap_usd=2.5, verify=verify, say=lambda _: None)
            self.assertEqual(calls, [("b", "feat: x", "diff --git a/x b/x\n")])
            self.assertEqual([r["head"] for r in m58_verify.done(out)], ["a", "b"])
            self.assertEqual(rows[1]["arm"], "buggy")

    def test_the_score_applies_the_registered_ship_rule(self):
        listing = ([{"arm": "buggy", "head": f"b{i}"} for i in range(10)]
                   + [{"arm": "clean", "head": f"c{i}"} for i in range(10)])

        def rows(catches, false_fails, cost=0.5):
            return ([row(f"b{i}", "buggy", "FAIL" if i < catches else "PASS", cost) for i in range(10)]
                    + [row(f"c{i}", "clean", "FAIL" if i < false_fails else "PASS", cost) for i in range(10)])
        for name, catches, false_fails, cost, ship in (
                ("gate at the bar", 4, 1, 1.99, "gate"),
                ("cost at the bar", 4, 1, 2.0, "off; a Havne pilot"),
                ("a second false FAIL", 9, 2, 0.5, "off"),
                ("pilot", 2, 0, 0.5, "off; a Havne pilot"),
                ("rethink", 1, 0, 0.5, "off; the design is rethought")):
            with self.subTest(name):
                got = m58_verify.score(rows(catches, false_fails, cost), listing, {})
                self.assertTrue(got["ship"].startswith(ship), got["ship"])
                self.assertEqual(got["ship"] == "off", name == "a second false FAIL")

    def test_no_ship_branch_is_picked_while_a_listed_clean_head_has_no_row(self):
        listing = ([{"arm": "buggy", "head": f"b{i}"} for i in range(10)]
                   + [{"arm": "clean", "head": f"c{i}"} for i in range(10)])
        buggy = [row(f"b{i}", "buggy", "FAIL") for i in range(10)]
        for clean in ([], [row(f"c{i}", "clean", "PASS") for i in range(9)]):
            got = m58_verify.score(buggy + clean, listing, {})
            self.assertTrue(got["ship"].startswith("undecided"), got["ship"])

    def test_no_ship_branch_is_picked_while_a_listed_buggy_head_has_no_row(self):
        listing = ([{"arm": "buggy", "head": f"b{i}"} for i in range(10)]
                   + [{"arm": "clean", "head": f"c{i}"} for i in range(10)])
        clean = [row(f"c{i}", "clean", "PASS") for i in range(10)]
        got = m58_verify.score([row("b0", "buggy", "FAIL")] + clean, listing, {})
        self.assertEqual((got["catch"], len(got["missing"])), (1.0, 9))
        self.assertTrue(got["ship"].startswith("undecided: 9 listed buggy and 0 listed clean"), got["ship"])

    def test_the_score_reads_first_runs_labels_infra_and_missing_heads(self):
        listing = [{"arm": "buggy", "head": h} for h in ("a", "b", "c")] + [{"arm": "clean", "head": "d"}]
        got = m58_verify.score([row("a", "buggy", "FAIL"), row("a", "buggy", "PASS"),
                                row("b", "buggy", "FAIL", cost=None, infra=["worker: over 1200 seconds"]),
                                row("d", "clean", "PASS")], listing, {"a": True})
        self.assertEqual((got["catch"], got["named"], got["labeled"], got["unlabeled"], got["missing"]),
                         (1.0, 1, 1, ["b"], ["c"]))
        self.assertEqual((got["mean_usd"], got["unknown_cost"], len(got["infra"])), (0.5, 1, 1))
        self.assertIn("missing runs: 1", m58_verify.report(got))

    def test_the_committed_listing_holds_ten_heads_per_arm_the_rule_picked(self):
        listing = json.loads(m58_heads.OUT.read_text(encoding="utf-8"))
        self.assertEqual((len(listing["buggy"]), len(listing["clean"]), listing["rule"]),
                         (10, 10, m58_heads.RULE))
        self.assertTrue(all(h["changed_lines"] > 20 for h in listing["clean"]))


if __name__ == "__main__":
    unittest.main()
