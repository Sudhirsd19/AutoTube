"""Shared duplicate video/topic detection and publish tracking across UI and API."""

from __future__ import annotations

import datetime
import difflib
import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from autotube.config import PROJECT_ROOT
from autotube.utils.title_utils import strip_incomplete_short_tail, strip_social_engagement_prefix


DEFAULT_TRACKER_FILE = PROJECT_ROOT / "config" / "local_publish_tracker.json"
DEFAULT_HISTORY_FILE = PROJECT_ROOT / "config" / "published_history.json"


def canonicalize_video_url(url: Optional[str]) -> str:
    """Normalize YouTube/Instagram/Facebook URLs to canonical platform:id form for dedup."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    if raw.startswith(("yt:", "ig:", "fb:")):
        return raw
    try:
        parsed = urlparse(raw)
    except Exception:
        return raw.lower()

    host = (parsed.netloc or "").lower().removeprefix("www.").removeprefix("m.")
    path = (parsed.path or "").strip("/")

    if host in ("youtu.be",):
        vid = path.split("/")[0] if path else ""
        return f"yt:{vid}" if vid else raw.lower()

    if "youtube.com" in host or "youtube-nocookie.com" in host:
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
            return f"yt:{parts[1]}"
        qs = parse_qs(parsed.query)
        if qs.get("v"):
            return f"yt:{qs['v'][0]}"

    if "instagram.com" in host:
        parts = [p for p in path.split("/") if p]
        for idx, seg in enumerate(parts):
            if seg in ("reel", "reels", "p", "tv") and idx + 1 < len(parts):
                return f"ig:{parts[idx + 1]}"

    if "facebook.com" in host or "fb.watch" in host:
        parts = [p for p in path.split("/") if p]
        if host == "fb.watch" and parts:
            return f"fb:{parts[0]}"
        for idx, seg in enumerate(parts):
            if seg in ("reel", "videos") and idx + 1 < len(parts):
                return f"fb:{parts[idx + 1]}"
        qs = parse_qs(parsed.query)
        if qs.get("v"):
            return f"fb:{qs['v'][0]}"

    return f"{host}/{path}".lower().rstrip("/")


def normalize_title_for_dedup(title: Optional[str]) -> str:
    """Normalize a video title (stripping #tags, [brackets], punctuation) while keeping Unicode letters."""
    text = strip_social_engagement_prefix(title or "")
    text = strip_incomplete_short_tail(text)
    text = re.sub(r"#\w+", " ", text)
    text = re.sub(r"\[.*?\]", " ", text)
    chars: List[str] = []
    for ch in text.lower():
        cat = unicodedata.category(ch)
        if cat.startswith(("L", "N", "M")) or ch.isspace():
            chars.append(ch)
        else:
            chars.append(" ")
    return " ".join("".join(chars).split())


def compute_script_fingerprint(script_text: Optional[str]) -> Tuple[str, str]:
    """Return (normalized_script, short_sha256) if script has meaningful length, else ('', '')."""
    raw = str(script_text or "").strip()
    if not raw or raw == "[DIRECT VIRAL CLIP MODE ACTIVE]":
        return "", ""
    # Remove voice cue tags like [high], [/high], [pause:0.5] and hashtags
    cleaned = re.sub(r"\[/?[a-z_]+(?::[^\]]+)?\]", " ", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"#\w+", " ", cleaned)
    chars: List[str] = []
    for ch in cleaned.lower():
        cat = unicodedata.category(ch)
        if cat.startswith(("L", "N", "M")) or ch.isspace():
            chars.append(ch)
        else:
            chars.append(" ")
    norm = " ".join("".join(chars).split())
    if len(norm.split()) < 5 or len(norm) < 25:
        return "", ""
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    return norm, digest


def _titles_match(norm_a: str, norm_b: str) -> bool:
    """Detect exact, truncated-prefix, or very close fuzzy title matches."""
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True

    # Catch truncated re-uploads (e.g. 'the most painful thing is knowing someone remembers eve shor' vs full title)
    shorter, longer = (norm_a, norm_b) if len(norm_a) <= len(norm_b) else (norm_b, norm_a)
    prefix_len = 0
    for ca, cb in zip(shorter, longer):
        if ca != cb:
            break
        prefix_len += 1
    common_prefix = shorter[:prefix_len].strip()
    if (
        prefix_len >= 32
        and len(common_prefix.split()) >= 5
        and (prefix_len / len(shorter)) >= 0.75
    ):
        return True
    if len(shorter) >= 24 and longer.startswith(shorter[:24]):
        words_s = shorter.split()
        words_l = longer.split()
        if len(words_s) >= 5 and words_l[: len(words_s) - 1] == words_s[:-1]:
            return True

    words_a = set(norm_a.split())
    words_b = set(norm_b.split())
    if words_a and words_b:
        union = len(words_a | words_b)
        jaccard = len(words_a & words_b) / union if union else 0.0
        if jaccard >= 0.80 and min(len(words_a), len(words_b)) >= 4:
            return True

    if min(len(norm_a), len(norm_b)) >= 16:
        if difflib.SequenceMatcher(None, norm_a, norm_b).ratio() >= 0.86:
            return True

    return False


def _load_json_safe(path: Path, default: Any) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def find_duplicate_publish(
    *,
    filename: Optional[str] = None,
    title: Optional[str] = None,
    script_text: Optional[str] = None,
    reference_url: Optional[str] = None,
    channel: Optional[str] = None,
    tracker_file: Optional[Path] = None,
    history_file: Optional[Path] = None,
    youtube_videos: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Check whether filename, reference URL, script, or title already matches a published item."""
    t_file = tracker_file or DEFAULT_TRACKER_FILE
    h_file = history_file or DEFAULT_HISTORY_FILE
    tracker = _load_json_safe(t_file, {})
    if not isinstance(tracker, dict):
        tracker = {}

    clean_fname = Path(filename).name if filename else ""
    canon_ref = canonicalize_video_url(reference_url)
    norm_title = normalize_title_for_dedup(title)
    _, script_hash = compute_script_fingerprint(script_text)

    # 1. Exact filename check in local_publish_tracker.json
    if clean_fname and clean_fname in tracker:
        entry = tracker[clean_fname] or {}
        return {
            "reason": "same_filename",
            "source": "local_publish_tracker",
            "matched_filename": clean_fname,
            "matched_title": entry.get("title", clean_fname),
            "matched_url": entry.get("url", ""),
            "matched_date": entry.get("date", ""),
            "message": f"Same video file '{clean_fname}' already published ({entry.get('url', 'unknown')}).",
        }

    # 2. Reference URL, Script Hash, and Title checks against local_publish_tracker.json
    for fname, entry in tracker.items():
        if not isinstance(entry, dict):
            continue
        entry_ch = (entry.get("channel") or "").lower().strip()
        same_channel = not channel or not entry_ch or entry_ch == channel.lower().strip()
        if not same_channel:
            continue

        entry_ref = canonicalize_video_url(entry.get("reference_url"))
        if canon_ref and entry_ref and canon_ref == entry_ref:
            return {
                "reason": "same_reference_url",
                "source": "local_publish_tracker",
                "matched_filename": fname,
                "matched_title": entry.get("title", fname),
                "matched_url": entry.get("url", ""),
                "matched_date": entry.get("date", ""),
                "message": (
                    f"Is reference link se Short pehle hi upload ho chuka hai: "
                    f"'{entry.get('title', fname)}' ({entry.get('url', '')})."
                ),
            }

        entry_hash = entry.get("script_hash") or ""
        if not entry_hash and entry.get("transcript_preview"):
            _, entry_hash = compute_script_fingerprint(entry.get("transcript_preview"))
        if script_hash and entry_hash and script_hash == entry_hash:
            return {
                "reason": "same_script",
                "source": "local_publish_tracker",
                "matched_filename": fname,
                "matched_title": entry.get("title", fname),
                "matched_url": entry.get("url", ""),
                "matched_date": entry.get("date", ""),
                "message": (
                    f"Same voiceover/script pehle hi publish ho chuki hai: "
                    f"'{entry.get('title', fname)}' ({entry.get('url', '')})."
                ),
            }

        entry_norm_title = normalize_title_for_dedup(entry.get("title"))
        if norm_title and entry_norm_title and _titles_match(norm_title, entry_norm_title):
            return {
                "reason": "same_title",
                "source": "local_publish_tracker",
                "matched_filename": fname,
                "matched_title": entry.get("title", fname),
                "matched_url": entry.get("url", ""),
                "matched_date": entry.get("date", ""),
                "message": (
                    f"Duplicate/similar title pehle hi publish ho chuka hai: "
                    f"'{entry.get('title', fname)}' ({entry.get('url', '')})."
                ),
            }

    # 3. Check live/cached YouTube channel videos (if supplied)
    if norm_title and youtube_videos:
        for yv in youtube_videos:
            if not isinstance(yv, dict):
                continue
            yt_title = yv.get("title") or ""
            yt_norm = normalize_title_for_dedup(yt_title)
            if yt_norm and _titles_match(norm_title, yt_norm):
                yt_url = yv.get("url") or (f"https://youtu.be/{yv['id']}" if yv.get("id") else "")
                return {
                    "reason": "same_youtube_title",
                    "source": "youtube_channel",
                    "matched_filename": "",
                    "matched_title": yt_title,
                    "matched_url": yt_url,
                    "matched_date": yv.get("published_at", ""),
                    "message": f"Channel par same/similar video already live hai: '{yt_title}' ({yt_url}).",
                }

    # 4. Check published_history.json topics
    if norm_title:
        history_data = _load_json_safe(h_file, {})
        topics = history_data.get("topics", []) if isinstance(history_data, dict) else []
        for hist_topic in topics:
            hist_norm = normalize_title_for_dedup(str(hist_topic))
            if hist_norm and _titles_match(norm_title, hist_norm):
                return {
                    "reason": "similar_topic",
                    "source": "published_history",
                    "matched_filename": "",
                    "matched_title": str(hist_topic),
                    "matched_url": "",
                    "matched_date": "",
                    "message": f"Ye topic pehle hi published history me record hai: '{hist_topic}'.",
                }

    return None


def record_published_video(
    *,
    filename: str,
    video_url: str,
    title: str,
    privacy: str,
    channel: str = "english",
    reference_url: Optional[str] = None,
    script_text: Optional[str] = None,
    size_mb: Optional[float] = None,
    tracker_file: Optional[Path] = None,
    history_file: Optional[Path] = None,
) -> None:
    """Persist published metadata to local_publish_tracker.json and published_history.json."""
    t_file = tracker_file or DEFAULT_TRACKER_FILE
    h_file = history_file or DEFAULT_HISTORY_FILE

    tracker = _load_json_safe(t_file, {})
    if not isinstance(tracker, dict):
        tracker = {}

    norm_script, script_hash = compute_script_fingerprint(script_text)
    vid_id = ""
    if "youtu.be/" in video_url:
        vid_id = video_url.rstrip("/").split("/")[-1].split("?")[0]
    elif "v=" in video_url:
        vid_id = parse_qs(urlparse(video_url).query).get("v", [""])[0]

    entry: Dict[str, Any] = {
        "url": video_url,
        "date": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "title": title,
        "privacy": privacy,
        "channel": (channel or "english").lower().strip(),
    }
    if "#short" in title.lower() and vid_id:
        entry["shorts_url"] = f"https://www.youtube.com/shorts/{vid_id}"
    if reference_url:
        entry["reference_url"] = canonicalize_video_url(reference_url) or reference_url
        entry["raw_reference_url"] = reference_url
    if script_hash:
        entry["script_hash"] = script_hash
        entry["transcript_preview"] = norm_script[:240]
    if size_mb is not None:
        entry["size_mb"] = size_mb

    clean_fname = Path(filename).name
    tracker[clean_fname] = entry
    t_file.parent.mkdir(parents=True, exist_ok=True)
    t_file.write_text(json.dumps(tracker, indent=2, ensure_ascii=False), encoding="utf-8")

    # Also record clean title + video_id into published_history.json so AutoPilot & UI share history
    clean_topic = re.sub(r"\s*#shorts?\b", "", title or "", flags=re.IGNORECASE).strip()
    if clean_topic:
        h_data = _load_json_safe(h_file, {"topics": [], "video_ids": []})
        if not isinstance(h_data, dict):
            h_data = {"topics": [], "video_ids": []}
        topics = h_data.setdefault("topics", [])
        norm_new = normalize_title_for_dedup(clean_topic)
        if norm_new and not any(normalize_title_for_dedup(str(t)) == norm_new for t in topics):
            topics.append(clean_topic)
        if vid_id:
            vids = h_data.setdefault("video_ids", [])
            if vid_id not in vids:
                vids.append(vid_id)
        h_file.parent.mkdir(parents=True, exist_ok=True)
        h_file.write_text(json.dumps(h_data, indent=2, ensure_ascii=False), encoding="utf-8")
