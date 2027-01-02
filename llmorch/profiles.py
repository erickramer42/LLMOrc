"""Project profiles (ADR-0016): a codebase's model-facing texts and layer map, read from data files; standard library only."""

import functools
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from llmorch import local_reader, ui_copy_prompt
from llmorch.decisions import Decisions

PROFILES = Path(__file__).resolve().parent.parent / "profiles"
DEFAULT = PROFILES / "havne" if (PROFILES / "havne" / "profile.json").is_file() else PROFILES / "toy"
TEXTS = ("reviewer", "impl_scope", "header_scope", "engineer", "transcript_header")
LOCAL_TEXTS = ("reviewer", "engineer")
INDEX_LANGUAGES = ("c", "python")
DRAFT_MARK = "[DRAFT:"


class ProfileError(ValueError):
    """A profile folder that cannot be read; the message says why."""


@dataclass(frozen=True)
class Layer:
    name: str
    patterns: Tuple["re.Pattern[str]", ...]
    note: str


@dataclass(frozen=True)
class Profile:
    name: str
    prompt_version: str
    reviewer: str
    impl_scope: str
    header_scope: str
    engineer: str
    transcript_header: str
    layers: Tuple[Layer, ...]
    fallback: Layer
    index: Optional[str]
    index_file: Optional[Path]
    folder: Path
    repo: Optional[Path] = None
    local_review: bool = True
    decisions: Decisions = Decisions()

    def reviewer_prompt(self, header: bool) -> str:
        """The reviewer's standards and the scope clause for a header or an implementation."""
        if not self.local_review:
            raise ProfileError(f"{self.name}: a hosted-only profile has no reviewer or engineer text; "
                               "add them and drop local_review from profile.json to run the tribunal")
        scope = self.header_scope if header else self.impl_scope
        return local_reader.quote_rule(self.reviewer) + scope + ui_copy_prompt.addendum() + local_reader.addendum()

    def layer_of(self, path: Optional[str]) -> Layer:
        """The first layer with a pattern found in the lowercased path, else the fallback."""
        if not path:
            return self.fallback
        p = path.lower().replace("\\", "/")
        return next((layer for layer in self.layers
                     if any(rx.search(p) for rx in layer.patterns)), self.fallback)

    def note(self, layer: str) -> str:
        """The named layer's note, or the fallback's for a name the profile lacks."""
        return next((x.note for x in self.layers if x.name == layer), self.fallback.note)


def read_text(path: Path) -> str:
    """A text file's content without its one final newline, byte for byte otherwise."""
    try:
        data = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(f"cannot read {path}: {exc}") from None
    if not data.endswith("\n"):
        raise ProfileError(f"{path} must end with one newline")
    return data[:-1]


def _layer(folder: Path, entry: dict, patterns: bool = True) -> Layer:
    try:
        rxs = tuple(re.compile(p) for p in entry["patterns"]) if patterns else ()
        return Layer(str(entry["layer"]), rxs, read_text(folder / entry["note"]))
    except (KeyError, TypeError, re.error) as exc:
        raise ProfileError(f"{folder.name}: a layer needs layer, patterns and note ({exc})") from None


def _index(folder: Path, spec: dict) -> dict:
    """The index language (None for no index) and its file, by default repo_context.json in the folder."""
    language = spec.get("index", False)
    if language is False:
        return {"index": None, "index_file": None}
    if language not in INDEX_LANGUAGES:
        raise ProfileError(f"{folder / 'profile.json'}: index must be false or one of "
                           f"{', '.join(INDEX_LANGUAGES)}, not {language!r}")
    return {"index": language,
            "index_file": (folder / str(spec.get("index_file", "repo_context.json"))).resolve()}


def _refuse_drafts(folder: Path, spec: dict, texts: dict, layers: tuple, fallback: Layer) -> None:
    """ProfileError naming each text or note that still holds a draft line."""
    marked = ([spec["texts"][key] for key in TEXTS if DRAFT_MARK in texts[key]]
              + [entry["note"] for entry, layer in zip(spec["layers"], layers)
                 if DRAFT_MARK in layer.note]
              + ([spec["fallback"]["note"]] if DRAFT_MARK in fallback.note else []))
    if marked:
        raise ProfileError(f"{folder.name}: {', '.join(marked)} still hold a line marked "
                           f"{DRAFT_MARK}: edit it and delete the mark")


@functools.lru_cache(maxsize=None)
def load(folder: Optional[Path] = None, drafts: bool = False) -> Profile:
    """The profile in the folder (profiles/havne by default); one with a
    draft line only with drafts."""
    folder = Path(folder or DEFAULT).resolve()
    try:
        spec = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
        local = spec.get("local_review", True)
        if not isinstance(local, bool):
            raise ProfileError(f"{folder / 'profile.json'}: local_review must be true or false")
        texts = {key: read_text(folder / spec["texts"][key]) if local or key not in LOCAL_TEXTS else ""
                 for key in TEXTS}
        layers = tuple(_layer(folder, e) for e in spec["layers"])
        fallback = _layer(folder, spec["fallback"], patterns=False)
        if not drafts:
            _refuse_drafts(folder, spec, texts, layers, fallback)
        return Profile(name=str(spec["name"]), prompt_version=str(spec["prompt_version"]),
                       layers=layers, fallback=fallback,
                       folder=folder, local_review=local, **_index(folder, spec), **texts)
    except (OSError, json.JSONDecodeError) as exc:
        raise ProfileError(f"cannot read {folder / 'profile.json'}: {exc}") from None
    except (KeyError, TypeError) as exc:
        raise ProfileError(f"{folder / 'profile.json'} lacks {exc}") from None
