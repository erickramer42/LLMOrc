"""Seven agent-legibility metrics of a checkout, pass or fail from its tracked files alone, no model."""

import re
from dataclasses import asdict, dataclass

from agent_tools.legibility_files import (
    LegibilityError,
    Tree,
    commands,
    headings,
    load_config,
    load_tree,
    mentions,
    section_blocks,
)

__all__ = ["LegibilityError", "Metric", "Report", "as_json", "describe", "score"]

MAX_LISTED = 6
MAX_SHOWN = 90


@dataclass
class Metric:
    name: str
    passed: bool
    file: str | None
    line: int | None
    detail: str
    fix: str = ""


@dataclass
class Report:
    root: str
    head: str
    config: list[str]
    metrics: list[Metric]

    @property
    def passed(self) -> int:
        return sum(m.passed for m in self.metrics)


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_SHOWN else text[:MAX_SHOWN - 3] + "..."


def _listed(names: list[str]) -> str:
    more = len(names) - MAX_LISTED
    return ", ".join(names[:MAX_LISTED]) + (f" and {more} more" if more > 0 else "")


def bootstrap(tree: Tree, cfg: dict) -> Metric:
    docs = [d for d in cfg["setup_docs"] if tree.has(d)]
    if not docs:
        return Metric("bootstrap", False, None, None, f"none of {', '.join(cfg['setup_docs'])} is tracked",
                      f"write {cfg['setup_docs'][0]} with a Setup heading and the command in a fenced block")
    wanted = re.compile(cfg["setup_heading"])
    for doc in docs:
        text = tree.text(doc)
        for index, level, title in headings(text):
            if not wanted.search(title):
                continue
            for opened, block in section_blocks(text, index, level):
                found = commands(block)
                if found:
                    more = f" (and {len(found) - 1} more)" if len(found) > 1 else ""
                    return Metric("bootstrap", True, doc, opened + 2, f"`{_short(found[0])}`{more}")
    return Metric("bootstrap", False, docs[0], None,
                  f"no heading matching the setup pattern has a fenced command in {', '.join(docs)}",
                  f"add a Setup section to {docs[0]} with the setup command in a fenced block")


def _entry_names(tree: Tree, entry: dict, cfg: dict, excluded: set) -> list[tuple[str, tuple[str, ...]]]:
    skip = re.compile(cfg["entry_skip_names"]) if cfg.get("entry_skip_names") else None
    contains = re.compile(entry["contains"], re.M) if entry.get("contains") else None
    pattern = re.compile(entry["pattern"]) if entry.get("pattern") else None
    out = []
    for path in tree.glob(entry["glob"]):
        if path in excluded:
            continue
        if contains and not contains.search(tree.text(path)):
            continue
        if pattern:
            out += [(n, (n,)) for n in pattern.findall(tree.text(path)) if not (skip and skip.search(n))]
        elif entry.get("name") == "folder":
            folder = path.rsplit("/", 1)[0] if "/" in path else ""
            if folder:
                out.append((folder + "/", (folder, folder.replace("/", "."))))
        else:
            out.append((path, (path, path.rsplit("/", 1)[-1])))
    return out


def entry_points(tree: Tree, cfg: dict) -> list[tuple[str, tuple[str, ...]]]:
    """(shown name, names a doc may use) of each command-line entry point the config's rules find."""
    excluded = set()
    for pattern in cfg["entry_exclude"]:
        excluded.update(tree.glob(pattern))
    seen, out = set(), []
    for entry in cfg["entry_points"]:
        for shown, names in _entry_names(tree, entry, cfg, excluded):
            if shown not in seen:
                seen.add(shown)
                out.append((shown, names))
    return out


def task_entry_points(tree: Tree, cfg: dict) -> Metric:
    doc = tree.first(cfg["usage_docs"])
    found = entry_points(tree, cfg)
    if doc is None:
        return Metric("task entry points", False, None, None, f"none of {', '.join(cfg['usage_docs'])} is tracked",
                      f"write {cfg['usage_docs'][0]} listing each command-line entry point")
    if not found:
        return Metric("task entry points", False, doc, None, "the config's entry_points rules find no entry point",
                      "name the repository's entry points in .legibility.json entry_points")
    text = tree.text(doc)
    missing = [shown for shown, names in found if not any(mentions(text, n) for n in names)]
    if missing:
        return Metric("task entry points", False, doc, None,
                      f"{len(missing)} of {len(found)} entry points unlisted: {_listed(missing)}",
                      f"add a line for each to {doc}")
    return Metric("task entry points", True, doc, None, f"all {len(found)} entry points listed")


