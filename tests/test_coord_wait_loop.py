import clean_env  # noqa: F401  # isort: skip
import unittest

from plugin.hooks import wait_loop
from tests.coord_support import CoordCase, run_hook

BACKGROUND = {"run_in_background": True}


class WaitLoopTests(CoordCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def call(self, tool, command, **more):
        return run_hook(wait_loop, self.argv(), {"tool_name": tool, "tool_input": {"command": command, **more}})

    def test_a_background_command_or_a_monitor_poll_that_only_loops_on_sleep_is_refused_naming_the_callbacks(self):
        polls = [("Bash", "while true; do sleep 30; done"),
                 ("Bash", "until grep -q DONE run.log; do sleep 60; done; echo finished"),
                 ("Bash", "for i in $(seq 1 100); do sleep 10; done"),
                 ("Bash", "sleep 1800 && echo done"),
                 ("Bash", "sleep 600; echo ready"),
                 ("Bash", "while ! test -f out.bin; do sleep 5; done"),
                 ("Bash", "python -c 'import time\nwhile True: time.sleep(5)'"),
                 ("PowerShell", "while ($true) { Start-Sleep -Seconds 30 }"),
                 ("PowerShell", "Start-Sleep 900; Write-Output done"),
                 ("PowerShell", "timeout /t 600"),
                 ("Monitor", "until [ -f done.flag ]; do sleep 10; done"),
                 ("Monitor", "while true; do gh run list | head -1; sleep 20; done"),
                 ("Monitor", "for s in 1 2 3; do python run.py $s; sleep 5; done"),
                 ("Bash", "for i in $(seq 1 100); do [ -f a.flag ] && echo hi; sleep 10; done"),
                 ("PowerShell", "foreach ($i in 1..9) { Start-Sleep 5; Write-Host $i }")]
        for tool, command in polls:
            with self.subTest(command=command):
                code, out, err = self.call(tool, command, **({} if tool == "Monitor" else BACKGROUND))
                self.assertEqual((code, out), (2, ""))
                for callback in ("ci-wait", "dispatcher's report", "run queue"):
                    self.assertIn(callback, err)

    def test_work_that_does_not_poll_on_sleep_and_a_foreground_call_pass(self):
        allowed = [("Bash", "python scripts/run_tasks.py ci-wait --project p --branch b --sha s --block", BACKGROUND),
                   ("Bash", "python train.py --epochs 3", BACKGROUND),
                   ("Bash", "npm run dev", BACKGROUND),
                   ("Bash", "sleep 2 && python start_server.py", BACKGROUND),
                   ("Bash", "for f in a b c; do python run.py $f; done", BACKGROUND),
                   ("Bash", "for s in 1 2 3; do python run.py $s; sleep 5; done", BACKGROUND),
                   ("Bash", 'python run.py --note "wait for y"; sleep 5', BACKGROUND),
                   ("PowerShell", "foreach ($s in 1..3) { python run.py $s; Start-Sleep 5 }", BACKGROUND),
                   ("Bash", "python tools/sleep_report.py", BACKGROUND),
                   ("Bash", "ls /usr/bin/sleep", BACKGROUND),
                   ("Bash", "while true; do sleep 30; done", {}),
                   ("Bash", "while true; do sleep 30; done", {"run_in_background": False}),
                   ("PowerShell", "Start-Sleep 5", {}),
                   ("Monitor", "tail -f run.log | grep --line-buffered ERROR", {}),
                   ("Monitor", "python -u watch_events.py", {}),
                   ("Edit", "while true; do sleep 30; done", BACKGROUND),
                   ("Bash", "", BACKGROUND)]
        for tool, command, more in allowed:
            with self.subTest(tool=tool, command=command, more=more):
                self.assertEqual(self.call(tool, command, **more), (0, "", ""))

    def test_a_call_that_is_not_a_json_object_passes(self):
        self.assertEqual(run_hook(wait_loop, self.argv(), {"tool_name": "Bash", "tool_input": "sleep 5"}), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
