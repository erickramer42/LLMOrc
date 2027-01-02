"""The fix-cause precheck checks (doc-links, amendment-cites, script-modes, false-docs), each first case a fix round's own defect, and checks_off turning one off."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import doc_claims, false_docs, precheck, precheck_checks  # noqa: E402

M80 = ("## M-80: Two Quote Arms\n\nStatus: Registered 2026-12-26, before any sample, and amended 2026-12-28, also before "
       "any sample.\n{extra}Registered: d4374dcbc4ca97672443d5f9198ea39da0aa69d6\n"
       "Amended: 6badb08be0460f7c7d39b73a68d0ed71226b2bfa\n{cites}\nArms: three.\n")
SHA = "2ca558a0bf7c1ab0310d9078ef873fc4a4628fb0"


def m80(extra="", cites=""):
    return M80.format(extra=extra, cites=cites)


class DocLinks(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        files = {"docs/decisions/dispatch.md": "# Dispatch\n\n## ADR-0193: State backup\n",
                 "docs/decisions/agent-tools-github.md": "# GitHub\n\n## ADR-0150: Other\n",
                 "docs/adr/j2534-backend.md": "# J2534\n\n## ADR-0025: J2534 backend\n"}
        for rel, text in files.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text, encoding="utf-8")
        self.files = list(files)

    def found(self, rel, text, added):
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text, encoding="utf-8")
        ctx = doc_claims.Ctx(self.root, self.files + [rel], {})
        return precheck_checks.doc_link_lines(ctx, {rel: added})

    def test_an_added_link_to_no_file_or_heading_fails_with_its_fix(self):
        cases = {
            "llmorch/state-backup-1: an anchor in the area file the ADR did not go to": (
                "docs/usage.md", "state-backup: see [ADR-0193](decisions/agent-tools-github.md#adr-0193-state-backup).\n",
                {1}, ["docs/usage.md:1: link `decisions/agent-tools-github.md#adr-0193-state-backup`: "
                      "docs/decisions/agent-tools-github.md has no heading that makes #adr-0193-state-backup: "
                      "fix: point the anchor at a heading that exists"]),
            "havne/docs-caps-and-claims-3: a link to the file the ADR moved out of": ("README.md", "x\nThe backend is [ADR-0025](docs/adr/j2534.md).\n", {2},
                                  ["README.md:2: link `docs/adr/j2534.md`: no such file: fix: remove the link or restore the file"]),
            "the same broken link on a line the range does not add": (
                "README.md", "x\nThe backend is [ADR-0025](docs/adr/j2534.md).\n", {1}, []),
            "a link to the file and heading that hold it": (
                "docs/usage.md", "see [ADR-0193](decisions/dispatch.md#adr-0193-state-backup).\n", {1}, []),
        }
        for name, (rel, text, added, want) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.found(rel, text, added), want)

    def test_a_commit_context_takes_a_tracked_file_or_its_folders_as_existing(self):
        ctx = doc_claims.RevCtx(self.root, ["docs/adr/j2534-backend.md"], {}, show=lambda rel: "# J2534\n")
        cases = {"docs/adr/j2534-backend.md": (True, True), "docs/adr": (True, False), "docs/": (True, False),
                 "docs/decisions/dispatch.md": (False, False), "docs/ad": (False, False)}
        for rel, want in cases.items():
            with self.subTest(rel):
                self.assertEqual((ctx.exists(rel), ctx.is_file(rel)), want)
        self.assertEqual(ctx.read("docs/decisions/dispatch.md"), "")


class AmendmentCites(unittest.TestCase):
    def test_an_amendment_the_range_adds_needs_its_own_cite_line(self):
        new_text = "Amendment 2026-12-29, before any sample of the arms: a retried slot is read again.\n"
        cases = {
            "llmorch/m80-m82-retries-order-2: a new amendment with no cite line": (m80(), m80(new_text), ["2026-12-29 with 0 new"]),
            "a new amendment cited as pending": (m80(), m80(new_text, "Amended: pending\n"), []),
            "a new amendment cited by its sha": (m80(), m80(new_text, f"Amended: {SHA}\n"), []),
            "llmorch/m79-skip-over-line-1: two new amendments and one cite": (m80(), m80(new_text + "Amended 2026-12-30: the order.\n", f"Amended: {SHA}\n"),
                                                ["2026-12-29, 2026-12-30 with 1 new"]),
            "an old amendment reworded": (m80(), m80().replace("also before any sample", "before any sample at all"), []),
            "a new entry that cites its amendment": ("", m80(), []),
        }
        for name, (old, new, want) in cases.items():
            with self.subTest(name):
                found = precheck_checks.amendment_lines(precheck_checks.entries(old), precheck_checks.entries(new),
                                                        {"M-80": "docs/decisions/measurements-80-on.md"})
                self.assertEqual(len(found), len(want))
                for line, part in zip(found, want):
                    self.assertIn(part, line)
                    self.assertIn("fix: add one `Amended: <full sha>` line per amendment", line)


class ScriptModes(unittest.TestCase):
    def test_a_script_with_a_shebang_must_be_executable(self):
        cases = {
            "llmorch/macos-out-of-gate-2: a shebang script at 100644": ({"scripts/ci_changes.sh": "100644"}, {"scripts/ci_changes.sh": "#!"},
                                           ["scripts/ci_changes.sh: starts with #! and its git mode is 100644, not 100755: "
                                            "fix: git update-index --chmod=+x scripts/ci_changes.sh"]),
            "an executable one": ({"scripts/a.sh": "100755"}, {"scripts/a.sh": "#!"}, []),
            "a module with no shebang": ({"scripts/lib.py": "100644"}, {"scripts/lib.py": "im"}, []),
            "a shebang file outside the script folders": ({"agent_tools/x.py": "100644"}, {"agent_tools/x.py": "#!"}, []),
        }
        for name, (modes, heads, want) in cases.items():
            with self.subTest(name):
                self.assertEqual(precheck_checks.loose_scripts(modes, heads), want)


class Repo(unittest.TestCase):
    def commit(self, base, head, remove=()):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = Path(self.dir.name)
        self.git("init", "-q", "-b", "main")
        self.write(base)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        for rel in remove:
            (self.repo / rel).unlink()
        self.write(head)
        self.git("add", "-A")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def write(self, files):
        for rel, text in files.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text, encoding="utf-8", newline="\n")


class OnARange(Repo):
    def setUp(self):
        self.commit({"README.md": "# r\n", "docs/decisions/measurements-80-on.md": m80(),
                     "docs/tool.md": "run `python -m tool --old`\n", "tool/cli.py": 'p.add_argument("--old")\n'},
                    {"README.md": "# r\n[gone](docs/gone.md)\n", "scripts/ci_changes.sh": "#!/bin/sh\necho\n",
                     "docs/decisions/measurements-80-on.md": m80("Amendment 2026-12-29, before any sample.\n"),
                     "tool/cli.py": 'p.add_argument("--new")\n'})
        self.git("update-index", "--chmod=-x", "scripts/ci_changes.sh")
        self.git("commit", "-q", "-m", "change")

    def names(self, off=(), replay=None):
        results = precheck.check(str(self.repo), "HEAD~1..HEAD", tidy=False, caps={"mode": "warn", "off": off, "false_docs": replay})
        return {r.name: r.status for r in results if r.name in precheck_checks.OFF}

    def test_each_check_fails_the_range_and_the_project_turns_one_off_by_name(self):
        self.assertEqual(self.names(), {"doc-links": "fail", "amendment-cites": "fail", "script-modes": "fail", "false-docs": "warn"})
        self.assertEqual(self.names(("script-modes", "amendment-cites", "false-docs")), {"doc-links": "fail"})
        self.assertEqual(self.names(replay={"commits": 200, "hits": 40, "false_hits": 2})["false-docs"], "fail")

    def test_doc_links_reads_the_head_commit_not_the_checkout(self):
        self.write({"README.md": "# r\nnew first line\n[gone](docs/gone.md)\n", "docs/gone.md": "# untracked\n"})
        results = precheck.check(str(self.repo), "HEAD~1..HEAD", tidy=False,
                                 caps={"mode": "warn", "off": ("script-modes", "amendment-cites")})
        self.assertEqual([r.detail for r in results if r.name == "doc-links"],
                         [["README.md:2: link `docs/gone.md`: no such file: fix: remove the link or restore the file"]])

    def test_checks_off_takes_only_the_check_names(self):
        self.assertEqual(precheck_checks.off_problem({"checks_off": ["doc-links", "false-docs"]}), "")
        self.assertIn("doc-links, amendment-cites, script-modes, false-docs", precheck_checks.off_problem({"checks_off": ["prose"]}))


CLI = ('import argparse\nLIMIT = 400\nOLD_CAP = 3\n\n\ndef parse_rows(text):\n    return text\n\n\ndef keep_me():\n    return 1\n'
       '\n\ndef merge(rows):\n    return rows\n\n\ndef main():\n    sub.add_parser("sweep")\n    p.add_argument("--dry-run")\n')
GUIDE = ["# Guide", "Set `LIMIT` to 400 lines.", "`OLD_CAP` caps it.", "Call `parse_rows()` first.",
         "Run `python tool/cli.py sweep` nightly.", "Pass `--dry-run` to look.", "`ecuio_old_call` returns 0.",
         "At most `ECUIO_MAX_ROWS` (256).", "`retry_count` in settings.", "Build with `-DTOOL_WITH_GUI=OFF`.",
         "See `scripts/run.sh`.", "`keep_me` still works.", "`parse_rows` was replaced by the reader.",
         "`parse_rows` is now `read_rows`.", "Use `sweep` daily.", "Then parse_rows runs.", "Run `merge` on rows.",
         "Call `cli.merge()`.", "```", "rows = parse_rows(text)", "```", "`LIMIT` went from 400 to 500.", "Call `old_helper()` once."]


class FalseDocs(Repo):
    def test_each_kind_the_range_makes_false_names_the_line_the_old_and_the_new(self):
        self.commit({"tool/cli.py": CLI, "tool/other.py": "X = 1\n", "tool/my tool.py": "def old_helper():\n    return 1\n", "core/api.h": "int ecuio_old_call(int x);\n#define ECUIO_MAX_ROWS 256\n",
                     "config/settings.json": '{\n  "retry_count": 3,\n  "mode": "x"\n}\n', "CMakeLists.txt": 'option(TOOL_WITH_GUI "gui" ON)\n',
                     "scripts/run.sh": "echo run the tool and its steps\n", "docs/guide.md": "\n".join(GUIDE) + "\n",
                     "docs/mapped.md": "# Mapped\nThen parse_rows runs.\n", "CHANGELOG.md": "- `parse_rows` added.\n",
                     "docs/notes-2026-12-01.md": "`parse_rows` ran.\n",
                     "scripts/docs_map.json": '{"entries": [{"paths": ["tool/cli.py"], "docs": ["docs/mapped.md#mapped"]}]}\n'},
                    {"tool/cli.py": CLI.replace("400", "500").replace("OLD_CAP = 3\n", "").replace("parse_rows", "read_rows")
                     .replace("def keep_me():\n    return 1\n", "").replace("def merge(rows):\n    return rows\n", "")
                     .replace('    sub.add_parser("sweep")\n', "").replace("--dry-run", "--check"),
                     "tool/other.py": "X = 1\n\n\ndef keep_me():\n    return 1\n", "tool/my tool.py": "def new_helper():\n    return 1\n", "core/api.h": "#define ECUIO_MAX_ROWS 1024\n",
                     "config/settings.json": '{\n  "mode": "x"\n}\n', "CMakeLists.txt": "project(t)\n",
                     "scripts/start.sh": "echo run the tool and its steps\n"}, remove=("scripts/run.sh",))
        self.git("commit", "-q", "-m", "change")
        self.assertEqual(false_docs.findings(str(self.repo), "HEAD~1", "HEAD", precheck.run_process), [
            "docs/guide.md:2: constant `LIMIT` is 500 now, not 400 (tool/cli.py): fix: write 500",
            "docs/guide.md:3: constant `OLD_CAP` is gone (tool/cli.py): fix: remove the claim or name what replaced it",
            "docs/guide.md:4: name `parse_rows` is `read_rows` now (tool/cli.py): fix: write `read_rows`",
            "docs/guide.md:5: command `sweep` is gone (tool/cli.py): fix: remove the claim or name what replaced it",
            "docs/guide.md:6: flag `--dry-run` is `--check` now (tool/cli.py): fix: write `--check`",
            "docs/guide.md:7: function `ecuio_old_call` is gone (core/api.h): fix: remove the claim or name what replaced it",
            "docs/guide.md:8: constant `ECUIO_MAX_ROWS` is 1024 now, not 256 (core/api.h): fix: write 1024",
            "docs/guide.md:9: config key `retry_count` is gone (config/settings.json): fix: remove the claim or name what replaced it",
            "docs/guide.md:10: build option `TOOL_WITH_GUI` is gone (CMakeLists.txt): fix: remove the claim or name what replaced it",
            "docs/guide.md:11: path `scripts/run.sh` is `scripts/start.sh` now (scripts/run.sh): fix: write `scripts/start.sh`",
            "docs/guide.md:18: name `merge` is gone (tool/cli.py): fix: remove the claim or name what replaced it",
            "docs/guide.md:20: name `parse_rows` is `read_rows` now (tool/cli.py): fix: write `read_rows`",
            "docs/guide.md:23: name `old_helper` is `new_helper` now (tool/my tool.py): fix: write `new_helper`",
            "docs/mapped.md:2: name `parse_rows` is `read_rows` now (tool/cli.py): fix: write `read_rows`"])

    def test_a_range_that_removes_nothing_reads_no_docs(self):
        runs = []
        self.commit({"a.py": "X = 1\n", "d.md": "`X`\n"}, {"a.py": "X = 1\nY = 2\n"})
        self.git("commit", "-q", "-m", "change")
        record = lambda argv, cwd, env: runs.append(argv) or precheck.run_process(argv, cwd, env)
        self.assertEqual(false_docs.findings(str(self.repo), "HEAD~1", "HEAD", record), [])
        self.assertFalse([a for a in runs if "grep" in a])

    def test_replay_numbers_let_the_check_refuse_only_at_five_percent_over_200_commits(self):
        cases = {"no replay": (None, False, ""), "200 commits, 1 false in 20": ({"commits": 200, "hits": 20, "false_hits": 1}, True, ""),
                 "2 false in 20": ({"commits": 200, "hits": 20, "false_hits": 2}, False, ""),
                 "199 commits": ({"commits": 199, "hits": 20, "false_hits": 0}, False, ""),
                 "no hits": ({"commits": 200, "hits": 0, "false_hits": 0}, False, ""),
                 "more false than hits": ({"commits": 200, "hits": 1, "false_hits": 2}, False, "false_hits at most hits"),
                 "a missing number": ({"commits": 200, "hits": 1}, False, "{commits, hits, false_hits}"),
                 "a true for a number": ({"commits": 200, "hits": True, "false_hits": 0}, False, "whole numbers")}
        for name, (replay, refuses, bad) in cases.items():
            with self.subTest(name):
                self.assertEqual(false_docs.refuses(replay), refuses)
                got = false_docs.problem({} if replay is None else {"false_docs": replay})
                self.assertIn(bad, got) if bad else self.assertEqual(got, "")


if __name__ == "__main__":
    unittest.main()
