"""agent_tools state-backup and state-restore against a fake ssh that runs the remote commands in a local bash."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import (  # noqa: E402
    state_archive,
    state_backup,
    state_backup_record,
    state_restore,
    state_retention,
    state_scan,
    state_transcripts,
)
from agent_tools.state_backup_config import StateBackupError, parse  # noqa: E402
from agent_tools.state_backup_host import Host, SshTransport  # noqa: E402

FAKE = Path(__file__).resolve().parent / "fake_ssh.py"
UTC = timezone.utc
NOW = datetime(2026, 12, 28, 1, 15, tzinfo=UTC)
TOKEN = "ghp_" + "a1B2c3D4e5" * 4


BASH = shutil.which("bash") or "bash"


def shell_works() -> bool:
    try:
        done = subprocess.run([BASH, "-c", "find . -maxdepth 0 -printf x; df -Pk . | tail -n 1; gzip -V >/dev/null"],
                              capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and done.stdout.startswith("x")


def fake_encrypt(src: Path, dest: Path, cert: Path) -> None:
    dest.write_bytes(b"ENC" + src.read_bytes()[::-1])


def block(**extra) -> dict:
    return {"state_backup": {"host": "user@backup-host", "folder": "backups/demo", "include": ["projects.json", ".client",
            "mcp_records", "*.txt", ".env"], "exclude": ["mcp_records/**/runtime/**"], "min_free_gb": 0, **extra}}


@unittest.skipUnless(shell_works(), "needs bash with GNU find, df and gzip")
class StateBackupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root, self.home, self.records = self.base / "proj", self.base / "home", self.base / "records"
        self.sessions = self.base / "sessions"
        files = {"projects.json": '{"a": 1}', ".client/settings.json": "{}", "mcp_records/a.json": "[1]",
                 "mcp_records/dispatch/x/runtime/snap.json": "snapshot", "notes.txt": "plain\nlast line no newline",
                 ".env": "A=1", "leak.txt": f"token {TOKEN}\n", "mcp_records/tasks/board.json": "{}"}
        for rel, text in files.items():
            self.put(self.root / rel, text)
        self.put(self.sessions / "p1/s1.jsonl", '{"m": 1}\n')
        self.put(self.sessions / "p1/s2.jsonl", '{"m": 2}\n')
        self.home.mkdir()
        (self.base / "pub.pem").write_text("not a real certificate")
        patch = mock.patch.dict(os.environ, {"FAKE_SSH_HOME": self.home.as_posix(), "FAKE_SSH_BASH": BASH})
        patch.start()
        self.addCleanup(patch.stop)
        self.cfg = parse(block(transcripts={"root": str(self.sessions), "public_key": str(self.base / "pub.pem")}), "demo", self.root)
        self.host = Host(SshTransport("user@backup-host", (sys.executable, str(FAKE))), "backups/demo")

    @staticmethod
    def put(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run_apply(self, now=NOW, apply=True, cfg=None):
        return state_backup.execute(cfg or self.cfg, apply, self.host, self.records, now, fake_encrypt)

    def folder(self, kind):
        return self.home / "backups/demo" / kind

    def test_select_takes_the_includes_less_the_excludes_once_each_in_order(self):
        arcs = [e.arc for e in state_archive.select(self.root, self.cfg.include, self.cfg.exclude)]
        self.assertEqual(arcs, [".client/settings.json", ".env", "leak.txt", "mcp_records/a.json",
                                "mcp_records/tasks/board.json", "notes.txt", "projects.json"])

    def test_dry_run_reads_everything_and_writes_nothing_on_the_host(self):
        code, lines = self.run_apply(apply=False)
        text = "\n".join(lines)
        self.assertEqual(code, 0)
        self.assertIn("dry run", text)
        self.assertIn("state: 5 files", text)
        self.assertIn("2 refused", text)
        self.assertIn("refused .env: a credential file name (.env)", text)
        self.assertIn("refused leak.txt: holds a GitHub token", text)
        self.assertIn("2 of 2 transcripts to copy", text)
        self.assertFalse((self.home / "backups").exists())
        self.assertFalse(self.records.exists())

    def test_apply_streams_one_tested_owner_only_archive_and_records_it(self):
        code, lines = self.run_apply()
        self.assertEqual(code, 0, lines)
        names = sorted(p.name for p in self.folder("state").iterdir())
        self.assertEqual(names, ["state-demo-20261228T011500Z.tar.gz"])
        archive = self.folder("state") / names[0]
        with tarfile.open(archive) as tar:
            members = sorted(tar.getnames())
            manifest = tar.extractfile("STATE_BACKUP.json").read().decode()
            tail = tar.extractfile("notes.txt").read().decode()
        self.assertEqual(members, [".client/settings.json", "STATE_BACKUP.json", "mcp_records/a.json",
                                   "mcp_records/tasks/board.json", "notes.txt", "projects.json"])
        self.assertIn("credential file name", manifest)
        self.assertTrue(tail.endswith("last line no newline"))
        self.assertNotIn(TOKEN, archive.read_bytes().decode("latin-1"))
        if os.name != "nt":
            self.assertEqual(archive.stat().st_mode & 0o077, 0)
        self.assertEqual(state_backup_record.hours_since_good(self.records, "demo", NOW), 0)
        self.assertIn("host now uses", "\n".join(lines))

    def test_a_file_that_changed_size_since_it_was_listed_is_still_taken(self):
        path = self.root / "growing.log"
        path.write_text("0123456789" * 20)
        entry = state_archive.Entry(path, "growing.log", 3)
        sink = io.BytesIO()
        taken = state_archive.write_archive(sink, [entry], 1000, "demo", NOW)
        self.assertEqual((taken.files, taken.size), (1, 200))
        self.assertIsNone(state_archive.read_clean(state_archive.Entry(path, "growing.log", 3), 10).data)

    def test_a_run_that_would_leave_too_little_free_copies_nothing_and_says_so(self):
        with mock.patch.dict(os.environ, {"FAKE_SSH_FREE_KB": "100"}):
            code, lines = self.run_apply(cfg=parse(block(min_free_gb=200), "demo", self.root))
        self.assertEqual(code, 1)
        self.assertIn("nothing was copied", "\n".join(lines))
        self.assertFalse((self.home / "backups").exists())

    def test_a_dry_run_says_when_apply_would_refuse_for_free_space(self):
        with mock.patch.dict(os.environ, {"FAKE_SSH_FREE_KB": "100"}):
            code, lines = self.run_apply(apply=False, cfg=parse(block(min_free_gb=200), "demo", self.root))
        self.assertEqual(code, 0)
        self.assertIn("would refuse", "\n".join(lines))
        self.assertNotIn("would refuse", "\n".join(self.run_apply(apply=False)[1]))

    def test_a_local_read_error_while_sending_fails_the_put_and_commits_nothing(self):
        def broken(out):
            out.write(b"some bytes")
            raise PermissionError("read failed part-way")

        with self.assertRaises(StateBackupError) as ctx:
            self.host.put("transcripts", "t-x-12345678.gz.cms", broken)
        self.assertIn("read failed", str(ctx.exception))
        left = self.folder("transcripts")
        self.assertEqual([p for p in (left.iterdir() if left.exists() else []) if not p.name.endswith(".part")], [])

    def test_a_part_that_fails_its_test_is_deleted_and_never_renamed(self):
        with self.assertRaises(StateBackupError):
            size = self.host.put("state", "state-demo-20261228T011500Z.tar.gz", lambda out: out.write(b"not gzip at all"))
            self.host.commit("state", "state-demo-20261228T011500Z.tar.gz", size, archive=True)
        self.assertEqual(list(self.folder("state").iterdir()), [])
        size = self.host.put("transcripts", "t-x-12345678.gz.cms", lambda out: out.write(b"12345"))
        with self.assertRaises(StateBackupError):
            self.host.commit("transcripts", "t-x-12345678.gz.cms", size + 1, archive=False)
        self.assertEqual(list(self.folder("transcripts").iterdir()), [])

    def test_a_second_run_copies_only_the_changed_transcript_and_prunes_by_retention(self):
        self.run_apply()
        _, lines = self.run_apply(now=NOW + timedelta(days=1))
        self.assertIn("transcripts: 0 of 0 files", "\n".join(lines))
        self.put(self.sessions / "p1/s2.jsonl", '{"m": 2}\n{"m": 3}\n')
        _, lines = self.run_apply(now=NOW + timedelta(days=2))
        self.assertIn("transcripts: 1 of 1 files", "\n".join(lines))
        self.assertEqual(len(list(self.folder("transcripts").iterdir())), 2)
        tight = parse(block(keep_daily=2, keep_weekly=0), "demo", self.root)
        _, lines = self.run_apply(now=NOW + timedelta(days=3), cfg=tight)
        self.assertEqual(sorted(p.name[11:19] for p in self.folder("state").iterdir()), ["20261230", "20261231"])
        self.assertIn("past retention", "\n".join(lines))

    def test_no_public_key_sends_no_transcript(self):
        cfg = parse(block(transcripts={"root": str(self.sessions)}), "demo", self.root)
        _, lines = self.run_apply(cfg=cfg)
        self.assertIn("public_key is not set", "\n".join(lines))
        self.assertEqual(list(self.folder("transcripts").iterdir()), [])

    def test_the_cap_drops_the_oldest_and_a_run_leaves_the_newest_archive(self):
        for day in range(3):
            self.run_apply(now=NOW + timedelta(days=day))
        small = parse(block(cap_gb=0.000001), "demo", self.root)
        code, lines = self.run_apply(now=NOW + timedelta(days=3), cfg=small)
        self.assertIn("over the size cap", "\n".join(lines))
        self.assertTrue(any(p.name.startswith("state-demo-20261231") for p in self.folder("state").iterdir()))

    def test_restore_lists_shows_and_writes_only_to_a_new_empty_folder(self):
        self.run_apply()
        args = dict(project="demo", show=None, to=None, name=None, key=None)
        said = []
        with mock.patch.object(state_restore, "load", return_value=self.cfg):
            self.assertEqual(state_restore.main(SimpleNamespace(**args), SshTransport("h", (sys.executable, str(FAKE))), said.append), 0)
            self.assertIn("state-demo-20261228T011500Z.tar.gz", said[0])
            self.assertIn("transcripts (2 files", said[0])
            said.clear()
            state_restore.main(SimpleNamespace(**{**args, "show": "state-demo-20261228T011500Z.tar.gz"}),
                               SshTransport("h", (sys.executable, str(FAKE))), said.append)
            self.assertIn("projects.json", said[0])
            dest = self.base / "restored"
            said.clear()
            self.assertEqual(state_restore.main(SimpleNamespace(**{**args, "to": str(dest)}),
                                                SshTransport("h", (sys.executable, str(FAKE))), said.append), 0)
            self.assertEqual((dest / "projects.json").read_text(), '{"a": 1}')
            self.assertEqual(said[0][:14], "restored 6 fil")
            self.assertTrue(any("Ollama variants" in s for s in said))
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = state_restore.main(SimpleNamespace(**{**args, "to": str(dest)}),
                                          SshTransport("h", (sys.executable, str(FAKE))), said.append)
            self.assertEqual(code, 2)
            self.assertIn("never over files", err.getvalue())

    def test_ssh_down_ends_with_exit_2_and_no_traceback(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"FAKE_SSH_DOWN": "1"}), mock.patch.object(state_backup, "load", return_value=self.cfg), \
                contextlib.redirect_stderr(err):
            code = state_backup.main(SimpleNamespace(project="demo", apply=True, install=False),
                                     SshTransport("h", (sys.executable, str(FAKE))), self.records, NOW)
        self.assertEqual(code, 2)
        self.assertIn("ssh to h failed", err.getvalue())


class PureTest(unittest.TestCase):
    def test_retention_keeps_14_days_and_the_newest_of_each_of_8_older_weeks(self):
        names = [state_retention.state_name("demo", NOW - timedelta(days=d)) for d in range(40)]
        kept = state_retention.keep_names(names, 14, 8)
        wanted = {names[d] for d in [*range(14), 15, 22, 29, 36]}
        self.assertEqual(kept, wanted)

    def test_the_cap_drops_oldest_archives_then_oldest_transcripts_never_the_newest_archive(self):
        def state(day):
            return state_retention.Remote("state", state_retention.state_name("demo", NOW - timedelta(days=day)), 10, 0)
        listing = [state(0), state(1), state(2), state(3), state_retention.Remote("transcripts", "t-b", 10, 200),
                   state_retention.Remote("transcripts", "t-a", 10, 100)]
        names = [d.remote.name for d in state_retention.plan(listing, "demo", 14, 8, 45)]
        self.assertEqual(names, [listing[3].name, listing[2].name])
        names = [d.remote.name for d in state_retention.plan(listing, "demo", 14, 8, 5)]
        self.assertEqual(names, [listing[3].name, listing[2].name, listing[1].name, "t-a", "t-b"])

    def test_scan_names_and_token_shapes(self):
        for name in (".env", "a/.env.local", "deploy.PEM", "id_ed25519", "mcp_tokens.json", ".credentials.json", "my_secret.txt"):
            self.assertIsNotNone(state_scan.name_reason(name), name)
        for name in ("projects.json", "tokens.py", "env.md"):
            self.assertIsNone(state_scan.name_reason(name), name)
        for text in (TOKEN, "sk-ant-" + "x" * 40, "AKIA" + "A" * 16, "-----BEGIN OPENSSH PRIVATE KEY-----", "https://u:pw@host/x"):
            self.assertIsNotNone(state_scan.content_reason(text.encode()), text)
        self.assertIsNone(state_scan.content_reason(b"plain text with sk- and ghp_ words"))

    def test_config_refusals_name_the_fix(self):
        root = Path(".")
        for bad, text in ((dict(host="a b"), "state_backup.host"), (dict(folder="../x"), "state_backup.folder"),
                          (dict(include=[]), "state_backup.include"), (dict(nope=1), "takes only"),
                          (dict(keep_daily=0), "keep_daily"), (dict(transcripts={"root": "x", "nope": 1}), "transcripts")):
            with self.assertRaises(StateBackupError) as ctx:
                parse(block(**bad), "demo", root)
            self.assertIn(text, str(ctx.exception))
        with self.assertRaises(StateBackupError):
            parse({}, "demo", root)
        cfg = parse(block(), "demo", root)
        self.assertEqual((cfg.keep_daily, cfg.keep_weekly, cfg.cap_bytes // 1024 ** 3), (14, 8, 40))

    def test_restore_refuses_a_member_outside_the_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive, dest = Path(tmp) / "bad.tar.gz", Path(tmp) / "out"
            dest.mkdir()
            with tarfile.open(archive, "w:gz") as tar:
                info = tarfile.TarInfo("../evil.txt")
                info.size = 1
                tar.addfile(info, io.BytesIO(b"x"))
            with self.assertRaises(StateBackupError):
                state_restore.extract(archive, dest)
            self.assertFalse((Path(tmp) / "evil.txt").exists())

    def test_the_health_warning_names_a_missing_or_old_good_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            records, entry = Path(tmp), block()
            self.assertIsNone(state_backup_record.health_problem({}, "demo", records, NOW))
            self.assertIn("no good state archive", state_backup_record.health_problem(entry, "demo", records, NOW))
            state_backup_record.mark_good(records, "demo", "a", 1, 1, NOW - timedelta(hours=47))
            self.assertIsNone(state_backup_record.health_problem(entry, "demo", records, NOW))
            state_backup_record.mark_good(records, "demo", "a", 1, 1, NOW - timedelta(hours=49))
            self.assertIn("49 hours old", state_backup_record.health_problem(entry, "demo", records, NOW))

    def test_the_commands_parse_and_the_install_prints_the_job_and_the_key_setup(self):
        self.assertFalse(cli.parse(["state-backup", "--project", "demo"]).apply)
        self.assertEqual(cli.parse(["state-restore", "--project", "demo", "--to", "d"]).to, "d")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = state_backup.main(cli.parse(["state-backup", "--project", "demo", "--install", "--os", "linux"]))
        self.assertEqual(code, 0)
        self.assertIn("llmorch state-backup demo", out.getvalue())
        self.assertIn("state-backup.crt", out.getvalue())

    def test_openssl_is_found_beside_git_when_the_path_has_only_git_cmd(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "Git"
            for sub in ("cmd", "usr/bin"):
                (root / sub).mkdir(parents=True)
            (root / "cmd/git.exe").write_text("")
            (root / "usr/bin/openssl.exe").write_text("")
            which = {"git": str(root / "cmd/git.exe")}
            with mock.patch.object(state_transcripts.os, "name", "nt"), \
                    mock.patch.object(state_transcripts.shutil, "which", side_effect=lambda n: which.get(n)):
                self.assertEqual(state_transcripts.find_openssl(), str(root / "usr/bin/openssl.exe"))
                (root / "usr/bin/openssl.exe").unlink()
                self.assertIsNone(state_transcripts.find_openssl())

    def test_a_transcript_name_is_safe_unique_and_reversible_to_its_file_name(self):
        a, b = state_transcripts.remote_name("p/a.jsonl"), state_transcripts.remote_name("p~a.jsonl")
        self.assertNotEqual(a, b)
        self.assertRegex(a, r"t-p~a\.jsonl-[0-9a-f]{8}\.gz\.cms")
        self.assertEqual(state_restore.TRANSCRIPT_NAME.fullmatch(a).group(1), "p~a.jsonl")


@unittest.skipUnless(shutil.which("openssl") and shell_works(), "needs openssl and bash")
class OpensslRoundTripTest(unittest.TestCase):
    def test_a_transcript_is_unreadable_on_the_host_and_restores_with_the_private_key(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"FAKE_SSH_HOME": Path(tmp, "home").as_posix(), "FAKE_SSH_BASH": BASH}):
            base = Path(tmp)
            (base / "home").mkdir()
            made = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(base / "k.pem"),
                                   "-out", str(base / "c.pem"), "-days", "2", "-subj", "/CN=t"], capture_output=True, check=False)
            if made.returncode != 0:
                self.skipTest("openssl could not make a certificate here")
            secret = "a transcript with a secret line\n" * 50
            (base / "s").mkdir()
            (base / "s" / "one.jsonl").write_text(secret)
            cfg = parse(block(transcripts={"root": str(base / "s"), "public_key": str(base / "c.pem")}), "demo", base)
            host = Host(SshTransport("h", (sys.executable, str(FAKE))), "backups/demo")
            items, _ = state_transcripts.pending(cfg.transcripts, {})
            done = state_transcripts.copy(items, host, cfg.transcripts, base / "m.json", {}, NOW)
            self.assertEqual(done.files, 1)
            stored = next((base / "home/backups/demo/transcripts").iterdir())
            self.assertNotIn(b"secret", stored.read_bytes())
            out = base / "plain.jsonl"
            state_restore.decrypt(stored, base / "k.pem", out)
            self.assertEqual(out.read_text(), secret)


if __name__ == "__main__":
    unittest.main()
