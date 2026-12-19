"""Shared YouTube title cleaning and word-boundary truncation helpers."""

from __future__ import annotations

import re
from typing import Optional


YOUTUBE_MAX_TITLE_LEN = 100
SHORTS_SUFFIX = " #Shorts"


def strip_social_engagement_prefix(text: str) -> str:
    """Strip Facebook/Instagram engagement prefixes like '872 shares · 30 comments | ...'."""
    clean = " ".join(str(text or "").split()).strip()
    if "|" in clean and re.search(
        r"\b(views|likes|reactions|shares|comments)\b",
        clean.split("|", 1)[0],
        re.I,
    ):
        clean = clean.split("|", 1)[1].strip()
    return clean


def strip_incomplete_short_tail(text: str) -> str:
    """Remove truncated '#s'/'#sh'/'#sho'/'#shor' tail fragments left by naive slicing."""
    clean = " ".join(str(text or "").split()).strip()
    # Strip dangling incomplete '#sho...' or trailing lone '#'
    clean = re.sub(r"(?:\s+#(?:s|sh|sho|shor)?)+$", "", clean, flags=re.IGNORECASE).strip()
    return clean


def truncate_at_word_boundary(text: str, max_length: int) -> str:
    """Truncate text to at most max_length chars without cutting a word in half."""
    clean = " ".join(str(text or "").split()).strip()
    if max_length <= 0:
        return ""
    if len(clean) <= max_length:
        return clean

    head = clean[:max_length]
    # Only drop the trailing word when max_length landed inside a word.
    if max_length < len(clean) and not clean[max_length].isspace() and " " in head:
        head = head.rsplit(" ", 1)[0]

    head = head.rstrip(" ,;:-|/&(-–—")
    if not head:
        head = clean[:max_length].rstrip()
    return head


def format_youtube_title(
    raw_title: str,
    is_short: Optional[bool] = None,
    max_length: int = YOUTUBE_MAX_TITLE_LEN,
    fallback: str = "Dark Mindset",
) -> str:
    """Build a valid <=100-char YouTube title without mid-word truncation or broken #Shorts."""
    clean = strip_social_engagement_prefix(raw_title)
    clean = strip_incomplete_short_tail(clean)

    has_short_tag = bool(re.search(r"#shorts?\b", clean, flags=re.IGNORECASE))
    use_short = has_short_tag if is_short is None else bool(is_short)

    if not clean:
        clean = fallback

    if not use_short:
        return truncate_at_word_boundary(clean, max_length) or fallback

    # If #Shorts is already cleanly present and fits within max_length, keep intact.
    if has_short_tag and len(clean) <= max_length:
        return clean

    # Strip trailing #Shorts / #Short tags so we can re-append cleanly without mid-word cut.
    body = re.sub(r"(?:\s+#shorts?\b)+$", "", clean, flags=re.IGNORECASE).strip()
    if not body:
        body = fallback

    body_limit = max(20, max_length - len(SHORTS_SUFFIX))
    clipped_body = truncate_at_word_boundary(body, body_limit) or fallback[:body_limit]
    return f"{clipped_body}{SHORTS_SUFFIX}"
