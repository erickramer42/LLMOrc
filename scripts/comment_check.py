#!/usr/bin/env python3
import argparse
import ast
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import tokenize

WIP_ENV = "LLMORCH_WIP_COMMIT"
EXEMPT_PREFIX = ("coach_artifacts/", "probe_logs/", "docs/fixtures/", "gold_tests/")
DIRECTIVE = re.compile(
    r"^(noqa\b|type:\s*ignore|pragma\b|SPDX-|trap:|pylint:|pyright:|mypy:|fmt:\s*(off|on|skip)"
    r"|shellcheck\b|coding[:=]|nosec\b|vim:|-\*-|!|eslint-|@ts-expect-error\b|@ts-ignore\b"
    r"|prettier-ignore\b|/\s*<reference\b)")
ADVICE = ("say it in code: a name, a type, an assert or a test; the why goes in an ADR; "
          "a real trap is one `# trap: <why>` line (`// trap:` in TypeScript)")
ASCII_ADVICE = "use a keyboard character (ASCII) in a comment"
DOC_ADVICE = "a module docstring is one line saying its boundary, or none"
KINDS = {".py": "py", ".sh": "hash", ".ts": "c", ".tsx": "c", ".ps1": "ps", ".yml": "yaml", ".yaml": "yaml"}
CONTROL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")
CONTROL_ADVICE = "remove the control character (only tab, LF and CR are allowed)"
HERE_OPEN = re.compile(r"@(['\"])[ \t]*\r?\n")
SPACING_ADVICE = ("an assignment = outside brackets has one space on each side and a comma has a space "
                  "or a closing bracket after it; a keyword = inside brackets is left alone")
BLOCK_HEADER = re.compile(r"(?:^|\s)[|>][-+0-9]*$")


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def kind(path):
    if path.startswith(EXEMPT_PREFIX):
        return None
    name = path.rsplit("/", 1)[-1]
    if path.startswith(".githooks/"):
        return "hash"
    return KINDS.get(name[name.rfind("."):]) if "." in name else None


def scan_py(text):
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                out.append((tok.start[0], tok.string[1:].strip()))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return out


def scan_hash(text):
    out = []
    for no, raw in enumerate(text.split("\n"), 1):
        quote, i = None, 0
        while i < len(raw):
            c = raw[i]
            if quote:
                if c == "\\":
                    i += 1
                elif c == quote:
                    quote = None
            elif c in "\"'":
                quote = c
            elif c == "#" and (i == 0 or raw[i - 1] in " \t;"):
                out.append((no, raw[i + 1:].strip()))
                break
            i += 1
    return out


def scan_c(text):
    out, i, n, line = [], 0, len(text), 1
    depth, saved, in_tpl = 0, [], False
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
        elif in_tpl:
            if c == "\\":
                line += text.count("\n", i, i + 2)
                i += 2
            elif c == "`":
                in_tpl = False
                i += 1
            elif text.startswith("${", i):
                saved.append(depth)
                depth, in_tpl = 0, False
                i += 2
            else:
                i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append((line, text[i + 2:j].strip()))
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j
            for k, part in enumerate(text[i + 2:j].split("\n")):
                out.append((line + k, part.strip().lstrip("*").strip()))
            line += text.count("\n", i, j)
            i = j + 2
        elif c == "`":
            in_tpl = True
            i += 1
        elif c in "\"'":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            i = j + 1
        elif c == "/" and regex_allowed(text, i):
            i = skip_regex(text, i + 1)
        else:
            if c == "{":
                depth += 1
            elif c == "}":
                if depth == 0 and saved:
                    depth, in_tpl = saved.pop(), True
                else:
                    depth -= 1
            i += 1
    return out


def regex_allowed(text, i):
    j = i - 1
    while j >= 0 and text[j] in " \t":
        j -= 1
    if j < 0 or text[j] in "(,=:[!&|?{};+-*%<>~^\n":
        return True
    return re.search(r"\b(return|typeof|case|in|of)$", text[max(0, j - 7):j + 1]) is not None


