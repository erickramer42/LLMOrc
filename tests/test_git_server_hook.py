"""The shipped server hook on a temporary bare repository, git-hook-probe against it, and the probe record's table."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tasks import hook_probe
from tasks.__main__ import main

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "deploy" / "git-server" / "pre-receive"
TRUNK = "refs/heads/main"
SETTINGS = {"receive.denyDeletes": "true", "receive.denyNonFastForwards": "true", "receive.fsckObjects": "true",
            "receive.certNonceSeed": "seed-for-tests", "llmorc.trunk": TRUNK}
ENV = {**os.environ, **clean_env.GIT_WITHOUT_BACKGROUND_WORK, "GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": "t",
       "GIT_AUTHOR_EMAIL": "t@example.org", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}
SSH_KEYGEN = shutil.which("ssh-keygen")
NO_SSH = "ssh-keygen is not on this machine, so no push certificate can be signed: the signed pushes are not run"


def git(*args, cwd=None, data=None, env=None):
    return subprocess.run(["git", *args], cwd=cwd, input=data, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env or ENV, check=False, timeout=120)


def ok(*args, **kw):
    done = git(*args, **kw)
    if done.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {done.stderr}")
    return done.stdout.strip()


def install(bare: Path, body: str = "") -> None:
    hook = bare / "hooks" / "pre-receive"
    if body:
        hook.write_text(body, encoding="utf-8", newline="\n")
    else:
        shutil.copyfile(HOOK, hook)
    os.chmod(hook, 0o755)


class Server(unittest.TestCase):
    """A bare repository with the owner's settings and the real hook, its trunk at one commit, and a client clone."""

    landing = "SHA256:not-a-key-of-these-tests"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.bare = self.dir / "server.git"
        ok("init", "-q", "--bare", str(self.bare))
        for key, value in {**SETTINGS, "llmorc.landingKey": self.landing}.items():
            ok("-C", str(self.bare), "config", key, value)
        self.client = self.dir / "client"
        ok("init", "-q", "-b", "main", str(self.client))
        self.base = self.commit("base")
        self.store(self.base)
        ok("-C", str(self.bare), "update-ref", TRUNK, self.base)
        install(self.bare)

    def store(self, *shas):
        """Copies the client's commits into the server's objects with no push, so no hook runs and no ref moves."""
        pack = subprocess.run(["git", "-C", str(self.client), "pack-objects", "--revs", "--stdout"],
                              input="".join(f"{s}\n" for s in shas).encode(), capture_output=True, env=ENV, check=True,
                              timeout=120).stdout
        subprocess.run(["git", "-C", str(self.bare), "unpack-objects", "-q"], input=pack, capture_output=True, env=ENV,
                       check=True, timeout=120)

    def commit(self, text, parent=None):
        (self.client / "f.txt").write_text(text, encoding="utf-8")
        ok("-C", str(self.client), "add", "f.txt")
        tree = ok("-C", str(self.client), "write-tree")
        return ok("-C", str(self.client), "commit-tree", tree, "-m", text, *(["-p", parent] if parent else []))

    def push(self, *specs, signed=False):
        flag = "--signed" if signed else "--no-signed"
        return git("-C", str(self.client), "push", flag, "--porcelain", str(self.bare), *specs)

    def ref(self, name):
        done = git("-C", str(self.bare), "rev-parse", "--verify", "-q", name)
        return done.stdout.strip() or None

    def assert_refused(self, done, ref, why):
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn(f"{hook_probe.MARK} {ref}: {why}", done.stderr)
        self.assertIn(hook_probe.DECLINED, done.stdout)


