"""Tests of scripts/adr_check.py: the ADR size cap and the ratchet on the files over it."""
import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("adr_check", ROOT / "scripts" / "adr_check.py")
adr_check = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(adr_check)

OLD = "docs/decisions/0001-old.md"
SUB = "docs/decisions/0002/m01-section.md"
INDEX = "docs/decisions/README.md"
ROWS = "| # | Decision | Status |\n|---|---|---|\n"
ROW1 = "| [0001](0001-old.md) | Old | Accepted |\n"


def adr(status="Accepted", supersedes=None):
    head = ["# ADR", "", "Date: 2026-12-04", f"Status: {status}"]
    if supersedes:
        head.append(f"Supersedes: {supersedes}")
    return "\n".join(head) + "\n"


class AdrCheckTests(unittest.TestCase):
    def tree(self, sizes):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "docs" / "decisions").mkdir(parents=True)
        for rel, n in sizes.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x\n" * n, encoding="utf-8")
        return root

    def test_size_cap_and_ratchet(self):
        cases = [
            ("new file at the cap", {OLD: 10}, {}, []),
            ("new file over the cap", {OLD: 11}, {}, ["over the 10-line cap"]),
            ("section file over the cap", {SUB: 11}, {}, ["over the 10-line cap"]),
            ("ratcheted file at its record", {OLD: 15}, {OLD: 15}, []),
            ("ratcheted file grown", {OLD: 16}, {OLD: 15}, ["over its ratchet of 15"]),
            ("ratcheted file shrunk", {OLD: 12}, {OLD: 15}, ["set its RATCHET entry in scripts/adr_check.py to 12"]),
            ("ratcheted file within the cap", {OLD: 9}, {OLD: 15}, ["remove its RATCHET entry"]),
            ("ratchet entry of no file", {}, {OLD: 15}, ["not an ADR file"]),
            ("the index is not an ADR", {INDEX: 11}, {}, []),
        ]
        for name, sizes, ratchet, want in cases:
            with self.subTest(name):
                got = adr_check.size_problems(self.tree(sizes), ratchet=ratchet, cap=10)
                self.assertEqual(len(got), len(want), got)
                for line, part in zip(got, want):
                    self.assertIn(part, line)

    def test_supersede_links_agree_both_ways(self):
        cases = [
            ("both sides", adr("Superseded by ADR-0002"), adr(supersedes="ADR-0001"), []),
            ("old status not set", adr(), adr(supersedes="ADR-0001"),
             ["set ADR-0001's Status to `Superseded by ADR-0002`"]),
            ("new has no Supersedes line", adr("Superseded by ADR-0002"), adr(),
             ["give ADR-0002 a `Supersedes: ADR-0001` line"]),
            ("superseded by another", adr("Superseded by ADR-0003"), adr(supersedes="ADR-0001"),
             ["give ADR-0003 a `Supersedes: ADR-0001` line", "set ADR-0001's Status"]),
            ("superseded by two, one link missing",
             adr("Superseded by ADR-0003 in part and ADR-0002 in part"), adr(supersedes="ADR-0001"),
             ["give ADR-0003 a `Supersedes: ADR-0001` line"]),
            ("no such ADR", None, adr(supersedes="ADR-0001"), ["ADR-0001, which doesn't exist"]),
            ("prose mention is not a link", adr(), adr() + "Supersedes the triage of ADR-0001.\n", []),
        ]
        for name, old, new, want in cases:
            with self.subTest(name):
                root = self.tree({})
                (root / "docs/decisions/0002-new.md").write_text(new, encoding="utf-8")
                if old is not None:
                    (root / OLD).write_text(old, encoding="utf-8")
                got = adr_check.supersede_problems(root)
                self.assertEqual(len(got), len(want), got)
                for part in want:
                    self.assertTrue(any(part in line for line in got), (part, got))

    def test_index_matches_the_adr_files(self):
        cases = [
            ("agrees", adr(), ROWS + ROW1, []),
            ("long status reduced to its kind", adr("Accepted. A running log"), ROWS + ROW1, []),
            ("superseded lists its ADRs",
             adr("Superseded by ADR-0003 in a rule and ADR-0004 in another; the rest stands"),
             ROWS + "| [0001](0001-old.md) | Old | Superseded by ADR-0003, ADR-0004 |\n", []),
            ("no index", adr(), None, ["README.md: missing: add the index"]),
            ("file not in the index", adr(), ROWS, ["ADR-0001 is not in docs/decisions/README.md: add a row"]),
            ("no Status line", "# ADR\n\nDate: 2026-12-04\n", ROWS + ROW1, ["ADR-0001 has no Status line: add"]),
            ("row of a gone file", adr(), ROWS + ROW1 + "| [0007](0007-gone.md) | Gone | Accepted |\n",
             ["row 0007 has no ADR file: remove the row"]),
            ("row links the wrong file", adr(), ROWS + "| [0001](0009-other.md) | Old | Accepted |\n",
             ["row 0001 links 0009-other.md, which isn't ADR-0001's file: fix the link"]),
            ("status differs", adr("Superseded by ADR-0002"), ROWS + ROW1,
             ["row 0001 says `Accepted` but ADR-0001's Status is `Superseded by ADR-0002`: set the row's Status"]),
        ]
        for name, text, index, want in cases:
            with self.subTest(name):
                root = self.tree({})
                (root / OLD).write_text(text, encoding="utf-8")
                if index is not None:
                    (root / INDEX).write_text(index, encoding="utf-8")
                got = adr_check.index_problems(root)
                self.assertEqual(len(got), len(want), got)
                for part in want:
                    self.assertTrue(any(part in line for line in got), (part, got))

    def test_the_repository_passes_and_an_over_cap_tree_names_the_fix(self):
        root = self.tree({OLD: adr_check.CAP + 1})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(adr_check.main([str(root)]), 1)
            self.assertEqual(adr_check.main([str(ROOT)]), 0, out.getvalue())
        self.assertIn("a section file of its own", out.getvalue())
        self.assertIn("a new short ADR that supersedes this one", out.getvalue())


if __name__ == "__main__":
    unittest.main()
