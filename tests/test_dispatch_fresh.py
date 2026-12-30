"""A job past a configured turn count or context size hands over to a fresh round: told once, ended on a `RESUME:` line that carries the whole state, continued by the dispatcher at once as a round that is no fix round, and bounded per item."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin.hooks import deny_rules  # noqa: E402
from tasks import (  # noqa: E402
    dispatch_budget,
    dispatch_config,
    dispatch_job,
    dispatch_pause,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
)
from tasks.dispatch_config import Fresh  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, assistant, completed, make_config, raw_pull, result  # noqa: E402
from tests.test_dispatch_owns import Base, job  # noqa: E402

HEAD = "a" * 40
THREE_TURNS = Fresh(turns=3)
LEFT = "done: the parser; left: the docs; open: PR 7 waits on CI"
TOLD = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "c1", "is_error": True,
                                                 "content": "denied: " + dispatch_pause.FRESH_TOLD}]}}


def turn(msg_id, context=0, parent=None):
    """An assistant event whose usage reads `context` tokens (a third each of input, cache creation and cache read, the rest to the last)."""
    event = assistant(msg_id, 5)
    third = context // 3
    event["message"]["usage"].update(input_tokens=third, cache_creation_input_tokens=third, cache_read_input_tokens=context - 2 * third)
    return {**event, "parent_tool_use_id": parent} if parent else event


def ended(text):
    return {**result(), "result": text}


class FreshMonitor(Base):
    def test_the_monitor_names_fresh_once_at_the_turn_count_or_the_context_size_of_the_jobs_own_turns(self):
        cases = [
            ("the turn count", Fresh(turns=3), [turn("a"), turn("b"), turn("c")], "fresh"),
            ("one turn short", Fresh(turns=3), [turn("a"), turn("b")], None),
            ("a message streamed in parts is one turn", Fresh(turns=2), [turn("a"), turn("a"), turn("a")], None),
            ("a helper's turns are not the job's", Fresh(turns=3), [turn("a"), turn("b"), turn("h1", parent="t"), turn("h2", parent="t")], None),
            ("the context size", Fresh(context_tokens=900), [turn("a", 900)], "fresh"),
            ("one token short", Fresh(context_tokens=900), [turn("a", 899)], None),
            ("the last message is the context", Fresh(context_tokens=900), [turn("a", 1200), turn("b", 300)], None),
            ("a helper's context is not the job's", Fresh(context_tokens=900), [turn("a", 100), turn("h", 5000, parent="t")], None),
            ("either trigger", Fresh(turns=50, context_tokens=900), [turn("a", 1000)], "fresh"),
            ("the key absent", None, [turn("a", 10 ** 6)] * 1 + [turn(f"m{i}") for i in range(500)], None),
        ]
        for name, fresh, events, want in cases:
            with self.subTest(name):
                m = dispatch_budget.Monitor({}, 0.0, fresh=fresh)
                for event in events:
                    m.feed(event, 0.0)
                self.assertEqual((m.pause_due(0.0), m.pause_due(0.0)), (want, None))

    def test_a_budget_telling_comes_before_the_fresh_one_when_both_are_due(self):
        m = dispatch_budget.Monitor({"max_tokens": 100.0}, 0.0, fresh=Fresh(turns=1))
        m.feed(assistant("a", 95), 0.0)
        self.assertEqual((m.pause_due(0.0), m.pause_due(0.0)), ("tokens", None))

    def test_a_job_told_fresh_that_goes_on_is_still_told_its_budget_once_and_the_pause_arms_again_for_it(self):
        m = dispatch_budget.Monitor({"max_wall_min": 10.0}, 0.0, fresh=Fresh(turns=1))
        m.feed(turn("a"), 0.0)
        self.assertEqual([m.pause_due(60.0), m.pause_due(61.0), m.pause_due(9 * 60.0), m.pause_due(9 * 60.0 + 1)],
                         ["fresh", None, "wall", None])
        deny = self.root / "d" / "deny.json"
        pause = dispatch_pause.Pause(make_config(self.root), job(), deny)
        call = assistant("m1", 1, tool="Bash", args={"command": "make"}, call_id="c1")
        refusal = lambda text: {"type": "user", "message": {"content": [{  # noqa: E731
            "type": "tool_result", "tool_use_id": "c1", "is_error": True, "content": "denied: " + text}]}}
        pause.feed(call)
        pause.arm("fresh")
        pause.feed(refusal(dispatch_pause.FRESH_TOLD))
        self.assertEqual((pause.told, pause.armed), ("fresh", False))
        pause.arm("wall")
        (rule,) = [r for r in deny_rules.load_rules(deny) if r.id == dispatch_pause.RULE]
        self.assertEqual((pause.armed, rule.message), (True, dispatch_pause.TOLD.format(kind="wall")))
        pause.feed(refusal(rule.message))
        pause.arm("tokens")
        self.assertEqual((pause.told, pause.armed), ("wall", False))


class FreshConfig(Base):
    def test_the_config_takes_fresh_context_and_an_absent_key_is_off(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        good = [({}, None), ({"fresh_context": {"turns": 100}}, Fresh(100, 0, 3)),
                ({"fresh_context": {"context_tokens": 150000, "max": 2}}, Fresh(0, 150000, 2)),
                ({"fresh_context": {"turns": 100, "context_tokens": 150000}}, Fresh(100, 150000, 3))]
        for extra, want in good:
            with self.subTest(extra=extra):
                self.assertEqual(dispatch_config.parse({**base, **extra}, proj, self.root, self.root).fresh_context, want)
        for bad in (True, 100, "100", {}, {"max": 2}, {"turns": 0}, {"turns": -1}, {"turns": 1.5}, {"turns": True}, {"turns": 5, "max": 0},
                    {"turns": 5, "what": 1}):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.fresh_context takes"):
                dispatch_config.parse({**base, "fresh_context": bad}, proj, self.root, self.root)

    def test_an_item_gets_at_most_max_handovers_and_a_report_job_none(self):
        cfg = make_config(self.root, fresh_context=Fresh(turns=5, max=2))
        handed = lambda n, **kw: job(round=n, state="stopped", stop="fresh", paused=True, **kw)  # noqa: E731
        cases = [
            ("none yet", job(), [job()], True),
            ("one of two", job(round=2), [handed(1)], True),
            ("two of two", job(round=3), [handed(1), handed(2)], False),
            ("a round that was only told is no handover", job(round=3), [handed(1), job(round=2, state="draft", stop="fresh")], True),
            ("another item's handovers", job(round=3), [{**handed(1), "item": "y"}, {**handed(2), "item": "y"}], True),
            ("a report job", job(report=True), [], False),
            ("a safety job with a pull request, which is not continued", job(kind="fix", pr=7, safety=True), [], False),
            ("an adopted pull request", job(kind="fix", pr=7, adopted=[HEAD]), [], False),
            ("a safety job with no pull request yet", job(safety=True), [], True),
            ("a non-safety job with a pull request", job(kind="fix", pr=7), [], True),
        ]
        for name, rec, records, on in cases:
            with self.subTest(name):
                self.assertEqual(dispatch_pause.fresh_for(cfg, rec, records) is not None, on)
        self.assertIsNone(dispatch_pause.fresh_for(make_config(self.root), job(), []))


class FreshRound(Base):
    def run_job(self, events, budgets=(), fresh=THREE_TURNS):
        self.cfg = make_config(self.root, state_dir=self.root / f"state{len(self.said)}", budgets=budgets, fresh_context=fresh)
        self.said.append("run")
        self.cfg.repo.mkdir(parents=True, exist_ok=True)

        def git(args, **kw):
            if "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            return completed(HEAD + "\n" if "rev-parse" in args else "")
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"):
            return dispatch_run.run_job(self.cfg, None, job(state="running"), FakeHub(), self.notify, run=git,
                                        popen=lambda *a, **k: FakeClient(events), fill=lambda: None)

    def test_the_telling_asks_for_the_whole_state_and_a_told_job_that_ends_on_it_hands_over_with_the_line_whole(self):
        long = "done: " + "x" * 1400
        cases = [("a fresh handover keeps up to 2000 characters", "fresh", (), long, len(long)),
                 ("a wall or token pause keeps 600", "tokens", (("max_tokens", 100.0),), long, dispatch_pause.LEFT_CAP)]
        for name, kind, budgets, text, size in cases:
            with self.subTest(name):
                near = assistant("m1", 80 if kind == "tokens" else 1, tool="Bash", args={"command": "make"}, call_id="c1")
                told = {**TOLD, "message": {"content": [{**TOLD["message"]["content"][0], "content": "denied: " + (
                    dispatch_pause.FRESH_TOLD if kind == "fresh" else dispatch_pause.TOLD.format(kind=kind))}]}}
                out = self.run_job([near, turn("m2"), turn("m3"), told, assistant("m4", 3), ended(f"committed a\nRESUME: {text}")], budgets)
                self.assertEqual((out["state"], out["stop"], out["paused"], len(out["resume_note"]), out["head"]),
                                 ("stopped", kind, True, size, HEAD))
        self.assertTrue(out["note"].startswith("paused near"))
        deny = self.root / "d" / "deny.json"
        dispatch_pause.Pause(self.cfg, job(), deny).arm("fresh")
        (rule,) = [r for r in deny_rules.load_rules(deny) if r.id == dispatch_pause.RULE]
        for word in ("RESUME:", "done", "left", "open", "2000", "Drop none", dispatch_pause.PAUSE_MARK):
            self.assertIn(word, rule.message)

    def test_a_resume_line_followed_by_more_lines_still_hands_over_and_the_line_is_read_wherever_it_stands(self):
        near = assistant("m1", 1, tool="Bash", args={"command": "make"}, call_id="c1")
        told = {**TOLD, "message": {"content": [{**TOLD["message"]["content"][0], "content": "denied: " + dispatch_pause.FRESH_TOLD}]}}
        report = "Reported to llmorc: dispatch/x@" + "a" * 40 + "."
        cases = [("the last line", f"committed a\nRESUME: {LEFT}", LEFT),
                 ("a report line after it", f"committed a\nRESUME: {LEFT}\n{report}", LEFT),
                 ("a blank line and a report after it", f"committed a\nRESUME: {LEFT}\n\n{report}\n", LEFT),
                 ("the last of two", f"RESUME: first\nthen more\nRESUME: {LEFT}\n{report}", LEFT),
                 ("a mention of the line in prose is no line", f"I will end on a `RESUME:` line\nRESUME: {LEFT}\n{report}", LEFT)]
        for name, text, want in cases:
            with self.subTest(name):
                out = self.run_job([near, turn("m2"), turn("m3"), told, assistant("m4", 3), ended(text)])
                self.assertEqual((out["state"], out["stop"], out["paused"], out["resume_note"]), ("stopped", "fresh", True, want))
        with self.subTest("no RESUME: line"):
            out = self.run_job([near, turn("m2"), turn("m3"), told, assistant("m4", 3), ended(f"I will end on a `RESUME:` line\n{report}")])
            self.assertEqual((out["state"], out.get("resume_note")), ("blocked", None))

    def test_a_job_with_no_key_or_no_handover_left_is_never_told_and_a_finished_one_ends_as_any_other(self):
        near = assistant("m1", 1, tool="Bash", args={"command": "make"}, call_id="c1")
        for name, fresh, events in (("no key", None, [near, turn("m2"), turn("m3"), turn("m4"), ended("opened the draft")]),
                                    ("under the count", Fresh(turns=9), [near, turn("m2"), ended("opened the draft")]),
                                    ("told, and it finished the task", Fresh(turns=3), [near, turn("m2"), turn("m3"), TOLD, ended("opened the draft")])):
            with self.subTest(name):
                out = self.run_job(events, fresh=fresh)
                self.assertEqual((out["state"], out.get("resume_note")), ("blocked", None))


class FreshContinue(Base):
    def fix_rounds(self, last_stop):
        """Rounds 1 to 3 of a lineage at the default round cap of 3, the last stopped on `last_stop`, its worktree kept."""
        rounds = [job(kind="fix", round=n, state="draft", pr=7, head=HEAD) for n in (1, 2)]
        return [*rounds, job(kind="fix", round=3, state="stopped", stop=last_stop, pr=7, head=HEAD, paused=True, resume_note=LEFT,
                             worktree=str(self.tree))]

    def test_a_handover_is_continued_at_once_as_a_round_past_the_cap_that_is_no_fix_round_while_a_wall_stop_there_is_blocked(self):
        for stop, started, state in (("fresh", 1, "running"), ("wall", 0, "blocked")):
            with self.subTest(stop):
                self.cfg = make_config(self.root, state_dir=self.root / stop)
                self.popen.reset_mock()
                recs = self.retry(self.fix_rounds(stop), FakeHub(raw_pull(armed=True)))
                self.assertEqual((recs[-1]["state"], self.popen.call_count), (state, started))
                if started:
                    new = recs[-1]
                    self.assertEqual((new["kind"], new["round"], new["retry"], new["continued"], new["pr"], new["resume_note"]),
                                     ("fix", 4, "reuse", "fresh", 7, LEFT))
                    self.assertEqual((dispatch_state.fix_rounds_run(recs, "x"), len(recs)), (3, 4))

    def test_a_task_handover_is_continued_in_its_worktree_and_does_not_spend_the_items_one_wall_continuation(self):
        first = job(round=0, state="stopped", stop="fresh", paused=True, resume_note=LEFT, head=HEAD, worktree=str(self.tree))
        second = job(round=1, state="stopped", stop="fresh", paused=True, continued="fresh", resume_note=LEFT, head=HEAD, worktree=str(self.tree))
        walled = job(round=2, state="stopped", stop="wall", continued="fresh", head=HEAD, worktree=str(self.tree))
        wall_spent = job(round=3, state="stopped", stop="wall", continued="wall", head=HEAD, worktree=str(self.tree))
        cases = [("a first handover", [first], [first]), ("a second handover", [first, second], [second]),
                 ("a wall stop after a handover keeps its one continuation", [first, second, walled], [walled]),
                 ("a wall stop after the wall continuation is spent", [first, second, walled, wall_spent], [])]
        for name, records, due in cases:
            with self.subTest(name):
                self.assertEqual(dispatch_retry.paused(records), due)

    def test_a_task_handover_is_continued_with_no_commit_and_past_a_moved_trunk_while_a_wall_stop_is_held_for_either(self):
        def git(ahead, moved):
            def run(cmd, **kw):
                if "rev-list" in cmd:
                    return completed(f"{ahead}\n")
                if "diff" in cmd:
                    return completed("src/a.py\n")
                return completed("abc1234\n" if "log" in cmd and moved else "")
            return run
        cases = [("a handover, no commit", "fresh", 0, False, "running", 1), ("a handover, the trunk moved", "fresh", 2, True, "running", 1),
                 ("a wall stop, no commit", "wall", 0, False, "stopped", 0), ("a wall stop, the trunk moved", "wall", 2, True, "unfinished", 0)]
        for name, stop, ahead, moved, state, started in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-").replace(",", ""))
                self.popen.reset_mock()
                rec = job(round=0, state="stopped", stop=stop, paused=True, resume_note=LEFT, head=HEAD, worktree=str(self.tree))
                self.keep(rec)
                dispatch_retry.retry_all(self.cfg, FakeHub(), [rec], self.notify, self.said.append, self.popen, git(ahead, moved),
                                         lambda: 64.0, lambda cfg: None)
                recs = self.disk()
                self.assertEqual((recs[0]["state"] if not started else recs[-1]["state"], self.popen.call_count), (state, started))
                if started:
                    self.assertEqual((len(recs), recs[-1]["continued"], recs[-1].get("trunk_moved")), (2, "fresh", None))

    def test_the_continued_round_is_told_it_starts_fresh_and_to_carry_each_open_piece(self):
        note = dispatch_job.continued_note(job(continued="fresh", resume_note=LEFT))
        self.assertEqual(note, dispatch_job.FRESH_ROUND + " " + dispatch_job.LEFT.format(left=LEFT))
        self.assertNotIn("one continued round", note)


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