def skip_regex(text, i):
    n, in_class = len(text), False
    while i < n and text[i] != "\n":
        c = text[i]
        if c == "\\":
            i += 1
        elif c == "[":
            in_class = True
        elif c == "]":
            in_class = False
        elif c == "/" and not in_class:
            return i + 1
        i += 1
    return i


def scan_ps(text):
    out, i, n, line = [], 0, len(text), 1
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
        elif text.startswith("<#", i):
            j = text.find("#>", i + 2)
            j = n if j < 0 else j
            for k, part in enumerate(text[i + 2:j].split("\n")):
                out.append((line + k, part.strip()))
            line += text.count("\n", i, j)
            i = j + 2
        elif c == "@" and HERE_OPEN.match(text, i):
            end = text.find("\n" + text[i + 1] + "@", i + 2)
            end = n if end < 0 else end + 3
            line += text.count("\n", i, end)
            i = end
        elif c == "`":
            line += text.count("\n", i, i + 2)
            i += 2
        elif c in "\"'":
            j = i + 1
            while j < n:
                if text[j] == "\n":
                    line += 1
                elif c == '"' and text[j] == "`":
                    line += text.count("\n", j, j + 2)
                    j += 1
                elif text[j] == c:
                    break
                j += 1
            i = j + 1
        elif c == "#" and (i == 0 or text[i - 1] in " \t\r\n;(){}|"):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append((line, text[i + 1:j].strip()))
            i = j
        else:
            i += 1
    return out


def scan_yaml(text):
    out, block = [], None
    for no, raw in enumerate(text.split("\n"), 1):
        raw = raw.rstrip("\r")
        indent = len(raw) - len(raw.lstrip(" "))
        if block is not None:
            if not raw.strip() or indent > block:
                continue
            block = None
        quote, i, end = None, 0, len(raw)
        while i < len(raw):
            c = raw[i]
            if quote:
                if c == "\\" and quote == '"':
                    i += 1
                elif c == quote:
                    if quote == "'" and raw[i + 1:i + 2] == "'":
                        i += 1
                    else:
                        quote = None
            elif c in "\"'" and (i == 0 or raw[i - 1] in " \t[{,"):
                quote = c
            elif c == "#" and (i == 0 or raw[i - 1] in " \t"):
                out.append((no, raw[i + 1:].strip()))
                end = i
                break
            i += 1
        code = raw[:end].rstrip()
        if BLOCK_HEADER.search(code):
            prefix = re.match(r"\s*(?:-\s+)*", code).group(0)
            rest = code[len(prefix):]
            bare = "-" in prefix and re.fullmatch(r"[|>][-+0-9]*", rest) is not None
            block = prefix.rstrip().rfind("-") if bare else len(prefix)
    return out


def comments(path, text):
    k = kind(path)
    if k is None:
        return []
    scan = {"py": scan_py, "hash": scan_hash, "c": scan_c, "ps": scan_ps, "yaml": scan_yaml}[k]
    return [(no, t) for no, t in scan(text) if t]


def refused(path, text, wanted=None):
    return [(no, t) for no, t in comments(path, text)
            if (wanted is None or no in wanted) and not DIRECTIVE.match(t)]


def non_ascii(path, text, wanted=None):
    return [(no, t) for no, t in comments(path, text)
            if (wanted is None or no in wanted) and not t.isascii()]


def control_chars(text, wanted=None):
    return [(no, f"U+{ord(c):04X}") for no, line in enumerate(text.split("\n"), 1)
            if wanted is None or no in wanted for c in CONTROL_RE.findall(line)]


def module_doc(text):
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError):
        return None
    if body and isinstance(body[0], ast.Expr):
        value = body[0].value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return body[0].lineno, value.value
    return None


def long_doc(path, text, before=None):
    if kind(path) != "py":
        return None
    doc = module_doc(text)
    if doc is None or len(doc[1].strip().splitlines()) < 2:
        return None
    old = None if before is None else module_doc(before)
    if old is not None and old[1] == doc[1]:
        return None
    return doc[0], len(doc[1].strip().splitlines())


