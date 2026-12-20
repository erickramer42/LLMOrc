"""Tests of scripts/docs_ref.py: the command reference's rendering and width."""
import clean_env  # noqa: F401  # isort: skip
import argparse
import contextlib
import importlib.util
import io
import os
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("docs_ref", ROOT / "scripts" / "docs_ref.py")
docs_ref = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(docs_ref)


def toy_parser():
    parser = argparse.ArgumentParser(prog="toy", description="A toy command. " + "word " * 30)
    sub = parser.add_subparsers(dest="command")
    first = sub.add_parser("first", help="the first")
    first.add_argument("--flag", help="a flag")
    nested = first.add_subparsers(dest="inner")
    nested.add_parser("leaf", help="a leaf")
    sub.add_parser("second", help="the second")
    return parser


class DocsRefTests(unittest.TestCase):
    def test_walk_reaches_every_subcommand_in_order(self):
        names = [name for name, _ in docs_ref.walk(toy_parser(), "toy")]
        self.assertEqual(names, ["toy", "toy first", "toy first leaf", "toy second"])

    def test_render_ignores_the_terminal_width_and_restores_it(self):
        texts = []
        for columns in ("40", "200", None):
            with mock.patch.dict(os.environ, {} if columns is None else {"COLUMNS": columns}):
                if columns is None:
                    os.environ.pop("COLUMNS", None)
                texts.append(docs_ref.render([toy_parser()]))
                self.assertEqual(os.environ.get("COLUMNS"), columns)
        self.assertEqual(texts[0], texts[1])
        self.assertEqual(texts[1], texts[2])
        self.assertTrue(all(len(line) <= int(docs_ref.COLUMNS) for line in texts[0].splitlines()[2:]))

    def test_render_shape(self):
        text = docs_ref.render([toy_parser()])
        self.assertTrue(text.startswith("Each command"))
        self.assertIn("\n== toy first leaf\n\nusage: toy first leaf [-h]\n", text)
        self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"))
        self.assertFalse(any(line != line.rstrip() for line in text.splitlines()))

    def test_main_prints_the_reference_and_refuses_arguments(self):
        out = io.StringIO()
        with mock.patch.object(docs_ref, "load_parsers", return_value=[toy_parser()]), contextlib.redirect_stdout(out):
            self.assertEqual(docs_ref.main([]), 0)
        self.assertEqual(out.getvalue(), docs_ref.render([toy_parser()]))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(docs_ref.main(["write"]), 2)


if __name__ == "__main__":
    unittest.main()
