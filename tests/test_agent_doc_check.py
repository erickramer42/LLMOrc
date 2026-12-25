"""agent_tools doc-check on a temp git project: each kind of claim that no longer matches the code or the records, and the claims that still do (ADR-0125)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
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

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import doc_check  # noqa: E402
from agent_tools.doc_claims import Ctx  # noqa: E402

TOOL = '''import argparse
import sys


def build():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    a = sub.add_parser("alpha")
    a.add_argument("--one")
    b = sub.add_parser("beta")
    b.add_argument("--two", action="store_true")
    b.add_argument("--flip", action=argparse.BooleanOptionalAction)
    n = sub.add_parser("nest")
    n.nested = n.add_subparsers(dest="kid")
    n.nested.add_parser("kid")
    for each in (a, b):
        each.add_argument("--json", action="store_true")
    return parser


def hand(argv):
    if argv[0] == "manual" and "--manual-flag" in argv:
        return 0
'''
SCRIPT = "import argparse\np = argparse.ArgumentParser()\np.add_argument('--keep')\n"
PLAIN = "print('no parser here')\n"
CORE = "def real_function(x):\n    return LIMIT_NAME\n\n\nLIMIT_NAME = 3\nJUDGE_VERSION = \"j15-new-name\"\n"
ADRS = """# Area

## ADR-0001: Old way

Status: Superseded by ADR-0002
Date: 2026-01-01

## ADR-0002: New way

Status: Accepted
Date: 2026-01-02

## ADR-0003: Partly replaced

