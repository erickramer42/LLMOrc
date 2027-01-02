"""dispatch.multi_read: which new jobs get the one-call search and read command, the arm in the record, the hint's switch in the job's env and the line in its brief."""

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

from tasks import (  # noqa: E402
    dispatch_config,
    dispatch_env,
    dispatch_light,
    dispatch_multi_read,
    dispatch_run,
    dispatch_settings,
    dispatch_state,
    job_guard,
)
from tasks.dispatch_config import MultiRead  # noqa: E402
from tasks.dispatch_iso import RunIn  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402


def items(one_in: int, want: bool, n: int = 1):
    """The first `n` item names the draw puts in the arm `want`."""
    found = [f"item-{i}" for i in range(500) if dispatch_multi_read.drawn(f"item-{i}", one_in) is want]
    return found[:n]


def record(item: str, rnd: int = 0):
    return dispatch_state.new_record(item, "task" if rnd == 0 else "fix", "t", "sonnet", "low", False, None, rnd)


class Config(unittest.TestCase):
    def test_the_key_is_off_when_absent_or_null_takes_one_in_and_refuses_anything_else(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base, root = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}, Path(".")
        for extra, want in (({}, None), ({"multi_read": None}, None), ({"multi_read": {}}, MultiRead(1)),
                            ({"multi_read": {"one_in": 4}}, MultiRead(4))):
            with self.subTest(extra=extra):
                self.assertEqual(dispatch_config.parse({**base, **extra}, proj, root, root).multi_read, want)
        for bad in (True, 2, "on", {"one_in": 0}, {"one_in": -1}, {"one_in": 1.5}, {"one_in": True}, {"on": True}):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.multi_read takes"):
                dispatch_config.parse({**base, "multi_read": bad}, proj, root, root)

    def test_the_key_is_settable_by_the_projects_coordinator(self):
        self.assertEqual(dispatch_settings.resolve("multi_read", "demo").path, ("projects", "demo", "dispatch", "multi_read"))


class Draw(unittest.TestCase):
    def test_a_new_job_draws_by_its_own_hash_not_light_starts(self):
        self.assertTrue(all(dispatch_multi_read.drawn(f"item-{i}", 1) for i in range(50)))
        yes, no = items(3, True, 20), items(3, False, 20)
        self.assertEqual((len(yes), len(no)), (20, 20))
        cfg = make_config(Path("."), multi_read=MultiRead(3))
        for name, want in ((yes[0], True), (no[0], False)):
            with self.subTest(item=name):
                rec = record(name)
                self.assertIs(dispatch_multi_read.arm(cfg, rec), want)
                self.assertIs(rec[dispatch_multi_read.FIELD], want)
        self.assertTrue(any(dispatch_multi_read.drawn(f"i{n}", 2) != dispatch_light.drawn(f"i{n}", 2) for n in range(50)))

    def test_a_later_round_keeps_both_arms_of_its_lineage_whatever_the_keys_say_now(self):
        def cfg(one_in):
            return make_config(Path("."), multi_read=None if one_in is None else MultiRead(one_in))

        yes, no = items(2, True)[0], items(2, False)[0]
        cases = (("key turned on after round 0", yes, cfg(None), cfg(1), None),
                 ("one_in changed after an armed round 0", yes, cfg(2), cfg(10**9), True),
                 ("one_in changed after an unarmed round 0", no, cfg(2), cfg(1), False),
                 ("key turned off after round 0", yes, cfg(2), cfg(None), True))
        for label, item, first_cfg, later_cfg, want in cases:
            with self.subTest(label):
                rec = record(item)
                rec["light_start"] = True
                dispatch_multi_read.arm(first_cfg, rec)
                for rnd in (1, 2):
                    rec = dispatch_state.carry(record(item, rnd), rec)
                    self.assertIs(dispatch_multi_read.arm(later_cfg, rec), want)
                    self.assertEqual(rec.get(dispatch_multi_read.FIELD), want)
                    self.assertIs(rec["light_start"], True)

    def test_no_arm_is_written_with_the_key_off_one_is_under_run_in_and_a_written_arm_stays(self):
        name = items(1, True)[0]
        cases = (("key off", make_config(Path(".")), {}, None, False),
                 ("key off under run_in", make_config(Path("."), run_in=object()), {}, None, False),
                 ("run_in", make_config(Path("."), multi_read=MultiRead(1), run_in=object()), {}, True, True),
                 ("arm already written", make_config(Path("."), multi_read=MultiRead(1)), {dispatch_multi_read.FIELD: False}, False, True))
        for label, cfg, extra, want, has in cases:
            with self.subTest(label):
                rec = {**record(name), **extra}
                self.assertIs(dispatch_multi_read.arm(cfg, rec), want)
                self.assertIs(dispatch_multi_read.FIELD in rec, has)