def spacing(path, text, wanted=None):
    if kind(path) != "py":
        return []
    rows = text.split("\n")
    fstart, fend = getattr(tokenize, "FSTRING_START", None), getattr(tokenize, "FSTRING_END", None)
    out, depth, fdepth, lam = [], 0, 0, 0
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == fstart:
                fdepth += 1
            elif tok.type == fend:
                fdepth -= 1
            if fdepth or tok.type != tokenize.OP and tok.type not in (tokenize.NAME, tokenize.NEWLINE):
                continue
            no, col = tok.start
            if tok.type == tokenize.NEWLINE:
                lam = 0
            elif tok.type == tokenize.NAME:
                lam += tok.string == "lambda" and depth == 0
            elif tok.string in "([{":
                depth += 1
            elif tok.string in ")]}":
                depth = max(0, depth - 1)
            elif tok.string == ":" and depth == 0:
                lam = max(0, lam - 1)
            elif tok.string in ("=", ",") and (wanted is None or no in wanted):
                row = rows[no - 1].rstrip("\r")
                before, after = row[col - 1:col], row[col + 1:col + 2]
                if tok.string == ",":
                    gaps = (False, after != "" and not after.isspace() and after not in ")]}\\")
                elif depth == 0 and lam == 0:
                    gaps = (before != "" and not before.isspace(), after not in ("", "\\") and not after.isspace())
                else:
                    gaps = (False, False)
                if any(gaps):
                    lead = " " if gaps[0] else ""
                    tail = " " if gaps[1] else ""
                    lo = max(0, col - 20)
                    old = row[lo:col + 21].strip()
                    new = (row[lo:col] + lead + tok.string + tail + row[col + 1:col + 21]).strip()
                    out.append((no, old, new))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return out


def added_lines(base, head):
    args = ["diff", "--unified=0", "--find-renames", "--break-rewrites", "--diff-filter=AMRC"]
    args += ["--cached", base] if head is None else [base, head]
    files, cur = {}, None
    for row in git(*args).decode("utf-8", "replace").split("\n"):
        if row.startswith("+++ "):
            cur = row[6:] if row.startswith("+++ b/") else None
            if cur:
                files[cur] = set()
        elif row.startswith("@@") and cur:
            m = re.search(r"\+(\d+)(?:,(\d+))?", row)
            start, cnt = int(m.group(1)), int(m.group(2) or 1)
            files[cur].update(range(start, start + cnt))
    return files


def renamed(base, head):
    args = ["diff", "--name-status", "--find-renames", "--break-rewrites", "--diff-filter=RC"]
    args += ["--cached", base] if head is None else [base, head]
    rows = (row.split("	") for row in git(*args).decode("utf-8", "replace").splitlines())
    return {new: old for _, old, new in rows}


def content(path, head):
    return git("show", f":{path}" if head is None else f"{head}:{path}").decode("utf-8", "replace")


def show(t):
    return t.encode("ascii", "backslashreplace").decode()[:70]


