"""Signed owner approval (ADR-0108): a pull request comment holding an ssh-keygen signature in the orchestrator-approve namespace over one line naming repo, number and head, verified against the pinned key and recorded once per head; runs ssh-keygen, reads comments through pr_github."""

import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Optional, Tuple

from tasks.board import Board, TaskError, _now
from tasks.pr_github import GitHub
from tasks.projects import Project

PINNED_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEnJ2VtxH0Qet8k8k7mVKeD/jYw1NdZ43Bv0/enJyj8o"
NAMESPACE = "orchestrator-approve"
SSH_KEYGEN = "ssh-keygen"
PRINCIPAL = "owner"
FULL_SHA = re.compile(r"[0-9a-f]{40}")
CLAIM = re.compile(r"^approve (?P<repo>\S+)#(?P<pr>\d+) (?P<head>[0-9a-f]{40})$", re.MULTILINE)
SIGNATURE = re.compile(r"-----BEGIN SSH SIGNATURE-----[A-Za-z0-9+/=\s]+-----END SSH SIGNATURE-----")


def message(repo: str, number: int, head: str) -> str:
    return f"approve {repo}#{number} {head}"


def path(board: Board, repo: str, number: int, head: str) -> Path:
    name = f"{repo.replace('/', '__')}_pr{number}_{head[:12]}.owner_approval.json"
    return board.dir.parent / "pr_reviews" / name


def read(board: Board, repo: str, number: int, head: str) -> Optional[dict]:
    """The approval recorded at exactly head, or None."""
    where = path(board, repo, number, head)
    if not where.is_file():
        return None
    out = json.loads(where.read_text(encoding="utf-8"))
    return out if isinstance(out, dict) and out.get("head") == head else None


def record(board: Board, repo: str, number: int, head: str, fields: dict) -> None:
    """Writes the head's approval record."""
    where = path(board, repo, number, head)
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text(json.dumps({"repo": repo, "pr": number, "head": head, **fields,
                                 "recorded_utc": _now()}, indent=2, ensure_ascii=False),
                     encoding="utf-8")


def sign(repo: str, number: int, head: str, key_file: str, keygen: str = SSH_KEYGEN) -> str:
    """The comment body for the head: the signed line, then its signature."""
    if not FULL_SHA.fullmatch(head):
        raise TaskError("the head takes a full 40-character commit id")
    line = message(repo, number, head)
    try:
        done = subprocess.run([keygen, "-Y", "sign", "-n", NAMESPACE, "-f", key_file],
                              input=line.encode("utf-8"), capture_output=True)
    except OSError as exc:
        raise TaskError(f"{keygen} could not run: {exc}") from None
    if done.returncode:
        raise TaskError(f"{keygen} did not sign: {done.stderr.decode('utf-8', 'replace').strip()}")
    return f"{line}\n\n{done.stdout.decode('utf-8').strip()}\n"


def _verifies(line: str, signature: str, key: str, keygen: str) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        signers, sig = Path(tmp) / "allowed_signers", Path(tmp) / "comment.sig"
        signers.write_text(f"{PRINCIPAL} {key}\n", encoding="utf-8")
        sig.write_text(signature + "\n", encoding="utf-8")
        try:
            done = subprocess.run([keygen, "-Y", "verify", "-f", str(signers), "-I", PRINCIPAL,
                                   "-n", NAMESPACE, "-s", str(sig)],
                                  input=line.encode("utf-8"), capture_output=True)
        except OSError:
            return False
    return done.returncode == 0


def claim(text: str) -> Optional[Tuple[re.Match, str]]:
    """The first signed-looking pair in the comment: its claim line and the
    signature block after it; None for a comment that has no such pair."""
    text = text.replace("\r\n", "\n")
    sig = SIGNATURE.search(text)
    found = CLAIM.search(text[:sig.start()]) if sig else None
    return (found, sig.group(0)) if found and sig else None


def refusal(found: re.Match, signature: str, repo: str, number: int, head: str, key: str,
            keygen: str) -> str:
    """Why the claim does not approve this head, or "" when it does."""
    if not _verifies(found.group(0), signature, key, keygen):
        return "the signature does not verify against the pinned key and namespace"
    if found["repo"] != repo:
        return f"it was signed for {found['repo']}, not {repo}"
    if int(found["pr"]) != number:
        return f"it was signed for #{found['pr']}, not #{number}"
    if found["head"] != head:
        return f"it was signed for {found['head'][:12]}, not the head {head[:12]}"
    return ""


def step(board: Board, proj: Project, gh: GitHub, pull: dict, key: Optional[str] = None,
         keygen: str = SSH_KEYGEN) -> str:
    """The pass's suffix for the pull request's signed approvals: records the
    first one that verifies for the head and says so, once; none once the head
    has one; the newest refusal otherwise. A comment with no signature block is
    no approval attempt and says nothing."""
    number, head = pull["number"], pull["head"]
    if read(board, proj.github, number, head) is not None:
        return ""
    logins = [x for x in (proj.owner, pull.get("author")) if x]
    pairs = [(c, p) for c in (gh.comments(number, logins) if logins else [])
             if (p := claim(c["text"]))]
    why = ""
    for comment, (found, signature) in pairs:
        why = refusal(found, signature, proj.github, number, head, key or PINNED_KEY, keygen)
        if not why:
            record(board, proj.github, number, head, {
                "comment": comment["id"], "author": comment["author"],
                "signature_sha256": hashlib.sha256(signature.encode("utf-8")).hexdigest()})
            return f"; owner approval recorded at {head[:12]} from comment {comment['id']}"
    return f"; owner approval refused: {why}" if pairs else ""
