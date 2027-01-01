"""adr-reserve gives each job its own ADR number, and precheck names it when a branch's new number is already on the trunk."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import adr_reserve, precheck, precheck_adr  # noqa: E402

TRUNK = "origin/dev"
CHANGED_SHA = "a" * 40
FORK_SHA = "b" * 40


def headings(*numbers: int) -> str:
    return "".join(f"## ADR-{n:04d}: title {n}\n" for n in numbers)


def git_runner(trunk, branches=None, delay=0.0, locks=None):
    """git answers for the trunk's and each branch's headings; any other command fails as git does. `locks` is the
    lock file whose presence is noted (in `locks.seen`, a list) at each git call."""
    branches = branches or {}

    def run(argv, cwd, env):
        sub = argv[4]
        if locks is not None:
            locks.seen.append(locks.path.exists())
        if sub == "for-each-ref":
            return 0, "".join(f"refs/{ref}\n" for ref in branches)
        if sub == "grep":
            time.sleep(delay)
            ref = argv[8]
            found = trunk if ref == TRUNK else branches[ref.removeprefix("refs/")]
            return (0, headings(*found)) if found else (1, "")
        raise AssertionError(argv)
    return run


class ReserveTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = Path(self.dir.name) / "state"

    def book(self):
        return json.loads((self.state / adr_reserve.FILE).read_text(encoding="utf-8"))

    def test_the_number_is_one_past_the_trunk_every_dispatch_branch_and_every_reservation(self):
        cases = {
            "trunk alone": ({197, 198}, {}, {}, 199),
            "a number on an unmerged dispatch branch is skipped": ({197}, {"heads/dispatch/a": {197, 198}}, {}, 199),
            "a remote dispatch branch counts": ({197}, {"remotes/origin/dispatch/b": {197, 199}}, {}, 200),
            "a branch holding only trunk numbers adds nothing": ({197, 198}, {"heads/dispatch/c": {196, 197}}, {}, 199),
            "another item's reservation is skipped": ({197}, {}, {"other": 198}, 199),
            "branches and reservations together": ({197}, {"heads/dispatch/a": {198}}, {"other": 200}, 201),
        }
        for name, (trunk, branches, book, want) in cases.items():
            with self.subTest(name):
                state = self.state / name.replace(" ", "_")
                state.mkdir(parents=True)
                (state / adr_reserve.FILE).write_text(json.dumps(book), encoding="utf-8")
                got = adr_reserve.reserve("repo", "job", TRUNK, state, git_runner(trunk, branches))
                self.assertEqual((got.number, got.again), (want, False))
                self.assertEqual(json.loads((state / adr_reserve.FILE).read_text(encoding="utf-8")), {**book, "job": want})

    def test_an_item_asking_again_gets_its_own_number_even_after_others_took_later_ones(self):
        run = git_runner({197})
        first = adr_reserve.reserve("repo", "one", TRUNK, self.state, run)
        other = adr_reserve.reserve("repo", "two", TRUNK, self.state, run)
        again = adr_reserve.reserve("repo", "one", TRUNK, self.state, run)
        self.assertEqual((first.number, other.number, again.number, first.again, again.again), (198, 199, 198, False, True))
        self.assertEqual(self.book(), {"one": 198, "two": 199})

    def test_an_item_asking_again_keeps_its_number_only_while_the_trunk_and_other_branches_lack_it(self):
        item = "dispatch/job"
        cases = {
            "held nowhere else": ({197}, {}, "kept", 198),
            "only on its own branch": ({197}, {f"heads/{item}": {198}}, "kept", 198),
            "on its own local and remote branch": ({197}, {f"heads/{item}": {198}, f"remotes/origin/{item}": {198}}, "kept", 198),
            "merged to the trunk since": ({197, 198}, {}, "fresh", 199),
            "merged, its branch name reused": ({197, 198}, {f"heads/{item}": {198}}, "fresh", 199),
            "on another dispatch branch": ({197}, {f"heads/{item}": {198}, "heads/dispatch/other": {198, 199}}, "fresh", 200),
            "its own branch holds a later one": ({197, 198}, {f"heads/{item}": {198, 200}}, "fresh", 201),
        }
        for name, (trunk, branches, how, want) in cases.items():
            with self.subTest(name):
                state = self.state / name.replace(" ", "_")
                state.mkdir(parents=True)
                (state / adr_reserve.FILE).write_text(json.dumps({item: 198, "other": 150}), encoding="utf-8")
                got = adr_reserve.reserve("repo", item, TRUNK, state, git_runner(trunk, branches))
                self.assertEqual((got.number, got.again), (want, how == "kept"))
                self.assertEqual(json.loads((state / adr_reserve.FILE).read_text(encoding="utf-8")),
                                 {item: want, "other": 150})

    def test_the_trunk_and_branches_are_read_before_the_lock_is_taken(self):
        self.state.mkdir(parents=True)
        locks = types.SimpleNamespace(path=self.state / (adr_reserve.FILE + ".lock"), seen=[])
        adr_reserve.reserve("repo", "job", TRUNK, self.state, git_runner({197}, {"heads/dispatch/a": {198}}, locks=locks))
        self.assertEqual((len(locks.seen), any(locks.seen)), (3, False))

    def test_two_items_asking_at_once_get_different_numbers(self):
        run = git_runner({197}, {"heads/dispatch/x": {198}}, delay=0.05)
        gate, got = threading.Barrier(4), {}

        def ask(item):
            gate.wait()
            got[item] = adr_reserve.reserve("repo", item, TRUNK, self.state, run).number

        threads = [threading.Thread(target=ask, args=(f"item{i}",)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(got.values()), [199, 200, 201, 202])
        self.assertEqual(self.book(), got)

    def test_what_cannot_be_reserved_says_why(self):
        cases = {
            "no heading on the trunk": (git_runner(set()), "job", "no '## ADR-NNNN' heading on origin/dev"),
            "no item": (git_runner({197}), " ", "no item to reserve for"),
        }
        for name, (run, item, text) in cases.items():
            with self.subTest(name), self.assertRaises(adr_reserve.ReserveError) as caught:
                adr_reserve.reserve("repo", item, TRUNK, self.state, run)
            self.assertIn(text, str(caught.exception))
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / adr_reserve.FILE).write_text("[1]", encoding="utf-8")
        with self.assertRaises(adr_reserve.ReserveError) as caught:
            adr_reserve.reserve("repo", "job", TRUNK, self.state, git_runner({197}))
        self.assertIn("is not an {item: number} object", str(caught.exception))

    def test_the_item_defaults_to_the_checkouts_branch(self):
        def run(argv, cwd, env):
            return (0, "dispatch/adr-number-per-job\n") if argv[4] == "symbolic-ref" else (128, "")
        self.assertEqual(adr_reserve.item_of(run, "repo", None), "dispatch/adr-number-per-job")
        self.assertEqual(adr_reserve.item_of(run, "repo", "given"), "given")
        self.assertEqual(adr_reserve.item_of(lambda *a: (1, ""), "repo", None), "")


def diff_runner(added, removed=(), on_trunk=(), grep_code=None, before_fork=()):
    """The range's diff, the headings of the trunk (a list, or {ref: list} when refs differ) and the range's commits, as
    git answers them; `grep_code` makes every grep exit with that code; `before_fork` are headings a diff from the range's
    base adds that one from where the branch left origin/dev (FORK_SHA) does not."""
    diff = "".join(f"+## ADR-{n:04d}: t\n" for n in added) + "".join(f"-## ADR-{n:04d}: t\n" for n in removed)
    wide = "".join(f"+## ADR-{n:04d}: t\n" for n in before_fork) + diff

    def run(argv, cwd, env):
        sub = argv[4]
        if sub == "rev-parse":
            if "--verify" in argv and "--quiet" in argv:
                return 0, CHANGED_SHA
            return 0, "\n".join([CHANGED_SHA] * (len(argv) - 5))
        if sub == "merge-base":
            return 0, (FORK_SHA if argv[5] == TRUNK else CHANGED_SHA) + "\n"
        if sub == "diff":
            return 0, diff if argv[7] == FORK_SHA else wide
        if sub == "grep":
            found = on_trunk.get(argv[8], ()) if isinstance(on_trunk, dict) else on_trunk
            if grep_code is not None:
                return grep_code, "fatal: bad object"
            return (0, headings(*found)) if found else (1, "")
        return 1, ""
    return run


class PrecheckAdrTest(unittest.TestCase):
    def test_a_new_number_the_trunk_holds_fails_and_names_the_command(self):
        cases = {
            "the trunk holds it": (dict(added=[199], on_trunk=[197, 198, 199]), "fail", [199]),
            "two of three": (dict(added=[198, 199, 200], on_trunk=[198, 199]), "fail", [198, 199]),
            "a free number": (dict(added=[200], on_trunk=[197, 199]), None, []),
            "a retitle removes and adds the same number": (dict(added=[199], removed=[199], on_trunk=[199]), None, []),
            "no new heading": (dict(added=[]), None, []),
        }
        for name, (given, status, numbers) in cases.items():
            with self.subTest(name):
                found = precheck_adr.results("repo", "origin/dev..HEAD", diff_runner(**given))
                self.assertEqual([r.status for r in found], [status] if status else [])
                for n in numbers:
                    self.assertIn(f"ADR-{n:04d} is already on origin/dev", "\n".join(found[0].detail))
                if status:
                    self.assertEqual(len(found[0].detail), len(numbers))
                    self.assertTrue(all(f"`{adr_reserve.COMMAND}`" in line for line in found[0].detail))
                    self.assertTrue(precheck.failed(found))

    def test_the_number_is_read_on_the_dispatch_trunk_when_the_range_is_built_on_main(self):
        on_trunk = {"origin/main": [191], "origin/dev": [190, 199]}
        cases = {
            "the number is on dev only": ("origin/main..HEAD", "dev", "fail", ["ADR-0199 is already on origin/dev"]),
            "no dispatch trunk given: the range's left side": ("origin/main..HEAD", "", None, []),
            "a pushed sha range": ("origin/main.." + CHANGED_SHA, "dev", "fail", ["ADR-0199 is already on origin/dev"]),
        }
        for name, (spec, trunk, status, text) in cases.items():
            with self.subTest(name):
                run = diff_runner(added=[199], on_trunk=on_trunk, before_fork=[190])
                found = precheck_adr.results("repo", spec, run, trunk=trunk)
                self.assertEqual([r.status for r in found], [status] if status else [])
                if status:
                    self.assertEqual(len(found[0].detail), len(text))
                    self.assertIn(text[0], found[0].detail[0])

    def test_a_range_or_trunk_that_cannot_be_read_is_a_note_not_a_failure(self):
        cases = {
            "the range": ("origin/dev..HEAD", lambda *a: (128, "fatal: bad revision"), "bad revision"),
            "a trunk that holds no heading": ("origin/dev..HEAD", diff_runner(added=[199]), "no '## ADR-NNNN' heading on origin/dev"),
            "a trunk git cannot grep": ("origin/dev..HEAD", diff_runner(added=[199], grep_code=128),
                                        "git grep of origin/dev failed in repo (exit 128): fatal: bad object"),
        }
        for name, (spec, run, text) in cases.items():
            with self.subTest(name):
                found = precheck_adr.results("repo", spec, run)
                self.assertEqual([(r.name, r.status) for r in found], [("adr-number", "note")])
                self.assertIn(text, found[0].detail[0])
                self.assertFalse(precheck.failed(found))


class CliTest(unittest.TestCase):
    def run_cli(self, argv, **fixed):
        from agent_tools import __main__ as cli
        proj = mock.Mock(github="o/n", root="r")
        proj.name = "llmorch"
        out, err = io.StringIO(), io.StringIO()
        reserved = adr_reserve.Reservation("dispatch/job", 199, False, "origin/dev", 198, {})
        with mock.patch.object(cli.review, "project", return_value=proj), \
                mock.patch.object(cli.dispatch_config, "load", return_value=mock.Mock(trunk="dev", state_dir=Path("S"))), \
                mock.patch.object(cli.adr_reserve, "fetch", return_value=fixed.get("note", "")) as fetched, \
                mock.patch.object(cli.adr_reserve, "reserve", return_value=fixed.get("answer", reserved)) as called, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(argv)
        return status, out.getvalue(), err.getvalue(), called, fetched

    def test_adr_reserve_reads_the_dispatch_trunk_and_state_folder_and_fetches_first(self):
        status, out, _, called, fetched = self.run_cli(["adr-reserve", "--repo", "tree", "--item", "job"])
        self.assertEqual(status, 0)
        self.assertTrue(out.startswith("ADR-0199 reserved for dispatch/job (trunk origin/dev ends at ADR-0198"))
        self.assertEqual(called.call_args.args[:2] + called.call_args.args[2:4], ("tree", "job", "origin/dev", Path("S")))
        fetched.assert_called_once_with("tree")
        _, _, _, called, fetched = self.run_cli(["adr-reserve", "--repo", "tree", "--item", "job", "--branch", "rel",
                                                 "--state-dir", "X", "--no-fetch"])
        self.assertEqual(called.call_args.args[2:4], ("origin/rel", Path("X")))
        fetched.assert_not_called()

    def test_the_pre_push_check_reads_the_dispatch_trunk_and_keeps_the_extra_checks(self):
        from agent_tools import cli_precheck
        extra = mock.Mock(return_value=["parity"])
        with mock.patch.object(cli_precheck.precheck_adr, "results", return_value=["adr"]) as results:
            got = cli_precheck.with_adr(extra, "dev")("tree", "origin/main..HEAD", [])
            bare = cli_precheck.with_adr(None, "dev")("tree", "origin/main..HEAD", [])
        self.assertEqual((got, bare), (["parity", "adr"], ["adr"]))
        results.assert_called_with("tree", "origin/main..HEAD", trunk="dev")
        with mock.patch.object(cli_precheck.dispatch_config, "load", return_value=mock.Mock(trunk="dev")):
            self.assertEqual(cli_precheck.trunk_branch(mock.Mock()), "dev")
        with mock.patch.object(cli_precheck.dispatch_config, "load", side_effect=OSError("gone")):
            self.assertEqual(cli_precheck.trunk_branch(mock.Mock()), "main")

    def test_a_project_with_no_dispatch_config_is_checked_against_the_ranges_left_side(self):
        from agent_tools import __main__ as cli
        from agent_tools import cli_precheck
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lanes.json").write_text(json.dumps({"precheck": {}}), encoding="utf-8")
            proj = types.SimpleNamespace(root=Path(tmp), github="o/r", github_host="github.com", name="p", profile=Path(tmp))
            pushed = lambda *a, **k: k["extra"](tmp, "origin/main..HEAD", [])  # noqa: E731
            none = cli_precheck.dispatch_config.DispatchError("no dispatch config")
            with mock.patch.object(cli_precheck.dispatch_config, "load", side_effect=none), \
                    mock.patch.object(cli_precheck.precheck_adr, "results", return_value=[]) as results, \
                    mock.patch.object(cli.review, "project", return_value=proj), \
                    mock.patch.object(cli_precheck.precheck, "check", return_value=[]), \
                    mock.patch.object(cli.open_claims, "precheck_results", return_value=[]), \
                    mock.patch.object(cli_precheck.trunk, "range_spec", return_value=("origin/dev..HEAD", [])), \
                    mock.patch.object(cli_precheck.precheck_hook, "pre_push", side_effect=pushed), \
                    contextlib.redirect_stdout(io.StringIO()):
                cli.main(["precheck", "--project", "p", "--repo", tmp])
                cli_precheck.pre_push_check(proj, tmp)[1]([])
        self.assertEqual([c.kwargs["trunk"] for c in results.call_args_list], ["", ""])

    def test_adr_reserve_exits_2_with_the_reason_when_it_cannot_reserve(self):
        from agent_tools import __main__ as cli
        with mock.patch.object(cli.review, "project", return_value=mock.Mock(github="o/n", root="r")), \
                mock.patch.object(cli.dispatch_config, "load", return_value=mock.Mock(trunk="dev", state_dir=Path("S"))), \
                mock.patch.object(cli.adr_reserve, "fetch", return_value=""), \
                mock.patch.object(cli.adr_reserve, "reserve", side_effect=adr_reserve.ReserveError("held")), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            status = cli.main(["adr-reserve", "--item", "job"])
        self.assertEqual((status, err.getvalue()), (2, "cannot reserve an ADR number: held\n"))


if __name__ == "__main__":
    unittest.main()
