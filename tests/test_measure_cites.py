"""measure check and the pre-commit hook warn on a cited M-NN figure its entry does not state and on an SE its counts do not give."""

import clean_env  # noqa: F401  # isort: skip
import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import measure, measure_cites  # noqa: E402
from tests.test_agent_lanes import call  # noqa: E402

_SPEC = importlib.util.spec_from_file_location("adr_check", REPO_ROOT / "scripts" / "adr_check.py")
adr_check = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(adr_check)

FOLDER = "docs/decisions"
M72 = ("## M-72: The combined reader\n\nStatus: Scored.\nRegistered: pending\n\n"
       "Result: three count items add 0.036 to recall, one item alone half of that; valid share 48.8%.\n")
M26 = ("## M-26: Other reviewers' findings\n\nStatus: Scored.\nRegistered: pending\n\n"
       "Result: the hedge check demoted 6 valid findings, all arm Q. Hedge rate 7 of 250.\n")
M80_COUNTS = ("Noise, from M-72's per-bug counts (stored finds in 5 runs: 4, 1, 0, 2, 4, 1, 5 and four zeros, 17 of 55 = 0.309): mean "
              "recall is the mean of eleven per-bug rates, so one arm's SE is the square root of the sum of p(1-p)/5 over the eleven "
              "bugs, divided by 11: {se}.\n")
M81_SUMS = ("M-48's per-bug rates (stored finds in 5 runs: 4, 5, 3, 1 and seven zeros) give a sum of p(1-p) of {first}; M-41's (28 "
            "of 33, 23 of 34, 3 of 33, 2 of 34, 1 of 31, 1 of 29, five zeros) give {second}.\n")


def entry(n: int, body: str) -> str:
    return f"## M-{n:02d}: Title\n\nStatus: Registered, not run.\nRegistered: pending\n\n{body}"


COUNTS_OF = {"M-72": "4 1 0 2 4 1 5 17 55 0.309", "M-48": "4 5 3 1 5", "M-41": "28 33 23 34 3 2 1 31 29"}


def warnings_for(text: str, others: dict[str, str], own: str = "M-90") -> list[str]:
    return measure_cites.entry_warnings(text, own, 1, {**COUNTS_OF, **others})


class CitedFigures(unittest.TestCase):
    others = {"M-72": M72, "M-26": M26}

    def test_a_figure_swapped_for_another_is_found(self):
        text = entry(90, "Basis: M-72's three count items are +0.018 over stored.\n")
        got = warnings_for(text, self.others)
        self.assertEqual(len(got), 1, got)
        self.assertIn("cites +0.018 for M-72", got[0])
        self.assertTrue(got[0].startswith("line 6:"), got[0])

    def test_the_right_figure_is_not_flagged(self):
        text = entry(90, "Basis: M-72's three count items are +0.036 over stored, a valid share of 48.8%.\n")
        self.assertEqual(warnings_for(text, self.others), [])

    def test_a_share_the_entry_does_not_state_is_found(self):
        text = entry(90, "Top of the range: M-26's other reviewer, 6 of 7, 86%, from a different reader.\n")
        got = warnings_for(text, self.others)
        self.assertEqual(len(got), 1, got)
        self.assertIn("cites 86% for M-26", got[0])

    def test_a_figure_that_needs_a_missing_entry_is_found(self):
        got = warnings_for(entry(90, "Basis: M-11 saw 0.4 here.\n"), self.others)
        self.assertEqual(len(got), 1, got)
        self.assertIn("M-11, which has no entry", got[0])

    def test_dates_ids_link_targets_and_the_next_sentence_are_not_figures(self):
        text = entry(90, "Basis: [M-72](measurements-72-on.md#m-72-the-combined-reader) ran 2026-12-26 at prompt v11.4 and #302. "
                         "The next sentence says 0.999.\n")
        self.assertEqual(warnings_for(text, self.others), [])

    def test_a_figure_is_read_up_to_the_next_reference(self):
        text = entry(90, "Basis: M-72 0.036 and M-26 7 of 250.\n")
        self.assertEqual(warnings_for(text, self.others), [])

    def test_a_percent_may_be_cited_as_its_fraction(self):
        self.assertEqual(warnings_for(entry(90, "Basis: M-72's valid share was 0.488.\n"), self.others), [])


