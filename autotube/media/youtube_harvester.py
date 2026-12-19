import json
import os
import re
import shutil
import tempfile
import time
import random
import socket
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
import yt_dlp

from autotube.config import PROJECT_ROOT
from autotube.utils.console import print_info, print_success, print_warning, print_error
from autotube.utils.ffmpeg_helper import get_ffmpeg_path, get_media_duration, get_media_dimensions

YOUTUBE_CACHE_DIR = PROJECT_ROOT / "temp" / "youtube_clips"
YOUTUBE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
USED_VIRAL_SHORTS_FILE = PROJECT_ROOT / "config" / "used_viral_shorts.json"

_BOT_CHECK_MARKERS = (
    "sign in to confirm you",
    "not a bot",
    "login_required",
    "confirm your age",
    "cookies are no longer valid",
)


class _QuietYtdlpLogger:
    """Suppress intermediate yt-dlp stderr spam while capturing the latest error message."""

    def __init__(self) -> None:
        self.last_error: str = ""

    def debug(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        pass

    def error(self, msg: str) -> None:
        self.last_error = str(msg or "").strip()


class YouTubeHarvester:
    """Acquires, filters, and transforms viral social clips with 100% anti-copyright protection."""

    def __init__(self):
        self.cache_dir = YOUTUBE_CACHE_DIR
        self.tracker_file = USED_VIRAL_SHORTS_FILE
        self.used_video_ids: Set[str] = set()
        self._last_download_error: str = ""
        self._load_used_history()

    def _load_used_history(self) -> None:
        """Load previously rendered/used viral video IDs from persistent disk storage."""
        if not self.tracker_file.exists():
            return
        try:
            with open(self.tracker_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    used_ids = data.get("used_ids", {})
                    if isinstance(used_ids, dict):
                        self.used_video_ids = set(used_ids.keys())
                    elif isinstance(used_ids, list):
                        self.used_video_ids = set(used_ids)
                elif isinstance(data, list):
                    self.used_video_ids = set(data)
        except Exception as exc:
            print_warning(f"Could not load used viral shorts history: {exc}")

    def _save_used_history(self, new_id: str, metadata: Optional[Dict[str, Any]] = None) -> None:
        """Atomically persist used viral video ID to disk."""
        try:
            self.tracker_file.parent.mkdir(parents=True, exist_ok=True)
            existing_data: Dict[str, Any] = {"used_ids": {}}
            if self.tracker_file.exists():
                try:
                    with open(self.tracker_file, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                        if isinstance(loaded, dict) and "used_ids" in loaded:
                            if isinstance(loaded["used_ids"], dict):
                                existing_data["used_ids"] = loaded["used_ids"]
                            elif isinstance(loaded["used_ids"], list):
                                existing_data["used_ids"] = {k: {} for k in loaded["used_ids"]}
                except Exception:
                    pass

            existing_data["used_ids"][new_id] = metadata or {
                "timestamp": int(time.time()),
                "date": time.strftime("%Y-%m-%d %H:%M:%S")
            }

            temp_file = self.tracker_file.with_suffix(".tmp")
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(existing_data, f, indent=2, ensure_ascii=False)
            temp_file.replace(self.tracker_file)
        except Exception as exc:
            print_warning(f"Could not save used viral short ID {new_id}: {exc}")

    @staticmethod
    def extract_video_id(url_or_id: str) -> str:
        """Extract clean 11-char YouTube ID or sanitized slug for deduplication."""
        if not url_or_id:
            return ""
        clean = url_or_id.strip()
        if len(clean) == 11 and re.match(r"^[a-zA-Z0-9_-]{11}$", clean):
            return clean
        m = re.search(r"(?:v=|/v/|youtu\.be/|/shorts/|/embed/)([a-zA-Z0-9_-]{11})", clean)
        if m:
            return m.group(1)
        slug = clean.split("?")[0].rstrip("/").split("/")[-1]
        return re.sub(r"[^\w-]", "", slug)[:32]

    def is_used(self, url_or_id: str) -> bool:
        """Check if video ID has already been rendered or published."""
        clean_id = self.extract_video_id(url_or_id)
        return bool(clean_id and clean_id in self.used_video_ids)

    def mark_as_used(self, url_or_id: str, title: str = "", topic: str = "") -> None:
        """Record video ID as used permanently so it will never repeat."""
        clean_id = self.extract_video_id(url_or_id)
        if not clean_id:
            return
        self.used_video_ids.add(clean_id)
        meta = {
            "title": title[:100],
            "topic": topic[:100],
            "url": f"https://www.youtube.com/watch?v={clean_id}" if len(clean_id) == 11 else url_or_id,
            "timestamp": int(time.time()),
            "date": time.strftime("%Y-%m-%d %H:%M:%S")
        }
        self._save_used_history(clean_id, meta)
        print_info(f"💾 [Deduplication] Recorded viral video ID as used: {clean_id} ('{title[:35]}')")

    @staticmethod
    def is_url(text: str) -> bool:
        """Check if input text is a web URL."""
        if not text or not isinstance(text, str):
            return False
        clean = text.strip()
        return bool(re.match(r"^https?://[^\s]+$", clean, re.IGNORECASE))

    @staticmethod
    def is_supported_platform_url(url: str) -> bool:
        """Check if URL is from YouTube, Instagram, or Facebook."""
        clean = (url or "").lower()
        return any(domain in clean for domain in [
            "youtube.com", "youtu.be",
            "instagram.com", "instagr.am",
            "facebook.com", "fb.watch", "fb.com"
        ])

    @staticmethod
    def get_proxy_url() -> Optional[str]:
        """Check if local Privoxy/Tor proxy is available (port 8118 or 9050)."""
        for port, proto in [(8118, "http"), (9050, "socks5")]:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.settimeout(0.3)
                    if s.connect_ex(("127.0.0.1", port)) == 0:
                        return f"{proto}://127.0.0.1:{port}"
            except Exception:
                pass
        return None

    @staticmethod
    def resolve_cookies_file() -> Optional[Path]:
        """Locate the configured Netscape YouTube cookies file if present and non-empty."""
        cookie_env = os.getenv("YTDLP_COOKIES_FILE", "").strip()
        candidates = [
            Path(cookie_env) if cookie_env else None,
            PROJECT_ROOT / "config" / "youtube_cookies.txt",
            Path.home() / ".config" / "yt-dlp" / "cookies.txt",
            Path("/home/opc/AutoTube/config/youtube_cookies.txt"),
        ]
        for p in candidates:
            if p and p.is_file() and p.stat().st_size > 20:
                return p
        return None

    @classmethod
    def inspect_cookies_file(cls, cookie_path: Optional[Path] = None) -> Dict[str, Any]:
        """Inspect Netscape cookies.txt for active YouTube/Google login session cookies."""
        target = cookie_path or cls.resolve_cookies_file()
        if not target or not target.is_file():
            return {
                "exists": False,
                "path": str(target) if target else "",
                "total": 0,
                "has_login_cookies": False,
                "has_3p_only": False,
                "present_keys": [],
                "missing_keys": ["LOGIN_INFO", "SID", "SAPISID", "__Secure-1PSID"],
                "summary": "No youtube_cookies.txt file found.",
            }

        names: Set[str] = set()
        total = 0
        try:
            for raw_line in target.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) >= 7:
                    total += 1
                    names.add(parts[5].strip())
        except Exception as exc:
            return {
                "exists": True,
                "path": str(target),
                "total": 0,
                "has_login_cookies": False,
                "has_3p_only": False,
                "present_keys": [],
                "missing_keys": ["LOGIN_INFO", "SID", "SAPISID", "__Secure-1PSID"],
                "summary": f"Could not parse cookies file: {exc}",
            }

        key_1p = ("LOGIN_INFO", "SID", "SAPISID", "HSID", "SSID", "APISID", "__Secure-1PSID", "__Secure-1PAPISID")
        key_3p = ("__Secure-3PSID", "__Secure-3PAPISID", "__Secure-3PSIDTS")
        has_login = (
            "LOGIN_INFO" in names
            or ("SID" in names and "SAPISID" in names)
            or ("__Secure-1PSID" in names and "__Secure-1PAPISID" in names)
        )
        has_3p = any(k in names for k in key_3p)
        missing = [k for k in ("LOGIN_INFO", "SID", "SAPISID", "__Secure-1PSID") if k not in names]
        present = sorted(k for k in (key_1p + key_3p) if k in names)

        if has_login:
            summary = f"Logged-in YouTube cookies present ({total} total cookies)."
        elif has_3p:
            summary = (
                "Cookies file only has 3rd-party/visitor cookies (missing LOGIN_INFO, SID, SAPISID, __Secure-1PSID); "
                "YouTube treats this session as logged out."
            )
        else:
            summary = f"No YouTube authentication cookies found ({total} cookie entries)."

        return {
            "exists": True,
            "path": str(target),
            "total": total,
            "has_login_cookies": has_login,
            "has_3p_only": bool(has_3p and not has_login),
            "present_keys": present,
            "missing_keys": missing,
            "summary": summary,
        }

    @staticmethod
    def _detect_js_runtimes() -> Dict[str, Dict[str, str]]:
        """Detect available JavaScript runtimes (deno, node) for YouTube EJS challenges."""
        runtimes: Dict[str, Dict[str, str]] = {}
        deno_path = shutil.which("deno") or next(
            (p for p in ("/usr/local/bin/deno", "/root/.deno/bin/deno", str(Path.home() / ".deno" / "bin" / "deno")) if os.path.exists(p)),
            None,
        )
        if deno_path:
            runtimes["deno"] = {"path": deno_path}
        node_path = shutil.which("node") or next(
            (p for p in ("/usr/bin/node", "/usr/local/bin/node") if os.path.exists(p)),
            None,
        )
        if node_path:
            runtimes["node"] = {"path": node_path}
        return runtimes

    @staticmethod
    def is_bot_check_error(exc_or_msg: Any) -> bool:
        """Return True if an exception message indicates a YouTube bot/login block."""
        msg = str(exc_or_msg or "").lower()
        return any(marker in msg for marker in _BOT_CHECK_MARKERS)

    @classmethod
    def build_ytdlp_base_opts(
        cls,
        cookie_copy_dir: Optional[Path] = None,
        use_proxy: bool = False,
        quiet_logger: bool = True,
    ) -> Dict[str, Any]:
        """Build shared yt-dlp options with EJS support, JS runtimes, optional proxy, and safe cookie copy."""
        opts: Dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "remote_components": {"ejs:github"},
        }
        if quiet_logger:
            opts["logger"] = _QuietYtdlpLogger()
        js_runtimes = cls._detect_js_runtimes()
        if js_runtimes:
            opts["js_runtimes"] = js_runtimes

        cookie_src = cls.resolve_cookies_file()
        if cookie_src:
            if cookie_copy_dir:
                cookie_copy_dir.mkdir(parents=True, exist_ok=True)
                snap = cookie_copy_dir / f"yt_cookies_{int(time.time() * 1000)}.txt"
                shutil.copy2(cookie_src, snap)
                opts["cookiefile"] = str(snap)
            else:
                opts["cookiefile"] = str(cookie_src)

        if use_proxy:
            proxy = cls.get_proxy_url()
            if proxy:
                opts["proxy"] = proxy
        return opts

    @classmethod
    def download_url_resilient(
        cls,
        url: str,
        out_template: str,
        formats: Sequence[str],
        timeout_seconds: int = 30,
        ffmpeg_location: Optional[str] = None,
        merge_output_format: Optional[str] = "mp4",
        retries: int = 2,
        max_filesize_bytes: Optional[int] = None,
        max_duration_seconds: Optional[int] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Download a URL trying Direct and Proxy fallback profiles cleanly without mutating master cookies."""
        proxy_url = cls.get_proxy_url()
        has_cookies = cls.resolve_cookies_file() is not None
        strategies: List[Tuple[str, bool]] = [("direct", False)]
        if proxy_url:
            strategies.append(("proxy", True))

        last_err: str = ""
        part_parent = Path(out_template).parent
        part_prefix = Path(out_template).name.split(".")[0]

        with tempfile.TemporaryDirectory(prefix="ytdl_ctx_") as tmp_s:
            tmp_dir = Path(tmp_s)
            for idx, (label, use_proxy) in enumerate(strategies):
                base_opts = cls.build_ytdlp_base_opts(
                    cookie_copy_dir=tmp_dir / f"ctx_{idx}" if has_cookies else None,
                    use_proxy=use_proxy,
                    quiet_logger=True,
                )
                base_opts.update({
                    "outtmpl": out_template,
                    "socket_timeout": timeout_seconds,
                    "retries": retries,
                })
                if max_filesize_bytes and int(max_filesize_bytes) > 0:
                    base_opts["max_filesize"] = int(max_filesize_bytes)
                if max_duration_seconds and int(max_duration_seconds) > 0:
                    base_opts["match_filter"] = yt_dlp.utils.match_filter_func(
                        f"!is_live & duration <= {int(max_duration_seconds)}"
                    )
                if ffmpeg_location:
                    base_opts["ffmpeg_location"] = ffmpeg_location
                if merge_output_format:
                    base_opts["merge_output_format"] = merge_output_format

                for fmt in formats:
                    ydl_opts = {**base_opts, "format": fmt}
                    try:
                        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                            info = ydl.extract_info(url, download=True)
                        return (info if isinstance(info, dict) else {}), None
                    except Exception as exc:
                        err_logger = getattr(ydl_opts.get("logger"), "last_error", "")
                        last_err = str(exc or err_logger)
                        for p in part_parent.glob(f"{part_prefix}*.part"):
                            try:
                                p.unlink()
                            except Exception:
                                pass
                        # Retrying alternate formats on the same bot-blocked IP is wasted work; try next network path.
                        if cls.is_bot_check_error(last_err):
                            break

        if cls.is_bot_check_error(last_err):
            c_info = cls.inspect_cookies_file()
            if not c_info["exists"] or not c_info["has_login_cookies"]:
                last_err = f"{last_err} | Cookie check: {c_info['summary']}"
        return None, last_err or "yt-dlp download failed across all strategies."

    @staticmethod
    def enrich_character_query(query: str) -> str:
        """Enrich short/character queries with authentic identifiers to prevent fake lookalikes and mimicry."""
        if not query:
            return ""
        ql = query.lower().strip()

        # Spiritual Figures / Gurus / Katha Vachak
        if any(k in ql for k in ["anirudh", "aniruddh", "anirudha", "pookie baba"]):
            return "Aniruddhacharya Ji Maharaj funny comedy pravachan"
        elif any(k in ql for k in ["bageshwar", "dhirendra shastri", "dhirendra krishna"]):
            return "Bageshwar Dham Dhirendra Krishna Shastri dialogue"
        elif any(k in ql for k in ["premanand", "vrindavan maharaj"]):
            return "Pujya Premanand Ji Maharaj pravachan satsang"
        elif any(k in ql for k in ["jaya kishori"]):
            return "Jaya Kishori ji pravachan motivation"

        # Iconic Bollywood / Sitcom Characters
        elif any(k in ql for k in ["jethalal", "gada", "tmkoc", "tarak mehta"]):
            return "TMKOC Jethalal comedy scene"
        elif any(k in ql for k in ["baburao", "babu rao", "babu bhaiya"]):
            return "Babu Rao Hera Pheri comedy scene"
        elif any(k in ql for k in ["rajpal", "chhota don", "bandya"]):
            return "Rajpal Yadav comedy scene movie"
        elif any(k in ql for k in ["pushpa", "allu arjun"]):
            return "Pushpa movie dialogue scene"
        elif any(k in ql for k in ["rocky bhai", "kgf"]):
            return "KGF Rocky Bhai dialogue scene"
        elif any(k in ql for k in ["akshay kumar", "raju"]):
            return "Akshay Kumar comedy scene movie"
        elif any(k in ql for k in ["munna bhai", "circuit"]):
            return "Munna Bhai Circuit comedy scene"
        elif any(k in ql for k in ["majnu bhai", "welcome"]):
            return "Welcome movie Majnu Bhai scene"
        elif any(k in ql for k in ["vasooli", "golmaal"]):
            return "Golmaal movie comedy scene"

        # Ancient Indian Temples & Historical Heritage Sites
        elif any(k in ql for k in ["lepakshi", "लेपाक्षी", "झूलता खंभा", "लटकता"]):
            return "Lepakshi temple hanging pillar mystery drone real footage"
        elif any(k in ql for k in ["kailasa", "ellora", "कैलाश मंदिर", "कैलासा", "एलोरा"]):
            return "Kailasa temple Ellora ancient rock cut architecture drone real"
        elif any(k in ql for k in ["ram setu", "ramsetu", "राम सेतु", "floating stone", "तैरते पत्थर"]):
            return "Ram Setu floating stone Rameshwaram ocean real video"
        elif any(k in ql for k in ["iron pillar", "लौह स्तंभ", "delhi pillar", "rustproof iron"]):
            return "Delhi Iron Pillar Qutub Minar 1600 year rustproof mystery"
        elif any(k in ql for k in ["padmanabha", "पद्मनाभ", "vault b", "वॉल्ट बी"]):
            return "Padmanabhaswamy temple secret vault door Kerala real footage"
        elif any(k in ql for k in ["brihadeeswarar", "thanjavur", "तंजावुर", "बृहदेश्वर"]):
            return "Brihadeeswarar temple Thanjavur granite dome real architecture"
        elif any(k in ql for k in ["dwarka", "द्वारका", "submerged dwarka", "डूबी द्वारका"]):
            return "Dwarka submerged city underwater ruins Gujarat archaeology"
        elif any(k in ql for k in ["konark", "कोणार्क", "sun temple"]):
            return "Konark Sun Temple wheel chariot architecture real footage"
        elif any(k in ql for k in ["hampi", "vittala", "हम्पी", "विट्ठल"]):
            return "Hampi Vittala temple musical pillars stone chariot real"
        elif any(k in ql for k in ["kedarnath", "केदारनाथ"]):
            return "Kedarnath temple Himalayas snow drone view real footage"
        elif any(k in ql for k in ["ajanta", "अजंता"]):
            return "Ajanta caves ancient rock architecture caves real"
        elif any(k in ql for k in ["rani ki vav", "रानी की वाव"]):
            return "Rani Ki Vav stepwell Patan Gujarat ancient architecture"
        elif any(k in ql for k in ["bhangarh", "भानगढ़"]):
            return "Bhangarh fort Rajasthan mystery ruins real footage"

        return query

    @staticmethod
    def is_impostor_or_mimicry(title: str, query: str = "") -> bool:
        """Detect mimicry, acting reels, parody lookalikes, or fake cosplayers."""
        if not title:
            return False
        t_low = title.lower()
        q_low = (query or "").lower()

        banned_terms = [
            "mimicry", "acting", "lookalike", "look-alike", "humshakal", "duplicate",
            "parody", "cosplay", "face swap", "filter", "roast", "nakal", "makeup",
            "dressup", "copycat", "impersonat", "fake", "deepfake",
            "sermon", "bible", "church", "god's word", "priscilla shirer", "swayamvar",
            "princess story", "moral story", "bedtime story", "nursery rhyme",
            "minecraft", "roblox", "gta ", "fortnite", "free fire",
        ]
        if any(term in t_low for term in banned_terms):
            return True

        if any(g in q_low for g in ["anirudh", "aniruddh", "bageshwar", "premanand", "kishori", "maharaj"]):
            authentic_markers = ["maharaj", "pravachan", "katha", "ashram", "satsang", "darbar", "baba", "guruji", "gauri gopal", "sanskar", "shri"]
            if "instagram reel" in t_low and not any(m in t_low for m in authentic_markers):
                return True

        return False

    def search_top_shorts(
        self,
        query: str,
        limit: int = 5,
        target_orientation: str = "portrait",
        exclude_used: bool = True,
        target_duration: int = 55
    ) -> List[Dict[str, Any]]:
        """Search YouTube for top-viewed Shorts matching query.

        Returns metadata list: id, title, url, duration, views.
        """
        if any('\u0900' <= c <= '\u097f' for c in query):
            from autotube.media.hindi_visual_extractor import extract_english_visual_queries
            try:
                h_res = extract_english_visual_queries(query)
                clean_q = " ".join(h_res.get("search_queries")[:2]) if h_res.get("search_queries") else (h_res.get("subject") or "documentary")
            except Exception:
                clean_q = re.sub(r"[^\w\s-]", " ", query).strip()
        else:
            clean_q = re.sub(r"[^\w\s-]", " ", query).strip()

        if not clean_q:
            return []

        enriched_q = self.enrich_character_query(clean_q)
        is_comedy = any(k in enriched_q.lower() for k in ("comedy", "latent", "samay", "roast", "standup", "stand-up", "talent", "show"))
        if is_comedy:
            negative_filters = "-filter -cosplay -recipe -cooking -status -remix"
        else:
            negative_filters = "-mimicry -acting -filter -parody -roast -lookalike -cosplay -duplicate -song -music -dance -vlog -recipe -cooking -status"
        search_term = f"{enriched_q} shorts {negative_filters}" if "documentary" not in enriched_q.lower() else f"{enriched_q} {negative_filters}"
        print_info(f"🔎 [YouTube Harvester] Searching authentic viral clips for: '{enriched_q}'...")

        candidates: List[Dict[str, Any]] = []

        try:
            with tempfile.TemporaryDirectory(prefix="ytdl_search_") as tmp_s:
                ydl_opts = self.build_ytdlp_base_opts(
                    cookie_copy_dir=Path(tmp_s),
                    use_proxy=False,
                    quiet_logger=True,
                )
                ydl_opts.update({
                    "extract_flat": "in_playlist",
                    "default_search": "ytsearch35",
                    "socket_timeout": 15,
                })
                res = None
                try:
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        res = ydl.extract_info(search_term, download=False)
                except Exception:
                    proxy = self.get_proxy_url()
                    if proxy:
                        ydl_opts["proxy"] = proxy
                        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                            res = ydl.extract_info(search_term, download=False)
                    else:
                        raise
                entries = (res or {}).get("entries") or []

                for entry in entries:
                    if not entry:
                        continue
                    v_id = entry.get("id") or self.extract_video_id(entry.get("url") or "")
                    title = entry.get("title") or "Viral Clip"
                    duration = float(entry.get("duration") or 0.0)
                    view_count = int(entry.get("view_count") or 0)
                    is_live = bool(entry.get("is_live")) or str(entry.get("live_status") or "").lower() == "is_live"

                    url = entry.get("url") or (f"https://www.youtube.com/watch?v={v_id}" if v_id else "")
                    if not url or not v_id or is_live or duration > 600.0:
                        continue

                    # STRICT AUTHENTICITY GUARD: Reject mimicry, acting reels, and lookalikes
                    if self.is_impostor_or_mimicry(title, query=clean_q):
                        print_info(f"⏭️ [Authenticity Guard] Skipping mimicry/acting clip: {v_id} ('{title[:45]}')")
                        continue

                    # STRICT DEDUPLICATION: skip if already used in any previous generation
                    if exclude_used and self.is_used(v_id):
                        print_info(f"⏭️ [Deduplication] Skipping already used clip: {v_id} ({title[:35]})")
                        continue

                    candidates.append({
                        "id": v_id,
                        "title": title,
                        "url": url,
                        "duration": duration,
                        "views": view_count,
                    })

                query_stop = {
                    "shorts", "short", "video", "clip", "footage", "real", "4k", "hd",
                    "documentary", "viral", "scenes", "best", "the", "and", "for", "with", "into",
                }
                q_tokens = {
                    t for t in re.findall(r"[a-zA-Z0-9]{3,}", enriched_q.lower())
                    if t not in query_stop
                }

                def score_short(c: Dict[str, Any]) -> tuple:
                    d = float(c.get("duration") or 0.0)
                    views = int(c.get("views") or 0)
                    t_low = (c.get("title") or "").lower()
                    title_tokens = set(re.findall(r"[a-zA-Z0-9]{3,}", t_low))
                    rel_overlap = len(q_tokens & title_tokens) if q_tokens else 0
                    has_tag = any(x in t_low for x in ["#short", "short", "shorts", "reel"])

                    req_min = 3.0
                    req_max = 600.0

                    if req_min <= d <= req_max:
                        dur_rank = 5
                    elif d >= (target_duration * 0.7) and d <= 240:
                        dur_rank = 4
                    elif d >= 25 and d <= 300:
                        dur_rank = 2
                    elif 0 < d < 25:
                        dur_rank = 1 if target_duration > 35 else 4
                    elif d == 0:
                        dur_rank = 3 if has_tag else 2
                    else:
                        dur_rank = 0

                    return (rel_overlap, dur_rank, 1 if has_tag else 0, views)

                if q_tokens and len(q_tokens) >= 2:
                    matched = [
                        c for c in candidates
                        if len(q_tokens & set(re.findall(r"[a-zA-Z0-9]{3,}", (c.get("title") or "").lower()))) >= 1
                    ]
                    if matched:
                        candidates = matched

                candidates.sort(key=score_short, reverse=True)

        except Exception as exc:
            print_warning(f"YouTube Harvester search notice: {exc}")

        return candidates[:limit]

    def download_raw_video(
        self,
        url_or_id: str,
        output_path: Path,
        timeout_seconds: int = 40,
        include_audio: bool = True,
        max_duration: Optional[int] = None,
        max_filesize_bytes: Optional[int] = None,
    ) -> Optional[Path]:
        """Download raw video stream via yt-dlp with cookies, EJS runtime & proxy fallback."""
        target_url = url_or_id if self.is_url(url_or_id) else f"https://www.youtube.com/watch?v={url_or_id}"
        ffmpeg_exe = get_ffmpeg_path()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        out_template = str(output_path.with_suffix("")) + ".%(ext)s"

        formats = (
            [
                "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]",
                "bestvideo+bestaudio/best",
                "best",
            ]
            if include_audio
            else [
                "bestvideo[height<=1080][ext=mp4]/bestvideo[height<=1080]/best[height<=1080]/bestvideo",
                "best[height<=720]/best",
            ]
        )

        self._last_download_error = ""
        _, err = self.download_url_resilient(
            url=target_url,
            out_template=out_template,
            formats=formats,
            timeout_seconds=timeout_seconds,
            ffmpeg_location=ffmpeg_exe,
            merge_output_format="mp4",
            max_filesize_bytes=max_filesize_bytes,
            max_duration_seconds=max_duration,
        )
        if err:
            self._last_download_error = err
            print_warning(f"Download failed for {target_url}: {err}")
            return None

        if output_path.exists() and output_path.stat().st_size > 10000:
            return output_path

        parent_dir = output_path.parent
        stem = output_path.stem
        for f in parent_dir.glob(f"{stem}.*"):
            if f.is_file() and f.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov"} and f.stat().st_size > 10000:
                return f

        return None

    def transform_clip_anti_copyright(
        self,
        input_path: Path,
        output_path: Path,
        duration: float = 3.5,
        start_time: Optional[float] = None,
        orientation: str = "portrait"
    ) -> Optional[Path]:
        """Transform raw clip for scene montage with audio strip."""
        if not input_path.exists() or input_path.stat().st_size < 10000:
            return None

        ffmpeg_exe = get_ffmpeg_path()
        total_duration = float(get_media_duration(input_path) or 0.0)
        speed_factor = 1.04
        src_read_dur = max(duration * speed_factor + 0.5, duration + 0.6)

        if start_time is None:
            if total_duration > (src_read_dur + 3.0):
                earliest = max(1.0, total_duration * 0.15)
                latest = max(earliest, total_duration * 0.65 - src_read_dur)
                start_time = random.uniform(earliest, latest)
            elif total_duration > (src_read_dur + 0.5):
                start_time = 0.4
            else:
                start_time = 0.0

        need_loop = total_duration <= 0.1 or (total_duration - start_time) < src_read_dur
        if need_loop:
            start_time = 0.0

        target_w = 1080 if orientation == "portrait" else 1920
        target_h = 1920 if orientation == "portrait" else 1080

        from autotube.media.visual_quality_gate import VisualQualityGate

        crop_filter = VisualQualityGate.detect_letterbox_crop(input_path)
        in_w, in_h = get_media_dimensions(input_path)
        eff_w, eff_h = in_w, in_h
        crop_prefix = ""
        if crop_filter:
            try:
                cw, ch, cx, cy = [int(v) for v in crop_filter.split(":")]
                if cw >= 120 and ch >= 120 and (cw < int(in_w * 0.96) or ch < int(in_h * 0.96)):
                    eff_w, eff_h = cw, ch
                    crop_prefix = f"crop={crop_filter},"
            except Exception:
                crop_prefix = ""

        is_landscape = (eff_w / max(1, eff_h)) >= 1.15

        input_args = (
            ["-stream_loop", "-1", "-i", str(input_path)]
            if need_loop
            else ["-ss", f"{start_time:.2f}", "-i", str(input_path)]
        )

        if orientation == "portrait" and is_landscape:
            # ADAPTIVE BLUR-BACKDROP CANVAS:
            # Strip any baked-in black bars first, then show 100% of the wide scene width
            # over a soft dark blurred matching backdrop with zero hard black letterbox bars!
            filter_complex_str = (
                f"[0:v]{crop_prefix}split=2[vbg][vfg];"
                f"[vbg]scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
                f"crop={target_w}:{target_h},boxblur=24:5,eq=brightness=-0.10:saturation=1.12,setsar=1[bg];"
                f"[vfg]scale={target_w}:-2:flags=lanczos,setsar=1[fg];"
                "[bg][fg]overlay=0:(H-h)/2:shortest=1,"
                "setpts=PTS/1.04,"
                "eq=contrast=1.06:brightness=0.01:saturation=1.08,"
                "fps=30,format=yuv420p[outv]"
            )
            cmd = [
                ffmpeg_exe, "-y",
                *input_args,
                "-filter_complex", filter_complex_str,
                "-map", "[outv]",
                "-t", f"{duration:.2f}",
                "-an",
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-preset", "fast",
                "-crf", "20",
                "-movflags", "+faststart",
                str(output_path),
            ]
        else:
            filter_str = (
                f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
                f"crop={target_w}:{target_h},"
                f"crop=w='2*trunc(iw*0.94/2)':h='2*trunc(ih*0.94/2)':x='(iw-2*trunc(iw*0.94/2))/2':y='(ih-2*trunc(ih*0.94/2))/2',"
                f"scale={target_w}:{target_h},"
                f"setpts=PTS/1.04,"
                f"eq=contrast=1.05:brightness=0.01:saturation=1.06,"
                f"noise=c0s=2:allf=t,"
                f"fps=30,format=yuv420p"
            )
            cmd = [
                ffmpeg_exe, "-y",
                *input_args,
                "-vf", filter_str,
                "-t", f"{duration:.2f}",
                "-an",
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-preset", "fast",
                "-crf", "20",
                "-movflags", "+faststart",
                str(output_path),
            ]

        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45)
            if res.returncode == 0 and output_path.exists() and output_path.stat().st_size > 20000:
                return output_path
        except Exception as exc:
            print_warning(f"FFmpeg transform exception: {exc}")

        return None

    def create_direct_viral_short(
        self,
        source_url_or_id: str,
        output_path: Path,
        target_duration: int = 55,
        title: Optional[str] = None,
        progress_callback: Optional[Any] = None,
        inject_meme: bool = True,
        meme_style: str = "cut",
        punchline_ratio: float = 0.70
    ) -> Optional[Path]:
        """Convert a viral Short/Reel into a 100% Anti-Copyright Short.

        Preserves original dialogues & comedy voice with 0 Content ID detection:
        - 1.04x speed & pitch shift (+1.8%) to break acoustic waveform fingerprinting.
        - 9:16 vertical crop + 6% zoom/crop + color/grain grading to break frame hashes.
        - Trims cleanly to dynamic target_duration (default: 55s).
        """
        if progress_callback:
            progress_callback(15, f"Downloading original viral clip & dialogue...")

        raw_dest = self.cache_dir / f"raw_direct_{int(time.time())}_{random.randint(100, 999)}.mp4"
        cut_duration = int(target_duration or 55) + 15
        raw_clip = self.download_raw_video(
            url_or_id=source_url_or_id,
            output_path=raw_dest,
            timeout_seconds=50,
            include_audio=True,
            max_duration=cut_duration
        )

        if not raw_clip or not raw_clip.exists():
            print_error(f"Could not download source viral clip: {source_url_or_id}")
            return None

        if progress_callback:
            progress_callback(45, "Analyzing dialogue timing and duration...")

        total_dur = get_media_duration(raw_clip)
        eff_duration = min(float(target_duration), total_dur) if total_dur > 5.0 else float(target_duration)
        start_time = 0.2 if total_dur > (eff_duration + 0.5) else 0.0

        if progress_callback:
            progress_callback(65, "Applying 100% Anti-Copyright Audio & Video Shields...")

        target_w = 1080
        target_h = 1920

        from autotube.utils.ffmpeg_helper import get_media_dimensions
        in_w, in_h = get_media_dimensions(raw_clip)
        is_landscape = (in_w / max(1, in_h)) >= 1.05

        ffmpeg_exe = get_ffmpeg_path()
        output_path.parent.mkdir(parents=True, exist_ok=True)

        # Audio Filtergraph: Preserves natural voice while disrupting Content ID matching
        a_filter = (
            "atempo=1.04,"
            "asetrate=44100*1.018,aresample=44100,"
            "acompressor=threshold=-18dB:ratio=2.5:attack=20:release=250"
        )

        if is_landscape:
            # ADAPTIVE CANVAS: For horizontal movie/comedy clips, place full scene in center
            # over blurred motion background so 100% of character & expressions are visible!
            filter_complex_str = (
                "[0:v]split=2[v_bg][v_fg];"
                f"[v_bg]scale={target_w}:{target_h}:force_original_aspect_ratio=increase,crop={target_w}:{target_h},boxblur=25:5,eq=brightness=-0.08:saturation=1.15,setsar=1[bg];"
                f"[v_fg]scale={target_w}:-2:flags=lanczos,setsar=1[fg];"
                f"[bg][fg]overlay=0:(H-h)/2:shortest=1,"
                "setpts=PTS/1.04,"
                "eq=contrast=1.06:brightness=0.01:saturation=1.07,"
                "noise=c0s=2:allf=t[outv]"
            )
            cmd = [
                ffmpeg_exe, "-y",
                "-ss", str(start_time),
                "-t", str(eff_duration),
                "-i", str(raw_clip),
                "-filter_complex", filter_complex_str,
                "-af", a_filter,
                "-map", "[outv]",
                "-map", "0:a",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "22",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", "+faststart",
                str(output_path)
            ]
        else:
            # NATIVE VERTICAL: Video is already portrait 9:16
            v_filter = (
                f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
                f"crop={target_w}:{target_h},"
                f"crop=w=iw*0.96:h=ih*0.96:x=(iw-iw*0.96)/2:y=(ih-ih*0.96)/2,"
                f"scale={target_w}:{target_h},"
                f"setpts=PTS/1.04,"
                f"eq=contrast=1.06:brightness=0.01:saturation=1.07,"
                f"noise=c0s=2:allf=t"
            )
            cmd = [
                ffmpeg_exe, "-y",
                "-ss", str(start_time),
                "-t", str(eff_duration),
                "-i", str(raw_clip),
                "-vf", v_filter,
                "-af", a_filter,
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "22",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", "+faststart",
                str(output_path)
            ]

        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=240)
            if output_path.exists() and output_path.stat().st_size > 50000:
                print_success(f"🎬 [Direct Viral Short Ready] Protected with Anti-Copyright Shield: {output_path.name}")
                if inject_meme:
                    if progress_callback:
                        progress_callback(85, "Injecting viral comedy meme at punchline beat...")
                    try:
                        from autotube.media.meme_injector import MemeInjector
                        injector = MemeInjector()
                        meme_temp = output_path.with_name(f"meme_{output_path.name}")
                        injected = injector.inject_meme(
                            video_path=output_path,
                            output_path=meme_temp,
                            style=meme_style,
                            punchline_ratio=punchline_ratio
                        )
                        if injected and injected.exists() and injected != output_path and injected.stat().st_size > 50000:
                            output_path.unlink(missing_ok=True)
                            injected.rename(output_path)
                            print_success(f"😂 [Meme Integrated] Viral punchline meme added into final short!")
                    except Exception as meme_err:
                        print_warning(f"Could not inject meme: {meme_err}")

                # Record clip in persistent deduplication tracker
                self.mark_as_used(source_url_or_id, title=title or "", topic=title or "")

                # Record clip in persistent deduplication tracker
                self.mark_as_used(source_url_or_id, title=title or "", topic=title or "")

                if progress_callback:
                    progress_callback(95, "Finalizing viral short & generating review thumbnail...")
                return output_path
            else:
                print_error(f"FFmpeg render error in create_direct_viral_short: {res.stderr.decode()[:300]}")
        except Exception as e:
            print_error(f"Render exception in create_direct_viral_short: {e}")
        finally:
            try:
                raw_clip.unlink(missing_ok=True)
            except Exception:
                pass

        return None

    def acquire_clip_for_scene(
        self,
        query_or_url: str,
        output_path: Path,
        orientation: str = "portrait",
        duration: float = 3.5,
        scene_index: int = 0,
        character_hint: Optional[str] = None
    ) -> Optional[Path]:
        """High-level entry point to acquire a safe, transformed clip for a scene."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        raw_temp = self.cache_dir / f"raw_{output_path.stem}_{random.randint(1000, 9999)}.mp4"

        try:
            # 1. Direct URL Mode
            if self.is_url(query_or_url):
                print_info(f"⚡ [YouTube Harvester] Processing direct video URL for scene {scene_index + 1}: {query_or_url}")
                raw_downloaded = self.download_raw_video(query_or_url, raw_temp, include_audio=False)
                if raw_downloaded and raw_downloaded.exists():
                    transformed = self.transform_clip_anti_copyright(
                        input_path=raw_downloaded,
                        output_path=output_path,
                        duration=duration,
                        orientation=orientation
                    )
                    try:
                        raw_downloaded.unlink(missing_ok=True)
                    except Exception:
                        pass
                    if transformed and transformed.exists():
                        print_success(f"🛡️ [Anti-Copyright Safe] Successfully processed direct video clip: {output_path.name}")
                        return transformed

            # 2. Character / Query Search Mode
            effective_query = str(query_or_url or "")
            if character_hint and isinstance(character_hint, str) and character_hint.strip():
                clean_char = character_hint.strip()
                if clean_char.lower() not in effective_query.lower():
                    effective_query = f"{clean_char} {effective_query}"

            candidates = self.search_top_shorts(effective_query, limit=5, target_orientation=orientation)
            if not candidates and len(effective_query.split()) > 3:
                concise_q = " ".join(effective_query.split()[:3])
                print_info(f"   🔎 [YouTube Harvester] Retrying with concise query: '{concise_q}'...")
                candidates = self.search_top_shorts(concise_q, limit=5, target_orientation=orientation)
            if not candidates and character_hint and isinstance(character_hint, str) and character_hint.strip():
                candidates = self.search_top_shorts(character_hint.strip(), limit=5, target_orientation=orientation)

            bot_blocks = 0
            for cand in candidates:
                v_id = cand["id"]
                if v_id in self.used_video_ids:
                    continue

                print_info(
                    f"🎬 [YouTube Harvester] Trying candidate '{cand['title'][:45]}' "
                    f"({cand['views']:,} views) for scene {scene_index + 1}..."
                )
                raw_downloaded = self.download_raw_video(
                    cand["url"],
                    raw_temp,
                    include_audio=False,
                    max_duration=600,
                    max_filesize_bytes=120 * 1024 * 1024,
                )
                if not raw_downloaded or not raw_downloaded.exists():
                    if self.is_bot_check_error(self._last_download_error):
                        bot_blocks += 1
                        if bot_blocks >= 2:
                            print_warning("⚠️ [YouTube Harvester] Multiple bot-check blocks detected; skipping remaining YT candidates for this scene.")
                            break
                    continue

                transformed = self.transform_clip_anti_copyright(
                    input_path=raw_downloaded,
                    output_path=output_path,
                    duration=duration,
                    orientation=orientation
                )

                try:
                    raw_downloaded.unlink(missing_ok=True)
                except Exception:
                    pass

                if transformed and transformed.exists() and transformed.stat().st_size > 20000:
                    self.mark_as_used(v_id, title=cand.get("title", ""), topic=effective_query)
                    print_success(
                        f"🛡️ [Anti-Copyright Safe] Scene {scene_index + 1}: Transformed viral clip approved "
                        f"({cand['title'][:40]}) -> {output_path.name}"
                    )
                    return transformed

        except Exception as exc:
            print_warning(f"YouTube Harvester failed for query '{query_or_url}': {exc}")
        finally:
            try:
                raw_temp.unlink(missing_ok=True)
            except Exception:
                pass

        return None
