"""agent_tools backup-remote against a fake ssh and a fake git: no network, no real clone."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import backup_remote  # noqa: E402
from agent_tools.backup_remote import Result  # noqa: E402

ORIGIN = "https://github.com/owner/app.git"
BACKUP = "user@backup-host:git/app.git"
CRON = ("* * * * * cd $HOME/git/app.git && flock -n /tmp/app-mirror.lock timeout 300 git fetch -q github "
        ">> $HOME/git/app-mirror.log 2>&1")
WRITES = ("init", "--add", "--unset-all", "remote add")
STEPS = 11


class FakeWorld:
    def __init__(self, cron_sticks=True, ssh_down=False):
        self.repo, self.config, self.cron = False, {}, None
        self.remotes, self.pushurls, self.mirror = {"origin": ORIGIN}, [], None
        self.cron_sticks, self.ssh_down, self.calls = cron_sticks, ssh_down, []

    def snapshot(self):
        return (self.repo, {k: list(v) for k, v in self.config.items()}, self.cron and list(self.cron),
                dict(self.remotes), list(self.pushurls))

    def writes(self):
        return [c for c in self.calls if c == "crontab -" or any(w in c for w in WRITES)]

    def __call__(self, argv, stdin=None):
        if argv[0] == "ssh":
            self.calls.append(argv[-1])
            return Result(255, "", "no route") if self.ssh_down else self.on_host(shlex.split(argv[-1]), stdin)
        self.calls.append(" ".join(argv[3:]))
        return self.on_clone(argv[3:])

    def on_host(self, words, stdin):
        if words[0] == "crontab":
            if words[1] == "-l":
                return Result(1, "", "no crontab for user") if self.cron is None else Result(
                    0, "\n".join(self.cron) + "\n", "")
            if self.cron_sticks:
                self.cron = stdin.splitlines()
            return Result(0, "", "")
        if words[:2] == ["git", "init"]:
            self.repo = True
            return Result(0, "", "")
        if not self.repo:
            return Result(128, "", "not a git repository")
        action, rest = words[3], words[4:]
        if action == "rev-parse":
            return Result(0, "true\n", "")
        if action == "config" and rest[0] == "--get-all":
            values = self.config.get(rest[1], [])
            return Result(0 if values else 1, "".join(v + "\n" for v in values), "")
        if action == "config" and rest[0] == "--unset-all":
            self.config.pop(rest[1], None)
            return Result(0, "", "")
        self.config.setdefault(rest[1], []).append(rest[2])
        return Result(0, "", "")

    def on_clone(self, words):
        if words[:2] == ["remote", "get-url"]:
            url = self.remotes.get(words[2])
            return Result(0, url + "\n", "") if url else Result(2, "", "no such remote")
        if words[:2] == ["remote", "add"]:
            self.remotes[words[2]] = words[3]
        elif words[:2] == ["config", "--add"]:
            self.pushurls.append(words[3])
        elif words[:2] == ["config", "--fixed-value"]:
            self.pushurls = [u for u in self.pushurls if u != words[-1]]
        elif words[:2] == ["config", "precheck.mirror"]:
            self.mirror = words[2]
        elif words[:2] == ["config", "--get"]:
            return Result(0 if self.mirror else 1, (self.mirror or "") + "\n", "")
        elif words[:2] == ["config", "--get-all"]:
            return Result(0 if self.pushurls else 1, "".join(u + "\n" for u in self.pushurls), "")
        return Result(0, "", "")


class BackupRemoteTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        (Path(folder.name) / ".git").mkdir()
        self.root = Path(folder.name)
        proj = SimpleNamespace(name="app", root=self.root, github="owner/app", github_host="github.com", profile=self.root)
        for patch in (mock.patch.object(backup_remote.review, "project", return_value=proj),
                      mock.patch.object(backup_remote.stop_writes, "check"),
                      mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.root / "projects.json")})):
            patch.start()
            self.addCleanup(patch.stop)

    def run_cli(self, world, *extra, host="user@backup-host", name="backup"):
        out, err = io.StringIO(), io.StringIO()
        argv = ["backup-remote", "--project", "app", *(("--host", host) if host else ()),
                *(("--remote-name", name) if name else ()), *extra]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = backup_remote.main(cli.parse(argv), world)
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_lists_every_step_and_changes_nothing(self):
        world = FakeWorld()
        code, out, _ = self.run_cli(world)
        self.assertEqual(code, 0)
        self.assertEqual(out.count("todo"), STEPS)
        for text in ("bare repository ~/git/app.git", "remote.github.url", "remote.github.fetch",
                     "remote.github.tagOpt --no-tags", "core.logAllRefUpdates always", "gc.reflogExpire never",
                     "gc.reflogExpireUnreachable never", "crontab", "remote backup", "pushurl (GitHub)",
                     "pushurl (backup)"):
            self.assertIn(text, out)
        self.assertEqual(world.writes(), [])

    def test_apply_on_a_fresh_state_runs_each_step_and_a_second_apply_changes_nothing(self):
        world = FakeWorld()
        code, out, _ = self.run_cli(world, "--apply")
        self.assertEqual((code, out.count("applied")), (0, STEPS))
        self.assertTrue(world.repo)
        self.assertEqual(world.config["remote.github.url"], [ORIGIN])
        self.assertEqual(world.config["remote.github.fetch"],
                         ["+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"])
        self.assertEqual([world.config[k] for k in ("remote.github.tagOpt", "core.logAllRefUpdates",
                                                    "gc.reflogExpire", "gc.reflogExpireUnreachable")],
                         [["--no-tags"], ["always"], ["never"], ["never"]])
        self.assertEqual(world.cron, [CRON])
        self.assertEqual(world.remotes["backup"], BACKUP)
        before, writes = world.snapshot(), len(world.writes())
        code, out, _ = self.run_cli(world, "--apply")
        self.assertEqual((code, out.count("done")), (0, STEPS))
        self.assertEqual((world.snapshot(), len(world.writes())), (before, writes))

    def test_a_crontab_that_does_not_hold_after_install_is_an_error_and_stops_the_run(self):
        world = FakeWorld(cron_sticks=False)
        code, out, _ = self.run_cli(world, "--apply")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"error +host: crontab line.*still fails")
        self.assertNotIn("backup", world.remotes)

    def test_pushurls_are_github_first_and_only_the_missing_one_is_added(self):
        world = FakeWorld()
        self.run_cli(world, "--apply")
        self.assertEqual(world.pushurls, [ORIGIN, BACKUP])
        half = FakeWorld()
        half.pushurls = [ORIGIN]
        self.run_cli(half, "--apply")
        self.assertEqual(half.pushurls, [ORIGIN, BACKUP])

    def test_the_mirror_hook_mode_drops_the_backup_pushurl_and_names_the_remote_for_the_hook(self):
        world = FakeWorld()
        world.pushurls = [ORIGIN, BACKUP]
        code, out, _ = self.run_cli(world, "--apply", "--mirror-hook")
        self.assertEqual((code, world.pushurls, world.mirror), (0, [ORIGIN], "backup"))
        self.assertIn("precheck.mirror backup", out)
        again = self.run_cli(world, "--apply", "--mirror-hook")[1]
        self.assertNotIn("applied", again)

    def test_an_existing_cron_line_is_kept_and_a_crontab_is_never_replaced_blind(self):
        world = FakeWorld()
        world.cron = ["0 3 * * * other"]
        self.run_cli(world, "--apply")
        self.assertEqual(world.cron, ["0 3 * * * other", CRON])

    def test_an_unreachable_host_and_bad_inputs_stop_with_a_named_cause(self):
        down = FakeWorld(ssh_down=True)
        code, out, _ = self.run_cli(down, "--apply")
        self.assertEqual(code, 1)
        self.assertIn("ssh to user@backup-host failed", out)
        for extra, host, text in ((("--path", "../x"), "user@h", "--path"), ((), "user@h -oProxy=x", "--host"),
                                  (("--remote-name", "origin"), "user@h", "--remote-name")):
            code, _, err = self.run_cli(FakeWorld(), *extra, host=host)
            self.assertEqual(code, 2)
            self.assertIn(text, err)

    def test_with_no_host_the_registrys_mirror_host_is_paired_under_its_name_else_the_fix_is_named(self):
        nas = {"transport": "ssh", "os": "linux", "address_env": "NAS1_HOST", "roles": ["mirror"]}
        (self.root / "hosts.json").write_text(json.dumps({"hosts": {"nas1": nas}}), encoding="utf-8")
        (self.root / "lanes.json").write_text(json.dumps({"hosts": {"steps": {"mirror": {"role": "mirror"}}}}), encoding="utf-8")
        world = FakeWorld()
        with mock.patch.dict(os.environ, {"NAS1_HOST": "user@backup-host"}):
            code, out, _ = self.run_cli(world, "--apply", host=None, name=None)
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[:2], ["backup-remote app -> user@backup-host:git/app.git: applying",
                                                "  host: mirror on nas1"])
        self.assertEqual(world.remotes["nas1"], BACKUP)
        for label, lanes, says in (("the host's variable unset", True, "hosts.json host the mirror role (nas1: NAS1_HOST is not set)"),
                                   ("no mirror step", False, "hosts.json host the mirror role\n")):
            with self.subTest(label):
                if not lanes:
                    (self.root / "lanes.json").unlink()
                code, _, err = self.run_cli(FakeWorld(), host=None)
                self.assertEqual(code, 2)
                self.assertIn("cannot pair the backup: no backup host: pass --host user@backup-host", err)
                self.assertIn(says, err)

    def test_a_backup_remote_naming_another_url_is_an_error_not_an_overwrite(self):
        world = FakeWorld()
        world.remotes["backup"] = "elsewhere:x.git"
        code, out, _ = self.run_cli(world, "--apply")
        self.assertEqual(code, 1)
        self.assertIn("pass --remote-name", out)
        self.assertEqual(world.remotes["backup"], "elsewhere:x.git")

    def test_the_default_remote_name_is_the_hosts_first_label_else_backup(self):
        names = [backup_remote.short_name(h) for h in ("u@nas.lan", "u@7", "nas", "u@origin.example")]
        self.assertEqual(names, ["nas", "backup", "nas", "backup"])


if __name__ == "__main__":
    unittest.main()
