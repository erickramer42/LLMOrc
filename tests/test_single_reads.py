"""The single_reads hook: a hint, after four turns in a row that each made one search or read call, for a job armed by dispatch.multi_read."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin.hooks import single_reads  # noqa: E402
from tasks import job_guard  # noqa: E402
from tests.coord_support import CoordCase, run_hook  # noqa: E402

READ = ("Read", {"file_path": "a.py"})
GREP = ("Grep", {"pattern": "x"})
EDIT = ("Edit", {"file_path": "a.py"})


def shell(command):
    return ("Bash", {"command": command})


def row(message_id, call=None, sidechain=False):
    content = [{"type": "text", "text": "hm"}] if call is None else [{"type": "tool_use", "name": call[0], "input": call[1]}]
    return {"type": "assistant", "isSidechain": sidechain, "uuid": f"u-{message_id}-{id(call)}",
            "message": {"id": message_id, "content": content}}


class Hook(CoordCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.transcript = self.tmp / "t.jsonl"
        self.env = mock.patch.dict(os.environ, {job_guard.MULTI_READ_ENV: "1"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def write(self, *turns):
        """One row per tool call, a turn's calls sharing a message id; a bare string is a turn with only text."""
        rows = []
        for n, turn in enumerate(turns):
            calls = [None] if turn is None else turn if isinstance(turn, list) else [turn]
            rows += [row(f"m{n}", c) for c in calls]
        self.transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    def call(self, session="s1"):
        data = {"tool_name": "Read", "session_id": session, "transcript_path": str(self.transcript)}
        code, out, err = run_hook(single_reads, self.argv(), data, folder=self.tmp)
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    def test_four_turns_of_one_search_or_read_call_each_name_the_command_and_three_do_not(self):
        cases = (("four reads", [READ] * 4, 4), ("three reads", [READ] * 3, 0), ("six mixed", [READ, GREP, READ, GREP, READ, READ], 6),
                 ("an edit ends the run", [READ] * 3 + [EDIT] + [READ] * 3, 0),
                 ("an edit before the four", [EDIT] + [READ] * 4, 4),
                 ("a turn of two calls ends it", [READ] * 3 + [[READ, GREP]] + [READ] * 3, 0),
                 ("two calls before the four", [[READ, GREP]] + [READ] * 4, 4),
                 ("a text turn ends it", [READ] * 3 + [None] + [READ] * 2, 0),
                 ("shell searches and reads", [shell("grep -rn foo src"), shell("cat a.py | head -20"), shell("sed -n 1,5p a.py"),
                                               shell("python /x/agent_tools where foo")], 4),
                 ("a shell command that does more", [READ] * 3 + [shell("grep foo a.py && rm a.py")], 0),
                 ("a test run", [READ] * 3 + [shell("python -m unittest")], 0),
                 ("sed without -n edits", [READ] * 3 + [shell("sed s/a/b/ a.py")], 0),
                 ("a read whose errors go to the null device or its output", [READ] * 3 + [shell("grep -rn foo src 2>/dev/null"),
                                                                              shell("find . -name '*.py' 2>&1 | head")], 5))
        writes = ("find . -delete", "find . -name '*.pyc' -exec rm {} ;", "find . -execdir rm {} +", "find . -ok rm {} ;",
                  "find . -fprint out", "cat a.py > b.py", "cat a.py>b.py", "grep x a.py > out", "grep x a.py >> out",
                  "ls &> out", "sed -n 1,5p -i a.py", "sed -n -i.bak 1,5p a.py", "sed -n --in-place 1,5p a.py",
                  "sed -n --in-place=.bak 1,5p a.py", "sed -n -si 1,5p a.py")
        cases += tuple((f"{c} writes or deletes", [READ] * 3 + [shell(c)], 0) for c in writes)
        for n, (label, turns, count) in enumerate(cases):
            with self.subTest(label):
                self.write(*turns)
                line = self.call(session=f"case{n}")
                self.assertEqual(line != "", count > 0, line)
                if count:
                    self.assertTrue(line.startswith(f"single_reads: the last {count} turns each made one search or read call; "), line)
                    self.assertIn('agent_tools" where --grep <regex> --grep <regex> --read <path>:<first>-<last>', line)
                    self.assertIn("nothing is refused", line)

    def test_a_helpers_rows_are_not_the_jobs_turns(self):
        rows = [row("m0", READ), row("m1", READ), row("h1", EDIT, sidechain=True), row("m2", READ), row("m3", READ)]
        self.transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        self.assertIn("the last 4 turns", self.call())

    def test_a_run_is_told_once_and_a_new_run_after_a_break_is_told_again(self):
        self.write(*[READ] * 4)
        self.assertNotEqual(self.call(), "")
        self.write(*[READ] * 5)
        self.assertEqual(self.call(), "")
        self.write(*[READ] * 5, EDIT, *[READ] * 4)
        self.assertIn("the last 4 turns", self.call())
        self.assertEqual(self.call(), "")
        self.write(*[READ] * 4)
        self.assertNotEqual(self.call(session="another"), "")

    def test_a_job_that_is_not_armed_or_has_no_transcript_gets_nothing(self):
        self.write(*[READ] * 5)
        with mock.patch.dict(os.environ, {job_guard.MULTI_READ_ENV: ""}):
            self.assertEqual(self.call(), "")
        self.transcript.unlink()
        self.assertEqual(self.call(), "")
        data = {"tool_name": "Read", "session_id": "s"}
        self.assertEqual(run_hook(single_reads, self.argv(), data, folder=self.tmp), (0, "", ""))

    def test_a_mark_that_cannot_be_written_stays_quiet_and_never_refuses(self):
        self.write(*[READ] * 4)
        blocked = self.tmp / "file"
        blocked.write_text("x", encoding="utf-8")
        data = {"tool_name": "Read", "session_id": "s", "transcript_path": str(self.transcript)}
        self.assertEqual(run_hook(single_reads, self.argv(), data, folder=blocked), (0, "", ""))

    def test_the_jobs_post_hook_process_carries_the_hint_with_the_other_post_hooks(self):
        self.write(*[READ] * 4)
        data = {"tool_name": "Read", "session_id": "s1", "transcript_path": str(self.transcript), "tool_input": {}, "cwd": str(self.tmp)}
        env = {**os.environ, "HOME": str(self.tmp), "USERPROFILE": str(self.tmp), "TEMP": str(self.tmp), "TMP": str(self.tmp),
               "TMPDIR": str(self.tmp)}
        for armed in (True, False):
            with self.subTest(armed=armed):
                env.pop(job_guard.MULTI_READ_ENV, None)
                if armed:
                    env[job_guard.MULTI_READ_ENV] = "1"
                done = subprocess.run([sys.executable, "-I", str(REPO_ROOT / "plugin" / "hooks" / "job_hook.py"), *self.argv(), "post"],
                                      input=json.dumps(data), capture_output=True, text=True, cwd=self.tmp, timeout=60, env=env)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                note = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout else ""
                self.assertEqual(note.startswith("single_reads: the last 4 turns"), armed)


if __name__ == "__main__":
    unittest.main()
