"""The headless client's adapter: command lines pinned as before the move, its fields, and a whole fake round (ADR-0197)."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    client_adapter,
    dispatch_env,
    dispatch_job,
    dispatch_preread,
    dispatch_run,
    dispatch_safety_read,
    dispatch_state,
)
from tasks.dispatch_config import PreRead, SafetyRead  # noqa: E402
from tasks.dispatch_env import Files  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, assistant, completed, make_config, tool_done, with_hooks  # noqa: E402

DENIED = ["Bash(gh pr merge:*)", "Bash(gh pr ready:*)", "Bash(gh api graphql:*)"]
READ_TAIL = ["--output-format", "json", "--permission-mode", "dontAsk", "--allowed-tools", "Read", "Glob", "Grep",
             "--disallowed-tools", "Bash", "PowerShell", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Agent",
             "Task", "--max-budget-usd"]
LEAN = ["--strict-mcp-config", "--tools", "Read,Edit,Write,Glob,Grep,Bash,TaskStop,ToolSearch", "--disable-slash-commands"]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files = Files(self.root / "s.json", self.root / ".mcp.json", self.root / "d.json")
        self.s, self.m = str(self.files.settings), str(self.files.mcp)


class JobArgv(Base):
    """Each job command line written out word for word: the lines from before the move (ADR-0197) with the loaded tools,
    the strict MCP config and the skill switch (ADR-0198)."""

    def test_allowed_tools_mcp_and_a_cost_cap(self):
        cfg = make_config(self.root, allowed_tools=("Read", "Bash(git:*)"), budgets=(("max_cost_usd", 3.0),),
                          mcp_flag="--mcp-config")
        self.assertEqual(dispatch_job.argv(cfg, {"model": "sonnet", "effort": "high"}, self.files),
                         ["agent", "-p", "--model", "sonnet", "--effort", "high", "--output-format", "stream-json",
                          "--verbose", "--permission-mode", "dontAsk", "--settings", self.s, "--mcp-config", self.m,
                          "--strict-mcp-config", "--tools", "Read,Edit,Write,Glob,Grep,Bash,TaskStop,ToolSearch", "--disable-slash-commands",
                          "--allowed-tools", "Read", "Bash(git:*)", "--disallowed-tools", *DENIED,
                          "--max-budget-usd", "3"])

    def test_no_allowed_list_no_mcp_flag_and_no_cap_on_a_safety_report_job(self):
        cfg = make_config(self.root)
        self.assertEqual(dispatch_job.argv(cfg, {"model": "opus", "effort": "low", "safety": True, "report": True}, self.files),
                         ["agent", "-p", "--model", "opus", "--effort", "low", "--output-format", "stream-json",
                          "--verbose", "--permission-mode", "acceptEdits", "--settings", self.s, *LEAN, "--disallowed-tools",
                          *DENIED, "Bash(gh pr create:*)", "Bash(gh pr create:*)", "Bash(git push:*)", "Bash(git tag:*)"])

    def test_a_batch_job_with_an_mcp_flag_but_no_mcp_file_and_a_fractional_cap(self):
        cfg = make_config(self.root, budgets=(("max_cost_usd", 2.5),), mcp_flag="--mcp-config")
        files = self.files._replace(mcp=None)
        self.assertEqual(dispatch_job.argv(cfg, {"model": "sonnet", "effort": "max", "batch": "b1"}, files),
                         ["agent", "-p", "--model", "sonnet", "--effort", "max", "--output-format", "stream-json",
                          "--verbose", "--permission-mode", "acceptEdits", "--settings", self.s, *LEAN, "--disallowed-tools",
                          *DENIED, "Bash(gh pr create:*)", "--max-budget-usd", "2.5"])

    def test_tools_naming_skill_keep_the_skill_list(self):
        cfg = make_config(self.root, allowed_tools=("Bash",), tools=("Bash", "Skill", "Agent"))
        cmd = dispatch_job.argv(cfg, {"model": "sonnet", "effort": "high"}, self.files)
        self.assertEqual(cmd[cmd.index("--tools") + 1], "Bash,Skill,Agent,TaskStop,ToolSearch")
        self.assertNotIn("--disable-slash-commands", cmd)

    def test_a_job_runs_with_auto_memory_off(self):
        cfg = make_config(self.root)
        self.assertEqual(dispatch_job.env(cfg, "dispatch1", self.files, {})["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")


class ReadArgv(Base):
    def test_the_pre_read(self):
        cfg = make_config(self.root)
        self.assertEqual(dispatch_preread.argv(cfg, PreRead(model="fable", max_cost_usd=1.5), self.files.settings),
                         ["agent", "-p", "--model", "fable", *READ_TAIL, "1.5", "--settings", self.s])

    def test_the_safety_read(self):
        cfg = make_config(self.root, client="other-agent", settings_flag="--config")
        self.assertEqual(dispatch_safety_read.argv(cfg, SafetyRead(model="opus", max_cost_usd=5.0), self.files.settings),
                         ["other-agent", "-p", "--model", "opus", *READ_TAIL, "5", "--config", self.s])


class Fields(Base):
    def log(self, *rows) -> Path:
        path = self.root / "s.log"
        path.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows), encoding="utf-8")
        return path

    def test_events_skip_lines_that_are_not_an_object_and_an_unreadable_log_has_none(self):
        client = client_adapter.of()
        self.assertEqual(client.events(self.log("not json", "[1]", {"type": "system"})), [{"type": "system"}])
        self.assertEqual(client.events(self.root / "gone.log"), [])
        self.assertEqual((client.event(b'{"a": 1}'), client.event("x")), ({"a": 1}, None))

    def test_the_last_result_gives_usage_cost_text_and_the_cap(self):
        log = self.log({"type": "result", "is_error": True, "total_cost_usd": 9.0},
                       {"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "total_cost_usd": 2.0,
                        "usage": {"input_tokens": 3, "output_tokens": 4, "cache_creation_input_tokens": 5,
                                  "cache_read_input_tokens": 6}})
        cfg = make_config(self.root)
        self.assertEqual(dispatch_job.usage(cfg, log), (12, 6, 2.0, False))
        self.assertTrue(dispatch_job.capped(cfg, log))
        self.assertEqual(dispatch_job.final(cfg, log), [])
        clean = self.log({"type": "result", "subtype": "success", "result": " a\nb \n"})
        self.assertEqual((dispatch_job.final(cfg, clean), dispatch_job.capped(cfg, clean)), (["a", "b"], False))

    def test_a_read_succeeds_only_on_a_success_that_is_no_error(self):
        client = client_adapter.of()
        self.assertTrue(client.succeeded({"subtype": "success", "is_error": False}))
        for bad in ({"subtype": "success", "is_error": True}, {"subtype": "error_max_turns"}, {}):
            self.assertFalse(client.succeeded(bad))

    def test_blocks_of_an_event_with_a_text_or_no_message_are_none(self):
        client = client_adapter.of()
        self.assertEqual(client.blocks({"message": {"content": "text"}}), [])
        self.assertEqual(client.blocks({"type": "system"}), [])
        self.assertEqual(client.blocks({"message": {"content": [{"type": "text"}, "x"]}}), [{"type": "text"}])


class Capabilities(Base):
    def test_a_client_without_hooks_runs_no_job_and_no_read(self):
        class NoHooks(client_adapter.PrintMode):
            name = "no-hooks"
            capabilities = frozenset((client_adapter.BUDGET_CAP, client_adapter.TOOL_LIST, client_adapter.SETTINGS_FILE))

        cfg = make_config(self.root)
        with mock.patch.dict(client_adapter.ADAPTERS, {client_adapter.DEFAULT: NoHooks()}):
            with self.assertRaisesRegex(client_adapter.AdapterError, "no-hooks client has no hooks"):
                dispatch_job.argv(cfg, {"model": "sonnet", "effort": "high"}, self.files)
            with self.assertRaises(client_adapter.AdapterError):
                dispatch_preread.argv(cfg, PreRead(), self.files.settings)

    def test_the_print_mode_client_has_all_four(self):
        self.assertEqual(client_adapter.of().capabilities, frozenset((*client_adapter.NEEDS, client_adapter.RATE_EVENTS)))


class Recording(client_adapter.PrintMode):
    """The print-mode adapter that notes each call the round makes through it."""

    def __init__(self):
        self.seen = []

    def job_argv(self, *a, **kw):
        self.seen.append("job_argv")
        return super().job_argv(*a, **kw)

    def event(self, line):
        self.seen.append("event")
        return super().event(line)

    def results(self, log):
        self.seen.append("results")
        return super().results(log)

    def usage(self, result):
        self.seen.append("usage")
        return super().usage(result)


class Round(Base):
    def test_a_fake_client_drives_a_whole_job_round_through_the_adapter(self):
        cfg = make_config(self.root, budgets=(("max_cost_usd", 4.0),))
        cfg.repo.mkdir(parents=True)
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec["lane"] = "dispatch1"
        stream = [assistant("m1", tokens=10, tool="Read", args={"file_path": "a.py"}), tool_done("m1t"),
                  {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.4, "result": "Done.",
                   "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 7}}]
        started = []

        def git(args, **kw):
            if "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            return completed("")

        def popen(argv, **kw):
            started.append(argv)
            return FakeClient(stream)

        adapter = Recording()
        with mock.patch.dict(client_adapter.ADAPTERS, {client_adapter.DEFAULT: adapter}), \
                mock.patch("tasks.stop_writes.reason", return_value=None), \
                mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"):
            out = dispatch_run.run_job(cfg, mock.Mock(profile=None), rec, FakeHub(), lambda key, text: text,
                                       run=with_hooks(git, cfg.repo / "hooks"), popen=popen)
        settings = str(dispatch_env.paths(cfg, rec).settings)
        self.assertEqual(started, [["agent", "-p", "--model", "sonnet", "--effort", "high", "--output-format", "stream-json",
                                    "--verbose", "--permission-mode", "acceptEdits", "--settings", settings, *LEAN,
                                    "--disallowed-tools", *DENIED, "--max-budget-usd", "4"]])
        self.assertEqual((out["tokens"], out["cache_read_tokens"], out["cost"]), (120, 7, 0.4))
        self.assertEqual(out["denials"], 0)
        for call in ("job_argv", "event", "results", "usage"):
            self.assertIn(call, adapter.seen)


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
