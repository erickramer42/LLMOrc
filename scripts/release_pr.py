"""Builds the body of the standing dev-to-main pull request from the subjects of the squash-merged pull requests: reads `git log` subjects on stdin, prints the body, no network."""

import sys
from typing import List, Tuple

CAP = 60000
SKIPPED = ("Merge pull request", "Merge branch")
HEAD = "Takkel pull requests squash-merged on dev since main:"


def omitted_line(count: int) -> str:
    return f"{count} more lines left out."


def build_body(subjects: List[str], cap: int = CAP) -> Tuple[str, int]:
    lines = [s.strip() for s in subjects if s.strip() and not s.startswith(SKIPPED)]
    kept: List[str] = []
    used = len(HEAD) + 1
    reserve = len(omitted_line(len(lines))) + 2
    for line in lines:
        cost = len(line) + 3
        if used + cost + reserve > cap:
            break
        kept.append(line)
        used += cost
    left_out = len(lines) - len(kept)
    parts = [HEAD, ""] + [f"- {line}" for line in kept]
    if left_out:
        parts += ["", omitted_line(left_out)]
    return "\n".join(parts) + "\n", left_out


def main() -> int:
    body, _ = build_body(sys.stdin.read().splitlines())
    sys.stdout.write(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
