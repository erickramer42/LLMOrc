"""The pre-read of a job pull request: config, a read with a fake client, its record, note, report words, dry run and m68."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import brief_pr  # noqa: E402
from tasks import dispatch, dispatch_config, dispatch_end, dispatch_m68, dispatch_preread, dispatch_run, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError, PreRead  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

HEAD = "b" * 40
RECORD_KEYS = {"model", "pr", "head", "at", "state", "findings", "dropped", "cost", "secs", "note"}


def git_run(head: str = HEAD, diff: str = "diff --git a/src/a.py b/src/a.py\n+x = 1\n"):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if argv[3:] == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(argv, 0, head + "\n", "")
        if argv[3] == "diff":
            return subprocess.CompletedProcess(argv, 0, diff, "")
        return subprocess.CompletedProcess(argv, 1, "", "unknown")
    run.calls = calls
    return run


def answer(findings, cost=0.37, **kw) -> dict:
    return {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": cost,
            "result": json.dumps({"findings": findings}), "modelUsage": {f"m-{name}-5": {} for name in ("fable", "opus", "sonnet")},
            **kw}


class FakeClient:
    def __init__(self, obj):
        self.obj, self.calls = obj, []

    def __call__(self, cmd, prompt, tree, timeout_s):
        self.calls.append((cmd, prompt, tree, timeout_s))
        if isinstance(self.obj, Exception):
            raise self.obj
        return self.obj


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tree = self.root / "trees" / "x"
        (self.tree / "src").mkdir(parents=True)
        (self.tree / "src" / "a.py").write_text("".join(f"line {i}\n" for i in range(1, 21)), encoding="utf-8")
        self.cfg = make_config(self.root, trunk="dev", pre_read=PreRead(model="fable", max_cost_usd=1.5, timeout_min=4))

    def tearDown(self):
        self._tmp.cleanup()

    def job(self, state="draft", **kw) -> dict:
        rec = dispatch_state.new_record("x", "task", "add the thing", "sonnet", "high", False, None)
        rec.update(state=state, pr=7, head=HEAD, worktree=str(self.tree), ended=dispatch_state.stamp(), **kw)
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec


def finding(file="src/a.py", line=3, problem="x is set and never read.", fix="Read x in f or drop it."):
    return {"file": file, "line": line, "problem": problem, "fix": fix}


class ConfigBlock(Base):
    def test_the_block_parses_with_defaults_and_refuses_bad_values(self):
        self.assertEqual(dispatch_config._pre_read({}, "demo"), PreRead(True, "fable", 2.0, 15))
        self.assertEqual(dispatch_config._pre_read({"on": False, "model": "opus", "max_cost_usd": 3}, "demo"),
                         PreRead(False, "opus", 3.0, 15))
        self.assertIsNone(dispatch_config._pre_read(None, "demo"))
        for bad in ({"on": "yes"}, {"model": "Has Spaces"}, {"max_cost_usd": 0}, {"timeout_min": 0}, {"tools": ["Bash"]}, ["fable"]):
            with self.subTest(bad=bad), self.assertRaises(DispatchError):
                dispatch_config._pre_read(bad, "demo")

    def test_the_client_has_only_read_tools_and_the_spend_cap(self):
        cmd = dispatch_preread.argv(self.cfg, self.cfg.pre_read, self.root / "s.json")
        self.assertEqual(cmd[:4], ["agent", "-p", "--model", "fable"])
        allowed = cmd[cmd.index("--allowed-tools") + 1:cmd.index("--disallowed-tools")]
        self.assertEqual(allowed, ["Read", "Glob", "Grep"])
        for tool in ("Bash", "Edit", "Write", "PowerShell", "WebFetch"):
            self.assertIn(tool, cmd[cmd.index("--disallowed-tools"):])
        self.assertEqual(cmd[-4:], ["--max-budget-usd", "1.5", "--settings", str(self.root / "s.json")])
        self.assertIn("dontAsk", cmd)


class Read(Base):
    def test_the_severity_is_asked_only_under_one_list_and_kept_a_blocker_unless_a_concern(self):
        for one_list, asked in ((False, False), (True, True)):
            with self.subTest(one_list=one_list):
                client = FakeClient(answer([{**finding(), "severity": "concern"}, {**finding(line=5), "severity": "odd"}, finding(line=6)]))
                cfg = self.cfg._replace(one_list=one_list)
                got = dispatch_preread.read(cfg, self.job(), 7, HEAD, self.tree, git_run(), client)
                self.assertEqual(["concern", "blocker", "blocker"], [f["severity"] for f in got["findings"]])
                self.assertEqual(asked, '"blocker" when it holds against the code' in client.calls[0][1])
                self.assertEqual(asked, '"fix": "...", "severity": "blocker"}]}' in client.calls[0][1])

    def test_a_dry_run_with_a_fake_client_keeps_findings_that_name_a_real_line(self):
        client = FakeClient(answer([finding(), finding(file="src/none.py"), finding(line=99), finding(fix=""),
                                    finding(file="../outside.py"), finding(line=5, problem="Wrong\n  count.")]))
        got = dispatch_preread.read(self.cfg, self.job(), 7, HEAD, self.tree, git_run(), client)
        self.assertEqual(set(got), RECORD_KEYS)
        self.assertEqual(got["state"], dispatch_preread.FINDINGS)
        self.assertEqual([(f["file"], f["line"]) for f in got["findings"]], [("src/a.py", 3), ("src/a.py", 5)])
        self.assertEqual(got["findings"][1]["problem"], "Wrong count.")
        self.assertEqual((got["dropped"], got["cost"], got["model"], got["pr"], got["head"]), (4, 0.37, "fable", 7, HEAD))
        self.assertIn("4 dropped", got["note"])
        cmd, prompt, tree, timeout_s = client.calls[0]
        self.assertEqual((tree, timeout_s), (self.tree, 240.0))
        for words in ("every changed doc claim against the code", "add the thing", "+x = 1", "at most 10", "Diff against dev"):
            self.assertIn(words, prompt)

    def test_the_client_runs_under_the_settings_that_confine_its_read_tools_to_the_worktree(self):
        client = FakeClient(answer([]))
        dispatch_preread.read(self.cfg, self.job(), 7, HEAD, self.tree, git_run(), client)
        cmd = client.calls[0][0]
        self.assertEqual(cmd[-2], self.cfg.settings_flag)
        settings = Path(cmd[-1])
        self.assertEqual(settings.parent, dispatch_preread.run_dir(self.cfg, 7, HEAD))
        self.assertEqual(settings.parent, self.cfg.state_dir / "pre_reads" / "pr-7" / f"{HEAD[:12]}.run")
        data = json.loads(settings.read_text(encoding="utf-8"))
        groups = data["hooks"]["PreToolUse"]
        self.assertEqual([g["matcher"] for g in groups], ["Read|Glob|Grep"])
        self.assertIn("deny_commands", json.dumps(groups))
        deny = Path(next(iter(data["env"].values())))
        self.assertEqual(deny.parent, settings.parent)
        self.assertTrue(json.loads(deny.read_text(encoding="utf-8"))["rules"])

    def test_a_read_with_no_settings_flag_fails_and_runs_no_client(self):
        client = FakeClient(answer([finding()]))
        got = dispatch_preread.read(self.cfg._replace(settings_flag=""), self.job(), 7, HEAD, self.tree, git_run(), client)
        self.assertEqual((got["state"], client.calls), ("failed", []))
        self.assertIn("settings_flag", got["note"])
        self.assertEqual(set(got), RECORD_KEYS)

    def test_at_most_ten_findings_are_kept(self):
        got = dispatch_preread.read(self.cfg, self.job(), 7, HEAD, self.tree, git_run(),
                                    FakeClient(answer([finding(line=i) for i in range(1, 15)])))
        self.assertEqual(len(got["findings"]), dispatch_preread.MAX_FINDINGS)
        self.assertEqual(got["dropped"], 4)

    def test_a_clean_read_is_one_line(self):
        got = dispatch_preread.read(self.cfg, self.job(), 7, HEAD, self.tree, git_run(),
                                    FakeClient({**answer([]), "result": "```json\n{\"findings\": []}\n```"}))
        self.assertEqual((got["state"], got["note"], got["findings"]), ("clean", f"clean: no finding at {HEAD[:7]}", []))
        self.assertNotIn("\n", got["note"])

    def test_a_moved_tree_is_skipped_with_no_call_and_a_failed_call_keeps_its_cost(self):
        client = FakeClient(answer([finding()]))
        got = dispatch_preread.read(self.cfg, self.job(), 7, HEAD, self.tree, git_run(head="c" * 40), client)
        self.assertEqual((got["state"], client.calls), ("skipped", []))
        got = dispatch_preread.read(self.cfg, self.job(), 7, HEAD, self.tree, git_run(),
                                    FakeClient(answer([], cost=0.9, subtype="error_max_budget_usd", is_error=True)))
        self.assertEqual((got["state"], got["cost"]), ("failed", 0.9))
        got = dispatch_preread.read(self.cfg, self.job(), 7, HEAD, self.tree, git_run(),
                                    FakeClient(subprocess.TimeoutExpired("agent", 240)))
        self.assertEqual(got["state"], "failed")

    def test_the_note_names_each_finding_and_stays_in_the_limit(self):
        text = dispatch_preread.note([finding(), finding(line=5)], "fable", HEAD)
        self.assertIn("1. src/a.py:3: x is set and never read. Fix: Read x in f or drop it.", text)
        self.assertIn("2. src/a.py:5:", text)
        long = dispatch_preread.note([finding(problem="p" * 2000, line=i) for i in range(1, 11)], "fable", HEAD)
        self.assertLessEqual(len(long), brief_pr.NOTE_LIMIT)
        self.assertIn("1. src/a.py:1:", long)


class RoundEnd(Base):
    def test_a_read_is_due_once_per_pull_request_and_only_while_it_is_open(self):
        rec = self.job(state="running")
        client = FakeClient(answer([]))
        got = dispatch_preread.fields(self.cfg, rec, {"state": "draft", "pr": 7, "head": HEAD}, self.tree, git_run(), client)
        self.assertEqual(got["pre_read"]["state"], "clean")
        rec.update(got)
        dispatch_state.write(self.cfg.state_dir, rec)
        nxt = dispatch_state.new_record("x", "fix", "add the thing", "sonnet", "high", False, None, 1)
        nxt.update(pr=7, head=HEAD)
        self.assertEqual(dispatch_preread.fields(self.cfg, nxt, {"state": "draft"}, self.tree, git_run(), client), {})
        other = self.job(state="running", item="y")
        for changes in ({"state": "blocked"}, {"state": "merged"}):
            self.assertEqual(dispatch_preread.fields(self.cfg, other, changes, self.tree, git_run(), client), {})
        off = self.cfg._replace(pre_read=PreRead(on=False))
        self.assertEqual(dispatch_preread.fields(off, other, {"state": "draft"}, self.tree, git_run(), client), {})
        self.assertEqual(len(client.calls), 1)

    def test_the_round_end_reads_an_open_pull_request_and_not_a_merged_one(self):
        client = FakeClient(answer([finding()]))
        changes = {"state": "draft", "pr": 7, "head": HEAD}
        with mock.patch.object(dispatch_preread, "run_client", lambda cfg, *args, **kw: client(*args, **kw)):
            got = dispatch_run._ending(self.cfg, FakeHub(raw_pull(state="MERGED")), self.job(state="running"), dict(changes),
                                       self.tree, git_run())
            self.assertEqual((got["state"], "pre_read" in got, client.calls), ("merged", False, []))
            got = dispatch_run._ending(self.cfg, FakeHub(raw_pull()), self.job(state="running"), dict(changes), self.tree, git_run())
        self.assertEqual((got["state"], got["pre_read"]["state"], len(client.calls)), ("draft", "findings", 1))

    def test_the_report_gives_the_read_and_its_cost(self):
        rec = self.job(pre_read={"state": "findings", "findings": [finding(), finding()], "cost": 0.374})
        lines = dispatch_end.report(rec, self.cfg).splitlines()
        self.assertTrue(lines[4].endswith(", pre-read findings 2 $0.37"), lines[4])
        rec["pre_read"] = {"state": "clean", "findings": [], "cost": 0.2}
        self.assertIn(", pre-read clean $0.20", dispatch_end.report(rec, self.cfg))
        del rec["pre_read"]
        self.assertNotIn("pre-read", dispatch_end.report(rec, self.cfg))

    def test_findings_go_to_the_job_as_one_fix_note_once(self):
        rec = self.job(pre_read={"state": "findings", "findings": [finding()], "model": "fable", "head": HEAD, "cost": 0.3})
        sent = []
        told = []
        said = dispatch_preread.post(self.cfg, rec, lambda text: sent.append(text) or "fix job 1 for #7 started",
                                     lambda key, text: told.append(key))
        self.assertEqual(said, "fix job 1 for #7 started")
        self.assertEqual((len(sent), told), (1, []))
        self.assertIn("src/a.py:3", sent[0])
        kept = dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)["pre_read"]
        self.assertEqual(kept["post"], "fix job 1 for #7 started")
        self.assertIn("posted", kept)
        self.assertIsNone(dispatch_preread.post(self.cfg, {**rec, "pre_read": kept}, sent.append, told.append))
        clean = self.job(item="z", pre_read={"state": "clean", "findings": []})
        self.assertIsNone(dispatch_preread.post(self.cfg, clean, sent.append, told.append))
        self.assertEqual((len(sent), told), (1, []))

    def test_a_safety_job_tells_report_to_and_gets_no_fix_note(self):
        got = {"state": "findings", "findings": [finding()], "model": "fable", "head": HEAD, "cost": 0.3}
        rec = self.job(safety=True, pre_read=dict(got))
        sent, told = [], []
        said = dispatch_preread.post(self.cfg, rec, sent.append, lambda key, text: told.append((key, text)) or "noted")
        self.assertEqual((said, sent), ("noted", []))
        self.assertEqual(len(told), 1)
        self.assertEqual(told[0][0], f"dispatch:x:{rec['round']}:pre-read")
        self.assertIn("x #7 is a safety pull request, so no fix round starts", told[0][1])
        self.assertIn("src/a.py:3", told[0][1])
        kept = dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)["pre_read"]
        self.assertEqual({k: kept[k] for k in got}, got)
        self.assertEqual(kept["post"], "noted")
        self.assertIsNone(dispatch_preread.post(self.cfg, {**rec, "pre_read": kept}, sent.append, told.append))
        self.assertEqual((len(told), sent), (1, []))

    def test_a_refused_fix_is_kept_as_not_posted(self):
        rec = self.job(pre_read={"state": "findings", "findings": [finding()], "model": "fable", "head": HEAD, "cost": 0.3})

        def refuse(text):
            raise DispatchError("#7 has had its extra round")
        self.assertEqual(dispatch_preread.post(self.cfg, rec, refuse, lambda key, text: "noted"),
                         "not posted: #7 has had its extra round")

    def test_a_post_from_a_stale_record_keeps_the_newer_one_on_disk_and_sends_nothing_once_it_merged(self):
        rec = self.job(pre_read={"state": "findings", "findings": [finding()], "model": "fable", "head": HEAD, "cost": 0.3})
        dispatch_state.write(self.cfg.state_dir, dict(rec, state="merged", merged_at="now"))
        sent = []
        self.assertIsNone(dispatch_preread.post(self.cfg, rec, sent.append, lambda key, text: sent.append(key)))
        kept = dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)
        self.assertEqual((sent, kept["state"], kept["merged_at"]), ([], "merged", "now"))

    def test_a_failed_send_is_not_marked_posted_and_the_next_post_sends_it_once(self):
        rec = self.job(pre_read={"state": "findings", "findings": [finding()], "model": "fable", "head": HEAD, "cost": 0.3})

        def refuse(text):
            raise DispatchError("the hub is down")
        self.assertEqual(dispatch_preread.post(self.cfg, rec, refuse, lambda key, text: "noted"), "not posted: the hub is down")
        kept = dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)["pre_read"]
        self.assertEqual(("posted" in kept, "sending" in kept, kept["post"]), (False, False, "not posted: the hub is down"))
        sent = []
        said = dispatch_preread.post(self.cfg, rec, lambda text: sent.append(text) or "fix job 1 for #7 started", print)
        self.assertEqual((said, len(sent)), ("fix job 1 for #7 started", 1))
        self.assertIn("posted", dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)["pre_read"])
        self.assertIsNone(dispatch_preread.post(self.cfg, rec, sent.append, print))
        self.assertEqual(len(sent), 1)

    def test_a_send_another_live_process_has_claimed_is_not_sent_again(self):
        got = {"state": "findings", "findings": [finding()], "model": "fable", "head": HEAD, "cost": 0.3,
               "sending": {"pid": os.getpid(), "at": dispatch_state.stamp()}}
        rec = self.job(pre_read=got)
        sent = []
        self.assertIsNone(dispatch_preread.post(self.cfg, rec, sent.append, print))
        self.assertEqual(sent, [])

    def test_a_record_gone_from_disk_is_not_written_back_or_sent(self):
        rec = self.job(pre_read={"state": "findings", "findings": [finding()], "model": "fable", "head": HEAD, "cost": 0.3})
        path = dispatch_state.record_path(self.cfg.state_dir, rec)
        path.rename(path.with_name("x-was1-1.json"))
        sent = []
        self.assertIsNone(dispatch_preread.post(self.cfg, rec, sent.append, lambda key, text: sent.append(key)))
        self.assertIsNone(dispatch_preread.keep(self.cfg, rec, {"state": "clean", "findings": []}))
        self.assertEqual((sent, path.exists()), ([], False))

    def test_a_fix_note_handle_pull_did_not_keep_is_not_posted(self):
        rec = self.job(pre_read={"state": "findings", "findings": [finding()], "model": "fable", "head": HEAD, "cost": 0.3})

        def pull(cfg, number, say, *args, **kw):
            say(f"#{number}: the note was not kept: its job ended as the note came; run the command again")
            return 1
        with mock.patch.object(dispatch, "handle_pull", side_effect=pull):
            said = dispatch_preread.post(self.cfg, rec, lambda note: dispatch.pre_fix(self.cfg, 7, note), print)
        self.assertTrue(said.startswith("not posted: #7: the note was not kept"), said)
        kept = dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)["pre_read"]
        self.assertEqual(("posted" in kept, kept["post"][:11]), (False, "not posted:"))

    def test_the_note_round_is_the_dispatchers_in_m68(self):
        fix = dispatch_state.new_record("x", "fix", "t", "sonnet", "high", False, None, 1)
        fix.update(owner_note="n", started_by=dispatch_preread.BY)
        self.assertEqual(dispatch_m68.record_steps("x", [fix]), [])
        fix.pop("started_by")
        self.assertEqual(len(dispatch_m68.record_steps("x", [fix])), 1)


class ByHand(Base):
    def test_the_dry_run_prints_the_note_and_writes_and_posts_nothing(self):
        rec = self.job()
        before = dispatch_state.read_all(self.cfg.state_dir)
        out, sent = [], []
        code = dispatch.pre_read(self.cfg, 7, out.append, dry=True, run=git_run(),
                                 client=FakeClient(answer([finding()])), fix=sent.append, tell=lambda key, text: sent.append(key))
        self.assertEqual(code, 0)
        self.assertEqual(out[0], f"#7: pre-read 1 finding(s) at {HEAD[:7]}, for a fix note, $0.37")
        self.assertIn("1. src/a.py:3:", out[1])
        self.assertEqual((sent, dispatch_state.read_all(self.cfg.state_dir)), ([], before))
        self.assertNotIn("pre_read", rec)

    def test_a_real_run_keeps_the_record_and_posts(self):
        self.job()
        out, sent = [], []
        dispatch.pre_read(self.cfg, 7, out.append, run=git_run(), client=FakeClient(answer([finding()])),
                          fix=lambda text: sent.append(text) or "fix job 1 for #7 started", tell=lambda key, text: "noted")
        self.assertEqual(len(sent), 1)
        kept = dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)["pre_read"]
        self.assertEqual(set(kept) - {"posted", "post"}, RECORD_KEYS)
        self.assertEqual(out[-1], "#7: fix job 1 for #7 started")

    def test_a_merge_written_during_the_read_stays_and_no_note_goes_out(self):
        rec = self.job()
        inner = FakeClient(answer([finding()]))

        def client(*args):
            dispatch_state.write(self.cfg.state_dir, dict(rec, state="merged", merged_at="now"))
            return inner(*args)
        sent = []
        dispatch.pre_read(self.cfg, 7, [].append, run=git_run(), client=client, fix=sent.append,
                          tell=lambda key, text: sent.append(key))
        kept = dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)
        self.assertEqual((kept["state"], kept["merged_at"], kept["pre_read"]["state"], sent), ("merged", "now", "findings", []))

    def test_a_requeue_during_the_read_writes_nothing_back(self):
        rec = self.job()
        path = dispatch_state.record_path(self.cfg.state_dir, rec)
        inner = FakeClient(answer([finding()]))

        def client(*args):
            path.rename(path.with_name("x-was1-1.json"))
            return inner(*args)
        out, sent = [], []
        code = dispatch.pre_read(self.cfg, 7, out.append, run=git_run(), client=client, fix=sent.append,
                                 tell=lambda key, text: sent.append(key))
        self.assertEqual((code, sent, path.exists()), (1, [], False))
        self.assertIn("the read is not kept", out[-1])

    def test_a_hand_read_during_a_live_send_sends_once_and_the_newer_read_goes_later(self):
        me, other = os.getpid(), 4242
        old = {"state": "findings", "findings": [finding()], "model": "fable", "head": HEAD, "cost": 0.3, "at": "t0",
               "sending": {"pid": other, "at": "t0"}}
        rec = self.job()
        inner = FakeClient(answer([finding(line=4)]))

        def client(*args):
            dispatch_state.write(self.cfg.state_dir, dict(rec, pre_read=old))
            return inner(*args)
        sent = []
        with mock.patch.object(dispatch_state, "alive_pid", side_effect=lambda pid: pid in (me, other)):
            dispatch.pre_read(self.cfg, 7, [].append, run=git_run(), client=client, fix=sent.append,
                              tell=lambda key, text: sent.append(key))
            self.assertEqual(sent, [])
            kept = dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)["pre_read"]
            self.assertEqual((kept["sending"]["pid"], kept["findings"][0]["line"]), (other, 4))
            with mock.patch.object(dispatch_preread.os, "getpid", return_value=other):
                dispatch_preread._settle(self.cfg, dict(rec), old, "fix job 1 for #7 started", True)
            kept = dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)["pre_read"]
            self.assertEqual(({"posted", "post", "sending"} & set(kept), kept["findings"][0]["line"]), (set(), 4))
            out = []
            code = dispatch.pre_read(self.cfg, 7, out.append, client=FakeClient(ValueError("no new read")),
                                     fix=lambda text: sent.append(text) or "fix job 2 for #7 started", tell=print)
        self.assertEqual((code, len(sent)), (0, 1))
        self.assertIn("src/a.py:4", sent[0])
        self.assertIn("sent again, no new read: fix job 2 for #7 started", out[-1])
        self.assertIn("posted", dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)["pre_read"])

    def test_no_block_or_no_round_refuses(self):
        with self.assertRaises(DispatchError):
            dispatch.pre_read(self.cfg._replace(pre_read=None), 7, print)
        out = []
        self.assertEqual(dispatch.pre_read(self.cfg, 8, out.append), 1)


if __name__ == "__main__":
    unittest.main()
