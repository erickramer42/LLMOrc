"""agent_tools task-tokens: per-task tokens read from lane session transcripts, from small fixture transcripts."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import task_tokens  # noqa: E402
from tests.test_agent_lanes import call  # noqa: E402

LEAD = "uds:\\\\.\\pipe\\LOCAL\\lead-one"
OPENER = "^You are (lane\\d+)\\b"


def peer(ts: str, body: str, sender: str = LEAD) -> dict:
    return {"type": "user", "timestamp": ts, "origin": {"kind": "peer", "from": sender, "name": "lead", "body": body},
            "message": {"role": "user", "content": f"Forwarded:\n<cross-session-message>\n{body}"}}


def turn(ts: str, mid: str, usage: tuple, blocks: list | None = None, effort: str = "high") -> list[dict]:
    inp, write, read, out = usage
    use = {"input_tokens": inp, "cache_creation_input_tokens": write, "cache_read_input_tokens": read, "output_tokens": out}
    rows = []
    for block in blocks or [{"type": "text", "text": "x"}]:
        rows.append({"type": "assistant", "timestamp": ts, "effort": effort,
                     "message": {"id": mid, "model": "m-1", "usage": use, "content": [block]}})
    return rows


def report(to: str = "lead") -> dict:
    return {"type": "tool_use", "id": "r", "name": "SendMessage", "input": {"to": to, "message": "done"}}


def bash(command: str, tid: str = "b1") -> dict:
    return {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": command}}


def result(tid: str, text: str = "ok", error: bool = False) -> dict:
    return {"type": "user", "timestamp": "2026-12-01T10:00:00Z",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": text,
                                                     "is_error": error}]}}


class TokensCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.config = self.dir / "cfg.json"
        self.config.write_text(json.dumps({"transcripts": [str(self.dir / "t")], "opener": OPENER,
                                           "coordinator": "lead"}), encoding="utf-8")
        (self.dir / "t").mkdir()

    def put(self, name: str, rows: list[dict]) -> None:
        text = "\n".join(json.dumps(r) for r in rows) + "\n"
        (self.dir / "t" / f"{name}.jsonl").write_text(text, encoding="utf-8")

    def run_json(self, *extra: str) -> dict:
        status, out, err = call("task-tokens", "--config", str(self.config), "--json", *extra)
        self.assertEqual((status, err), (0, ""))
        return json.loads(out)


class CountingCase(TokensCase):
    def lane_session(self, sender: str = LEAD, to: str = "lead") -> list[dict]:
        return [{"type": "agent-name", "agentName": "lane2"},
                peer("2026-12-01T10:00:00Z", "You are lane2. Do the task.", sender),
                *turn("2026-12-01T10:00:05Z", "m1", (2, 100, 1000, 10)),
                *turn("2026-12-01T10:01:00Z", "m2", (3, 50, 2000, 20), [{"type": "text", "text": "a"}, report(to)]),
                *turn("2026-12-01T10:05:00Z", "m3", (9, 9, 9, 9))]

    def test_a_task_sums_its_turns_once_up_to_the_last_report_and_weights_the_cache(self):
        self.put("s1", self.lane_session())
        data = self.run_json()
        (row,) = data["tasks"]
        self.assertEqual((row["lane"], row["counted"], row["turns"]), ("lane2", True, 2))
        self.assertEqual((row["input"], row["cache_write"], row["cache_read"], row["output"]), (5, 150, 3000, 30))
        self.assertEqual(row["tokens"], 3185)
        self.assertEqual(row["weighted"], round(5 + 150 * 1.25 + 3000 * 0.1 + 30))
        self.assertEqual((row["base"], row["wall_s"], row["effort"], row["model"]), (1102, 60, "high", "m-1"))
        self.assertEqual(data["summary"]["base_median"]["lane"], 1102)

    def test_a_task_with_no_report_is_listed_and_left_out_of_the_medians(self):
        self.put("s1", self.lane_session())
        self.put("s2", [peer("2026-12-01T11:00:00Z", "You are lane3."), *turn("2026-12-01T11:00:05Z", "n1", (1, 1, 1, 1))])
        data = self.run_json()
        self.assertEqual([(r["lane"], r["counted"]) for r in data["tasks"]], [("lane2", True), ("lane3", False)])
        self.assertEqual((data["summary"]["counted"], data["summary"]["cut"], data["summary"]["median"]["tokens"]), (1, 1, 3185))

    def test_a_report_to_the_address_the_start_message_came_from_ends_the_task(self):
        self.put("s1", self.lane_session(sender="uds:new-lead", to="uds:new-lead"))
        self.assertEqual(self.run_json()["tasks"][0]["turns"], 2)

    def test_two_start_messages_in_one_session_make_two_tasks_and_only_the_first_has_a_base(self):
        rows = self.lane_session() + [peer("2026-12-01T12:00:00Z", "You are lane2. Next."),
                                      *turn("2026-12-01T12:00:05Z", "m4", (1, 1, 1, 1), [report()])]
        self.put("s1", rows)
        tasks = self.run_json()["tasks"]
        self.assertEqual([(t["counted"], t["base"]) for t in tasks], [(True, 1102), (True, None)])

    def test_a_message_that_only_starts_like_the_opener_or_a_subagent_row_does_not_count(self):
        rows = [peer("2026-12-01T10:00:00Z", "You are right, thanks"), *turn("2026-12-01T10:00:05Z", "m1", (1, 1, 1, 1))]
        rows.append({**turn("2026-12-01T10:00:06Z", "m9", (5, 5, 5, 5))[0], "isSidechain": True})
        self.put("s1", rows)
        self.assertEqual(self.run_json()["tasks"], [])

    def test_a_start_message_typed_or_wrapped_without_an_origin_still_opens_a_task(self):
        rows = self.lane_session()
        del rows[1]["origin"]
        typed = {"type": "user", "timestamp": "2026-12-01T09:00:00Z", "message": {"role": "user", "content": "You are lane5. Go."}}
        self.put("s1", [typed, *turn("2026-12-01T09:00:05Z", "t1", (1, 1, 1, 1), [report()])])
        self.put("s2", rows)
        self.assertEqual(sorted(t["lane"] for t in self.run_json()["tasks"]), ["lane2", "lane5"])

    def test_the_coordinator_session_is_counted_by_its_agent_name(self):
        self.put("lead", [{"type": "agent-name", "agentName": "lead"}, *turn("2026-12-01T09:00:00Z", "c1", (1, 20, 300, 4))])
        self.put("s1", self.lane_session())
        self.assertEqual(self.run_json()["summary"]["base_median"], {"lane": 1102, "coordinator": 321})


class WindowCase(TokensCase):
    def test_since_lane_and_first_pick_the_tasks(self):
        for i, (lane, day) in enumerate((("lane2", "01"), ("lane3", "02"), ("lane2", "03"))):
            self.put(f"s{i}", [peer(f"2026-12-{day}T18:00:00Z", f"You are {lane}."),
                               *turn(f"2026-12-{day}T18:00:05Z", f"m{i}", (1, 1, 1, 1), [report()])])

        def names(*extra: str) -> list[str]:
            return [r["lane"] + r["start"][8:10] for r in self.run_json(*extra)["tasks"]]

        self.assertEqual(names(), ["lane201", "lane302", "lane203"])
        self.assertEqual(names("--lane", "lane2"), ["lane201", "lane203"])
        self.assertEqual(names("--since", "2026-12-03"), ["lane203"])
        self.assertEqual(names("--first", "2"), ["lane201", "lane302"])
        self.assertEqual(names("--ended-since", "2026-12-02", "--until", "2026-12-02 23:59"), ["lane302"])


class QualityCase(TokensCase):
    def task(self, commands: list[tuple[str, bool]]) -> task_tokens.Task:
        task = task_tokens.Task("lane2", "s", "2026-12-01T10:00:00Z", report_turn=5)
        task.commands = [{"command": c, "failed": f, "turn": 1} for c, f in commands]
        return task

    def test_pushes_count_successes_and_name_their_branches(self):
        task = self.task([("git worktree add ../w -b feat/x origin/dev", False), ("cd ../w && git push -u origin feat/x", False),
                          ("git push origin HEAD:refs/heads/feat/y", False), ("git push", True), ("git push --dry-run origin z", False),
                          ("echo pushed", False)])
        self.assertEqual(task_tokens.pushes(task), (2, ["feat/x", "feat/y"]))

    def test_red_runs_are_the_failed_runs_of_the_branch_since_the_task_began(self):
        task = self.task([("git push -u origin feat/x", False)])

        def runs(repo: str, branch: str) -> list[dict]:
            return [{"conclusion": "failure", "createdAt": "2026-12-01T10:30:00Z"},
                    {"conclusion": "failure", "createdAt": "2026-11-30T10:30:00Z"},
                    {"conclusion": "success", "createdAt": "2026-12-01T11:00:00Z"}]

        self.assertEqual(task_tokens.quality(task, "o/r", runs), {"pushes": 1, "branches": ["feat/x"], "red_runs": 1})
        self.assertIsNone(task_tokens.quality(task, None, runs)["red_runs"])


    def test_a_transcript_gives_its_bash_pushes_and_drops_the_rejected_and_the_errored(self):
        ts = "2026-12-01T10:00:%02dZ"
        calls = ((bash("git worktree add ../w -b feat/x origin/dev", "b1"), result("b1")),
                 (bash("cd ../w && git push -u origin feat/x", "b2"), result("b2", "To o/r\n   a..b  feat/x -> feat/x")),
                 (bash("git push origin feat/y", "b3"), result("b3", "! [rejected] feat/y (non-fast-forward)")),
                 (bash("git push origin feat/z", "b4"), result("b4", "denied", error=True)),
                 (bash("git push origin feat/w", "b5"), result("b5", "error: failed to push some refs")))
        rows = [peer(ts % 0, "You are lane2. Do the task.")]
        for i, (call_, answer) in enumerate(calls):
            rows += [*turn(ts % (i * 2 + 1), f"m{i}", (1, 1, 1, 1), [call_]), answer]
        rows += turn(ts % 30, "mr", (1, 1, 1, 1), [report()])
        self.put("s1", rows)
        (row,) = self.run_json("--quality")["tasks"]
        self.assertEqual((row["pushes"], row["branches"]), (1, ["feat/x"]))


class ConfigCase(TokensCase):
    def test_a_config_that_cannot_work_names_the_fix(self):
        for cfg, words in (({"opener": OPENER, "coordinator": "lead"}, "transcripts"),
                           ({"transcripts": ["x"], "opener": "^You are lane", "coordinator": "lead"}, "one group"),
                           ({"transcripts": ["x"], "opener": OPENER}, "coordinator"),
                           ({"transcripts": ["x"], "opener": "(", "coordinator": "lead"}, "regular expression")):
            self.config.write_text(json.dumps(cfg), encoding="utf-8")
            status, _, err = call("task-tokens", "--config", str(self.config))
            self.assertEqual(status, 2)
            self.assertIn(words, err)

    def test_a_bad_time_is_refused(self):
        status, _, err = call("task-tokens", "--config", str(self.config), "--since", "yesterday")
        self.assertEqual(status, 2)
        self.assertIn("YYYY-MM-DD", err)


if __name__ == "__main__":
    unittest.main()
