"""Tests of project profiles (ADR-0016): Havne's model-facing text, pinned byte for byte."""

import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import config  # noqa: E402
import debate  # noqa: E402
import file_metadata  # noqa: E402
import orchestrator  # noqa: E402
import profiles  # noqa: E402
import reviewer_prompt  # noqa: E402
from support import QUOTED_DIFF, REVIEWER_CLEAN, NoSleep, fake_ollama  # noqa: E402


def demo_profile(tmp: Path) -> Path:
    """Havne's profile copied as 'demo', with its own version, core note and no index."""
    folder = tmp / "demo"
    shutil.copytree(profiles.DEFAULT, folder)
    spec = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
    spec.update(name="demo", prompt_version="demo-1", index=False)
    (folder / "profile.json").write_text(json.dumps(spec), encoding="utf-8")
    (folder / "layer_core.txt").write_bytes(b"FILE LAYER: demo core\n")
    return folder


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class HavneBytesTests(unittest.TestCase):
    """What Havne's debates send at v17; a move into a
    profile must leave every value here as it is."""

    def test_the_prompts_are_unchanged(self):
        self.assertEqual(reviewer_prompt.PROMPT_VERSION, "v17-fenced-author-text")
        self.assertEqual({name: sha(text) for name, text in (
            ("impl", config.REVIEWER_IMPL_PROMPT),
            ("header", config.REVIEWER_HEADER_PROMPT),
            ("engineer", reviewer_prompt.AUTO_ENGINEER_PROMPT))},
            {"impl": "73b036503202f7d2", "header": "e8bafe94b3925d6c",
             "engineer": "e33a6173c587ba59"})

    def test_the_layer_notes_are_unchanged(self):
        self.assertEqual({layer: sha(file_metadata.get_layer_constraints(layer))
                          for layer in ("core", "bridge", "app", "unknown", "other")},
                         {"core": "716d6ebdc7e64d63", "bridge": "2866097d92a0474a",
                          "app": "d7e11eae0b0db467", "unknown": "93eb6a7db7b10c45",
                          "other": "93eb6a7db7b10c45"})

    def test_the_transcripts_and_fingerprints_are_unchanged(self):
        bridge = (TESTS.parent / "docs" / "fixtures" / "qttune_bridge_refactor.diff"
                  ).read_text(encoding="utf-8")
        for diff, mode, transcript, fingerprint in (
                (QUOTED_DIFF, debate.MEASUREMENT_MODE, "4f0213b7f70c6884", "9b508448b16d6f28"),
                (bridge, debate.DEBATE_MODE, None, "dd9ec520961bb968")):
            setup = debate._prepare(diff, "", False)
            with self.subTest(fingerprint):
                self.assertEqual(debate._run_settings(setup, mode, 3, {})["prompt_fingerprint"],
                                 fingerprint)
                if transcript:
                    self.assertEqual(sha(debate._render_transcript("p", setup, 1)), transcript)

    def test_each_path_gets_its_layer(self):
        for path, layer in (
                ("core/src/x.cpp", "core"), ("// core/src/x.cpp", "core"),
                ("Core\\Src\\X.cpp", "core"), ("app/core/x.cpp", "core"),
                ("+++ b/app/foo.cpp", "bridge"), ("src/bridge/y.cpp", "bridge"),
                ("app/qml/Main.qml", "app"), ("app/ui/x.cpp", "app"), ("x.qml", "app"),
                ("gui/w.cpp", "app"), ("hardcore/x.cpp", "unknown"),
                ("docs/x.md", "unknown"), ("", "unknown"), (None, "unknown")):
            with self.subTest(path):
                self.assertEqual(file_metadata.identify_layer(path), layer)


