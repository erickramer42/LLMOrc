"""The rule checks for Havne's prose rules: each reads a checkout through the context and returns fix lines."""

import csv
import io
import json
import re

TYPES = "feat|fix|docs|refactor|test|chore|perf|build|ci|style|revert"
SUBJECT = re.compile(rf"^(?:{TYPES})\(([\w./,-]+)\)(!?): (\S.*?)(?: \(#\d+\))?$")
PAST_OK = {"embed", "speed", "need", "feed", "seed", "bleed", "proceed", "succeed", "exceed", "shed", "bed", "red"}
SINGLETON = re.compile(r"^\s*pragma\s+Singleton\b", re.M)
SET_PROPS = re.compile(r"set_source_files_properties\(([^)]*?)\bPROPERTIES\b([^)]*)\)", re.S)
LINK_CALL = re.compile(r"target_link_libraries\(\s*([\w.:-]+)([^)]*)\)", re.S)
QSTR = re.compile(r'qsTr\(\s*"((?:[^"\\]|\\.)*)"')
TEXT_LITERAL = re.compile(r'\b(?:text|title|placeholderText|label|Accessible\.name|Accessible\.description)'
                          r'\s*:\s*"((?:[^"\\]|\\.)*)"')
IDENTITY_DATA = re.compile(r"^(?:0[1-7] |1[0-9A-F] [0-9A-F]{2} )?(?:49 |62 F1)")
QT_KEY = re.compile(r"key:\s*(qt-mac-[^\s'\"]+)")


def line_of(text: str, at: int) -> int:
    return text.count("\n", 0, at) + 1


def indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def notebooks(ctx) -> list[str]:
    out = []
    for rel in ctx.files(".ipynb"):
        try:
            cells = json.loads(ctx.text(rel)).get("cells", [])
        except (ValueError, AttributeError):
            out.append(f"{rel}: not a notebook JSON file: fix or remove it")
            continue
        for n, cell in enumerate(cells, 1):
            if isinstance(cell, dict) and "id" in cell:
                out.append(f"{rel}: cell {n} has an id: delete the key (save with nbformat_minor 4 or strip it)")
            if isinstance(cell, dict) and "execution" in (cell.get("metadata") or {}):
                out.append(f"{rel}: cell {n} has execution metadata: delete metadata.execution from the cell")
    return out


def qml_singletons(ctx) -> list[str]:
    listed: dict[str, str] = {}
    out = []
    linked: dict[tuple[str, str], tuple[set, int]] = {}
    for rel in ctx.files("CMakeLists.txt", ".cmake"):
        text = ctx.text(rel)
        for m in SET_PROPS.finditer(text):
            if "QT_QML_SINGLETON_TYPE" in m.group(2):
                for name in re.findall(r"[\w/.-]+\.qml", m.group(1)):
                    listed[name.rsplit("/", 1)[-1]] = rel
        for m in LINK_CALL.finditer(text):
            seen, _ = linked.setdefault((rel, m.group(1)), (set(), line_of(text, m.start())))
            seen.update(re.findall(r"\b\w+\b", m.group(2)))
    pragma = {}
    for rel in ctx.files(".qml"):
        pragma[rel.rsplit("/", 1)[-1]] = bool(SINGLETON.search(ctx.text(rel)))
    for name, has in sorted(pragma.items()):
        if has and name not in listed:
            out.append(f"{name}: pragma Singleton but no set_source_files_properties(... PROPERTIES "
                       f"QT_QML_SINGLETON_TYPE TRUE) names it: add it, or the type never registers")
    out += [f"{where}: {name} has QT_QML_SINGLETON_TYPE but no pragma Singleton: add the pragma or drop it"
            for name, where in sorted(listed.items()) if pragma.get(name) is False]
    plugin_sources = [r for r in ctx.files(".cpp") if "Q_IMPORT_QML_PLUGIN(AppPlugin)" in ctx.text(r)]
    for (rel, target), (words, at) in sorted(linked.items()):
        if target in ("app_ui", "app_uiplugin") or "app_ui" not in words:
            continue
        if "app_uiplugin" not in words:
            out.append(f"{rel}:{at}: {target} links app_ui but not app_uiplugin: link both, or the module's "
                       f"types never register")
        folder = rel.rsplit("/", 1)[0] + "/" if "/" in rel else ""
        if not any(p.startswith(folder) for p in plugin_sources):
            out.append(f"{rel}:{at}: {target} links app_ui but no source under {folder or './'} has "
                       f"Q_IMPORT_QML_PLUGIN(AppPlugin): add it to a source of the target")
    return out


