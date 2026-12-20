"""agent_tools weekly-cleanup --kind dead-code on a temp git project with a stand-in compiler: what is found, what the compile check keeps, and every refusal to fix."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import dead_code, weekly_cleanup  # noqa: E402
from tests import test_agent_weekly_cleanup as twc  # noqa: E402

TODAY = date.today().isoformat()
BRANCH = f"cleanup/weekly/dead-code-{TODAY}"
SOURCE = """#include "a.h"
#include "b.h"
#include "c.h"
#include "d.h"
#include <QString>
#include <QDebug>

static int used_helper() { return 1; }

static int dead_helper(int x)
{
    if (x) { return 2; }
    return 3;
}

static int tested_helper() { return 4; }
static int qml_helper() { return 5; }
static int declared_helper();
static int forward_dead() { return 6; }

template <typename T>
static T tmpl_dead(T v) { return v; }

#if defined(SPECIAL)
static int guarded_dead() { return 7; }
#endif

int run() { QString s; return used_helper() + use_b(); }
"""
FILES = {"src/a.cpp": SOURCE, "src/a.h": "int run();\n", "src/b.h": "int use_b();\n", "src/c.h": "int use_c();\n",
         "src/d.h": "struct Dd { int zq; };\n", "tests/t.cpp": "// tested_helper\n", "qml/x.qml": "Item { onX: qml_helper() }\n",
         "src/fwd.h": "int forward_dead();\n"}
COMPILER = """import sys
args = sys.argv[1:]
if "-o" in args or "-c" in args:
    sys.exit(9)
text = open([a for a in args if a.endswith(".cpp")][0], encoding="utf-8").read()
need = [("use_b", '"b.h"'), ("QString", "<QString>"), ("$D$", '"d.h"')]
for name, include in need:
    if (name in text or name == "$D$") and include not in text:
        print("error: missing " + include)
        sys.exit(1)