def cmd_check(base, head):
    bad = {"comment": 0, "ascii": 0, "doc": 0, "control": 0, "spacing": 0}
    moved = renamed(base, head)
    for path, wanted in sorted(added_lines(base, head).items()):
        if not wanted:
            continue
        text = content(path, head)
        for no, code in control_chars(text, wanted):
            print(f"{path}:{no}: control character {code}")
            bad["control"] += 1
        if kind(path) is None:
            continue
        for no, t in refused(path, text, wanted):
            print(f"{path}:{no}: comment: {show(t)}")
            bad["comment"] += 1
        for no, t in non_ascii(path, text, wanted):
            print(f"{path}:{no}: non-ASCII character in a comment: {show(t)}")
            bad["ascii"] += 1
        for no, old, new in spacing(path, text, wanted):
            print(f"{path}:{no}: spacing: write `{show(new)}`, not `{show(old)}`")
            bad["spacing"] += 1
        try:
            before = content(moved.get(path, path), base)
        except subprocess.CalledProcessError:
            before = None
        found = long_doc(path, text, before)
        if found:
            print(f"{path}:{found[0]}: module docstring of {found[1]} lines")
            bad["doc"] += 1
    if bad["comment"]:
        print(f"{bad['comment']} added comment line(s) that are not a directive or a trap: line. {ADVICE}")
    if bad["ascii"]:
        print(f"{bad['ascii']} added comment line(s) with a non-ASCII character: {ASCII_ADVICE}")
    if bad["doc"]:
        print(f"{bad['doc']} changed module docstring(s) over one line: {DOC_ADVICE}")
    if bad["control"]:
        print(f"{bad['control']} added control character(s): {CONTROL_ADVICE}")
    if bad["spacing"]:
        print(f"{bad['spacing']} added Python line(s) with a spacing slip: {SPACING_ADVICE}")
    if any(bad.values()):
        return 1
    print("comments: no added comment line beyond directives and trap: lines, all ASCII, "
          "no changed module docstring over one line, no control character, no spacing slip")
    return 0


def cmd_count():
    total = traps = ascii_bad = docs = slips = 0
    for name in git("ls-files", "-z").decode().split("\0"):
        if name and kind(name):
            with open(name, encoding="utf-8", errors="replace") as f:
                text = f.read()
            found = refused(name, text)
            total += len(found)
            traps += sum(1 for _, t in found if t.startswith("trap:"))
            ascii_bad += len(non_ascii(name, text))
            docs += long_doc(name, text) is not None
            slips += len(spacing(name, text))
    print(f"spacing_slips: {slips}")
    print(f"comment_lines: {total}")
    print(f"non_ascii_comment_lines: {ascii_bad}")
    print(f"multi_line_module_docstrings: {docs}")
    return 0