class UnsignedPushes(Server):
    def test_each_unsigned_push_is_refused_or_taken(self):
        child = self.commit("child", self.base)
        other = self.commit("other root")
        rows = (
            ("a new dispatch branch", [f"{self.base}:refs/heads/dispatch/a"], {}, None, {"refs/heads/dispatch/a": self.base}),
            ("a dispatch branch's fast-forward", [f"{child}:refs/heads/dispatch/b"], {"refs/heads/dispatch/b": self.base},
             None, {"refs/heads/dispatch/b": child}),
            ("a dispatch branch's non-fast-forward", [f"+{other}:refs/heads/dispatch/c"],
             {"refs/heads/dispatch/c": self.base}, ("refs/heads/dispatch/c", "not a fast-forward"),
             {"refs/heads/dispatch/c": self.base}),
            ("a dispatch branch's deletion", [":refs/heads/dispatch/d"], {"refs/heads/dispatch/d": self.base},
             ("refs/heads/dispatch/d", "a deletion"), {"refs/heads/dispatch/d": self.base}),
            ("a branch outside dispatch/", [f"{self.base}:refs/heads/feature"], {},
             ("refs/heads/feature", "not under refs/heads/dispatch/"), {"refs/heads/feature": None}),
            ("a branch named like dispatch", [f"{self.base}:refs/heads/dispatcher/x"], {},
             ("refs/heads/dispatcher/x", "not under refs/heads/dispatch/"), {"refs/heads/dispatcher/x": None}),
            ("another ref space", [f"{self.base}:refs/notes/x"], {}, ("refs/notes/x", "not under refs/heads/dispatch/"),
             {"refs/notes/x": None}),
            ("a tag", [f"{self.base}:refs/tags/v1"], {}, ("refs/tags/v1", "a tag"), {"refs/tags/v1": None}),
            ("a tag's deletion", [":refs/tags/v0"], {"refs/tags/v0": self.base}, ("refs/tags/v0", "a deletion"),
             {"refs/tags/v0": self.base}),
            ("the trunk's fast-forward", [f"{child}:{TRUNK}"], {},
             (TRUNK, "the trunk moves only in a push with a good certificate"), {TRUNK: self.base}),
            ("the trunk's deletion", [f":{TRUNK}"], {}, (TRUNK, "a deletion"), {TRUNK: self.base}),
            ("a dispatch branch beside a refused line", [f"{self.base}:refs/heads/dispatch/e", f"{self.base}:refs/heads/x"],
             {}, ("refs/heads/x", "not under refs/heads/dispatch/"), {"refs/heads/dispatch/e": None, "refs/heads/x": None}),
        )
        for label, specs, before, refused, after in rows:
            with self.subTest(label):
                for name, sha in before.items():
                    ok("-C", str(self.bare), "update-ref", name, sha)
                done = self.push(*specs)
                if refused:
                    self.assert_refused(done, *refused)
                else:
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertNotIn(hook_probe.MARK, done.stderr)
                for name, sha in after.items():
                    self.assertEqual(self.ref(name), sha, name)