def ui_words(ctx) -> list[str]:
    out = []
    for rel in ctx.files(".qml", under="app/"):
        text = ctx.text(rel)
        for pattern in (QSTR, TEXT_LITERAL):
            for m in pattern.finditer(text):
                if re.search(r"\bURI\b", m.group(1)):
                    out.append(f"{rel}:{line_of(text, m.start())}: the word URI is shown to a user: say "
                               f"\"address\"")
    return sorted(set(out))


def step_block(lines: list[str], at: int) -> range:
    start = at
    if not lines[at].lstrip().startswith("- "):
        while start > 0 and not (lines[start].lstrip().startswith("- ") and indent(lines[start]) < indent(lines[at])):
            start -= 1
    base = indent(lines[start])
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or indent(lines[end]) > base):
        end += 1
    return range(start, end)


def workflow_qt_cache(ctx) -> list[str]:
    out = []
    workflows = [r for r in ctx.files(".yml", ".yaml", under=".github/workflows/")]
    keys: dict[str, set] = {}
    for rel in workflows:
        lines = ctx.text(rel).splitlines()
        keys[rel] = set(QT_KEY.findall("\n".join(lines)))
        for at, line in enumerate(lines):
            if re.match(r"^\s*(?:-\s+)?uses:\s*\S*install-qt-action", line):
                for n in step_block(lines, at):
                    if re.match(r"^\s*cache:\s*['\"]?true\b", lines[n]):
                        out.append(f"{rel}:{n + 1}: install-qt-action's own cache: true keys on os.release(): "
                                   f"drop it and use an actions/cache step with a literal key")
    ci, mac = ".github/workflows/ci.yml", ".github/workflows/macos-app.yml"
    if ci in keys and mac in keys:
        out += [f"{mac}: the Qt cache key {k} is not in {ci}: change both files together"
                for k in sorted(keys[mac] - keys[ci])]
        out += [f"{ci}: the macOS Qt cache key {k} is not in {mac}: change both files together"
                for k in sorted(k for k in keys[ci] if k.startswith("qt-mac-") and k not in keys[mac])]
    return out


def workflow_mutants_ref(ctx) -> list[str]:
    rel = ".github/workflows/mutants.yml"
    if rel not in ctx.files(".yml"):
        return []
    lines = ctx.text(rel).splitlines()
    out = []
    for at, line in enumerate(lines):
        if line.strip() == "inputs:" and any(lines[k].strip().startswith("workflow_dispatch")
                                              for k in range(max(0, at - 3), at)):
            child = next((indent(x) for x in lines[at + 1:] if x.strip()), 0)
            for n in range(at + 1, len(lines)):
                if lines[n].strip() and indent(lines[n]) < child:
                    break
                if indent(lines[n]) == child and re.match(r"\s*ref\s*:", lines[n]):
                    out.append(f"{rel}:{n + 1}: mutants.yml has a ref input: remove it; it mutates the branch it "
                               f"is dispatched on (--ref <branch>)")
    return out


def workflow_release_gate(ctx) -> list[str]:
    ci, rel = ".github/workflows/ci.yml", ".github/workflows/release.yml"
    files = ctx.files(".yml")
    out = []
    if ci in files and not re.search(r"^  core-and-tests:", ctx.text(ci), re.M):
        out.append(f"{ci}: no job named core-and-tests: restore the name, release.yml's gate reads that job")
    if rel in files:
        text = ctx.text(rel)
        if "core-and-tests" not in text:
            out.append(f"{rel}: the gate does not name core-and-tests: it must need a green core-and-tests on "
                       f"the tagged commit")
        out += [f"{rel}:{line_of(text, m.start())}: Compress-Archive: use New-ReproducibleZip"
                for m in re.finditer(r"Compress-Archive", text)]
    return out