"""


class DeadCode(unittest.TestCase):
    cmd = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "proj"
        self.root.mkdir()
        twc.git(self.root, "init", "-q", "-b", "main")
        twc.git(self.root, "config", "user.name", "t")
        twc.git(self.root, "config", "user.email", "t@t")
        twc.commit(self.root, FILES, "feat(x): start", twc.OLD_DATE)
        twc.commit(self.root, {"README.md": "# Doc\n"}, "feat(x): recent")
        self.compiler = self.dir / "fakecc.py"
        self.compiler.write_text(COMPILER, encoding="utf-8")
        records = self.dir / "records"
        records.mkdir()
        patch = mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(records), "LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        patch.start()
        self.addCleanup(patch.stop)
        self.configure({"compile_cmd": [sys.executable, str(self.compiler), "{file}"]})

    def configure(self, block: dict, **entry):
        entry = {"root": "proj", "worktrees": ".wt", "weekly_cleanup": {"trunk": "main", **block}, **entry}
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"p": entry}}), encoding="utf-8")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.dispatch(cli.parse(["weekly-cleanup", "p", "--kind", "dead-code", "--json", *argv]))
        return code, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

    def verdicts(self, data) -> dict:
        return {(d["kind"], d["name"]): d["fixed"] or d["why"] for d in data["dead"]}


class FindTests(DeadCode):
    def test_a_dry_run_counts_what_the_compile_check_keeps_and_changes_nothing(self):
        code, data, err = self.run_cli()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.verdicts(data), {("function", "dead_helper"): True, ("include", "c.h"): True, ("include", "QDebug"): True,
                                               ("include", "d.h"): "the unit stopped compiling without it"})
        self.assertEqual(data["fixed"], {})
        self.assertEqual((data["branch"], twc.git(self.root, "branch", "--list", "cleanup/*")), ("", ""))
        self.assertIn("dead code: 4 findings, 3 removable", data["digest"][0])

    def test_nothing_referenced_from_a_test_qml_a_declaration_a_template_or_an_if_block_is_found(self):
        _, data, _ = self.run_cli()
        names = {d["name"] for d in data["dead"]}
        self.assertEqual(names & {"used_helper", "tested_helper", "qml_helper", "declared_helper", "forward_dead", "tmpl_dead",
                                  "guarded_dead", "a.h", "b.h", "QString"}, set())

    def test_apply_removes_only_the_verified_dead_code_on_one_dead_code_branch(self):
        code, data, err = self.run_cli("--apply")
        self.assertEqual((code, err, data["branch"]), (0, "", BRANCH))
        wt = Path(data["worktree"])
        after = (wt / "src/a.cpp").read_text(encoding="utf-8")
        for gone in ("dead_helper", '"c.h"', "<QDebug>"):
            self.assertNotIn(gone, after)
        for kept in ('"d.h"', "used_helper", "tested_helper", "qml_helper", "tmpl_dead", "guarded_dead", "forward_dead"):
            self.assertIn(kept, after)
        self.assertEqual(twc.git(wt, "log", "-1", "--format=%s"), weekly_cleanup.DEAD_MESSAGE)
        self.assertEqual(twc.git(wt, "diff", "--name-only", "HEAD~", "HEAD"), "src/a.cpp")
        self.assertIn("3 removals in 1 files", data["body"])
        self.assertIn("function dead_helper", data["body"])
        self.assertIn("### Dead code (1)", data["body"])
        self.assertIn("include d.h: the unit stopped compiling without it", data["body"])

    def test_the_blank_line_after_a_removed_function_goes_with_it(self):
        lines = SOURCE.splitlines(keepends=True)
        cand = next(c for c in dead_code.functions("src/a.cpp", lines) if c.name == "dead_helper")
        cut = "".join(dead_code._cut(lines, [cand]))
        self.assertIn("static int used_helper() { return 1; }\n\nstatic int tested_helper", cut)

    def test_a_compile_database_is_relocated_to_the_worktree_and_its_output_flags_dropped(self):
        root = self.root.resolve().as_posix()
        entry = {"directory": root, "file": f"{root}/src/a.cpp",
                 "command": f'"{sys.executable}" "{self.compiler.as_posix()}" -c {root}/src/a.cpp -o a.o -I{root}/src'}
        db = self.dir / "compile_commands.json"
        db.write_text(json.dumps([entry]), encoding="utf-8")
        self.configure({"compile_db": str(db)})
        code, data, err = self.run_cli("--apply")
        self.assertEqual((code, err, data["fixed"]), (0, "", {"src/a.cpp": 3}))
        self.assertNotIn(root, (Path(data["worktree"]) / "src/a.cpp").read_text(encoding="utf-8"))


class RefusalTests(DeadCode):
    def test_no_compile_command_reports_every_finding_and_fixes_none(self):
        self.configure({})
        code, data, _ = self.run_cli("--apply")
        self.assertEqual((code, data["fixed"], data["branch"]), (0, {}, ""))
        self.assertEqual({d["why"] for d in data["dead"]}, {"no compile_db or compile_cmd is configured for the project"})
        self.assertEqual(len(data["dead"]), 4)

    def test_a_missing_compile_database_reports_and_fixes_none(self):
        self.configure({"compile_db": str(self.dir / "none.json")})
        _, data, _ = self.run_cli("--apply")
        self.assertEqual((data["fixed"], {d["why"] for d in data["dead"]}), ({}, {f"no readable compile_commands.json at {self.dir / 'none.json'}"}))

    def test_a_unit_that_does_not_compile_before_the_change_is_reported_not_fixed(self):
        self.compiler.write_text(COMPILER + "sys.exit(1)\n", encoding="utf-8")
        _, data, _ = self.run_cli("--apply")
        self.assertEqual(data["fixed"], {})
        self.assertTrue(all(d["why"].startswith("the unit does not compile before the change") for d in data["dead"]))

    def test_a_compiler_that_is_not_installed_is_reported_not_fixed(self):
        self.configure({"compile_cmd": ["no-such-compiler-xyz", "{file}"]})
        _, data, _ = self.run_cli("--apply")
        self.assertEqual((data["fixed"], data["branch"]), ({}, ""))
        self.assertTrue(all(d["why"].startswith("the compile check cannot run") for d in data["dead"]))

    def test_the_exclude_list_and_the_file_cap_keep_a_file_out(self):
        self.configure({"exclude": ["src/**"], "compile_cmd": [sys.executable, str(self.compiler), "{file}"]})
        _, data, _ = self.run_cli("--apply")
        self.assertEqual((data["fixed"], data["dropped"]), ({}, {"src/a.cpp": "matches src/**"}))
        self.assertEqual({d["why"] for d in data["dead"]}, {"matches src/**"})

    def test_the_file_is_restored_when_the_run_is_a_dry_run(self):
        self.run_cli()
        self.assertEqual((self.root / "src/a.cpp").read_text(encoding="utf-8"), SOURCE)

    def test_bad_compile_settings_are_refused_with_the_fix(self):
        for block in ({"compile_cmd": "gcc"}, {"compile_db": 3}):
            with self.subTest(block=block):
                self.configure(block)
                code, data, err = self.run_cli()
                self.assertEqual(code, 2)
                self.assertIn("compile_db is a path and compile_cmd a list of arguments", err)


class ScanTests(unittest.TestCase):
    def test_functions_skips_what_a_removal_could_break(self):
        text = "\n".join([
            "static int ok(int a)", "{", '    const char *s = "}";', "    return a; // }", "}", "",
            "static int var = 3;", "static int decl();", "template <class T>", "static T t(T v) { return v; }",
            "// doc comment", "static int commented() { return 1; }", "#define M \\", "static int in_macro() { return 1; }",
            "static int raw() { auto r = R\"(})\"; return 0; }", "static int op() { return 0; }", "static const char *name = \"x\";"])
        found = [(c.name, c.line, c.end) for c in dead_code.functions("a.cpp", text.splitlines(keepends=True))]
        self.assertEqual(found, [("ok", 1, 5), ("op", 16, 16)])

    def test_declared_names_cover_types_functions_macros_variables_and_enumerators(self):
        names = dead_code.declared("class Foo {};\nenum Color { Red, Green };\n#define LIMIT 3\nint helper(int);\nextern int g_count;\nusing Id = int;\n")
        self.assertTrue({"Foo", "Red", "Green", "LIMIT", "helper", "g_count", "Id"} <= names)


if __name__ == "__main__":
    unittest.main()
