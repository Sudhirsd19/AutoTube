"""Pexels Video API - Search & download free HD stock video clips for scene backgrounds."""

import os
import hashlib
import requests
from pathlib import Path
from typing import Optional, List, Dict

from autotube.config import PROJECT_ROOT
from autotube.utils.console import print_info, print_success, print_warning, print_error


# Video cache directory
PEXELS_CACHE_DIR = PROJECT_ROOT / "assets" / "pexels_videos"


class PexelsVideoFetcher:
    """Search and download free HD stock videos from Pexels API."""

    API_BASE = "https://api.pexels.com/videos"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or os.getenv("PEXELS_API_KEY", "")
        PEXELS_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def is_configured(self) -> bool:
        return bool(self.api_key)

    @staticmethod
    def _select_preferred_video_file(video_files: List[Dict], orientation: str) -> Optional[Dict]:
        """Prefer 1080p HD streams over 200MB+ 4K files so Shorts downloads & CPU scaling stay fast."""
        def _rank(vf: Dict, orient_match: bool) -> tuple:
            w = int(vf.get("width") or 0)
            h = int(vf.get("height") or 0)
            primary_dim = h if orientation == "portrait" else w
            is_hd_sweet_spot = 720 <= primary_dim <= 1920
            return (1 if orient_match else 0, 1 if is_hd_sweet_spot else 0, primary_dim if is_hd_sweet_spot else -primary_dim)

        if orientation == "portrait":
            orient_matches = [vf for vf in video_files if vf.get("height", 0) > vf.get("width", 0) and vf.get("height", 0) >= 720]
        else:
            orient_matches = [vf for vf in video_files if vf.get("width", 0) >= 720]

        if orient_matches:
            return max(orient_matches, key=lambda vf: _rank(vf, True))

        hd_any = [vf for vf in video_files if vf.get("height", 0) >= 720 or vf.get("width", 0) >= 720]
        if hd_any:
            return max(hd_any, key=lambda vf: _rank(vf, False))
        return None

    def search_videos(
        self,
        query: str,
        orientation: str = "portrait",
        per_page: int = 5,
        min_duration: int = 3,
        max_duration: int = 30,
        page: int = 1,
    ) -> List[Dict]:
        """Search Pexels for videos matching the query.
        
        Returns list of video dicts with 'id', 'url', 'duration', 'width', 'height', 'download_url'.
        """
        if not self.api_key:
            print_warning("Pexels API key not set.")
            return []

        headers = {"Authorization": self.api_key}
        params = {
            "query": query,
            "orientation": orientation,
            "per_page": per_page,
            "page": max(1, int(page)),
            "size": "medium",
        }

        try:
            resp = requests.get(f"{self.API_BASE}/search", headers=headers, params=params, timeout=15)
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            print_warning(f"Pexels API error: {e}")
            return []

        results = []
        for video in data.get("videos", []):
            vid_duration = video.get("duration", 0)
            if vid_duration < min_duration or vid_duration > max_duration:
                continue

            best_file = self._select_preferred_video_file(video.get("video_files", []), orientation)

            if not best_file:
                continue

            results.append({
                "id": video["id"],
                "duration": vid_duration,
                "width": best_file.get("width", 0),
                "height": best_file.get("height", 0),
                "download_url": best_file.get("link", ""),
                "pexels_url": video.get("url", ""),
            })

        return results

    def download_video(self, download_url: str, output_path: Path) -> Optional[Path]:
        """Download a video file from URL to local path."""
        if output_path.exists() and output_path.stat().st_size > 50000:
            return output_path  # Already cached

        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            resp = requests.get(download_url, stream=True, timeout=60)
            resp.raise_for_status()
            with open(output_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 64):
                    f.write(chunk)
            if output_path.exists() and output_path.stat().st_size > 10000:
                return output_path
        except Exception as e:
            print_warning(f"Pexels download error: {e}")
        return None

    def _load_used_stock_ids(self) -> set:
        """Load used Pexels/stock IDs and cache filenames from USED_STOCK_HISTORY."""
        from autotube.media.multi_stock_aggregator import USED_STOCK_HISTORY

        used_ids = set()
        if USED_STOCK_HISTORY.exists():
            try:
                import json

                with open(USED_STOCK_HISTORY, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                    if isinstance(data, dict):
                        used_ids = {str(u) for u in data.get("used_ids", [])}
            except Exception:
                pass
        return used_ids

    def _record_used_stock_markers(self, markers: list, file_path: Optional[Path] = None) -> None:
        """Append stock IDs/filenames AND SHA-256 hash without overwriting existing history keys."""
        try:
            import json
            from autotube.media.multi_stock_aggregator import MAX_REUSE_HISTORY, USED_STOCK_HISTORY
            from autotube.utils.file_utils import file_sha256

            data = {"used_ids": [], "used_hashes": []}
            if USED_STOCK_HISTORY.exists():
                with open(USED_STOCK_HISTORY, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                    if isinstance(loaded, dict):
                        data.update(loaded)

            hist_ids = [str(v) for v in data.get("used_ids", [])]
            for marker in markers:
                m_str = str(marker).strip() if marker is not None else ""
                if m_str and m_str not in hist_ids:
                    hist_ids.append(m_str)

            hist_hashes = [str(v) for v in data.get("used_hashes", [])]
            if file_path and Path(file_path).is_file():
                f_hash = file_sha256(Path(file_path))
                if f_hash and f_hash not in hist_hashes:
                    hist_hashes.append(f_hash)

            USED_STOCK_HISTORY.parent.mkdir(parents=True, exist_ok=True)
            with open(USED_STOCK_HISTORY, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        **data,
                        "used_ids": hist_ids[-MAX_REUSE_HISTORY:],
                        "used_hashes": hist_hashes[-MAX_REUSE_HISTORY:],
                    },
                    fh,
                    indent=2,
                )
        except Exception:
            pass

    def get_scene_video(
        self,
        search_query: str,
        scene_index: int = 0,
        orientation: str = "portrait",
        skip_cache: bool = False,
        pick_offset: int = 0,
    ) -> Optional[Path]:
        """Search Pexels, download first matching video, cache it.
        
        Uses a hash of the query as cache key so the same query returns the same video.
        """
        if not self.is_configured():
            return None

        # Check used history to avoid repeating clips across scenes and videos
        used_ids = self._load_used_stock_ids()

        # Deterministic per-video candidate offset + unused filtering across cache & API results
        query_hash = hashlib.md5(f"{search_query}_{scene_index}".encode()).hexdigest()[:12]
        safe_name = search_query.lower().replace(" ", "_")[:35]

        # Only reuse cache when explicitly unused (neither filename nor recorded ID appears in history)
        cache_path = PEXELS_CACHE_DIR / f"{safe_name}_{scene_index}_{query_hash}.mp4"
        if not skip_cache and pick_offset == 0 and cache_path.exists() and cache_path.stat().st_size > 50000:
            if cache_path.name not in used_ids and f"cache:{cache_path.name}" not in used_ids:
                print_info(f"   [Pexels video cache hit] {cache_path.name}")
                self._record_used_stock_markers([cache_path.name], file_path=cache_path)
                return cache_path

        # Search requested orientation
        results = self.search_videos(query=search_query, orientation=orientation, per_page=15)
        # If few/no clips found in portrait, also search all orientations (shorts builder center-crops landscape videos)
        if len(results) < 2 and orientation == "portrait":
            extra_vids = self.search_videos(query=search_query, orientation="", per_page=15)
            results.extend(extra_vids)

        if not results:
            print_warning(f"   No Pexels videos found for: '{search_query}'")
            return None

        # Prioritize fresh unused videos to prevent cross-scene and cross-video repetition
        fresh_results = [r for r in results if f"pexels_{r.get('id')}" not in used_ids and str(r.get('id')) not in used_ids]
        if not fresh_results and results:
            # Paginate across Pexels pages 2..5 until fresh unused clips are found
            try:
                import inspect
                if "page" in inspect.signature(self.search_videos).parameters:
                    start_pg = 2 + (pick_offset % 3)
                    page_order = [start_pg] + [p for p in (2, 3, 4, 5) if p != start_pg]
                    for pg in page_order:
                        extra = self.search_videos(
                            query=search_query,
                            orientation=orientation,
                            per_page=15,
                            page=pg,
                        )
                        fresh_extra = [
                            r for r in (extra or [])
                            if f"pexels_{r.get('id')}" not in used_ids and str(r.get('id')) not in used_ids
                        ]
                        if fresh_extra:
                            fresh_results = fresh_extra
                            break
            except Exception:
                pass

        candidate_pool = fresh_results if fresh_results else results
        last_map = getattr(self, "_last_scene_pick", {})
        prev_pick_id = last_map.get((search_query, scene_index))
        if not fresh_results and prev_pick_id is not None and len(candidate_pool) > 1:
            rotated_pool = [r for r in candidate_pool if r.get("id") != prev_pick_id]
            if rotated_pool:
                candidate_pool = rotated_pool

        # Pick result (use scene_index + pick_offset to vary across scenes and retries)
        pick = candidate_pool[(scene_index + pick_offset) % len(candidate_pool)]
        pick_id = pick.get("id")
        if pick_id is not None:
            last_map[(search_query, scene_index)] = pick_id
            self._last_scene_pick = last_map
            uid = f"pexels_{pick_id}"
            cache_id_hash = hashlib.md5(f"{search_query}_{uid}".encode()).hexdigest()[:12]
            cache_path = PEXELS_CACHE_DIR / f"{safe_name}_{scene_index}_{pick_id}_{cache_id_hash}.mp4"
            if not skip_cache and cache_path.exists() and cache_path.stat().st_size > 50000 and uid not in used_ids:
                self._record_used_stock_markers([uid, cache_path.name], file_path=cache_path)
                return cache_path

        print_info(f"   [Pexels] Downloading: '{search_query}' ({pick['duration']}s, {pick['width']}x{pick['height']})")

        target_path = (
            PEXELS_CACHE_DIR / f"{safe_name}_{scene_index}_{query_hash}_{pick['id']}.mp4"
            if (skip_cache or pick_offset > 0)
            else cache_path
        )
        downloaded = self.download_video(pick["download_url"], target_path)
        if downloaded:
            if pick_id is not None:
                self._record_used_stock_markers([f"pexels_{pick_id}", downloaded.name], file_path=downloaded)
            size_mb = round(downloaded.stat().st_size / (1024 * 1024), 2)
            print_success(f"   [Pexels] Cached: {downloaded.name} ({size_mb} MB)")
        return downloaded

    def search_photos(
        self,
        query: str,
        orientation: str = "portrait",
        per_page: int = 5,
        page: int = 1,
    ) -> List[Dict]:
        """Search Pexels for high-res photos matching query."""
        if not self.is_configured():
            return []
        headers = {"Authorization": self.api_key}
        params = {
            "query": query,
            "orientation": orientation,
            "per_page": per_page,
            "page": max(1, int(page)),
        }
        try:
            resp = requests.get("https://api.pexels.com/v1/search", headers=headers, params=params, timeout=12)
            if resp.status_code == 200:
                data = resp.json()
                results = []
                for p in data.get("photos", []):
                    src = p.get("src", {})
                    img_url = src.get("large2x") or src.get("large") or src.get("original")
                    if img_url:
                        results.append({
                            "id": p["id"],
                            "width": p.get("width", 0),
                            "height": p.get("height", 0),
                            "download_url": img_url,
                            "photographer": p.get("photographer", ""),
                        })
                return results
        except Exception as e:
            print_warning(f"Pexels photo search error: {e}")
        return []

    def get_scene_photo(
        self,
        search_query: str,
        scene_index: int = 0,
        orientation: str = "portrait",
        skip_cache: bool = False,
        pick_offset: int = 0,
    ) -> Optional[Path]:
        """Search Pexels, download matching high-res photo, cache it."""
        if not self.is_configured():
            return None
        used_ids = self._load_used_stock_ids()
        query_hash = hashlib.md5(f"{search_query}_{scene_index}".encode()).hexdigest()[:12]
        safe_name = search_query.lower().replace(" ", "_")[:35]
        cache_path = PEXELS_CACHE_DIR / f"{safe_name}_{scene_index}_{query_hash}.jpg"
        if not skip_cache and pick_offset == 0 and cache_path.exists() and cache_path.stat().st_size > 20000:
            if cache_path.name not in used_ids:
                self._record_used_stock_markers([cache_path.name], file_path=cache_path)
                return cache_path

        results = self.search_photos(query=search_query, orientation=orientation, per_page=10)
        if not results:
            return None

        fresh_photos = [
            p for p in results
            if f"pexels_photo_{p.get('id')}" not in used_ids and str(p.get("id")) not in used_ids
        ]
        if not fresh_photos:
            import inspect
            if "page" in inspect.signature(self.search_photos).parameters:
                extra = self.search_photos(query=search_query, orientation=orientation, per_page=10, page=2 + (pick_offset % 2))
                fresh_photos = [
                    p for p in (extra or [])
                    if f"pexels_photo_{p.get('id')}" not in used_ids and str(p.get("id")) not in used_ids
                ]
        pool = fresh_photos if fresh_photos else results
        pick = pool[(scene_index + pick_offset) % len(pool)]
        pick_id = pick.get("id")
        target_path = (
            PEXELS_CACHE_DIR / f"{safe_name}_{scene_index}_{query_hash}_{pick_id}.jpg"
            if pick_id is not None
            else cache_path
        )
        if target_path.exists() and target_path.stat().st_size > 20000 and not skip_cache:
            if f"pexels_photo_{pick.get('id')}" not in used_ids:
                self._record_used_stock_markers([f"pexels_photo_{pick.get('id')}", target_path.name], file_path=target_path)
                return target_path
        try:
            resp = requests.get(pick["download_url"], timeout=20)
            if resp.status_code == 200 and len(resp.content) > 10000:
                with open(target_path, "wb") as f:
                    f.write(resp.content)
                self._record_used_stock_markers([f"pexels_photo_{pick.get('id')}", target_path.name], file_path=target_path)
                print_success(f"   [Pexels Photo] Cached: {target_path.name} ({round(len(resp.content)/(1024*1024), 2)} MB)")
                return target_path
        except Exception as e:
            print_warning(f"Pexels photo download error: {e}")
        return None



# ----- Scene keyword mapping for Alien Interview series -----

ALIEN_SCENE_KEYWORDS = {
    # Speaker-based defaults
    "nurse_default": ["vintage nurse 1940s hospital", "woman speaking microphone retro", "military nurse portrait vintage"],
    "alien_default": ["alien dark room sci-fi", "extraterrestrial close up dark", "mysterious alien eyes dark"],
    "narrator_default": ["classified documents vintage", "military briefing room retro", "top secret files desk"],
    
    # Topic-specific keywords
    "roswell_crash": ["ufo crash desert night", "flying saucer wreckage desert", "mysterious crash site desert"],
    "interrogation": ["interrogation room dark spotlight", "dark room questioning vintage", "dimly lit room mystery"],
    "military": ["military generals meeting", "army officers war room", "military briefing room vintage"],
    "space_domain": ["galaxy stars nebula space", "spaceship sci-fi cosmos", "deep space stars universe"],
    "documents": ["classified documents desk", "old typewriter papers vintage", "secret files stamped confidential"],
    "telepathy": ["mysterious energy waves dark", "psychic mind reading dark", "consciousness brain waves"],
    "prison_planet": ["earth from space dark", "planet earth atmosphere dark", "trapped earth dark moody"],
    "death_afterlife": ["soul spirit afterlife light", "mysterious light tunnel dark", "spiritual awakening light"],
    "ancient_history": ["ancient civilization ruins", "pyramids mysterious night", "archaeological discovery ancient"],
    "nuclear": ["nuclear explosion test", "atomic bomb blast vintage", "mushroom cloud explosion"],
    "eyes_macro": ["mysterious alien eyes close up", "dark eyes reflecting stars", "cosmic eyes macro dark"],
    "cliffhanger": ["suspense dark mystery shadows", "dramatic reveal dark room", "shocking discovery dark"],
}


def get_pexels_keywords_for_scene(speaker: str, visual_subject: str, scene_index: int = 0) -> str:
    """Extract the best Pexels search query for a given scene."""
    subject_lower = visual_subject.lower()
    speaker_lower = speaker.lower()
    
    # Match topic-specific keywords first
    if any(w in subject_lower for w in ("crash", "roswell", "desert", "wreckage")):
        keywords = ALIEN_SCENE_KEYWORDS["roswell_crash"]
    elif any(w in subject_lower for w in ("interrogation", "two shot", "room", "building", "hangar")):
        keywords = ALIEN_SCENE_KEYWORDS["interrogation"]
    elif any(w in subject_lower for w in ("general", "ramey", "officer", "glass", "military")):
        keywords = ALIEN_SCENE_KEYWORDS["military"]
    elif any(w in subject_lower for w in ("domain", "fleet", "starship", "cosmic", "space", "disc")):
        keywords = ALIEN_SCENE_KEYWORDS["space_domain"]
    elif any(w in subject_lower for w in ("document", "evidence", "proof", "memo", "paper", "loop", "press")):
        keywords = ALIEN_SCENE_KEYWORDS["documents"]
    elif any(w in subject_lower for w in ("telepathic", "mind", "thought", "communication")):
        keywords = ALIEN_SCENE_KEYWORDS["telepathy"]
    elif any(w in subject_lower for w in ("prison", "earth", "trap", "amnesia")):
        keywords = ALIEN_SCENE_KEYWORDS["prison_planet"]
    elif any(w in subject_lower for w in ("death", "afterlife", "soul", "spirit", "immortal")):
        keywords = ALIEN_SCENE_KEYWORDS["death_afterlife"]
    elif any(w in subject_lower for w in ("ancient", "pyramid", "civilization", "history")):
        keywords = ALIEN_SCENE_KEYWORDS["ancient_history"]
    elif any(w in subject_lower for w in ("nuclear", "atomic", "detonation", "white sands")):
        keywords = ALIEN_SCENE_KEYWORDS["nuclear"]
    elif any(w in subject_lower for w in ("eye", "macro", "stare", "cliffhanger")):
        keywords = ALIEN_SCENE_KEYWORDS["eyes_macro"]
    elif "nurse" in speaker_lower:
        keywords = ALIEN_SCENE_KEYWORDS["nurse_default"]
    elif "alien" in speaker_lower:
        keywords = ALIEN_SCENE_KEYWORDS["alien_default"]
    else:
        keywords = ALIEN_SCENE_KEYWORDS["narrator_default"]
    
    # Rotate keywords based on scene index for variety
    return keywords[scene_index % len(keywords)]
