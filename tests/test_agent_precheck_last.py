"""precheck --last and the refusal of the push-only flags without --pre-push, on real git repos."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import cli_precheck, precheck, precheck_hook, precheck_last  # noqa: E402
from tests.test_agent_precheck_pass import Repo, git  # noqa: E402

SECTION = {"checks": [{"name": "nobad", "argv": ["python", "nobad.py"]}]}


def no_step(*args, **kwargs):
    raise AssertionError("a check started")


class Last(Repo):
    def setUp(self):
        super().setUp()
        git(self.repo, "remote", "add", "origin", self.dir.name)
        self.calls, self.failing = 0, False
        proj = SimpleNamespace(name="p", github="", github_host="github.com", profile=None, root=Path(self.repo))
        for target, value in ((cli_precheck, {"_precheck_project": lambda args: proj, "_blast_radius": lambda *a: []}),
                              (cli_precheck.lane_config, {"precheck": lambda p: dict(SECTION)}),
                              (cli_precheck.precheck, {"check": self.check}),
                              (cli_precheck.precheck_adr, {"results": lambda *a, **k: []}),
                              (cli_precheck.open_claims, {"precheck_results": lambda *a, **k: []}),
                              (cli_precheck.push_notice, {"client_pid": lambda: 0, "after": lambda *a, **k: None})):
            for name, stand in value.items():
                patcher = mock.patch.object(target, name, stand)
                patcher.start()
                self.addCleanup(patcher.stop)

    def check(self, *args, **kwargs):
        self.calls += 1
        return [precheck.Result("nobad", "fail" if self.failing else "pass", ["bad line"] if self.failing else [])]

    def command(self, push_line=None, **flags):
        """(exit, stdout lines, stderr) of precheck with `flags`; a `push_line` is the hook's full --pre-push run."""
        args = SimpleNamespace(**{"project": "p", "repo": self.repo, "install_hook": False, "owner_skip": None,
                                  "owner_skip_clear": False, "why": None, "compile_db": None,
                                  "pre_push": push_line is not None, "reuse_only": False, "remote": None,
                                  "parity_report": False, "fix_round_report": False, "range": None, "json": False,
                                  "kept": False, "since": 0, "last": False, **flags})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(precheck_hook, "main_stdin", lambda: [push_line]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_precheck.precheck_command(args)
        return code, out.getvalue().splitlines(), err.getvalue()

    def test_the_push_only_flags_without_pre_push_exit_2_before_any_check_naming_last(self):
        for flags in ({"reuse_only": True}, {"kept": True}, {"since": 1.0}, {"remote": "origin"},
                      {"reuse_only": True, "kept": True, "since": 1.0}):
            with self.subTest(flags), mock.patch.object(cli_precheck.precheck, "check", no_step), \
                    mock.patch.object(cli_precheck.precheck, "run_process", no_step), \
                    mock.patch.object(precheck_hook, "pre_push", no_step):
                code, out, err = self.command(**flags)
                self.assertEqual((code, out), (2, []))
                self.assertIn("precheck --last", err)

    def test_last_prints_the_kept_verdict_of_this_clean_head_and_base_and_runs_nothing(self):
        line = f"HEAD {self.head} refs/heads/feat {precheck_hook.ZERO}"

        def failed_push(*args, **kwargs):
            self.calls += 1
            return 1, ["nobad: fail", "  bad line", "push refused: fix the failed checks"]

        def new_commit():
            self.commit("c")

        def dirty():
            (Path(self.repo) / "b").write_text("changed", encoding="utf-8")

        cases = [("a pass", False, None, None, 0), ("a failure", True, None, None, 1),
                 ("a failed push", False, failed_push, None, 1),
                 ("a pass then a new commit", False, None, new_commit, 2),
                 ("a failure then a dirty tree", True, None, dirty, 2)]
        for name, fail, push, between, want in cases:
            with self.subTest(name), mock.patch.object(precheck_hook, "pre_push", push or no_step):
                git(self.repo, "reset", "-q", "--hard", self.head)
                self.failing = fail
                ran, _, _ = self.command(push_line=line) if push else self.command()
                self.assertEqual(ran, want if want != 2 else int(fail))
                if between:
                    between()
                self.calls = 0
                with mock.patch.object(cli_precheck.precheck, "check", no_step), \
                        mock.patch.object(precheck_hook, "pre_push", no_step):
                    code, out, _ = self.command(last=True)
                    json_code, json_out, _ = self.command(last=True, json=True)
                self.assertEqual((code, json_code, self.calls), (want, want, 0), out)
                shown = json.loads("\n".join(json_out))
                if want == 2:
                    self.assertEqual((out[1:], shown["kept"]), ([precheck_last.NONE], False))
                    continue
                self.assertTrue(out[1].startswith(f"precheck --last: the {'pre-push' if push else 'range'} precheck "
                                                  "that finished"), out[1])
                self.assertEqual((shown["kept"], shown["status"], shown["lines"]), (True, want, out[2:]))
                if want == 0:
                    self.assertEqual(out[2:], ["nobad: pass"])
                    continue
                step, log = out[-1].strip().split(": ", 1)
                self.assertEqual((step, Path(log).read_text(encoding="utf-8")), ("nobad", "nobad: fail\n  bad line\n"))
                self.assertIn("precheck --last", out[-2])
                self.assertEqual(self.command(push_line=line, reuse_only=True, remote="origin")[0], 1,
                                 "a kept failure serves no push")


if __name__ == "__main__":
    unittest.main()
