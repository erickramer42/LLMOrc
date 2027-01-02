"""agent_tools start on temp git repositories: the checkout's place, each kind of stale claim, the smoke run, the health verdict and the exit codes (ADR-0122)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import cli_lanes, coord, coord_checks, coord_save, owner, start, start_notes  # noqa: E402
from tasks import dispatch_state, profile_pin  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from tests.test_coord_save import saved_rows  # noqa: E402


def git(cwd, *args) -> str:
    done = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True)
    return done.stdout.strip()


def commit(cwd, name: str) -> str:
    Path(cwd, name).write_text(name, encoding="utf-8")
    git(cwd, "add", name)
    git(cwd, "commit", "-qm", name)
    sha = git(cwd, "rev-parse", "--short=8", "HEAD")
    while not start_notes.SHA.fullmatch(sha):
        git(cwd, "commit", "-q", "--amend", "-m", f"{name} {sha}")
        sha = git(cwd, "rev-parse", "--short=8", "HEAD")
    return sha


def gh_says(states: dict, code: int = 0):
    def run(argv, **_):
        body = json.dumps([{"number": n, "state": s} for n, s in states.items()]).encode()
        return SimpleNamespace(returncode=code, stdout=body if not code else b"", stderr=b"not logged in" if code else b"")
    return run


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "repo"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        self.landed = commit(self.root, "a.txt")
        env = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.root.parent / "none.json")})
        env.start()
        self.addCleanup(env.stop)

    def config(self, **block):
        folder = self.root / ".agent_tools"
        folder.mkdir(exist_ok=True)
        (folder / "start.json").write_text(json.dumps({"trunk": "main", **block}), encoding="utf-8")

    def notes(self, text: str, heading: str = "## Current state"):
        (self.root / "notes.md").write_text(f"intro\n\n{heading}\n{text}\n\n## Older\nold\n", encoding="utf-8")
        self.config(notes="notes.md", section="Current state")

    def build(self, states=None, **kw):
        return start.build(self.root, fetch=False, gh=gh_says({} if states is None else states), **kw)


class WhereTest(Repo):
    def test_the_branch_trunk_counts_and_a_linked_worktree_are_read_from_git(self):
        git(self.root, "checkout", "-qb", "feat/x")
        commit(self.root, "b.txt")
        commit(self.root, "c.txt")
        (self.root / "a.txt").write_text("edited", encoding="utf-8")
        (self.root / "loose.txt").write_text("x", encoding="utf-8")
        self.config()
        place = self.build().where
        self.assertEqual((place.branch, place.ahead, place.behind, place.linked), ("feat/x", 2, 0, False))
        self.assertEqual((place.changed, place.untracked), (1, 2))
        self.assertTrue(place.trunk_sha.startswith(self.landed))
        linked = self.root.parent / "linked"
        git(self.root, "worktree", "add", "-q", "--detach", str(linked), "main")
        moved = start.where(linked, {"trunk": "main"})
        self.assertEqual((moved.linked, moved.branch, Path(moved.main_checkout).resolve()), (True, "(detached)", self.root))

    def test_a_directory_outside_a_repository_is_refused_and_the_cli_exits_two(self):
        outside = Path(self.tmp.name) / "plain"
        outside.mkdir()
        with self.assertRaisesRegex(start.StartError, "not in a git repository"):
            start.build(outside, fetch=False)
        old, err = os.getcwd(), io.StringIO()
        os.chdir(outside)
        self.addCleanup(os.chdir, old)
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["start", "--no-fetch"]), 2)
        self.assertIn("cannot start", err.getvalue())

    def test_a_missing_trunk_and_a_failed_fetch_each_warn(self):
        self.config(trunk="origin/none")
        report = start.build(self.root, fetch=True)
        self.assertEqual({p.where for p in report.problems}, {"fetch", "trunk"})
        self.assertEqual((report.verdict, report.code), ("WARN", 1))


class ConfigFileTest(Repo):
    def test_no_config_warns_naming_the_example_and_a_worktree_reads_the_main_checkouts(self):
        report = self.build()
        found = {p.where: p for p in report.problems}
        self.assertEqual(found["config"].level, "WARN")
        self.assertIn("start.example.json", found["config"].fix)
        self.config(smoke=["python", "-c", "pass"])
        linked = self.root.parent / "linked"
        git(self.root, "worktree", "add", "-q", "--detach", str(linked), "main")
        self.assertFalse((linked / ".agent_tools").exists())
        again = start.build(linked, fetch=False, gh=gh_says({}))
        self.assertEqual((again.smoke.code, again.problems), (0, []))


class SectionTest(unittest.TestCase):
    def test_a_section_runs_from_its_heading_to_the_next_one_of_the_same_level_or_higher(self):
        text = "# Top\nx\n## Current state (12-16)\nkeep\n### Sub\nalso\n## Next\ngone\n"
        cases = [("Current state", "keep\n### Sub\nalso"), ("current", "keep\n### Sub\nalso"), ("Sub", "also\n"[:-1]),
                 ("Missing", None)]
        for name, want in cases:
            with self.subTest(name):
                self.assertEqual(start_notes.section(text, name), want)


class ClaimTest(Repo):
    def test_each_kind_of_stale_claim_is_named_and_a_live_one_is_not(self):
        git(self.root, "checkout", "-qb", "feat/live")
        side = commit(self.root, "b.txt")
        git(self.root, "checkout", "-q", "main")
        (self.root / "docs" / "decisions").mkdir(parents=True)
        self.notes(
            f"Landed {self.landed}; {side} not landed; ffffff1 gone. Branch feat/live and feat/gone, "
            "docs/decisions and docs/decisions/x.md are no branches. Dirs ../nowhere and ../repo are checked. "
            "PR #5 open; #6 merged; #7 open; since #8 open work; #9 merged; #99 open; date 20261216.")
        report = self.build({5: "MERGED", 6: "OPEN", 7: "OPEN", 8: "MERGED", 9: "MERGED"})
        got = {(s.kind, s.claim) for s in report.stale}
        self.assertEqual(got, {("sha", side), ("sha", "ffffff1"), ("branch", "feat/gone"), ("path", "../nowhere"),
                               ("pr", "#5"), ("pr", "#6"), ("landed", self.landed)})
        self.assertEqual((report.checked.shas, report.checked.branches, report.checked.pulls, report.checked.unchecked),
                         (3, 2, 5, 1))
        self.assertTrue(all(p.fix and p.file == "notes.md" for p in report.problems))
        self.assertEqual(report.verdict, "WARN")

    def test_a_clean_section_is_ok_and_a_section_or_file_that_is_missing_warns(self):
        self.notes(f"Based on {self.landed}.\nPR #5 merged.")
        self.assertEqual(self.build({5: "MERGED"}).verdict, "OK")
        self.config(notes="notes.md", section="Absent")
        self.assertIn("no section", self.build().problems[0].text)
        self.config(notes="gone.md", section="x")
        self.assertIn("cannot be read", self.build().problems[0].text)

    def test_a_failed_gh_leaves_the_pull_requests_unchecked_and_warns_without_blocking_the_other_claims(self):
        self.notes(f"{self.landed} and ffffff1 and PR #5 open.")
        report = start.build(self.root, fetch=False, gh=gh_says({}, code=1))
        self.assertEqual({(p.where) for p in report.problems}, {"pulls", "notes sha"})

    def test_a_worktree_without_the_local_notes_file_reads_the_main_checkouts(self):
        self.notes(f"Based on {self.landed} and ffffff1.")
        git(self.root, "add", ".agent_tools")
        git(self.root, "commit", "-qm", "config")
        linked = self.root.parent / "linked"
        git(self.root, "worktree", "add", "-q", "--detach", str(linked), "main")
        self.assertFalse((linked / "notes.md").exists())
        report = start.build(linked, fetch=False, gh=gh_says({}))
        self.assertEqual([s.claim for s in report.stale], ["ffffff1"])


class TrimTest(Repo):
    def test_a_section_over_the_cap_and_a_landed_line_on_the_trunk_each_warn_with_their_fix(self):
        git(self.root, "checkout", "-qb", "feat/side")
        side = commit(self.root, "b.txt")
        git(self.root, "checkout", "-q", "main")
        table = [("Merged " + self.landed, None, {("landed", self.landed)}, "history is in git: drop the line"),
                 ("Based on " + self.landed + " and open work", None, set(), ""),
                 ("Merged " + side, None, {("sha", side)}, ""),
                 ("x" * 40, 30, {("size", "41 bytes")}, "move landed history to git, lane rows to the board, open work to the roadmap"),
                 ("x" * 40, 41, set(), ""), ("x" * 400, None, set(), "")]
        for text, cap, want, fix in table:
            with self.subTest(text=text[:20], cap=cap):
                self.notes(text)
                self.config(notes="notes.md", section="Current state", **({"max_bytes": cap} if cap else {}))
                report = self.build()
                self.assertEqual({(s.kind, s.claim) for s in report.stale}, want)
                self.assertTrue(all(s.fix == fix for s in report.stale if s.kind in ("landed", "size")))

    def test_a_bad_max_bytes_is_refused_naming_the_key(self):
        for value in (0, -1, 2.5, True, "9"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(start.StartError, "start.max_bytes is a whole number of bytes above 0"):
                    start.validate({"max_bytes": value}, "x.json")
        self.assertEqual(start.validate({"max_bytes": 2500}, "x"), {"max_bytes": 2500})


class PauseTest(Repo):
    def test_each_unnamed_worktree_and_unlanded_branch_prints_one_line_and_a_clean_notes_prints_none(self):
        git(self.root, "worktree", "add", "-q", "-b", "feat/open-one", str(self.root.parent / "wt-one"), "main")
        git(self.root, "branch", "fix/stray", "main")
        Path(self.root.parent, "wt-one", "b.txt").write_text("b", encoding="utf-8")
        git(self.root.parent / "wt-one", "add", "b.txt")
        git(self.root.parent / "wt-one", "commit", "-qm", "b")
        git(self.root, "branch", "fix/landed", "main")
        for name in ("dispatch/parked", "dispatch/parked-2", "feat/parked"):
            git(self.root, "branch", name, "feat/open-one")
        self.notes("nothing here")
        lines = start.pause(self.root, fetch=False)
        self.assertEqual(len(lines), 5)
        self.assertTrue(any(row.startswith("worktree ") and "wt-one" in row and "git worktree remove" in row for row in lines))
        self.assertTrue(any(row.startswith("branch feat/open-one") and "land/delete it" in row for row in lines))
        self.notes("worktree wt-one on feat/open-one; fix/stray is parked")
        self.assertEqual([row.split(":")[0] for row in start.pause(self.root, fetch=False)],
                         ["branch dispatch/parked-2", "branch feat/parked"])
        self.notes("worktree wt-one on feat/open-one; fix/stray is parked, parked-2 and feat/parked too")
        self.assertEqual(start.pause(self.root, fetch=False), [])

    def test_the_cli_exits_one_with_lines_and_zero_silent_and_a_missing_config_exits_two(self):
        git(self.root, "worktree", "add", "-q", "-b", "feat/x", str(self.root.parent / "wt-x"), "main")
        git(self.root.parent / "wt-x", "commit", "--allow-empty", "-qm", "e")
        args = SimpleNamespace(pause=True, health=False, project=None, no_fetch=True, json=False)
        for text, code in (("none", 1), ("wt-x feat/x", 0)):
            self.notes(text)
            out, cwd = io.StringIO(), os.getcwd()
            os.chdir(self.root)
            self.addCleanup(os.chdir, cwd)
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli_lanes.start_command(args), code)
            self.assertEqual(bool(out.getvalue()), bool(code))
        (self.root / ".agent_tools" / "start.json").unlink()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli_lanes.start_command(args), 2)


class DispatcherTreesTest(Repo):
    """The pause check leaves out a worktree the dispatcher or the run queue of any project has a record of; every other
    worktree and every unlanded branch stays named, and coord saved passes while a job runs."""

    def setUp(self):
        super().setUp()
        base = self.root.parent
        (base / "other").mkdir()
        self.demo_state, other_state, jobs = base / "state-demo", base / "state-other", base / "jobs"
        self.projects = base / "projects.json"
        self.coord = base / "coord"
        self.coord.mkdir()
        (self.coord / "coordination.md").write_text("| Lane | Status |\n", encoding="utf-8")
        coordination = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": str(self.coord), "restart": {}}
        client = {"client": "agent", "settings_flag": "--settings", "worktree_root": str(jobs)}
        self.projects.write_text(json.dumps({"projects": {
            "demo": {"root": str(self.root), "github": "o/demo", "coordination": coordination,
                     "dispatch": {**client, "state_dir": str(self.demo_state)}},
            "other": {"root": str(base / "other"), "github": "o/other", "dispatch": {**client, "state_dir": str(other_state)}}}}),
            encoding="utf-8")
        self.enterContext(mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.projects),
                                                       "LLMORCH_RECORDS_DIR": str(base / "records")}))

        def tree(path, *how):
            git(self.root, "worktree", "add", "-q", *how, str(path), "main")
            return path

        def job(state, item, worktree, **more):
            dispatch_state.write(state, {**dispatch_state.new_record(item, "code", item, "m", "low", False, None),
                                         "worktree": str(worktree), **more})

        job_a = tree(jobs / "job-a", "-b", "dispatch/a")
        commit(job_a, "work.txt")
        tree(jobs / ".scratch" / "job-a" / "parent", "--detach")
        job(self.demo_state, "a", job_a, runtime=str(tree(self.demo_state / "runtime" / "bbbbbbbbbbbb", "--detach")))
        job(other_state, "b", tree(jobs / "job-b", "-b", "dispatch/b"))
        tree(other_state / "runtime" / "aaaaaaaaaaaa", "--detach").joinpath(profile_pin.MARKER).write_text("x", encoding="utf-8")
        tree(self.demo_state / "runtime" / "cccccccccccc", "--detach")
        for name in ("rq-locked", "rq-open", "locked-alone"):
            tree(base / name, "--detach")
        for name in ("rq-locked", "locked-alone"):
            git(self.root, "worktree", "lock", "--reason", "a run", str(base / name))
        queue = base / "records" / "run_queue" / "other"
        queue.mkdir(parents=True)
        for n, name in enumerate(("rq-locked", "rq-open"), 1):
            (queue / f"m{n}.1.json").write_text(json.dumps({"item": f"m{n}", "cwd": str(self.root),
                                                             "cmd": f"python run.py {(base / name).as_posix()}"}), encoding="utf-8")
        tree(base / "plain", "-b", "feat/plain")
        self.kinds = {"job-a": "job", "parent": "scratch", "job-b": "job", "aaaaaaaaaaaa": "runtime", "bbbbbbbbbbbb": "runtime",
                      "cccccccccccc": "", "rq-locked": "run-queue", "rq-open": "", "locked-alone": "", "plain": ""}

    def test_each_kind_of_tree_is_left_out_or_named_and_the_count_says_how_many(self):
        own = start.dispatcher_records()
        trees = owner.parse_trees(git(self.root, "worktree", "list", "--porcelain"))[1:]
        self.assertEqual({Path(t.path).name: start.left_out(t, own) for t in trees}, self.kinds)
        self.notes("nothing here")
        checked = start.pause_check(self.root, fetch=False)
        named = {Path(row.removeprefix("worktree ").partition(": open")[0]).name for row in checked.lines if row.startswith("worktree ")}
        self.assertEqual(named, {name for name, kind in self.kinds.items() if not kind})
        self.assertEqual(checked.left_out, sum(1 for kind in self.kinds.values() if kind))
        self.assertFalse(any(row.startswith("branch dispatch/") for row in checked.lines), checked.lines)
        self.assertEqual(checked.left_branches, 1)
        args = SimpleNamespace(pause=True, health=False, project=None, no_fetch=True, json=False)
        out, cwd = io.StringIO(), os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, cwd)
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli_lanes.start_command(args), 1)
        self.assertTrue(out.getvalue().endswith("left out 6 worktrees and 1 branch the dispatcher or the run queue has a record of\n"))

    def test_a_branch_is_left_out_only_while_its_job_runs_or_its_pull_request_is_open_or_merged(self):
        base_tree = git(self.root, "rev-parse", "main^{tree}")
        table = [
            ("running", None, True), ("blocked", None, True), ("question", None, True),
            ("failed", None, False), ("lost", None, False), ("stopped", None, False), ("unfinished", None, False),
            ("failed", 7, True), ("ready", 7, True), ("armed", 7, True), ("merged", 7, True), ("done", 7, True),
            ("closed", 7, False), ("dropped", 7, False), ("stale", 7, False),
            ("merged", None, False), ("done", None, False), ("dropped", None, False), ("reported", None, False)]
        for n, (state, pr, _left) in enumerate(table):
            git(self.root, "branch", f"dispatch/t{n}", git(self.root, "commit-tree", base_tree, "-p", "main", "-m", f"t{n}"))
            dispatch_state.write(self.demo_state, {**dispatch_state.new_record(f"t{n}", "code", "t", "m", "low", False, None),
                                                   "state": state, "pr": pr})
        git(self.root, "branch", "dispatch/norecord", git(self.root, "commit-tree", base_tree, "-p", "main", "-m", "n"))
        git(self.root, "branch", "dispatch/zzz", git(self.root, "commit-tree", base_tree, "-p", "main", "-m", "z"))
        (dispatch_state.jobs_dir(self.demo_state) / "zzz-0.json").write_text("{", encoding="utf-8")
        git(self.root, "branch", "dispatch/theirs", git(self.root, "commit-tree", base_tree, "-p", "main", "-m", "o"))
        dispatch_state.write(self.demo_state.parent / "state-other",
                             dispatch_state.new_record("theirs", "code", "t", "m", "low", False, None))
        self.notes("nothing here")
        checked = start.pause_check(self.root, fetch=False)
        named = {row.split(":")[0].removeprefix("branch ") for row in checked.lines if row.startswith("branch ")}
        want = ({f"dispatch/t{n}" for n, (_, _, left) in enumerate(table) if not left}
                | {"dispatch/norecord", "dispatch/zzz", "dispatch/theirs"})
        self.assertEqual(named, want)
        self.assertEqual(checked.left_branches, 1 + sum(left for *_, left in table))

    def test_a_branch_is_judged_by_its_newest_round_not_by_any_round(self):
        base_tree = git(self.root, "rev-parse", "main^{tree}")
        table = [
            (("question", None), ("dropped", None), False), (("blocked", None), ("failed", None), False),
            (("ready", 7), ("closed", 7), False), (("question", None), ("running", None), True),
            (("failed", None), ("ready", 7), True), (("dropped", None), None, False), (("question", None), None, True)]
        for n, (first, second, _left) in enumerate(table):
            git(self.root, "branch", f"dispatch/r{n}", git(self.root, "commit-tree", base_tree, "-p", "main", "-m", f"r{n}"))
            for rnd, step in enumerate(filter(None, (first, second))):
                dispatch_state.write(self.demo_state, {**dispatch_state.new_record(f"r{n}", "code", "t", "m", "low", False, None, rnd),
                                                       "branch": f"dispatch/r{n}", "state": step[0], "pr": step[1]})
        self.notes("nothing here")
        checked = start.pause_check(self.root, fetch=False)
        named = {row.split(":")[0].removeprefix("branch ") for row in checked.lines if row.startswith("branch ")}
        self.assertEqual(named, {f"dispatch/r{n}" for n, (*_, left) in enumerate(table) if not left})
        self.assertEqual(checked.left_branches, 1 + sum(left for *_, left in table))

    def test_coord_saved_passes_with_a_job_running_once_the_notes_name_the_rest(self):
        self.notes("cccccccccccc rq-open locked-alone plain")
        transcript = self.root.parent / "t.jsonl"
        transcript.write_text("".join(json.dumps(r) + "\n" for r in saved_rows()), encoding="utf-8")
        record = self.root.parent / "records" / "lanes" / "demo-lane1.json"
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({"pid": 7, "session_id": "s1", "transcript_path": str(transcript)}), encoding="utf-8")
        coord_save.write_json(coord_save.save_path("demo", "lane1"), {"session_id": "s1", "asks": 1, "asked_utc": "T",
                                                                     "notes_at_ask": "n1", "board_at_ask": "b1"})
        proj = load_project("demo", self.projects)
        line = coord.saved(proj, [], ["job a"], environ={coord_save.RECORD_ENV: str(record)}, tree=lambda *_: [],
                           readers=coord_checks.Readers(markers=self.root.parent / "no-markers"))[0]
        self.assertIn("save confirmed", line)


class ConfigTest(unittest.TestCase):
    def test_each_bad_block_names_the_key_to_fix(self):
        bad = [({"smoke": "python x"}, "start.smoke is a list"), ({"smoke": []}, "start.smoke is a list"),
               ({"smoke_seconds": 0}, "start.smoke_seconds is a number above 0"),
               ({"smoke_seconds": True}, "start.smoke_seconds"), ({"notes": "n.md"}, "start.notes needs start.section"),
               ({"trunk": ""}, "start.trunk is a non-empty string"), ({"colour": "red"}, "start has colour"),
               ({"branch_prefixes": [1]}, "start.branch_prefixes is a list of non-empty strings"), ([], "start is an object")]
        for block, message in bad:
            with self.subTest(block):
                with self.assertRaisesRegex(start.StartError, message):
                    start.validate(block, "x.json")
        self.assertEqual(start.validate({"notes": "n", "section": "s", "smoke": ["python"]}, "x"), {"notes": "n", "section": "s", "smoke": ["python"]})


class SmokeTest(Repo):
    def test_the_smokes_exit_code_decides_fail_and_a_timeout_does_too(self):
        cases = [(["python", "-c", "print('fine')"], 5, 0, "OK"), (["python", "-c", "import sys; print('boom'); sys.exit(3)"], 5, 3, "FAIL"),
                 (["python", "-c", "import time; time.sleep(5)"], 0.5, None, "FAIL")]
        for argv, seconds, code, verdict in cases:
            with self.subTest(argv[-1]):
                self.config(smoke=argv, smoke_seconds=seconds)
                report = self.build()
                self.assertEqual((report.smoke.code, report.verdict, report.code), (code, verdict, 2 if verdict == "FAIL" else 0))
        self.assertIn("boom", start.smoke(self.root, cases[1][0], 5).tail)


class HealthTest(Repo):
    def test_a_failing_health_verdict_is_a_warn_here_and_an_unreadable_one_warns(self):
        self.config(health_project="demo")
        bad = SimpleNamespace(problems=[1, 2], verdict="FAIL")
        with mock.patch.object(start.health_report, "analyze", lambda r: r):
            report = self.build(run_health=lambda name, records: bad)
            self.assertEqual((report.health["verdict"], report.health["problems"], report.verdict), ("FAIL", 2, "WARN"))
            ok = self.build(run_health=lambda name, records: SimpleNamespace(problems=[], verdict="OK"))
            self.assertEqual((ok.health["verdict"], ok.verdict), ("OK", "OK"))

            def broken(name, records):
                raise OSError("no records")
            self.assertIn("could not be read", self.build(run_health=broken).problems[0].text)

    def test_the_configured_health_project_wins_over_the_repository_entry_and_a_named_one_over_both(self):
        self.config(health_project="demo")
        asked = []
        with mock.patch.object(start.health_report, "analyze", lambda r: r),                 mock.patch.object(start, "_project", lambda root, name: SimpleNamespace(name=name or "repo-entry", profile=None)):
            for name, want in ((None, "demo"), ("named", "named")):
                start.build(self.root, name, fetch=False, gh=gh_says({}),
                            run_health=lambda n, r: asked.append(n) or SimpleNamespace(problems=[], verdict="OK"))
                self.assertEqual(asked[-1], want)


    def test_the_default_health_read_gets_the_disabled_tasks_once_for_every_project_it_reads(self):
        self.config(health_project="demo")
        listing = self.root.parent / "projects.json"
        listing.write_text(json.dumps({"projects": {
            "demo": {"root": "."}, "a": {"root": ".", "notify": {"inbox_file": "x", "ci_line": True}}}}), encoding="utf-8")
        asked, listed = [], []
        with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(listing)}), mock.patch.object(start.health_report, "analyze", lambda r: r), \
                mock.patch.object(start.health_digest, "disabled_tasks", lambda: listed.append(1) or {"llmorch mcp-http"}), \
                mock.patch.object(start.health, "build", lambda name, records, **kw: asked.append((name, kw)) or SimpleNamespace(problems=[], verdict="OK")):
            self.build()
        self.assertEqual(asked, [("demo", {"disabled": {"llmorch mcp-http"}}), ("a", {"disabled": {"llmorch mcp-http"}})])
        self.assertEqual(listed, [1])

    def test_every_project_with_ci_line_on_is_checked_not_only_the_target(self):
        self.config(health_project="demo")
        listing = self.root.parent / "projects.json"
        listing.write_text(json.dumps({"projects": {
            "demo": {"root": "."}, "a": {"root": ".", "notify": {"inbox_file": "x", "ci_line": True}},
            "b": {"root": ".", "notify": {"inbox_file": "x", "ci_line": False}},
            "c": {"root": ".", "notify": {"inbox_file": "x", "ci_line": True}}}}), encoding="utf-8")
        asked = []

        def run(name, records):
            asked.append(name)
            return SimpleNamespace(problems=[1] if name == "c" else [], verdict="WARN" if name == "c" else "OK")
        with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(listing)}), mock.patch.object(start.health_report, "analyze", lambda r: r):
            report = self.build(run_health=run)
        self.assertEqual(asked, ["demo", "a", "c"])
        self.assertEqual([(m["project"], m["verdict"]) for m in report.health_more], [("a", "OK"), ("c", "WARN")])
        self.assertIn("c WARN: 1 problem", report.problems[0].text)
        self.assertEqual(len(start.as_json(report)["health_more"]), 2)
        self.assertTrue(any(line.startswith("health c: WARN") for line in start.describe(report)))


class OutputTest(Repo):
    def run_cli(self, *args):
        out, old = io.StringIO(), os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, old)
        with contextlib.redirect_stdout(out):
            code = cli.main(["start", "--no-fetch", *args])
        return code, out.getvalue()

    def test_the_text_and_the_json_carry_the_same_verdict_and_exit_code(self):
        for argv, verdict, code in [(["python", "-c", "pass"], "OK", 0), (["python", "-c", "raise SystemExit(1)"], "FAIL", 2)]:
            with self.subTest(verdict):
                self.config(smoke=argv)
                got, text = self.run_cli()
                got_json, raw = self.run_cli("--json")
                self.assertEqual((got, got_json), (code, code))
                if verdict == "OK":
                    self.assertEqual(text, "")
                else:
                    self.assertTrue(text.splitlines()[-1].startswith(verdict))
                self.assertEqual(json.loads(raw)["verdict"], verdict)

    def test_the_text_names_the_stale_claim_with_its_fix(self):
        self.notes("ffffff1 here")
        with mock.patch.object(start_notes, "pulls", return_value={}):
            code, text = self.run_cli()
        self.assertEqual(code, 1)
        self.assertRegex(text, r"WARN notes sha: ffffff1: .*\| fix: ")
        self.assertTrue(text.splitlines()[-1].startswith("WARN: 1 problem"))


if __name__ == "__main__":
    unittest.main()