class HookValues(Server):
    """The hook run by git as receive-pack runs it, with each certificate value and setting set by the test: a value a
    real push cannot be made to send (a replayed nonce, a bad signature) is given the way receive-pack exports it."""

    landing = "SHA256:landing"

    def setUp(self):
        super().setUp()
        self.child = self.commit("child", self.base)
        self.other = self.commit("other root")
        self.store(self.child, self.other)
        self.cert = ok("-C", str(self.bare), "hash-object", "-w", "--stdin", data="certificate\n")
        self.lines = self.dir / "lines"

    def run_hook(self, env, line=None):
        self.lines.write_text(line or f"{self.base} {self.child} {TRUNK}\n", encoding="utf-8", newline="\n")
        return git("-C", str(self.bare), "hook", "run", f"--to-stdin={self.lines}", "pre-receive",
                   env={**{k: v for k, v in ENV.items() if not k.startswith("GIT_PUSH_CERT")}, **env})

    def good(self):
        return {"GIT_PUSH_CERT": self.cert, "GIT_PUSH_CERT_STATUS": "G", "GIT_PUSH_CERT_NONCE_STATUS": "OK",
                "GIT_PUSH_CERT_KEY": self.landing}

    def test_the_trunk_moves_only_with_every_certificate_value_good(self):
        self.assertEqual(self.run_hook(self.good()).returncode, 0, self.run_hook(self.good()).stderr)
        drop = lambda key: {k: v for k, v in self.good().items() if k != key}  # noqa: E731
        rows = [("no certificate", {})]
        rows += [(f"no {key}", drop(key)) for key in self.good()]
        rows += [(f"status {s}", {**self.good(), "GIT_PUSH_CERT_STATUS": s}) for s in ("B", "U", "X", "Y", "R", "E", "N", "")]
        rows += [(f"nonce {s}", {**self.good(), "GIT_PUSH_CERT_NONCE_STATUS": s})
                 for s in ("SLOP", "BAD", "MISSING", "UNSOLICITED", "")]
        rows += [("another key", {**self.good(), "GIT_PUSH_CERT_KEY": "SHA256:other"}),
                 ("a key that only starts like the landing key", {**self.good(), "GIT_PUSH_CERT_KEY": self.landing + "x"}),
                 ("a certificate that is no object", {**self.good(), "GIT_PUSH_CERT": "1" * 40})]
        for label, env in rows:
            with self.subTest(label):
                done = self.run_hook(env)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(f"{hook_probe.MARK} {TRUNK}: the trunk moves only", done.stderr)

    def test_a_good_certificate_moves_the_trunk_only_by_fast_forward_and_opens_nothing_else(self):
        rows = (
            ("a non-fast-forward", f"{self.base} {self.other} {TRUNK}", f"{TRUNK}: not a fast-forward"),
            ("a trunk's creation", f"{'0' * 40} {self.child} {TRUNK}", f"{TRUNK}: the trunk is not created by a push"),
            ("a deletion", f"{self.base} {'0' * 40} {TRUNK}", f"{TRUNK}: a deletion"),
            ("a tag", f"{'0' * 40} {self.child} refs/tags/v1", "refs/tags/v1: a tag"),
            ("another branch", f"{'0' * 40} {self.child} refs/heads/x", "refs/heads/x: not under refs/heads/dispatch/"),
            ("a tree for a commit", f"{self.base} {ok('-C', str(self.bare), 'rev-parse', self.base + '^{tree}')} {TRUNK}",
             f"{TRUNK}: the new object is a tree, not a commit"),
            ("an unread object name", f"{self.base} zz {TRUNK}", f"{TRUNK}: an update line whose object names"),
            ("a line with a fourth field", f"{self.base} {self.child} {TRUNK} more", "the push: an update line that is not"),
        )
        for label, line, says in rows:
            with self.subTest(label):
                done = self.run_hook(self.good(), line + "\n")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(f"{hook_probe.MARK} {says}", done.stderr)
        self.assertEqual(self.run_hook(self.good(), f"{self.base} {self.child} {TRUNK}").returncode, 0,
                         "a last line with no newline is not read")
        self.assertNotEqual(self.run_hook(self.good(), "\n").returncode, 0, "a push of no line was taken")

    def test_each_setting_missing_or_wrong_refuses_every_push(self):
        line = f"{'0' * 40} {self.base} refs/heads/dispatch/a\n"
        self.assertEqual(self.run_hook({}, line).returncode, 0)
        rows = [(f"{key} unset", key, None, f"{key} is not set") for key in (*SETTINGS, "llmorc.landingKey")]
        rows += [(f"{key} false", key, "false", f"{key} is false") for key in
                 ("receive.denyDeletes", "receive.denyNonFastForwards", "receive.fsckObjects")]
        rows += [("an empty nonce seed", "receive.certNonceSeed", "", "receive.certNonceSeed is empty"),
                 ("an empty landing key", "llmorc.landingKey", "", "llmorc.landingKey is empty"),
                 ("a trunk under dispatch/", "llmorc.trunk", "refs/heads/dispatch/main",
                  "llmorc.trunk refs/heads/dispatch/main is under refs/heads/dispatch"),
                 ("a trunk that is no branch", "llmorc.trunk", "main", "llmorc.trunk takes refs/heads/<name>")]
        for label, key, value, says in rows:
            with self.subTest(label):
                keep = ok("-C", str(self.bare), "config", "--get", key)
                if value is None:
                    ok("-C", str(self.bare), "config", "--unset", key)
                else:
                    ok("-C", str(self.bare), "config", key, value)
                done = self.run_hook({}, line)
                ok("-C", str(self.bare), "config", key, keep)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(f"{hook_probe.MARK} the push: {says}", done.stderr)
        with self.subTest("a push into a namespace"):
            done = self.run_hook({"GIT_NAMESPACE": "n"}, line)
            self.assertIn(f"{hook_probe.MARK} the push: a push into a namespace", done.stderr)


