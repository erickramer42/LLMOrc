"""Every hook, and what a coordinator restart starts, loads under `python -I` with `requests` refused."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools import coord_save
from plugin import settings_hooks
from tests.coord_support import CoordCase, run_hook

REPO = Path(__file__).resolve().parent.parent
HOOKS = REPO / "plugin" / "hooks"
BLOCKED = ("requests", "urllib3", "charset_normalizer", "idna", "certifi")

LAUNCHER = '''
import importlib, json, runpy, sys
tried = []


class Refuse:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in %r:
            tried.append(name)
            raise ModuleNotFoundError("blocked " + name, name=name)


sys.meta_path.insert(0, Refuse())
load = sys.argv[1] == "--load"
script, extra = sys.argv[1 + load], sys.argv[2 + load:]
sys.argv = [script, *(() if load else extra)]
code = 0
try:
    if load:
        sys.path.insert(0, %r)
        runpy.run_path(script, run_name="loaded")
        for name in extra:
            importlib.import_module(name)
    else:
        runpy.run_path(script, run_name="__main__")
except SystemExit as stop:
    code = stop.code
except ImportError as err:
    sys.stderr.write("IMPORT FAILED " + str(err) + "\\n")
    code = 1
sys.stderr.write("TRIED " + json.dumps(tried) + "\\n")
sys.exit(code)
''' % (BLOCKED, str(REPO))

LAZY = {"coord_restart": ["agent_tools.coord", "agent_tools.coord_save", "agent_tools.coord_run", "tasks.coord_hold",
                          "agent_tools.push_notice"],
        "state_check": ["agent_tools.notes_sweep"],
        "deny_commands": ["plugin.hooks.pr_text_ok", "agent_tools.prose_tells"]}


def under_isolation(tmp: Path, args, stdin: str = "", env=None):
    launcher = tmp / "launcher.py"
    launcher.write_text(LAUNCHER, encoding="utf-8")
    return subprocess.run([sys.executable, "-I", str(launcher), *map(str, args)], input=stdin, text=True,
                          capture_output=True, env={**os.environ, **(env or {})}, timeout=120, cwd=str(tmp))


def tried(proc) -> list:
    line = [x for x in proc.stderr.splitlines() if x.startswith("TRIED ")]
    return json.loads(line[-1][6:]) if line else ["no TRIED line: " + proc.stderr[-600:]]


class CoordRestartUnderIsolation(CoordCase):

    def test_session_start_writes_the_session_file_and_a_stop_past_the_size_asks_without_requests(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state",
                        "restart": {"context_tokens": 1000, "min_turns": 0}})
        records = self.tmp / "records"
        self.enterContext(mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(records)}))
        record = records / "lanes" / "demo-lane1.json"
        coord_save.write_json(record, {"pid": os.getpid()})
        transcript = self.tmp / "t.jsonl"
        transcript.write_text(json.dumps({
            "type": "assistant", "uuid": "a1", "timestamp": "2027-01-15T08:00:00Z",
            "message": {"id": "m1", "role": "assistant", "content": [{"type": "text", "text": "x"}],
                        "usage": {"cache_read_input_tokens": 5000}}}) + "\n", encoding="utf-8")
        env = {"LLMORCH_RECORDS_DIR": str(records), coord_save.RECORD_ENV: str(record)}
        hook = HOOKS / "coord_restart.py"
        start = under_isolation(self.tmp, [hook, *self.argv()], json.dumps({
            "hook_event_name": "SessionStart", "session_id": "s1", "transcript_path": str(transcript),
            "source": "startup"}), env)
        self.assertEqual((tried(start), start.returncode), ([], 0), start.stderr)
        session = json.loads(coord_save.session_path(record).read_text(encoding="utf-8"))
        self.assertEqual(session, {"session_id": "s1", "transcript_path": str(transcript)})
        stop = under_isolation(self.tmp, [hook, *self.argv()], json.dumps({
            "hook_event_name": "Stop", "session_id": "s1"}), env)
        self.assertEqual(tried(stop), [], stop.stderr)
        self.assertEqual(json.loads(stop.stdout)["decision"], "block")
        self.assertTrue(coord_save.save_path("demo", "lane1").is_file())

    def test_a_swallowed_hook_exception_is_logged_beside_the_record(self):
        from plugin.hooks import coord_restart as hook

        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "restart": {}})
        record = self.tmp / "records" / "lanes" / "demo-lane1.json"
        coord_save.write_json(record, {"pid": 1})
        self.enterContext(mock.patch.dict(os.environ, {coord_save.RECORD_ENV: str(record)}))
        with mock.patch.object(hook, "run", side_effect=ModuleNotFoundError("No module named 'requests'")):
            code, _, _ = run_hook(hook, self.argv(), {"hook_event_name": "Stop", "session_id": "s1"})
        self.assertEqual(code, 0)
        logged = hook.error_log(record).read_text(encoding="utf-8")
        self.assertIn("ModuleNotFoundError", logged)
        self.assertIn("No module named 'requests'", logged)


class EveryHookIsStandardLibraryOnly(unittest.TestCase):

    def test_each_hook_script_and_the_modules_it_imports_on_a_path_of_its_own_load_without_requests(self):
        scripts = {f"plugin/hooks/{name}.py": LAZY.get(name, []) for name in sorted({*settings_hooks.SCRIPTS, "job_hook"})}
        self.assertGreater(len(scripts), 10)
        scripts["tasks/dispatch_detach.py"] = []
        scripts["agent_tools/__main__.py"] = ["agent_tools.coord_run", "agent_tools.coord_checks"]
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for script, lazy in scripts.items():
            with self.subTest(script=script):
                proc = under_isolation(tmp, ["--load", REPO / script, *lazy])
                self.assertEqual((tried(proc), proc.returncode), ([], 0), proc.stderr[-800:])


if __name__ == "__main__":
    unittest.main()
