"""The agent tools' adr-next and precheck's docs-cap warning on gh answers recorded from Havne (docs/fixtures/agent_claims)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import ci, open_claims, precheck  # noqa: E402

FIXTURES = REPO_ROOT / "docs" / "fixtures" / "agent_claims"
MAIN = "a6a55bef246917875eaf7ce68228398d15572964"
HEAD = "e" * 40


def fixture(name: str):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return json.loads(text) if name.endswith(".json") else text


OPEN_281 = fixture("pulls_open_281.json")
OPEN_265_278 = fixture("pulls_open_265_278.json")


def listed(number: int, branch: str) -> dict:
    return {"number": number, "title": f"pull {number}", "head": {"ref": branch, "sha": str(number) * 10}}


class FakeGh:
    """gh api GET answers from the recorded files; any other path fails as gh does."""

    def __init__(self, pulls, files, fail=None):
        self.pulls, self.files, self.fail, self.paths, self.read_bytes = pulls, files, fail, [], 0

    def json(self, path: str):
        self.paths.append(path)
        if self.fail:
            raise ci.CiError(self.fail)
        if path == "git/ref/heads/main":
            return fixture("ref_main.json")
        if path.startswith("pulls?state=open"):
            return self.pulls
        number, page = path.split("/")[1], path.rsplit("page=", 1)[1]
        return self.files[int(number)] if page == "1" else []


def git_runner(headings: str, has_main: bool = True, branch: str = ""):
    def run(argv, cwd, env):
        if argv[3] == "cat-file":
            return (0, "") if has_main else (128, "fatal: Not a valid object name")
        if argv[3] == "grep":
            return (0, headings) if headings else (1, "")
        if argv[3] == "symbolic-ref":
            return (0, branch + "\n") if branch else (1, "")
        raise AssertionError(argv)
    return run


class AdrNextTest(unittest.TestCase):
    def answer(self, pulls, files, headings=None, has_main=True):
        gh = FakeGh(pulls, files)
        run = git_runner(fixture("main_adr_headings.txt") if headings is None else headings, has_main)
        return open_claims.adr_next(gh, "havne", run=run)

    def test_the_next_number_counts_main_and_each_open_pull_requests_new_headings(self):
        f = {n: fixture(f"pull_{n}_files.json") for n in (252, 265, 277, 281)}
        cases = [
            ("#281 claims 0072 on main at 0071", OPEN_281, {281: f[281], 277: f[277]}, 73,
             ["  ADR-0072: #281 feat/protected-region (docs/adr/flash.md)"], 0),
            ("#265 adds 0070, which main holds", OPEN_265_278[:1], {265: f[265]}, 72,
             ["  collision: ADR-0070 is on main and #265 feat/j2534-linux adds it: renumber it to ADR-0072"], 1),
            ("#252 moves 0068 between files: no claim", [listed(252, "docs/split-write-adr")], {252: f[252]}, 72,
             [], 0),
            ("two pull requests add 0072", [listed(280, "feat/other")] + OPEN_281[:1], {280: f[281], 281: f[281]},
             73, ["  ADR-0072: #280 feat/other (docs/adr/flash.md), #281 feat/protected-region (docs/adr/flash.md)",
                  "  collision: ADR-0072 is claimed by #280 feat/other and #281 feat/protected-region: all but one "
                  "renumber, from ADR-0073"], 1),
            ("no pull request touches docs/adr", OPEN_281[1:], {277: f[277]}, 72, [], 0),
        ]
        for name, pulls, files, nxt, lines, status in cases:
            with self.subTest(name):
                answer = self.answer(pulls, files)
                out = open_claims.describe_adr(answer)
                self.assertEqual(answer.next, nxt)
                self.assertEqual(out[0][:30], f"adr-next: ADR-{nxt:04d} (trunk main")
                self.assertEqual(out[1:], lines)
                self.assertEqual(open_claims.adr_status(answer), status)

    def test_the_area_files_under_docs_decisions_set_the_number_and_a_number_on_an_open_branch_is_skipped(self):
        patch = "@@ -1,0 +1,2 @@\n+## ADR-0073: Taken on a branch\n+text"
        files = {261: [{"filename": "docs/decisions/dispatch.md", "additions": 2, "deletions": 0, "patch": patch}]}
        calls = []

        def run(argv, cwd, env):
            calls.append(argv)
            if argv[3] == "cat-file":
                return 0, ""
            tree = "## ADR-0071: On main\n" + ("## ADR-0072: Only on this branch\n" if argv[7] == "HEAD" else "")
            return 0, tree

        gh = FakeGh([listed(261, "feat/taken")], files)
        answer = open_claims.adr_next(gh, "repo", run=run)
        greps = [c for c in calls if c[3] == "grep"]
        self.assertTrue(all(c[-2:] == ["docs/decisions/", "docs/adr/"] for c in greps))
        self.assertEqual((answer.on_main, answer.local, set(answer.claims), answer.next), ({71}, {72}, {73}, 74))
        line = open_claims.describe_adr(answer)[0]
        self.assertIn("trunk main ", line)
        self.assertIn("ends at ADR-0071; this branch holds ADR-0072; 1 more claimed", line)

    def test_an_adr_file_github_sent_without_its_patch_is_named_and_fails(self):
        files = [dict(f) for f in fixture("pull_281_files.json")]
        for f in files:
            f.pop("patch", None)
        answer = self.answer(OPEN_281[:1], {281: files})
        self.assertEqual(answer.next, 72)
        self.assertIn("not read: #281 docs/adr/flash.md: GitHub sent no patch", open_claims.describe_adr(answer)[-1])
        self.assertEqual(open_claims.adr_status(answer), 1)

    def test_what_cannot_be_counted_is_refused_with_its_fix(self):
        for name, headings, has_main, needle in (
                ("the clone lacks GitHub's main", None, False, "fetch origin"),
                ("no ADR heading at main", "", True, "--repo")):
            with self.subTest(name), self.assertRaises(open_claims.ClaimsError) as caught:
                self.answer(OPEN_281, {}, headings, has_main)
            self.assertIn(needle, str(caught.exception))

    def test_json_lists_each_claim(self):
        answer = self.answer(OPEN_281[:1], {281: fixture("pull_281_files.json")})
        self.assertEqual(open_claims.adr_json(answer)["claims"],
                         [{"adr": 72, "pull": 281, "branch": "feat/protected-region", "file": "docs/adr/flash.md"}])


class DocsCapTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts" / "docs_size.py").write_text(fixture("docs_size_head.txt"), encoding="utf-8")
        self.pulls = [open_claims.Pull(p["number"], p["title"], p["head"]["ref"], p["head"]["sha"],
                                       fixture(f"pull_{p['number']}_files.json")) for p in OPEN_265_278]

    def doc(self, path: str, lines: int) -> str:
        (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / path).write_bytes(b"line\n" * lines)
        return path

    def test_cap_rule_is_read_from_the_projects_script(self):
        rule = open_claims.cap_rule(str(self.repo))
        self.assertEqual((rule.lines, rule.exempt), (300, ("third_party/",)))
        self.assertEqual(open_claims.cap_rule(str(REPO_ROOT)).lines, 300)
        (self.repo / "scripts" / "docs_size.py").write_text(
            'LINES = 250\nEXEMPT = ("third_party/", "vendor/")\nRATCHET = {"docs/big.md": 400}\n', encoding="utf-8")
        rule = open_claims.cap_rule(str(self.repo))
        self.assertEqual((rule.lines, rule.exempt, rule.ratchet),
                         (250, ("third_party/", "vendor/"), {"docs/big.md": 400}))
        (self.repo / "scripts" / "docs_size.py").write_text("FILES = 42\n", encoding="utf-8")
        with self.assertRaises(open_claims.ClaimsError):
            open_claims.cap_rule(str(self.repo))

    def test_cap_function_gives_a_guide_its_own_cap(self):
        (self.repo / "scripts" / "docs_size.py").write_text(
            'LINES = 300\nGUIDE_LINES = 500\nEXEMPT = ()\nRATCHET = {}\n\n\n'
            'def cap(path):\n    return GUIDE_LINES if path.startswith("docs/guides/") else LINES\n', encoding="utf-8")
        guide, plain = "docs/guides/setup.md", "docs/plain.md"
        rule = open_claims.cap_rule(str(self.repo), (guide, plain))
        self.assertEqual((rule.limit(guide), rule.limit(plain), rule.limit("docs/other.md")), (500, 300, 300))
        edits = [{"filename": p, "additions": 1, "deletions": 0} for p in (guide, plain)]
        other = open_claims.Pull(9, "t", "other", "9" * 40, edits)
        for path in (guide, plain):
            self.doc(path, 400)
        found = open_claims.cap_collisions(str(self.repo), [guide, plain], [other], rule, (HEAD, "mine"))
        self.assertEqual([line.split(":")[0] for line in found], [plain])
        self.assertIn("the cap is 300", found[0])
        (self.repo / "scripts" / "docs_size.py").write_text("LINES = 300\ndef cap(path):\n    raise OSError('x')\n",
                                                            encoding="utf-8")
        with self.assertRaises(open_claims.ClaimsError):
            open_claims.cap_rule(str(self.repo), (guide,))

    def test_a_doc_near_its_cap_that_another_open_pull_request_edits_warns(self):
        rule = open_claims.cap_rule(str(self.repo))
        p265, p278 = self.pulls
        flash = [open_claims.Pull(252, "docs(adr): split", "docs/split", "2" * 40, fixture("pull_252_files.json"))]
        cases = [
            ("#278 at the cap, #265 edits it", "docs/surrogate.md", 300, (p278.head, ""), self.pulls,
             ["#265 feat/j2534-linux also edits it (+5 -5, about 300 with both)"]),
            ("#265 at the cap, #278 edits it", "docs/surrogate.md", 300, ("", p265.branch), self.pulls,
             ["#278 feat/ignition-off-bench also edits it (+70 -70, about 300 with both)"]),
            ("within ten lines of the cap", "docs/surrogate.md", 290, (p278.head, ""), self.pulls,
             ["#265 feat/j2534-linux also edits it (+5 -5, about 290 with both)"]),
            ("far from the cap, the other's net zero", "docs/surrogate.md", 289, (p278.head, ""), self.pulls, []),
            ("far from the cap, the other adds 125", "docs/adr/flash.md", 200, (HEAD, "mine"), flash,
             ["#252 docs/split also edits it (+125 -0, about 325 with both)"]),
            ("no other pull request edits it", "docs/testing.md", 300, (p278.head, ""), self.pulls[:1], []),
            ("exempt from the cap", "third_party/wamr/README.md", 300, (HEAD, ""),
             [p265._replace(files=[{"filename": "third_party/wamr/README.md", "additions": 1, "deletions": 0}])], []),
        ]
        for name, path, lines, own, pulls, tails in cases:
            with self.subTest(name):
                found = open_claims.cap_collisions(str(self.repo), [self.doc(path, lines)], pulls, rule, own)
                self.assertEqual([line.split("; ", 1)[1].split(": the second")[0] for line in found], tails)
                for line in found:
                    self.assertTrue(line.startswith(f"{path}: {lines} lines here, the cap is 300 (scripts/docs_size.py)"))

    def precheck(self, changed, gh, branch=""):
        def run(argv, cwd, env):
            args = argv[4:] if argv[1] == "--no-optional-locks" else argv[3:]
            if args[0] == "rev-parse" and "--quiet" in args:
                return 1, ""
            if args[0] == "rev-parse":
                return 0, ("b" * 40 if args[2].startswith("base") else HEAD) + "\n"
            if args[0] == "merge-base":
                return 0, "b" * 40 + "\n"
            if args[0] == "diff":
                return 0, "".join(f"{p}\0" for p in changed)
            return git_runner("", branch=branch)(argv, cwd, env)
        return open_claims.precheck_results(str(self.repo), "base..head", "erickramer42/havne", run, gh)

    def test_precheck_warns_notes_an_unread_gh_and_skips_gh_with_no_doc_changed(self):
        self.doc("docs/surrogate.md", 300)
        files = {p.number: p.files for p in self.pulls}
        gh = FakeGh(OPEN_265_278, files)
        warned = self.precheck(["docs/surrogate.md", "scripts/closing_capture.py"], gh, "feat/ignition-off-bench")
        self.assertEqual([(r.name, r.status, len(r.detail)) for r in warned], [("docs-cap", "warn", 1)])
        self.assertEqual(precheck.describe(warned)[0], "docs-cap: warn")
        self.assertIn("#265 feat/j2534-linux", warned[0].detail[0])
        unread = self.precheck(["docs/surrogate.md"], FakeGh([], {}, fail="gh api GET pulls failed: HTTP 401"))
        self.assertEqual(precheck.describe(unread),
                         ["docs-cap: other open pull requests not read: gh api GET pulls failed: HTTP 401"])
        self.assertFalse(precheck.failed(warned + unread))
        quiet = FakeGh([], {}, fail="must not be called")
        self.assertEqual(self.precheck(["core/src/a.cpp", "third_party/x/README.md"], quiet), [])
        self.assertEqual(quiet.paths, [])


class CliTest(unittest.TestCase):
    def test_adr_next_prints_the_answer_and_exits_by_its_status(self):
        from unittest import mock

        from agent_tools import __main__ as cli
        answer = open_claims.AdrAnswer("main", MAIN, {71}, {}, [])
        with mock.patch.object(cli.review, "project", return_value=mock.Mock(github="o/n", root="r")), \
                mock.patch.object(cli.open_claims, "adr_next", return_value=answer) as called, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            status = cli.main(["adr-next", "--project", "havne", "--dir", "docs/adr"])
        self.assertEqual((status, out.getvalue()), (0, f"adr-next: ADR-0072 (trunk main {MAIN[:12]} ends at ADR-0071; "
                                                       "0 more claimed by open pull requests)\n"))
        self.assertEqual(called.call_args.args[1:], ("r", "main", ("docs/adr/",)))

    def test_adr_next_reads_the_projects_dispatch_trunk_unless_told_a_branch(self):
        from unittest import mock

        from agent_tools import __main__ as cli
        answer = open_claims.AdrAnswer("dev", MAIN, {71}, {}, [])
        for argv, trunk in ((["adr-next"], "dev"), (["adr-next", "--branch", "release"], "release")):
            with mock.patch.object(cli.review, "project", return_value=mock.Mock(github="o/n", root="r")), \
                    mock.patch.object(cli.dispatch_config, "load", return_value=mock.Mock(trunk="dev")), \
                    mock.patch.object(cli.open_claims, "adr_next", return_value=answer) as called, \
                    contextlib.redirect_stdout(io.StringIO()):
                cli.main(argv)
            self.assertEqual(called.call_args.args[2], trunk)
        with mock.patch.object(cli.review, "project", return_value=mock.Mock(github="o/n", root="r")), \
                mock.patch.object(cli.dispatch_config, "load", side_effect=cli.dispatch_config.DispatchError("none")), \
                mock.patch.object(cli.open_claims, "adr_next", return_value=answer) as called, \
                contextlib.redirect_stdout(io.StringIO()):
            cli.main(["adr-next"])
        self.assertEqual(called.call_args.args[2], "main")

    def test_precheck_prints_the_warning_after_the_checks_and_keeps_its_status(self):
        from unittest import mock

        from agent_tools import __main__ as cli
        from agent_tools import cli_precheck
        warn = precheck.Result("docs-cap", "warn", ["docs/surrogate.md: 300 lines here"])
        with mock.patch.object(cli_precheck.precheck, "check", return_value=[precheck.Result("docs_size", "pass", [])]), \
                mock.patch.object(cli.open_claims, "precheck_results", return_value=[warn]) as called, \
                mock.patch.object(cli_precheck.precheck_adr, "results", return_value=[]), \
                mock.patch.object(cli_precheck, "_precheck_project", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            status = cli.main(["precheck", "a..b", "--repo", "checkout"])
        self.assertEqual((status, out.getvalue()),
                         (0, f"repo: {Path('checkout').resolve().as_posix()}\n"
                             "docs_size: pass\ndocs-cap: warn\n  docs/surrogate.md: 300 lines here\n"))
        self.assertEqual(called.call_args.args, ("checkout", "a..b", "checkout"))


if __name__ == "__main__":
    unittest.main()
