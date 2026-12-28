"""The safety delta cold read: its trigger, its checklist, its drafted note and the refusal of the draft unedited; real git, fake GitHub and client."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_config, dispatch_event, dispatch_safety_read, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError, SafetyRead  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

GATE = "src/safe/gate.py"
ON = SafetyRead(on=True, model="opus", max_cost_usd=2.0, timeout_min=30)


def git(where: Path, *args: str) -> str:
    out = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=nohooks",
                          "-c", "commit.gpgsign=false", "-C", str(where), *args], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def job(cfg, safety=True, state="draft"):
    rec = dispatch_state.new_record("gate", "task", "guard the gate", "opus", "high", safety, None, intent="keep it shut.")
    rec.update({"pr": 7, "head": "a" * 40, "lane": "dispatch1", "state": state})
    dispatch_state.write(cfg.state_dir, rec)
    return rec


class FakeClient:
    """Answers each read with the next answer, keeping the prompt, the command line and the gate file as the tree had it."""

    def __init__(self, *answers):
        self.answers, self.prompts, self.cmds, self.seen, self.trees = list(answers), [], [], [], []

    def __call__(self, cmd, prompt, tree, timeout_s):
        self.cmds.append(cmd)
        self.trees.append(tree)
        self.prompts.append(prompt)
        self.seen.append((tree / GATE).read_text(encoding="utf-8"))
        return {"subtype": "success", "is_error": False, "total_cost_usd": 0.5, "result": json.dumps(self.answers.pop(0))}


class Reads(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        git(root, "init", "-q", "--bare", "-b", "main", "origin.git")
        self.work = root / "work"
        git(root, "init", "-q", "-b", "main", "work")
        self.commit("def gate(vin):\n    return True\n    # end\n", "base")
        git(self.work, "remote", "add", "origin", str(root / "origin.git"))
        git(self.work, "push", "-q", "origin", "main")
        git(self.work, "checkout", "-q", "-b", "feature")
        self.head1 = self.push("def gate(vin):\n    return vin is not None\n    # end\n", "read the vin")
        git(root, "clone", "-q", str(root / "origin.git"), "repo")
        (root / "trees").mkdir()
        self.cfg = make_config(root, repo=root / "repo", worktree_root=root / "trees", trunk="main", safety_read=ON)
        self.hub = FakeHub(raw_pull(7, head=self.head1, draft=True, files=(GATE,)))
        self.rec = job(self.cfg)
        self.said, self.told = [], []

    def commit(self, text: str, message: str) -> str:
        (self.work / "src" / "safe").mkdir(parents=True, exist_ok=True)
        (self.work / GATE).write_text(text, encoding="utf-8")
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", message)
        return git(self.work, "rev-parse", "HEAD")

    def push(self, text: str, message: str) -> str:
        head = self.commit(text, message)
        git(self.work, "push", "-q", "--force", "origin", "HEAD:refs/pull/7/head")
        return head

    def read(self, client, head=None, given=None, run=subprocess.run) -> int:
        return dispatch_safety_read.command(self.cfg, 7, head, given, False, self.said.append, hub=self.hub, run=run,
                                            client=client, notify=lambda key, text: self.told.append((key, text)) or "sent")

    @staticmethod
    def failing(verb: str):
        """subprocess.run with each git command naming verb failing as git does."""
        def run(cmd, *args, **kwargs):
            if verb in cmd:
                return subprocess.CompletedProcess(cmd, 128, "", "fatal: broken")
            return subprocess.run(cmd, *args, **kwargs)
        return run

    def found(self, head: str) -> dict:
        return json.loads(dispatch_safety_read.findings_path(self.cfg, 7, head).read_text(encoding="utf-8"))

    def moved_to(self, head: str) -> None:
        self.hub.pulls[7]["headRefOid"] = head

    def first(self) -> FakeClient:
        client = FakeClient({"checklist": [], "findings": [
            {"file": GATE, "line": 2, "problem": "an empty VIN passes the gate", "fix": "refuse an empty VIN"},
            {"file": GATE, "line": 3, "problem": "no test reads the unread-VIN state", "fix": "add the test"},
            {"file": "nowhere.py", "line": 1, "problem": "made up", "fix": "none"}]})
        self.assertEqual(self.read(client, self.head1), 0)
        return client

    def test_the_first_read_is_full_and_drafts_a_note_that_is_never_sent(self):
        client = self.first()
        got = json.loads(dispatch_safety_read.findings_path(self.cfg, 7, self.head1).read_text(encoding="utf-8"))
        self.assertEqual((got["state"], got["read"], len(got["findings"]), got["dropped"]), ("done", "full", 2, 1))
        self.assertIn("(none: this is the first read)", client.prompts[0])
        self.assertIn("return vin is not None", client.seen[0])
        self.assertIn("Read", client.cmds[0][client.cmds[0].index("--allowed-tools") + 1:])
        self.assertNotIn("Bash", client.cmds[0][client.cmds[0].index("--allowed-tools"):client.cmds[0].index("--disallowed-tools")])
        note = dispatch_safety_read.note_path(self.cfg, 7, self.head1).read_text(encoding="utf-8")
        self.assertTrue(note.startswith(dispatch_safety_read.MARK))
        self.assertIn(f"N1. {GATE}:2: an empty VIN passes the gate Fix: refuse an empty VIN", note)
        self.assertEqual(len(self.told), 1)
        self.assertIn("the dispatcher never sends it", self.told[0][1])
        self.assertEqual([c for c in self.hub.calls if not c.startswith("view")], [])
        self.assertEqual(list((Path(self.tmp.name) / "trees").iterdir()), [])

    def test_the_client_runs_in_the_worktree_under_the_settings_that_confine_its_read_tools(self):
        client = self.first()
        cmd = client.cmds[0]
        self.assertEqual(cmd[-2], self.cfg.settings_flag)
        settings = Path(cmd[-1])
        self.assertEqual(settings.parent, dispatch_safety_read.reads_dir(self.cfg, 7) / f"{self.head1[:12]}.run")
        groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        self.assertEqual([g["matcher"] for g in groups], ["Read|Glob|Grep"])
        self.assertEqual(client.trees[0].parent, Path(self.tmp.name) / "trees")

    def test_a_read_with_no_settings_flag_fails_and_runs_no_client(self):
        self.cfg = self.cfg._replace(settings_flag="")
        client = FakeClient()
        self.assertEqual(self.read(client, self.head1), 1)
        self.assertEqual(client.cmds, [])
        got = json.loads(dispatch_safety_read.findings_path(self.cfg, 7, self.head1).read_text(encoding="utf-8"))
        self.assertIn("settings_flag", got["note"])

    def test_the_next_push_reads_the_delta_with_the_last_findings_file_as_its_checklist(self):
        self.first()
        head2 = self.push("def gate(vin):\n    return bool(vin)\n    # end\n", "refuse an empty vin")
        self.moved_to(head2)
        client = FakeClient({"checklist": [
            {"id": "C1", "verdict": "fixed", "file": GATE, "line": 2, "why": "bool(vin) refuses an empty VIN"},
            {"id": "C2", "verdict": "fixed", "why": "trust me"}], "findings": []})
        self.assertEqual(self.read(client, head2), 0)
        prompt = client.prompts[0]
        self.assertIn(f"This is a delta read: the diff below runs from {self.head1} to {head2}", prompt)
        self.assertIn(f"C1. {GATE}:2: an empty VIN passes the gate", prompt)
        self.assertIn(f"C2. {GATE}:3: no test reads the unread-VIN state", prompt)
        self.assertNotIn("+def gate", prompt)
        got = json.loads(dispatch_safety_read.findings_path(self.cfg, 7, head2).read_text(encoding="utf-8"))
        self.assertEqual([(c["id"], c["verdict"]) for c in got["checklist"]], [("C1", "fixed"), ("C2", "unclear")])
        note = dispatch_safety_read.note_path(self.cfg, 7, head2).read_text(encoding="utf-8")
        self.assertIn("C2 (unclear).", note)
        self.assertNotIn("C1 (", note)

    def test_an_item_the_read_gave_no_verdict_on_stays_open(self):
        self.first()
        head2 = self.push("def gate(vin):\n    return bool(vin)\n    # end\n", "refuse an empty vin")
        self.moved_to(head2)
        self.read(FakeClient({"checklist": [], "findings": []}), head2)
        got = json.loads(dispatch_safety_read.findings_path(self.cfg, 7, head2).read_text(encoding="utf-8"))
        self.assertEqual({c["verdict"] for c in got["checklist"]}, {"unclear"})
        self.assertTrue(dispatch_safety_read.note_path(self.cfg, 7, head2).is_file())

    def test_a_read_with_everything_fixed_drafts_no_note(self):
        self.first()
        head2 = self.push("def gate(vin):\n    return bool(vin)\n    # end\n", "fix both")
        self.moved_to(head2)
        ticks = [{"id": f"C{i}", "verdict": "fixed", "file": GATE, "line": i + 1, "why": "done"} for i in (1, 2)]
        self.read(FakeClient({"checklist": ticks, "findings": []}), head2)
        self.assertFalse(dispatch_safety_read.note_path(self.cfg, 7, head2).exists())
        self.assertIn("nothing to fix, no note drafted", self.said[-1])

    def test_a_person_names_a_plain_text_findings_file_as_the_checklist(self):
        notes = Path(self.tmp.name) / "coldread-7.md"
        notes.write_text("1. gate.py:2 lets an unread VIN through\n", encoding="utf-8")
        client = FakeClient({"checklist": [{"id": "T1", "verdict": "holds", "file": GATE, "line": 2, "why": "None passes",
                                            "item": "an unread VIN passes"}], "findings": []})
        self.read(client, self.head1, str(notes))
        self.assertIn("lets an unread VIN through", client.prompts[0])
        note = dispatch_safety_read.note_path(self.cfg, 7, self.head1).read_text(encoding="utf-8")
        self.assertIn(f"T1 (holds). {GATE}:2: an unread VIN passes Read: None passes", note)

    def test_a_read_started_for_an_old_head_skips(self):
        head2 = self.push("def gate(vin):\n    return bool(vin)\n    # end\n", "next")
        self.moved_to(head2)
        client = FakeClient()
        self.assertEqual(self.read(client, self.head1), 0)
        self.assertEqual(client.prompts, [])
        self.assertIn("skipped", self.said[-1])

    def test_a_failed_client_is_a_failed_read_with_no_note(self):
        def broken(cmd, prompt, tree, timeout_s):
            return {"subtype": "error_max_budget_usd", "is_error": True, "result": "over budget"}
        self.assertEqual(self.read(broken, self.head1), 1)
        got = json.loads(dispatch_safety_read.findings_path(self.cfg, 7, self.head1).read_text(encoding="utf-8"))
        self.assertEqual(got["state"], "failed")
        self.assertFalse(dispatch_safety_read.note_path(self.cfg, 7, self.head1).exists())

    def test_a_failed_git_diff_fails_the_read_and_is_never_the_last_read(self):
        client = FakeClient({"checklist": [], "findings": []})
        self.assertEqual(self.read(client, self.head1, run=self.failing("diff")), 1)
        self.assertEqual(client.prompts, [])
        got = self.found(self.head1)
        self.assertEqual(got["state"], "failed")
        self.assertIn("git diff", got["note"])
        self.assertIsNone(dispatch_safety_read.last_read(self.cfg, 7, "c" * 40))

    def test_a_failed_merge_list_fails_the_read_and_the_next_delta_starts_at_the_last_good_read(self):
        self.first()
        head2 = self.push("def gate(vin):\n    return bool(vin)\n    # end\n", "refuse an empty vin")
        self.moved_to(head2)
        client = FakeClient({"checklist": [], "findings": []})
        self.assertEqual(self.read(client, head2, run=self.failing("rev-list")), 1)
        self.assertEqual(client.prompts, [])
        got = self.found(head2)
        self.assertEqual(got["state"], "failed")
        self.assertIn("rev-list --merges", got["note"])
        self.assertEqual(dispatch_safety_read.last_read(self.cfg, 7, "c" * 40)["head"], self.head1)

    def test_a_read_of_a_newer_head_leaves_the_tree_of_a_read_still_running(self):
        head2 = self.push("def gate(vin):\n    return bool(vin)\n    # end\n", "next")
        inner, seen = FakeClient({"checklist": [], "findings": []}), []

        def outer(cmd, prompt, tree, timeout_s):
            self.moved_to(head2)
            seen.append(self.read(inner, head2))
            seen.append((tree / GATE).read_text(encoding="utf-8") if (tree / GATE).is_file() else None)
            seen.extend([Path(cmd[-1]).parent, tree])
            return {"subtype": "success", "is_error": False, "total_cost_usd": 0.1,
                    "result": json.dumps({"checklist": [], "findings": []})}
        self.assertEqual(self.read(outer, self.head1), 0)
        self.assertEqual(seen[:2], [0, "def gate(vin):\n    return vin is not None\n    # end\n"])
        self.assertIn("return bool(vin)", inner.seen[0])
        self.assertNotEqual(inner.trees[0], seen[3])
        self.assertNotEqual(Path(inner.cmds[0][-1]).parent, seen[2])
        self.assertEqual(list((Path(self.tmp.name) / "trees").iterdir()), [])

    def test_a_stale_take_over_at_the_same_head_leaves_the_tree_of_the_read_still_running(self):
        inner, seen = FakeClient({"checklist": [], "findings": []}), []
        path = dispatch_safety_read.findings_path(self.cfg, 7, self.head1)

        def outer(cmd, prompt, tree, timeout_s):
            old = (datetime.now().astimezone() - timedelta(hours=2)).isoformat()
            path.write_text(json.dumps({"pr": 7, "head": self.head1, "state": "running", "at": old, "pid": 1}), encoding="utf-8")
            with mock.patch.object(dispatch_safety_read.os, "getpid", return_value=999999):
                seen.append(self.read(inner, self.head1))
            seen.extend([tree, (tree / GATE).is_file()])
            return {"subtype": "success", "is_error": False, "total_cost_usd": 0.1,
                    "result": json.dumps({"checklist": [], "findings": []})}
        self.assertEqual(self.read(outer, self.head1), 0)
        self.assertEqual(seen[0], 0)
        self.assertNotEqual(inner.trees[0], seen[1])
        self.assertTrue(seen[2])
        self.assertEqual(list((Path(self.tmp.name) / "trees").iterdir()), [])

    def test_a_persons_read_refuses_a_head_a_read_runs_on_and_names_it(self):
        path = dispatch_safety_read.findings_path(self.cfg, 7, self.head1)
        path.parent.mkdir(parents=True, exist_ok=True)
        running = json.dumps({"pr": 7, "head": self.head1, "state": "running", "at": dispatch_state.stamp(), "pid": 31337})
        path.write_text(running, encoding="utf-8")
        client = FakeClient({"checklist": [], "findings": []})
        self.assertEqual(self.read(client), 1)
        self.assertEqual(client.prompts, [])
        self.assertIn(f"a read at {self.head1[:7]} runs (pid 31337", self.said[-1])
        self.assertEqual(path.read_text(encoding="utf-8"), running)
        path.unlink()
        self.assertIsNone(dispatch_safety_read.claim(self.cfg, 7, self.head1, datetime.now().astimezone()))
        self.assertEqual(self.read(FakeClient({"checklist": [], "findings": []})), 1)
        self.assertIn("started by a pr-watch pass", self.said[-1])
        self.assertEqual(self.read(FakeClient({"checklist": [], "findings": []}), self.head1), 0)
        self.assertEqual(self.read(FakeClient({"checklist": [], "findings": []})), 0)
        self.assertEqual(self.found(self.head1)["state"], "done")

    def test_a_pull_request_that_is_not_safety_is_refused(self):
        self.hub.pulls[7]["files"] = [{"path": "src/a.py"}]
        with self.assertRaises(DispatchError):
            self.read(FakeClient(), self.head1)


class Trigger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name), safety_read=ON)
        self.hub = FakeHub(raw_pull(7, head="b" * 40, draft=True, files=(GATE,)))
        self.started = []

    def start(self, args, log):
        self.started.append(args)
        return 4242

    def push(self, now=None) -> str:
        return dispatch_safety_read.on_push(self.cfg, 7, self.start, self.hub, now)

    def test_a_push_starts_one_read_per_head(self):
        job(self.cfg)
        self.assertIn("started (pid 4242)", self.push())
        self.assertEqual(self.started, [["safety-read", "7", "--head", "b" * 40]])
        self.assertEqual(self.push(), "")
        self.hub.pulls[7]["headRefOid"] = "c" * 40
        self.push()
        self.assertEqual([a[-1] for a in self.started], ["b" * 40, "c" * 40])

    def test_no_read_while_a_round_runs_or_with_safety_read_off(self):
        job(self.cfg, state="running")
        self.assertEqual(self.push(), "")
        job(self.cfg)
        off = self.cfg._replace(safety_read=SafetyRead(on=False))
        self.assertEqual(dispatch_safety_read.on_push(off, 7, self.start, self.hub), "")
        self.assertEqual(dispatch_safety_read.on_push(self.cfg._replace(safety_read=None), 7, self.start, self.hub), "")
        self.assertEqual(self.started, [])

    def test_no_read_of_a_pull_request_that_is_not_safety(self):
        job(self.cfg, safety=False)
        self.hub.pulls[7]["files"] = [{"path": "src/a.py"}]
        self.assertEqual(self.push(), "")
        self.assertEqual(self.started, [])

    def test_a_stale_running_read_starts_again_and_a_failed_one_does_not(self):
        job(self.cfg)
        self.push()
        self.assertEqual(self.push(datetime.now().astimezone() + timedelta(minutes=20)), "")
        self.assertIn("started", self.push(datetime.now().astimezone() + timedelta(minutes=41)))
        path = dispatch_safety_read.findings_path(self.cfg, 7, "b" * 40)
        path.write_text(json.dumps({"state": "failed", "head": "b" * 40}), encoding="utf-8")
        self.assertEqual(self.push(datetime.now().astimezone() + timedelta(days=1)), "")
        self.assertEqual(len(self.started), 2)

    def test_an_empty_or_torn_marker_is_taken_once_older_than_the_timeout(self):
        job(self.cfg)
        path = dispatch_safety_read.findings_path(self.cfg, 7, "b" * 40)
        path.parent.mkdir(parents=True)
        for text in ("", '{"pr": 7, "head": "bbb'):
            path.write_text(text, encoding="utf-8")
            self.assertIn("its marker does not parse", self.push(datetime.now().astimezone() + timedelta(minutes=20)))
            self.assertIn("started", self.push(datetime.now().astimezone() + timedelta(minutes=41)))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["state"], "running")
        self.assertEqual(len(self.started), 2)
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])

    def test_a_marker_whose_bytes_are_not_utf8_is_a_torn_one(self):
        job(self.cfg)
        path = dispatch_safety_read.findings_path(self.cfg, 7, "b" * 40)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'{"pr": 7, "head": "\xff\xfe')
        self.assertIn("its marker does not parse", self.push(datetime.now().astimezone() + timedelta(minutes=20)))
        self.assertIn("started", self.push(datetime.now().astimezone() + timedelta(minutes=41)))

    def test_a_marker_that_cannot_be_read_holds_the_read_and_says_why(self):
        job(self.cfg)
        self.push()
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError(13, "Access is denied")):
            line = self.push(datetime.now().astimezone() + timedelta(days=1))
        self.assertIn("its marker cannot be read", line)
        self.assertIn("Access is denied", line)
        self.assertEqual(len(self.started), 1)

    def test_of_two_starters_that_find_a_stale_marker_only_one_takes_it(self):
        job(self.cfg)
        self.push()
        path = dispatch_safety_read.findings_path(self.cfg, 7, "b" * 40)
        lock = path.with_name(f"{path.name}.lock")
        later = datetime.now().astimezone() + timedelta(minutes=41)
        lock.write_text("1", encoding="utf-8")
        before = path.read_text(encoding="utf-8")
        why = dispatch_safety_read.claim(self.cfg, 7, "b" * 40, later)
        self.assertIn("another starter is taking the read over", why)
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        self.assertEqual(self.push(later), "")
        self.assertEqual(len(self.started), 1)
        old = datetime.now().timestamp() - 120
        dispatch_safety_read.os.utime(lock, (old, old))
        self.assertIn("left by a starter that ended", dispatch_safety_read.claim(self.cfg, 7, "b" * 40, later))
        self.assertFalse(lock.exists())
        self.assertIn("started", self.push(later))
        self.assertEqual(len(self.started), 2)
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])

    def test_a_state_folder_with_no_hard_links_still_takes_one_read_per_head(self):
        job(self.cfg)
        with mock.patch.object(dispatch_safety_read.os, "link", side_effect=OSError(1, "Operation not permitted")):
            self.assertIn("started", self.push())
            self.assertEqual(self.push(), "")
        self.assertEqual(len(self.started), 1)
        path = dispatch_safety_read.findings_path(self.cfg, 7, "b" * 40)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["state"], "running")
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])

    def test_a_pr_watch_pass_on_a_job_pull_request_starts_it(self):
        job(self.cfg)
        with mock.patch.object(dispatch, "handle_pull", return_value=0), \
                mock.patch.object(dispatch_event.dispatch_run, "detach", return_value=99) as detach, \
                mock.patch.object(dispatch_safety_read, "Hub", return_value=self.hub):
            line = dispatch_event.settle(mock.Mock(), self.cfg, 7)
        self.assertIn("safety read of bbbbbbb started (pid 99)", line)
        self.assertEqual(detach.call_args[0][1], ["safety-read", "7", "--head", "b" * 40])


class Note(unittest.TestCase):
    def test_fix_refuses_the_draft_until_a_person_deletes_its_draft_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "note.md"
            path.write_text(dispatch_safety_read.MARK + "\nFix C2 at gate.py:3.\n", encoding="utf-8")
            with self.assertRaises(DispatchError):
                dispatch.note_of(None, str(path))
            path.write_text("Fix C2 at gate.py:3.\n", encoding="utf-8")
            self.assertEqual(dispatch.note_of(None, str(path)), "Fix C2 at gate.py:3.")
            with self.assertRaises(DispatchError):
                dispatch.note_of("x", str(path))
        with self.assertRaises(DispatchError):
            dispatch.note_of(dispatch_safety_read.MARK, None)
        with self.assertRaises(DispatchError):
            dispatch.note_of("x" * 3001, None)


class Config(unittest.TestCase):
    def test_the_block_is_checked(self):
        self.assertIsNone(dispatch_config._safety_read(None, "demo"))
        got = dispatch_config._safety_read({"on": True, "model": "opus", "max_cost_usd": 3, "timeout_min": 20}, "demo")
        self.assertEqual(got, SafetyRead(True, "opus", 3.0, 20))
        for bad in ({"on": "yes"}, {"model": "a b"}, {"max_cost_usd": 0}, {"timeout_min": 1.5}, {"extra": 1}):
            with self.assertRaises(DispatchError):
                dispatch_config._safety_read(bad, "demo")


if __name__ == "__main__":
    unittest.main()