class Job(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def git(self, *a, **k):
        return completed(str(self.root / "hooks") if "--git-path" in a[0] else "")

    def built(self, item: str, **kw):
        rec = record(item)
        files = dispatch_env.build(make_config(self.root, **kw), rec, self.git)
        return rec, json.loads(files.settings.read_text(encoding="utf-8")), files.deny.read_text(encoding="utf-8")

    def test_an_armed_job_gains_only_the_hints_switch_in_its_env_beside_the_same_hooks_and_rules(self):
        yes, no = items(2, True)[0], items(2, False)[0]
        for name in (yes, no):
            with self.subTest(item=name):
                _, before, deny_before = self.built(name)
                rec, after, deny_after = self.built(name, multi_read=MultiRead(2))
                armed = name == yes
                self.assertIs(rec[dispatch_multi_read.FIELD], armed)
                self.assertEqual(after["env"], {**before["env"], **({job_guard.MULTI_READ_ENV: "1"} if armed else {})})
                self.assertEqual(({k: v for k, v in after.items() if k != "env"}, deny_after),
                                 ({k: v for k, v in before.items() if k != "env"}, deny_before))
        self.assertEqual(job_guard.MULTI_READ_ENV, "LLMORCH_MULTI_READ")

    def test_with_the_key_off_the_record_and_the_env_are_as_before(self):
        rec, data, _ = self.built(items(1, True)[0])
        self.assertNotIn(dispatch_multi_read.FIELD, rec)
        self.assertNotIn(job_guard.MULTI_READ_ENV, data["env"])

    def test_the_brief_names_the_command_for_an_armed_job_only_and_keeps_the_other_notes(self):
        cfg = make_config(self.root)
        tree = self.root / "trees" / "x"
        tree.mkdir(parents=True)
        rec = {"safety": False, "kind": "task", "item": "x", "branch": "dispatch/x"}
        plain = dispatch_run.job_notes(cfg, rec, tree)
        armed = dispatch_run.job_notes(cfg, {**rec, dispatch_multi_read.FIELD: True}, tree)
        self.assertEqual(armed, plain + "\n\n" + dispatch_multi_read.note({dispatch_multi_read.FIELD: True}, dispatch_env.REPO_ROOT.as_posix()))
        for part in (f"python {dispatch_env.REPO_ROOT.as_posix()}/agent_tools where", "--grep <regex>", "--read <path>:<first>-<last>",
                     "at most 150 lines", "names what it cut"):
            with self.subTest(part=part):
                self.assertIn(part, armed)
                self.assertNotIn(part, plain)
        for other in ({dispatch_multi_read.FIELD: False}, {}):
            self.assertEqual(dispatch_run.job_notes(cfg, {**rec, **other}, tree), plain)
        self.assertTrue(dispatch_run.job_notes(cfg, {**rec, "report": True, dispatch_multi_read.FIELD: True}, tree).startswith("To search"))
        for run_in, top in ((RunIn("docker", None, (), "/srv/clones", image="img"), "/work"),
                            (RunIn("distro", "d", (), "/srv/clones", user="job"), "/srv/clones/x")):
            with self.subTest(mode=run_in.mode):
                sandbox = cfg._replace(run_in=run_in)
                unarmed = dispatch_run.job_notes(sandbox, rec, tree)
                line = armed.split("\n\n")[-1].replace(f"`python {dispatch_env.REPO_ROOT.as_posix()}/", f"`python3 {top}/.git/llmorc/aids/tools/")
                self.assertEqual(dispatch_run.job_notes(sandbox, {**rec, dispatch_multi_read.FIELD: True}, tree), unarmed + "\n\n" + line)
                self.assertNotIn("agent_tools where", unarmed)


if __name__ == "__main__":
    unittest.main()
