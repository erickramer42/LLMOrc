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
        for name, pattern in found:
            with self.subTest(name):
                spent = cost(pattern, name.endswith(" unless_whole"))
                self.assertLess(spent, BOUND_S, f"{name} took {spent * 1000:.1f} ms on its trigger words: rewrite the "
                                                "regular expression so no part of it backtracks over the line")


if __name__ == "__main__":
    unittest.main()
