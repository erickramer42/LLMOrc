"""unslop's code patterns on source text: each case names the line and the rule, or none."""

import sys
import unittest
import warnings
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import prose_tells, unslop_code  # noqa: E402

R, S, D, T, W = ("restating-comment", "swallowed-exception", "debug-print", "todo-without-issue",
                 "forwarding-wrapper")

PYTHON = {
    "counter comment": ("# increment the counter\ncounter += 1\n", [(1, R)]),
    "loop comment": ("# loop over items\nfor item in items:\n    pass\n", [(1, R)]),
    "return comment": ("def f():\n    # return the result\n    return result\n", [(2, R)]),
    "a why is kept": ("# retry once: the first call warms the cache\nfetch()\n", []),
    "extra words are a why": ("# set the timeout so a hung socket gives up\ntimeout = 5\n", []),
    "directive kept": ("# trap: sorted needs a key\nitems.sort()\n", []),
    "trailing comment kept": ("counter += 1  # increment the counter\n", []),
    "bare except pass": ("try:\n    f()\nexcept:\n    pass\n", [(3, S)]),
    "catch-all continue": ("for x in y:\n    try:\n        f(x)\n    except Exception:\n        continue\n", [(4, S)]),
    "tuple with catch-all": ("try:\n    f()\nexcept (OSError, Exception):\n    pass\n", [(3, S)]),
    "catch-all that logs": ("try:\n    f()\nexcept Exception:\n    log.warning('x')\n", []),
    "catch-all that prints": ("try:\n    f()\nexcept Exception:\n    print('x')\n", []),
    "catch-all that raises": ("try:\n    f()\nexcept Exception:\n    raise\n", []),
    "bound name used": ("try:\n    f()\nexcept Exception as exc:\n    return str(exc)\n", []),
    "narrow catch": ("try:\n    f()\nexcept OSError:\n    pass\n", []),
    "debug text": ('print("DEBUG here")\n', [(1, D)]),
    "equals spec": ('print(f"{x=}")\n', [(1, D)]),
    "equals spec with conversion": ('print(f"{x=!r}")\n', [(1, D)]),
    "equals spec with format": ('print(f"{x=:>4}")\n', [(1, D)]),
    "equals spec with spaces": ('print(f"{x = }")\n', [(1, D)]),
    "equals spec after text": ('print(f"state {self.n=}")\n', [(1, D)]),
    "label then field": ('print(f"file={path}")\n', []),
    "label then field, same name": ('print(f"x={x}")\n', []),
    "label then field, other name": ('print(f"saved to path={out} ok")\n', []),
    "breakpoint": ("breakpoint()\n", [(1, D)]),
    "pdb": ("import pdb\npdb.set_trace()\n", [(2, D)]),
    "real print": ('print("usage: tool <file>")\n', []),
    "bare todo": ("# TODO tidy this\nx = 1\n", [(1, T)]),
    "fixme": ("x = 1  # FIXME later\n", [(1, T)]),
    "todo with issue": ("# TODO(#123): tidy\nx = 1\n", []),
    "todo with url": ("# FIXME https://github.com/o/r/issues/9\nx = 1\n", []),
    "todo with ticket": ("# TODO ABC-12\nx = 1\n", []),
    "forwarding": ("def run(a, b=1, *args, **kw):\n    return real(a, b, *args, **kw)\n", [(1, W)]),
    "forwarding method": ("class C:\n    def go(self, x):\n        return self._inner.go(x)\n", [(2, W)]),
    "forwarding with docstring": ('def run(a):\n    """Run."""\n    real(a)\n', [(1, W)]),
    "changes an argument": ("def run(a):\n    return real(a, 1)\n", []),
    "reorders arguments": ("def run(a, b):\n    return real(b, a)\n", []),
    "decorated": ("@cache\ndef run(a):\n    return real(a)\n", []),
    "no parameters": ("def run():\n    return real()\n", []),
    "more than a call": ("def run(a):\n    log(a)\n    return real(a)\n", []),
}

CPP = {
    "return comment": ("int f() {\n    // return the result\n    return result;\n}\n", [(2, R)]),
    "loop comment": ("// loop over items\nfor (auto& i : items) {\n}\n", [(1, R)]),
    "a why is kept": ("// the device reports twice on reconnect\nreset();\n", []),
    "catch all empty": ("void f() {\n    try { g(); } catch (...) {}\n}\n", [(2, S)]),
    "catch exception, a comment only": ("try {\n} catch (const std::exception&) {\n    // ignore\n}\n", [(2, S)]),
    "catch that warns": ('catch (...) {\n    qWarning() << "x";\n}\n', []),
    "catch that rethrows": ("catch (...) {\n    throw;\n}\n", []),
    "catch that uses it": ("catch (const std::exception& e) {\n    report(e.what());\n}\n", []),
    "catch specific": ("catch (const Foo&) {}\n", []),
    "qDebug": ("qDebug() << x;\n", [(1, D)]),
    "cerr debug": ('std::cerr << "DEBUG: x" << x;\n', [(1, D)]),
    "real cerr": ('std::cerr << "usage: tool\n";\n', []),
    "bare todo": ("// TODO fix\nint x;\n", [(1, T)]),
    "block todo": ("/* FIXME */\nint x;\n", [(1, T)]),
    "todo with issue": ("// TODO(#12) fix\nint x;\n", []),
    "forwarding": ("int Foo::size(int a, int b) const { return impl(a, b); }\n", [(1, W)]),
    "forwarding over lines": ("void Foo::go(int a)\n{\n    inner(a);\n}\n", [(1, W)]),
    "changes an argument": ("int f(int a) { return g(a + 1); }\n", []),
    "a branch": ("else if (x) { return g(x); }\n", []),
}

SLOP = {
    "marketing word": ("A robust and seamless tool.\n", [(1, "robust"), (1, "seamless")]),
    "fenced block skipped": ("```\nrobust\n```\n", []),
    "code span skipped": ("The `robust` flag is plain.\n", []),
    "quote skipped": ("> a robust claim\n", []),
    "plain prose": ("It checks each line.\n", []),
}


def found(ext: str, text: str):
    return sorted((f.line, f.rule) for f in unslop_code.scan(ext, text))


class CodePatterns(unittest.TestCase):
    def test_each_pattern(self):
        for ext, table in ((".py", PYTHON), (".cpp", CPP)):
            for name, (text, want) in table.items():
                with self.subTest(ext=ext, case=name):
                    self.assertEqual(found(ext, text), sorted(want))

    def test_languages_by_extension(self):
        text = "catch (...) {}\n"
        self.assertEqual([r for _, r in found(".cc", text)], [S])
        self.assertEqual([r for _, r in found(".hpp", text)], [S])
        self.assertEqual(found(".txt", text), [])
        self.assertEqual(found(".py", "def broken(:\n    pass\n"), [])

    def test_a_bad_escape_in_the_source_prints_no_warning(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            hits = unslop_code.scan(".py", 'x = "\\m"\ntry:\n    f()\nexcept:\n    pass\n')
        self.assertEqual(caught, [])
        self.assertEqual([h.rule for h in hits], [S])

    def test_prose_words(self):
        for name, (text, want) in SLOP.items():
            with self.subTest(case=name):
                self.assertEqual(sorted((n, w) for n, w, _ in prose_tells.prose_hits(text)), sorted(want))

    def test_every_rule_has_a_fix(self):
        for rule in (R, S, D, T, W):
            self.assertIn(rule, unslop_code.FIX)


if __name__ == "__main__":
    unittest.main()
