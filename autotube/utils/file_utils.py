"""File handling and naming utilities."""

import hashlib
import re
import unicodedata
from pathlib import Path
from typing import Iterable


def file_sha256(path: Path) -> str:
    """Return the hex SHA-256 digest for ``path`` (or empty string if unreadable)."""
    p = Path(path)
    if not p.is_file():
        return ""
    digest = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def has_duplicate_file_content(candidate: Path, existing_paths: Iterable[Path]) -> bool:
    """Return True if ``candidate`` matches any existing path by resolved path or SHA-256 bytes."""
    cand = Path(candidate)
    if not cand.exists():
        return False
    cand_resolved = cand.resolve()
    cand_hash = ""
    for item in existing_paths:
        if not item:
            continue
        other = Path(item)
        if not other.exists():
            continue
        if other.resolve() == cand_resolved:
            return True
        if not cand_hash:
            cand_hash = file_sha256(cand)
        other_hash = file_sha256(other)
        if cand_hash and other_hash and cand_hash == other_hash:
            return True
    return False


def slugify(value: str, allow_unicode: bool = False) -> str:
    """Convert string to safe file slug."""
    value = str(value)
    if allow_unicode:
        value = unicodedata.normalize("NFKC", value)
    else:
        value = (
            unicodedata.normalize("NFKD", value)
            .encode("ascii", "ignore")
            .decode("ascii")
        )
    value = re.sub(r"[^\w\s-]", "", value.lower())
    return re.sub(r"[-\s]+", "_", value).strip("-_")


def sanitize_filename(filename: str, max_length: int = 60) -> str:
    """Sanitize a filename and limit length with unicode support."""
    slug = slugify(filename, allow_unicode=True)
    if not slug:
        import time
        slug = f"video_{int(time.time())}"
    return slug[:max_length]
