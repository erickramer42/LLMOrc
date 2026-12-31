"""agent_tools measure on real git repositories: the next number and file, and each way a registration commit or an entry fails its check."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import measure  # noqa: E402
from tests.test_agent_lanes import call  # noqa: E402

IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false")
FOLDER = "docs/decisions"
INDEX = f"{FOLDER}/index-measurements.md"
FILE = f"{FOLDER}/measurements-01-on.md"
HEADER = "# Measurements 1 and after\n\nScope line.\n"
SECTION = "\n## [Measurements 1 and after](measurements-01-on.md)\n\nScope line.\n\n"
INDEX_TEXT = "# Measurement Index\n" + SECTION
DECISION = "Decision: under the ship rule's bar, so it stays off and the design is rethought first."


def entry(n: int, sha: str = "pending", body: str | None = None, tail: str = "") -> str:
    core = body if body is not None else ("Question: does it help?\nPrediction (2026-12-16, before any sample): a lift.\n"
                                          "Ship rule: ship when the lift is at least 0.2.\n")
    return f"## M-{n:02d}: Title {n}\n\nStatus: Registered, not run.\nRegistered: {sha}\n\n{core}{tail}"


class Repo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q")
        self.write("STATUS.md", "# Status\n\n## In progress\n")
        self.write(INDEX, "# Measurement Index\n" + SECTION)
        self.write(f"{FOLDER}/README.md", "# Decisions\n")
        self.write(FILE, HEADER)
        self.commit("base")

    def git(self, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(self.root), *IDENTITY, *args], capture_output=True, check=True)
        return done.stdout.decode().strip()

    def write(self, name: str, text: str, mode: str = "w") -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, mode, encoding="utf-8", newline="\n") as handle:
            handle.write(text)

    def read(self, name: str) -> str:
        return (self.root / name).read_text(encoding="utf-8")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def register(self, n: int = 1, index: bool = True, beside: dict | None = None, text: str | None = None) -> str:
        self.write(FILE, text if text is not None else "\n" + entry(n), "a")
        if index:
            self.write(INDEX, f"- Title {n} (M-{n:02d})\n", "a")
        self.write("STATUS.md", f"- M-{n:02d} registered\n", "a")
        for name, body in (beside or {}).items():
            self.write(name, body)
        return self.commit(f"register M-{n:02d}")

    def cite(self, sha: str, n: int = 1) -> None:
        self.write(FILE, self.read(FILE).replace(f"M-{n:02d}: Title {n}\n\nStatus: Registered, not run.\nRegistered: pending",
                                                 f"M-{n:02d}: Title {n}\n\nStatus: Registered, not run.\nRegistered: {sha}"))
        self.commit(f"cite M-{n:02d}")

    def check(self, ident: str = "M-01") -> tuple:
        return call("measure", "check", ident, "--root", str(self.root))


class CheckTests(Repo):
    def test_a_clean_registration_passes(self):
        self.cite(self.register())
        status, out, _ = self.check()
        self.assertEqual((status, out.splitlines()[-1][:11]), (0, "M-01: OK (r"))

    def test_each_failure_names_its_fix(self):
        cases = [
            ("another file", dict(beside={"src.py": "x = 1\n"}), "also changes src.py"),
            ("a second bullet", dict(beside={INDEX: INDEX_TEXT + "- Title 1 (M-01)\n- Other (M-09)\n"}),
             f"changes {INDEX} beyond M-01's bullet"),
            ("an index line rewritten", dict(beside={INDEX: INDEX_TEXT.replace("Scope line.", "New.") + "- Title 1 (M-01)\n"}),
             f"changes {INDEX} beyond M-01's bullet"),
            ("no index bullet", dict(index=False), "adds no `- <title> (M-01)` bullet"),
            ("no prediction", dict(text="\n" + entry(1, body="Question: q?\n")), "no Prediction or no Ship rule"),
            ("no ship rule", dict(text="\n" + entry(1, body="Prediction (d): x.\n")), "no Prediction or no Ship rule"),
        ]
        for name, kwargs, want in cases:
            with self.subTest(name):
                self.setUp()
                self.cite(self.register(**kwargs))
                status, out, _ = self.check()
                self.assertEqual(status, 1)
                self.assertIn(want, out)

    def test_the_readme_measurements_count_may_move_with_a_registration_and_nothing_else_in_it(self):
        readme = ("# Project\n\n- Measured like an experiment: 5 registered measurements, each with a\n"
                  "  prediction and ship rule written before its first sample.\n- Other line.\n")
        count = "5 registered measurements"
        cases = [
            ("the count moves", readme.replace(count, "6 registered measurements"), 0, ""),
            ("the count gains a digit", readme.replace(count, "10 registered measurements"), 0, ""),
            ("the count is unchanged", readme.replace("- Other line.", "- Other line.\n"), 1, "also changes README.md"),
            ("the count moves and the text after it changes", readme.replace(f"{count}, each", "6 registered measurements, every"),
             1, "also changes README.md"),
            ("the count moves and the text before it changes", readme.replace("Measured like", "Measured as").replace(count, "6 registered measurements"),
             1, "also changes README.md"),
            ("the count moves and the label's word changes", readme.replace(count, "6 measurements"),
             1, "also changes README.md"),
            ("the count moves and another line changes", readme.replace(count, "6 registered measurements")
             .replace("Other line.", "Another line."), 1, "also changes README.md"),
            ("another line only", readme.replace("Other line.", "Another line."), 1, "also changes README.md"),
            ("a line that is not the measurements count", readme.replace("Project", "Project 2"), 1, "also changes README.md"),
            ("the count line is rewritten as prose", readme.replace(count, "about 5 registered measurements"),
             1, "also changes README.md"),
        ]
        for name, new_readme, status, want in cases:
            with self.subTest(name):
                self.setUp()
                self.write("README.md", readme)
                self.commit("add the README")
                self.cite(self.register(beside={"README.md": new_readme}))
                got, out, _ = self.check()
                self.assertEqual(got, status, out)
                if want:
                    self.assertIn(want, out)

    def test_the_repository_readme_line_is_the_one_the_doc_check_counts(self):
        config = json.loads((REPO_ROOT / "profiles/llmorch/ci-projects.json").read_text(encoding="utf-8"))
        labels = [c["label"] for c in config["projects"]["llmorch"]["doc_check"]["counts"] if c.get("count") == "headings"]
        self.assertEqual(labels, [measure.COUNT_LABEL])
        line = next(ln for ln in (REPO_ROOT / "README.md").read_text(encoding="utf-8").splitlines()
                    if measure.README_COUNT.search(ln))
        self.assertTrue(measure._readme_count_only(measure.Diff(
            added=[(1, line.replace(measure.README_COUNT.search(line).group(1), "1"))], removed=[line])))

    def test_the_readme_count_is_not_allowed_in_a_registration_that_deletes_or_adds_the_file(self):
        self.cite(self.register(beside={"README.md": "- 6 registered measurements, each with its prediction\n"}))
        status, out, _ = self.check()
        self.assertEqual(status, 1)
        self.assertIn("also changes README.md", out)

    def test_a_registration_that_rewrites_or_adds_elsewhere_fails(self):
        self.cite(self.register(1))
        other = self.read(FILE).replace("Status: Registered, not run.", "Status: Run.", 1)
        self.write(FILE, other + "\n" + entry(2))
        self.write(INDEX, "- Title 2 (M-02)\n", "a")
        sha = self.commit("register M-02 and rewrite M-01")
        self.write(FILE, self.read(FILE).replace("Registered: pending", f"Registered: {sha}"))
        self.commit("cite")
        status, out, _ = self.check("M-02")
        self.assertEqual(status, 1)
        self.assertIn("rewrites 1 line(s)", out)

    def test_an_old_layout_registration_is_judged_by_the_old_files(self):
        old = f"{FOLDER}/0002-adjudication.md"
        body = "\n## Fortieth Measurement\n\n**Prediction.** a lift.\n\n**Ship rules.** ship at 0.2.\n"
        self.write(old, body)
        sha = self.commit("register M-01 in the old files")
        self.write(FILE, "\n" + entry(1, sha), "a")
        self.commit("move the entry")
        self.assertEqual(self.check()[0], 0)
        self.setUp()
        self.write(old, "\n## Fortieth Measurement\n\nNo rules here.\n")
        self.write("src.py", "x = 1\n")
        sha = self.commit("register")
        self.write(FILE, "\n" + entry(1, sha), "a")
        self.commit("move the entry")
        status, out, _ = self.check()
        self.assertEqual(status, 1)
        self.assertIn("adds no Prediction or no Ship rule line to the old 0002 files", out)
        self.assertIn("also changes src.py", out)

    def test_a_commit_that_did_not_touch_the_entry_fails(self):
        base = self.git("rev-parse", "HEAD")
        sha = self.register()
        self.write(FILE, self.read(FILE).replace("Registered: pending", f"Registered: {base}"))
        self.commit("cite the wrong commit")
        status, out, _ = self.check()
        self.assertEqual(status, 1)
        self.assertIn("did not add or change M-01's entry", out)
        self.assertNotEqual(sha, base)

    def test_a_bad_registered_line_fails(self):
        self.register()
        cases = [("pending", "pending", "is `Registered: pending`"), ("no sha", "soon", "has no `Registered: <full sha>`"),
                 ("not a commit", "a" * 40, "is not a commit here")]
        for name, value, want in cases:
            with self.subTest(name):
                self.write(FILE, self.read(FILE).replace(self.read(FILE).split("Registered: ")[1].split("\n")[0], value))
                self.commit(name)
                status, out, _ = self.check()
                self.assertEqual(status, 1)
                self.assertIn(want, out)

    def test_a_sha_off_the_branch_fails(self):
        self.git("checkout", "-q", "-b", "side")
        side = self.register()
        self.git("checkout", "-q", "-")
        self.write(FILE, "\n" + entry(1, side), "a")
        self.write(INDEX, "- Title 1 (M-01)\n", "a")
        self.commit("entry on main citing a side commit")
        status, out, _ = self.check()
        self.assertEqual(status, 1)
        self.assertIn("is not an ancestor of HEAD", out)

    def test_a_sample_before_the_registration_fails_and_one_after_passes(self):
        self.write("docs/fixtures/m01_runs.jsonl", "{}\n")
        self.write("docs/fixtures/m01_heads.json", "[]\n")
        self.commit("a run before registering, and the heads chosen before it")
        self.cite(self.register())
        status, out, _ = self.check()
        self.assertEqual(status, 1)
        self.assertIn("sample file docs/fixtures/m01_runs.jsonl was added", out)
        self.assertNotIn("m01_heads", out)
        self.git("rm", "-q", "docs/fixtures/m01_runs.jsonl")
        self.commit("drop it")
        self.write("docs/fixtures/m01_runs.jsonl", '{"run": 2}\n')
        self.commit("run again after registering")
        self.assertEqual(self.check()[0], 0)

    def test_a_pre_registration_sample_added_back_unchanged_still_fails(self):
        self.write("docs/fixtures/m01_runs.jsonl", '{"run": 1}\n')
        old = self.commit("a run before registering")
        self.cite(self.register())
        for name, away, back in (("deleted and re-added", ["rm", "-q"], None), ("renamed away and back", ["mv"], ["mv"])):
            with self.subTest(name):
                parked = "docs/fixtures/parked.txt"
                self.git(*away, "docs/fixtures/m01_runs.jsonl", *([parked] if back else []))
                self.commit("away")
                if back:
                    self.git(*back, parked, "docs/fixtures/m01_runs.jsonl")
                else:
                    self.write("docs/fixtures/m01_runs.jsonl", '{"run": 1}\n')
                self.commit("back")
                status, out, _ = self.check()
                self.assertEqual(status, 1)
                self.assertIn(f"m01_runs.jsonl holds the same bytes as {old[:10]}", out)

    def test_a_deleted_file_with_a_quoted_name_counts(self):
        self.write("docs/caf\u00e9.md", "x\n")
        self.commit("a file to delete")
        self.git("rm", "-q", "docs/caf\u00e9.md")
        self.cite(self.register())
        status, out, _ = self.check()
        self.assertEqual(status, 1)
        self.assertIn("also changes docs/caf\u00e9.md", out)
        quoted = 'diff --git "a/docs/caf\\303\\251.md" "b/docs/caf\\303\\251.md"\ndeleted file mode 100644\n'
        self.assertEqual(measure.parse_diff(quoted)["docs/caf\u00e9.md"].status, "deleted")

    def test_a_registration_that_deletes_a_file_fails(self):
        self.write("src.py", "x = 1\n")
        self.commit("code")
        self.git("rm", "-q", "src.py")
        self.cite(self.register())
        status, out, _ = self.check()
        self.assertEqual(status, 1)
        self.assertIn("also changes src.py", out)

    def start_file(self, body: str, index: str) -> None:
        name = f"{FOLDER}/measurements-02-on.md"
        self.write(name, "# Measurements 2 and after\n\nScope line.\n\n" + body)
        self.write(INDEX, index, "a")
        self.write("STATUS.md", "- M-02 registered\n", "a")
        sha = self.commit("register M-02 in a new file")
        self.write(name, self.read(name).replace("Registered: pending", f"Registered: {sha}", 1))
        self.commit("cite M-02")

    def test_a_new_file_and_its_index_section_pass(self):
        self.cite(self.register())
        self.start_file(entry(2), "\n## [Measurements 2 and after](measurements-02-on.md)\n\nScope.\n\n- Title 2 (M-02)\n")
        status, out, _ = self.check("M-02")
        self.assertEqual((status, out.splitlines()[-1][:11]), (0, "M-02: OK (r"))

    def test_a_new_file_or_index_holding_more_than_the_entry_fails(self):
        section = "\n## [Measurements 2 and after](measurements-02-on.md)\n\nScope.\n\n- Title 2 (M-02)\n"
        cases = [("a second entry", entry(2) + "\n" + entry(3), section, "outside M-02"),
                 ("an index prose line", entry(2), section + "\nAnother line.\n", f"changes {INDEX} beyond M-02's bullet"),
                 ("a section with no new file", entry(2), "\n## Other\n\n- Title 2 (M-02)\n",
                  f"changes {INDEX} beyond M-02's bullet")]
        for name, body, index, want in cases:
            with self.subTest(name):
                self.setUp()
                self.cite(self.register())
                self.start_file(body, index)
                status, out, _ = self.check("M-02")
                self.assertEqual(status, 1)
                self.assertIn(want, out)

    def test_an_unreadable_sample_history_fails(self):
        self.cite(self.register())
        real = measure.git

        def failing(root, *args, run=None):
            return (1, "") if args[0] == "ls-files" else real(root, *args, run=run)

        with mock.patch.object(measure, "git", failing):
            status, out, _ = self.check()
        self.assertEqual(status, 1)
        self.assertIn("cannot read the sample history: git ls-files failed", out)

    def test_a_sample_after_the_registration_passes(self):
        self.cite(self.register())
        self.write("docs/fixtures/m01_runs.jsonl", "{}\n")
        self.commit("the run")
        self.assertEqual(self.check()[0], 0)

    def test_a_result_names_its_decision(self):
        self.cite(self.register())
        cases = [("result only", "Result (2026-12-17): 3 of 10.\n", "no `Decision:` line"),
                 ("empty decision", "Result (2026-12-17): 3 of 10.\nDecision: no.\n", "names no decision"),
                 ("decision only", f"{DECISION}\n", "has a Decision and no Result"),
                 ("status without result", "", "Status says it ran")]
        for name, tail, want in cases:
            with self.subTest(name):
                text = self.read(FILE)
                text = text.replace("Status: Registered, not run.", "Status: Run 2026-12-17; below the bar.") \
                    if name == "status without result" else text
                self.write(FILE, text.rstrip("\n") + "\n" + tail)
                self.commit(name)
                status, out, _ = self.check()
                self.assertEqual(status, 1)
                self.assertIn(want, out)
                self.git("reset", "-q", "--hard", "HEAD~1")
        self.write(FILE, self.read(FILE).rstrip("\n") + f"\nResult (2026-12-17): 3 of 10.\n{DECISION}\n")
        self.commit("whole")
        self.assertEqual(self.check()[0], 0)

    def test_refusals(self):
        self.register()
        for name, argv, want in [("not an id", ["check", "58"], "not a measurement id"),
                                 ("no entry", ["check", "M-09"], "no entry M-09"),
                                 ("no id", ["check"], "needs an id")]:
            with self.subTest(name):
                status, _, err = call("measure", *argv, "--root", str(self.root))
                self.assertEqual((status, want in err), (2, True))

    def test_json_carries_the_problems(self):
        self.cite(self.register(beside={"src.py": "x = 1\n"}))
        _, out, _ = call("measure", "check", "M-01", "--root", str(self.root), "--json")
        got = json.loads(out)["result"]
        self.assertEqual(got["id"], "M-01")
        self.assertTrue(any("src.py" in p for p in got["problems"]))


class DiffTests(unittest.TestCase):
    def test_a_removed_line_that_looks_like_a_header_is_still_a_removal(self):
        text = ("diff --git a/x.md b/x.md\nindex 1..2 100644\n--- a/x.md\n+++ b/x.md\n@@ -3,2 +3,1 @@\n--- rule\n-b\n+c\n"
                "diff --git a/new.md b/new.md\nnew file mode 100644\n--- /dev/null\n+++ b/new.md\n@@ -0,0 +1,2 @@\n+a\n+b\n")
        got = measure.parse_diff(text)
        self.assertEqual((got["x.md"].removed, got["x.md"].added), (["-- rule", "b"], [(3, "c")]))
        self.assertEqual((got["new.md"].status, got["new.md"].added), ("new", [(1, "a"), (2, "b")]))

    def test_a_deleted_a_mode_only_and_a_binary_file_each_count(self):
        text = ("diff --git a/src.py b/src.py\ndeleted file mode 100644\nindex 1..0\n--- a/src.py\n+++ /dev/null\n"
                "@@ -1 +0,0 @@\n-x = 1\n"
                "diff --git a/run.sh b/run.sh\nold mode 100644\nnew mode 100755\n"
                "diff --git a/docs/fixtures/m73_runs.bin b/docs/fixtures/m73_runs.bin\nnew file mode 100644\n"
                "index 0..1\nBinary files /dev/null and b/docs/fixtures/m73_runs.bin differ\n")
        got = measure.parse_diff(text)
        self.assertEqual(sorted(got), ["docs/fixtures/m73_runs.bin", "run.sh", "src.py"])
        self.assertEqual((got["src.py"].status, got["src.py"].removed), ("deleted", ["x = 1"]))
        self.assertEqual(got["docs/fixtures/m73_runs.bin"].status, "new")


class NextTests(Repo):
    def test_the_next_number_and_its_file(self):
        self.cite(self.register())
        status, out, _ = call("measure", "next", "--root", str(self.root))
        self.assertEqual(status, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], "next: M-02")
        self.assertIn(f"file: {FILE} (room;", lines[1])
        self.assertIn('section "## [Measurements 1 and after](measurements-01-on.md)": add `- <title> (M-02)`', lines[2])

    def test_a_full_file_needs_a_new_one(self):
        self.write(FILE, "\n" + entry(1) + "".join(f"line {i}\n" for i in range(262)), "a")
        self.write(INDEX, "- Title 1 (M-01)\n", "a")
        self.commit("full")
        _, out, _ = call("measure", "next", "--root", str(self.root))
        self.assertIn("next: M-02", out)
        self.assertIn(f"file: {FOLDER}/measurements-2-on.md (a new file;", out)
        self.assertIn("a new file adds a section to the index", out)
        self.assertIn("add `## [Measurements 2 and after](measurements-2-on.md)`", out)

    def test_a_full_open_file_is_closed_before_the_registration(self):
        self.write(FILE, "\n" + entry(1) + "".join(f"line {i}\n" for i in range(262)), "a")
        self.commit("full")
        _, out, _ = call("measure", "next", "--root", str(self.root))
        self.assertIn("retitle or rename the closed `-on` file measurements-01-on.md (to measurements-1-1.md", out)
        self.assertIn("and its index heading in a commit before the registration", out)

    def test_a_ranged_name_that_runs_past_its_last_entry_is_renamed(self):
        self.git("mv", FILE, f"{FOLDER}/measurements-01-66.md")
        self.write(f"{FOLDER}/measurements-01-66.md", "\n" + entry(1) + "".join(f"line {i}\n" for i in range(262)), "a")
        self.commit("full under a ranged name")
        _, out, _ = call("measure", "next", "--root", str(self.root))
        self.assertIn("rename measurements-01-66.md to measurements-1-1.md", out)

    def test_a_closed_file_with_a_stray_entry_is_not_the_last_file(self):
        closed = f"{FOLDER}/measurements-01-02.md"
        self.git("mv", FILE, closed)
        self.write(closed, "\n" + entry(1) + "\n" + entry(2) + "\n" + entry(5), "a")
        self.write(f"{FOLDER}/measurements-03-on.md", "# Measurements 3 and after\n\n" + entry(3) + "\n" + entry(4))
        self.write(INDEX, "\n## [Measurements 3 and after](measurements-03-on.md)\n\n- Title 3 (M-03)\n", "a")
        self.commit("a stray M-05 in a closed file")
        _, out, _ = call("measure", "next", "--root", str(self.root))
        lines = out.splitlines()
        self.assertEqual(lines[0], "next: M-06")
        self.assertIn(f"file: {FOLDER}/measurements-03-on.md (room;", lines[1])
        self.assertNotIn("rename", out)

    def lay(self, files: dict[str, list[int]]) -> list[str]:
        if (self.root / FILE).exists():
            self.git("rm", "-q", "-f", FILE)
        for name, numbers in files.items():
            self.write(f"{FOLDER}/{name}", "\n".join(entry(n) for n in numbers))
        self.commit("lay the files")
        _, out, _ = call("measure", "next", "--root", str(self.root))
        return out.splitlines()

    def test_which_file_next_names_when_a_name_and_its_entries_disagree(self):
        cases = [
            ("a stray entry that is not the file's last heading", {"measurements-01-02.md": [1, 5, 2],
             "measurements-03-on.md": [3, 4]}, "next: M-06", "measurements-03-on.md", False),
            ("a name that only lags its entries", {"measurements-01-02.md": [1, 2], "measurements-03-04.md": [3, 4, 5, 6]},
             "next: M-07", "measurements-03-04.md", "rename it to measurements-3-7.md"),
            ("a stray entry in every file", {"measurements-01-02.md": [1, 2, 5], "measurements-03-04.md": [3, 4, 9]},
             "next: M-10", "measurements-03-04.md", False)]
        for name, files, nxt, where, rename in cases:
            with self.subTest(name):
                lines = self.lay(files)
                self.assertEqual(lines[0], nxt)
                self.assertIn(f"file: {FOLDER}/{where} (room;", lines[1])
                self.assertEqual(any("rename" in ln for ln in lines), bool(rename))
                if rename:
                    self.assertTrue(any(rename in ln for ln in lines))
                self.git("rm", "-q", "-f", *[f"{FOLDER}/{n}" for n in files])

    def test_no_entry_at_all_is_refused(self):
        status, _, err = call("measure", "next", "--root", str(self.root))
        self.assertEqual((status, "no measurement entry" in err), (2, True))


if __name__ == "__main__":
    unittest.main()
