"""The runner's take, push and answers for a run_in job with no GitHub login (ADR-0184), through real git and the job script behind a fake wsl."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from types import SimpleNamespace  # noqa: E402

from tasks import (  # noqa: E402
    change_record,
    dispatch_clone_aids,
    dispatch_env,
    dispatch_iso,
    dispatch_job,
    dispatch_light,
    dispatch_multi_read,
    dispatch_prepare,
    dispatch_preread,
    dispatch_push_guard,
    dispatch_push_read,
    dispatch_relay,
    dispatch_rerun,
    dispatch_run,
    dispatch_state,
    dispatch_state_table,
    job_guard,
    local_ci,
)
from tasks.dispatch_config import LightStart, MultiRead, Prepare, PreRead  # noqa: E402
from tasks.dispatch_env import Files  # noqa: E402
from tasks.dispatch_hub import HubError  # noqa: E402
from tasks.dispatch_iso import RunIn  # noqa: E402
from tasks.dispatch_unpushed import BODY_FILE  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402
from tests.test_dispatch_preread import finding  # noqa: E402

BLOCKER = {**finding(), "severity": "blocker"}

SCRIPT = REPO_ROOT / "deploy" / "llmorc-job.sh"
REASON = dispatch_relay.stop_writes.reason
FAKE_WSL = """
import os, subprocess, sys
args = sys.argv[1:]
rest = args[args.index("llmorc-job") + 1:]
path = os.environ.get("PATH", "") + os.pathsep + {shims!r}
sys.exit(subprocess.run(["sh", {script!r}, *rest], env={{**os.environ, **{git!r}, "PATH": path, "MSYS_NO_PATHCONV": "1", "LLMORC_INSIDE": "1"}}).returncode)
"""
NO_TIMEOUT = '#!/bin/sh\n# last on the path, for a host with no timeout of its own (macOS): the limit is dropped\nshift 3\nexec "$@"\n'
OWNER = ("Owner", "owner@example.com")
GITHUB = {"GIT_AUTHOR_NAME": "Other", "GIT_AUTHOR_EMAIL": "other@example.com", "GIT_COMMITTER_NAME": "GitHub",
          "GIT_COMMITTER_EMAIL": "noreply@github.com"}


class Hub:
    """The pull request calls the relay makes, recorded."""

    def __init__(self, existing=()):
        self.existing, self.calls = list(existing), []

    def for_branch(self, branch):
        return self.existing

    def create(self, branch, title, body, base, labels):
        self.calls.append(("create", branch, title, body, base, labels))
        return 12

    def edit_text(self, number, title, body):
        self.calls.append(("edit", number, title, body))


class Relaying(unittest.TestCase):
    """A host tree, its origin and a job's clone behind the fake wsl, with the helpers the relay's tests share."""

    def setUp(self):
        patch = mock.patch.dict(os.environ, clean_env.GIT_WITHOUT_BACKGROUND_WORK)
        patch.start()
        self.addCleanup(patch.stop)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.host, self.origin = self.root / "trees" / "host", self.root / "origin.git"
        self.host.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", "dev", str(self.host)], check=True)
        for key, value in zip(("user.name", "user.email"), OWNER):
            self.git(self.host, "config", key, value)
        (self.host / "a.txt").write_text("a\n", encoding="utf-8")
        self.git(self.host, "add", "a.txt")
        self.git(self.host, "commit", "-q", "-m", "chore: seed")
        subprocess.run(["git", "clone", "-q", "--bare", str(self.host), str(self.origin)], check=True)
        self.git(self.host, "remote", "add", "origin", str(self.origin))
        self.git(self.host, "fetch", "-q", "origin")
        self.git(self.host, "checkout", "-q", "-b", "dispatch/x")
        self.start = self.git(self.host, "rev-parse", "HEAD")
        fake = self.root / "fake" / "wsl.py"
        shims = fake.parent / "shims"
        shims.mkdir(parents=True)
        (shims / "timeout").write_text(NO_TIMEOUT, encoding="utf-8", newline="\n")
        (shims / "timeout").chmod(0o755)
        fake.write_text(FAKE_WSL.format(script=str(SCRIPT), shims=str(shims), git=clean_env.GIT_WITHOUT_BACKGROUND_WORK), encoding="utf-8")
        patches = (mock.patch.object(dispatch_iso, "WSL", (sys.executable, str(fake))),
                   mock.patch.object(dispatch_relay.stop_writes, "reason", return_value=None))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.rec = {"item": "x", "round": 1, "branch": "dispatch/x", "model": "m", "effort": "low", "safety": False, "kind": "task",
                    "state": "running"}
        self.seed = dict(self.rec)
        self.hub = Hub()
        self.make(1)

    def make(self, cap_mb=64, run=subprocess.run, **config):
        run_in = RunIn("distro", "job-distro", (), (self.root / "clones").as_posix(), user="job", max_bundle_mb=cap_mb)
        self.cfg = make_config(self.root, run_in=run_in, warm_pool=None, repo=self.host, trunk="dev", **config)
        files = Files(self.root / "s.json", None, self.root / "d.json")
        job = dispatch_iso.start(self.cfg, self.rec, self.host, dispatch_job.argv(self.cfg, self.rec, files), subprocess.run)
        self.clone = Path(job.clone)
        self.relay = dispatch_relay.Relay(self.cfg, self.rec, self.host, job, self.hub, run)

    @staticmethod
    def git(cwd, *args, env=None):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True,
                              env={**os.environ, **(env or {})}).stdout.strip()

    def commit(self, message="feat(x): add b", name="b.txt", data=b"b\n", env=None, *flags):
        (self.clone / name).write_bytes(data)
        self.git(self.clone, "add", name)
        self.git(self.clone, *flags, "commit", "-q", "-m", message, env=env)
        return self.git(self.clone, "rev-parse", "HEAD")

    def origin_head(self):
        out = subprocess.run(["git", "-C", str(self.origin), "rev-parse", "--verify", "--quiet", "refs/heads/dispatch/x"],
                             capture_output=True, text=True, check=False)
        return out.stdout.strip()

    def asked(self, *args):
        """One request made as the job makes it, with the runner answering it from here; (exit code, its output)."""
        env = {**os.environ, "MSYS_NO_PATHCONV": "1", "LLMORC_ASK_WAIT_S": "120"}
        asking = subprocess.Popen(["sh", str(SCRIPT), "ask", self.clone.as_posix(), *args], stdout=subprocess.PIPE, env=env)
        for _ in range(300):
            if self.relay.serve_once():
                break
            time.sleep(0.1)
        out, _ = asking.communicate(timeout=120)
        return asking.returncode, out.decode("utf-8")


class Taken(Relaying):
    def test_the_clone_has_no_remote_and_carries_the_owners_name_and_email(self):
        self.assertEqual(self.git(self.clone, "remote"), "")
        self.assertEqual((self.git(self.clone, "config", "user.name"), self.git(self.clone, "config", "user.email")), OWNER)
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD"), self.start)

    def test_a_commit_is_taken_checked_brought_into_the_host_tree_and_pushed(self):
        seen = []

        def run(argv, *a, **kw):
            seen.append(argv)
            return subprocess.run(argv, *a, **kw)
        self.relay.run = run
        tip = self.commit()
        self.assertEqual(self.relay.sync(), "")
        self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), (tip, tip))
        scratch = [a for a in seen if a[0] == "git" and any("llmorc-take-" in x and "repo" in x for x in a[1:3])]
        self.assertTrue(scratch)
        self.assertTrue(all(any("core.hooksPath=" in x for x in a) for a in scratch))
        self.assertTrue(all("transfer.fsckObjects=true" in a for a in scratch))
        self.assertFalse([a for a in seen if str(self.clone) in " ".join(a) and a[0] == "git"])
        self.assertEqual(self.relay.sync(), "")
        self.assertEqual(self.origin_head(), tip)

    def test_a_second_commit_is_a_fast_forward_of_the_first_and_pushed_too(self):
        first = self.commit()
        self.assertEqual(self.relay.sync(), "")
        second = self.commit("feat(x): add c", "c.txt")
        self.assertEqual(self.relay.sync(), "")
        self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD~1")), (second, first))

    def test_a_commit_by_another_author_or_committer_is_refused_and_nothing_is_pushed(self):
        for name, env, flags in (("author", None, ("-c", "user.name=Mallory", "-c", "user.email=m@example.com")),
                                 ("committer", {"GIT_COMMITTER_NAME": "Mallory"}, ()),
                                 ("mail", {"GIT_AUTHOR_EMAIL": "m@example.com"}, ())):
            with self.subTest(name):
                self.commit(f"feat(x): by {name}", f"{name}.txt", b"x", env, *flags)
                why = self.relay.sync()
                self.assertIn("not by the owner Owner <owner@example.com>", why)
                self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), ("", self.start))
                self.git(self.clone, "reset", "-q", "--hard", self.start)

    def land_on_trunk(self, line=""):
        """A commit landed on origin's dev as GitHub makes it (another author, GitHub as committer, a message the text rules
        hit), fetched into the host tree, then the clone prepared again: it holds the head already and gets the trunk alone.
        `line` is added to each file the trunk lands."""
        work = self.root / "upstream"
        subprocess.run(["git", "clone", "-q", "-b", "dev", str(self.origin), str(work)], check=True)
        for n in range(2):
            (work / f"t{n}.txt").write_text(f"{n}\n{line}", encoding="utf-8")
            self.git(work, "add", f"t{n}.txt")
            self.git(work, "commit", "-q", "-m", f"Trunk change {n} \u2014 landed", env=GITHUB)
        self.git(work, "push", "-q", "origin", "dev")
        self.git(self.host, "fetch", "-q", "origin")
        self.make()
        trunk = self.git(self.host, "rev-parse", "refs/remotes/origin/dev")
        self.assertEqual((self.git(self.clone, "rev-parse", "refs/remotes/origin/dev"), self.git(self.clone, "rev-parse", "HEAD")), (trunk, self.start))
        return trunk

    def test_a_merge_of_the_trunk_github_committed_is_taken_and_pushed(self):
        """The trunk's files hold a token-shaped fixture: a merge's lines that a parent holds are not the branch's own."""
        self.land_on_trunk(f"{'xoxb-' + '1' * 12}\n")
        self.commit()
        self.git(self.clone, "merge", "-q", "--no-edit", "origin/dev")
        tip = self.git(self.clone, "rev-parse", "HEAD")
        with mock.patch.object(dispatch_relay, "COMMITS_MAX", 2):
            self.assertEqual(self.relay.sync(), "")
        self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), (tip, tip))

    def test_beside_a_trunk_merge_a_commit_the_hosts_trunk_lacks_is_still_refused(self):
        trunk = self.land_on_trunk()
        for where in ("on the branch", "under the clone's own origin/dev"):
            with self.subTest(where):
                self.git(self.clone, "update-ref", "refs/remotes/origin/dev", trunk)
                self.git(self.clone, "reset", "-q", "--hard", self.start)
                if where == "on the branch":
                    bad = self.commit("feat(x): by mallory", "m.txt", b"m", None, "-c", "user.name=Mallory", "-c", "user.email=m@example.com")
                else:
                    self.git(self.clone, "checkout", "-q", "--detach", trunk)
                    bad = self.commit("feat(x): forged", "f.txt", b"f", GITHUB)
                    self.git(self.clone, "update-ref", "refs/remotes/origin/dev", bad)
                    self.git(self.clone, "checkout", "-q", "dispatch/x")
                    self.commit()
                self.git(self.clone, "merge", "-q", "--no-edit", "origin/dev")
                self.assertIn(f"commit {bad[:7]} is by", self.relay.sync())
                self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), ("", self.start))

    def test_a_message_the_text_rules_hit_is_refused(self):
        self.commit("feat(x): add b \u2014 and c")
        why = self.relay.sync()
        self.assertIn("text finding", why)
        self.assertIn("em dash", why)
        self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), ("", self.start))

    def put(self, path, data=b"x\n"):
        """A commit of one file at `path` (its folders made) in the clone."""
        (self.clone / path).parent.mkdir(parents=True, exist_ok=True)
        return self.commit(f"feat(x): add {Path(path).name}", path, data)

    def test_a_change_the_checks_refuse_is_named_by_path_and_nothing_is_pushed_beside_its_passing_neighbor(self):
        token = "xoxb-" + "1" * 12
        for name, path, data, why in (
                ("a workflow file", ".github/workflows/ci.yml", b"on: push\n", ".github/workflows/ci.yml"),
                ("a file under the folder of a workflow", ".github/actions/a/action.yml", b"name: a\n", ".github/actions/a/action.yml"),
                ("a .gitmodules change", ".gitmodules", b"[submodule \"s\"]\n", ".gitmodules: a .gitmodules change"),
                ("a file over the blob cap", "big.txt", b"line\n" * 300000, "big.txt: a file over"),
                ("an added line with a token shape", "src/conf.py", f"KEY = '{token}'\n".encode(), "src/conf.py:1: a Slack token")):
            with self.subTest(name):
                self.put(path, data)
                said = self.relay.sync()
                self.assertIn("the branch's changes are refused, and nothing of it was taken or pushed", said)
                self.assertIn(why, said)
                self.assertNotIn(token, said)
                self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), ("", self.start))
                self.git(self.clone, "reset", "-q", "--hard", self.start)
        bad = self.put("src/conf.py", f"KEY = '{token}'\n".encode())
        self.put("src/conf.py", b"KEY = 'not a token'\n")
        said = self.relay.sync()
        self.assertIn(f"{bad[:7]} src/conf.py:1: a Slack token. A new commit does not take a secret out", said)
        self.assertIn(f"git reset --soft {self.start[:7]}", said)
        self.assertNotIn(token, said)
        self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), ("", self.start))
        self.git(self.clone, "reset", "-q", "--soft", self.start)
        self.git(self.clone, "commit", "-q", "-m", "feat(x): add conf.py")
        tip = self.git(self.clone, "rev-parse", "HEAD")
        self.assertEqual(self.relay.sync(), "")
        self.assertEqual((self.origin_head(), self.relay.rec["held"]), (tip, []))

    def test_a_secret_only_a_commit_of_the_branch_holds_is_refused_by_that_commit_and_never_printed(self):
        token = "ghp_" + "a" * 30

        def in_a_message():
            return self.commit(f"feat(x): add b\n\nThe key is {token}."), "the message:3"

        def after_a_lone_carriage_return():
            return self.commit(data=f"x = 1\r{token}\n".encode()), "b.txt:1"

        def in_a_root_commit_a_merge_brings_in():
            held = self.commit("feat(x): add k", "k.txt", f"{token}\n".encode())
            root = self.git(self.clone, "commit-tree", f"{held}^{{tree}}", "-m", "feat(x): add k")
            self.git(self.clone, "reset", "-q", "--hard", self.start)
            self.git(self.clone, "merge", "-q", "--no-edit", "--allow-unrelated-histories", root)
            return root, "k.txt:1"
        for make in (in_a_message, after_a_lone_carriage_return, in_a_root_commit_a_merge_brings_in):
            with self.subTest(make.__name__):
                bad, where = make()
                said = self.relay.sync()
                self.assertIn(f"{bad[:7]} {where}: a GitHub token", said)
                self.assertNotIn(token, said)
                self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), ("", self.start))
                self.git(self.clone, "reset", "-q", "--hard", self.start)

    def test_a_workflow_file_a_later_commit_takes_out_again_is_no_change_of_the_branch(self):
        self.put(".github/workflows/ci.yml", b"on: push\n")
        self.git(self.clone, "rm", "-q", ".github/workflows/ci.yml")
        self.git(self.clone, "commit", "-q", "-m", "feat(x): take it out again")
        self.assertEqual(self.relay.sync(), "")
        self.assertEqual(self.origin_head(), self.git(self.host, "rev-parse", "HEAD"))

    def test_a_workflow_item_the_owner_allows_and_a_token_shape_the_owner_allows_for_a_path_are_taken(self):
        token = "xoxb-" + "1" * 12
        allowed = self.cfg.checked_writes._replace(workflows_allow=("x",), secrets_allow=(("fixtures/*.txt", "a Slack token"),))
        self.relay.cfg = self.cfg = self.cfg._replace(checked_writes=allowed)
        self.put(".github/workflows/ci.yml", b"on: push\n")
        self.assertEqual(self.relay.sync(), "")
        self.put("fixtures/t.txt", f"{token}\n".encode())
        self.assertEqual(self.relay.sync(), "")
        self.assertEqual(self.origin_head(), self.git(self.host, "rev-parse", "HEAD"))
        self.put("other/t.txt", f"{token}\n".encode())
        self.assertIn("other/t.txt:1: a Slack token", self.relay.sync())

    def test_a_guard_path_is_pushed_and_held_while_any_other_path_is_not(self):
        for path in (".githooks/pre-commit", "deploy/run.sh", ".gitattributes"):
            with self.subTest(path):
                tip = self.put(path)
                self.assertEqual(self.relay.sync(), "")
                self.assertEqual((self.origin_head(), self.relay.rec["held"]), (tip, [path]))
                self.git(self.clone, "reset", "-q", "--hard", self.start)
                self.git(self.host, "reset", "-q", "--hard", self.start)
                subprocess.run(["git", "-C", str(self.origin), "update-ref", "-d", "refs/heads/dispatch/x"], check=True)
        self.put("src/ok.txt")
        self.assertEqual(self.relay.sync(), "")
        self.assertEqual(self.relay.rec["held"], [])

    def test_a_secret_in_the_title_or_the_body_is_refused_before_anything_is_pushed_and_never_printed(self):
        token = "ghp_" + "a" * 30
        self.commit()
        (self.clone / BODY_FILE).write_bytes(b"The body.\n")
        for title, body, where in ((f"feat(x): add {token}", b"The body.\n", "the title:1: a GitHub token"),
                                   ("feat(x): add b", f"The body.\nkey {token}\n".encode(), "the body:2: a GitHub token")):
            with self.subTest(where):
                (self.clone / BODY_FILE).write_bytes(body)
                code, said = self.asked("text", title)
                self.assertEqual(code, 1)
                self.assertIn(where, said)
                self.assertNotIn(token, said)
                self.assertEqual((self.origin_head(), self.hub.calls), ("", []))
        (self.clone / BODY_FILE).write_bytes(b"The body.\n")
        self.assertEqual(self.asked("text", "feat(x): add b")[0], 0)

    def test_a_rewrite_of_commits_already_taken_is_not_a_fast_forward(self):
        self.commit()
        self.assertEqual(self.relay.sync(), "")
        self.git(self.clone, "reset", "-q", "--hard", self.start)
        self.commit("feat(x): add other", "other.txt")
        why = self.relay.sync()
        self.assertIn("not a fast-forward", why)
        self.assertNotEqual(self.origin_head(), self.git(self.clone, "rev-parse", "HEAD"))

    def test_a_bundle_past_the_size_cap_is_refused_while_it_streams(self):
        self.commit("feat(x): add big", "big.bin", os.urandom(2 * 2**20))
        why = self.relay.sync()
        self.assertIn("over the 1 MB cap", why)
        self.assertEqual(self.origin_head(), "")

    def test_a_bundle_holding_another_branch_or_a_tag_is_refused(self):
        tip = self.commit()
        self.git(self.clone, "branch", "other")
        self.git(self.clone, "tag", "v1")
        for refs in (["refs/heads/dispatch/x", "refs/heads/other"], ["refs/heads/dispatch/x", "refs/tags/v1"], ["refs/heads/other"]):
            with self.subTest(refs=refs):
                data = subprocess.run(["git", "-C", str(self.clone), "bundle", "create", "-", *refs, f"^{self.start}"],
                                      capture_output=True, check=True).stdout
                with mock.patch.object(dispatch_relay, "read_capped", return_value=(0, data, "")):
                    self.assertIn("must hold refs/heads/dispatch/x alone", self.relay.sync())
        self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), ("", self.start))
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD"), tip)

    def test_a_hook_in_the_clone_never_runs_on_the_host(self):
        marker = self.root / "ran"
        hook = self.clone / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\ntouch '{marker.as_posix()}'\n", encoding="utf-8")
        self.git(self.clone, "config", "core.hooksPath", str(self.clone / ".git" / "hooks"))
        self.git(self.clone, "config", "alias.push", "!touch " + marker.as_posix())
        self.commit()
        self.assertEqual(self.relay.sync(), "")
        self.assertFalse(marker.exists())

    def test_a_whole_round_runs_nothing_the_job_wrote_on_the_host(self):
        """The job commits a hook of each name in the repository's hooks folder, a test, a docs_map.py, a prepare script and
        an attribute naming a filter of the owner's, each touching a marker that says where it ran; a push, a text, a fix
        round (its prepare and its rerun gate) and the end run none of them on the host, and the docs map check and the
        gate run in the clone."""
        marks = self.root / "marks"
        marks.mkdir()

        def mark(name):
            return f'#!/bin/sh\nif [ -n "${{LLMORC_INSIDE:-}}" ]; then w=inside; else w=host; fi\ntouch "{marks.as_posix()}/$w-{name}"\n'
        self.git(self.host, "config", "core.hooksPath", "githooks")
        self.git(self.host, "config", "filter.mark.smudge", f"sh -c 'touch {marks.as_posix()}/host-filter; cat'")
        self.git(self.host, "config", "filter.mark.clean", "cat")
        folder = self.root / "guard"
        dispatch_push_guard.write(folder, "dispatch/x", dispatch_push_guard.own_hooks(self.host), sandboxed=True)
        dispatch_push_guard.install(self.host, self.host, folder, sandboxed=True)
        self.cfg = self.cfg._replace(rerun=("sh", "check.sh"), prepare=Prepare(("sh", "{tree}/prepare.sh")))
        self.relay = dispatch_relay.Relay(self.cfg, self.rec, self.host, self.relay.job, self.hub, subprocess.run, folder)
        docs_map = ("import os, pathlib\n"
                    f"pathlib.Path({marks.as_posix()!r}, ('inside' if os.environ.get('LLMORC_INSIDE') else 'host') + '-docs_map').touch()\n")
        files = {**{f"githooks/{name}": mark(name) for name in dispatch_push_guard.HOOK_NAMES}, "check.sh": mark("test"),
                 "prepare.sh": mark("prepare"), ".gitattributes": "*.dat filter=mark\n", "b.dat": "b\n", "scripts/docs_map.py": docs_map}
        for name, text in files.items():
            (self.clone / name).parent.mkdir(parents=True, exist_ok=True)
            (self.clone / name).write_text(text, encoding="utf-8", newline="\n")
        self.git(self.clone, "add", "-A")
        self.git(self.clone, "commit", "-q", "-m", "feat(x): add the job's scripts")
        with mock.patch.object(dispatch_relay, "PYTHON", Path(sys.executable).as_posix()):
            self.assertEqual(self.asked("push")[0], 0)
            (self.clone / BODY_FILE).write_bytes(b"The body.\n")
            code, said = self.asked("text", "feat(x): add the job's scripts")
            self.assertEqual(code, 0, said)
            self.rec.update(kind="fix", pr=12)
            prepared = dispatch_prepare.prepare(self.cfg, None, self.rec, self.host)
            gate = dispatch_rerun.script(self.cfg.rerun, [SimpleNamespace(name="ci", os="", tests=["t1"])], "linux")
            (folder / dispatch_push_guard.GATE).write_text(gate, encoding="utf-8", newline="\n")
            self.commit("fix(x): add c", "c.txt")
            code, said = self.asked("push")
            self.assertEqual(code, 0, said)
            tip = self.commit("fix(x): add d", "d.txt")
            self.assertEqual(self.relay.end(), "")
        self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), (tip, tip))
        self.assertEqual((self.host / "b.dat").read_text(encoding="utf-8"), "b\n")
        self.assertEqual(sorted(p.name for p in marks.iterdir()), ["inside-docs_map", "inside-test"])
        self.assertIsNone(prepared)

    def test_a_fix_rounds_worktree_made_by_the_runners_own_setup_runs_nothing_the_job_wrote_on_the_host(self):
        """The repository names a hooks folder of the tree (core.hooksPath) and a filter of the owner's; the job's commits
        hold a hook of each name there, a .gitattributes naming the filter and a rerun gate's test. The fix round's worktree
        is made through make_worktree, dispatch_env.build and dispatch_env.guard, and a push, the gate and the end follow:
        the only mark is the gate's, in the clone."""
        marks = self.root / "marks"
        marks.mkdir()

        def mark(name):
            return f'#!/bin/sh\nif [ -n "${{LLMORC_INSIDE:-}}" ]; then w=inside; else w=host; fi\ntouch "{marks.as_posix()}/$w-{name}"\n'
        self.git(self.host, "config", "core.hooksPath", "githooks")
        self.git(self.host, "config", "filter.mark.smudge", f"sh -c 'touch {marks.as_posix()}/host-filter; cat'")
        self.git(self.host, "config", "filter.mark.clean", "cat")
        files = {**{f"githooks/{name}": mark(name) for name in dispatch_push_guard.HOOK_NAMES}, "check.sh": mark("test"),
                 ".gitattributes": "*.dat filter=mark\n", "b.dat": "b\n"}
        for name, text in files.items():
            (self.clone / name).parent.mkdir(parents=True, exist_ok=True)
            (self.clone / name).write_text(text, encoding="utf-8", newline="\n")
        self.git(self.clone, "add", "-A")
        self.git(self.clone, "commit", "-q", "-m", "feat(x): add the job's scripts")
        self.assertEqual(self.relay.sync(), "")
        nohooks = self.root / "nohooks"
        nohooks.mkdir()
        self.git(self.host, "-c", f"core.hooksPath={nohooks.as_posix()}", "checkout", "-q", "dev")
        self.assertEqual(list(marks.iterdir()), [])
        self.rec.update(kind="fix", pr=12, round=2)
        self.cfg = self.cfg._replace(rerun=("sh", "check.sh"))
        red = SimpleNamespace(flows=[SimpleNamespace(red_now=True, jobs=[SimpleNamespace(name="ci", os="", tests=["t1"])])])
        with mock.patch.object(dispatch_rerun.ci, "report", return_value=red), \
                mock.patch.object(dispatch_rerun, "here", return_value="linux"):
            tree = dispatch_job.make_worktree(self.cfg, self.rec)
            built = dispatch_env.build(self.cfg, self.rec)
        dispatch_env.guard(self.cfg, tree, built)
        self.assertNotEqual(tree, self.host)
        self.assertEqual((tree / "b.dat").read_text(encoding="utf-8"), "b\n")
        self.assertEqual(self.git(tree, "config", "--worktree", "core.hooksPath"), built.hooks.as_posix())
        job = dispatch_iso.start(self.cfg, self.rec, tree, dispatch_job.argv(self.cfg, self.rec, built), subprocess.run)
        self.clone = Path(job.clone)
        self.relay = dispatch_relay.Relay(self.cfg, self.rec, tree, job, self.hub, subprocess.run, built.hooks)
        self.commit("fix(x): add c", "c.txt")
        code, said = self.asked("push")
        self.assertEqual(code, 0, said)
        tip = self.commit("fix(x): add d", "d.txt")
        self.assertEqual(self.relay.end(), "")
        self.assertEqual((self.origin_head(), self.git(tree, "rev-parse", "HEAD")), (tip, tip))
        self.assertEqual(sorted(p.name for p in marks.iterdir()), ["inside-test"])

    def test_a_resumed_rounds_fast_forward_to_a_remote_head_ahead_runs_no_hook_or_filter_of_the_branch_on_the_host(self):
        """The remote branch is ahead with a post-merge hook in the folder core.hooksPath names and a .gitattributes filter:
        the resumed round's worktree is moved to it with neither run on the host."""
        marks = self.root / "marks"
        marks.mkdir()
        self.git(self.host, "config", "core.hooksPath", "githooks")
        self.git(self.host, "config", "filter.mark.smudge", f"sh -c 'touch {marks.as_posix()}/host-filter; cat'")
        self.git(self.host, "config", "filter.mark.clean", "cat")
        nohooks = self.root / "nohooks"
        nohooks.mkdir()
        self.git(self.host, "-c", f"core.hooksPath={nohooks.as_posix()}", "checkout", "-q", "dev")
        other = self.root / "other"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(other)], check=True, capture_output=True)
        for key, value in zip(("user.name", "user.email"), OWNER):
            self.git(other, "config", key, value)
        self.git(other, "checkout", "-q", "-b", "dispatch/x")
        hook = f'#!/bin/sh\ntouch "{marks.as_posix()}/host-post-merge"\n'
        for name, text in (("githooks/post-merge", hook), (".gitattributes", "*.dat filter=mark\n"), ("b.dat", "b\n")):
            (other / name).parent.mkdir(parents=True, exist_ok=True)
            (other / name).write_text(text, encoding="utf-8", newline="\n")
        (other / "githooks" / "post-merge").chmod(0o755)
        self.git(other, "add", "-A")
        self.git(other, "update-index", "--chmod=+x", "githooks/post-merge")
        self.git(other, "commit", "-q", "-m", "feat(x): add the job's scripts")
        tip = self.git(other, "rev-parse", "HEAD")
        self.git(other, "push", "-q", "origin", "dispatch/x")
        self.rec.update(kind="task", retry="resume", round=2)
        tree = dispatch_job.make_worktree(self.cfg, self.rec)
        self.assertEqual(self.git(tree, "rev-parse", "HEAD"), tip)
        self.assertEqual((tree / "b.dat").read_text(encoding="utf-8"), "b\n")
        self.assertEqual(list(marks.iterdir()), [])

    def test_a_resumed_rounds_worktree_is_made_with_no_checkout_and_checked_out_with_no_hooks_or_attributes(self):
        """A run_in project's fix or resumed round adds its worktree with no checkout and checks it out under an empty
        hooks folder and the empty tree's attributes, as does a fresh retry, whose start can be a batch branch; a project with
        no run_in adds it as before."""
        seen = []

        def run(argv, *a, **kw):
            seen.append(argv[3:])
            return completed("")
        for retry, kind, run_in, split in (("resume", "task", True, True), (None, "fix", True, True), ("fresh", "task", True, True),
                                           ("resume", "task", False, False), (None, "fix", False, False)):
            with self.subTest(retry=retry, kind=kind, run_in=run_in):
                seen.clear()
                cfg = self.cfg if run_in else self.cfg._replace(run_in=None)
                rec = {**self.rec, "kind": kind, "retry": retry, "round": 3}
                with mock.patch.object(dispatch_job, "fetch"), mock.patch.object(dispatch_job, "_forward"):
                    dispatch_job.make_worktree(cfg, rec, run)
                adds = [a for a in seen if a[:2] == ["worktree", "add"]]
                self.assertEqual(len(adds), 1, seen)
                self.assertEqual("--no-checkout" in adds[0], split, adds)
                checkouts = [a for a in seen if "checkout" in a]
                self.assertEqual(len(checkouts), int(split), seen)
                for a in checkouts:
                    self.assertTrue(any(x.startswith("core.hooksPath=") for x in a), a)
                    self.assertIn(f"attr.tree={dispatch_push_guard.EMPTY_TREE}", a)

    def test_the_clone_runs_one_check_at_a_time_for_the_docs_check_and_the_gate(self):
        """The docs map check of a text request runs after the push lock is released, while a sync can run the gate."""
        folder = self.root / "guard"
        folder.mkdir()
        (folder / dispatch_push_guard.GATE).write_text("#!/bin/sh\n", encoding="utf-8")
        self.relay.hooks = folder
        live, most, guard = [], [0], threading.Lock()

        def step(name, *args, data=None, timeout=0):
            with guard:
                live.append(1)
                most[0] = max(most[0], len(live))
            time.sleep(0.3)
            with guard:
                live.pop()
            return completed("")
        with mock.patch.object(self.relay, "_step", side_effect=step):
            threads = [threading.Thread(target=lambda: self.relay.docs("a" * 40)), threading.Thread(target=self.relay.gate)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
        self.assertEqual(most[0], 1)

    def test_two_checks_in_one_clone_at_once_keep_each_its_own_script_and_output(self):
        shims = self.root / "fake" / "shims"
        env = {**os.environ, "PATH": os.environ.get("PATH", "") + os.pathsep + str(shims), "MSYS_NO_PATHCONV": "1"}

        def inside():
            return subprocess.Popen(["sh", str(SCRIPT), "inside", self.clone.as_posix(), "60"], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        slow = inside()
        slow.stdin.write(b"sleep 3\necho slow-done\n")
        slow.stdin.close()
        slow.stdin = None  # trap: communicate flushes a stdin it still holds, and on Python 3.11 that raises on a closed file
        time.sleep(1)
        quick = inside()
        quick_out, _ = quick.communicate(b"echo quick-done\n", timeout=60)
        slow_out, slow_err = slow.communicate(timeout=60)
        self.assertEqual((quick.returncode, quick_out.decode("utf-8").strip()), (0, "quick-done"))
        self.assertEqual((slow.returncode, slow_out.decode("utf-8").strip()), (0, "slow-done"), slow_err)
        self.assertEqual(list((self.clone / ".git" / "llmorc").glob("inside*")), [])

    def test_a_failing_rerun_gate_in_the_clone_refuses_the_push_after_a_command_that_reads_stdin_too(self):
        folder = self.root / "guard"
        folder.mkdir()
        self.relay.hooks = folder
        self.commit()
        past_the_shells_buffer = "# a gate longer than a shell reads of its script at once\n" * 400
        for label, first in (("fails", ""), ("reads stdin, then fails", "cat > /dev/null\n" + past_the_shells_buffer)):
            with self.subTest(label):
                (folder / dispatch_push_guard.GATE).write_text(f"#!/bin/sh\n{first}echo 'test_b failed' >&2\nexit 1\n",
                                                               encoding="utf-8", newline="\n")
                why = self.relay.sync()
                self.assertIn("the rerun gate refused the push in the clone (exit 1): test_b failed", why)
                self.assertEqual(self.origin_head(), "")

    def test_a_check_in_the_clone_is_ended_there_with_what_it_started_before_the_hosts_wait_runs_out(self):
        if subprocess.run(["sh", "-c", "command -v timeout"], capture_output=True, check=False).returncode != 0:
            self.skipTest("this host's sh has no timeout")
        marker = self.root / "ran-on"
        started = time.monotonic()
        with mock.patch.object(dispatch_relay, "INSIDE_SPARE_S", 59):
            code, said = self.relay.inside(f"(sleep 3; touch '{marker.as_posix()}') &\nsleep 50\n", timeout=60)
        self.assertEqual(code, 124)
        self.assertIn("the check ran past its limit of 1 s and was ended", said)
        self.assertLess(time.monotonic() - started, 30)
        time.sleep(4)
        self.assertFalse(marker.exists())

    def test_a_tip_that_tracks_the_body_file_is_refused_and_no_body_is_written_through_a_link(self):
        self.commit("feat(x): add the body file", BODY_FILE, b"The body.\n")
        self.assertIn(f"the branch's tip tracks {BODY_FILE}", self.relay.sync())
        self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), ("", self.start))
        owners = self.root / "owners.txt"
        owners.write_text("the owner's\n", encoding="utf-8")
        try:
            os.symlink(owners, self.host / BODY_FILE)
        except OSError:
            self.skipTest("no symbolic link can be made here")
        with self.assertRaisesRegex(dispatch_iso.IsoError, "is a link or not a file"):
            dispatch_iso.write_body(self.host, "the job's text\n")
        self.assertEqual(owners.read_text(encoding="utf-8"), "the owner's\n")

    def test_a_safety_jobs_first_push_brings_the_clones_body_file_for_the_body_mode_state_table_gate(self):
        self.rec.update(safety=True)
        self.cfg = self.cfg._replace(state_table_body=True)
        folder = self.root / "guard"
        dispatch_push_guard.write(folder, "dispatch/x", dispatch_push_guard.own_hooks(self.host), sandboxed=True)
        dispatch_push_guard.install(self.host, self.host, folder, sandboxed=True)
        self.assertTrue(dispatch_state_table.write(self.cfg, self.rec, folder))
        self.relay = dispatch_relay.Relay(self.cfg, self.rec, self.host, self.relay.job, self.hub, subprocess.run, folder)
        (self.clone / "tests").mkdir()
        self.commit("test(x): add the table's test", "tests/test_x.py", b"pass\n")
        why = self.relay.sync()
        self.assertIn(f"{BODY_FILE}, the pull request body file, is not in the worktree", why)
        self.assertEqual(self.origin_head(), "")
        table = "## State table\n\n| State | Action | Front end | Expected |\n|---|---|---|---|\n| a | b | c | d |\n\nTests: tests/test_x.py\n"
        (self.clone / BODY_FILE).write_text(table, encoding="utf-8", newline="\n")
        self.assertEqual(self.relay.sync(), "")
        self.assertEqual(self.origin_head(), self.git(self.clone, "rev-parse", "HEAD"))
        self.assertEqual((self.host / BODY_FILE).read_text(encoding="utf-8"), table)

    def test_a_body_file_an_earlier_push_left_in_the_tree_is_removed_when_the_clone_has_none_never_through_a_link(self):
        self.rec.update(safety=True)
        self.cfg = self.cfg._replace(state_table_body=True)
        folder = self.root / "guard"
        dispatch_push_guard.write(folder, "dispatch/x", dispatch_push_guard.own_hooks(self.host), sandboxed=True)
        dispatch_push_guard.install(self.host, self.host, folder, sandboxed=True)
        self.assertTrue(dispatch_state_table.write(self.cfg, self.rec, folder))
        self.relay = dispatch_relay.Relay(self.cfg, self.rec, self.host, self.relay.job, self.hub, subprocess.run, folder)
        (self.clone / "tests").mkdir()
        self.commit("test(x): add the table's test", "tests/test_x.py", b"pass\n")
        owners = self.root / "owners.txt"
        owners.write_text("the owner's\n", encoding="utf-8")
        table = "## State table\n\n| State | Action | Front end | Expected |\n|---|---|---|---|\n| a | b | c | d |\n\nTests: tests/test_x.py\n"
        for label in ("a file", "a link"):
            with self.subTest(label):
                if label == "a file":
                    (self.host / BODY_FILE).write_text(table, encoding="utf-8", newline="\n")
                else:
                    try:
                        os.symlink(owners, self.host / BODY_FILE)
                    except OSError:
                        self.skipTest("no symbolic link can be made here")
                why = self.relay.sync()
                self.assertIn(f"{BODY_FILE}, the pull request body file, is not in the worktree", why)
                self.assertFalse(os.path.lexists(self.host / BODY_FILE))
                self.assertEqual((self.origin_head(), owners.read_text(encoding="utf-8")), ("", "the owner's\n"))

    def test_a_clone_with_no_new_commit_has_nothing_to_push(self):
        self.assertEqual(self.relay.sync(), "")
        self.assertEqual(self.origin_head(), "")
        self.assertIn("nothing to push", self.relay._sync())

    def test_a_push_the_host_refuses_is_the_answer_and_the_commits_stay_taken(self):
        self.commit()
        with mock.patch.object(dispatch_relay.dispatch_push, "push", return_value=(None, "pre-push hook: precheck failed")):
            why = self.relay.sync()
        self.assertIn("the push of", why)
        self.assertIn("precheck failed", why)
        self.assertEqual(self.origin_head(), "")
        self.assertEqual(self.relay.sync(), "")
        self.assertEqual(self.origin_head(), self.git(self.clone, "rev-parse", "HEAD"))

    def test_the_end_pushes_what_the_job_left_and_a_report_job_pushes_nothing(self):
        tip = self.commit()
        self.assertEqual(self.relay.end(), "")
        self.assertEqual(self.origin_head(), tip)
        self.rec["report"] = True
        self.assertEqual(self.relay.end(), "")
        with mock.patch.object(dispatch_relay.stop_writes, "reason", return_value="STOP_WRITES is set"):
            self.rec["report"] = False
            self.assertIn("writes are stopped", self.relay.end())

    def test_the_wall_push_takes_and_pushes_nothing_for_a_report_job_or_while_the_switch_is_on(self):
        tip = self.commit()
        for label, report, reason, said in (("report job", True, None, "this job pushes nothing"),
                                            ("switch on", False, "STOP_WRITES is set", "writes are stopped")):
            with self.subTest(label), mock.patch.object(dispatch_relay.stop_writes, "reason", return_value=reason):
                self.rec["report"] = report
                self.assertIn(said, self.relay.sync(quick=True, wait_s=1))
                self.assertEqual((self.origin_head(), self.git(self.host, "rev-parse", "HEAD")), ("", self.start))
        self.rec["report"] = False
        self.assertEqual(self.relay.sync(quick=True, wait_s=1), "")
        self.assertEqual(self.origin_head(), tip)

    def test_an_end_whose_push_fails_after_a_good_take_is_named_by_the_isolates_note(self):
        tip = self.commit()
        iso = dispatch_iso.Isolate(self.cfg, self.rec, self.host, None, lambda proc: None, hub=self.hub)
        iso.job, iso.relay = self.relay.job, self.relay
        with mock.patch.object(dispatch_relay.dispatch_push, "push", return_value=(None, "pre-push hook: precheck failed")):
            note = iso.left(None)
        self.assertEqual(self.git(self.host, "rev-parse", "HEAD"), tip)
        self.assertIn(f"took commit {tip[:7]} into the host tree", note)
        self.assertIn("precheck failed", note)

    def test_a_push_request_is_answered_with_the_push(self):
        tip = self.commit()
        code, said = self.asked("push")
        self.assertEqual((code, self.origin_head()), (0, tip))
        self.assertIn(f"pushed {tip[:7]} to dispatch/x", said)

    def test_a_request_is_refused_with_the_guards_reasons(self):
        self.commit()
        for args, why in ((("push", "extra"), "push takes no argument"), (("frobnicate",), "no request 'frobnicate'"),
                          (("text",), "text takes the pull request's title")):
            with self.subTest(args=args):
                code, said = self.asked(*args)
                self.assertEqual(code, 1)
                self.assertIn(why, said)
        self.assertEqual(self.origin_head(), "")
        with mock.patch.object(dispatch_relay.stop_writes, "reason", return_value="STOP_WRITES is set"):
            code, said = self.asked("push")
        self.assertEqual((code, self.origin_head()), (1, ""))
        self.assertIn("writes are stopped", said)
        self.rec["report"] = True
        self.assertIn("this job pushes nothing", self.asked("wait")[1])

    def test_a_text_request_pushes_then_opens_the_draft_or_edits_the_text_under_the_hosts_login(self):
        tip = self.commit()
        (self.clone / BODY_FILE).write_bytes(b"The body.\n")
        code, said = self.asked("text", "feat(x): add b")
        self.assertEqual((code, self.origin_head()), (0, tip))
        self.assertIn("#12 is open as a draft", said)
        self.assertEqual(self.hub.calls, [("create", "dispatch/x", "feat(x): add b", "The body.\n", self.cfg.trunk, [])])
        self.hub.existing, self.hub.calls = [12], []
        code, said = self.asked("text", "feat(x): add b again")
        self.assertEqual(code, 0)
        self.assertIn("the text of #12 is updated", said)
        self.assertEqual(self.hub.calls, [("edit", 12, "feat(x): add b again", "The body.\n")])

    def test_a_text_request_with_no_body_a_held_text_or_a_runner_owned_pull_request_is_refused(self):
        self.commit()
        self.assertIn(f"write the pull request body to {BODY_FILE}", self.asked("text", "feat(x): add b")[1])
        (self.clone / BODY_FILE).write_bytes(b"The body.\n")
        held = HubError("the text held for a person, nothing posted: 1 text findings")
        with mock.patch.object(self.hub, "create", side_effect=held):
            code, said = self.asked("text", "feat(x): add b")
        self.assertEqual(code, 1)
        self.assertIn("held", said)
        for change in ({"safety": True}, {"batch": "b"}, {"kind": "fix"}):
            with self.subTest(change=change):
                self.rec.update(change)
                self.assertIn("the runner opens and updates this job's pull request itself", self.asked("text", "feat(x): add b")[1])
                for key in change:
                    self.rec.pop(key)
                self.rec.update(safety=False, kind="task")

    def test_a_wait_request_pushes_then_runs_the_hosts_ci_wait_on_the_head(self):
        tip = self.commit()
        ran = []

        def run(argv, *a, **kw):
            if "ci-wait" in argv:
                ran.append(argv)
                return completed("all green", 0)
            return subprocess.run(argv, *a, **kw)
        self.relay.run = run
        code, said = self.asked("wait")
        self.assertEqual(code, 0)
        self.assertIn("CI is green", said)
        self.assertEqual((ran[0][ran[0].index("--sha") + 1], ran[0][ran[0].index("--branch") + 1], self.origin_head()), (tip, "dispatch/x", tip))
        self.assertIn("--block", ran[0])
        conflict = "CI x@abc: no CI runs while the branch conflicts with dev; merge the base in, resolve, and push"
        for exit_code, out, words in ((1, "nope", "CI is red"), (2, "nope", "had not finished"),
                                      (3, conflict, "no CI runs while the branch conflicts with dev; merge the base in")):
            with self.subTest(exit_code=exit_code):
                self.relay.run = lambda argv, *a, code=exit_code, out=out, **kw: completed(out, code) if "ci-wait" in argv else subprocess.run(argv, *a, **kw)
                code, said = self.asked("wait")
                self.assertEqual(code, 1)
                self.assertIn(words, said)
                self.assertEqual("had not finished" in said, exit_code == 2)

    def test_a_request_that_cannot_be_read_as_one_is_left_alone_not_looped_on(self):
        d = self.clone / ".git" / "llmorc"
        d.mkdir(parents=True, exist_ok=True)
        (d / "request").write_text("not an id!\npush\n", encoding="utf-8")
        self.assertFalse(self.relay.serve_once())
        self.assertFalse(self.relay.serve_once())
        (d / "request").write_text("x" * 9000, encoding="utf-8")
        self.assertFalse(self.relay.serve_once())


