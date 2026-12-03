"""Project profiles (ADR-0016): a codebase's model-facing texts and layer map, read from data files; standard library only."""

import functools
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

DEFAULT = Path(__file__).resolve().parent / "profiles" / "havne"
TEXTS = ("reviewer", "impl_scope", "header_scope", "engineer", "transcript_header")
INDEX_LANGUAGES = ("c", "python")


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

    def reviewer_prompt(self, header: bool) -> str:
        """The reviewer's standards and the scope clause for a header or an implementation."""
        return self.reviewer + (self.header_scope if header else self.impl_scope)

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


@functools.lru_cache(maxsize=None)
def load(folder: Optional[Path] = None) -> Profile:
    """The profile in the folder (profiles/havne by default)."""
    folder = Path(folder or DEFAULT).resolve()
    try:
        spec = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
        texts = {key: read_text(folder / spec["texts"][key]) for key in TEXTS}
        return Profile(name=str(spec["name"]), prompt_version=str(spec["prompt_version"]),
                       layers=tuple(_layer(folder, e) for e in spec["layers"]),
                       fallback=_layer(folder, spec["fallback"], patterns=False),
                       folder=folder, **_index(folder, spec), **texts)
    except (OSError, json.JSONDecodeError) as exc:
        raise ProfileError(f"cannot read {folder / 'profile.json'}: {exc}") from None
    except (KeyError, TypeError) as exc:
        raise ProfileError(f"{folder / 'profile.json'} lacks {exc}") from None
