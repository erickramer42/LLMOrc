"""agent_tools followups on a temporary git repository and a sample roadmap section."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import git_template  # noqa: E402
from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import followups  # noqa: E402

TODAY = date(2026, 12, 14)
IDENTITY = {"GIT_AUTHOR_NAME": "Ann Author", "GIT_AUTHOR_EMAIL": "ann@example.com",
            "GIT_COMMITTER_NAME": "Cy Committer", "GIT_COMMITTER_EMAIL": "cy@example.com"}
CONFIG = {"roadmap": "$FOLLOWUPS_TEST_ROADMAP", "section": "^## Follow-ups", "item": "^- ",
          "trunk": "main", "default_days": 30, "max_days": 60, "common": 2,
          "ignore_files": ["CHANGELOG.md"]}
SECTION = """## Watch
- a watch item that cites #296 landed and is not a follow-up.

## Follow-ups (no block; for a lane)
- Car 12-13 (cap landed in #296): list F110.
- Flake 12-13 (#301 verify): rerun it.
- Dedupe 12-13: one helper in win_utf8.h, plugin's copy_text.
- Sweep 12-13, one topic each: A open;
  D done (#296).

Moved from the board: an old paragraph that says landed in #296.
- After the paragraph, still an item 12-13 with no cite.

## Backlog: not in a release
- a backlog item that cites #296 landed.
"""


def run(cwd: Path, *args: str, day: str | None = None) -> str:
    env = dict(os.environ, **IDENTITY)
    if day:
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"{day}T00:30:00"
    out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, check=False, env=env)
    if out.returncode:
        raise AssertionError(f"git {args}: {out.stderr.decode()}")
    return out.stdout.decode().strip()


def commit(cwd: Path, files: dict, message: str, day: str) -> str:
    for name, text in files.items():
        path = cwd / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
    run(cwd, "add", "-A")
    run(cwd, "commit", "-q", "-m", message, day=day)
    return run(cwd, "rev-parse", "HEAD")


def rows(answer: dict) -> dict:
    return {r.text: r for r in answer["rows"]}


TEMPLATE = {}


def _build_history(folder: Path) -> str:
    work = folder / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    commit(work, {"base.txt": "base\n"}, "chore: base", "2026-10-01")
    commit(work, {"ancient.h": "ancient_helper\n"}, "feat: ancient (#5)", "2026-10-20")
    commit(work, {"old.h": "int old_helper;\n"}, "feat: old (#10)", "2026-12-01")
    commit(work, {"j.cpp": "j\n"}, "feat: precondition (#265)", "2026-12-10")
    commit(work, {"cap.h": "cap\n"}, "fix(core): cap the chain (#296)", "2026-12-13")
    commit(work, {"flake.cpp": "flake\n"}, "test: the flake (#301)", "2026-12-13")
    commit(work, {"win_utf8.h": "void copy_text();\n"}, "refactor: one helper (#300)", "2026-12-13")
    commit(work, {"util.h": "util 1\n"}, "chore: touch util", "2026-12-13")
    commit(work, {"other.cpp": "lonely_symbol();\n"}, "chore: name one symbol", "2026-12-13")
    for i in range(3):
        commit(work, {f"busy{i}.cpp": "busy_symbol();\n"}, f"chore: busy {i}", "2026-12-13")
    commit(work, {"CHANGELOG.md": "entry\n"}, "docs: changelog", "2026-12-13")
    return run(work, "rev-parse", "HEAD")


class FollowupsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.work = self.root / "work"
        folder, self.tip = git_template.build_once(TEMPLATE, "history", _build_history)
        git_template.copy_into(folder, self.root)
        patcher = mock.patch.dict(os.environ, IDENTITY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, text: str, fetch: bool = False, repo: Path | None = None) -> dict:
        return followups.build(str(repo or self.work), text, CONFIG, TODAY, fetch=fetch)

    def verdicts(self, lines: list) -> list:
        answer = self.build("## Follow-ups\n" + "\n".join(lines) + "\n")
        return [(r.verdict, r.evidence) for r in answer["rows"]]

    def test_each_verdict_and_what_it_rests_on(self):
        table = [
            ("the line's own landing claim is no evidence: the open work is F110, not #296",
             "- Car 12-13 (78-chain cap landed in #296): F110 on 77D goes on the list.", followups.OPEN, None),
            ("a claim in one clause, a file and a symbol in another",
             "- Sweep 12-13: tidy win_utf8.h and copy_text; D done (#296).", followups.LANDED,
             "touches win_utf8.h and names copy_text"),
            ("a file and a symbol inside the claim's own sentence",
             "- Dedupe 12-13: win_utf8.h and copy_text done (#296).", followups.OPEN, None),
            ("a pull request merely cited, merged since",
             "- Flake 12-13 (#301 verify): rerun it.", followups.MAYBE, "which the line cites"),
            ("a pull request the line waits on is not a landing",
             "- Port 12-09 after #265: do the items.", followups.OPEN, None),
            ("a commit that touches the file and names the symbol",
             "- Dedupe 12-13: one helper in win_utf8.h, plugin's copy_text.", followups.LANDED,
             "touches win_utf8.h and names copy_text"),
            ("a commit that only touches the file",
             "- Tidy 12-13: trim util.h.", followups.MAYBE, "touches util.h"),
            ("a commit that only names the symbol",
             "- Rename lonely_symbol 12-13.", followups.MAYBE, "names lonely_symbol"),
            ("the file and the symbol in two commits",
             "- Trim util.h and rename lonely_symbol 12-13.", followups.MAYBE, "touches util.h"),
            ("a symbol more commits name than the common limit",
             "- Rework busy_symbol 12-13.", followups.OPEN, None),
            ("a file the config ignores",
             "- Add to CHANGELOG.md 12-13.", followups.OPEN, None),
            ("no date reads the last 30 days",
             "- Tidy old.h and old_helper.", followups.LANDED, "touches old.h and names old_helper"),
            ("no date does not reach 30 days back",
             "- Tidy ancient.h and ancient_helper.", followups.OPEN, None),
            ("a line nothing names", "- Think about the plan 12-13.", followups.OPEN, None),
        ]
        found = self.verdicts([line for _, line, _, _ in table])
        for (name, _, verdict, why), (got, evidence) in zip(table, found):
            with self.subTest(name):
                self.assertEqual(got, verdict)
                if why:
                    self.assertIn(why, " | ".join(e.why for e in evidence))
                else:
                    self.assertEqual(evidence, [])

    def test_a_cache_file_spares_git_the_commits_it_holds(self):
        cache, since = self.root / "records" / "h.history.z", date(2026, 12, 1)
        first = followups.history(str(self.work), self.tip, since, cache)
        new = commit(self.work, {"n.h": "new_symbol_name();\n"}, "feat: new (#400)", "2026-12-14")
        with mock.patch.object(followups, "_fetch", wraps=followups._fetch) as fetch:
            second = followups.history(str(self.work), new, since, cache)
            self.assertEqual([c.pr for c in followups.history(str(self.work), new, since, cache)][:1], [400])
        self.assertEqual([call.args[1] for call in fetch.call_args_list], [[new], []])
        self.assertEqual(second[1:], first)
        self.assertEqual(second, followups.history(str(self.work), new, since))
        mtime = cache.stat().st_mtime_ns
        followups.history(str(self.work), new, since, cache)
        self.assertEqual(cache.stat().st_mtime_ns, mtime)
        cache.write_bytes(b"not a cache")
        self.assertEqual(followups.history(str(self.work), new, since, cache), second)

    def test_a_commit_day_is_the_local_day_not_the_day_of_the_zone_the_commit_was_written_in(self):
        (self.work / "late.h").write_text("late\n", encoding="utf-8")
        run(self.work, "add", "-A")
        env = dict(os.environ, GIT_COMMITTER_DATE="2026-12-27T02:00:00+0000", GIT_AUTHOR_DATE="2026-12-27T02:00:00+0000")
        subprocess.run(["git", "-C", str(self.work), "commit", "-q", "-m", "feat: late (#402)"], check=True, env=env)
        sha = run(self.work, "rev-parse", "HEAD")
        for zone, day in (("UTC0", date(2026, 12, 27)), ("EST5", date(2026, 12, 26))):
            with self.subTest(zone), mock.patch.dict(os.environ, {"TZ": zone}):
                self.assertEqual(followups.history(str(self.work), sha, date(2026, 12, 26))[0].day, day)

    def test_a_changed_line_that_holds_the_record_separator_stays_in_its_commit(self):
        sha = commit(self.work, {"sep.cpp": "rest.find('\x1e');\nsplit_marker();\n", "tail.h": "tail\n"},
                     "fix: split on the separator (#401)", "2026-12-14")
        got = followups.history(str(self.work), sha, date(2026, 12, 14))
        self.assertEqual([(c.pr, c.files) for c in got], [(401, ["sep.cpp", "tail.h"])])
        self.assertIn("split_marker", got[0].changed)

    def test_a_pull_request_after_which_the_work_waits_is_named_not_counted(self):
        answer = self.build("## Follow-ups\n- J2534 on Linux 12-09 after #265 and #296: the items.\n")
        row = answer["rows"][0]
        self.assertEqual(row.verdict, followups.OPEN)
        self.assertEqual(row.cites.refs, [265, 296])
        self.assertIn("waits on #265, #296", "\n".join(followups.describe(answer)))

    def test_the_section_holds_its_items_and_their_wrapped_lines_only(self):
        found = followups.items(SECTION, CONFIG)
        self.assertEqual(len(found), 5)
        self.assertEqual(found[3], "- Sweep 12-13, one topic each: A open; D done (#296).")
        self.assertNotIn("old paragraph", " ".join(found))
        answer = self.build(SECTION)
        self.assertEqual([r.verdict for r in answer["rows"]],
                         [followups.OPEN, followups.MAYBE, followups.LANDED, followups.OPEN, followups.OPEN])
        self.assertEqual(answer["rows"][0].cites.claimed, [296])
        self.assertIn("the line says #296 landed", "\n".join(followups.describe(answer)))

    def test_a_missing_section_names_the_regex(self):
        with self.assertRaisesRegex(followups.FollowupsError, "no section matching"):
            followups.items("## Other\n- x\n", CONFIG)

    def test_a_cited_branch_commit_the_trunk_squashed_is_found_by_its_subject(self):
        run(self.work, "checkout", "-q", "-b", "lane")
        lane = commit(self.work, {"lane.txt": "lane\n"}, "feat: lane work", "2026-12-13")
        run(self.work, "checkout", "-q", "main")
        commit(self.work, {"lane.txt": "lane\n"}, "feat: lane work (#311)", "2026-12-13")
        [(verdict, evidence)] = self.verdicts([f"- Lane 12-13 on {lane}: finish it."])
        self.assertEqual(verdict, followups.MAYBE)
        self.assertIn("feat: lane work (#311)", evidence[0].subject)
        [(verdict, _)] = self.verdicts([f"- Lane 12-13 on {self.tip}: finish it."])
        self.assertEqual(verdict, followups.OPEN)

    def test_the_trunk_is_fetched_without_writing_a_ref(self):
        remote = self.root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
        run(self.work, "remote", "add", "origin", str(remote))
        run(self.work, "push", "-q", "origin", "main")
        clone = self.root / "clone"
        subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
        commit(self.work, {"late.h": "void late_helper();\n"}, "fix: late (#320)", "2026-12-14")
        run(self.work, "push", "-q", "origin", "main")
        before = run(clone, "rev-parse", "refs/remotes/origin/main")
        line = "## Follow-ups\n- Late 12-13: tidy late.h and late_helper.\n"
        self.assertEqual(self.build(line, fetch=False, repo=clone)["rows"][0].verdict, followups.OPEN)
        answer = self.build(line, fetch=True, repo=clone)
        self.assertEqual(answer["rows"][0].verdict, followups.LANDED)
        self.assertEqual(answer["how"], "fetched")
        self.assertEqual(run(clone, "rev-parse", "refs/remotes/origin/main"), before)
        self.assertFalse((clone / ".git" / "FETCH_HEAD").exists())

    def test_a_remote_that_cannot_be_asked_falls_back_to_the_local_trunk_and_says_why(self):
        run(self.work, "remote", "add", "origin", str(self.root / "nowhere.git"))
        answer = self.build("## Follow-ups\n- Tidy 12-13: win_utf8.h and copy_text.\n", fetch=True)
        self.assertEqual(answer["rows"][0].verdict, followups.LANDED)
        self.assertIn("fetch failed", answer["how"])

    def test_a_clone_without_the_trunk_is_refused(self):
        with self.assertRaisesRegex(followups.FollowupsError, "no develop branch"):
            followups.build(str(self.work), SECTION, dict(CONFIG, trunk="develop"), TODAY, fetch=False)


class ExtractTest(unittest.TestCase):
    def test_what_a_line_names(self):
        text = ("- Dedupe 12-13 (chore/dedupe-20261213 @763f94b9, run 49093453848): win_utf8.h, "
                "request_operation.h:297, QmlTest.TheSeed, test_aWalk, ecuio_sf::copy_text, "
                "operation_hold, a_b, 78-chain, #296 and #230.")
        got = followups.extract(text, TODAY)
        self.assertEqual(got.files, ["win_utf8.h", "request_operation.h"])
        self.assertEqual(got.symbols, ["QmlTest.TheSeed", "test_aWalk", "ecuio_sf::copy_text", "operation_hold"])
        self.assertEqual(got.shas, ["763f94b9"])
        self.assertEqual(sorted(got.cited), [230, 296])
        self.assertEqual(got.day, date(2026, 12, 13))

    def test_dates(self):
        table = [
            ("a month and day", "x 12-14 y", date(2026, 12, 14)),
            ("an ISO date", "since 2026-12-04.", date(2026, 12, 4)),
            ("the latest of several", "12-06 then 12-10; 2026-12-02", date(2026, 12, 10)),
            ("a day still ahead is last year's", "12-31 (old)", date(2025, 12, 31)),
            ("a number with a suffix is no date", "the 78-chain cap and J2534-3 and ADR-0057", None),
            ("one digit is no date", "pass 3-4 of KI-51", None),
            ("an impossible day", "13-45", None),
            ("none", "no date here", None),
        ]
        for name, text, want in table:
            with self.subTest(name):
                self.assertEqual(followups.line_day(text, TODAY), want)

    def test_a_pull_request_is_claimed_cited_or_waited_on(self):
        table = [
            ("landed in #296", ["landed", [296], [], []]),
            ("done (#264, #265): the gate", ["done", [264, 265], [], []]),
            ("#296 merged; #301 verify", ["both", [296], [301], []]),
            ("#296 landed, see #301 verify", ["one sentence", [296], [], []]),
            ("J2534 on Linux after #265: items", ["after", [], [], [265]]),
            ("after #265 and #270", ["after", [], [], [265, 270]]),
            ("Left: none. Skipped for open lanes: x.h vs y.h (#267)", ["skipped", [], [], [267]]),
            ("(#254 in review) Sessions poll", ["review", [], [254], []]),
        ]
        for text, (name, claimed, cited, refs) in table:
            with self.subTest(name):
                got = followups.extract(text, TODAY)
                self.assertEqual((got.claimed, got.cited, got.refs), (claimed, cited, refs))


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        work = self.root / "work"
        subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
        commit(work, {"cap.h": "void cap_helper();\n"}, "fix(core): cap the chain (#296)", date.today().isoformat())
        self.roadmap = self.root / "roadmap.md"
        self.roadmap.write_text(f"## Follow-ups\n- Cap {date.today():%m-%d}: tidy cap.h and cap_helper. "
                                "The chain cap landed in #296.\n- Open one.\n", encoding="utf-8")
        self.config = self.root / "followups.json"
        self.config.write_text(json.dumps(CONFIG | {"roadmap": str(self.roadmap)}), encoding="utf-8")
        patcher = mock.patch.object(cli.review, "project",
                                    return_value=SimpleNamespace(name="havne", root=work))
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, *extra: str) -> tuple:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.dict(os.environ, {"AGENT_TOOLS_NO_LOG": "1",
                                             "LLMORCH_RECORDS_DIR": str(self.root / "records")}):
            code = cli.dispatch(cli.parse(["followups", "--config", str(self.config), "--no-fetch", *extra]))
        return code, out.getvalue(), err.getvalue()

    def test_the_digest_and_the_json_agree(self):
        code, text, _ = self.call()
        self.assertEqual(code, 0)
        self.assertIn("2 lines, 1 likely-landed, 0 maybe, 1 open", text)
        code, raw, _ = self.call("--json")
        data = json.loads(raw)
        self.assertEqual((code, data["counts"]), (0, {"likely-landed": 1, "maybe": 0, "open": 1}))
        self.assertEqual(data["rows"][0]["evidence"][0]["pr"], 296)

    def test_a_roadmap_or_config_that_cannot_be_read_exits_2_with_the_fix(self):
        self.roadmap.unlink()
        code, _, err = self.call()
        self.assertEqual(code, 2)
        self.assertIn("cannot read the roadmap", err)
        for broken, words in [({"common": 0}, "common is a whole number"), ({"section": "("}, "not a regex"),
                              ({"ignore_files": "x"}, "ignore_files is a list")]:
            self.config.write_text(json.dumps(CONFIG | {"roadmap": str(self.roadmap)} | broken), encoding="utf-8")
            code, _, err = self.call()
            self.assertEqual(code, 2)
            self.assertIn(words, err)
        self.config.write_text(json.dumps({"trunk": "main"}), encoding="utf-8")
        self.assertIn("lacks roadmap", self.call()[2])

    def test_the_havne_profile_config_loads(self):
        cfg = followups.load_config("havne")
        self.assertEqual(cfg["section"], "^## Follow-ups")


class LineDayTest(unittest.TestCase):
    def test_a_utc_line_one_day_ahead_is_this_year(self):
        today = date(2026, 12, 23)
        self.assertEqual(followups.line_day("(run on 12-24 02:50Z)", today), date(2026, 12, 24))
        self.assertEqual(followups.line_day("(run on 12-25)", today), date(2025, 12, 25))
        self.assertEqual(followups.line_day("(run on 12-23)", today), date(2026, 12, 23))


if __name__ == "__main__":
    unittest.main()