class SeArithmetic(unittest.TestCase):
    def test_a_wrong_se_from_the_counts_is_found(self):
        got = warnings_for(entry(90, M80_COUNTS.format(se="0.048")), {})
        self.assertEqual(len(got), 1, got)
        self.assertIn("states an SE of 0.048 from counts that give 0.038", got[0])

    def test_the_right_se_passes(self):
        self.assertEqual(warnings_for(entry(90, M80_COUNTS.format(se="0.038")), {}), [])

    def test_a_wrong_sum_of_p_1_minus_p_is_found(self):
        got = warnings_for(entry(90, M81_SUMS.format(first="0.65", second="0.55")), {})
        self.assertEqual(len(got), 1, got)
        self.assertIn("sum of p(1-p) of 0.65", got[0])
        self.assertIn("sum to 0.56", got[0])

    def test_the_right_sums_pass_for_both_count_forms(self):
        self.assertEqual(warnings_for(entry(90, M81_SUMS.format(first="0.56", second="0.55")), {}), [])

    def test_a_wrong_count_of_bugs_is_found(self):
        text = M80_COUNTS.replace("the eleven bugs", "the twelve bugs").format(se="0.038")
        got = warnings_for(entry(90, text), {})
        self.assertTrue(any("twelve bugs but lists 11 counts" in w for w in got), got)

    def test_a_square_root_stated_beside_its_numbers_is_recomputed(self):
        right = "At n = 10 the SE is the square root of 0.56/10 over 11, 0.021.\n"
        wrong = "At n = 10 the SE is the square root of 0.56/10 over 11, 0.031.\n"
        self.assertEqual(warnings_for(entry(90, right), {}), [])
        self.assertEqual(len(warnings_for(entry(90, wrong), {})), 1)


class OnTheEntries(unittest.TestCase):
    def tree(self, files: dict[str, str]) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, text in files.items():
            (root / FOLDER / name).parent.mkdir(parents=True, exist_ok=True)
            (root / FOLDER / name).write_text(text, encoding="utf-8")
        return root

    def files(self, claim: str) -> dict[str, str]:
        return {"measurements-26-on.md": "# Measurements\n\n" + M26 + "\n" + M72 + "\n" + entry(90, claim)}

    def test_measure_check_prints_the_warning_with_its_line_and_keeps_its_status(self):
        root = self.tree(self.files("Basis: M-72's three count items are +0.018.\n"))
        status, out, _ = call("measure", "check", "M-90", "--root", str(root))
        self.assertRegex(out, r"WARN line \d+: M-90 cites \+0\.018 for M-72")
        self.assertEqual(status, 1, out)
        self.assertEqual(measure.cite_warnings(root, "M-72"), [])

    def test_the_warnings_are_in_the_json(self):
        root = self.tree(self.files("Basis: M-72's three count items are +0.018.\n"))
        _, out, _ = call("measure", "check", "M-90", "--root", str(root), "--json")
        self.assertIn('"warnings"', out)
        self.assertIn("cites +0.018 for M-72", out)

    def test_the_hook_warns_on_the_staged_lines_only(self):
        files = self.files("Basis: M-72's three count items are +0.018.\n")
        root = self.tree({"measurements-26-on.md": files["measurements-26-on.md"].replace("+0.018", "+0.036")})
        for argv in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c",
                                                      "commit.gpgsign=false", "commit", "-q", "-m", "x"]):
            subprocess.run(["git", "-C", str(root), *argv], check=True, capture_output=True)
        self.assertEqual(adr_check.cite_warnings(root), [])
        path = root / FOLDER / "measurements-26-on.md"
        path.write_text(path.read_text(encoding="utf-8").replace("+0.036", "+0.018"), encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
        got = adr_check.cite_warnings(root)
        self.assertEqual(len(got), 1, got)
        self.assertIn("measurements-26-on.md line", got[0])
        self.assertIn("cites +0.018 for M-72", got[0])

    def test_adr_check_staged_prints_the_warning_and_does_not_fail_on_it(self):
        root = self.tree(self.files("Basis: M-72's three count items are +0.018.\n"))
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
        out = io.StringIO()
        with redirect_stdout(out):
            adr_check.main([str(root), "--staged"])
        self.assertIn("warning: docs/decisions/measurements-26-on.md line", out.getvalue())


if __name__ == "__main__":
    unittest.main()