def _agent_doc(tree: Tree, cfg: dict) -> tuple[str, str] | tuple[None, str]:
    for doc in cfg["agent_docs"]:
        if tree.has(doc):
            return doc, ""
        if (tree.root / doc).is_file():
            return doc, " (untracked: a clone lacks it)"
    return None, ""


def _no_agent_doc(name: str, cfg: dict, what: str) -> Metric:
    return Metric(name, False, None, None, f"none of {', '.join(cfg['agent_docs'])} is tracked",
                  f"add {cfg['agent_docs'][0]} {what}")


def validation_harness(tree: Tree, cfg: dict) -> Metric:
    doc, local = _agent_doc(tree, cfg)
    if doc is None:
        return _no_agent_doc("validation harness", cfg, "with the test command")
    rules = [re.compile(p) for p in cfg["test_commands"]]
    for i, line in enumerate(tree.text(doc).splitlines(), 1):
        if any(r.search(line) for r in rules):
            return Metric("validation harness", True, doc, i, f"`{_short(line.strip())}`{local}")
    return Metric("validation harness", False, doc, None, "no line matches a test_commands pattern",
                  f"add the command that runs the tests to {doc}")


def _invokes(text: str, tool: str) -> bool:
    name = re.escape(tool)
    return re.search(rf"(?m)(?:^|&&|;|\$\(|\brun:)\s*(?:\S*/)?{name}(?![\w-])|[\"']{name}[\"']", text) is not None


def _wired(tree: Tree, tool: str, wiring: list[str]) -> tuple[str, str] | None:
    rx = re.compile(rf"(?<![\w-]){re.escape(tool)}(?![\w-])")
    for path in wiring:
        if rx.search(tree.text(path)):
            return path, path
    for path in wiring:
        text = tree.text(path)
        for named in tree.files:
            if (named not in wiring and named.rsplit("/", 1)[-1] in text and mentions(text, named)
                    and _invokes(tree.text(named), tool)):
                return path, f"{path} through {named}"
    return None


def lint_and_format(tree: Tree, cfg: dict) -> Metric:
    present = {}
    for rule in cfg["lint_configs"]:
        contains = re.compile(rule["contains"], re.M) if rule.get("contains") else None
        for path in (f for g in rule["files"] for f in tree.glob(g)):
            if rule["tool"] not in present and (contains is None or contains.search(tree.text(path))):
                present[rule["tool"]] = path
    wiring = sorted({f for g in cfg["wiring"] for f in tree.glob(g)})
    if not present:
        return Metric("lint and format", False, None, None, "no lint or format config is tracked",
                      "add one (ruff, clang-format, eslint...) and run it in CI or a hook")
    if not wiring:
        return Metric("lint and format", False, next(iter(present.values())), None,
                      f"{_listed(sorted(present))} configured, no CI workflow or hook file tracked",
                      f"add a CI workflow or a tracked hook that runs {_listed(sorted(present))}")
    wired = {tool: _wired(tree, tool, wiring) for tool in present}
    loose = [tool for tool, where in wired.items() if where is None]
    if loose:
        target = next((where[0] for where in wired.values() if where), wiring[0])
        return Metric("lint and format", False, present[loose[0]], None,
                      f"{_listed([f'{t} ({present[t]})' for t in loose])} runs in no hook or CI file",
                      f"run {loose[0]} in {target}")
    return Metric("lint and format", True, next(iter(wired.values()))[0], None,
                  "; ".join(f"{t} ({present[t]}) in {w[1]}" for t, w in wired.items()))


def codebase_map(tree: Tree, cfg: dict) -> Metric:
    doc = tree.first(cfg["file_maps"])
    if doc is None:
        return Metric("codebase map", False, None, None, f"none of {', '.join(cfg['file_maps'])} is tracked",
                      f"write {cfg['file_maps'][0]} with a row per top folder")
    folders = sorted({f.split("/", 1)[0] for f in tree.files if "/" in f} - set(cfg["map_ignore"]))
    text = tree.text(doc)
    missing = [d for d in folders if not re.search(rf"(?<![\w./-]){re.escape(d)}/|`{re.escape(d)}`", text)]
    if missing:
        return Metric("codebase map", False, doc, None,
                      f"{len(missing)} of {len(folders)} top folders unmapped: {_listed([d + '/' for d in missing])}",
                      f"add a row for each to {doc}")
    return Metric("codebase map", True, doc, None, f"all {len(folders)} top folders mapped")


