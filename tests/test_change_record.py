"""A plain git project's change record: approve and hand-off only at the exact tested head, and LocalHub's Pull shape."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tasks import change_record as cr
from tasks import code_host, dispatch_hub, job_guard
from tasks.projects import Project

H1, T1, H2, T2, BASE = "a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40
BRANCH = "dispatch/x"


class FakeGit:
    """ls-remote, rev-parse, diff and log for the project's clone; any other git call (a push) is taken down and fails."""

    def __init__(self):
        self.remote = {BRANCH: H1, "dev": BASE}
        self.trees = {H1: T1, H2: T2}
        self.calls = []

    def __call__(self, argv, **_):
        args = argv[3:]
        self.calls.append(args)
        out = ""
        if args[0] == "ls-remote":
            ref = args[2]
            sha = self.remote.get(ref[len("refs/heads/"):])
            out = f"{sha}\t{ref}\n" if sha else ""
        elif args[0] == "rev-parse":
            tree = self.trees.get(args[3][:-len("^{tree}")])
            if not tree:
                return subprocess.CompletedProcess(argv, 1, "", "")
            out = tree + "\n"
        elif args[0] == "diff":
            out = "tasks/x.py\n" if "--name-only" in args else ""
        elif args[0] != "log":
            return subprocess.CompletedProcess(argv, 1, "", "refused by the fake")
        return subprocess.CompletedProcess(argv, 0, out, "")


def project(root: Path, kind: str = "git", land: str = "handoff", review_host: str = "") -> Project:
    host = code_host.Host("git", "ssh://h/r.git", "none", land, review_host) if kind == "git" else code_host.GITHUB
    return Project(name="plain", root=root, host=host, github=None if kind == "git" else "o/r")


def _edit(records: Path, change) -> None:
    where = cr.path(records, "plain", 1)
    rec = json.loads(where.read_text(encoding="utf-8"))
    change(rec)
    where.write_text(json.dumps(rec), encoding="utf-8")


def _result(head: str, tree: str, status: str = cr.PASSES) -> dict:
    return {"head": head, "tree": tree, "status": status, "exit": 0 if status == cr.PASSES else 1}


ROWS = [
    ("unknown state", lambda c: _edit(c.records, lambda r: r.update(state="queued")), H1, {}, "state 'queued'"),
    ("unreadable file", lambda c: cr.path(c.records, "plain", 1).write_text("{\"number\": 1, \"st", encoding="utf-8"),
     H1, {}, "is unreadable"),
    ("record head not a full sha", lambda c: _edit(c.records, lambda r: r.update(head=H1[:12])), H1, {}, "head takes a full"),
    ("short sha given", None, H1[:12], {}, "--head takes a full"),
    ("another head given", None, H2, {}, "the record's head is"),
    ("moved branch", lambda c: c.git.remote.update({BRANCH: H2}), H1, {}, "origin's dispatch/x is at"),
    ("branch unreadable", lambda c: c.git.remote.pop(BRANCH), H1, {}, "could not be read as one commit"),
    ("clone reads another tree", lambda c: c.git.trees.update({H1: T2}), H1, {}, "the clone reads the tree"),
    ("no result", lambda c: _edit(c.records, lambda r: r.update(result=None)), H1, {}, "no test result"),
    ("failing result", lambda c: cr.record_result(c.records, "plain", 1, _result(H1, T1, "fails")), H1, {}, "not passes"),
    ("result at another head", lambda c: cr.record_result(c.records, "plain", 1, _result(H2, T1)), H1, {},
     "passing result is at"),
    ("result at another tree", lambda c: cr.record_result(c.records, "plain", 1, _result(H1, T2)), H1, {},
     "passing result ran tree"),
    ("open finding at the head", lambda c: cr.add_finding(c.records, "plain", 1, "owner", H1, "the lock is dropped"), H1, {},
     "finding(s) open"),
    ("finding of an unknown state", lambda c: (cr.add_finding(c.records, "plain", 1, "owner", H1, "x"),
                                               _edit(c.records, lambda r: r["findings"][0].update(state="maybe"))), H1, {},
     "finding(s) open"),
    ("closed record", lambda c: _edit(c.records, lambda r: r.update(state=cr.CLOSED)), H1, {}, "is closed"),
    ("github project", None, H1, {"kind": "github"}, "is a github project"),
]


