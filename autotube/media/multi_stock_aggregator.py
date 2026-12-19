"""Multi-Source Stock Video Aggregator & AI Semantic Ranker.

Searches across Mixkit, Coverr, Pexels, and Pixabay simultaneously.
Uses Gemini AI to generate cinematic visual search queries, apply negative content filters,
and semantically score candidate video clips to pick the single best matching clip for each scene.
Guarantees 100% visual coverage with graceful fallback to Archival Proofs & Photorealistic AI Visuals.
"""

import os
import re
import json
import time
import hashlib
import random
import threading
import requests
from pathlib import Path
from typing import Dict, List, Any, Optional, Set
from concurrent.futures import ThreadPoolExecutor, as_completed

from autotube.config import PROJECT_ROOT, get_config
from autotube.utils.console import print_info, print_success, print_warning, print_error
from autotube.utils.file_utils import sanitize_filename
from autotube.media.pexels_video import PexelsVideoFetcher
from autotube.media.ai_visuals import VisualGenerator
from autotube.media.nasa_media import NasaMediaFetcher
from autotube.media.visual_quality_gate import VisualQualityGate

# Keep visual planning/ranking bounded. A network/API stall must never block a render.
GEMINI_HTTP_TIMEOUT_MS = 15_000

# Cache directory for multi-stock downloads
STOCK_CACHE_DIR = PROJECT_ROOT / "assets" / "stock_cache"
USED_STOCK_HISTORY = PROJECT_ROOT / "config" / "used_stock_history.json"
MAX_REUSE_HISTORY = 5000

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
}

CANDIDATE_GEMINI_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.5-flash-lite",
    "gemini-flash-latest",
    "gemini-3.5-flash",
    "gemma-4-26b-a4b-it",
    "gemini-3-flash-preview",
]
_QUOTA_COOLDOWN_LOCK = threading.Lock()
_MODEL_QUOTA_COOLDOWN_UNTIL: Dict[str, float] = {}
_QUOTA_COOLDOWN_SECONDS = 120

# Blacklisted stock IDs (e.g. 95% pitch-black empty void or defective footage)
BLACKLISTED_STOCK_IDS = {
    "mixkit_14179",  # 95% pitch-black empty void, black hole is virtually invisible
}

# Misleading metaphor / clickbait adjectives that divert search from physical core subjects to horror/toys
MISLEADING_METAPHOR_ADJECTIVES = {
    "ghostly", "spooky", "haunted", "magic", "magical", "secret", "mysterious",
    "deadly", "incredible", "shocking", "impossible", "chilling", "bizarre",
    "weird", "unsolved", "creepy", "unbelievable", "forbidden", "horrifying"
}


