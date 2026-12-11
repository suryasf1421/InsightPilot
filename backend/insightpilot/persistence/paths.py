"""Path containment helpers: resolve beneath a root, reject traversal and link escapes (SRS §3.1)."""
from __future__ import annotations

import re
from pathlib import Path

WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class PathError(ValueError):
    pass


def safe_join(root: Path, rel: str | Path) -> Path:
    root = root.resolve()
    rel = Path(rel)
    if rel.is_absolute() or any(part == ".." for part in rel.parts):
        raise PathError("path traversal rejected")
    candidate = (root / rel)
    # reject symlinks / reparse points anywhere below root
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise PathError("symlink escape rejected")
    resolved = candidate.resolve()
    if resolved != root and root not in resolved.parents:
        raise PathError("path escapes data root")
    return resolved


def sanitize_filename(name: str) -> str:
    """Validate an uploaded basename; raise PathError for unsafe names."""
    if not name or name != name.strip():
        raise PathError("empty or padded filename")
    if "/" in name or "\\" in name or "\x00" in name:
        raise PathError("path separators are not allowed in file names")
    stem = name.split(".")[0].upper()
    if stem in WINDOWS_RESERVED:
        raise PathError("reserved Windows file name")
    if name in (".", "..") or len(name) > 120:
        raise PathError("invalid file name")
    if not re.fullmatch(r"[A-Za-z0-9 _.\-()]+", name):
        raise PathError("file name contains unsupported characters")
    return name