class Case:
    def __init__(self, tmp: str):
        self.records, self.git = Path(tmp) / "records", FakeGit()
        cr.create(self.records, "plain", BRANCH, "dev", BASE, H1, T1, "title", "body")
        cr.record_result(self.records, "plain", 1, _result(H1, T1))

    def verb(self, name: str, head: str, **host):
        proj = project(Path("clone"), **host)
        if name == "approve":
            return cr.approve(self.records, proj, 1, head, self.git)
        return cr.handoff(self.records, proj, 1, head, self.git)[0]


def refusal(verb: str, row: tuple) -> str:
    """The refusal the verb gives on the row's arrangement; empty when it went through. A row is (name, arrange, head given,
    host, the words only its own check refuses with)."""
    _, arrange, head, host, _ = row
    with tempfile.TemporaryDirectory() as tmp:
        case = Case(tmp)
        if arrange:
            arrange(case)
        try:
            case.verb(verb, head, **host)
        except cr.RecordError as exc:
            return str(exc) or "refused"
        return ""


class ApproveAndHandoffTests(unittest.TestCase):
    def test_each_row_refuses_both_verbs_with_its_own_check(self):
        for verb in ("approve", "handoff"):
            for row in ROWS:
                with self.subTest(row[0], verb=verb):
                    self.assertIn(row[4], refusal(verb, row))

    def test_a_tested_head_is_approved_and_handed_off_and_nothing_is_pushed(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Case(tmp)
            rec = case.verb("approve", H1)
            self.assertEqual((rec["state"], rec["approval"]["head"]), (cr.APPROVED, H1))
            self.assertTrue(cr.approved_at(rec, H1))
            rec, text = cr.handoff(case.records, project(Path("clone"), review_host="Gerrit at review.example.org"), 1, H1,
                                   case.git)
            self.assertEqual(rec["state"], cr.HANDED_OFF)
            for words in (f"branch: {BRANCH}", f"sha: {H1}", "review host: Gerrit at review.example.org", "next: ",
                          "pushed nothing"):
                self.assertIn(words, text)
            self.assertEqual({c[0] for c in case.git.calls}, {"ls-remote", "rev-parse"})

    def test_handoff_refuses_a_project_that_does_not_land_by_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(cr.RecordError, "lands by 'ff'"):
                cr.handoff(Case(tmp).records, project(Path("clone"), land="ff"), 1, H1, FakeGit())

    def test_a_job_calling_either_verb_is_refused_and_writes_nothing(self):
        for verb in ("approve", "handoff"):
            with self.subTest(verb), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.dict(os.environ, {job_guard.ENV: "x"}):
                case = Case(tmp)
                before = cr.path(case.records, "plain", 1).read_text(encoding="utf-8")
                with self.assertRaises(job_guard.JobRefused):
                    case.verb(verb, H1)
                self.assertEqual(cr.path(case.records, "plain", 1).read_text(encoding="utf-8"), before)

    def test_a_new_head_voids_the_approval_and_result_and_keeps_them_under_the_old_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Case(tmp)
            case.verb("approve", H1)
            case.git.remote[BRANCH] = H2
            pull = cr.LocalHub(case.records, "plain", Path("clone"), run=case.git).view(1)
            self.assertEqual((pull["head"], pull["review"], pull.checks), (H2, "", "pending"))
            rec = cr.read(case.records, "plain", 1)
            self.assertEqual((rec["state"], rec["approval"], rec["result"]), (cr.OPEN, None, None))
            self.assertFalse(cr.approved_at(rec, H1) or cr.approved_at(rec, H2))
            voided = {e["kind"]: e for e in rec["events"] if e["kind"].endswith("-void")}
            self.assertEqual((voided["approval-void"]["head"], voided["approval-void"]["approval"]["head"]), (H1, H1))
            self.assertEqual((voided["result-void"]["head"], voided["result-void"]["result"]["head"]), (H1, H1))
            with self.assertRaisesRegex(cr.RecordError, "no test result"):
                case.verb("approve", H2)


class CommandTests(unittest.TestCase):
    def run_command(self, tmp: str, *argv: str, kind: str = "git"):
        case = Case(tmp)
        board = SimpleNamespace(dir=case.records / "tasks", projects_file=None)
        args = SimpleNamespace(command=argv[0], project="plain", number=1, head=argv[1] if len(argv) > 1 else None)
        with mock.patch.object(cr, "load_project", return_value=project(Path("clone"), kind)), \
                mock.patch("builtins.print") as said:
            code = cr.command(board, args, case.git)
        return code, "\n".join(str(c.args[0]) for c in said.call_args_list), case

    def test_handoff_prints_the_branch_sha_and_next_step_and_a_refusal_exits_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, text, _ = self.run_command(tmp, "change-handoff", H1)
            self.assertEqual(code, 0)
            self.assertIn(f"sha: {H1}", text)
        with tempfile.TemporaryDirectory() as tmp:
            code, text, case = self.run_command(tmp, "change-approve", H1, kind="github")
            self.assertEqual((code, cr.read(case.records, "plain", 1)["state"]), (1, cr.DRAFT))
            self.assertIn("refused: change-approve: project plain is a github project", text)

    def test_show_prints_the_record_and_writes_the_diff_beside_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, text, case = self.run_command(tmp, "change-show")
            self.assertEqual(code, 0)
            self.assertIn(f'"head": "{H1}"', text)
            self.assertTrue((cr.folder(case.records, "plain") / "1.md").is_file())


class LocalHubTests(unittest.TestCase):
    def test_view_returns_the_pull_shape_of_the_github_hub(self):
        raw = {"number": 1, "state": "OPEN", "headRefOid": H1}
        with tempfile.TemporaryDirectory() as tmp:
            case = Case(tmp)
            pull = cr.LocalHub(case.records, "plain", Path("clone"), run=case.git).view(1)
        self.assertIs(type(pull), dispatch_hub.Pull)
        self.assertEqual(set(pull), set(dispatch_hub._pull(raw)))
        self.assertEqual((pull["state"], pull["draft"], pull["files"], pull.checks), ("OPEN", True, ["tasks/x.py"], "green"))

    def test_arm_refuses_even_at_an_approved_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Case(tmp)
            case.verb("approve", H1)
            with self.assertRaisesRegex(dispatch_hub.HubError, "never armed"):
                cr.LocalHub(case.records, "plain", Path("clone"), run=case.git).arm(1, "merge", H1)

    def test_an_unreadable_record_is_an_error_and_never_no_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Case(tmp)
            cr.path(case.records, "plain", 1).write_text("not json", encoding="utf-8")
            hub = cr.LocalHub(case.records, "plain", Path("clone"), run=case.git)
            for call in (lambda: hub.for_branch(BRANCH), lambda: hub.view(1), lambda: hub.open_pulls()):
                with self.assertRaises(dispatch_hub.HubError):
                    call()

    def test_create_numbers_each_change_past_the_records_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cr.stop_writes, "check"):
            case = Case(tmp)
            (cr.folder(case.records, "plain") / cr.COUNTER).unlink()
            hub = cr.LocalHub(case.records, "plain", Path("clone"), acts=Path(tmp) / "state", run=case.git)
            self.assertEqual(hub.create(BRANCH, "title", "body", "dev", []), 2)
            self.assertEqual(hub.for_branch(BRANCH), [1, 2])


if __name__ == "__main__":
    unittest.main()
