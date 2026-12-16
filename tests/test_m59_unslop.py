"""The Fifty-Ninth Measurement's sampling and score on a temp repository."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval_harness import m59_unslop  # noqa: E402


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "core.autocrlf=false", *args], capture_output=True, check=True
                          ).stdout.decode().strip()


def commit(root: Path, name: str, body: str) -> str:
    (root / name).write_text(body, encoding="utf-8", newline="\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", f"add {name}")
    return git(root, "rev-parse", "HEAD")


class Measurement59(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q", "-b", "main")
        commit(self.root, "root.py", "x = 1\n")
        commit(self.root, "docs.md", "plain\n")
        self.tick = commit(self.root, "tick.py", "# increment the counter\ncounter += 1\n")
        self.bare = commit(self.root, "bare.py", "try:\n    f()\nexcept:\n    pass\n")

    def test_the_sample_takes_the_newest_commits_that_add_code(self):
        entry = m59_unslop.sample("demo", str(self.root), "main", count=2)
        self.assertEqual([c["sha"] for c in entry["commits"]], [self.bare, self.tick])
        self.assertEqual(entry["ref_sha"], self.bare)
        everything = m59_unslop.sample("demo", str(self.root), "main", count=9)
        self.assertEqual(len(everything["commits"]), 2)

    def test_hits_carry_their_id_and_source_lines(self):
        entry = m59_unslop.sample("demo", str(self.root), "main")
        hits = m59_unslop.collect(entry, str(self.root))
        self.assertEqual([(h["id"].split(":", 2)[2], h["context"][0]) for h in hits],
                         [("bare.py:3:swallowed-exception", "try:"),
                          ("tick.py:1:restating-comment", "# increment the counter")])

    def test_a_rule_is_kept_only_when_enough_hits_are_labeled_and_few_are_false(self):
        rule = "debug-print"
        hits = [{"id": f"p:{n}", "project": "p", "rule": rule, "lang": "py"} for n in range(12)]
        rows = {(r["rule"], r["lang"]): r for r in m59_unslop.score(hits, {h["id"]: "true" for h in hits})}
        self.assertEqual((rows[rule, "py"]["verdict"], rows[rule, "py"]["rate"]), ("keep", 0.0))
        two_false = {h["id"]: "true" for h in hits} | {"p:0": "false", "p:1": "false"}
        self.assertEqual({(r["rule"], r["lang"]): r for r in m59_unslop.score(hits, two_false)}[rule, "py"]["verdict"], "drop")
        few = {h["id"]: "true" for h in hits[:9]}
        self.assertEqual({(r["rule"], r["lang"]): r for r in m59_unslop.score(hits, few)}[rule, "py"]["verdict"], "unmeasured")
        self.assertEqual({(r["rule"], r["lang"]): r for r in m59_unslop.score([], {})}["restating-comment", "cpp"]["rate"], None)

    def test_at_most_forty_hits_per_project_and_rule_are_picked(self):
        hits = [{"id": f"p:{n}", "project": "p", "rule": "r", "lang": "py"} for n in range(60)]
        picked = m59_unslop.pick(hits)
        self.assertEqual(len(picked), 40)
        self.assertEqual(picked, m59_unslop.pick(list(reversed(hits))))


if __name__ == "__main__":
    unittest.main()
