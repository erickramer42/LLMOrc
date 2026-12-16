"""Prints the pull request comment body that approves one head: the owner signs a line naming repo, number and head with their ssh key (ADR-0108); runs ssh-keygen."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tasks import pr_owner_approval  # noqa: E402
from tasks.board import TaskError  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="print the signed approval comment for a pull request head")
    ap.add_argument("--repo", required=True, help="owner/name")
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--head", required=True, help="the full 40-character head commit id")
    ap.add_argument("--key", required=True, help="the signing key file or its public key, as ssh-keygen -f takes it")
    args = ap.parse_args(argv)
    try:
        sys.stdout.write(pr_owner_approval.sign(args.repo, args.pr, args.head, args.key))
    except TaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