SCAN_CASES = [
    ("a.py", "#!/usr/bin/env python3\nx = '# no'\n# note\ny = 1  # noqa: E1\n# trap: t\n",
     [(3, "note")]),
    ("a.sh", "#!/bin/sh\necho $# \"a # b\"\n# note\necho ${#v}\n", [(3, "note")]),
    ("docs/fixtures/x.py", "# kept verbatim\n", []),
    ("a.md", "# heading\n", []),
    ("web/a.ts",
     "const u = \"http://x\"; // why\n"
     "const t = `a // b ${x /* c */} d`;\n"
     "const r = /[\"'\\/]/g; // after\n"
     "/* one\n * two */\n"
     "// eslint-disable-next-line x\n// @ts-expect-error y\n// @ts-ignore\n// prettier-ignore\n"
     "/// <reference types=\"vite/client\" />\n"
     "const s = 'it\\'s // no';\n// trap: t\n",
     [(1, "why"), (2, "c"), (3, "after"), (4, "one"), (5, "two")]),
    ("web/a.ts", "const a = `x ${`y // z`} // w`; // k\nconst q = a / b; // c / d\n",
     [(1, "k"), (2, "c / d")]),
    ("web/a.ts", "const a = `l1\n// not\nl3`;\n// real\n", [(4, "real")]),
    ("web/a.tsx", "const e = <p>{/* note */}</p>;\n", [(1, "note")]),
    ("scripts/a.ps1",
     "$a = 'it''s # no'  # why\n$b = \"x `\" # no\"\n<# block\nmore #>\n# trap: t\n"
     "$h = @'\nit's # in here\n'@\nWrite-Host a#b\n#note\n$c = 'a'''  # why3\n",
     [(1, "why"), (3, "block"), (4, "more"), (10, "note"), (11, "why3")]),
    (".github/a.yml",
     "name: a # why\nrun: echo \"x # no\"\nmsg: 'it''s # no'\nk: |\n  # data\n  more\n"
     "next: 1 # after\nitems:\n  - a: |\n      # data2\n    b: 2 # b\n  - |\n    # data3\n"
     "  - c\n# trap: t\nurl: http://x/#frag\nd: don't # why2\n",
     [(1, "why"), (7, "after"), (11, "b"), (17, "why2")]),
    ("deploy/a.yaml", "a: 1 # note\n", [(1, "note")]),
]
ASCII_CASES = [
    ("a.py", "x = 1  # café\ny = 'café'\n# trap: café\n# plain\n",
     [(1, "café"), (3, "trap: café")]),
    ("web/a.ts", "// a — b\nconst s = '—';\n", [(1, "a — b")]),
]
SPACING_CASES = [
    ("STOP_LOG =Path(x)\n", None, [(1, "STOP_LOG = Path(x)")]),
    ("    pull =pull if p else q\n", None, [(1, "pull = pull if p else q")]),
    ("pull= pull\n", None, [(1, "pull = pull")]),
    ("pull=pull\n", None, [(1, "pull = pull")]),
    ("x: int=1\n", None, [(1, "x: int = 1")]),
    ("def f():\n    return self.host,self.origin\n", None, [(2, "return self.host, self.origin")]),
    ("check([a]),_pushed(b)\n", None, [(1, "check([a]), _pushed(b)")]),
    ("a,b = c\n", None, [(1, "a, b = c")]),
    ("f(a,\n  b,c)\n", None, [(2, "b, c)")]),
    ("x = {1:2,3:4}\n", None, [(1, "x = {1:2, 3:4}")]),
    ("x = [1,\n     2,\n]\nt = (1,)\nu = [(1,2)]\n", None, [(5, "u = [(1, 2)]")]),
    ("x = 1\ny = x == 2\nz = x != 3\nx += 1\nif (n := 2) > 1:\n    pass\n", None, []),
    ("f(a=1, b = 2)\nclass A(metaclass=M):\n    pass\n@d(a=1)\ndef g(a, b=1, *, c: int=2):\n    pass\n",
     None, []),
    ("x = [dict(a=1) for k in v]\ny = {**d, 'k': dict(a=1)}\n", None, []),
    ("f = lambda a=1, b=2: a\n", None, []),
    ("f = lambda a=lambda: 1, b=2: a\n", None, []),
    ("f = lambda a,b: a\n", None, [(1, "f = lambda a, b: a")]),
    ("from a import b,\\\n    c\n", None, []),
    ("s = 'a=b,c'\nt = \"x =y,z\"\nu = '''a=b,c\nd=e,f'''\n", None, []),
    ("s = f'{a=},{b}'\nt = f'{x,y}={z}'\nu = f'{f(a=1)}'\n", None, []),
    ("s = f'{n:,}{x:=^9}'\n", None, []),
    ("x = 1  # a=b,c\n", None, []),
    ("x = \\\n    1\ny = (1 +\n     2)\n", None, []),
    ("a =1\nb =2\nc = 3\nd =4\n", {2, 4}, [(2, "b = 2"), (4, "d = 4")]),
    ("x =\n", None, []),
]


def spacing_fixes(text, wanted=None):
    return [(no, new) for no, _, new in spacing("a.py", text, wanted)]


DOC_CASES = [
    ("a.py", '"""one\ntwo"""\nx = 1\n', None, (1, 2)),
    ("a.py", '"""\nbody\n"""\n', None, None),
    ("a.py", '"""one"""\n', None, None),
    ("a.py", "x = 1\n", None, None),
    ("a.py", '#!/usr/bin/env python3\n"""one\ntwo\nthree"""\n', None, (2, 3)),
    ("a.py", '"""one\ntwo"""\n', '"""one\ntwo"""\nold = 1\n', None),
    ("a.py", '"""one\ntwo"""\n', '"""one\nchanged"""\n', (1, 2)),
    ("a.ts", '"""one\ntwo"""\n', None, None),
]


