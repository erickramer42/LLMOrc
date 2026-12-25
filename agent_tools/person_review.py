"""The reviews a person posted on GitHub at a pull request's head, with their inline comments, as data and as brief lines; no model."""

import textwrap

from agent_tools.logtext import shorten

ASKS = ("COMMENTED", "CHANGES_REQUESTED")
COMMENTS_SHOWN = 6


def at_head(reviews: list, comments: list, login: str, head: str) -> list[dict]:
    """The login's reviews on the head commit that comment or ask for changes and say something, oldest first:
    {id, state, body, at (GitHub's submit time), comments: [{path, line, body}]}."""
    out = []
    for rev in reviews or []:
        if not isinstance(rev, dict) or (rev.get("user") or {}).get("login") != login or not login:
            continue
        if rev.get("state") not in ASKS or rev.get("commit_id") != head:
            continue
        inline = [{"path": c.get("path") or "?", "line": c.get("line") or c.get("original_line") or 0, "body": c.get("body") or ""}
                  for c in comments or [] if isinstance(c, dict) and c.get("pull_request_review_id") == rev.get("id")]
        body = (rev.get("body") or "").strip()
        if body or inline:
            out.append({"id": rev.get("id"), "state": rev["state"], "body": body, "at": rev.get("submitted_at"), "comments": inline})
    return out


def not_ours(found: list[dict], posted: list[dict]) -> list[dict]:
    """The reviews without those the review records posted, for a project whose reviews go out under the owner's login."""
    ours = {str((rec.get("review") or {}).get("id")) for rec in posted}
    return [rev for rev in found if str(rev["id"]) not in ours]


def first_words(found: list[dict], width: int) -> str:
    """What the newest of the reviews says first: its body, else its first inline comment."""
    if not found:
        return ""
    last = found[-1]
    text = last["body"] or "; ".join(f"{c['path']}:{c['line']}: {c['body']}" for c in last["comments"][:1])
    return shorten(" ".join(text.split()), width)


def comment_lines(found: list[dict], width: int, lines: int, shown: int = COMMENTS_SHOWN) -> list[str]:
    """Each inline comment of the reviews, file:line first, wrapped to the width and cut to its first lines; the first
    `shown` comments."""
    comments = [c for rev in found for c in rev["comments"]]
    out = []
    for c in comments[:shown]:
        rows = textwrap.wrap(f"- {c['path']}:{c['line']}: {' '.join(c['body'].split())}", width, subsequent_indent="  ")
        if len(rows) > lines:
            rows = rows[:lines]
            rows[-1] = shorten(rows[-1], width - 3) + "..."
        out += rows
    if len(comments) > shown:
        out.append(f"- ... {len(comments) - shown} more inline comments on the pull request")
    return out