class LoaderTests(unittest.TestCase):

    def test_a_text_loses_exactly_one_final_newline_and_needs_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.txt"
            for raw, text in ((b"a\r\nb\n\n", "a\r\nb\n"), (b"x\n", "x"), (b"\n", "")):
                path.write_bytes(raw)
                self.assertEqual(profiles.read_text(path), text)
            path.write_bytes(b"no newline")
            with self.assertRaisesRegex(profiles.ProfileError, "must end with one newline"):
                profiles.read_text(path)

    def test_a_broken_profile_names_what_is_wrong(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with self.assertRaisesRegex(profiles.ProfileError, "cannot read"):
                profiles.load(folder)
            (folder / "profile.json").write_text('{"name": "x"}', encoding="utf-8")
            with self.assertRaisesRegex(profiles.ProfileError, "lacks 'texts'"):
                profiles.load(folder)


class SelectionTests(NoSleep):

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)

    def test_a_review_sends_and_records_its_profile(self):
        demo = profiles.load(demo_profile(self.tmp))
        with fake_ollama(REVIEWER_CLEAN) as post:
            out = debate.run_round1_review("p", QUOTED_DIFF, profile=demo)
        request = post.call_args.kwargs["json"]["messages"]
        self.assertEqual(request[0]["content"], demo.reviewer + demo.impl_scope)
        self.assertIn("FILE LAYER: demo core\n", request[1]["content"])
        meta = json.loads(Path(out["record_path"]).read_text(encoding="utf-8"))["metadata"]
        self.assertEqual((meta["profile"], meta["prompt_version"]), ("demo", "demo-1"))
        self.assertEqual(meta["repo_context_pack"]["skipped"], "profile demo uses no repo index")

    def test_the_toy_profile_reviews_its_fixture_with_its_own_texts(self):
        toy = profiles.load(profiles.DEFAULT.parent / "toy")
        diff = (TESTS.parent / "docs" / "fixtures" / "toy" / "lib_reads_a_file.diff"
                ).read_text(encoding="utf-8")
        held = 'with open(path, encoding="utf-8") as handle:'
        reply = {"verdict": "reject", "questions": [], "nits": [], "blockers": [
            {"claim": "I/O in lib/", "file": "lib/stats.py", "quote": held},
            {"claim": "prints in lib/", "file": "lib/stats.py", "quote": "print(path)"}]}
        with fake_ollama(reply) as post:
            out = debate.run_round1_review("p", diff, profile=toy)
        system, user = (m["content"] for m in post.call_args.kwargs["json"]["messages"])
        self.assertEqual(system, toy.reviewer + toy.impl_scope)
        self.assertTrue(user.startswith(f"\n{toy.transcript_header}\n<<<BEGIN DATA "))
        self.assertIn(">>>\np\n<<<END DATA ", user)
        self.assertIn(f"\n{toy.note('lib')}\n", user)
        self.assertEqual(out["blockers"], 1)
        meta = json.loads(Path(out["record_path"]).read_text(encoding="utf-8"))["metadata"]
        self.assertEqual((meta["profile"], meta["prompt_version"]), ("toy", "toy-4"))
        self.assertEqual(meta["repo_context_pack"]["base_check"], {"checked": 1, "mismatched": []})
        self.assertIn("[lib/stats.py] (lib): Pure statistics over lists of numbers; no I/O.", user)
        for path, layer in (("lib/stats.py", "lib"), ("+++ b/cli/main.py", "cli"),
                            ("examples/toy/lib/x.py", "lib"), ("core/x.cpp", "unknown")):
            with self.subTest(path):
                self.assertEqual(toy.layer_of(path).name, layer)

    def test_project_names_the_profile_and_havne_is_the_default(self):
        projects = self.tmp / "projects.json"
        projects.write_text(json.dumps({"projects": {
            "demo": {"root": ".", "profile": str(demo_profile(self.tmp))},
            "plain": {"root": "."}}}), encoding="utf-8")
        diff = self.tmp / "x.diff"
        diff.write_text(QUOTED_DIFF, encoding="utf-8")
        seen = []
        run = mock.patch.object(orchestrator, "run_debate", side_effect=lambda *a, **kw: (
            seen.append(kw["profile"].name) or {"final_verdict": "APPROVED_FOR_MERGE"}))
        with run, mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(projects)}), \
                contextlib.redirect_stdout(io.StringIO()):
            for extra in (["--project", "demo"], ["--project", "plain"], []):
                orchestrator.main(["--proposal", "p", "--diff", str(diff), *extra])
        self.assertEqual(seen, ["demo", "havne", "havne"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            orchestrator.main(["--golden", "--project", "demo"])


if __name__ == "__main__":
    unittest.main()