def selftest_git():
    bad = 0
    with tempfile.TemporaryDirectory() as d:
        def run(*a):
            subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", *a],
                           check=True, capture_output=True)

        def write(name, text):
            with open(f"{d}/{name}", "w", encoding="utf-8", newline="\n") as f:
                f.write(text)

        def staged():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                return cmd_check("HEAD", None), out.getvalue()

        run("init", "-q")
        write("a.py", "a = 1\n")
        write("b.py", '"""one\ntwo"""\nb = 1\n')
        run("add", "-A")
        run("commit", "-qm", "a")
        write("a.py", "a = 1  # old\nb = 2\n# trap: x\n# new\n")
        run("add", "-A")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            nos = [no for no, _ in refused("a.py", content("a.py", None),
                                           added_lines("HEAD", None)["a.py"])]
            if nos != [1, 4]:
                print("selftest staged:", nos)
                bad += 1
            write("a.py", "a = 1\n")
            write("b.py", '"""one\ntwo"""\nb = 2\n')
            run("add", "-A")
            if staged()[0] != 0:
                print("selftest unchanged docstring:", staged())
                bad += 1
            write("c.py", '"""one\ntwo"""\nc = 1\n')
            write("b.py", '"""one\nchanged"""\nb = 2\n')
            run("add", "-A")
            rc, out = staged()
            if rc != 1 or "c.py:1: module docstring of 2 lines" not in out \
                    or "b.py:1: module docstring of 2 lines" not in out:
                print("selftest changed docstring:", rc, out)
                bad += 1
            write("e.txt", "ok\tfine\r\nbad\x1bhere\n")
            run("add", "e.txt")
            rc, out = staged()
            if rc != 1 or "e.txt:2: control character U+001B" not in out or "e.txt:1" in out:
                print("selftest control character:", rc, out)
                bad += 1
            run("rm", "-qf", "--cached", "e.txt")
            write("d.py", "# old\nd = 1\n")
            run("add", "-A")
            run("commit", "-qm", "d")
            os.mkdir("pkg")
            run("mv", "d.py", "pkg/d.py")
            if added_lines("HEAD", None).get("pkg/d.py"):
                print("selftest exact rename:", added_lines("HEAD", None))
                bad += 1
            write("pkg/d.py", "# old\nd = 1\nd = 2\n")
            run("add", "-A")
            if added_lines("HEAD", None).get("pkg/d.py") != {3} or renamed("HEAD", None) != {"pkg/d.py": "d.py"}:
                print("selftest edited rename:", added_lines("HEAD", None), renamed("HEAD", None))
                bad += 1
        finally:
            os.chdir(cwd)
    return bad


def selftest():
    bad = 0
    for path, text, want in SCAN_CASES:
        got = refused(path, text)
        if got != want:
            print(f"selftest {path}: {got} != {want}")
            bad += 1
    for path, text, want in ASCII_CASES:
        got = non_ascii(path, text)
        if got != want:
            print(f"selftest ascii {path}: {got} != {want}")
            bad += 1
    for text, wanted, want in SPACING_CASES:
        got = spacing_fixes(text, wanted)
        if got != want:
            print(f"selftest spacing {text!r}: {got} != {want}")
            bad += 1
    if spacing("a.ts", "x =1\n") or spacing("docs/fixtures/a.py", "x =1\n"):
        print("selftest spacing: a non-Python or exempt file was read")
        bad += 1
    for path, text, before, want in DOC_CASES:
        got = long_doc(path, text, before)
        if got != want:
            print(f"selftest docstring {path}: {got} != {want}")
            bad += 1
    bad += selftest_git()
    print("selftest: ok" if not bad else f"selftest: {bad} failed")
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description="Refuse added comment lines beyond directives "
                                             "and one-line `# trap:` notes.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("base")
    c.add_argument("head")
    s = sub.add_parser("staged")
    s.add_argument("base", nargs="?", default="HEAD")
    sub.add_parser("count")
    sub.add_parser("selftest")
    a = ap.parse_args()
    if a.cmd == "check":
        return cmd_check(a.base, a.head)
    if a.cmd == "staged":
        if os.environ.get(WIP_ENV) == "1":
            print(f"comment_check: skipped, the runner's WIP commit ({WIP_ENV}=1)")
            return 0
        return cmd_check(a.base, None)
    if a.cmd == "count":
        return cmd_count()
    return selftest()


if __name__ == "__main__":
    sys.exit(main())
