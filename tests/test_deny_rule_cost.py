"""Each shipped deny rule's own cost: every pattern of every rule, and the hook's own patterns, searched over lines of its trigger words stays under the bound."""

import clean_env  # noqa: F401  # isort: skip
import json
import re
import tempfile
import time
import unittest
from pathlib import Path

from plugin.hooks import deny_rules
from tasks import dispatch_deny
from tests.dispatch_fakes import make_config

ROOT = Path(__file__).resolve().parent.parent
BOUND_S = 0.050
RUNS = 3
LINE = 512
LINES = 16
JOINS = (" ", "-", "/", "'", '"', "=", ":")
FILES = ["plugin/hooks/deny.example.json", *sorted(p.relative_to(ROOT).as_posix() for p in ROOT.glob("profiles/*/*deny*.json"))]


def words(pattern: str) -> list:
    bare = re.sub(r"\\[A-Za-z]|\(\?[A-Za-z-]+[:)]", " ", pattern)
    return list(dict.fromkeys(re.findall(r"[A-Za-z][\w.-]+", bare))) or ["git"]


def texts(pattern: str) -> list:
    out = []
    for join in JOINS:
        line = join.join(words(pattern))
        line = (line + join) * (LINE // (len(line) + 1) + 1)
        out.append("\n".join([line[:LINE]] * LINES))
    return out


def job_rules(root: Path) -> list:
    cfg = make_config(root)
    rules = {}
    for kw in ({"branch": "dispatch/x"}, {"safety": True, "batch": True}, {"report": True}):
        for rule in dispatch_deny.merged(cfg, **kw)["rules"]:
            rules.setdefault(rule["id"], rule)
    path = root / "job-deny.json"
    path.write_text(json.dumps({"rules": list(rules.values())}), encoding="utf-8")
    return deny_rules.load_rules(path)


def patterns(root: Path) -> list:
    out = [(f"deny_rules.{name}", value) for name, value in sorted(vars(deny_rules).items())
           if isinstance(value, re.Pattern)]
    sets = [("tasks/dispatch_deny.py", job_rules(root))] + [(name, deny_rules.load_rules(ROOT / name)) for name in FILES]
    for where, rules in sets:
        for rule in rules:
            for key in ("match", "unless", "unless_whole", "cwd"):
                value = getattr(rule, key)
                if value is not None:
                    out.append((f"{where} {rule.id} {key}", value))
    return out


CALIBRATION = re.compile(r"(?i)\bgit\b[^\n;&|]*\bconfig\b[^\n;&|]*\s--worktree\b|zzz\d+")
CALIBRATION_TEXT = "gh api -f x/reviews git config\n" * 400
DEV_MACHINE_CALIBRATION_S = 0.010


def slowdown() -> float:
    """How many times slower than the development machine this runner reads a fixed, linear reference loop (1 when as fast
    or faster), so the bound scales with the runner and not with a raised constant."""
    best = float("inf")
    for _ in range(5):
        start = time.perf_counter()
        for _ in range(20):
            CALIBRATION.search(CALIBRATION_TEXT)
        best = min(best, time.perf_counter() - start)
    return max(1.0, best / DEV_MACHINE_CALIBRATION_S)


def grown(pattern: "re.Pattern[str]", factor: int) -> float:
    """The slowest read of the trigger texts at factor times the line length, over the read at the base length."""
    times = []
    for scale in (1, factor):
        worst = 1e-9
        for text in texts(pattern.pattern):
            line = text.split("\n")[0]
            long = "\n".join([(line * scale)[:LINE * scale]] * LINES)
            for _ in range(RUNS):
                start = time.perf_counter()
                pattern.search(long)
                worst = max(worst, time.perf_counter() - start)
        times.append(worst)
    return times[1] / times[0]


def cost(pattern: "re.Pattern[str]", whole: bool) -> float:
    """The slowest of RUNS reads of each trigger text, a full match for an unless_whole pattern and a search for any other,
    as the hook reads each."""
    read = pattern.fullmatch if whole else pattern.search
    worst = 0.0
    for text in texts(pattern.pattern):
        for _ in range(RUNS):
            start = time.perf_counter()
            read(text)
            worst = max(worst, time.perf_counter() - start)
    return worst


class RuleCost(unittest.TestCase):
    def test_each_shipped_pattern_reads_its_trigger_words_under_the_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            found = patterns(Path(tmp))
        self.assertGreater(len({name.split(" ")[0] for name, _ in found}), len(FILES))
        bound = BOUND_S * slowdown()
        for name, pattern in found:
            with self.subTest(name):
                spent = cost(pattern, name.endswith(" unless_whole"))
                self.assertLess(spent, bound, f"{name} took {spent * 1000:.1f} ms on its trigger words: rewrite the "
                                              "regular expression so no part of it backtracks over the line")

    def test_each_push_rule_reads_a_line_of_repeated_git_push_under_the_bound(self):
        """A line of git push said again and again, short enough for the hook to read, starts a match at every git; a rule
        that takes back its reach to each later push reads it in cubic time."""
        line = "git push " * 220
        self.assertLess(len(line), deny_rules.MAX_SIMPLE)
        with tempfile.TemporaryDirectory() as tmp:
            found = [(n, p) for n, p in patterns(Path(tmp)) if n.endswith(" match") and re.search(r"push\\b", p.pattern)]
        names = {n.split(" ")[1] for n, _ in found}
        self.assertLessEqual({"force-push", "push-main-or-tags", "job-no-trunk-or-tag-push"}, names)
        bound = BOUND_S * slowdown()
        for name, pattern in found:
            with self.subTest(name):
                worst = 0.0
                for _ in range(RUNS):
                    start = time.perf_counter()
                    pattern.search(line)
                    worst = max(worst, time.perf_counter() - start)
                self.assertLess(worst, bound, f"{name} took {worst * 1000:.1f} ms on a line of repeated git push: read the "
                                              "push from its command's start so no later git or push is tried again")

    def test_the_review_and_worktree_config_rules_read_in_linear_time(self):
        """A line four times as long reads in under ten times the time (a linear read is about four, a quadratic one sixteen)."""
        with tempfile.TemporaryDirectory() as tmp:
            found = [(n, p) for n, p in patterns(Path(tmp))
                     if n.startswith("tasks/dispatch_deny.py") and n.endswith(" match")
                     and any(r in n for r in ("job-no-api-reviews", "job-no-worktree-config"))]
        self.assertEqual(len(found), 2)
        for name, pattern in found:
            with self.subTest(name):
                ratio = grown(pattern, 4)
                self.assertLess(ratio, 10, f"{name} took {ratio:.1f} times as long on a line four times as long")


if __name__ == "__main__":
    unittest.main()