def doc_structure(tree: Tree, cfg: dict) -> Metric:
    doc, local = _agent_doc(tree, cfg)
    if doc is None:
        return _no_agent_doc("doc structure", cfg, f"under {cfg['agent_doc_max_lines']} lines linking {cfg['docs_dir']}")
    text, limit, docs_dir = tree.text(doc), cfg["agent_doc_max_lines"], cfg["docs_dir"]
    count = len(text.splitlines())
    linked = {m.rstrip(".") for m in re.findall(rf"(?<![\w./-]){re.escape(docs_dir)}[\w./-]*", text)}
    live = sorted(p for p in linked if p.rstrip("/") == docs_dir.rstrip("/") or tree.has(p) or tree.has_dir(p)
                  or (tree.root / p).exists())
    dead = sorted(linked - set(live))
    if count >= limit:
        return Metric("doc structure", False, doc, None, f"{count} lines, the limit is under {limit}",
                      f"move detail from {doc} into {docs_dir} and link it")
    if dead:
        return Metric("doc structure", False, doc, None, f"links to missing paths: {_listed(dead)}",
                      f"fix or remove each link in {doc}")
    if not live:
        return Metric("doc structure", False, doc, None, f"{count} lines, no link into {docs_dir}",
                      f"link the docs map ({cfg['file_maps'][0]}) from {doc}")
    return Metric("doc structure", True, doc, None, f"{count} lines, links {_listed(live)}{local}")


def _ids(rx: re.Pattern, text: str) -> set[str]:
    return {_id_key(next(g for g in m.groups() if g)) for m in rx.finditer(text) if any(m.groups())}


def _id_key(found: str) -> str:
    return f"ADR-{int(found):04d}" if found.isdigit() else found


def decision_records(tree: Tree, cfg: dict) -> Metric:
    layout = next((lay for lay in cfg["adr_layouts"] if tree.has(lay["index"])), None)
    if layout is None:
        return Metric("decision records", False, None, None,
                      f"none of {', '.join(lay['index'] for lay in cfg['adr_layouts'])} is tracked",
                      f"add {cfg['adr_layouts'][0]['index']} indexing each decision")
    index = layout["index"]
    entry_rx, index_rx = re.compile(cfg["adr_entry"], re.M), re.compile(cfg["adr_index_id"])
    entries = set()
    for path in tree.glob(layout["entries"]):
        if path != index:
            entries |= _ids(entry_rx, tree.text(path))
    if not entries:
        return Metric("decision records", False, index, None, f"no entry heading in {layout['entries']}",
                      f"write each decision as a heading matching adr_entry in {layout['entries']}")
    listed = _ids(index_rx, tree.text(index))
    unindexed, stray = sorted(entries - listed), sorted(listed - entries)
    if unindexed or stray:
        parts = ([f"{len(unindexed)} entries not in the index: {_listed(unindexed)}"] if unindexed else []) + (
            [f"{len(stray)} indexed without an entry: {_listed(stray)}"] if stray else [])
        return Metric("decision records", False, index, None, "; ".join(parts),
                      f"make {index} list exactly the entries in {layout['entries']}")
    return Metric("decision records", True, index, None, f"all {len(entries)} entries indexed")


METRICS = (bootstrap, task_entry_points, validation_harness, lint_and_format, codebase_map, doc_structure,
           decision_records)


def score(repo: str, config: str | None = None) -> Report:
    tree = load_tree(repo)
    cfg, sources = load_config(tree, config)
    try:
        metrics = [metric(tree, cfg) for metric in METRICS]
    except (KeyError, TypeError, AttributeError, re.error) as exc:
        raise LegibilityError(f"the config does not fit the layout keys ({type(exc).__name__}: {exc}): "
                              f"compare it with {sources[0]}") from None
    return Report(str(tree.root), tree.head, sources, metrics)


def describe(report: Report) -> list[str]:
    head = report.head[:12] or "no commit"
    out = [f"legibility: {report.passed}/{len(report.metrics)} pass at {report.root} {head}"]
    for m in report.metrics:
        where = f"{m.file}:{m.line}" if m.file and m.line else m.file or "-"
        out.append(f"{'PASS' if m.passed else 'FAIL'} {m.name}: {where}: {m.detail}" + (
            f"; fix: {m.fix}" if not m.passed and m.fix else ""))
    return out


def as_json(report: Report) -> dict:
    return {"root": report.root, "head": report.head, "config": report.config, "passed": report.passed,
            "total": len(report.metrics), "metrics": [asdict(m) for m in report.metrics]}