@unittest.skipIf(SSH_KEYGEN is None, NO_SSH)
class SignedPushes(Server):
    """Pushes signed with ssh keys (gpg.format ssh): the landing key, another key the server trusts, and a key it does not."""

    def setUp(self):
        keys = tempfile.TemporaryDirectory()
        self.addCleanup(keys.cleanup)
        self.keys = Path(keys.name)
        self.prints = {}
        allowed = []
        for name in ("landing", "trusted", "stranger"):
            key = self.keys / name
            subprocess.run([SSH_KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(key)], check=True,
                           capture_output=True, timeout=60)
            self.prints[name] = subprocess.run([SSH_KEYGEN, "-l", "-f", f"{key}.pub"], capture_output=True, text=True,
                                               check=True, timeout=60).stdout.split()[1]
            if name != "stranger":
                allowed.append(f"t@example.org {(self.keys / f'{name}.pub').read_text(encoding='utf-8').strip()}")
        (self.keys / "allowed").write_text("\n".join(allowed) + "\n", encoding="utf-8")
        self.landing = self.prints["landing"]
        super().setUp()
        ok("-C", str(self.bare), "config", "gpg.ssh.allowedSignersFile", str(self.keys / "allowed"))
        ok("-C", str(self.client), "config", "gpg.format", "ssh")

    def sign_with(self, name):
        ok("-C", str(self.client), "config", "user.signingkey", str(self.keys / name))

    def test_only_the_landing_key_moves_the_trunk_and_only_by_fast_forward(self):
        child = self.commit("child", self.base)
        other = self.commit("other root")
        rows = (
            ("another trusted key", "trusted", [f"{child}:{TRUNK}"], (TRUNK, "the trunk moves only"), self.base),
            ("a key the server does not know", "stranger", [f"{child}:{TRUNK}"], (TRUNK, "the trunk moves only"),
             self.base),
            ("the landing key, a non-fast-forward", "landing", [f"+{other}:{TRUNK}"], (TRUNK, "not a fast-forward"),
             self.base),
            ("the landing key, a tag", "landing", [f"{child}:refs/tags/v1"], ("refs/tags/v1", "a tag"), self.base),
            ("the landing key, the trunk's deletion", "landing", [f":{TRUNK}"], (TRUNK, "a deletion"), self.base),
            ("the landing key, a fast-forward", "landing", [f"{child}:{TRUNK}"], None, child),
        )
        for label, key, specs, refused, trunk in rows:
            with self.subTest(label):
                self.sign_with(key)
                done = self.push(*specs, signed=True)
                if refused:
                    self.assert_refused(done, *refused)
                else:
                    self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.ref(TRUNK), trunk)
                self.assertIsNone(self.ref("refs/tags/v1"))


