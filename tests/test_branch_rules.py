"""Tests of scripts/branch_rules.py: the ruleset JSON shape, the apply command and the live check's verdicts (ADR-0182)."""
import clean_env  # noqa: F401  # isort: skip
import contextlib
import copy
import importlib.util
import io
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("branch_rules", ROOT / "scripts" / "branch_rules.py")
branch_rules = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(branch_rules)

REPO = "acme/widget"
DEV = {
    "name": "job-isolation-dev",
    "target": "branch",
    "enforcement": "active",
    "conditions": {"ref_name": {"include": ["refs/heads/dev"], "exclude": []}},
    "bypass_actors": [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}],
    "rules": [
        {"type": "deletion"},
        {"type": "non_fast_forward"},
        {"type": "pull_request", "parameters": {
            "required_approving_review_count": 0, "dismiss_stale_reviews_on_push": False,
            "require_code_owner_review": False, "require_last_push_approval": False,
            "required_review_thread_resolution": False}},
        {"type": "required_status_checks", "parameters": {
            "strict_required_status_checks_policy": False, "do_not_enforce_on_create": False,
            "required_status_checks": [{"context": "ci-ok", "integration_id": 15368},
                                       {"context": "prose", "integration_id": 15368}]}},
    ],
}


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout=stdout, stderr=stderr)


class FakeGh:
    """Answers the check's read-only gh api calls from a dict of live rulesets by id, and records each call."""

    def __init__(self, live, admins=("acme",), fail=None):
        self.live, self.admins, self.fail, self.calls = live, admins, fail, []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        assert cmd[:2] == ["gh", "api"] and len(cmd) == 3, cmd
        path = cmd[2]
        if self.fail and self.fail in path:
            return done(code=1, stderr="HTTP 404")
        if path == f"repos/{REPO}/rulesets":
            return done(json.dumps([{"id": i, "name": r["name"]} for i, r in self.live.items()]))
        if path.startswith(f"repos/{REPO}/rulesets/"):
            return done(json.dumps(self.live[int(path.rsplit("/", 1)[1])]))
        if path.startswith(f"repos/{REPO}/collaborators?permission=admin"):
            return done(json.dumps([{"login": a} for a in self.admins]))
        raise AssertionError(path)


def both():
    return {1: branch_rules.ruleset("main"), 2: branch_rules.ruleset("dev")}


class RulesetShapeTests(unittest.TestCase):
    def test_dev_shape_is_pinned(self):
        self.assertEqual(branch_rules.ruleset("dev"), DEV)

    def test_main_differs_from_dev_only_in_name_and_ref(self):
        want = copy.deepcopy(DEV)
        want["name"] = "job-isolation-main"
        want["conditions"]["ref_name"]["include"] = ["refs/heads/main"]
        self.assertEqual(branch_rules.ruleset("main"), want)

    def test_unknown_branch_is_refused(self):
        with self.assertRaises(ValueError):
            branch_rules.ruleset("release")

    def test_json_command_prints_the_body_alone(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(branch_rules.main(["json", "--branch", "dev"]), 0)
        self.assertEqual(json.loads(buf.getvalue()), DEV)

    def test_show_prints_both_and_the_apply_commands_and_runs_no_gh(self):
        calls = []
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = branch_rules.main(["show", "--repo", REPO], run=lambda *a, **k: calls.append(a) or done())
        self.assertEqual((code, calls), (0, []))
        out = buf.getvalue()
        for branch in ("main", "dev"):
            self.assertIn(f"# job-isolation-{branch}", out)
            self.assertIn(f"python scripts/branch_rules.py json --branch {branch} | gh api --method POST "
                          f"repos/{REPO}/rulesets --input -", out)

    def test_origin_repo_parses_https_and_ssh(self):
        urls = ("https://github.com/acme/widget.git", "git@github.com:acme/widget.git", "https://github.com/acme/widget")
        for url in urls:
            self.assertEqual(branch_rules.origin_repo(lambda *a, u=url, **k: done(u + "\n")), REPO)
        self.assertIsNone(branch_rules.origin_repo(lambda *a, **k: done("https://example.com/x/y\n")))


class LiveCheckTests(unittest.TestCase):
    def run_check(self, live, **kw):
        return branch_rules.check(REPO, FakeGh(live, **kw))

    def test_both_standing_pass(self):
        self.assertEqual(self.run_check(both()), [])

    def test_missing_ruleset_fails_with_the_apply_command(self):
        found = self.run_check({1: branch_rules.ruleset("main")})
        self.assertEqual(len(found), 1)
        self.assertIn("job-isolation-dev: missing", found[0])
        self.assertIn(branch_rules.apply_command(REPO, "dev"), found[0])

    def test_looser_rulesets_fail(self):
        def edit(fn):
            live = both()
            fn(live[2])
            return self.run_check(live)
        cases = [
            ("evaluate only", lambda r: r.update(enforcement="evaluate"), "enforcement"),
            ("extra bypass", lambda r: r["bypass_actors"].append(
                {"actor_id": 4, "actor_type": "RepositoryRole", "bypass_mode": "always"}), "bypass actors"),
            ("no bypass mode", lambda r: r["bypass_actors"][0].update(bypass_mode="pull_request"), "bypass actors"),
            ("no deletion rule", lambda r: r["rules"].pop(0), "no deletion rule"),
            ("no force push rule", lambda r: r["rules"].pop(1), "no non_fast_forward rule"),
            ("no pull request rule", lambda r: r["rules"].pop(2), "no pull_request rule"),
            ("check from any app", lambda r: r["rules"][3]["parameters"]["required_status_checks"][0].pop(
                "integration_id"), "ci-ok from app 15368 is missing"),
            ("check dropped", lambda r: r["rules"][3]["parameters"]["required_status_checks"].pop(1), "prose"),
            ("not on create", lambda r: r["rules"][3]["parameters"].update(do_not_enforce_on_create=True),
             "do_not_enforce_on_create"),
            ("ref excluded", lambda r: r["conditions"]["ref_name"].update(exclude=["refs/heads/dev"]), "does not match"),
        ]
        for label, fn, text in cases:
            with self.subTest(label):
                found = edit(fn)
                self.assertTrue(found and all("job-isolation-dev" in f for f in found), found)
                self.assertIn(text, " ".join(found))

    def test_stricter_rulesets_pass(self):
        live = both()
        rules = live[2]["rules"]
        rules[2]["parameters"].update(required_approving_review_count=1, require_last_push_approval=True)
        rules[3]["parameters"]["required_status_checks"].append({"context": "image", "integration_id": 15368})
        rules[3]["parameters"]["strict_required_status_checks_policy"] = True
        rules.append({"type": "required_linear_history"})
        self.assertEqual(self.run_check(live), [])

    def test_a_second_admin_fails(self):
        found = self.run_check(both(), admins=("acme", "job-bot"))
        self.assertEqual(len(found), 1)
        self.assertIn("job-bot", found[0])

    def test_unreadable_is_a_failure(self):
        for fail in ("rulesets", "rulesets/2", "collaborators"):
            with self.subTest(fail):
                found = self.run_check(both(), fail=fail)
                self.assertEqual(len(found), 1)
                self.assertIn("cannot read the live rulesets", found[0])

    def test_check_command_exit_codes(self):
        for live, code in ((both(), 0), ({}, 1)):
            with self.subTest(code=code), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(branch_rules.main(["check", "--repo", REPO], run=FakeGh(live)), code)


if __name__ == "__main__":
    unittest.main()
