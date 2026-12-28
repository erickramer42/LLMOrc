"""Tests of scripts/adr_check.py: ADRs as numbered files and as area-file entries, the measurement shas and the README index."""
import clean_env  # noqa: F401  # isort: skip
import contextlib
import importlib.util
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("adr_check", ROOT / "scripts" / "adr_check.py")
adr_check = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(adr_check)

D = "docs/decisions/"
OLD = D + "0001-old.md"
NEW = D + "0002-new.md"
AREA = D + "area.md"
OTHER = D + "other.md"
MEAS = D + "measurements.md"
INDEX = D + "README.md"
ROWS = "| # | Decision | Status |\n|---|---|---|\n"
ROW1 = "| [0001](0001-old.md) | Old | Accepted |\n"
SHA = "a" * 40


def adr(status="Accepted", supersedes=None):
    head = ["# ADR", "", "Date: 2026-12-04", f"Status: {status}"]
    if supersedes:
        head.append(f"Supersedes: {supersedes}")
    return "\n".join(head) + "\n"


def entry(num, status="Accepted", supersedes=None, title="Title"):
    lines = [f"## ADR-{num}: {title}", "", f"Status: {status}", "Date: 2026-12-11"]
    if supersedes:
        lines.append(f"Supersedes: {supersedes}")
    return "\n".join(lines) + "\n\nWhy.\n\n"


def area(*entries, name="Area"):
    return f"# {name}\n\nScope.\n\n" + "".join(entries)


def measurement(num, status="Accepted", registered=SHA):
    lines = [f"## M-{num}: Title", "", f"Status: {status}"]
    if registered is not None:
        lines.append(f"Registered: {registered}")
    return "\n".join(lines) + "\n\nPrediction.\n\n"


def section(name, *bullets):
    return f"## [{name.title()}]({name}.md)\n\nScope.\n\n" + "".join(f"- {b}\n" for b in bullets) + "\n"