class Aids(Relaying):
    """What an armed job gets under run_in that it gets on the host (dispatch.multi_read, dispatch.light_start,
    dispatch.pre_read.before_push), and that it gets none of it with the key unset."""

    def armed(self, **key):
        """A new job's round 0, armed as dispatch_run arms it, started in its clone with the key set."""
        self.rec.update(round=0)
        cfg = make_config(self.root, run_in=self.cfg.run_in, **key)
        for aid in (dispatch_multi_read, dispatch_light):
            aid.arm(cfg, self.rec)
        self.make(**key)
        return self.relay.job.argv

    def test_each_arm_key_gives_the_clones_client_its_aid_and_none_with_the_key_unset(self):
        aids = self.clone / ".git" / "llmorc" / "aids"
        session = f"aids-{os.getpid()}"
        self.addCleanup(lambda: (Path(tempfile.gettempdir()) / f"single_reads-{session}.json").unlink(missing_ok=True))
        for label, key, field in (("key unset", {}, None),
                                  ("multi_read", {"multi_read": MultiRead(1)}, dispatch_multi_read.FIELD),
                                  ("light_start", {"light_start": LightStart(1)}, dispatch_light.FIELD)):
            with self.subTest(label):
                self.rec = dict(self.seed)
                argv = self.armed(**key)
                self.assertEqual({f for f in (dispatch_multi_read.FIELD, dispatch_light.FIELD) if self.rec.get(f)}, {field} - {None})
                settings = aids / "settings.json"
                if field is None:
                    self.assertFalse(aids.exists())
                    self.assertNotIn("--settings", argv)
                    continue
                self.assertEqual(argv[-2:], ["--settings", (self.clone / dispatch_clone_aids.SETTINGS).as_posix()])
                got = json.loads(settings.read_text(encoding="utf-8"))
                self.assertEqual(self.git(self.clone, "status", "--porcelain", "--untracked-files=all"), "")
                if field == dispatch_light.FIELD:
                    self.assertEqual(got, dispatch_light.SETTINGS)
                    self.assertFalse((aids / "tools").exists())
                    continue
                self.assertEqual(got["env"], {job_guard.MULTI_READ_ENV: "1"})
                tools = (aids / "tools").as_posix()
                self.assertIn(f"{tools}/agent_tools", dispatch_run.job_notes(self.cfg, self.rec, self.host))
                out = subprocess.run([sys.executable, "-I", f"{tools}/agent_tools", "where", "--grep", "^a", "--read", "a.txt"],
                                     cwd=self.clone, capture_output=True, text=True, check=False)
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertIn("a.txt:1: a", out.stdout)
                transcript = self.root / "transcript.jsonl"
                turn = {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "a.txt"}}]}}
                transcript.write_text("".join(json.dumps({**turn, "message": {**turn["message"], "id": f"m{n}"}}) + "\n" for n in range(4)),
                                      encoding="utf-8")
                hook = shlex.split(got["hooks"]["PostToolUse"][0]["hooks"][0]["command"])
                said = subprocess.run([sys.executable, "-I", *hook[1:]], cwd=self.clone, capture_output=True, text=True, check=False,
                                      input=json.dumps({"session_id": session, "transcript_path": str(transcript)}),
                                      env={**os.environ, **got["env"]})
                self.assertIn(f'`python "{Path(tools).resolve().as_posix()}/agent_tools" where',
                              json.loads(said.stdout or "{}").get("hookSpecificOutput", {}).get("additionalContext", ""), said.stderr)

    def read_kept(self):
        """The pre-read on before the first push, the record on disk, the model's read faked to name self.findings."""
        self.make(pre_read=PreRead(model="fable", before_push=True))
        dispatch_state.write(self.cfg.state_dir, self.rec)
        self.findings = [BLOCKER]

        def read(cfg, rec, pr, head, *a, **kw):
            return {"state": dispatch_preread.FINDINGS, "findings": self.findings, "model": "fable", "note": "read", "cost": 0.1,
                    "head": head}
        patch = mock.patch.object(dispatch_preread, "read", side_effect=read)
        self.reads = patch.start()
        self.addCleanup(patch.stop)

    def test_the_first_pushs_read_refuses_it_once_with_its_blockers_and_no_push_goes_before_the_job_is_told(self):
        self.read_kept()
        tip = self.commit()
        code, said = self.asked("push")
        self.assertEqual((code, self.origin_head(), self.reads.call_count), (1, "", 1))
        self.assertIn("names 1 blocker(s). This push is refused once", said)
        self.assertIn("1. src/a.py:3:", said)
        kept = dispatch_push_read.load(self.cfg, "x")
        self.assertEqual((kept["given"], kept["told"], kept["head"]), (True, True, tip))
        self.assertEqual(dispatch_push_read.fields(self.cfg, self.rec), {"push_read": kept})
        dispatch_push_read._keep(self.cfg, "x", {**kept, "told": False})
        for label, push in (("the wall push", lambda: self.relay.sync(quick=True, wait_s=1)), ("the end push", self.relay.end)):
            with self.subTest(label):
                self.assertIn(f"gave blockers the job has not been told of, so {tip[:7]} is not pushed", push())
                self.assertEqual(self.origin_head(), "")
        code, said = self.asked("push")
        self.assertEqual((code, self.origin_head()), (1, ""))
        self.assertIn("1. src/a.py:3:", said)
        self.assertTrue(dispatch_push_read.load(self.cfg, "x")["told"])
        code, said = self.asked("push")
        self.assertEqual((code, self.origin_head(), self.reads.call_count), (0, tip, 1))

    def test_a_read_with_no_blocker_the_key_unset_or_the_runners_own_push_lets_the_push_go(self):
        self.read_kept()
        on = self.cfg
        for label, findings, cfg, ask, reads in (("concerns only", [{**BLOCKER, "severity": "concern"}], on, True, 1),
                                                 ("key unset", [BLOCKER], on._replace(pre_read=None), True, 0),
                                                 ("before_push unset", [BLOCKER], on._replace(pre_read=PreRead(model="fable")), True, 0),
                                                 ("the wall push", [BLOCKER], on, False, 0)):
            with self.subTest(label):
                self.findings, self.relay.cfg, self.reads.call_count = findings, cfg, 0
                tip = self.commit(name=f"{label}.txt")
                if ask:
                    self.assertEqual(self.asked("push")[0], 0)
                else:
                    self.assertEqual(self.relay.sync(quick=True, wait_s=1), "")
                self.assertEqual((self.origin_head(), self.reads.call_count), (tip, reads))
                self.git(self.origin, "update-ref", "-d", "refs/heads/dispatch/x")
                dispatch_push_read.path(on, "x").unlink(missing_ok=True)


