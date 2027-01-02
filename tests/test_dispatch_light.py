"""dispatch.light_start: which new jobs start light, the arm in the record, and the light settings beside the same hooks."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_config, dispatch_env, dispatch_light, dispatch_settings, dispatch_state  # noqa: E402
from tasks.dispatch_config import LightStart  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402


def items(one_in: int, want: bool, n: int = 1):
    """The first `n` item names the draw puts in the arm `want`."""
    found = [f"item-{i}" for i in range(500) if dispatch_light.drawn(f"item-{i}", one_in) is want]
    return found[:n]


class Config(unittest.TestCase):
    def test_the_key_is_off_when_absent_or_null_takes_one_in_and_refuses_anything_else(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base, root = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}, Path(".")
        for extra, want in (({}, None), ({"light_start": None}, None), ({"light_start": {}}, LightStart(1)),
                            ({"light_start": {"one_in": 3}}, LightStart(3))):
            with self.subTest(extra=extra):
                self.assertEqual(dispatch_config.parse({**base, **extra}, proj, root, root).light_start, want)
        for bad in (True, 2, "on", {"one_in": 0}, {"one_in": -1}, {"one_in": 1.5}, {"one_in": True}, {"on": True}):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.light_start takes"):
                dispatch_config.parse({**base, "light_start": bad}, proj, root, root)

    def test_the_key_is_settable_by_the_projects_coordinator(self):
        found = dispatch_settings.resolve("light_start", "demo")
        self.assertEqual(found.path, ("projects", "demo", "dispatch", "light_start"))


class Draw(unittest.TestCase):
    def test_a_new_job_draws_by_the_hash_of_its_item(self):
        self.assertTrue(all(dispatch_light.drawn(f"item-{i}", 1) for i in range(50)))
        light, full = items(3, True, 40), items(3, False, 40)
        self.assertEqual((len(light), len(full)), (40, 40))
        cfg = make_config(Path("."), light_start=LightStart(3))
        for name, want in ((light[0], True), (full[0], False)):
            with self.subTest(item=name):
                rec = dispatch_state.new_record(name, "task", "t", "sonnet", "low", False, None)
                self.assertIs(dispatch_light.arm(cfg, rec), want)
                self.assertIs(rec[dispatch_light.FIELD], want)

    def test_a_later_round_keeps_its_lineages_arm_or_its_absence_whatever_the_key_says_now(self):
        def cfg(one_in):
            return make_config(Path("."), light_start=None if one_in is None else LightStart(one_in))

        light, full = items(2, True)[0], items(2, False)[0]
        cases = (("key turned on after round 0", light, cfg(None), cfg(1), None),
                 ("one_in changed after a light round 0", light, cfg(2), cfg(10**9), True),
                 ("one_in changed after a full round 0", full, cfg(2), cfg(1), False),
                 ("key turned off after round 0", light, cfg(2), cfg(None), True))
        for label, item, first_cfg, later_cfg, want in cases:
            with self.subTest(label):
                first = dispatch_state.new_record(item, "task", "t", "sonnet", "low", False, None)
                dispatch_light.arm(first_cfg, first)
                rec = first
                for rnd in (1, 2):
                    rec = dispatch_state.carry(dispatch_state.new_record(item, "fix", "t", "sonnet", "low", False, None, rnd), rec)
                    self.assertIs(dispatch_light.arm(later_cfg, rec), want)
                    self.assertEqual(rec.get(dispatch_light.FIELD), want)

    def test_no_arm_is_written_with_the_key_off_one_is_under_run_in_and_a_written_arm_stays(self):
        name = items(1, True)[0]
        cases = (("key off", make_config(Path(".")), {}, None, False),
                 ("key off under run_in", make_config(Path("."), run_in=object()), {}, None, False),
                 ("run_in", make_config(Path("."), light_start=LightStart(1), run_in=object()), {}, True, True),
                 ("arm already written", make_config(Path("."), light_start=LightStart(1)), {dispatch_light.FIELD: False}, False, True))
        for label, cfg, extra, want, has in cases:
            with self.subTest(label):
                rec = {**dispatch_state.new_record(name, "task", "t", "sonnet", "low", False, None), **extra}
                self.assertIs(dispatch_light.arm(cfg, rec), want)
                self.assertIs(dispatch_light.FIELD in rec, has)


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def git(self, *a, **k):
        return completed(str(self.root / "hooks") if "--git-path" in a[0] else "")

    def built(self, item: str, **kw):
        rec = dispatch_state.new_record(item, "task", "t", "sonnet", "low", False, None)
        files = dispatch_env.build(make_config(self.root, **kw), rec, self.git)
        return rec, json.loads(files.settings.read_text(encoding="utf-8")), files.deny.read_text(encoding="utf-8")

    def test_a_light_job_gains_only_the_light_settings_and_keeps_the_same_hooks_env_and_deny_rules(self):
        light, full = items(2, True)[0], items(2, False)[0]
        for name in (light, full):
            with self.subTest(item=name):
                _, before, deny_before = self.built(name)
                rec, after, deny_after = self.built(name, light_start=LightStart(2))
                drawn = name == light
                self.assertIs(rec[dispatch_light.FIELD], drawn)
                self.assertEqual(after, {**before, **(dispatch_light.SETTINGS if drawn else {})})
                self.assertEqual((after["hooks"], after["env"], deny_after), (before["hooks"], before["env"], deny_before))
                self.assertTrue(after["hooks"]["PreToolUse"])
        self.assertEqual(dispatch_light.SETTINGS, {"includeGitInstructions": False, "outputStyle": "default"})

    def test_with_the_key_off_the_settings_and_the_record_are_as_before(self):
        rec, data, _ = self.built(items(1, True)[0])
        self.assertNotIn(dispatch_light.FIELD, rec)
        self.assertFalse(set(dispatch_light.SETTINGS) & set(data))


if __name__ == "__main__":
    unittest.main()