class AdrCheckTests(unittest.TestCase):
    def tree(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "docs" / "decisions").mkdir(parents=True)
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        return root

    def check(self, func, files, want):
        got = func(self.tree(files))
        self.assertEqual(len(got), len(want), got)
        for part in want:
            self.assertTrue(any(part in line for line in got), (part, got))

    def test_every_number_appears_once(self):
        cases = [
            ("numbered and area", {OLD: adr(), AREA: area(entry("0002"))}, []),
            ("two areas", {AREA: area(entry("0002")), OTHER: area(entry("0003"))}, []),
            ("numbered file and entry", {OLD: adr(), AREA: area(entry("0001"))},
             ["ADR-0001 appears 2 times, in 0001-old.md, area.md: keep one"]),
            ("two entries in two areas", {AREA: area(entry("0002")), OTHER: area(entry("0002"))},
             ["ADR-0002 appears 2 times, in area.md, other.md"]),
            ("two entries in one area", {AREA: area(entry("0002"), entry("0002"))},
             ["ADR-0002 appears 2 times, in area.md, area.md"]),
            ("two measurements", {MEAS: area(measurement("01"), measurement("01"))},
             ["M-01 appears 2 times"]),
            ("a prose heading is not an entry", {AREA: area("## Notes\n\nADR-0001: text\n")}, []),
        ]
        for name, files, want in cases:
            with self.subTest(name):
                self.check(adr_check.number_problems, files, want)

    def test_a_status_line_on_each(self):
        cases = [
            ("numbered", {OLD: adr()}, []),
            ("numbered without", {OLD: "# ADR\n\nDate: 2026-12-04\n"}, ["ADR-0001 in 0001-old.md has no Status line"]),
            ("entry", {AREA: area(entry("0002"))}, []),
            ("entry without", {AREA: area("## ADR-0002: T\n\nDate: 2026-12-11\n\n" + entry("0003"))},
             ["ADR-0002 in area.md has no Status line: add"]),
            ("status of the next entry is not borrowed", {AREA: area("## ADR-0002: T\n\n", entry("0003"))},
             ["ADR-0002 in area.md has no Status line"]),
            ("measurement without", {MEAS: area("## M-01: T\n\nRegistered: x\n")},
             ["M-01 in measurements.md has no Status line"]),
        ]
        for name, files, want in cases:
            with self.subTest(name):
                self.check(adr_check.status_problems, files, want)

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
            ("a see-also aside is not a superseder", adr("Superseded by ADR-0002; see ADR-0013"),
             adr(supersedes="ADR-0001"), []),
            ("no such ADR", None, adr(supersedes="ADR-0001"), ["ADR-0001, which doesn't exist"]),
            ("prose mention is not a link", adr(), adr() + "Supersedes the triage of ADR-0001.\n", []),
        ]
        for name, old, new, want in cases:
            with self.subTest(name):
                files = {NEW: new}
                if old is not None:
                    files[OLD] = old
                self.check(adr_check.supersede_problems, files, want)

    def test_supersede_links_hold_across_both_forms(self):
        cases = [
            ("numbered old, entry new", {OLD: adr("Superseded by ADR-0002"), AREA: area(entry("0002", supersedes="ADR-0001"))}, []),
            ("entry old, numbered new", {AREA: area(entry("0001", "Superseded by ADR-0002")), NEW: adr(supersedes="ADR-0001")}, []),
            ("entry old, entry new", {AREA: area(entry("0001", "Superseded by ADR-0002"), entry("0002", supersedes="ADR-0001"))}, []),
            ("entry old, other area new",
             {AREA: area(entry("0001", "Superseded by ADR-0002")), OTHER: area(entry("0002", supersedes="ADR-0001"))}, []),
            ("two superseders joined by and", {AREA: area(entry("0001", "Superseded by ADR-0002 and ADR-0003"),
                                                         entry("0002", supersedes="ADR-0001"),
                                                         entry("0003", supersedes="ADR-0001"))}, []),
            ("superseders joined by commas, each with a clause",
             {AREA: area(entry("0001", "Superseded by ADR-0002 in a, ADR-0003 in b and ADR-0004 in c; see ADR-0013"),
                         entry("0002", supersedes="ADR-0001"), entry("0003", supersedes="ADR-0001"),
                         entry("0004", supersedes="ADR-0001"))}, []),
            ("numbered old status not set", {OLD: adr(), AREA: area(entry("0002", supersedes="ADR-0001"))},
             ["set ADR-0001's Status to `Superseded by ADR-0002`"]),
            ("entry old status not set", {AREA: area(entry("0001"), entry("0002", supersedes="ADR-0001"))},
             ["set ADR-0001's Status to `Superseded by ADR-0002`"]),
            ("entry new lacks its line", {OLD: adr("Superseded by ADR-0002"), AREA: area(entry("0002"))},
             ["give ADR-0002 a `Supersedes: ADR-0001` line"]),
            ("entry names an ADR that is gone", {AREA: area(entry("0002", supersedes="ADR-0001"))},
             ["ADR-0001, which doesn't exist"]),
            ("entry names a successor that is gone", {AREA: area(entry("0001", "Superseded by ADR-0009"))},
             ["give ADR-0009 a `Supersedes: ADR-0001` line"]),
        ]
        for name, files, want in cases:
            with self.subTest(name):
                self.check(adr_check.supersede_problems, files, want)

    def test_a_measurement_registers_a_sha_that_is_an_ancestor_of_head_or_is_pending_staged(self):
        root = self.tree({})
        git = lambda *a: subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t",
                                         *a], capture_output=True, text=True, check=True).stdout.strip()
        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "first")
        first = git("rev-parse", "HEAD")
        git("commit", "-q", "--allow-empty", "-m", "second")
        head = git("rev-parse", "HEAD")
        git("checkout", "-q", "-b", "side", first)
        git("commit", "-q", "--allow-empty", "-m", "side")
        side = git("rev-parse", "HEAD")
        git("checkout", "-q", "-")
        fill = "fill in the registration commit's full sha before pushing"
        short = "has no `Registered: <full sha>` line"
        cases = [
            ("the first commit", first, False, []),
            ("head itself", head, False, []),
            ("not a commit", SHA, False, ["registers aaaaaaaaaaaa, which isn't a commit here"]),
            ("a commit off this branch", side, False, [f"registers {side[:12]}, which isn't an ancestor of HEAD"]),
            ("a short sha", first[:12], False, [f"has `Registered: {first[:12]}`, not a full sha"]),
            ("no line", None, False, [short]),
            ("pending in CI", "pending", False, [f"M-01 in measurements.md is `Registered: pending`: {fill}"]),
            ("pending staged", "pending", True, []),
            ("a sha staged", first, True, []),
            ("a short sha staged", first[:12], True, ["not a full sha"]),
            ("a sha with a note after it", first + " (the squash commit of #1)", False,
             [f"`Registered: {first} (the squash commit of #1)`, words after the sha"]),
            ("a sha with a note after it staged", head + " note", True, ["words after the sha"]),
            ("a sha with a comma and a note", first + ", the squash commit of #1", False,
             [f"so write `Registered: {first}`"]),
            ("a sha with a bracket straight after", first + "(note)", True, [f"so write `Registered: {first}`"]),
            ("a sha with one hex digit too many", first + "a", False, ["not a full sha"]),
            ("a date", "2026-12-28", False, ["has `Registered: 2026-12-28`, not a full sha"]),
            ("pending with a suffix staged", "pending soon", True, ["has `Registered: pending soon`, not a full sha"]),
            ("capitalized pending staged", "Pending", True, ["not a full sha"]),
            ("not a commit staged", SHA, True, ["registers aaaaaaaaaaaa, which isn't a commit here"]),
            ("a commit off this branch staged", side, True,
             [f"registers {side[:12]}, which isn't an ancestor of HEAD"]),
        ]
        for name, registered, staged, want in cases:
            with self.subTest(name):
                (root / MEAS).parent.mkdir(parents=True, exist_ok=True)
                (root / MEAS).write_text(area(measurement("01", registered=registered)), encoding="utf-8")
                got = adr_check.measurement_problems(root, staged)
                self.assertEqual(len(got), len(want), got)
                for part in want:
                    self.assertTrue(any(part in line for line in got), (part, got))

        with self.subTest("a commit of the branch being merged in"):
            git("merge", "-q", "--no-commit", "--no-ff", "side")
            (root / MEAS).write_text(area(measurement("01", registered=side)), encoding="utf-8")
            self.assertEqual(adr_check.measurement_problems(root, True), [])

    def test_a_cited_sha_must_be_on_the_squash_trunk_and_pending_passes_there(self):
        root = self.tree({})
        git = lambda *a: subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t",
                                         *a], capture_output=True, text=True, check=True).stdout.strip()
        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "trunk")
        git("branch", "trunk")
        on_trunk = git("rev-parse", "HEAD")
        git("commit", "-q", "--allow-empty", "-m", "branch")
        on_branch = git("rev-parse", "HEAD")
        squash = "a squash merge drops this branch's commits, so write `{}: pending` here"
        cases = [
            ("registered on the trunk", on_trunk, [], "trunk", []),
            ("registered on the branch", on_branch, [], "trunk",
             [f"registers {on_branch[:12]}, which isn't on trunk: " + squash.format("Registered")]),
            ("registered on the branch, no trunk", on_branch, [], None, []),
            ("pending with a trunk", "pending", [], "trunk", []),
            ("amended on the trunk", on_trunk, [on_trunk], "trunk", []),
            ("amended on the branch", on_trunk, [on_branch], "trunk",
             [f"cites the amendment {on_branch[:12]}, which isn't on trunk: " + squash.format("Amended")]),
            ("amended pending with a trunk", on_trunk, ["pending"], "trunk", []),
            ("amended pending in CI", on_trunk, ["pending"], None,
             ["is `Amended: pending`: fill in the amending commit's full sha before pushing"]),
            ("amended with a short sha", on_trunk, [on_trunk[:12]], None, ["has `Amended: " + on_trunk[:12]]),
            ("amended with a note after the sha", on_trunk, [on_trunk + " (the squash commit of #408)"], "trunk",
             ["words after the sha: a cite line holds the bare sha alone, so write `Amended: " + on_trunk + "`"]),
            ("amended with no commit", on_trunk, [SHA], None, ["cites the amendment aaaaaaaaaaaa, which isn't a commit here"]),
            ("a trunk that is not a ref", on_trunk, [], "gone", ["the trunk gone isn't a commit here: fetch it"]),
        ]
        for name, registered, amended, trunk, want in cases:
            with self.subTest(name):
                text = measurement("01", registered=registered).replace(
                    "\n\nPrediction", "".join(f"\nAmended: {a}" for a in amended) + "\n\nPrediction")
                (root / MEAS).write_text(area(text), encoding="utf-8")
                got = adr_check.measurement_problems(root, False, trunk)
                self.assertEqual(len(got), len(want), got)
                for part in want:
                    self.assertTrue(any(part in line for line in got), (part, got))

        with self.subTest("main passes --trunk through"), contextlib.redirect_stdout(io.StringIO()) as out:
            (root / MEAS).write_text(area(measurement("01", registered=on_branch)), encoding="utf-8")
            (root / INDEX).write_text(section("measurements", "Title (M-01)"), encoding="utf-8")
            self.assertEqual(adr_check.main([str(root)]), 0, out.getvalue())
            self.assertEqual(adr_check.main([str(root), "--trunk", "trunk"]), 1)
            self.assertIn("isn't on trunk", out.getvalue())

    def test_main_passes_staged_only_to_the_measurement_check(self):
        pending = {MEAS: area(measurement("01", registered="pending")), INDEX: section("measurements", "Title (M-01)")}
        no_status = {MEAS: area("## M-01: T\n\nRegistered: pending\n"), INDEX: section("measurements", "T (M-01)")}
        cases = [("pending in CI", pending, [], 1), ("pending staged", pending, ["--staged"], 0),
                 ("another problem staged", no_status, ["--staged"], 1)]
        for name, files, flags, want in cases:
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(adr_check.main([str(self.tree(files)), *flags]), want)

    def test_index_matches_the_numbered_files(self):
        cases = [
            ("agrees", adr(), ROWS + ROW1, []),
            ("long status reduced to its kind", adr("Accepted. A running log"), ROWS + ROW1, []),
            ("superseded lists its ADRs",
             adr("Superseded by ADR-0003 in a rule and ADR-0004 in another; the rest stands"),
             ROWS + "| [0001](0001-old.md) | Old | Superseded by ADR-0003, ADR-0004 |\n", []),
            ("no index", adr(), None, ["README.md: missing: add the index"]),
            ("file not in the index", adr(), ROWS, ["ADR-0001 is not in docs/decisions/README.md: add a row"]),
            ("row of a gone file", adr(), ROWS + ROW1 + "| [0007](0007-gone.md) | Gone | Accepted |\n",
             ["row 0007 has no ADR file: remove the row"]),
            ("row links the wrong file", adr(), ROWS + "| [0001](0009-other.md) | Old | Accepted |\n",
             ["row 0001 links 0009-other.md, which isn't ADR-0001's file: fix the link"]),
            ("status differs", adr("Superseded by ADR-0002"), ROWS + ROW1,
             ["row 0001 says `Accepted` but ADR-0001's Status is `Superseded by ADR-0002`: set the row's Status"]),
        ]
        for name, text, index, want in cases:
            with self.subTest(name):
                files = {OLD: text}
                if index is not None:
                    files[INDEX] = index
                self.check(adr_check.index_problems, files, want)

    def test_a_row_links_its_own_numbered_file(self):
        rows = ROWS + "| [0001](0002-new.md) | Old | Accepted |\n| [0002](0002-new.md) | New | Accepted |\n"
        self.check(adr_check.index_problems, {OLD: adr(), NEW: adr(), INDEX: rows},
                   ["row 0001 links 0002-new.md, which isn't ADR-0001's file: fix the link"])

    def test_index_matches_the_area_files(self):
        two = {AREA: area(entry("0002"), entry("0003"))}
        cases = [
            ("agrees", two, section("area", "One (0002)", "Two (0003)"), []),
            ("agrees with numbered rows below", {**two, OLD: adr()},
             section("area", "One (0002)", "Two (0003)") + ROWS + ROW1, []),
            ("entry not listed", two, section("area", "One (0002)"),
             ["area.md entry 0003 is not in docs/decisions/README.md: add `- <title> (0003)`"]),
            ("bullet of no entry", two, section("area", "One (0002)", "Two (0003)", "Gone (0009)"),
             ["area.md lists 0009, which has no entry there: remove the bullet"]),
            ("bullet under the wrong file", {**two, OTHER: area(entry("0004"))},
             section("area", "One (0002)", "Two (0003)", "Four (0004)") + section("other"),
             ["area.md lists 0004, which has no entry there", "other.md entry 0004 is not in"]),
            ("file not in the index", two, "",
             ["area.md is not in docs/decisions/README.md: add `## [<Area>](area.md)`"]),
            ("section of no file", {}, section("gone", "One (0002)"),
             ["section links gone.md, which isn't an area file: fix the link"]),
            ("measurement entry listed", {MEAS: area(measurement("01"))}, section("measurements", "Title (M-01)"), []),
            ("measurement entry not listed", {MEAS: area(measurement("01"))}, section("measurements"),
             ["measurements.md entry M-01 is not in docs/decisions/README.md: add `- <title> (M-01)`"]),
            ("a bullet in prose above the sections is not listed", two,
             "- Intro (0002)\n\n" + section("area", "One (0002)", "Two (0003)"), []),
        ]
        for name, files, index, want in cases:
            with self.subTest(name):
                self.check(adr_check.index_problems, {**files, INDEX: "# Index\n\nRule.\n\n" + index}, want)

    def test_main_runs_every_check_and_the_repository_passes(self):
        cases = [
            ("duplicate", {OLD: adr(), AREA: area(entry("0001")), INDEX: ROWS + ROW1 + section("area", "T (0001)")},
             "ADR-0001 appears 2 times"),
            ("no status", {AREA: area("## ADR-0002: T\n\n"), INDEX: section("area", "T (0002)")},
             "ADR-0002 in area.md has no Status line"),
            ("supersede", {OLD: adr(), AREA: area(entry("0002", supersedes="ADR-0001")),
                           INDEX: ROWS + ROW1 + section("area", "T (0002)")},
             "set ADR-0001's Status"),
            ("measurement", {MEAS: area(measurement("01")), INDEX: section("measurements", "T (M-01)")},
             "which isn't a commit here"),
            ("index", {AREA: area(entry("0002")), INDEX: ""}, "area.md is not in docs/decisions/README.md"),
        ]
        for name, files, want in cases:
            with self.subTest(name):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(adr_check.main([str(self.tree(files))]), 1)
                self.assertIn(want, out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(adr_check.main([str(ROOT), "--staged"]), 0, out.getvalue())


if __name__ == "__main__":
    unittest.main()