class Probe(Server):
    def probe(self):
        return hook_probe.probe(str(self.bare), "demo")

    def test_the_real_hook_passes_and_leaves_one_dispatch_branch_and_the_trunk(self):
        rec = self.probe()
        self.assertTrue(rec["passed"], json.dumps(rec["checks"], indent=1))
        self.assertEqual(rec["remote"], str(self.bare))
        self.assertEqual(len(rec["left"]), 1)
        self.assertTrue(rec["left"][0].startswith("refs/heads/dispatch/llmorc-probe-"))
        refs = ok("-C", str(self.bare), "for-each-ref", "--format=%(refname)").split()
        self.assertEqual(sorted(refs), sorted([TRUNK, rec["left"][0]]))
        self.assertEqual(self.ref(TRUNK), self.base)

    def test_a_missing_or_wrong_hook_fails_the_probe(self):
        rows = (
            ("no hook", None, "a branch outside refs/heads/dispatch/ is refused"),
            ("a hook that takes every push", "#!/bin/sh\nexit 0\n", "a branch outside refs/heads/dispatch/ is refused"),
            ("a hook that refuses every push", "#!/bin/sh\necho 'llmorc-pre-receive: refused everything' >&2\nexit 1\n",
             "a branch outside refs/heads/dispatch/ is refused"),
            ("the real hook missing a setting", "unset llmorc.landingKey", "a new dispatch branch is taken"),
        )
        for label, hook, failed in rows:
            with self.subTest(label):
                self.setUp()
                if hook is None:
                    (self.bare / "hooks" / "pre-receive").unlink()
                elif hook.startswith("unset "):
                    ok("-C", str(self.bare), "config", "--unset", hook.split()[1])
                else:
                    install(self.bare, hook)
                rec = self.probe()
                self.assertFalse(rec["passed"])
                self.assertIn(failed, [c["name"] for c in rec["checks"] if not c["ok"]])
                self.assertEqual(self.ref(TRUNK), self.base)

    def test_the_command_writes_the_record_dispatch_reads(self):
        records = self.dir / "records"
        projects = self.dir / "projects.json"
        root = self.dir / "root"
        ok("init", "-q", str(root))
        host = {"kind": "git", "remote": str(self.bare), "server_guard": "hook", "land": "handoff"}
        projects.write_text(json.dumps({"projects": {"demo": {"root": str(root), "host": host}}}), encoding="utf-8")
        board = SimpleNamespace(dir=records / "tasks", projects_file=projects)
        with mock.patch("tasks.__main__.Board", return_value=board), contextlib.redirect_stdout(io.StringIO()) as out:
            code = main(["git-hook-probe", "--project", "demo"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("passed", out.getvalue())
        self.assertTrue(hook_probe.require(records, str(self.bare), "demo")["passed"])
        with mock.patch.dict("os.environ", {"LLMORCH_JOB_DENY_FILE": str(self.dir / "deny")}), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["git-hook-probe", "--project", "demo"]), 1)
        self.assertIn("refused", out.getvalue())


REMOTE = "ssh://git.example.org/acme/widget.git"


def record(**change):
    return {"format": hook_probe.FORMAT, "remote": REMOTE, "at": hook_probe.now().isoformat(timespec="seconds"),
            "passed": True, "checks": [], "left": [], **change}


class RecordTable(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.records = Path(tmp.name)

    def test_each_record_that_is_no_proof_refuses_and_names_the_command(self):
        old = (hook_probe.now() - hook_probe.MAX_AGE - timedelta(minutes=1)).isoformat(timespec="seconds")
        ahead = (hook_probe.now() + timedelta(hours=1)).isoformat(timespec="seconds")
        rows = (
            ("no record", None, "no probe record"),
            ("a record that cannot be read", "{not json", "cannot be read"),
            ("a record of another format", record(format=0), "not of format"),
            ("a failed probe", record(passed=False), "did not pass"),
            ("a passed that is not true", record(passed="yes"), "did not pass"),
            ("another remote's record", record(remote="ssh://git.example.org/acme/other.git"), "is of 'ssh://"),
            ("a stale record", record(at=old), "older than 30 days"),
            ("a record dated ahead", record(at=ahead), "ahead of the clock"),
            ("a record with no time", record(at="soon"), "no readable time"),
            ("a record with no zone", record(at="2026-12-31T00:00:00"), "no zone"),
        )
        for label, rec, says in rows:
            with self.subTest(label):
                file = hook_probe.path(self.records, REMOTE)
                if file.exists():
                    file.unlink()
                if rec is not None:
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text(rec if isinstance(rec, str) else json.dumps(rec), encoding="utf-8")
                with self.assertRaises(hook_probe.ProbeError) as caught:
                    hook_probe.require(self.records, REMOTE, "demo")
                self.assertIn(says, str(caught.exception))
                self.assertIn("python -m tasks git-hook-probe --project demo", str(caught.exception))
        hook_probe.write(self.records, record())
        self.assertTrue(hook_probe.require(self.records, REMOTE, "demo")["passed"])
        with self.assertRaisesRegex(hook_probe.ProbeError, "no records folder"):
            hook_probe.require(None, REMOTE, "demo")


if __name__ == "__main__":
    unittest.main()
