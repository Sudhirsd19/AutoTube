"""Trending Tech, AI, Science & Space News Collector.
Scans global RSS feeds and NASA API to select the #1 high-impact viral story of the day.
"""

import json
import logging
import os
import random
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
import requests

from google import genai
from google.genai import types

from autotube.config import get_config, PROJECT_ROOT
from autotube.utils.console import print_error, print_info, print_success, print_warning
from autotube.utils.file_utils import file_sha256

logger = logging.getLogger(__name__)

CACHE_DIR = PROJECT_ROOT / "assets" / "news_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
HISTORY_FILE = PROJECT_ROOT / "config" / "facebook_news_posts_history.json"
USED_NEWS_PHOTOS_FILE = PROJECT_ROOT / "config" / "used_news_photos.json"


def _load_used_news_photos() -> Set[str]:
    """Load previously used photo IDs, URLs, and SHA-256 digests to ensure 100% visual variety."""
    try:
        if USED_NEWS_PHOTOS_FILE.exists():
            with open(USED_NEWS_PHOTOS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return {str(x) for x in data}
    except Exception:
        pass
    return set()


def _record_used_news_photo(photo_id: str, file_path: Optional[Path] = None) -> None:
    """Record used photo ID/URL plus SHA-256 digest to prevent visual repetition."""
    try:
        used_list: List[str] = []
        if USED_NEWS_PHOTOS_FILE.exists():
            try:
                loaded = json.loads(USED_NEWS_PHOTOS_FILE.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    used_list = [str(x) for x in loaded]
            except Exception:
                used_list = []

        markers = [str(photo_id).strip()]
        if file_path and Path(file_path).is_file():
            digest = file_sha256(Path(file_path))
            if digest:
                markers.append(f"sha256:{digest}")

        for m in markers:
            if m and m not in used_list:
                used_list.append(m)

        USED_NEWS_PHOTOS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(USED_NEWS_PHOTOS_FILE, "w", encoding="utf-8") as f:
            json.dump(used_list[-1000:], f, indent=2)
    except Exception:
        pass

STOP_WORDS = {
    "this", "that", "with", "from", "have", "about", "will", "after", "into", "over",
    "under", "more", "most", "than", "been", "were", "what", "when", "where", "which",
    "their", "there", "these", "those", "could", "would", "should", "your", "news", "update",
    "says", "said", "just", "year", "years", "right", "report", "reported", "first", "second",
    "week", "month", "today", "yesterday", "also", "make", "makes", "time", "times", "team"
}

CLICKBAIT_BLACKLIST = {
    "forest on mars", "trees on mars", "face on mars", "alien face", "alien base",
    "pyramid on", "haunted", "ghost", "ufo secret", "ancient aliens", "conspiracy",
    "mars celebration", "eerie forest", "alien skull", "alien fossil", "spooky",
    "aliens built", "secret base on", "signs of aliens", "alien technology found",
    "alien civilization", "mysterious creature", "monster on"
}

NASA_BANNED_WORDS = {
    "pennsylvania", "celebration", "festival", "parade", "award", "ceremony",
    "administrator", "conference", "symposium", "meeting", "booth", "exhibit",
    "street", "store", "shop", "carpet", "hardware", "town", "headquarters",
    "visit", "handshake", "signing", "gala", "reception", "portrait", "speech",
    "storefront", "mural", "paint", "tile", "alien", "costume", "billboard",
    "parking", "brick", "sidewalk", "museum gift",
}

NEWS_IMAGE_URL_BLACKLIST = (
    "logo", "favicon", "placeholder", "default-image", "default_image",
    "avatar", "sprite", "1x1", "spacer", "blank.", "icon.", "/icons/",
    "shutterstock", "istockphoto", "gettyimages", "alamy", "dreamstime",
    "123rf", "depositphotos", ".svg", "svg+xml",
)

NAMED_PERSON_HINTS = (
    "ceo", "president", "prime minister", "minister", "coach", "captain",
    "founder", "director", "governor", "judge", "actor", "actress", "player",
    "batsman", "bowler", "cricketer", "scientist", "modi", "gambhir", "kohli",
    "rohit", "sharma", "bumrah", "trump", "biden", "musk", "huang", "altman",
    "pichai", "nadella", "ambani", "adani", "tata",
)


HINDI_NEWS_CANONICAL_MAP = {
    "ओपनएआई": "openai",
    "रोबोटिक्स": "robotics",
    "एनवीडिया": "nvidia",
    "नासा": "nasa",
    "स्पेसएक्स": "spacex",
    "न्यूरालिंक": "neuralink",
    "एंट्रॉपिक": "anthropic",
    "डीपमाइंड": "deepmind",
    "क्वांटम": "quantum",
    "मंगल": "mars",
    "ब्लैक": "black",
    "होल": "hole",
}
HINDI_NEWS_STOPWORDS = {
    "के", "का", "की", "को", "में", "से", "है", "हैं", "पर", "और", "एक",
    "यह", "ने", "अब", "भी", "या", "हो", "गया", "गई", "गए", "कर", "रहा",
    "रही", "रहे", "किया", "लिए", "साथ", "कहा", "बड़ा", "नया", "नई", "अपनी",
    "अपने", "क्या", "क्यों", "कैसे", "हुआ", "हुई", "तक", "बाद", "होगा",
}


class TrendingNewsCollector:
    """Discovers and curates the single most compelling viral Tech, AI, or Space story."""

    def __init__(self):
        self.config = get_config()
        self.api_key = os.getenv("GEMINI_API_KEY") or getattr(self.config, "gemini_api_key", "")
        self.last_photo_credit: Optional[str] = None
        self.client = None
        if self.api_key:
            try:
                self.client = genai.Client(
                    api_key=self.api_key,
                    http_options=types.HttpOptions(timeout=30000),
                )
            except Exception as e:
                logger.warning(f"Could not initialize Gemini client: {e}")

    @staticmethod
    def extract_keywords(text: str) -> set:
        """Extract set of clean lowercase content tokens (ASCII >= 4 chars + canonicalized Devanagari)."""
        raw_text = str(text or "")
        ascii_words = re.findall(r"[a-zA-Z0-9]+", raw_text.lower())
        tokens = {w for w in ascii_words if len(w) >= 4 and w not in STOP_WORDS}
        devanagari_words = re.findall(r"[\u0900-\u097F]{2,}", raw_text)
        for dw in devanagari_words:
            if dw in HINDI_NEWS_STOPWORDS:
                continue
            mapped = HINDI_NEWS_CANONICAL_MAP.get(dw)
            if mapped and mapped not in STOP_WORDS:
                tokens.add(mapped)
            elif len(dw) >= 3:
                tokens.add(dw)
        return tokens

    @staticmethod
    def _parse_pub_timestamp(date_str: str) -> float:
        """Parse an RSS pubDate or ISO-8601 timestamp into UTC epoch seconds (0.0 if missing/invalid)."""
        if not date_str:
            return 0.0
        raw = str(date_str).strip()
        if not raw:
            return 0.0
        from datetime import datetime, timezone
        from email.utils import parsedate_to_datetime
        try:
            dt = parsedate_to_datetime(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).timestamp()
        except Exception:
            pass
        try:
            iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).timestamp()
        except Exception:
            return 0.0

    @staticmethod
    def _is_noise_headline(title: str) -> bool:
        """Filter shopping promos, daily puzzles, and malformed stubs that aren't real news."""
        if not title:
            return True
        clean = title.strip()
        if len(clean) < 18 or len(clean.split()) < 4:
            return True
        lower = clean.lower()
        noise_markers = (
            "promo code",
            "coupon code",
            "discount code",
            "gift guide",
            "best deals",
            "% off",
            "horoscope",
            "wordle hint",
            "connections hint",
            "strands hint",
            "crossword answers",
        )
        return any(m in lower for m in noise_markers)

    def get_past_published_history(self, days: int = 14) -> List[Dict[str, Any]]:
        """Retrieve recent successfully published Facebook news posts to prevent repeating stories."""
        if not HISTORY_FILE.exists():
            return []
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if not isinstance(data, list):
                    return []
                now = time.time()
                cutoff = now - (days * 86400)
                recent = []
                for entry in data:
                    # Skip failed / unpublished runs so rejected drafts never block real news
                    if entry.get("facebook_published") is False:
                        continue
                    if "facebook_published" not in entry and entry.get("success") is False:
                        continue
                    ts = entry.get("timestamp", 0)
                    if ts > cutoff or not ts:
                        headline_en = entry.get("story", {}).get("headline_en", "") or entry.get("title", "")
                        subject = entry.get("story", {}).get("subject", "")
                        tokens = self.extract_keywords(headline_en)
                        if subject:
                            tokens.update(self.extract_keywords(subject))
                        recent.append({
                            "title": entry.get("title", ""),
                            "headline_en": headline_en,
                            "subject": subject,
                            "category": entry.get("story", {}).get("category", ""),
                            "tokens": tokens,
                            "timestamp": ts,
                        })
                return recent
        except Exception as e:
            logger.warning(f"Could not load news history for deduplication: {e}")
            return []

    def is_duplicate_story(self, candidate_title: str, past_records: List[Dict[str, Any]]) -> bool:
        """Check if candidate headline matches or overlaps heavily with a recently published post."""
        cand_tokens = self.extract_keywords(candidate_title)
        if not cand_tokens:
            return False

        for rec in past_records:
            rec_tokens = rec.get("tokens", set())
            overlap = cand_tokens.intersection(rec_tokens)
            # 1. Direct key pair match (e.g. openai + robotics, or jensen + programming)
            if len(overlap) >= 2:
                return True
            # 2. Subject + 1 token match
            rec_subj = str(rec.get("subject", "")).lower()
            if rec_subj and rec_subj in candidate_title.lower() and len(overlap) >= 1:
                return True
            # 3. High Jaccard similarity
            union_len = len(cand_tokens.union(rec_tokens))
            if union_len > 0 and (len(overlap) / union_len) >= 0.30:
                return True

        return False

    def fetch_rss_items(
        self,
        query: Optional[str] = None,
        max_items: int = 40,
        urls_override: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch news headlines from Google News / Trends RSS feeds balanced across URLs."""
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AutoTube/1.0"}
        urls = []
        if urls_override:
            urls = list(urls_override)
        elif query:
            q_enc = urllib.parse.quote(query)
            urls.append(f"https://news.google.com/rss/search?q={q_enc}&hl=en-US&gl=US&ceid=US:en")
        else:
            urls.extend([
                "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-IN&gl=IN&ceid=IN:en",
                "https://news.google.com/rss/headlines/section/topic/SCIENCE?hl=en-IN&gl=IN&ceid=IN:en",
                "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en",
                "https://news.google.com/rss/headlines/section/topic/SCIENCE?hl=en-US&gl=US&ceid=US:en",
            ])

        collected = []
        seen_titles = set()
        per_url_cap = max(3, (max_items + len(urls) - 1) // max(1, len(urls))) if len(urls) > 1 else max_items

        for url in urls:
            if len(collected) >= max_items:
                break
            url_count = 0
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=12) as resp:
                    xml_data = resp.read()
                root = ET.fromstring(xml_data)
                for item in root.findall("./channel/item"):
                    title_elem = item.find("title")
                    link_elem = item.find("link")
                    date_elem = item.find("pubDate")
                    desc_elem = item.find("description")

                    if title_elem is not None and title_elem.text:
                        raw_title = title_elem.text.strip()
                        # Clean source suffix like " - Reuters" or " - The Verge"
                        clean_title = re.sub(r"\s+-\s+[^-]+$", "", raw_title).strip()
                        if clean_title.lower() not in seen_titles:
                            seen_titles.add(clean_title.lower())
                            date_str = date_elem.text.strip() if (date_elem is not None and date_elem.text) else ""
                            snippet_txt = desc_elem.text.strip() if (desc_elem is not None and desc_elem.text) else ""
                            rss_img_url = ""
                            for el in item:
                                tag_l = el.tag.lower()
                                if tag_l.endswith("content") or tag_l.endswith("thumbnail") or tag_l.endswith("enclosure"):
                                    m_type = str(el.attrib.get("type") or "").lower()
                                    u_attr = str(el.attrib.get("url") or "").strip()
                                    if u_attr and ("image" in m_type or tag_l.endswith("thumbnail") or re.search(r"\.(?:jpg|jpeg|png|webp)(?:\?|$)", u_attr, re.I)):
                                        rss_img_url = u_attr
                                        break
                                elif tag_l.endswith("image") and el.text and el.text.strip().startswith("http"):
                                    rss_img_url = el.text.strip()
                                    break
                            if not rss_img_url and snippet_txt:
                                img_m = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', snippet_txt, re.I)
                                if img_m:
                                    rss_img_url = img_m.group(1).strip()

                            collected.append({
                                "title": clean_title,
                                "raw_title": raw_title,
                                "link": link_elem.text.strip() if (link_elem is not None and link_elem.text) else "",
                                "date": date_str,
                                "published_ts": self._parse_pub_timestamp(date_str),
                                "snippet": snippet_txt,
                                "image_url": rss_img_url,
                            })
                            url_count += 1
                            if len(collected) >= max_items or url_count >= per_url_cap:
                                break
            except Exception as e:
                logger.warning(f"Error fetching RSS from {url}: {e}")

        return collected

    def curate_top_story(
        self,
        candidates: List[Dict[str, str]],
        past_records: Optional[List[Dict[str, Any]]] = None,
        topic_focus: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Use Gemini to evaluate candidates and select the #1 most viral FRESH story across any trending topic."""
        if past_records is None:
            past_records = self.get_past_published_history(days=14)

        # 1. Programmatic Deduplication & Clickbait Guard: Strip duplicates & sensational pseudoscience
        fresh_candidates = [
            c for c in (candidates or [])
            if c.get("title")
            and not self.is_duplicate_story(c["title"], past_records)
            and not any(bad in c["title"].lower() for bad in CLICKBAIT_BLACKLIST)
        ]
        if fresh_candidates:
            diff = len(candidates) - len(fresh_candidates)
            if diff > 0:
                print_info(f"🛡️ Quality & Anti-Repetition Guard: {diff} duplicate/tabloid stories filtered out.")
        else:
            print_warning("No fresh non-duplicate trending news candidates found today.")
            return {
                "error": "No fresh non-duplicate trending news candidates found today.",
                "headline_en": "",
            }

        # Check recent categories so Space/Science doesn't monopolize consecutive daily posts
        def _is_space_item(text: str) -> bool:
            tl = (text or "").lower()
            return any(k in tl for k in ("space", "nasa", "esa", "nebula", "galaxy", "cosmos", "james webb", "hubble", "mars", "rocket"))

        recent_cat_blobs = [
            f"{p.get('category', '')} {p.get('headline_en', '')} {p.get('title', '')}"
            for p in past_records[:2]
        ]
        avoid_space_streak = (not topic_focus) and sum(1 for b in recent_cat_blobs if _is_space_item(b)) >= 1
        non_space_pool = [
            c for c in fresh_candidates
            if not _is_space_item(f"{c.get('pillar', '')} {c.get('title', '')}")
        ]

        # 2. Build Prompt with explicit blacklist of recent stories (evaluate up to 40 across all pillars)
        prompt_candidates = fresh_candidates[:40]
        titles_text = "\n".join([
            f"{i+1}. {c['title']}"
            + (f" ({c['pillar']})" if c.get("pillar") else "")
            + (f" [{c['date']}]" if c.get("date") else "")
            for i, c in enumerate(prompt_candidates)
        ])
        blacklist_lines = [
            f"- {p.get('headline_en') or p.get('title')}"
            for p in past_records[:8]
            if p.get("headline_en") or p.get("title")
        ]
        blacklist_text = "\n".join(blacklist_lines) if blacklist_lines else "None recently."
        topic_focus_note = (
            f"\nPRIORITY TOPIC FOCUS: Select the biggest verified trending news headline strictly related to '{topic_focus}'."
            if topic_focus else ""
        )
        diversity_note = (
            "\nDIVERSITY MANDATE: Our most recent post(s) covered SPACE/NASA. Unless today's headlines contain NO bigger India/World/Business/Tech/Sports news, strongly prefer a NON-SPACE trending story today!"
            if avoid_space_streak and non_space_pool else ""
        )

        prompt = f"""You are the Editor-in-Chief for CosmoChronicle, an Indian & global breaking trending news platform covering ALL major viral news (India National, World Breaking, Business & Economy, Sports/Cricket, Technology & AI, Space & Science, Entertainment).
Analyze these FRESH news headlines from TODAY and select the SINGLE BIGGEST, MOST GENUINELY TRENDING AND VERIFIED NEWS STORY OF TODAY.{topic_focus_note}{diversity_note}

STRICT EDITORIAL RULES:
1. TODAY'S REAL TRENDING NEWS ONLY: Pick a genuine, high-impact current headline from the list below across ANY category (India, World, Business/Markets, Sports, Tech/AI, Science/Space, Entertainment) based purely on how viral and important it is today.
2. ABSOLUTE BAN ON TABLOID CLICKBAIT & PSEUDOSCIENCE: Reject any sensationalized stories claiming optical illusions or pareidolia are real, gossip, shopping deals, or unverified rumors.
3. NO CATEGORY LOCK-IN: Do NOT favor space/astronomy photos over bigger trending national, business, sports, geopolitical, tech, or science stories!

STRICT ANTI-REPETITION MANDATE:
The following topics, themes, or events have ALREADY been published on our page recently:
{blacklist_text}

MANDATORY RULES:
1. You MUST NOT select any story that discusses, repeats, or covers the same events, companies doing the same actions, or subjects as the above list.
2. Pick a COMPLETELY DIFFERENT, FRESH trending topic from the Headlines below.

Headlines:
{titles_text}

Respond STRICTLY with a valid JSON object matching this schema:
{{
  "selected_index": <1-based number>,
  "category": "<INDIA TRENDING, WORLD NEWS, BUSINESS & MARKETS, SPORTS TRENDING, TECH & AI UPDATE, ENTERTAINMENT UPDATE, or SPACE & SCIENCE UPDATE>",
  "tag_hindi": "<Short 4-5 words Hindi tag matching the selected headline>",
  "headline_en": "<Engaging English news summary title accurately matching the selected headline>",
  "subject": "<Main person, organization, team, event, or topic from the selected headline>",
  "summary": "<2-3 factual sentences explaining today's news story>",
  "search_query": "<Exact 1-3 words search query to find high-res press photo>",
  "photo_credit": "<Likely press credit e.g. Reuters / PTI / AP / NASA / ISRO / Global Media>"
}}
"""
        if self.client:
            for model_name in [
                "gemini-flash-lite-latest",
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
                "gemini-3-flash-preview",
                "gemini-flash-latest",
                "gemma-4-26b-a4b-it",
            ]:
                try:
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=0.5,
                            response_mime_type="application/json",
                        ),
                    )
                    raw_txt = (resp.text or "").strip()
                    if raw_txt.startswith("```"):
                        raw_txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.IGNORECASE).strip()
                    parsed = json.loads(raw_txt)
                    sel_idx = parsed.get("selected_index", 1) - 1
                    if 0 <= sel_idx < len(prompt_candidates):
                        picked = prompt_candidates[sel_idx]
                        parsed["source_url"] = picked.get("link", "")
                        parsed["raw_headline"] = picked.get("title", "")
                        if picked.get("image_url"):
                            parsed["image_url"] = picked.get("image_url", "")
                        if picked.get("date"):
                            parsed["published_date"] = picked.get("date", "")
                    if self.is_duplicate_story(parsed.get("headline_en", ""), past_records):
                        logger.warning(
                            f"Gemini curated story '{parsed.get('headline_en')}' matched past history; skipping."
                        )
                        continue
                    return parsed
                except Exception as e:
                    logger.warning(f"Error curating story with {model_name}: {e}")

        # Fallback to first non-duplicate fresh candidate (avoid repeating recent Space streak if alternatives exist)
        fallback_order = (non_space_pool + [c for c in prompt_candidates if c not in non_space_pool]) if (avoid_space_streak and non_space_pool) else prompt_candidates
        for cand in fallback_order:
            if not self.is_duplicate_story(cand.get("title", ""), past_records):
                title = cand["title"]
                cat_label = (cand.get("pillar") or "TRENDING NEWS UPDATE").upper()
                return {
                    "category": cat_label,
                    "tag_hindi": "आज की बड़ी खबर",
                    "headline_en": title,
                    "raw_headline": title,
                    "subject": " ".join(title.split()[:3]),
                    "summary": title,
                    "search_query": " ".join(title.split()[:4]),
                    "photo_credit": "Global News / Media",
                    "source_url": cand.get("link", ""),
                    "image_url": cand.get("image_url", ""),
                    "published_date": cand.get("date", ""),
                }
        return {
            "error": "No fresh non-duplicate trending news candidates found today.",
            "headline_en": "",
        }

    @staticmethod
    def _is_valid_news_image_url(url: str) -> bool:
        """Reject obvious logos, trackers, watermarks, SVGs, or empty image URLs."""
        if not url:
            return False
        u = str(url).strip().lower()
        if not (u.startswith("http://") or u.startswith("https://")):
            return False
        return not any(bad in u for bad in NEWS_IMAGE_URL_BLACKLIST)

    @staticmethod
    def _inspect_downloaded_news_image(path: Path, min_width: int = 450, min_height: int = 300) -> bool:
        """Verify image decodes cleanly, meets minimum news card dimensions, and isn't a flat solid block or tiny banner."""
        try:
            from PIL import Image, ImageStat

            p = Path(path)
            if not p.is_file() or p.stat().st_size < 15000:
                return False
            with Image.open(p) as im:
                w, h = im.size
                if w < min_width or h < min_height:
                    return False
                ratio = max(w, h) / max(1, min(w, h))
                if ratio > 3.2:
                    return False
                rgb = im.convert("RGB")
                rgb.thumbnail((128, 128))
                stat = ImageStat.Stat(rgb)
                if sum(stat.stddev) / 3.0 < 8.0:
                    return False
            return True
        except Exception:
            return False

    @staticmethod
    def _is_named_person_story(subject: str, headline: str, query: str) -> bool:
        """Detect stories centered on a named person so random Pexels people aren't substituted."""
        blob = f"{subject} {headline} {query}".lower()
        if any(hint in blob for hint in NAMED_PERSON_HINTS):
            return True
        # Two-word capitalized proper noun in subject (e.g. "Gautam Gambhir", "Jensen Huang")
        subj_words = [w for w in re.findall(r"[A-Za-z]+", subject or "") if len(w) >= 3]
        if len(subj_words) in (2, 3) and all(w[0].isupper() for w in subj_words):
            non_person_orgs = {"stock", "market", "sensex", "nifty", "india", "world", "quantum", "space", "deep", "google", "openai", "apple", "microsoft", "isro", "nasa"}
            if not any(w.lower() in non_person_orgs for w in subj_words):
                return True
        return False

    @staticmethod
    def _extract_og_image_from_article(article_url: str) -> Optional[str]:
        """Fetch opengraph / twitter editorial image URL directly from a publisher article URL."""
        if not article_url or "news.google.com" in article_url.lower():
            return None
        try:
            resp = requests.get(
                article_url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"},
                timeout=8,
                allow_redirects=True,
            )
            if resp.status_code != 200 or not resp.text:
                return None
            head_html = resp.text[:45000]
            patterns = (
                r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
                r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)["\']',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image(?::src)?["\']',
            )
            for pat in patterns:
                m = re.search(pat, head_html, re.IGNORECASE)
                if m:
                    cand = urllib.parse.urljoin(resp.url, m.group(1).strip())
                    if TrendingNewsCollector._is_valid_news_image_url(cand):
                        return cand
        except Exception:
            pass
        return None

    def _fetch_bing_news_photo_candidates(
        self,
        headline: str,
        raw_headline: str,
        subject: str,
        query: str,
        combined_text: str,
    ) -> List[Dict[str, str]]:
        """Query Bing News RSS for live matching articles and return direct og:image & News:Image URLs."""
        is_india = any(k in combined_text for k in ("india", "indian", "delhi", "mumbai", "isro", "rbi", "sensex", "nifty", "bcci", "modi", "gambhir", "kohli", "rupee", "lok sabha"))
        search_queries: List[str] = []
        for q in (raw_headline, headline, f"{subject} {query}".strip(), query):
            q_clean = re.sub(r"\s+", " ", str(q or "")).strip()
            if len(q_clean) >= 4 and q_clean.lower() not in {x.lower() for x in search_queries}:
                search_queries.append(q_clean)

        story_tokens = self.extract_keywords(f"{raw_headline} {headline} {subject}")
        min_overlap = 2 if len(story_tokens) >= 4 else 1

        candidates: List[Dict[str, str]] = []
        seen_urls: Set[str] = set()
        req_headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

        for q in search_queries[:3]:
            rss_url = f"https://www.bing.com/news/search?q={urllib.parse.quote(q)}&format=rss"
            if is_india:
                rss_url += "&cc=IN"
            try:
                resp = requests.get(rss_url, headers=req_headers, timeout=10)
                if resp.status_code != 200 or not resp.content:
                    continue
                root = ET.fromstring(resp.content)
                for item in root.findall("./channel/item")[:8]:
                    art_title = (item.findtext("title") or "").strip()
                    art_tokens = self.extract_keywords(art_title)
                    if story_tokens and len(story_tokens.intersection(art_tokens)) < min_overlap:
                        continue

                    raw_link = (item.findtext("link") or "").strip()
                    url_m = re.search(r"[?&]url=([^&]+)", raw_link)
                    art_url = urllib.parse.unquote(url_m.group(1)) if url_m else raw_link
                    source_name = (urllib.parse.urlparse(art_url).netloc or "").replace("www.", "")

                    # Extract publisher og:image first (often higher-res authentic editorial photo)
                    if art_url and "bing.com" not in source_name:
                        og_img = self._extract_og_image_from_article(art_url)
                        if og_img and og_img not in seen_urls and self._is_valid_news_image_url(og_img):
                            seen_urls.add(og_img)
                            candidates.append({
                                "url": og_img,
                                "credit": f"{source_name} / Press Media" if source_name else "Editorial Press Media",
                                "tier": "editorial_og",
                            })

                    # Also extract Bing News high-res News:Image thumbnail
                    bing_img = ""
                    max_w, max_h = 0, 0
                    for el in item:
                        if el.tag.endswith("Image") and el.text:
                            bing_img = el.text.strip()
                        elif el.tag.endswith("ImageMaxWidth") and el.text and el.text.strip().isdigit():
                            max_w = int(el.text.strip())
                        elif el.tag.endswith("ImageMaxHeight") and el.text and el.text.strip().isdigit():
                            max_h = int(el.text.strip())
                    if bing_img and self._is_valid_news_image_url(bing_img):
                        if "bing.com/th?" in bing_img.lower() and "&w=" not in bing_img.lower():
                            tw = min(1280, max_w) if max_w >= 600 else 1080
                            th = min(1080, max_h) if max_h >= 500 else 720
                            bing_img = f"{bing_img}&w={tw}&h={th}&c=7&rs=1&p=0"
                        if bing_img not in seen_urls:
                            seen_urls.add(bing_img)
                            candidates.append({
                                "url": bing_img,
                                "credit": f"{source_name} / Bing News" if source_name else "Press / Editorial Media",
                                "tier": "bing_news",
                            })
                    if len(candidates) >= 6:
                        return candidates
            except Exception as b_err:
                logger.warning(f"Bing News photo lookup notice for '{q}': {b_err}")
        return candidates

    def verify_news_image_relevance(
        self,
        image_path: Path,
        headline: str,
        subject: str,
        category: str,
        source_tier: str = "stock",
    ) -> bool:
        """Verify with dimensions/pixel checks + Gemini Vision that the photo matches the news story."""
        if not self._inspect_downloaded_news_image(image_path):
            return False

        if not self.client:
            # Offline/test fallback: trust verified live news article / Wikipedia match; reject blind generic stock
            return source_tier in ("editorial_og", "bing_news", "rss_media", "wikipedia", "nasa", "ai_editorial")

        try:
            img_bytes = Path(image_path).read_bytes()
            mime = "image/png" if Path(image_path).suffix.lower() == ".png" else "image/jpeg"
            img_part = types.Part.from_bytes(data=img_bytes, mime_type=mime)

            is_person = self._is_named_person_story(subject, headline, subject)
            person_rule = (
                "STRICT NAMED-PERSON CHECK: This story centers on a specific named person "
                f"('{subject}'). Reject random unrelated stock people, random kids, or generic stock portraits! "
                "Accept ONLY if the photo plausibly shows that public figure, their official logo/building/team/event, or an authentic news venue."
                if is_person
                else "Reject completely unrelated portraits/kids/office fillers."
            )
            prompt = f"""You are the Picture Editor verifying a photo for a Breaking Hindi News card.
Category: {category}
Headline: {headline}
Core Subject: {subject}
Candidate Source Type: {source_tier}

RULES FOR ACCEPTANCE (relevant=true, confidence>=65):
1. The image MUST clearly and honestly match today's news headline/subject above.
2. {person_rule}
3. GEOGRAPHY & CURRENCY/TEXT GUARD: Reject wrong-country visuals (for example, a Thai SET stock app screenshot for Indian Sensex/Nifty news, or unrelated US street scenes for India news).
4. PARODY/STOREFRONT/WATERMARK GUARD: Reject hardware store signs/alien cutouts for Mars/NASA space stories, reject obvious company logos/error screens/blank tiles, and reject Shutterstock/Getty/iStock/Alamy watermarked stock previews.

Respond strictly with JSON:
{{"relevant": true or false, "confidence": 0-100, "reason": "short 1-sentence reason"}}"""

            for model_name in ("gemini-flash-lite-latest", "gemini-2.5-flash", "gemini-flash-latest"):
                try:
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=[prompt, img_part],
                        config=types.GenerateContentConfig(
                            temperature=0.1,
                            response_mime_type="application/json",
                        ),
                    )
                    raw = (resp.text or "").strip()
                    if raw.startswith("```"):
                        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()
                    verdict = json.loads(raw)
                    ok = bool(verdict.get("relevant")) and int(verdict.get("confidence", 0) or 0) >= 60
                    if not ok:
                        print_warning(
                            f"🚫 [News Image QA Rejected ({source_tier})]: {verdict.get('reason', 'Visual mismatch with headline')}"
                        )
                    else:
                        print_info(
                            f"✅ [News Image QA Approved ({source_tier}, {verdict.get('confidence')}%)]"
                        )
                    return ok
                except Exception as inner_e:
                    msg = str(inner_e).lower()
                    if "429" in msg or "resource_exhausted" in msg or "timeout" in msg or "503" in msg:
                        continue
                    logger.warning(f"Vision QA error with {model_name}: {inner_e}")
                    break
        except Exception as e:
            logger.warning(f"News image Vision QA failed cleanly: {e}")

        # Resilient transient fallback only for editorial/Wikipedia/NASA/keyword-filtered candidates
        return source_tier in ("editorial_og", "bing_news", "rss_media", "wikipedia", "nasa", "ai_editorial")

    def _try_accept_downloaded_candidate(
        self,
        url: str,
        out_file: Path,
        record_key: str,
        used_ids: Set[str],
        headline: str,
        subject: str,
        category: str,
        source_tier: str,
        credit: str,
        req_headers: Optional[Dict[str, str]] = None,
        timeout: int = 12,
    ) -> Optional[Path]:
        """Download candidate image URL, enforce byte hash dedup, dimensions, and Vision QA."""
        if not url or not self._is_valid_news_image_url(url) or str(record_key) in used_ids:
            return None
        try:
            resp = requests.get(
                url,
                headers=req_headers or {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AutoTube/1.0"},
                timeout=timeout,
            )
            if resp.status_code != 200 or len(resp.content) < 15000:
                return None
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_bytes(resp.content)
            digest = file_sha256(out_file)
            if digest and f"sha256:{digest}" in used_ids:
                out_file.unlink(missing_ok=True)
                return None
            if not self.verify_news_image_relevance(
                out_file, headline=headline or subject, subject=subject, category=category, source_tier=source_tier
            ):
                out_file.unlink(missing_ok=True)
                return None
            _record_used_news_photo(record_key, file_path=out_file)
            self.last_photo_credit = credit
            return out_file
        except Exception:
            out_file.unlink(missing_ok=True)
            return None

    def fetch_high_res_photo(
        self,
        search_query: str,
        subject: str = "",
        category: str = "",
        headline: str = "",
        source_url: str = "",
        raw_headline: str = "",
        rss_image_url: str = "",
    ) -> Optional[Path]:
        """Download high-resolution, Vision-QA-verified photo matched strictly to the news story."""
        self.last_photo_credit = None
        query = search_query.strip() or subject.strip() or "breaking news"
        combined_text = f"{category} {query} {subject} {headline} {raw_headline}".lower()
        used_ids = _load_used_news_photos()

        # Clean query tokens (strip stop words and punctuation)
        words = [w for w in re.findall(r"[a-zA-Z0-9]+", query) if w.lower() not in STOP_WORDS]
        clean_q = " ".join(words[:4]) or query
        ts = int(time.time())
        query_slug = re.sub(r"[^a-zA-Z0-9]", "_", clean_q).lower()[:25] or "news"
        story_tokens = self.extract_keywords(f"{raw_headline} {headline} {subject} {clean_q}")
        is_named_person = self._is_named_person_story(subject, headline, clean_q)
        req_headers = {"User-Agent": "AutoTube/1.0 (contact@cosmochronicle.com)"}

        # Tier 1: Real Editorial News Photos (RSS image, article og:image, and Bing News RSS editorial photos)
        editorial_cands: List[Dict[str, str]] = []
        if rss_image_url and self._is_valid_news_image_url(rss_image_url):
            editorial_cands.append({"url": rss_image_url, "credit": "Press / Editorial Media", "tier": "rss_media"})
        if source_url and "news.google.com" not in source_url.lower():
            direct_og = self._extract_og_image_from_article(source_url)
            if direct_og:
                host = (urllib.parse.urlparse(source_url).netloc or "").replace("www.", "")
                editorial_cands.append({"url": direct_og, "credit": f"{host} / Press Media" if host else "Editorial Press Media", "tier": "editorial_og"})

        editorial_cands.extend(
            self._fetch_bing_news_photo_candidates(
                headline=headline,
                raw_headline=raw_headline,
                subject=subject,
                query=clean_q,
                combined_text=combined_text,
            )
        )
        for e_idx, cand in enumerate(editorial_cands[:6]):
            u = cand.get("url", "")
            if u in used_ids:
                continue
            out_file = CACHE_DIR / f"news_{query_slug}_{ts}_{e_idx}.jpg"
            accepted = self._try_accept_downloaded_candidate(
                url=u,
                out_file=out_file,
                record_key=u,
                used_ids=used_ids,
                headline=headline or raw_headline,
                subject=subject or clean_q,
                category=category,
                source_tier=cand.get("tier", "editorial_og"),
                credit=cand.get("credit", "Press / Editorial Media"),
            )
            if accepted:
                print_success(f"📰 Downloaded verified editorial news photo: {accepted.name} ({self.last_photo_credit})")
                return accepted

        # Tier 2: Official NASA Images API (strictly for genuine Space / Astronomy / Rocket news)
        is_space = (
            "space" in combined_text
            or any(k in combined_text for k in ("nasa", "webb", "telescope", "mars", "galaxy", "cosmic", "starship", "spacex", "asteroid", "black hole", "universe", "planet", "astronomy", "isro"))
        )
        if is_space:
            try:
                if "mars" in combined_text:
                    space_term = "mars planet surface rover"
                elif "webb" in combined_text or "jwst" in combined_text:
                    space_term = "james webb space telescope deep field"
                elif "spacex" in combined_text or "starship" in combined_text:
                    space_term = "spacex starship rocket launch"
                elif "black hole" in combined_text:
                    space_term = "black hole event horizon accretion"
                else:
                    space_term = f"{clean_q} planet space astronomy"

                nasa_url = f"https://images-api.nasa.gov/search?q={urllib.parse.quote(space_term)}&media_type=image"
                r = requests.get(nasa_url, headers=req_headers, timeout=10)
                if r.status_code == 200:
                    items = r.json().get("collection", {}).get("items", [])
                    candidates = []
                    for it in items[:25]:
                        data_elem = it.get("data", [{}])[0]
                        nasa_id = data_elem.get("nasa_id", "")
                        title_str = str(data_elem.get("title", "")).lower()
                        desc_str = str(data_elem.get("description", "")).lower()
                        center_str = str(data_elem.get("center", "")).upper()
                        meta_text = f"{title_str} {desc_str}"

                        if center_str == "HQ" or any(bad in meta_text for bad in NASA_BANNED_WORDS):
                            continue
                        if nasa_id and nasa_id not in used_ids:
                            for lk in it.get("links", []):
                                href = lk.get("href", "")
                                if href and (href.endswith(".jpg") or href.endswith(".png")):
                                    candidates.append((nasa_id, href))
                                    break
                    for nasa_id, cand_url in candidates[:5]:
                        out_file = CACHE_DIR / f"nasa_{query_slug}_{nasa_id}_{ts}.jpg"
                        accepted = self._try_accept_downloaded_candidate(
                            url=cand_url,
                            out_file=out_file,
                            record_key=nasa_id,
                            used_ids=used_ids,
                            headline=headline or raw_headline,
                            subject=subject or clean_q,
                            category=category,
                            source_tier="nasa",
                            credit="NASA / JPL",
                            req_headers=req_headers,
                            timeout=15,
                        )
                        if accepted:
                            print_success(f"🛰️ Downloaded verified NASA photo: {accepted.name}")
                            return accepted
            except Exception as e:
                logger.warning(f"NASA image fetch failed for '{clean_q}': {e}")

        # Tier 3: Wikipedia / Wikimedia Commons Search (Moved BEFORE generic stock for authentic public figures & entities!)
        wiki_terms: List[str] = []
        for wt in (subject, clean_q, " ".join([w for w in re.findall(r"[A-Za-z0-9]+", headline) if len(w) >= 3][:3])):
            wt_clean = str(wt or "").strip()
            if wt_clean and wt_clean.lower() not in {x.lower() for x in wiki_terms}:
                wiki_terms.append(wt_clean)

        for term in wiki_terms[:3]:
            for api_params in (
                {"action": "query", "generator": "search", "gsrsearch": term, "gsrlimit": 5, "prop": "pageimages", "pithumbsize": "1280", "format": "json"},
                {"action": "query", "titles": term, "prop": "pageimages", "pithumbsize": "1280", "format": "json"},
            ):
                try:
                    r = requests.get("https://en.wikipedia.org/w/api.php", params=api_params, headers=req_headers, timeout=8)
                    if r.status_code != 200:
                        continue
                    pages = r.json().get("query", {}).get("pages", {})
                    for p in pages.values():
                        thumb = p.get("thumbnail", {}).get("source")
                        if not thumb or thumb in used_ids or ".svg" in thumb.lower():
                            continue
                        p_title = str(p.get("title") or term)
                        out_file = CACHE_DIR / f"wiki_{re.sub(r'[^a-zA-Z0-9]', '_', p_title).lower()[:30]}_{ts}.jpg"
                        accepted = self._try_accept_downloaded_candidate(
                            url=thumb,
                            out_file=out_file,
                            record_key=thumb,
                            used_ids=used_ids,
                            headline=headline or raw_headline,
                            subject=subject or p_title,
                            category=category,
                            source_tier="wikipedia",
                            credit=f"Wikimedia Commons ({p_title})",
                            req_headers=req_headers,
                            timeout=12,
                        )
                        if accepted:
                            print_success(f"🏛️ Downloaded verified Wikimedia photo for '{p_title}': {accepted.name}")
                            return accepted
                except Exception as wp_err:
                    logger.warning(f"Wikipedia search fetch failed for '{term}': {wp_err}")

        # Tier 4: Pexels High-Resolution Stock Photos (strict alt/slug token check + Vision QA; never fake person stand-ins)
        pexels_key = getattr(self.config, "pexels_api_key", None)
        if pexels_key:
            search_attempts = [clean_q]
            if subject and subject.lower() != clean_q.lower():
                search_attempts.append(subject)
            hl_nouns = [w for w in re.findall(r"[A-Za-z]{4,}", headline) if w.lower() not in STOP_WORDS]
            if hl_nouns:
                search_attempts.append(" ".join(hl_nouns[:3]))

            for attempt in search_attempts:
                try:
                    p_url = f"https://api.pexels.com/v1/search?query={urllib.parse.quote(attempt)}&per_page=15"
                    r = requests.get(p_url, headers={"Authorization": pexels_key}, timeout=10)
                    if r.status_code != 200:
                        continue
                    photos = r.json().get("photos", [])
                    relevant_photos = []
                    for p in photos:
                        pid = str(p.get("id"))
                        if pid in used_ids or (p.get("width", 0) < 800 and p.get("height", 0) < 800):
                            continue
                        alt_text = f"{p.get('alt', '')} {p.get('url', '')}".lower()
                        alt_tokens = self.extract_keywords(alt_text)
                        overlap = len(story_tokens.intersection(alt_tokens))
                        if is_named_person and any(w in alt_text for w in ("portrait", "kid", "child", "boy", "girl", "model", "man smiling", "woman smiling")):
                            continue
                        if overlap >= 1:
                            relevant_photos.append((overlap, p))

                    relevant_photos.sort(key=lambda pair: pair[0], reverse=True)
                    for _, selected_photo in relevant_photos[:5]:
                        photo_id = str(selected_photo.get("id"))
                        src = selected_photo.get("src", {})
                        dl_url = src.get("large2x") or src.get("large") or src.get("original")
                        if not dl_url:
                            continue
                        out_file = CACHE_DIR / f"pexels_{photo_id}_{query_slug}.jpg"
                        accepted = self._try_accept_downloaded_candidate(
                            url=dl_url,
                            out_file=out_file,
                            record_key=photo_id,
                            used_ids=used_ids,
                            headline=headline or raw_headline,
                            subject=subject or clean_q,
                            category=category,
                            source_tier="pexels_stock",
                            credit="Pexels Editorial Stock",
                            timeout=15,
                        )
                        if accepted:
                            print_success(f"📷 Downloaded QA-verified Pexels photo for '{attempt}': {accepted.name}")
                            return accepted
                except Exception as p_err:
                    logger.warning(f"Pexels photo fetch error for '{attempt}': {p_err}")

        # Tier 5: Pixabay Photo API (strict tags relevance + Vision QA)
        pixabay_key = getattr(self.config, "pixabay_api_key", None)
        if pixabay_key:
            try:
                pix_query = urllib.parse.quote(clean_q)
                pix_url = (
                    f"https://pixabay.com/api/?key={pixabay_key}"
                    f"&q={pix_query}&image_type=photo&per_page=15&min_width=800&min_height=800"
                )
                r = requests.get(pix_url, timeout=10)
                if r.status_code == 200:
                    hits = r.json().get("hits", [])
                    relevant_hits = []
                    for h in hits:
                        hid = str(h.get("id"))
                        if hid in used_ids:
                            continue
                        tag_str = str(h.get("tags") or "").lower()
                        tag_tokens = self.extract_keywords(tag_str)
                        overlap = len(story_tokens.intersection(tag_tokens))
                        if is_named_person and any(w in tag_str for w in ("portrait", "kid", "child", "boy", "girl", "model")):
                            continue
                        if overlap >= 1:
                            relevant_hits.append((overlap, h))
                    relevant_hits.sort(key=lambda pair: pair[0], reverse=True)
                    for _, chosen in relevant_hits[:4]:
                        chosen_id = str(chosen.get("id"))
                        dl_url = chosen.get("largeImageURL") or chosen.get("webformatURL")
                        if not dl_url:
                            continue
                        out_file = CACHE_DIR / f"pixabay_{chosen_id}_{query_slug}.jpg"
                        accepted = self._try_accept_downloaded_candidate(
                            url=dl_url,
                            out_file=out_file,
                            record_key=chosen_id,
                            used_ids=used_ids,
                            headline=headline or raw_headline,
                            subject=subject or clean_q,
                            category=category,
                            source_tier="pixabay_stock",
                            credit="Pixabay Editorial Stock",
                            timeout=15,
                        )
                        if accepted:
                            print_success(f"📷 Downloaded QA-verified Pixabay photo: {accepted.name}")
                            return accepted
            except Exception as pix_err:
                logger.warning(f"Pixabay photo fetch error for '{clean_q}': {pix_err}")

        # Tier 6: Bespoke AI Editorial Graphic matching the headline before static local fallbacks
        try:
            from autotube.media.ai_visuals import VisualGenerator

            vg = VisualGenerator()
            ai_prompt = (
                f"Editorial press news illustration depicting: {headline or subject or clean_q}, "
                f"subject {subject or clean_q}, photojournalism lighting, dramatic contrast, no text, no watermark"
            )
            ai_out = CACHE_DIR / f"ai_editorial_{query_slug}_{ts}.jpg"
            gen_p = vg.generate_image(
                prompt=ai_prompt,
                output_path=ai_out,
                width=1080,
                height=1080,
                style="realistic",
                allow_fallback=False,
                allow_photo_fallback=False,
            )
            if gen_p and Path(gen_p).exists() and self._inspect_downloaded_news_image(Path(gen_p)):
                if self.verify_news_image_relevance(Path(gen_p), headline=headline or subject, subject=subject, category=category, source_tier="ai_editorial"):
                    _record_used_news_photo(f"ai:{ai_out.name}", file_path=Path(gen_p))
                    self.last_photo_credit = "AI Editorial Illustration"
                    return Path(gen_p)
                Path(gen_p).unlink(missing_ok=True)
        except Exception as ai_err:
            logger.warning(f"AI editorial news visual notice: {ai_err}")

        # Tier 7: Strict Contextual Fallbacks (ONLY when exact subject matches — never put space/tech behind cricket/politics!)
        fb_dir = PROJECT_ROOT / "assets" / "news_fallback"
        if ("jensen" in combined_text or "nvidia" in combined_text) and (fb_dir / "jensen_huang.jpg").exists():
            self.last_photo_credit = "Press Archive / NVIDIA"
            return fb_dir / "jensen_huang.jpg"
        elif "mars" in combined_text and (fb_dir / "mars_surface.jpg").exists():
            self.last_photo_credit = "NASA / JPL"
            return fb_dir / "mars_surface.jpg"
        elif ("webb" in combined_text or "jwst" in combined_text) and (fb_dir / "james_webb.jpg").exists():
            self.last_photo_credit = "NASA / ESA / CSA"
            return fb_dir / "james_webb.jpg"
        elif is_space and (fb_dir / "space_galaxy.jpg").exists():
            self.last_photo_credit = "NASA / Space Archive"
            return fb_dir / "space_galaxy.jpg"
        elif ("robot" in combined_text or "automation" in combined_text) and (fb_dir / "robotics.jpg").exists():
            self.last_photo_credit = "Editorial Tech Archive"
            return fb_dir / "robotics.jpg"
        elif ("quantum" in combined_text or "semiconductor" in combined_text) and (fb_dir / "quantum_chip.jpg").exists():
            self.last_photo_credit = "Editorial Tech Archive"
            return fb_dir / "quantum_chip.jpg"
        elif ("dna" in combined_text or "biotech" in combined_text) and (fb_dir / "biotech_dna.jpg").exists():
            self.last_photo_credit = "Editorial Science Archive"
            return fb_dir / "biotech_dna.jpg"
        elif any(k in combined_text for k in ("openai", "chatgpt", "llm", "neural", "generative ai", "artificial intelligence")) and (fb_dir / "ai_neural.jpg").exists():
            self.last_photo_credit = "Editorial AI Archive"
            return fb_dir / "ai_neural.jpg"

        return None

    def get_todays_featured_story(self, topic_query: Optional[str] = None) -> Dict[str, Any]:
        """Full pipeline: Multi-Pillar Trending Discover (or Topic-Scoped Live News) -> Freshness & Dedup -> Curate -> Photo."""
        past_records = self.get_past_published_history(days=14)
        now_ts = time.time()

        if topic_query and str(topic_query).strip():
            clean_topic_q = str(topic_query).strip()
            print_info(f"🌐 Scanning TODAY's verified trending news specifically for topic: '{clean_topic_q}'...")
            pillar_specs = [
                (f"Trending: {clean_topic_q}", {"query": f"{clean_topic_q} when:2d"}),
                (f"Recent: {clean_topic_q}", {"query": f"{clean_topic_q} when:5d"}),
            ]
        else:
            print_info("🌐 Scanning TODAY's top trending news across India, World, Business, Sports, Tech, AI & Science...")
            # Diverse trending sources: genuine breaking news of TODAY first across ALL major topics
            pillar_specs = [
                (
                    "India Trending",
                    {
                        "urls_override": [
                            "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en",
                            "https://trends.google.com/trending/rss?geo=IN",
                        ]
                    },
                ),
                (
                    "Global Breaking",
                    {
                        "urls_override": [
                            "https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en",
                            "https://trends.google.com/trending/rss?geo=US",
                        ]
                    },
                ),
                ("AI & Tech", {"query": "OpenAI OR NVIDIA OR Google OR Apple OR AI OR cybersecurity OR quantum when:1d"}),
                ("Business & Markets", {"query": "India economy OR RBI OR Sensex OR Nifty OR oil price OR market OR startup when:1d"}),
                ("Sports Trending", {"query": "cricket OR IPL OR Team India OR Olympics OR FIFA OR Champions League when:1d"}),
                ("India Tech & Space", {"query": "India AI OR ISRO OR Chandrayaan OR semiconductor OR tech when:1d"}),
                ("Entertainment & Culture", {"query": "cinema OR Bollywood OR Hollywood OR music award OR viral when:1d"}),
                ("Space & Robotics", {"query": "NASA OR SpaceX OR James Webb OR humanoid robot OR Neuralink when:1d"}),
                ("Tech & Science", {"query": None}),
            ]

        fresh_24h_buckets: List[List[Dict[str, Any]]] = []
        fresh_48h_buckets: List[List[Dict[str, Any]]] = []
        seen_titles = set()
        max_age_sec = (120 * 3600) if topic_query else (48 * 3600)

        for pillar_name, spec in pillar_specs:
            bucket_24h: List[Dict[str, Any]] = []
            bucket_48h: List[Dict[str, Any]] = []
            try:
                items = self.fetch_rss_items(max_items=12, **spec)
                for it in items:
                    title = (it.get("title") or "").strip()
                    t_lower = title.lower()
                    if not t_lower or t_lower in seen_titles:
                        continue
                    if self._is_noise_headline(title) or self.is_duplicate_story(title, past_records):
                        continue

                    ts = it.get("published_ts")
                    if ts is None:
                        ts = self._parse_pub_timestamp(it.get("date", ""))
                    if ts and ts > 0:
                        age = now_ts - ts
                        # Strictly reject stale articles or absurdly skewed future timestamps
                        if age > max_age_sec or age < -3600:
                            continue
                        seen_titles.add(t_lower)
                        it["pillar"] = pillar_name
                        if age <= (24 * 3600):
                            bucket_24h.append(it)
                        else:
                            bucket_48h.append(it)
                    else:
                        date_str = str(it.get("date") or "")
                        if re.search(r"\b20(?:1\d|2[0-5])\b", date_str):
                            continue
                        seen_titles.add(t_lower)
                        it["pillar"] = pillar_name
                        bucket_48h.append(it)
            except Exception as q_err:
                logger.warning(f"Error fetching candidates for pillar '{pillar_name}': {q_err}")

            if bucket_24h:
                fresh_24h_buckets.append(bucket_24h)
            if bucket_48h:
                fresh_48h_buckets.append(bucket_48h)

        # Round-robin interleave across pillars so no single topic starves the top-40 prompt
        def _interleave(buckets: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
            merged: List[Dict[str, Any]] = []
            max_len = max((len(b) for b in buckets), default=0)
            for idx in range(max_len):
                for b in buckets:
                    if idx < len(b):
                        merged.append(b[idx])
            return merged

        all_candidates = _interleave(fresh_24h_buckets)
        if len(all_candidates) < 8:
            all_candidates.extend(_interleave(fresh_48h_buckets))

        print_info(f"📰 Evaluating {len(all_candidates)} fresh trending news candidates with Gemini...")
        curate_kwargs: Dict[str, Any] = {
            "candidates": all_candidates,
            "past_records": past_records,
        }
        if topic_query:
            curate_kwargs["topic_focus"] = topic_query
        story = self.curate_top_story(**curate_kwargs)
        if story.get("error") or not story.get("headline_en"):
            return story

        print_info(f"🎯 Selected Fresh Trending Story: {story.get('headline_en')}")
        import inspect
        photo_kwargs: Dict[str, Any] = {
            "search_query": story.get("search_query", story.get("subject", "")),
            "subject": story.get("subject", ""),
            "category": story.get("category", ""),
            "headline": story.get("headline_en", ""),
        }
        try:
            sig_params = inspect.signature(self.fetch_high_res_photo).parameters
            if "source_url" in sig_params:
                photo_kwargs["source_url"] = story.get("source_url", "")
            if "raw_headline" in sig_params:
                photo_kwargs["raw_headline"] = story.get("raw_headline", "")
            if "rss_image_url" in sig_params:
                photo_kwargs["rss_image_url"] = story.get("image_url", "")
        except (TypeError, ValueError):
            pass

        img_path = self.fetch_high_res_photo(**photo_kwargs)
        if getattr(self, "last_photo_credit", None):
            story["photo_credit"] = self.last_photo_credit
        story["image_path"] = str(img_path) if img_path else ""

        return story
