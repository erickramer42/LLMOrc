"""A pull request review's posted body: the rendered text, its items and their fenced quotes."""

import re
from typing import Callable, Iterable, List, Optional, Tuple

from tasks import post_fence, pr_pair
from tasks.projects import STDIO, worker_matches

APPROVE, REQUEST_CHANGES, COMMENT = "APPROVE", "REQUEST_CHANGES", "COMMENT"
MENTION = re.compile(r"@(?=[A-Za-z0-9])")
DECIDED = "pr-decide"
OPEN = re.compile(r"^ *(`{3,})[^`]*$")
CLOSE = re.compile(r"^ *(`{3,}) *$")


def _code(text: str) -> str:
    fence = "`" * (max((len(r) for r in re.findall(r"`+", text)), default=0) + 1)
    return f"{fence} {text} {fence}"


def line_of(text: Optional[str], quote: str) -> Optional[int]:
    """The line where a quote starts in a file's text, or None."""
    if not text:
        return None
    at = text.find(quote)
    if at >= 0:
        return text.count("\n", 0, at) + 1
    first = next((q.strip() for q in quote.splitlines() if q.strip()), "")
    for n, line in enumerate(text.splitlines(), 1):
        if first and line.strip() == first:
            return n
    return None


def _fenced(text: str) -> str:
    runs = [len(r) for r in re.findall(r"`+", text)]
    fence = "`" * max(3, max(runs, default=0) + 1)
    return "\n".join("  " + line for line in [fence, *text.splitlines(), fence])


def _item(item: dict, show: Callable[[str], Optional[str]], with_quote: bool, tail: str = "",
          said: str = "") -> str:
    """The item by post_fence.item: tail the board's or a person's words, said a model's (a re-read's reason)."""
    line = line_of(show(item["file"]), item["quote"])
    where = f"{item['file']}:{line}" if line else item["file"]
    out = post_fence.item(where, item["claim"], tail, said)
    return out + "\n\n" + _fenced(item["quote"]) if with_quote else out


def _how(label: str, how: str, by_hand: bool) -> Tuple[str, str]:
    """A re-read row's label and how as _item's tail and said: a re-read's how is a model's words, said;
    a person's decision (pr-decide) posts in the tail as a person's how does."""
    return (f"{label}{how}", "") if by_hand else (label, how)


def render(view: dict, event: str, why: str, show: Callable[[str], Optional[str]],
           confirmed: Iterable[Tuple[dict, str]] = (),
           refuted: Iterable[Tuple[dict, str]] = (), extra: Iterable[str] = (),
           reread: Optional[Tuple[str, List[Tuple[dict, dict]]]] = None,
           earlier: Iterable[Tuple[dict, dict]] = (), moved: Iterable[str] = ()) -> str:
    """The review's body: what was read, why, the blockers with their quotes,
    the concerns that stand, each unverified concern checked by hand with
    how, each blocker and concern refuted by hand with how, each concern an
    earlier re-read at the head refuted with its row's how, each concern a re-read
    refuted with its reason and quote, then the extra lines."""
    diff = view.get("diff") or {}
    out = [f"Reviewed {view['commit'][:12]} against {str(diff.get('base', ''))[:12]}: "
           f"{diff.get('changed_lines')} changed lines in {diff.get('changed_files')} files, "
           f"{pr_pair.readers(view, _reader)}."]
    if why:
        out += ["", why]
    result = view.get("result") or {}
    if result.get("blockers"):
        out += ["", "Blockers:", ""] + [_item(i, show, True) for i in result["blockers"]]
    refuted, earlier = list(refuted), list(earlier)
    dropped = reread[1] if reread else []
    concerns = _standing(result.get("concerns") or [],
                         refuted + earlier + [(c, "") for c, _ in dropped])
    if concerns:
        out += ["", "Concerns:", ""] + [_item(i, show, False) for i in concerns]
    confirmed = list(confirmed)
    if confirmed:
        out += ["", "Concerns the board could not check, checked by hand at this head:", ""]
        out += [_item(i, show, False, f" Checked: {how}") for i, how in confirmed]
    for severity, title in (("blocker", "Blockers"), ("concern", "Concerns")):
        rows = [(i, how) for i, how in refuted if i["severity"] == severity]
        if rows:
            out += ["", f"{title} refuted by hand at this head:", ""]
            out += [_item(i, show, False, f" Refuted: {how}") for i, how in rows]
    if earlier:
        out += ["", "Concerns a re-read refuted earlier at this head:", ""]
        out += [_item(i, show, False, *_how(" Refuted: ", r["how"], r.get("by") == DECIDED)) for i, r in earlier]
    if dropped:
        out += ["", "Concerns decided by hand after the review:" if reread[0] == DECIDED
                else f"Concerns the re-read {reread[0]} refuted after the author's reply:", ""]
        out += [_item(c, show, False, *_how(f" Refuted from {post_fence.span(r['file'])}: ", r["reason"],
                                            reread[0] == DECIDED)) + "\n\n"
                + _fenced(r["quote"]) for c, r in dropped]
    extra = list(extra)
    out += extra
    if event == APPROVE and not concerns and not confirmed and not extra:
        out += ["", "No defects found."]
    out += list(moved)
    return unmention("\n".join(out))


def unmention(text: str) -> str:
    """The text with each @ mention outside a code fence made an entity, so none notifies; a line inside
    a fence is left as written, where GitHub shows an entity as typed and a mention never notifies."""
    out, fence = [], 0
    for line in text.split("\n"):
        if fence:
            close = CLOSE.match(line)
            fence = 0 if close and len(close.group(1)) >= fence else fence
            out.append(line)
        elif (start := OPEN.match(line)):
            fence = len(start.group(1))
            out.append(line)
        else:
            out.append(MENTION.sub("&#64;", line))
    return "\n".join(out)


def _standing(concerns: List[dict], refuted: Iterable[Tuple[dict, str]]) -> List[dict]:
    gone = {item["finding"] for item, _ in refuted}
    return [c for c in concerns if c["finding"] not in gone]


def _reader(worker: Optional[str]) -> str:
    if not worker:
        return "no worker"
    return "a local MCP client (stdio)" if worker_matches(worker, STDIO) else f"`{worker}`"
