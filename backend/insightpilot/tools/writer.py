"""Approval tokens (HMAC) and the exclusive, non-overwriting report writer (FR-G05, FR-G06).

write_report is internal only: it is never exposed to the model and requires a server-side approval token.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from pathlib import Path

MAX_REPORT_BYTES = 200 * 1024


class WriteError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def canonical(run_id: str, draft_version: int, sha256: str, decision: str, nonce: str) -> bytes:
    return f"{run_id}|{draft_version}|{sha256}|{decision}|{nonce}".encode()


def make_token(key: bytes, run_id: str, draft_version: int, sha256: str, decision: str) -> tuple[str, str]:
    nonce = secrets.token_hex(16)
    tok = hmac.new(key, canonical(run_id, draft_version, sha256, decision, nonce), hashlib.sha256).hexdigest()
    return tok, nonce


def token_hash(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


def verify_token(key: bytes, tok: str, run_id: str, draft_version: int, sha256: str, nonce: str) -> bool:
    expected = hmac.new(key, canonical(run_id, draft_version, sha256, "approve", nonce), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, tok)


def write_report(reports_dir: Path, run_id: str, markdown: bytes, expected_sha: str) -> dict:
    """Atomically create reports/<run_id>.md exactly once. Matching existing file => idempotent success."""
    if len(markdown) > MAX_REPORT_BYTES:
        raise WriteError("too_large", "report exceeds 200 KB")
    if hashlib.sha256(markdown).hexdigest() != expected_sha:
        raise WriteError("digest_mismatch", "draft bytes changed since review")
    import uuid

    uuid.UUID(run_id)  # server-generated filename only
    reports_dir.mkdir(parents=True, exist_ok=True)
    root = reports_dir.resolve()
    target = (root / f"{run_id}.md").resolve()
    if target.parent != root:
        raise WriteError("path", "report path escapes reports directory")
    if target.exists():
        existing = hashlib.sha256(target.read_bytes()).hexdigest()
        if existing == expected_sha:
            return {"relpath": f"reports/{run_id}.md", "bytes": len(markdown), "sha256": existing, "idempotent": True}
        raise WriteError("conflict", "a different report already exists for this run; manual recovery required (never overwritten)")
    tmp = root / f".{run_id}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
    try:
        os.write(fd, markdown)
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.link(tmp, target)  # fails if target exists: exclusive, no replace (NTFS and POSIX)
    except FileExistsError:
        os.unlink(tmp)
        return write_report(reports_dir, run_id, markdown, expected_sha)
    except OSError:
        # filesystems without hard links: exclusive create then copy bytes
        fd2 = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
        try:
            os.write(fd2, markdown)
            os.fsync(fd2)
        finally:
            os.close(fd2)
    os.unlink(tmp)
    return {"relpath": f"reports/{run_id}.md", "bytes": len(markdown), "sha256": expected_sha, "idempotent": False}