class GitMode(Relaying):
    """A plain git project's relay: the change record written through LocalHub at the head the runner pushed, local CI run
    at that head, and the stop-writes switch keyed by the project's name."""

    def fresh(self):
        """origin with no job branch, the host tree back at the start, no records, and a new clone holding the body file."""
        subprocess.run(["git", "-C", str(self.origin), "update-ref", "-d", "refs/heads/dispatch/x"], check=False)
        self.git(self.host, "reset", "-q", "--hard", self.start)
        self.rec = dict(self.seed)
        dispatch_state.record_path(self.cfg.state_dir, self.rec).unlink(missing_ok=True)
        self.records = Path(tempfile.mkdtemp(dir=self.root))
        self.make(host_kind="git", records=self.records, github="")
        (self.clone / BODY_FILE).write_bytes(b"The body.\n")
        self.tested, self.waited = [], []

        def run(argv, *a, **kw):
            if "ci-wait" in argv:
                self.waited.append(argv[argv.index("--sha") + 1])
                return completed("local CI passes", 0)
            return subprocess.run(argv, *a, **kw)
        self.relay.run = run

    def local_ci(self, cfg, head, run):
        """local_ci.run with the project's test command taken as passing: it keeps a result only in a live record at head."""
        recs = local_ci._records_at(cfg.records, cfg.project, head)
        if not recs:
            raise local_ci.LocalCiError(f"no open change record of {cfg.project} is at {head}, so no result is kept")
        self.tested.append(head)
        for rec in recs:
            local_ci._keep(cfg.records, cfg.project, rec["number"], head, {"status": "passes", "head": head, "tree": rec["tree"]})

    def changes(self):
        return [change_record.read(self.records, "demo", n) for n in change_record.numbers(self.records, "demo")]

    def said(self, *args):
        code, out = self.asked(*args)
        return ("ok" if code == 0 else "refused") + ": " + " ".join(out.split())

    def before_any_push(self):
        self.git(self.host, "push", "-q", "origin", "HEAD:refs/heads/dispatch/x")
        said = self.said("text", "feat(x): add b")
        return said, self.changes()

    def twice(self):
        tip = self.commit()
        first, second = self.said("text", "feat(x): add b"), self.said("text", "feat(x): add b again")
        recs = self.changes()
        return first, second, [(r["head"] == tip, r["title"], r["body"], r["state"]) for r in recs]

    def again(self):
        """The relay of a later round (a resume, a retry or a fix round), as a runner that died after the push leaves it: its
        record is built through new_record and carry from the first round's record read back from its file."""
        first = dispatch_state.read_file(dispatch_state.record_path(self.cfg.state_dir, self.rec))
        self.rec = dispatch_state.carry(dispatch_state.new_record(first["item"], first["kind"], first.get("text", ""), first["model"],
                                                                  first["effort"], first["safety"], first.get("area"),
                                                                  first["round"] + 1), first)
        self.relay = dispatch_relay.Relay(self.cfg, self.rec, self.host, self.relay.job, self.hub, self.relay.run)

    def later_round(self):
        tip = self.commit()
        pushed = self.relay.sync()
        self.again()
        said = self.said("text", "feat(x): add b")
        return pushed, "change 1 is written as a draft" in said, [r["head"] == tip for r in self.changes()]

    def unwritten(self):
        self.commit()
        with mock.patch.object(dispatch_relay.dispatch_state, "write", side_effect=PermissionError("held")):
            said = self.said("push")
        return said, self.origin_head(), self.rec.get(dispatch_relay.PUSHED)

    def failed_after_origin(self):
        tip = self.commit()
        real = dispatch_relay.dispatch_push.push

        def push(*a, **kw):
            real(*a, **kw)
            return None, "the remote end hung up unexpectedly"
        with mock.patch.object(dispatch_relay.dispatch_push, "push", side_effect=push):
            first = self.said("text", "feat(x): add b")
        second = self.said("text", "feat(x): add b")
        return ("hung up" in first and first.startswith("refused"), self.origin_head() == tip,
                "change 1 is written as a draft" in second, [r["head"] == tip for r in self.changes()])

    def another_hand(self):
        tip = self.commit()
        self.said("text", "feat(x): add b")
        (self.host / "c.txt").write_text("c\n", encoding="utf-8")
        self.git(self.host, "add", "c.txt")
        self.git(self.host, "commit", "-q", "-m", "feat(x): add c")
        self.git(self.host, "push", "-q", "origin", "HEAD:refs/heads/dispatch/x")
        self.git(self.clone, "pull", "-q", "--ff-only", str(self.host), "dispatch/x")
        self.again()
        said = self.said("wait")
        return said, [r["head"] == tip for r in self.changes()], self.tested, self.waited

    def push_after_result(self):
        first = self.commit()
        self.said("text", "feat(x): add b")
        self.said("wait")
        change_record.update(self.records, "demo", 1, lambda r: r.update(approval={"head": first, "by": "person", "at": "now"},
                                                                          state=change_record.APPROVED))
        second = self.commit("feat(x): add c", "c.txt")
        said = self.said("wait")
        rec = self.changes()[0]
        voided = [e["kind"] for e in rec["events"] if e["kind"].endswith("-void")]
        return (said.startswith("ok"), [h == second for h in self.tested], rec["head"] == second,
                rec["result"]["head"] == second, rec["approval"], rec["state"], voided, self.waited == [first, second])

    def stopped(self):
        self.commit()
        (self.records / "STOP_WRITES.demo").write_text("owner\n", encoding="utf-8")
        real = lambda project=None, repo=None, records=None: REASON(project, repo, self.records)  # noqa: E731
        with mock.patch.object(dispatch_relay.stop_writes, "reason", side_effect=real):
            said = [self.said(kind, *args)[:60] for kind, *args in (("text", "feat(x): add b"), ("wait",), ("push",))]
        return said, self.origin_head(), self.changes(), self.tested

    def unreadable(self):
        self.commit()
        where = change_record.path(self.records, "demo", 1)
        where.parent.mkdir(parents=True)
        where.write_text("{not json", encoding="utf-8")
        text, wait = self.said("text", "feat(x): add b"), self.said("wait")
        return ("is unreadable" in text, "is unreadable" in wait, text.startswith("refused"), wait.startswith("refused"),
                where.read_text(encoding="utf-8"), self.tested, self.waited)

    def test_a_record_and_a_result_are_kept_only_at_the_head_the_runner_pushed(self):
        pushed_none = "refused: the runner has pushed no commit of this job"
        rows = (
            ("text before any push", self.before_any_push, lambda got: (got[0].startswith(pushed_none), got[1]), (True, [])),
            ("text twice", self.twice, lambda got: (got[0].startswith("ok") and "change 1 is written as a draft" in got[0],
                                                    got[1].startswith("ok") and "the text of change 1 is updated" in got[1], got[2]),
             (True, True, [(True, "feat(x): add b again", "The body.\n", change_record.DRAFT)])),
            ("a push after a result", self.push_after_result, lambda got: got,
             (True, [False, True], True, True, None, change_record.OPEN, ["approval-void", "result-void"], True)),
            ("stop-writes on the project name", self.stopped, lambda got: got,
             (["refused: writes are stopped (STOP_WRITES.demo is set: owner)"] * 3, "", [], [])),
            ("an unreadable record", self.unreadable, lambda got: got, (True, True, True, True, "{not json", [], [])),
            ("a later round's relay", self.later_round, lambda got: got, ("", True, [True])),
            ("a record write that fails", self.unwritten, lambda got: (got[0][:60], *got[1:]),
             ("refused: the job record could not be written before the push", "", None)),
            ("a push that fails after reaching origin", self.failed_after_origin, lambda got: got, (True, True, True, [True])),
            ("a head another hand pushed", self.another_hand, lambda got: (got[0].startswith(pushed_none), *got[1:]), (True, [True], [], [])),
        )
        for name, act, seen, want in rows:
            with self.subTest(name), mock.patch.object(local_ci, "run", side_effect=self.local_ci):
                self.fresh()
                self.assertEqual(seen(act()), want)


class Isolating(unittest.TestCase):
    """The Isolate's end and wall push go through the relay; a job it never started pushes nothing."""

    def test_an_isolate_that_never_started_the_client_has_nothing_to_end_or_push(self):
        iso = dispatch_iso.Isolate(mock.Mock(), {}, Path("."), None, lambda proc: None, hub=None)
        iso.end()
        self.assertFalse(iso.push())
        self.assertEqual(iso.refused, "")

    def test_a_refusal_at_the_end_is_added_to_the_note_of_the_work_left_in_the_clone(self):
        iso = dispatch_iso.Isolate(mock.Mock(), {}, Path("."), None, lambda proc: None)
        iso.job, iso.refused = dispatch_iso.Job([], {}, "/c", "n"), "commit abc1234 is by Mallory"
        with mock.patch.object(dispatch_iso, "left", return_value="the job's clone /c holds commit abc1234"):
            self.assertEqual(iso.left(None), "the job's clone /c holds commit abc1234 (the runner did not take it: commit abc1234 is by Mallory)")
        with mock.patch.object(dispatch_iso, "left", return_value=None):
            self.assertIsNone(iso.left(None))


if __name__ == "__main__":
    unittest.main()
