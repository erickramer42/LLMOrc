#!/usr/bin/env python3
import argparse
import io
import os
import re
import subprocess
import sys
import tempfile
import tokenize

EXEMPT_PREFIX = ("coach_artifacts/", "probe_logs/", "docs/fixtures/", "gold_tests/")
DIRECTIVE = re.compile(
    r"^(noqa\b|type:\s*ignore|pragma\b|SPDX-|trap:|pylint:|pyright:|mypy:|fmt:\s*(off|on|skip)"
    r"|shellcheck\b|coding[:=]|nosec\b|vim:|-\*-|!)")
ADVICE = ("say it in code: a name, a type, an assert or a test; the why goes in an ADR; "
          "a real trap is one `# trap: <why>` line")


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def kind(path):
    if path.startswith(EXEMPT_PREFIX):
        return None
    name = path.rsplit("/", 1)[-1]
    if name.endswith(".py"):
        return "py"
    if name.endswith(".sh") or path.startswith(".githooks/"):
        return "hash"
    return None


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


def refused(path, text, wanted=None):
    k = kind(path)
    if k is None:
        return []
    found = (scan_py if k == "py" else scan_hash)(text)
    return [(no, t) for no, t in found
            if t and (wanted is None or no in wanted) and not DIRECTIVE.match(t)]


def added_lines(base, head):
    args = ["diff", "--unified=0", "--no-renames", "--diff-filter=AM"]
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


def content(path, head):
    return git("show", f":{path}" if head is None else f"{head}:{path}").decode("utf-8", "replace")


def cmd_check(base, head):
    bad = 0
    for path, wanted in sorted(added_lines(base, head).items()):
        if kind(path) is None or not wanted:
            continue
        for no, t in refused(path, content(path, head), wanted):
            print(f"{path}:{no}: comment: {t[:70]}")
            bad += 1
    if bad:
        print(f"{bad} added comment line(s) that are not a directive or a trap: line. {ADVICE}")
        return 1
    print("comments: no added comment line beyond directives and trap: lines")
    return 0


def cmd_count():
    total = traps = 0
    for name in git("ls-files", "-z").decode().split("\0"):
        if name and kind(name):
            with open(name, encoding="utf-8", errors="replace") as f:
                found = refused(name, f.read())
            total += len(found)
            traps += sum(1 for _, t in found if t.startswith("trap:"))
    print(f"comment_lines: {total}")
    return 0


def selftest():
    cases = [
        ("a.py", "#!/usr/bin/env python3\nx = '# no'\n# note\ny = 1  # noqa: E1\n# trap: t\n",
         [(3, "note")]),
        ("a.sh", "#!/bin/sh\necho $# \"a # b\"\n# note\necho ${#v}\n", [(3, "note")]),
        ("docs/fixtures/x.py", "# kept verbatim\n", []),
        ("a.md", "# heading\n", []),
    ]
    bad = 0
    for path, text, want in cases:
        got = refused(path, text)
        if got != want:
            print(f"selftest {path}: {got} != {want}")
            bad += 1
    with tempfile.TemporaryDirectory() as d:
        def run(*a):
            subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", *a],
                           check=True, capture_output=True)
        run("init", "-q")
        with open(d + "/a.py", "w") as f:
            f.write("a = 1\n")
        run("add", "-A")
        run("commit", "-qm", "a")
        with open(d + "/a.py", "w") as f:
            f.write("a = 1  # old\nb = 2\n# trap: x\n# new\n")
        run("add", "-A")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            nos = [no for no, _ in refused("a.py", content("a.py", None),
                                           added_lines("HEAD", None)["a.py"])]
            if nos != [1, 4]:
                print("selftest staged:", nos)
                bad += 1
        finally:
            os.chdir(cwd)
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
        return cmd_check(a.base, None)
    if a.cmd == "count":
        return cmd_count()
    return selftest()


if __name__ == "__main__":
    sys.exit(main())