def dtc_notice(ctx) -> list[str]:
    table, out = "core/src/dtc_titles_table.h", []
    if table in ctx.files(".h"):
        text = ctx.text(table)
        if "MIT License" not in text or "Permission is hereby granted" not in text:
            out.append(f"{table}: the MIT notice is not in the file: rerun scripts/dtc_titles.py, which writes it")
    notices = [r for r in ctx.files(".txt") if r.rsplit("/", 1)[-1] == "THIRD_PARTY_NOTICES.txt"]
    if table in ctx.files(".h") and not notices:
        out.append("no THIRD_PARTY_NOTICES.txt: the DTC titles' notice belongs in the notices files")
    out += [f"{r}: does not name dtc-database: add the DTC titles' MIT notice"
            for r in notices if "dtc-database" not in ctx.text(r)]
    return out


def replay_fixtures(ctx) -> list[str]:
    out = []
    for rel in ctx.files(".csv", under="tests/fixtures/"):
        if not rel.endswith("frames.csv"):
            continue
        rows = csv.DictReader(io.StringIO(ctx.text(rel)))
        if not rows.fieldnames or "data" not in rows.fieldnames:
            continue
        for n, row in enumerate(rows, 2):
            data = " ".join((row.get("data") or "").upper().split())
            if IDENTITY_DATA.match(data):
                out.append(f"{rel}:{n}: an identification row ({data[:20]}): remove it; a fixture keeps no "
                           f"data starting 49 or 62 F1")
    return out


def build_stamps(ctx) -> list[str]:
    out = []
    for rel in ctx.files(".c", ".cc", ".cpp", ".h", ".hpp", ".cmake", "CMakeLists.txt"):
        if rel.split("/", 1)[0] not in ("core", "cli", "surrogate", "app", "third_party"):
            continue
        text = ctx.text(rel)
        out += [f"{rel}:{line_of(text, m.start())}: {m.group(0)} puts a build stamp in a shipped binary: remove it"
                for m in re.finditer(r"\b__(?:DATE|TIME|TIMESTAMP)__\b", text)]
    return out


def android_back(ctx) -> list[str]:
    out = []
    for rel in ctx.files("AndroidManifest.xml"):
        text = ctx.text(rel)
        value = re.search(r'android:enableOnBackInvokedCallback\s*=\s*"(\w+)"', text)
        if not value or value.group(1) != "false":
            out.append(f'{rel}: enableOnBackInvokedCallback is not "false": set android:enableOnBackInvokedCallback='
                       f'"false" on the application, or a back swipe never reaches Keys.onBackPressed')
    return out


def commit_subjects(ctx) -> list[str]:
    out = []
    for subject in ctx.subjects():
        m = SUBJECT.match(subject)
        if not m:
            out.append(f"{subject[:70]!r}: not type(scope): subject: write it as type(scope): verb ..., "
                       f"types {TYPES.replace('|', ', ')}")
            continue
        word = m.group(3).split()[0].strip(",:")
        past = word.endswith("ed") and len(word) > 3 or word.endswith("ing") and len(word) > 5
        if not word[0].islower() or (past and word.lower() not in PAST_OK) or m.group(3).endswith("."):
            out.append(f"{subject[:70]!r}: the subject starts with {word!r}: begin with a lowercase imperative "
                       f"verb (add, fix, drop) and end without a period")
    return out


CHECKS = (
    ("notebook-clean", "a committed notebook has no cell ids and no per-cell execution metadata", notebooks),
    ("qml-singletons", "a QML singleton has pragma Singleton and QT_QML_SINGLETON_TYPE; app_ui links "
                       "app_uiplugin and imports AppPlugin", qml_singletons),
    ("ui-words", "no user-visible QML text says URI", ui_words),
    ("workflow-qt-cache", "no install-qt-action cache: true; the macOS Qt cache key is the same in ci.yml and "
                          "macos-app.yml", workflow_qt_cache),
    ("workflow-mutants-ref", "mutants.yml has no ref input", workflow_mutants_ref),
    ("workflow-release-gate", "ci.yml keeps the core-and-tests job release.yml gates on; no Compress-Archive",
     workflow_release_gate),
    ("dtc-notice", "the DTC titles' MIT notice is compiled in and in the notices files", dtc_notice),
    ("replay-fixtures", "a fixture's frames.csv has no identification row (data starting 49 or 62 F1)",
     replay_fixtures),
    ("no-build-stamps", "no __DATE__, __TIME__ or __TIMESTAMP__ in a shipped source or build file", build_stamps),
    ("android-back", "the Android manifest sets enableOnBackInvokedCallback to false", android_back),
    ("commit-subject", "a commit subject is type(scope): lowercase imperative verb", commit_subjects),
)