class MultiStockAggregator:
    """Aggregates videos from Mixkit, Coverr, Pexels, and Pixabay with AI semantic selection."""

    def __init__(self):
        self.cfg = get_config()
        self.pexels_fetcher = PexelsVideoFetcher()
        self.nasa_fetcher = NasaMediaFetcher()
        self.ai_visuals = VisualGenerator()
        self.visual_quality_gate = VisualQualityGate()
        STOCK_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        USED_STOCK_HISTORY.parent.mkdir(parents=True, exist_ok=True)

        self.session_used_ids: Set[str] = set()
        self.persistent_used_ids: Set[str] = self._load_used_ids()
        self.persistent_used_hashes: Set[str] = self._load_used_hashes()
        self._gemini_client = None
        self._evict_old_stock_cache()

    def _evict_old_stock_cache(self, max_size_mb: float = 1500.0) -> None:
        """Evict oldest stock cache files if directory exceeds max_size_mb to protect disk space."""
        try:
            if not STOCK_CACHE_DIR.exists():
                return
            files = [f for f in STOCK_CACHE_DIR.glob("*") if f.is_file()]
            total_size_mb = sum(f.stat().st_size for f in files) / (1024 * 1024)
            if total_size_mb <= max_size_mb:
                return

            print_info(f"🧹 Stock cache is {total_size_mb:.1f} MB (exceeds {max_size_mb} MB). Auto-evicting oldest clips...")
            files.sort(key=lambda f: f.stat().st_mtime)
            deleted_mb = 0.0
            for f in files:
                try:
                    sz_mb = f.stat().st_size / (1024 * 1024)
                    f.unlink()
                    deleted_mb += sz_mb
                    if (total_size_mb - deleted_mb) < (max_size_mb * 0.75):
                        break
                except Exception:
                    pass
            print_success(f"🧹 Auto-evicted {deleted_mb:.1f} MB from stock cache. Remaining: {total_size_mb - deleted_mb:.1f} MB.")
        except Exception as e:
            print_warning(f"Could not auto-evict stock cache: {e}")


    @property
    def pexels(self) -> PexelsVideoFetcher:
        return getattr(self, "pexels_fetcher", None) or PexelsVideoFetcher()

    @pexels.setter
    def pexels(self, val: Any):
        self.pexels_fetcher = val

    def _load_used_ids(self) -> Set[str]:
        try:
            if USED_STOCK_HISTORY.exists():
                with open(USED_STOCK_HISTORY, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return set(data.get("used_ids", [])[-MAX_REUSE_HISTORY:])
        except Exception:
            pass
        return set()

    def _load_used_hashes(self) -> Set[str]:
        try:
            if USED_STOCK_HISTORY.exists():
                with open(USED_STOCK_HISTORY, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return set(data.get("used_hashes", [])[-MAX_REUSE_HISTORY:])
        except Exception:
            pass
        return set()

    @staticmethod
    def _asset_sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _record_used_id(self, media_id: str, asset_path: Optional[Path] = None) -> None:
        str_id = str(media_id)
        self.session_used_ids.add(str_id)
        self.persistent_used_ids.add(str_id)
        asset_hash = None
        if asset_path and asset_path.exists():
            try:
                asset_hash = self._asset_sha256(asset_path)
                self.persistent_used_hashes.add(asset_hash)
            except Exception as exc:
                print_warning(f"Could not fingerprint reused asset {asset_path.name}: {exc}")
        try:
            data: Dict[str, Any] = {"used_ids": [], "used_hashes": []}
            if USED_STOCK_HISTORY.exists():
                with open(USED_STOCK_HISTORY, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        data.update(loaded)
            existing_ids = [str(v) for v in data.get("used_ids", [])]
            if str_id not in existing_ids:
                existing_ids.append(str_id)
            existing_hashes = [str(v) for v in data.get("used_hashes", [])]
            if asset_hash and asset_hash not in existing_hashes:
                existing_hashes.append(asset_hash)
            with open(USED_STOCK_HISTORY, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        **data,
                        "used_ids": existing_ids[-MAX_REUSE_HISTORY:],
                        "used_hashes": existing_hashes[-MAX_REUSE_HISTORY:],
                    },
                    f,
                    indent=2,
                )
        except Exception as exc:
            print_warning(f"Could not persist media reuse history: {exc}")

    def _record_asset_fingerprint(self, path: Path, label: str = "external") -> bool:
        if not path.exists() or path.stat().st_size < 5000:
            return False
        try:
            asset_hash = self._asset_sha256(path)
        except Exception as exc:
            print_warning(f"Could not fingerprint {label} asset: {exc}")
            return False
        if asset_hash in self.persistent_used_hashes:
            return False
        self.persistent_used_hashes.add(asset_hash)
        try:
            data: Dict[str, Any] = {"used_ids": [], "used_hashes": []}
            if USED_STOCK_HISTORY.exists():
                with open(USED_STOCK_HISTORY, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        data.update(loaded)
            hashes = [str(v) for v in data.get("used_hashes", [])]
            if asset_hash not in hashes:
                hashes.append(asset_hash)
            with open(USED_STOCK_HISTORY, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        **data,
                        "used_ids": [str(v) for v in data.get("used_ids", [])][-MAX_REUSE_HISTORY:],
                        "used_hashes": hashes[-MAX_REUSE_HISTORY:],
                    },
                    f,
                    indent=2,
                )
            return True
        except Exception as exc:
            print_warning(f"Could not persist {label} asset fingerprint: {exc}")
            return True

    def _is_session_used(self, media_id: str) -> bool:
        return str(media_id) in self.session_used_ids

    def _is_persistent_used(self, media_id: str) -> bool:
        return str(media_id) in self.persistent_used_ids

    def _is_used(self, media_id: str) -> bool:
        """Reject media already used in this render or in recent completed renders."""
        session_used = getattr(self, "session_used_ids", set())
        persistent_used = getattr(self, "persistent_used_ids", set())
        return str(media_id) in session_used or str(media_id) in persistent_used

    def _is_asset_hash_used(self, path: Path) -> bool:
        if not path.exists():
            return False
        try:
            return self._asset_sha256(path) in self.persistent_used_hashes
        except Exception:
            return False

    def _get_gemini_client(self):
        if self._gemini_client is not None:
            return self._gemini_client
        api_key = os.getenv("GEMINI_API_KEY", "") or getattr(self.cfg, "gemini_api_key", "")
        if api_key:
            try:
                from google import genai
                from google.genai import types
                self._gemini_client = genai.Client(
                    api_key=api_key,
                    http_options=types.HttpOptions(
                        timeout=GEMINI_HTTP_TIMEOUT_MS,
                        retry_options=types.HttpRetryOptions(attempts=1),
                    ),
                )
            except Exception as e:
                print_warning(f"Could not init Gemini client in MultiStockAggregator: {e}")
        return self._gemini_client

    def _call_gemini_json(self, client: Any, prompt: str, role_label: str) -> Optional[Dict[str, Any]]:
        """Invoke Gemini text models in fallback order with 429 cooldown and fence stripping."""
        for model in CANDIDATE_GEMINI_MODELS:
            with _QUOTA_COOLDOWN_LOCK:
                if time.time() < _MODEL_QUOTA_COOLDOWN_UNTIL.get(model, 0.0):
                    continue
            try:
                print_info(
                    f"   🤖 {role_label}: trying {model} (timeout {GEMINI_HTTP_TIMEOUT_MS / 1000:.0f}s)..."
                )
                resp = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config={"response_mime_type": "application/json"},
                )
                if not resp or not getattr(resp, "text", None):
                    continue
                clean = resp.text.strip()
                if clean.startswith("```json"):
                    clean = clean[7:].split("```")[0].strip()
                elif clean.startswith("```"):
                    clean = clean[3:].split("```")[0].strip()
                parsed = json.loads(clean)
                if isinstance(parsed, dict):
                    return parsed
            except Exception as exc:
                err_low = str(exc).lower()
                if any(k in err_low for k in ("429", "resource_exhausted", "quota")):
                    with _QUOTA_COOLDOWN_LOCK:
                        _MODEL_QUOTA_COOLDOWN_UNTIL[model] = time.time() + _QUOTA_COOLDOWN_SECONDS
                continue
        return None

    # -------------------------------------------------------------
    # 1. AI VISUAL INTELLIGENCE LAYER (SCENE UNDERSTANDING & MULTI-QUERY)
    # -------------------------------------------------------------
    def plan_visual_scene(self, scene_text: str, title: str, idx: int = 0) -> Dict[str, Any]:
        """Perform deep narrative scene understanding using Gemini to extract subject, action, must-show visual elements, and multi-query search angles."""
        client = self._get_gemini_client()
        s_lower = scene_text.lower()
        t_lower = title.lower()

        # Heuristic intelligent baseline (fallback if Gemini API is unreachable)
        fallback_subject = "mysterious phenomenon"
        fallback_must_show = ["mysterious phenomenon", "cinematic suspense"]
        fallback_avoid = ["cartoon", "smiling", "modern office", "smartphone", "laptop", "talking head", "carving", "pumpkin", "face mask", "helmet", "blue sky", "daylight beach"]
        fallback_queries = ["cinematic dramatic mystery", "atmospheric suspense cinematic", "dark moody cinematic"]

        try:
            from autotube.media.hindi_visual_extractor import extract_english_visual_queries
            sem = extract_english_visual_queries(scene_text, topic=title, scene_idx=idx)
            if sem and sem.get("search_queries"):
                fallback_subject = sem.get("subject", fallback_subject)
                fallback_must_show = sem.get("must_show", fallback_must_show)
                fallback_avoid = sem.get("avoid", fallback_avoid)
                fallback_queries = sem.get("search_queries", fallback_queries)
        except Exception:
            pass

        # Story topic sets the genre, but the CURRENT SENTENCE owns the visual subject.
        # Never let a title such as "Black Hole Sound" force every scene to use the
        # same black-hole query; that was the root cause of repeated footage.
        scene_is_bh = any(k in s_lower for k in (
            "black hole", "blackhole", "event horizon", "accretion", "singularity", "spaghetti"
        ))
        scene_is_space = any(k in s_lower for k in (
            "space", "antariksh", "brahmand", "galaxy", "universe", "planet", "stars",
            "cosmos", "solar system", "grah", "dharati", "perseus", "nasa", "chandra"
        ))
        story_is_space = any(k in t_lower for k in (
            "black hole", "blackhole", "event horizon", "accretion", "singularity", "spaghetti",
            "space", "antariksh", "brahmand", "galaxy", "universe", "planet", "stars",
            "cosmos", "solar system"
        ))
        scene_is_earth_subject = any(k in s_lower for k in (
            "ocean", "samundar", "sea", "trench", "underwater", "abyss", "lake", "river", "waterfall", "झील", "नदी", "समुद्र", "सागर",
            "temple", "mandir", "मंदिर", "archaeol", "excavat", "khudai", "खुदाई", "avshesh", "अवशेष",
            "animal", "lion", "tiger", "snake", "serpent", "jungle", "forest", "tree", "plant", "human", "brain", "dimag"
        ))
        if scene_is_earth_subject and not (scene_is_bh or scene_is_space):
            story_is_space = False
        is_space_or_black_hole = scene_is_bh or scene_is_space or story_is_space

        scene_is_jupiter = any(k in s_lower for k in ("jupiter", "जुपिटर", "बृहस्पति", "great red spot", "gas giant")) or any(k in t_lower for k in ("jupiter", "जुपिटर", "बृहस्पति"))
        scene_is_saturn = any(k in s_lower for k in ("saturn", "शनि", "planetary rings")) or any(k in t_lower for k in ("saturn", "शनि"))
        scene_is_mars = any(k in s_lower for k in ("mars", "मंगल", "red planet"))
        scene_is_sun = any(k in s_lower for k in ("sun", "सूरज", "सूर्य", "solar flare"))
        scene_is_moon = any(k in s_lower for k in ("moon", "चांद", "चंद्रमा", "lunar"))

        if scene_is_bh:
            fallback_subject = "black hole cosmic singularity"
            fallback_must_show = ["black hole", "cosmic vortex", "deep space", "singularity"]
            fallback_avoid += ["generic galaxy", "earth daytime", "blue sky", "nature", "sunny", "phone", "office", "helmet", "face mask", "clouds"]
            fallback_queries = ["black hole", "black hole space", "cosmic vortex", "planet earth space"]
        elif scene_is_jupiter:
            fallback_subject = "planet Jupiter gas giant and turbulent atmosphere"
            fallback_must_show = ["Jupiter planet", "gas giant storm", "deep space", "cosmic atmosphere"]
            fallback_avoid += ["earth daytime", "people", "office", "city", "sunny beach", "blue sky", "green grass"]
            fallback_queries = ["jupiter planet space", "jupiter atmosphere storm", "jupiter great red spot", "gas giant space"]
        elif scene_is_saturn:
            fallback_subject = "planet Saturn and planetary rings"
            fallback_must_show = ["Saturn planet", "planetary rings", "deep space"]
            fallback_avoid += ["earth daytime", "people", "office", "city"]
            fallback_queries = ["saturn planet rings space", "saturn rings deep space", "saturn planet cosmos"]
        elif scene_is_mars:
            fallback_subject = "planet Mars red surface and craters"
            fallback_must_show = ["Mars red planet", "Martian landscape", "craters"]
            fallback_avoid += ["green trees", "ocean", "city", "people"]
            fallback_queries = ["mars planet red surface space", "planet mars space", "martian landscape surface"]
        elif scene_is_sun:
            fallback_subject = "Sun solar flare and glowing corona"
            fallback_must_show = ["Sun surface", "solar flares", "glowing corona"]
            fallback_avoid += ["earth daytime", "clouds", "people", "city"]
            fallback_queries = ["sun solar flare space", "sun surface solar corona", "sun glowing deep space"]
        elif scene_is_moon:
            fallback_subject = "Moon lunar surface and craters"
            fallback_must_show = ["Moon surface", "craters", "deep space"]
            fallback_avoid += ["earth city", "people", "trees", "blue sky"]
            fallback_queries = ["moon surface craters space", "moon in deep space", "lunar surface dark space"]
        elif any(k in s_lower for k in ("nasa", "chandra", "perseus", "galaxy cluster")):
            fallback_subject = "Perseus galaxy cluster pressure waves"
            fallback_must_show = ["Perseus galaxy cluster", "concentric pressure ripples", "hot intracluster gas"]
            fallback_avoid += ["generic galaxy", "earth daytime", "people", "office", "phone"]
            fallback_queries = ["Perseus cluster", "galaxy cluster", "space pressure waves"]
        elif any(k in s_lower for k in ("sound", "aawaz", "awaaz", "pressure wave", "pressure waves", "audio", "sunkar")):
            fallback_subject = "cosmic pressure waves in hot galaxy-cluster gas"
            fallback_must_show = ["pressure wave ripples", "hot cosmic gas", "black hole environment"]
            fallback_avoid += ["generic microphone", "concert", "human singer", "office", "phone"]
            fallback_queries = ["space sound waves", "cosmic pressure waves", "galaxy cluster gas"]
        elif any(k in s_lower for k in ("57 octaves", "octaves", "human ear", "hear", "frequency", "pitch")):
            fallback_subject = "extreme low-frequency cosmic sound visualization"
            fallback_must_show = ["frequency spectrum", "cosmic wave visualization", "deep space"]
            fallback_avoid += ["musician", "piano performance", "concert", "microphone", "office"]
            fallback_queries = ["sound frequency", "frequency spectrum", "cosmic waves"]
        elif is_space_or_black_hole:
            fallback_subject = "deep outer space and planets"
            fallback_must_show = ["deep space", "distant stars", "cosmic environment"]
            fallback_avoid += ["earth daytime", "city", "people", "beach", "clouds", "phone", "office"]
            fallback_queries = ["deep space galaxy", "deep space stars", "outer space cosmos"]
        is_pyramid_or_egypt = (not is_space_or_black_hole) and any(k in s_lower or k in t_lower for k in (
            "pyramid", "पिरामिड", "egypt", "मिस्र", "giza", "pharaoh", "sphinx", "khufu", "tutankhamun", "nefertiti"
        ))
        is_acoustic_resonance = any(k in s_lower or k in t_lower for k in (
            "resonance", "रेजोनेंस", "frequency", "आवृत्ति", "sound wave", "ध्वनि तरंग", "acoustic", "गूंज", "vibration", "कंपन"
        ))
        is_simulation_matrix = any(k in s_lower or k in t_lower for k in (
            "simulation", "सिमुलेशन", "matrix", "मैट्रिक्स", "glitch", "ग्लिच", "digital reality"
        ))
        is_rome_or_greece = any(k in s_lower or k in t_lower for k in (
            "colosseum", "कोलोसियम", "rome", "रोम", "parthenon", "पार्थेनन", "gladiator", "greece", "acropolis"
        ))
        is_mayan_aztec = any(k in s_lower or k in t_lower for k in (
            "mayan", "माया", "aztec", "एज़्टेक", "inca", "chichen itza", "machu picchu"
        ))

        is_ancient_history = (not is_space_or_black_hole) and (not is_pyramid_or_egypt) and any(k in s_lower or k in t_lower for k in (
            "temple", "mandir", "मंदिर", "prachin", "प्राचीन",
            "kailasa", "कैलाश", "mahabharat", "महाभारत", "ramayan", "रामायण", "kurukshetra", "कुरुक्षेत्र",
            "dwarka", "द्वारका", "itihas", "इतिहास", "avshesh", "अवशेष", "shilalekh", "शिलालेख",
            "archaeol", "excavat", "khudai", "खुदाई", "pandav", "पांडव", "kaurav", "कौरव", "yuddh", "युद्ध",
            "vastu", "वास्तु", "shastra", "शास्त्र", "ashoka", "अशोक", "harappa", "हड़प्पा", "mohenjo", "मोहनजोदड़ो",
            "vedic", "वैदिक", "ved", "वेद", "upanishad", "उपनिषद", "rishi", "ऋषि", "chola", "चोल",
            "konark", "कोणार्क", "padmanabha", "पद्मनाभ", "bharat", "भारत", "energy grid", "ऊर्जा"
        ))

        if is_space_or_black_hole:
            pass
        elif is_acoustic_resonance and is_pyramid_or_egypt:
            fallback_subject = "acoustic resonance and sound frequencies in ancient stone pyramid chamber"
            fallback_must_show = ["sound frequency waves", "pyramid interior chamber", "acoustic vibration"]
            fallback_avoid += ["indian temple", "cambodia", "modern office", "rock concert", "cars"]
            fallback_queries = ["sound frequency waves", "pyramid interior chamber", "acoustic resonance waves", "ancient stone chamber"]
        elif is_pyramid_or_egypt:
            fallback_subject = "ancient Great Pyramid of Giza in Egyptian desert"
            fallback_must_show = ["pyramid", "egypt desert", "ancient stone pyramid"]
            fallback_avoid += ["indian temple", "cambodia", "modern skyscrapers", "office", "swimming pool"]
            fallback_queries = ["great pyramid giza", "ancient egyptian pyramid", "pyramids egypt desert", "ancient egyptian architecture"]
        elif is_rome_or_greece:
            fallback_subject = "ancient Roman Colosseum and classical Greek architecture"
            fallback_must_show = ["colosseum", "classical pillars", "ancient stone ruins"]
            fallback_avoid += ["modern cars", "office", "smartphone", "indian temple"]
            fallback_queries = ["roman colosseum", "ancient rome ruins", "parthenon acropolis greece", "ancient classical stone pillars"]
        elif is_mayan_aztec:
            fallback_subject = "ancient Mayan Aztec step pyramid ruins in jungle"
            fallback_must_show = ["step pyramid", "ancient mesoamerican stone", "jungle ruins"]
            fallback_avoid += ["egyptian desert", "modern office", "cars"]
            fallback_queries = ["mayan pyramid ruins", "chichen itza pyramid", "ancient mesoamerican ruins", "machu picchu stone"]
        elif is_simulation_matrix:
            fallback_subject = "matrix digital simulation code and reality glitch"
            fallback_must_show = ["matrix code green", "digital reality glitch", "cybernetic abstract"]
            fallback_avoid += ["nature forest", "beach", "farm animals"]
            fallback_queries = ["matrix digital code", "cyberpunk reality glitch", "digital simulation abstract", "holographic matrix"]
        elif is_ancient_history:
            fallback_subject = "ancient Indian archaeological & historical mystery"
            fallback_must_show = ["ancient stone temple ruins", "archaeological excavation site", "ancient carvings"]
            fallback_avoid += ["modern city", "cars", "office", "neon", "deep space", "spacecraft", "galaxy"]
            fallback_queries = ["ancient stone temple ruins", "ancient archaeological site", "ancient ruins dramatic", "ancient battlefield warriors"]
        elif any(k in s_lower for k in ("sleep", "sleeping", "asleep", "bedroom", "नींद", "सोते", "बिस्तर", "सपना")):
            fallback_subject = "person sleeping in bed at night"
            fallback_must_show = ["person sleeping", "bed", "bedroom"]
            fallback_avoid += ["cartoon", "party", "beach"]
            fallback_queries = ["person sleeping in bed", "sleeping night bedroom", "person asleep dream"]
        elif any(k in s_lower for k in ("blink", "blinking", "eyelid", "पलक", "पलकें", "झपक", "eye contact")):
            fallback_subject = "person blinking eyes closeup"
            fallback_must_show = ["human eyes", "blinking"]
            fallback_avoid += ["cartoon", "church sermon", "outer space"]
            fallback_queries = ["person blinking eyes closeup", "human eye pupil closeup", "eye contact face"]
        elif any(k in s_lower for k in ("conversation", "talking", "speaker", "body language", "बातचीत", "इशारा", "वक्ता")):
            fallback_subject = "people talking serious conversation closeup"
            fallback_must_show = ["human speaker or conversation"]
            fallback_avoid += ["cartoon", "church sermon", "outer space"]
            fallback_queries = ["people talking conversation", "confident person portrait", "person listening attentive"]
        elif any(k in s_lower for k in ("brain", "dimag", "neuron", "synapse", "subconscious", "memory", "दिमाग", "मस्तिष्क", "न्यूरॉन", "अवचेतन")):
            fallback_subject = "human brain and subconscious"
            fallback_must_show = ["glowing neural network", "brain synapses firing", "abstract thought flow"]
            fallback_avoid += ["hospital surgery", "doctor", "cartoon"]
            fallback_queries = ["glowing brain neural network", "human brain neurons firing", "abstract subconscious mind"]
        elif any(k in s_lower or k in t_lower for k in ("ocean", "samundar", "समुद्र", "सागर", "sea", "trench", "underwater", "abyss")):
            fallback_subject = "deep ocean abyss"
            fallback_must_show = ["deep underwater abyss", "ocean trench dark", "underwater vortex"]
            fallback_avoid += ["sunny beach", "swimming pool", "resort", "smiling diver"]
            fallback_queries = ["dark deep ocean trench", "mysterious underwater abyss", "deep sea dark water"]

        fallback_plan = {
            "subject": fallback_subject,
            "action": "cinematic dramatic motion",
            "environment": "dramatic atmosphere",
            "visual_type": "cinematic documentary",
            "must_show": fallback_must_show,
            "avoid": fallback_avoid,
            "search_queries": fallback_queries,
        }

        if not client:
            return fallback_plan

        genre_rules = ""
        if is_space_or_black_hole:
            genre_rules = """- The story is about space, astronomy, black holes, or cosmic phenomena. The visuals MUST REMAIN 100% IN OUTER SPACE throughout the ENTIRE video.
- NEVER show amateur telescopes, people looking through telescopes, observatory domes, or people on Earth. The camera MUST be in deep space showing the cosmic bodies directly!
- NEVER switch to human faces, smartphones, people typing, social media icons, or office desks, EVEN IF the narration mentions subscribing, liking, commenting, or asking a question! For outro/CTA lines, keep visuals anchored in epic cosmic vortexes or rotating deep space galaxies."""
        elif is_pyramid_or_egypt:
            genre_rules = """- The story is about ANCIENT EGYPT, PYRAMIDS, GIZA, or ACOUSTIC SOUND FREQUENCIES IN PYRAMIDS.
- Visuals MUST STRICTLY feature the Great Pyramid of Giza, Egyptian desert, ancient stone pyramid chambers, or sound frequency visualizations.
- NEVER include Indian Hindu temples, Cambodian temples, modern skyscrapers, cars, or offices!"""
        elif is_simulation_matrix:
            genre_rules = """- The story is about SIMULATION THEORY, MATRIX GLITCH, or DIGITAL REALITY.
- Visuals MUST feature digital matrix code, cybernetic reality glitches, or holographic digital abstractions.
- NEVER show farm animals, nature forests, sunny beaches, or modern offices!"""
        elif is_ancient_history:
            genre_rules = """- The story is about ANCIENT HISTORY, ARCHAEOLOGY, or SACRED MYTHOLOGY on Earth (Mahabharat, Ramayan, ancient temples, ruins, lost cities).
- Visuals MUST depict EARTHLY ancient stone temples, archaeological ruins, excavation sites, ancient battlefield artifacts, or ancient sacred scrolls.
- NEVER include modern science laboratories, microscopes, test tubes, or scientists in lab coats, EVEN IF the narration mentions "वैज्ञानिक" (scientists) or "जांच" (investigation)! That is figurative speech; the visual MUST focus on the ancient temple, stone carvings, monument, or historical ruins!
- NEVER include outer space, nebulas, galaxies, black holes, modern offices, smartphones, or modern city streets."""
        else:
            genre_rules = """- Depict the EXACT literal concrete subject and action described in Current Scene Narration above!
- Never force unrelated metaphors (e.g. do NOT demand glowing 3D brains on a scene about sleeping in bed, blinking eyes, or people talking).
- Avoid modern corporate office filler or phone scrolling unless explicitly mentioned."""

        prompt = f"""You are an elite Hollywood visual effects director and documentary scene planner.
Story Title: "{title}"
Current Scene #{idx+1} Narration: "{scene_text}"

CRITICAL LANGUAGE & CONTEXT RULES:
- If narration is in Hindi or Devanagari script, understand the true core spoken concept in English first!
- Anchor the visual strictly in the REAL-WORLD concrete physical subject, person, action, architecture, or artifact described in THIS SPECIFIC SCENE.
- NEVER overwrite a concrete scene (e.g. a person sleeping, eyes blinking, people conversing) with generic topic motifs (like glowing brains or abstract tunnels)!
- NEVER invent space/cosmic/nebula scenes for historical, temple, archaeology, psychology, or Earth-based stories!

Perform deep narrative scene understanding to find stock video B-roll that represents the ACTUAL CONCEPT spoken (not just generic filler).
Think step-by-step:
1. What is the core physical SUBJECT or phenomenon being discussed? (e.g. if talking about black holes, singularity, space destruction, the subject is "black hole cosmic singularity"; if talking about Mahabharat or ancient war, "ancient battlefield warriors dramatic"; if talking about temple secrets, "ancient stone temple ruins").
2. What specific DYNAMIC ACTION or visual movement should be shown?
3. What 3-4 concrete visual elements MUST BE VISIBLE on screen?
4. What visual elements MUST BE STRICTLY AVOIDED/REJECTED? (e.g. ["clouds in blue sky", "person typing phone", "modern office", "cartoon", "helmet", "face mask"]).
5. CRITICAL SEARCH RULE: Provide 3 to 4 CONCISE, HIGH-CONVERTING 1-to-3 word English search queries that stock video libraries (Pexels, Mixkit, Coverr) ACTUALLY categorize footage under.
   NEVER generate multi-word complex literary descriptions. Keep each query strictly to 1-3 simple, clean words!

DIRECTORIAL CONTINUITY RULES:
{genre_rules}

Return STRICT JSON with keys:
- "subject": string (e.g. "ancient temple ruins" or "black hole event horizon")
- "action": string (e.g. "slow pan across ancient stone carvings")
- "environment": string (e.g. "ancient archaeological site")
- "visual_type": string (e.g. "cinematic documentary")
- "must_show": array of 3-4 strings
- "avoid": array of 6-8 strings to reject (e.g. ["clouds", "daylight sky", "beach", "phone", "office", "cartoon"])
- "search_queries": array of 3-4 concise 1-3 word queries (e.g. ["black hole", "black hole space", "planet earth space", "cosmic vortex"])
"""
        data = self._call_gemini_json(client, prompt, "Gemini visual planner")
        if data and "subject" in data and "must_show" in data and "search_queries" in data:
            raw_qs = data.get("search_queries", [])
            clean_qs = []
            if isinstance(raw_qs, list):
                for q in raw_qs:
                    clean_w = [w for w in re.sub(r"[^a-zA-Z0-9\s]", "", str(q)).split() if w]
                    if clean_w:
                        clean_qs.append(" ".join(clean_w[:3]))

            # Check if scene text is a call-to-action / outro
            cta_keywords = ("comment", "subscribe", "like", "share", "jawab do", "channel ko", "agla video", "bell icon", "yes likhkar")
            is_cta = any(k in s_lower for k in cta_keywords)

            # Automatic Space / Black Hole Theme Reinforcement & Negative Tag Sanitization
            if is_space_or_black_hole:
                # 1. Purge accidental space/darkness words from avoid list
                forbidden_in_avoid = {"black", "hole", "darkness", "space", "void", "night", "shadow", "galaxy", "stars", "universe", "planet", "earth", "cosmos", "cosmic", "astronomy", "anomaly", "simulation", "nebula"}
                raw_avoid = [str(a).lower().strip() for a in data.get("avoid", [])]
                clean_avoid = [a for a in raw_avoid if not any(f in a for f in forbidden_in_avoid)]
                force_space_avoid = [
                    "phone", "smartphone", "iphone", "typing", "person", "human", "face", "man", "woman",
                    "office", "laptop", "crowd", "street", "circuit", "motherboard", "computer screen",
                    "social media", "subscribe button", "comment icon", "desk", "indoor", "room",
                    "smiling", "carving", "pumpkin", "mask", "headphone"
                ]
                for fa in force_space_avoid:
                    if fa not in clean_avoid:
                        clean_avoid.append(fa)
                data["avoid"] = clean_avoid

                # 2. Purge non-astronomy queries
                forbidden_query_words = {"comment", "icon", "subscribe", "social", "phone", "iphone", "typing", "circuit", "motherboard", "computer", "desk", "office", "person", "man", "woman"}
                clean_qs = [q for q in clean_qs if not any(fw in q.lower() for fw in forbidden_query_words)]

                # Only the current scene can make a scene black-hole-specific.
                # The story title must never overwrite scene-specific Gemini queries.
                is_bh_specific = any(k in s_lower for k in ("black hole", "blackhole", "event horizon", "singularity", "spaghetti"))

                if is_cta:
                    data["subject"] = "cosmic black hole event horizon finale" if is_bh_specific else "majestic deep space galaxy finale"
                    data["must_show"] = ["black hole", "cosmic vortex", "deep space galaxy"] if is_bh_specific else ["deep space galaxy", "planet earth space"]
                    clean_qs = ["black hole", "cosmic vortex", "black hole space", "deep space stars"] if is_bh_specific else ["deep space galaxy", "planet earth space", "outer space cosmos"]
                elif is_bh_specific:
                    if "black hole" not in [x.lower() for x in clean_qs]:
                        clean_qs.insert(0, "black hole")
                    if "black hole space" not in [x.lower() for x in clean_qs]:
                        clean_qs.insert(1, "black hole space")
                    if "cosmic vortex" not in [x.lower() for x in clean_qs]:
                        clean_qs.append("cosmic vortex")
                else:
                    if "planet earth space" not in [x.lower() for x in clean_qs] and any(k in s_lower for k in ("earth", "planet", "grah", "dharati")):
                        clean_qs.append("planet earth space")
                    if not any("space" in x.lower() or "galaxy" in x.lower() for x in clean_qs):
                        clean_qs.append("deep space galaxy")

            elif is_ancient_history:
                # 1. Purge modern electronics, outer space, and literal CTA bells
                forbidden_in_history = {
                    "space", "galaxy", "nebula", "black hole", "cosmic", "stars", "universe", "planet",
                    "bell", "doorbell", "subscribe", "button", "phone", "iphone", "smartphone", "office",
                    "laptop", "computer", "neon", "halloween", "gadget", "singing bowl", "yoga", "typing"
                }
                clean_qs = [q for q in clean_qs if not any(fw in q.lower() for fw in forbidden_in_history)]

                # 2. Add strict avoid tags
                force_hist_avoid = [
                    "outer space", "galaxy", "stars", "nebula", "doorbell", "modern city", "cars",
                    "office", "laptop", "smartphone", "modern clothes", "cartoon", "neon lighting",
                    "halloween", "bell", "modern gadgets", "computer screen"
                ]
                raw_avoid = [str(a).lower().strip() for a in data.get("avoid", [])]
                clean_avoid = [a for a in raw_avoid if not any(f in a for f in ("temple", "ruins", "stone", "ancient", "carving"))]
                for fa in force_hist_avoid:
                    if fa not in clean_avoid:
                        clean_avoid.append(fa)
                data["avoid"] = clean_avoid

                if is_cta:
                    data["subject"] = "ancient Indian stone temple majestic sunset finale"
                    data["must_show"] = ["ancient temple ruins", "stone temple sunset", "ancient monumental architecture"]
                    clean_qs = ["ancient indian temple", "stone temple sunset", "ancient stone ruins"]
                else:
                    if not clean_qs:
                        scene_hist_fallbacks = [
                            ["ancient indian temple", "stone temple carvings"],
                            ["ancient temple architecture", "ancient stone ruins"],
                            ["ancient archaeological excavation", "archaeological site"],
                            ["ancient stone carvings", "ancient temple interior"],
                            ["ancient sacred manuscript scroll", "ancient temple entrance"],
                            ["ancient indian temple sunset", "ancient monumental ruins"],
                        ]
                        clean_qs = scene_hist_fallbacks[idx % len(scene_hist_fallbacks)]

            if clean_qs:
                data["search_queries"] = clean_qs[:4]
                return data

        return fallback_plan

    def generate_smart_queries(self, scene_text: str, title: str, idx: int = 0) -> Dict[str, Any]:
        """Wrap plan_visual_scene for backward compatibility and multi-query dispatch."""
        plan = self.plan_visual_scene(scene_text, title, idx)
        queries = plan.get("search_queries", [])
        primary = queries[0] if len(queries) > 0 else "cinematic dramatic mystery"
        alt = queries[1] if len(queries) > 1 else "atmospheric suspense cinematic"
        mood = queries[2] if len(queries) > 2 else "dark moody night"
        return {
            "primary_query": primary,
            "alternative_query": alt,
            "mood_query": mood,
            "negative_tags": plan.get("avoid", []),
            "scene_plan": plan,
        }

    # -------------------------------------------------------------
    # 2. SOURCE SEARCH ENGINES (Mixkit, Coverr, Pexels, Pixabay)
    # -------------------------------------------------------------
    def _sanitize_query(self, query: str) -> str:
        """Sanitize query into clean English search keywords, translating Hindi if present and stripping misleading metaphor adjectives."""
        if not query:
            return ""
        try:
            from autotube.media.hindi_visual_extractor import is_hindi_text, extract_english_visual_queries
            if is_hindi_text(str(query)):
                res = extract_english_visual_queries(str(query))
                if res and res.get("search_queries"):
                    query = res["search_queries"][0]
                elif res and res.get("subject"):
                    query = res["subject"]
        except Exception:
            pass
        cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", str(query)).strip().lower()
        words = cleaned.split()
        content_words = [w for w in words if w not in MISLEADING_METAPHOR_ADJECTIVES]
        if content_words:
            return " ".join(content_words)
        return cleaned

    def search_mixkit(self, query: str, limit: int = 8) -> List[Dict[str, Any]]:
        """Search Mixkit free stock videos with real slug extraction and clean title parsing."""
        clean_q = self._sanitize_query(query)
        if not clean_q:
            return []

        # Build list of category slugs to query directly on Mixkit
        slugs_to_try = []
        
        # Exact kebab-case of the query (e.g., 'black-hole', 'deep-space')
        words = [w for w in clean_q.split() if len(w) > 2 and w not in MISLEADING_METAPHOR_ADJECTIVES]
        if len(words) >= 2:
            slugs_to_try.append("-".join(words[:2]))
        elif words:
            slugs_to_try.append(words[0])

        # Domain-specific high quality category slugs
        if any(k in clean_q for k in ("black hole", "blackhole")):
            slugs_to_try.extend(["black-hole", "space", "galaxy", "stars"])
        elif any(k in clean_q for k in ("space", "galaxy", "universe", "planet", "stars", "cosmos", "event horizon", "dilation", "star cluster", "pulsar", "nebula")):
            slugs_to_try.extend(["space", "earth", "galaxy", "universe", "stars", "planet", "nebula"])
        elif any(k in clean_q for k in ("ocean", "water", "underwater", "deep sea", "marine", "abyss", "trench")):
            slugs_to_try.extend(["ocean", "underwater", "sea"])
        elif any(k in clean_q for k in ("temple", "ruins", "ancient", "monument", "pyramid", "cave", "tunnel")):
            slugs_to_try.extend(["architecture", "nature"])
        elif any(k in clean_q for k in ("portal", "wormhole", "time travel", "dimension")):
            slugs_to_try.extend(["space", "galaxy", "tunnel"])
        elif any(k in clean_q for k in ("city", "street", "crowd", "night")):
            slugs_to_try.extend(["city", "night", "street"])
        elif any(k in clean_q for k in ("technology", "computer", "code", "ai", "robot")):
            slugs_to_try.extend(["technology", "computer"])

        # Also add individual significant words as fallbacks
        for w in words:
            if w not in slugs_to_try and len(w) > 3:
                slugs_to_try.append(w)

        # Remove duplicates while preserving order
        unique_slugs = []
        for s in slugs_to_try:
            if s not in unique_slugs:
                unique_slugs.append(s)

        results = []
        seen = set()

        for s in unique_slugs[:5]:
            u = f"https://mixkit.co/free-stock-video/{s}/"
            try:
                resp = requests.get(u, headers=HTTP_HEADERS, timeout=8)
                if resp.status_code == 200:
                    # Pattern for real Mixkit items: href="/free-stock-video/{slug}-{id}/"
                    matches = re.findall(r'href="(/free-stock-video/([a-z0-9-]+)-(\d+)/)"', resp.text)
                    for full_href, slug, vid_id in matches:
                        cand_id = f"mixkit_{vid_id}"
                        if vid_id in seen or self._is_used(cand_id) or cand_id in BLACKLISTED_STOCK_IDS:
                            continue
                        seen.add(vid_id)
                        real_title = slug.replace("-", " ")
                        tags = real_title.split() + ["mixkit"]
                        if "black hole" in real_title or vid_id in ("45020", "31548"):
                            tags.extend(["black hole", "singularity", "event horizon", "accretion disk", "cosmic vortex"])
                        results.append({
                            "id": cand_id,
                            "source": "Mixkit",
                            "title": real_title,
                            "tags": tags,
                            "duration": 10,
                            "download_url": f"https://assets.mixkit.co/videos/{vid_id}/{vid_id}-720.mp4",
                            "is_vertical": False,
                            "aspect_ratio": "16:9",
                        })
                        if len(results) >= limit:
                            break
            except Exception:
                pass
            if len(results) >= limit:
                break

        return results

    def search_coverr(self, query: str, orientation: str = "portrait", limit: int = 6) -> List[Dict[str, Any]]:
        """Search Coverr free stock videos with strict query relevance verification."""
        clean_q = self._sanitize_query(query)
        if not clean_q:
            return []

        url = f"https://coverr.co/api/videos?query={requests.utils.quote(clean_q)}&page=1"
        results = []
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=8)
            if resp.status_code == 200:
                data = resp.json()
                for hit in data.get("hits", []):
                    base_fn = hit.get("base_filename")
                    vid_id = hit.get("id") or base_fn
                    cand_id = f"coverr_{vid_id}"
                    if not base_fn or self._is_used(cand_id) or cand_id in BLACKLISTED_STOCK_IDS:
                        continue

                    title = hit.get("title") or ""
                    tags = [t.lower() for t in (hit.get("tags") or [])]
                    hit_text = (title + " " + " ".join(tags)).lower()

                    # Prevent Coverr from returning unrelated trending videos (e.g. phones, old men) when query has 0 results
                    q_words = [w for w in clean_q.split() if len(w) > 2]
                    if q_words and not any(w in hit_text for w in q_words):
                        continue

                    is_vert = bool(hit.get("is_vertical"))
                    results.append({
                        "id": cand_id,
                        "source": "Coverr",
                        "title": title,
                        "tags": tags,
                        "duration": hit.get("duration", 10),
                        "download_url": f"https://cdn.coverr.co/videos/{base_fn}/1080p.mp4",
                        "is_vertical": is_vert,
                        "aspect_ratio": "9:16" if is_vert else "16:9",
                    })
                    if len(results) >= limit:
                        break
        except Exception as e:
            print_warning(f"Coverr search error for '{query}': {e}")
        return results

    def search_pexels(self, query: str, orientation: str = "portrait", limit: int = 6) -> List[Dict[str, Any]]:
        """Search Pexels video clips with true URL title extraction and orientation fallback."""
        if not self.pexels_fetcher.is_configured():
            return []

        clean_q = self._sanitize_query(query)
        if not clean_q:
            return []

        # Keep query concise (1-3 words) for high-precision Pexels matching
        q_words = [w for w in clean_q.split() if len(w) > 1]
        pexels_q = " ".join(q_words[:3]) if q_words else clean_q

        results = []
        seen = set()

        try:
            # 1. Search requested orientation across pages until finding fresh, unused clips
            for page_num in range(1, 6):
                if len(results) >= limit:
                    break
                raw_vids = self.pexels_fetcher.search_videos(
                    query=pexels_q,
                    orientation=orientation,
                    per_page=15,
                    page=page_num,
                )
                if not raw_vids:
                    break
                for v in raw_vids:
                    vid_id = f"pexels_{v['id']}"
                    if vid_id in seen or self._is_used(vid_id) or vid_id in BLACKLISTED_STOCK_IDS:
                        continue
                    seen.add(vid_id)

                    raw_slug = v.get("pexels_url", "") or v.get("url", "")
                    real_title = f"Pexels clip {v['id']}"
                    if raw_slug:
                        parts = [p for p in raw_slug.rstrip("/").split("/") if p]
                        if parts:
                            clean_name = re.sub(r"-\d+$", "", parts[-1])
                            real_title = clean_name.replace("-", " ")

                    q_tags = [w for w in pexels_q.split() if len(w) > 2]
                    tags = list(set(real_title.split() + q_tags + ["pexels"]))

                    w = v.get("width", 0)
                    h = v.get("height", 0)
                    is_vert = (h > w)
                    results.append({
                        "id": vid_id,
                        "source": "Pexels",
                        "title": real_title,
                        "tags": real_title.split() + ["pexels"],
                        "duration": v.get("duration", 10),
                        "download_url": v.get("download_url", ""),
                        "is_vertical": is_vert,
                        "aspect_ratio": "9:16" if is_vert else "16:9",
                    })
                    if len(results) >= limit:
                        break

            # 2. If unused clips found in portrait are fewer than limit, search all orientations (horizontal space clips crop cleanly to 9:16)
            if len(results) < limit and orientation == "portrait":
                for page_num in range(1, 3):
                    if len(results) >= limit:
                        break
                    extra_vids = self.pexels_fetcher.search_videos(
                        query=pexels_q,
                        orientation="",
                        per_page=15,
                        page=page_num,
                    )
                    if not extra_vids:
                        break
                    for v in extra_vids:
                        vid_id = f"pexels_{v['id']}"
                        if vid_id in seen or self._is_used(vid_id) or vid_id in BLACKLISTED_STOCK_IDS:
                            continue
                        seen.add(vid_id)

                        raw_slug = v.get("pexels_url", "") or v.get("url", "")
                        real_title = f"Pexels clip {v['id']}"
                        if raw_slug:
                            parts = [p for p in raw_slug.rstrip("/").split("/") if p]
                            if parts:
                                clean_name = re.sub(r"-\d+$", "", parts[-1])
                                real_title = clean_name.replace("-", " ")

                        q_tags = [w for w in pexels_q.split() if len(w) > 2]
                        tags = list(set(real_title.split() + q_tags + ["pexels"]))

                        w = v.get("width", 0)
                        h = v.get("height", 0)
                        is_vert = (h > w)
                        results.append({
                            "id": vid_id,
                            "source": "Pexels",
                            "title": real_title,
                            "tags": real_title.split() + ["pexels"],
                            "duration": v.get("duration", 10),
                            "download_url": v.get("download_url", ""),
                            "is_vertical": is_vert,
                            "aspect_ratio": "9:16" if is_vert else "16:9",
                        })
                        if len(results) >= limit:
                            break
        except Exception as e:
            print_warning(f"Pexels search error for '{query}': {e}")
        return results

    def search_pixabay(self, query: str, orientation: str = "portrait", limit: int = 6) -> List[Dict[str, Any]]:
        """Search Pixabay if API key is provided."""
        api_key = os.getenv("PIXABAY_API_KEY", "") or getattr(self.cfg, "pixabay_api_key", "")
        if not api_key:
            return []

        clean_q = self._sanitize_query(query)
        if not clean_q:
            return []

        results = []
        try:
            pixabay_limit = max(20, limit * 4)
            url = f"https://pixabay.com/api/videos/?key={api_key}&q={requests.utils.quote(clean_q)}&per_page={pixabay_limit}&video_type=all"
            resp = requests.get(url, timeout=8)
            if resp.status_code == 200:
                data = resp.json()
                for hit in data.get("hits", []):
                    vid_id = f"pixabay_{hit.get('id')}"
                    if self._is_used(vid_id):
                        continue
                    vids = hit.get("videos", {})
                    v_info = vids.get("medium") or vids.get("large") or vids.get("small")
                    if not v_info or not v_info.get("url"):
                        continue
                    tags = [t.strip().lower() for t in hit.get("tags", "").split(",") if t.strip()]
                    is_food_query = any(k in clean_q for k in ("food", "recipe", "cook", "kitchen", "restaurant", "dish", "meal", "eat", "culinary", "bbq", "grill"))
                    if not is_food_query and any(bad in tags for bad in ("food", "grilled", "skewer", "barbecue", "bbq", "cook", "cooking", "recipe", "dish", "restaurant", "kitchen", "street food", "delicacy", "roasting", "charcoal grill")):
                        continue
                    w = v_info.get("width", 0)
                    h = v_info.get("height", 0)
                    results.append({
                        "id": vid_id,
                        "source": "Pixabay",
                        "title": f"Pixabay clip {hit.get('id')}: {hit.get('tags', '')}",
                        "tags": tags,
                        "duration": hit.get("duration", 10),
                        "download_url": v_info.get("url", ""),
                        "is_vertical": (h > w),
                        "aspect_ratio": "9:16" if (h > w) else "16:9",
                    })
                    if len(results) >= limit:
                        break
        except Exception as e:
            print_warning(f"Pixabay search error for '{query}': {e}")
        return results

    def search_nasa(self, query: str, limit: int = 4) -> List[Dict[str, Any]]:
        """Search NASA public video media for space/science scenes."""
        if not self.nasa_fetcher.is_configured():
            return []
        results = self.nasa_fetcher.search_videos(query=query, limit=limit * 2)
        return [item for item in results if not self._is_used(str(item.get("id") or ""))][:limit]

    # -------------------------------------------------------------
    # 3. PARALLEL MULTI-SOURCE SEARCH DISPATCHER
    # -------------------------------------------------------------
    def gather_candidates(
        self,
        queries: List[str],
        orientation: str = "portrait",
    ) -> List[Dict[str, Any]]:
        """Dispatch parallel searches across Mixkit, Coverr, Pexels, Pixabay, and NASA when relevant."""
        candidates: List[Dict[str, Any]] = []
        seen_urls: Set[str] = set()

        tasks = []
        with ThreadPoolExecutor(max_workers=6) as executor:
            for q in queries:
                if not q or not q.strip():
                    continue
                tasks.append(executor.submit(self.search_pexels, q, orientation, 4))
                tasks.append(executor.submit(self.search_coverr, q, orientation, 4))
                tasks.append(executor.submit(self.search_mixkit, q, 4))
                tasks.append(executor.submit(self.search_pixabay, q, orientation, 4))
                if any(k in q.lower() for k in ("nasa", "space", "galaxy", "universe", "planet", "earth", "moon", "mars", "sun", "solar", "astronomy", "rocket", "astronaut", "nebula", "black hole")):
                    tasks.append(executor.submit(self.search_nasa, q, 4))

            for future in as_completed(tasks):
                try:
                    res = future.result()
                    for item in res:
                        d_url = item.get("download_url")
                        if d_url and d_url not in seen_urls:
                            seen_urls.add(d_url)
                            candidates.append(item)
                except Exception:
                    pass

        return candidates

    # -------------------------------------------------------------
    # 4. AI SEMANTIC RANKER (SCORING & VISUAL COVERAGE VALIDATION)
    # -------------------------------------------------------------
    def rank_and_select(
        self,
        candidates: List[Dict[str, Any]],
        scene_text: str,
        queries_info: Dict[str, Any],
        orientation: str = "portrait",
    ) -> Optional[Dict[str, Any]]:
        """Score candidate videos using Semantic Relevance, Must-Show Visual Coverage, and Gemini Validation.
        
        Strictly prioritizes Semantic Match over pure resolution or provider source.
        """
        if not candidates:
            return None

        scene_plan = queries_info.get("scene_plan", {})
        must_show = scene_plan.get("must_show", [])
        subject = scene_plan.get("subject", "").lower()
        avoid_tags = [w.lower().strip() for w in scene_plan.get("avoid", queries_info.get("negative_tags", []))]
        action_tokens = set(re.sub(r"[^a-zA-Z\s]", " ", scene_plan.get("action", "")).lower().split())
        env_tokens = set(re.sub(r"[^a-zA-Z\s]", " ", scene_plan.get("environment", "")).lower().split())

        subject_tokens = [w for w in re.sub(r"[^a-zA-Z\s]", " ", subject).split() if len(w) > 2]

        filtered_candidates = []
        fresh_candidates = []
        for cand in candidates:
            cand_id = cand.get("id") or ""
            if cand_id in BLACKLISTED_STOCK_IDS:
                continue
            if cand_id and cand_id in self.session_used_ids:
                # ZERO TOLERANCE: Never repeat a video clip within the same video render session
                continue

            title_text = (cand.get("title") or "").lower()
            tag_text = " ".join(cand.get("tags", [])).lower()
            combined_text = f"{title_text} {tag_text}"

            # 1. Strict Negative Tag Rejection
            has_negative = any(neg in combined_text for neg in avoid_tags if len(neg) > 2)
            if has_negative:
                continue

            # Check if this video has already been used in this session
            is_used = bool(cand_id and self._is_used(cand_id))

            # 2. Must-Show Visual Coverage (Up to 45 points - Highest Priority!)
            matched_must_show = 0
            for item in must_show:
                item_words = [w for w in re.sub(r"[^a-zA-Z\s]", " ", item.lower()).split() if len(w) > 2]
                if any(w in combined_text for w in item_words):
                    matched_must_show += 1

            total_must_show = max(1, len(must_show))
            coverage_ratio = matched_must_show / total_must_show
            coverage_score = coverage_ratio * 45.0
            cand["visual_coverage_pct"] = int(coverage_ratio * 100)

            # 3. Subject / Entity Match (Up to 25 points)
            subject_score = 0.0
            if subject_tokens:
                matched_subj = sum(1 for tok in subject_tokens if tok in combined_text)
                if matched_subj > 0:
                    subject_score = min(25.0, (matched_subj / len(subject_tokens)) * 25.0)

            # 4. Action & Environment Match (Up to 15 points)
            matched_action = sum(1 for tok in action_tokens if tok in combined_text and len(tok) > 2)
            matched_env = sum(1 for tok in env_tokens if tok in combined_text and len(tok) > 2)
            action_env_score = min(15.0, (matched_action * 4.0) + (matched_env * 3.0))

            # 5. Composition & Orientation Match (Up to 10 points)
            orientation_score = 0.0
            if orientation == "portrait" and cand.get("is_vertical"):
                orientation_score = 10.0
            elif orientation != "portrait" and not cand.get("is_vertical"):
                orientation_score = 10.0

            # 6. Resolution Bonus (Up to 5 points - Never overrides semantic relevance)
            res_score = 3.0
            if "4k" in combined_text or "uhd" in combined_text:
                res_score = 5.0
            elif "1080" in combined_text or "fhd" in combined_text or "hd" in combined_text:
                res_score = 4.0

            # 7. Topic Anchor Bonus / Penalty
            topic_bonus = 0.0
            is_bh_query = any(k in scene_text.lower() or k in subject for k in ("black hole", "blackhole", "event horizon", "accretion", "singularity", "spaghetti"))
            is_space_query = is_bh_query or any(k in scene_text.lower() or k in subject for k in ("space", "antariksh", "brahmand", "galaxy", "universe", "planet", "stars", "cosmos", "solar system", "grah", "dharati"))

            if is_bh_query:
                # Clips showing real black hole, singularity, or event horizon get highest bonus
                if any(bh in combined_text for bh in ("black hole", "blackhole", "singularity", "event horizon", "accretion")):
                    topic_bonus = 30.0
                elif any(cx in combined_text for cx in ("cosmic vortex", "spiral galaxy", "wormhole", "space tunnel")):
                    topic_bonus = 18.0
                elif any(sp in combined_text for sp in ("deep space", "space", "galaxy", "planet", "stars", "universe", "cosmos", "solar system")):
                    topic_bonus = 10.0
                else:
                    topic_bonus = -35.0  # Disqualify non-astronomy clips
            elif is_space_query:
                if any(sp in combined_text for sp in ("space", "galaxy", "planet", "stars", "universe", "cosmos", "nebula", "solar system")):
                    topic_bonus = 15.0
                else:
                    topic_bonus = -30.0

            persistent_penalty = -45.0 if self._is_persistent_used(cand_id) else 0.0

            # TOTAL COMPOSITE RELEVANCE SCORE (NO PROVIDER BIAS)
            total_score = coverage_score + subject_score + action_env_score + orientation_score + res_score + topic_bonus + persistent_penalty
            cand["score"] = round(total_score, 1)
            cand["semantic_score"] = round(coverage_score + subject_score + action_env_score + topic_bonus + persistent_penalty, 1)

            filtered_candidates.append(cand)
            if not is_used:
                fresh_candidates.append(cand)

        # Prioritize fresh unused videos so each scene has a distinct cut
        # Never recycle a recently-used asset simply because it remains semantically relevant.
        # When the fresh pool is empty, return None so the caller can use another motion source.
        candidates_pool = fresh_candidates
        if not candidates_pool:
            return None

        # Sort strictly by composite relevance score descending
        candidates_pool.sort(key=lambda x: x["score"], reverse=True)
        top_candidates = candidates_pool[:5]

        # Use Gemini Flash to validate semantic alignment and pick winner
        client = self._get_gemini_client()
        if client and len(top_candidates) > 1:
            try:
                candidate_summary = []
                for i, c in enumerate(top_candidates):
                    candidate_summary.append(
                        f"[{i+1}] Source: {c['source']}, Title: '{c['title']}', Tags: {c['tags'][:6]}, Coverage: {c.get('visual_coverage_pct', 0)}%, Score: {c['score']}"
                    )

                prompt = f"""You are an elite film director choosing the SINGLE BEST stock video clip for this scene.
Scene Narration: "{scene_text}"
Target Subject: "{subject}"
Must-Show Elements: {json.dumps(must_show)}
Avoid Elements: {json.dumps(avoid_tags[:6])}

Candidate Clips:
{chr(10).join(candidate_summary)}

DIRECTORIAL RULES:
1. If the narration is about space, black holes, or cosmic phenomena, you MUST pick an authentic astronomical clip (black hole, galactic vortex, planets, space).
2. If the narration is about ancient temples, monuments, Indian history, or architecture, NEVER pick clips of insects/animals, European/Greek statues, sea ice, or modern buildings! Prioritize authentic ancient stone craftsmanship, temple carvings, or monolithic structures.
3. NEVER pick clips of smartphones, human faces, people typing, modern rooms, or circuit boards for historical or space documentaries!
4. Even if the narration mentions subscribing, liking, or commenting, keep the visuals strictly anchored in the core subject matter!

Evaluate which candidate clip genuinely depicts the intended concept (NOT generic unrelated footage).
Output STRICT JSON with:
- "best_index": 1-based integer index of chosen candidate
- "confidence_score": 0-100 rating (How well does it show the intended subject/action?)
- "visual_coverage_percent": 0-100 rating
- "reason": brief 1-sentence reason
"""
                eval_data = self._call_gemini_json(client, prompt, "Gemini semantic ranker")
                if eval_data:
                    best_idx = int(eval_data.get("best_index", 1)) - 1
                    if 0 <= best_idx < len(top_candidates):
                        winner = top_candidates[best_idx]
                        winner["ai_reason"] = eval_data.get("reason", "")
                        winner["ai_confidence"] = int(eval_data.get("confidence_score", winner["score"]))
                        winner["ai_coverage"] = int(eval_data.get("visual_coverage_percent", winner.get("visual_coverage_pct", 50)))
                        if winner["ai_confidence"] < 35 and winner["ai_coverage"] < 20:
                            print_warning(f"   ⚠️ AI ranker rejected all candidates (best candidate '{winner['title'][:35]}' had confidence {winner['ai_confidence']}%, coverage {winner['ai_coverage']}%).")
                            return None
                        print_info(f"   🎯 [Semantic Ranker Pick] Candidate #{best_idx+1} from {winner['source']}: '{winner['title']}' (Confidence: {winner['ai_confidence']}%, Coverage: {winner['ai_coverage']}%)")
                        return winner
            except Exception as e:
                print_warning(f"AI ranker evaluation notice: {e}")

        # Fallback to top scored candidate
        winner = top_candidates[0]
        if float(winner.get("score", 0)) <= 0:
            print_warning(f"   ⚠️ Top scored candidate has non-positive score ({winner.get('score')}); rejecting.")
            return None
        winner["heuristic_pick"] = True
        print_info(f"   🎯 [Heuristic Pick] from {winner['source']}: '{winner['title']}' (Score: {winner['score']}, Coverage: {winner.get('visual_coverage_pct', 0)}%)")
        return winner

    # -------------------------------------------------------------
    # 5. DOWNLOAD & CACHING
    # -------------------------------------------------------------
    def download_candidate(self, candidate: Dict[str, Any], slug: str) -> Optional[Path]:
        """Download chosen video clip to local cache."""
        cand_id = candidate.get("id", "stock")
        d_url = candidate.get("download_url")
        if not d_url:
            return None

        url_hash = hashlib.md5(d_url.encode()).hexdigest()[:10]
        cache_file = STOCK_CACHE_DIR / f"{sanitize_filename(cand_id)}_{url_hash}.mp4"

        if cache_file.exists() and cache_file.stat().st_size > 50000:
            if self._is_asset_hash_used(cache_file):
                print_info(f"   ♻️ Rejecting previously-used cached clip: {cand_id}")
                return None
            self._record_used_id(cand_id, cache_file)
            return cache_file

        try:
            print_info(f"   ⬇️ Downloading selected clip from {candidate.get('source')} ({candidate.get('title')[:35]})...")
            resp = requests.get(d_url, headers=HTTP_HEADERS, stream=True, timeout=(10, 45), allow_redirects=True)
            if resp.status_code == 200:
                with open(cache_file, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=65536):
                        f.write(chunk)
                if cache_file.stat().st_size > 50000:
                    if self._is_asset_hash_used(cache_file):
                        print_info(f"   ♻️ Rejecting duplicate video content: {cand_id}")
                        try:
                            cache_file.unlink()
                        except Exception:
                            pass
                        return None
                    self._record_used_id(cand_id, cache_file)
                    size_mb = round(cache_file.stat().st_size / (1024 * 1024), 2)
                    print_success(f"   ✅ [Multi-Stock] Saved: {cache_file.name} ({size_mb} MB)")
                    return cache_file
        except Exception as e:
            print_warning(f"Download failed for {d_url}: {e}")

        return None

    # -------------------------------------------------------------
    # 6. MASTER SCENE ASSET ACQUISITION (SEMANTIC COVERAGE GUARANTEE)
    # -------------------------------------------------------------
    def get_fresh_pexels_video(
        self,
        search_query: str,
        scene_index: int = 0,
        orientation: str = "portrait",
    ) -> Optional[Path]:
        """Download a fresh Pexels motion clip using the same global reuse guard."""
        candidates = self.search_pexels(
            query=search_query,
            orientation=orientation,
            limit=12,
        )
        slug = sanitize_filename(search_query[:40] or "pexels_fallback")
        for candidate in candidates:
            downloaded = self.download_candidate(candidate, slug)
            if downloaded and downloaded.exists():
                print_info(
                    f"   🎬 [Guarded Pexels] Fresh motion clip selected for scene {scene_index + 1}: "
                    f"'{candidate.get('title', '')[:55]}'"
                )
                return downloaded
        return None

    def get_best_scene_asset(
        self,
        scene_text: str,
        title: str,
        scene_index: int = 0,
        orientation: str = "portrait",
        archival_pool: Optional[List[Path]] = None,
        allow_archival_fallback: bool = False,
        scene_plan: Optional[Dict[str, Any]] = None,
        allow_ai_fallback: bool = False,
        progress_callback: Optional[Any] = None,
        allow_youtube_fallback: bool = True,
        character_hint: Optional[str] = None,
        scene_duration: float = 4.5,
    ) -> Optional[Path]:
        """Acquire the best motion visual, returning None when motion footage is unavailable.

        Callers can then continue to a dedicated motion-video fallback chain instead of
        this method raising before those fallbacks get a chance to run.
        """
        # In portrait mode (Shorts), strictly enforce motion-only rules and strict QA
        if orientation == "portrait":
            allow_ai_fallback = False
            if getattr(self, "visual_quality_gate", None):
                self.visual_quality_gate.strict = True

        target_w = 1080 if orientation == "portrait" else 1920
        target_h = 1920 if orientation == "portrait" else 1080
        slug = sanitize_filename(title[:30])

        # Step A: Preserve an upstream structured scene plan only when rich/complete.
        # If upstream plan is missing must_show/avoid or only has a single pseudo-keyword query,
        # we MUST run AI visual planning (plan_visual_scene) to get true narrative understanding,
        # concrete must_show elements, strict avoid tags, and 3-4 high-converting search queries.
        has_rich_plan = bool(
            scene_plan and (
                (scene_plan.get("must_show") and len(scene_plan.get("must_show")) > 0)
                or (scene_plan.get("avoid") and len(scene_plan.get("avoid")) > 0)
                or len(scene_plan.get("search_queries") or scene_plan.get("search_keywords") or []) > 1
                or scene_plan.get("custom_image_path")
            )
        )
        if has_rich_plan:
            normalized_plan = {
                "subject": str(scene_plan.get("subject") or "").strip(),
                "action": str(scene_plan.get("action") or "").strip(),
                "environment": str(scene_plan.get("environment") or "").strip(),
                "must_show": [str(v).strip() for v in scene_plan.get("must_show", []) if str(v).strip()],
                "avoid": [str(v).strip() for v in scene_plan.get("avoid", []) if str(v).strip()],
                "search_queries": [str(q).strip() for q in scene_plan.get("search_queries", []) if str(q).strip()][:4],
            }
            q_info = {
                "primary_query": normalized_plan["search_queries"][0] if normalized_plan["search_queries"] else normalized_plan["subject"],
                "alternative_query": normalized_plan["search_queries"][1] if len(normalized_plan["search_queries"]) > 1 else normalized_plan["subject"],
                "mood_query": normalized_plan["search_queries"][2] if len(normalized_plan["search_queries"]) > 2 else "cinematic dramatic",
                "negative_tags": normalized_plan["avoid"],
                "scene_plan": normalized_plan,
            }
        else:
            q_info = self.generate_smart_queries(scene_text, title, scene_index)
            # If the upstream caller provided a single query or subject, retain it as an alternative search angle
            if scene_plan and q_info.get("scene_plan"):
                up_q = [str(q).strip() for q in (scene_plan.get("search_queries") or scene_plan.get("search_keywords") or []) if str(q).strip()]
                for q in up_q:
                    if q and q.lower() not in {s.lower() for s in q_info["scene_plan"].get("search_queries", [])}:
                        q_info["scene_plan"].setdefault("search_queries", []).append(q)
        scene_plan = q_info.get("scene_plan", {})
        queries = scene_plan.get("search_queries") or [
            q_info.get("primary_query", ""),
            q_info.get("alternative_query", ""),
            q_info.get("mood_query", ""),
        ]
        subj_name = scene_plan.get("subject", "Concept")
        print_info(f"[*] Visual Intelligence: Scene #{scene_index+1} Subject: '{subj_name}' | Searching: {queries[:3]}...")

        # Step A.2: Priority YouTube Shorts Harvester for Real Characters / Celebrities / Viral Topics / Heritage Sites
        char_hint = character_hint or getattr(self, "current_character_hint", None)
        v_mode = str(getattr(self, "visual_mode", "")).strip().lower()
        is_viral_mode = v_mode in ("viral_character", "youtube", "hybrid")
        combined_text = f"{title.lower()} {scene_text.lower()}"
        is_heritage_site = any(
            k in combined_text for k in (
                "mandir", "temple", "मंदिर", "kailasa", "कैलाश", "lepakshi", "लेपाक्षी",
                "ram setu", "राम सेतु", "dwarka", "द्वारका", "pillar", "स्तंभ", "khambha",
                "खंभा", "ellora", "एलोरा", "konark", "कोणार्क", "hampi", "हम्पी",
                "brihadeeswarar", "बृहदेश्वर", "padmanabha", "पद्मनाभ", "puri", "jagannath",
                "kedarnath", "somnath", "ajanta", "अजंता", "khajuraho", "खजुराहो",
                "varanasi", "काशी", "ghat", "घाट", "harappa", "हड़प्पा", "mohenjo", "मोहनजोदड़ो",
                "archaeol", "heritage", "monument", "स्मारक", "fort", "किला"
            )
        )

        if allow_youtube_fallback and (char_hint or is_viral_mode or is_heritage_site):
            try:
                from autotube.media.youtube_harvester import YouTubeHarvester
                yt_h = YouTubeHarvester()
                yt_out = STOCK_CACHE_DIR / f"yt_{slug}_scene_{scene_index+1}_{random.randint(100, 999)}.mp4"
                subj_hint = scene_plan.get("subject") if scene_plan else None
                clean_subj = re.sub(r"[^a-zA-Z0-9\s]", " ", str(subj_hint or (queries[0] if queries else ""))).strip()
                if is_heritage_site:
                    query_cand = f"{title} {clean_subj} 4k footage" if (title and clean_subj) else (f"{clean_subj} 4k footage" if clean_subj else f"{title} real footage")
                else:
                    query_cand = f"{char_hint} {clean_subj}" if (char_hint and clean_subj) else (f"{clean_subj} 4k footage" if clean_subj else title)
                print_info(f"   🎯 [YouTube Priority] Sourcing authentic real footage for scene {scene_index+1} ('{query_cand}')...")
                yt_asset = yt_h.acquire_clip_for_scene(
                    query_or_url=query_cand,
                    output_path=yt_out,
                    orientation=orientation,
                    duration=max(4.0, float(scene_duration or 4.5) + 0.5),
                    scene_index=scene_index,
                    character_hint=char_hint or title
                )
                if yt_asset and yt_asset.exists() and yt_asset.stat().st_size > 20000:
                    qa_yt = self.visual_quality_gate.verify(yt_asset, scene_text, scene_plan)
                    if qa_yt.get("accepted") and self._record_asset_fingerprint(yt_asset, label="YouTubeFootage"):
                        print_success(f"   🛡️ [YouTube Footage Secured] Scene {scene_index+1} verified clip: {yt_asset.name}")
                        return yt_asset
                    print_warning(f"   ⚠️ [YouTube Priority QA Rejected] Scene {scene_index+1}: {yt_asset.name} ({qa_yt.get('reason')})")
                    try:
                        yt_asset.unlink(missing_ok=True)
                    except Exception:
                        pass
            except Exception as yt_err:
                print_warning(f"   ⚠️ YouTube priority fetch notice: {yt_err}")

        # Step B: Parallel Search across Mixkit, Coverr, Pexels, Pixabay
        candidates = self.gather_candidates(queries=queries, orientation=orientation)
        print_info(f"[*] Aggregated {len(candidates)} video candidates across Mixkit, Coverr, Pexels, Pixabay & NASA where relevant.")

        # Step C: AI Semantic Ranking & Coverage Calculation
        winner = self.rank_and_select(candidates, scene_text, q_info, orientation=orientation)

        # Step D: Download best video candidate (Never discard a real video for a static image!)
        # Metadata is a ranking signal, NOT a hard gate.
        # A stock clip can visually match the scene even when its title/tags do not
        # contain every semantic term. Frame-level QA is the authoritative gate.
        ranked_candidates = sorted(
            candidates,
            key=lambda c: float(c.get("score", -9999)),
            reverse=True,
        )
        if winner:
            ranked_candidates = [winner] + [c for c in ranked_candidates if c is not winner]

        # Inspect top 4 candidates (not 12), saving minutes of download and Gemini vision time.
        for cand in ranked_candidates[:4]:
            cand_id = cand.get("id")
            if not cand_id or self._is_used(cand_id):
                continue

            # Topic sanity check: reject contradictory footage before downloading
            cand_title = (cand.get("title") or "").lower()
            cand_tags = " ".join(cand.get("tags", [])).lower()
            combined_desc = f"{cand_title} {cand_tags}"

            is_space_scene = any(k in scene_text.lower() or k in subj_name.lower() for k in ("space", "antariksh", "galaxy", "universe", "planet", "stars", "cosmos", "black hole", "singularity", "horizon", "lensing"))
            if is_space_scene and any(bad in combined_desc for bad in ("forest", "autumn", "leaves", "trees", "flowers", "kitchen", "office", "bedroom", "shopping", "traffic", "car ", "dog", "cat")):
                print_warning(f"   ⚠️ Skipping contradictory clip '{cand.get('title', '')[:40]}' for space scene.")
                continue

            is_nature_or_science = any(k in scene_text.lower() or k in subj_name.lower() for k in ("squid", "ocean", "deep sea", "animal", "wildlife", "falcon", "cheetah", "nature", "science", "biology", "history", "temple", "abyss", "marine"))
            if is_nature_or_science and not any(k in scene_text.lower() for k in ("food", "recipe", "cook", "restaurant", "dish", "meal", "kitchen", "culinary")):
                if any(bad in combined_desc for bad in ("grilled", "skewer", "barbecue", "bbq", "cooking", "recipe", "dish", "restaurant", "kitchen", "street food", "delicacy", "roasting", "charcoal grill")):
                    print_warning(f"   ⚠️ Skipping food/cooking clip '{cand.get('title', '')[:40]}' for non-food scene.")
                    continue

            ai_conf = cand.get("ai_confidence")
            metadata_coverage = int(cand.get("visual_coverage_pct", 0))

            if ai_conf is not None and ai_conf < 30 and metadata_coverage < 20:
                print_warning(f"   ⚠️ Skipping low-relevance clip '{cand.get('title', '')[:40]}' (Confidence: {ai_conf}%, Coverage: {metadata_coverage}%).")
                continue
            if float(cand.get("score", 0)) < 0 and metadata_coverage < 20:
                print_warning(f"   ⚠️ Skipping negative-score clip '{cand.get('title', '')[:40]}' (Score: {cand.get('score')}).")
                continue

            if metadata_coverage < 50:
                print_info(
                    f"   🔎 Metadata coverage {metadata_coverage}% for '{cand.get('title', '')[:45]}'; "
                    "sending to frame QA because metadata is not authoritative."
                )
            if ai_conf is not None and int(ai_conf) < 75:
                print_info(
                    f"   🔎 AI metadata confidence {ai_conf}% for '{cand.get('title', '')[:45]}'; "
                    "sending to frame QA before rejecting."
                )

            downloaded = self.download_candidate(cand, slug)
            if not downloaded or not downloaded.exists() or downloaded.stat().st_size <= 50000:
                continue

            qa = self.visual_quality_gate.verify(downloaded, scene_text, scene_plan)
            # Resilient fallback: if Gemini Vision API suffered a transient 503/unavailable error,
            # don't drop a high-scoring candidate (confidence >= 75% & coverage >= 60%) into an infinite rejection loop.
            if not qa.get("accepted") and qa.get("mode") == "frame_qa_transient_error":
                ai_conf = int(cand.get("ai_confidence") or 0)
                cov = int(cand.get("visual_coverage_pct") or 0)
                score_val = float(cand.get("score") or 0)
                if (ai_conf >= 75 and cov >= 60) or (
                    cand.get("heuristic_pick") and score_val >= 35.0 and cov >= 50
                ):
                    used_score = f"Confidence: {ai_conf}%" if ai_conf else f"Heuristic Score: {score_val}"
                    print_warning(
                        f"   ⚡ [Frame QA Fallback] Scene {scene_index+1}: Gemini vision service unavailable (429/503/timeout). "
                        f"Approving high-relevance clip '{cand.get('title', '')[:45]}' ({used_score}, Coverage: {cov}%)."
                    )
                    qa["accepted"] = True
                    qa["confidence"] = ai_conf or min(88, max(70, int(round(score_val))))
                    qa["coverage"] = cov
                    qa["reason"] = f"Approved via fallback ({used_score}, Coverage: {cov}%)"

            if qa.get("accepted"):
                cand["frame_qa"] = qa
                print_success(
                    f"   🎬 [Frame QA Approved] Scene {scene_index+1}: "
                    f"'{cand.get('title', '')[:55]}' (Confidence: {qa.get('confidence')}%, Coverage: {qa.get('coverage')}%) - {qa.get('reason', '')}"
                )
                if progress_callback:
                    try:
                        progress_callback(
                            55 + int((scene_index / 6) * 18),
                            f"🎬 [Frame QA Approved] Scene {scene_index+1}: '{cand.get('title', '')[:40]}' (Score: {qa.get('confidence')}%)",
                        )
                    except Exception:
                        pass
                return downloaded

            viol_str = f" [Violations: {', '.join(qa.get('violations', []))}]" if qa.get("violations") else ""
            print_warning(
                f"   ⚠️ [Frame QA Rejected] Scene {scene_index+1}: "
                f"'{cand.get('title', '')[:55]}' -> {qa.get('reason', 'visual mismatch')}{viol_str}"
            )
            if progress_callback:
                try:
                    progress_callback(
                        55 + int((scene_index / 6) * 18),
                        f"⚠️ [Frame QA Rejected] Scene {scene_index+1}: '{cand.get('title', '')[:35]}' ({qa.get('reason', 'visual mismatch')[:45]})",
                    )
                except Exception:
                    pass

        # Step D.2: If stock clips from Pexels/Pixabay were rejected or lack relevance, source authentic YouTube Shorts clip!
        if allow_youtube_fallback:
            try:
                from autotube.media.youtube_harvester import YouTubeHarvester
                yt_h = YouTubeHarvester()
                yt_out = STOCK_CACHE_DIR / f"yt_{slug}_scene_{scene_index+1}_{random.randint(100, 999)}.mp4"
                yt_q = queries[0] if queries else (subj_name or title)
                print_info(f"   🛡️ [YouTube Harvester Active] Sourcing authentic real clip for scene {scene_index+1}: '{yt_q}'...")
                yt_asset = yt_h.acquire_clip_for_scene(
                    query_or_url=yt_q,
                    output_path=yt_out,
                    orientation=orientation,
                    duration=max(4.0, float(scene_duration or 4.5) + 0.5),
                    scene_index=scene_index,
                    character_hint=char_hint or title
                )
                if yt_asset and yt_asset.exists() and yt_asset.stat().st_size > 20000:
                    qa = self.visual_quality_gate.verify(yt_asset, scene_text, scene_plan)
                    if qa.get("accepted"):
                        if self._record_asset_fingerprint(yt_asset, label="YouTubeShortsScene"):
                            print_success(f"   🛡️ [YouTube Footage Secured] Scene {scene_index+1} acquired anti-copyright clip: {yt_asset.name}")
                            return yt_asset
                    else:
                        print_warning(f"   ⚠️ [YouTube Fallback QA Rejected] Scene {scene_index+1}: {yt_asset.name} rejected ({qa.get('reason')}).")
                        try:
                            yt_asset.unlink(missing_ok=True)
                        except Exception:
                            pass
            except Exception as yt_err:
                print_warning(f"   ⚠️ YouTube fallback notice: {yt_err}")

        # Step E: Authentic archival proof is opt-in and scene-indexed.
        if allow_archival_fallback and archival_pool and scene_index < len(archival_pool):
            arch_pick = archival_pool[scene_index]
            if arch_pick.exists():
                print_info(f"   📜 Using scene-indexed archival fallback: {arch_pick.name}")
                return arch_pick

        # Step F: Fall back to a scene-specific AI visual rather than unrelated stock footage.
        if allow_ai_fallback:
            must_show_str = ", ".join(scene_plan.get("must_show", []))
            ai_prompt = f"{scene_plan.get('subject', q_info.get('primary_query'))}, {scene_plan.get('action', '')}, {must_show_str}, {scene_plan.get('environment', '')}, cinematic 8k, hyperrealistic movie still, dramatic volumetric lighting, IMAX documentary"
            print_info(f"   🎨 Generating photorealistic cinematic AI visual for: '{ai_prompt[:70]}...'")
            ai_path = STOCK_CACHE_DIR / f"ai_{slug}_{scene_index}_{random.randint(100, 999)}.jpg"
            ai_img = self.ai_visuals.generate_image(
                prompt=ai_prompt,
                output_path=ai_path,
                width=target_w,
                height=target_h,
                style="cinematic",
            )
            if ai_img and ai_img.exists() and ai_img.stat().st_size > 5000:
                qa = self.visual_quality_gate.verify(ai_img, scene_text, scene_plan)
                if qa.get("accepted"):
                    return ai_img
                print_warning(f"   ⚠️ Frame QA rejected AI visual for scene {scene_index+1}: {qa.get('reason', 'visual mismatch')}")

            # Scene-specific photo is acceptable because its query is tied to this scene.
            photo_query = q_info.get("primary_query") or (queries[0] if queries else "")
            if photo_query:
                photo_pick = self.pexels_fetcher.get_scene_photo(
                    photo_query,
                    orientation=orientation,
                    scene_index=scene_index,
                )
                if photo_pick and photo_pick.exists():
                    return photo_pick

        # Step G: YouTube Shorts Anti-Copyright Fallback (For characters, specific subjects, or unstocked scenes)
        if allow_youtube_fallback:
            try:
                from autotube.media.youtube_harvester import YouTubeHarvester
                yt_h = YouTubeHarvester()
                yt_out = STOCK_CACHE_DIR / f"yt_{slug}_scene_{scene_index+1}_{random.randint(100, 999)}.mp4"

                subj_hint = scene_plan.get("subject") if scene_plan else None
                char_hint = character_hint or getattr(self, "current_character_hint", None) or title
                query_cand = subj_hint or q_info.get("primary_query") or (queries[0] if queries else title)

                print_info(f"   🛡️ [YouTube Shorts Fallback] Searching viral clip for scene {scene_index+1} ('{query_cand}')...")
                yt_asset = yt_h.acquire_clip_for_scene(
                    query_or_url=query_cand,
                    output_path=yt_out,
                    orientation=orientation,
                    duration=max(4.0, float(scene_duration or 4.5) + 0.5),
                    scene_index=scene_index,
                    character_hint=char_hint
                )
                if yt_asset and yt_asset.exists() and yt_asset.stat().st_size > 20000:
                    qa = self.visual_quality_gate.verify(yt_asset, scene_text, scene_plan)
                    if qa.get("accepted"):
                        if self._record_asset_fingerprint(yt_asset, label="YouTubeShorts"):
                            print_success(f"   🛡️ [YouTube Shorts Fallback Approved] Scene {scene_index+1} acquired anti-copyright safe viral footage: {yt_asset.name} (Score: {qa.get('confidence')}%)")
                            return yt_asset
                    else:
                        print_warning(f"   ⚠️ [YouTube Shorts Fallback QA Rejected] Scene {scene_index+1}: {yt_asset.name} rejected ({qa.get('reason')}). Refusing mismatch.")
                        try:
                            yt_asset.unlink(missing_ok=True)
                        except Exception:
                            pass
            except Exception as yt_err:
                print_warning(f"   ⚠️ YouTube Shorts fallback notice: {yt_err}")

        # No generic fallback: an unrelated clip or static image would break
        # scene-to-narration integrity. Returning None intentionally lets DirectorEngine
        # continue to the dedicated NVIDIA/Pexels motion-video fallback chain.
        print_warning(
            f"   ⚠️ No validated motion footage available for scene {scene_index+1}; "
            "returning control to the motion-video fallback chain."
        )
        return None