Status: Superseded by ADR-0002 in its first rule; the rest stands
Date: 2026-01-03
"""
FILES = {"tool/__init__.py": "", "tool/__main__.py": TOOL, "scripts/check.py": SCRIPT, "scripts/plain.py": PLAIN,
         "core.py": CORE, "docs/guide.md": "# Guide\n\n## Setup steps\n\ntext\n", "docs/decisions/area.md": ADRS,
         "tests/test_a.py": "import unittest\n\n\nclass A(unittest.TestCase):\n    def test_a(self):\n        pass\n\n"
                            "    def test_b(self):\n        pass\n", ".gitignore": "runtime.json\n", "runtime.json": "{}"}


def git(cwd, *args) -> str:
    done = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True)
    return done.stdout.strip()


class Project(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "proj"
        self.root.mkdir()
        git(self.root, "init", "-q")
        self.cfg: dict = {}
        self.written: set = set()
        for rel, text in FILES.items():
            self.write(rel, text)

    def write(self, rel: str, text: str):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def found(self, doc: str, rel: str = "README.md", **cfg):
        for old in self.written - {rel}:
            (self.root / old).unlink(missing_ok=True)
        self.written = {rel}
        self.write(rel, doc)
        git(self.root, "add", "-A")
        ctx = Ctx(self.root, doc_check.tracked_files(self.root), {**self.cfg, **cfg})
        return [(f.kind, f.line, f.claim, f.now, f.fix) for f in doc_check.check(ctx, [])]

    def kinds(self, doc: str, rel: str = "README.md", **cfg) -> list:
        return [(k, claim) for k, _, claim, _, _ in self.found(doc, rel, **cfg)]


class LinkAndPathTests(Project):
    def test_links(self):
        cases = [("a link that resolves", "[g](docs/guide.md)\n", []),
                 ("a link to a gone file", "[g](docs/gone.md)\n", [("link", "docs/gone.md")]),
                 ("a link to a heading", "[g](docs/guide.md#setup-steps)\n", []),
                 ("a link to a gone heading", "[g](docs/guide.md#setup-step)\n", [("anchor", "docs/guide.md#setup-step")]),
                 ("a line anchor", "[g](docs/guide.md#L3)\n", []),
                 ("a web link", "[g](https://example.com/x)\n", []),
                 ("a link inside a code span", "`[g](docs/gone.md)`\n", [])]
        for name, doc, want in cases:
            with self.subTest(name):
                self.assertEqual(self.kinds(doc), want)

    def test_a_moved_file_is_named_in_the_fix(self):
        got = self.found("[g](guide.md)\n")
        self.assertEqual([(k, fix) for k, _, _, _, fix in got], [("link", "point the link at docs/guide.md")])

    def test_paths_in_code_spans(self):
        cases = [("an existing file", "`core.py`\n", []),
                 ("a gone file", "`gone/core.py`\n", []),
                 ("a gone file in a folder that exists", "`scripts/gone.py`\n", [("path", "scripts/gone.py")]),
                 ("a gone bare file name", "`gone.py`\n", [("path", "gone.py")]),
                 ("a bare name tracked elsewhere", "`guide.md`\n", []),
                 ("a git-ignored runtime file", "`runtime.json`\n", []),
                 ("prose slash", "`yes/no`\n", []),
                 ("inside a fence", "```\n`scripts/gone.py`\n```\n", [])]
        for name, doc, want in cases:
            with self.subTest(name):
                self.assertEqual(self.kinds(doc), want)

    def test_a_record_is_read_for_links_and_adrs_but_not_for_the_tree_it_cites(self):
        doc = "`scripts/gone.py` and ADR-0099 and [g](gone.md)\n"
        self.assertEqual(self.kinds(doc, "CHANGELOG.md"), [("adr", "ADR-0099"), ("link", "gone.md")])
        self.assertEqual(self.kinds(doc, "notes.md", records=["notes.md"]), [("adr", "ADR-0099"), ("link", "gone.md")])


class AdrTests(Project):
    def test_cited_adrs(self):
        cases = [("one that exists", "See ADR-0002.\n", []),
                 ("one that does not", "See ADR-0042.\n", [("adr", "ADR-0042")]),
                 ("one a later ADR replaced", "See ADR-0001.\n", [("adr", "ADR-0001")]),
                 ("one replaced in part", "See ADR-0003.\n", []),
                 ("a replaced one named as history", "ADR-0001 was replaced by ADR-0002.\n", []),
                 ("a record that cites a replaced one", None, [])]
        for name, doc, want in cases:
            with self.subTest(name):
                if doc is None:
                    self.assertEqual(self.kinds("Supersedes ADR-0001.\n", "docs/decisions/more.md"), [])
                else:
                    self.assertEqual(self.kinds(doc), want)

    def test_the_fix_names_the_replacement_and_the_highest_number(self):
        (kind, _, _, now, fix), = self.found("See ADR-0001.\n")
        self.assertEqual((kind, fix), ("adr", "cite ADR-0002, which replaces it"))
        (_, _, _, now, _), = self.found("See ADR-0042.\n")
        self.assertIn("the highest is ADR-0003", now)

    def test_a_project_with_no_adrs_is_not_checked(self):
        (self.root / "docs/decisions/area.md").unlink()
        self.assertEqual(self.kinds("See ADR-0042.\n"), [])


class CommandTests(Project):
    def test_commands_and_flags(self):
        cases = [("a real command", "`python -m tool alpha --one x`\n", []),
                 ("a gone subcommand", "`python -m tool alpa --one x`\n", [("command", "python -m tool alpa --one x")]),
                 ("a flag of another subcommand", "`python -m tool alpha --two`\n", [("flag", "python -m tool alpha --two")]),
                 ("a flag set on every subcommand", "`python -m tool beta --json`\n", []),
                 ("a negated flag", "`python -m tool beta --no-flip`\n", []),
                 ("a gone flag", "`python -m tool beta --nope`\n", [("flag", "python -m tool beta --nope")]),
                 ("a nested subcommand's flags are not read", "`python -m tool nest kid --any`\n", []),
                 ("a subcommand and flag matched by hand", "`python -m tool manual --manual-flag`\n", []),
                 ("a placeholder in the subcommand", "`python -m tool <command> --one`\n", []),
                 ("brackets after a comment", "`python -m tool alpha [--one X]`\n", []),
                 ("a module that is not the project's", "`python -m unittest discover --nope`\n", []),
                 ("a script with a flag", "`python scripts/check.py --keep`\n", []),
                 ("a script with a gone flag", "`python scripts/check.py --drop`\n", [("flag", "python scripts/check.py --drop")]),
                 ("a script with no parser", "`python scripts/plain.py --anything`\n", []),
                 ("a gone script", "`python scripts/gone.py`\n", [("command", "python scripts/gone.py")]),
                 ("a fenced line", "```\n$ python -m tool alpha --one x --nope  # why\n```\n", [("flag", "python -m tool alpha --one x --nope  # why")]),
                 ("a fenced line that is not python", "```\nls --nope\n```\n", []),
                 ("text after a pipe", "`python -m tool alpha | grep --nope`\n", [])]
        for name, doc, want in cases:
            with self.subTest(name):
                self.assertEqual(self.kinds(doc), want)

    def test_the_fix_offers_the_nearest_name(self):
        (_, _, _, now, fix), = self.found("`python -m tool alpa`\n")
        self.assertEqual((now, fix), ("tool has no subcommand alpa", "use alpha"))
        (_, _, _, now, fix), = self.found("`python -m tool beta --tow`\n")
        self.assertEqual((now, fix), ("`tool beta` has no flag --tow", "use --two"))

    def test_a_gone_script_names_where_that_file_is(self):
        (_, _, _, now, fix), = self.found("`python check.py`\n")
        self.assertEqual((now, fix), ("check.py does not exist; a file of that name is scripts/check.py", "write scripts/check.py"))


class SymbolTests(Project):
    def test_symbols(self):
        cases = [("a call that exists", "`real_function(x)`\n", []),
                 ("a call that is gone", "`gone_function(x)`\n", [("symbol", "gone_function(x)")]),
                 ("a method of a project module", "`core.real_function()`\n", []),
                 ("a gone name in a project module", "`core.gone_function()`\n", [("symbol", "core.gone_function()")]),
                 ("a dotted call of another library", "`os.path.gone_thing()`\n", []),
                 ("a builtin", "`print()`\n", []),
                 ("a word that is not a call", "`gone_function`\n", []),
                 ("a constant, checks off", "`GONE_LIMIT`\n", []),
                 ("a gone constant, checks on", "`GONE_LIMIT`\n", [("symbol", "GONE_LIMIT")]),
                 ("a constant that exists, checks on", "`LIMIT_NAME`\n", [])]
        for name, doc, want in cases:
            with self.subTest(name):
                self.assertEqual(self.kinds(doc, constants="checks on" in name), want)

    def test_a_symbol_named_only_in_docs_is_gone(self):
        self.write("docs/other.md", "`doc_only_name(x)`\n")
        self.assertEqual(self.kinds("`doc_only_name(x)`\n"), [("symbol", "doc_only_name(x)")] * 2)

    def test_the_fix_offers_the_nearest_name(self):
        (_, _, _, _, fix), = self.found("`real_functon(x)`\n")
        self.assertEqual(fix, "use real_function")


class VersionAndCountTests(Project):
    def test_versions(self):
        cfg = {"versions": [{"name": "JUDGE_VERSION", "file": "core.py"}]}
        cases = [("the current value", "JUDGE_VERSION `j15-new-name` ships.\n", []),
                 ("a short form of it", "JUDGE_VERSION j15 ships.\n", []),
                 ("an old value", "JUDGE_VERSION is `j8-old` now.\n", [("version", "JUDGE_VERSION j8-old")]),
                 ("no value", "A judge change bumps `JUDGE_VERSION`.\n", []),
                 ("another word after the name", "JUDGE_VERSION bump, then jump.\n", [])]
        for name, doc, want in cases:
            with self.subTest(name):
                self.assertEqual(self.kinds(doc, **cfg), want)

    def test_counts(self):
        files = {"counts": [{"label": "scripts", "count": "files", "paths": ["scripts/*.py"]}]}
        found = {"counts": [{"label": "unit tests", "dir": "tests"}]}
        heads = {"counts": [{"label": "entries", "count": "headings", "paths": ["docs/decisions/*.md"], "pattern": "^## ADR-\\d+"}]}
        cases = [("headings, right", "3 entries\n", heads, []),
                 ("headings, wrong", "4 entries\n", heads, [("count", "4 entries")]),
                 ("files, right", "2 scripts\n", files, []),
                 ("files, wrong", "5 scripts\n", files, [("count", "5 scripts")]),
                 ("discovered tests, right", "2 unit tests\n", found, []),
                 ("discovered tests, wrong", "1,200 unit tests\n", found, [("count", "1,200 unit tests")]),
                 ("a number of something else", "3 other things\n", found, [])]
        for name, doc, cfg, want in cases:
            with self.subTest(name):
                self.assertEqual(self.kinds(doc, **cfg), want)

    def test_the_fix_gives_the_number(self):
        (_, _, _, now, fix), = self.found("9 unit tests\n", counts=[{"label": "unit tests", "dir": "tests"}])
        self.assertEqual((now, fix), ("the tree has 2 tests unittest discovers in tests", "write 2"))


class MainTests(Project):
    def setUp(self):
        super().setUp()
        self.write("README.md", "See ADR-0042 and `scripts/gone.py`.\n")
        git(self.root, "add", "-A")
        entry = {"root": "proj", "doc_check": {"docs": ["*.md"]}}
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"p": entry}}), encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        patch.start()
        self.addCleanup(patch.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.dispatch(cli.parse(["doc-check", *argv]))
        return code, out.getvalue(), err.getvalue()

    def test_text_and_exit_code(self):
        code, out, _ = self.run_cli("--project", "p")
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), [
            "README.md:1: adr: `ADR-0042` | now: no ADR entry has that number; the highest is ADR-0003 | fix: cite an ADR that exists or remove the claim",
            "README.md:1: path: `scripts/gone.py` | now: no such file or folder | fix: remove the claim or restore the path",
            "2 findings in 1 docs: 1 adr, 1 path"])

    def test_json(self):
        code, out, _ = self.run_cli("--project", "p", "--json")
        data = json.loads(out)
        self.assertEqual((code, data["project"], data["docs"], data["counts"]), (1, "p", 1, {"findings": 2, "adr": 1, "path": 1}))
        self.assertEqual(sorted(data["findings"][0]), ["claim", "file", "fix", "kind", "line", "now"])

    def test_a_clean_project_exits_0_and_paths_narrow_the_docs(self):
        self.write("clean.md", "Nothing to check.\n")
        git(self.root, "add", "-A")
        code, out, _ = self.run_cli("--project", "p", "clean.md")
        self.assertEqual((code, out.strip()), (0, "0 findings in 1 docs"))

    def test_the_project_is_the_one_whose_root_is_here(self):
        code, _, err = self.run_cli()
        self.assertEqual((code, "pass --project" in err), (2, True))
        with contextlib.chdir(self.root):
            self.assertEqual(self.run_cli()[0], 1)

    def test_a_bad_config_or_checkout_exits_2_naming_the_fix(self):
        cases = [("an unknown key", {"docz": []}, "takes only"),
                 ("a block that is not an object", ["x"], "takes only"),
                 ("globs that are a string", {"docs": "*.md"}, "doc_check.docs is a list of globs"),
                 ("a glob that is not a string", {"records": [1]}, "doc_check.records is a list of globs"),
                 ("a version that is not an object", {"versions": ["x"]}, "doc_check.versions entries are"),
                 ("versions that are not a list", {"versions": {"name": "a"}}, "doc_check.versions entries are"),
                 ("a count that is not an object", {"counts": ["x"]}, "doc_check.counts entries are"),
                 ("counts that are not a list", {"counts": 5}, "doc_check.counts entries are"),
                 ("a count with no source", {"counts": [{"label": "tests"}]}, "doc_check.counts entries are"),
                 ("headings with no pattern", {"counts": [{"label": "x", "count": "headings", "paths": []}]}, "\"headings\""),
                 ("headings with a bad pattern", {"counts": [{"label": "x", "count": "headings", "paths": [], "pattern": "("}]}, "\"headings\""),
                 ("constants that are not a flag", {"constants": "yes"}, "doc_check.constants is true or false")]
        for name, block, want in cases:
            with self.subTest(name):
                entry = {"root": "proj", "doc_check": block}
                (self.dir / "projects.json").write_text(json.dumps({"projects": {"p": entry}}), encoding="utf-8")
                code, _, err = self.run_cli("--project", "p")
                self.assertEqual((code, want in err), (2, True), err)
        code, _, err = self.run_cli("--project", "p", "--root", str(self.dir))
        self.assertEqual((code, "not a git checkout" in err), (2, True))

    def test_root_checks_a_worktree_instead(self):
        other = self.dir / "other"
        other.mkdir()
        git(other, "init", "-q")
        (other / "README.md").write_text("`scripts/gone.py`\n", encoding="utf-8")
        (other / "scripts").mkdir()
        git(other, "add", "-A")
        code, out, _ = self.run_cli("--project", "p", "--root", str(other))
        self.assertEqual((code, out.splitlines()[-1]), (1, "1 findings in 1 docs: 1 path"))


if __name__ == "__main__":
    unittest.main()
