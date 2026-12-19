"""Curated B&W Cinema Vault & Dark Noir Media Manager with Anti-Repeat Tracking."""

from __future__ import annotations

import json
import random
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from autotube.config import PROJECT_ROOT
from autotube.utils.console import print_info, print_warning


VAULT_DIR = PROJECT_ROOT / "assets" / "cinema_vault"
MANIFEST_PATH = VAULT_DIR / "manifest.json"
USED_VAULT_FILE = PROJECT_ROOT / "config" / "used_cinema_vault.json"


class CinemaVaultManager:
    """Manages verified B&W character/cinema reaction shots & dark atmospheric B-roll."""

    def __init__(self, vault_dir: Optional[Path] = None, tracker_file: Optional[Path] = None):
        self.vault_dir = vault_dir or VAULT_DIR
        self.manifest_path = self.vault_dir / "manifest.json"
        self.tracker_file = tracker_file or USED_VAULT_FILE
        self.entries: List[Dict[str, Any]] = self._load_manifest()
        self.used_recent: Dict[str, int] = self._load_used_tracker()

    def _load_manifest(self) -> List[Dict[str, Any]]:
        valid_entries: List[Dict[str, Any]] = []
        if self.manifest_path.exists():
            try:
                data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    for item in data:
                        p = PROJECT_ROOT / str(item.get("path", ""))
                        if p.exists() and p.stat().st_size > 50_000:
                            cat = str(item.get("category") or p.parent.name)
                            if self._is_clean_bucket_entry(p.name, cat):
                                valid_entries.append({**item, "category": cat})
            except Exception as exc:
                print_warning(f"Could not read cinema vault manifest: {exc}")

        if valid_entries:
            return valid_entries

        discovered: List[Dict[str, Any]] = []
        if self.vault_dir.exists():
            for p in sorted(self.vault_dir.rglob("*.mp4")):
                cat = p.parent.name
                if not self._is_clean_bucket_entry(p.name, cat):
                    continue
                tokens = [t for t in p.stem.lower().replace("_", " ").split() if not t.isdigit()]
                discovered.append({
                    "id": f"{cat}/{p.name}",
                    "path": str(p.relative_to(PROJECT_ROOT)).replace("\\", "/"),
                    "category": cat,
                    "tags": tokens,
                    "duration": 3.0,
                    "width": 1080,
                    "height": 1920,
                    "verified_bw": True,
                })
        return discovered

    @staticmethod
    def _is_clean_bucket_entry(filename: str, category: str) -> bool:
        """Reject cross-actor filename mismatches (e.g. Joaquin inside Heath folder or Joker inside Shelby)."""
        low = (filename or "").lower()
        cat = (category or "").lower()
        if cat == "shelby" and any(m in low for m in ("joker", "bateman", "_joaq_", "_heath_")):
            return False
        if cat == "bateman" and any(m in low for m in ("joker", "shelby", "_joaq_", "_heath_")):
            return False
        if cat == "joker_heath" and any(m in low for m in ("_joaq_", "joaquin", "shelby", "bateman")):
            return False
        if cat == "joker_joaquin" and any(m in low for m in ("_heath_", "shelby", "bateman")):
            return False
        return True

    @staticmethod
    def _resolve_target_characters(character_hint: Optional[str]) -> tuple[List[str], bool]:
        """Resolve UI/pipeline character selection cleanly without mixing Heath Ledger & Joaquin Phoenix."""
        hint_low = (character_hint or "").lower().strip()
        all_chars = ["joker_heath", "joker_joaquin", "shelby", "bateman"]
        if any(k in hint_low for k in ("joker_joaquin", "joaquin", "arthur fleck")):
            return ["joker_joaquin"], True
        if any(k in hint_low for k in ("joker_heath", "heath", "dark knight")) or hint_low == "joker" or "joker" in hint_low:
            return ["joker_heath"], True
        if any(k in hint_low for k in ("bateman", "american psycho", "bale")):
            return ["bateman"], True
        if any(k in hint_low for k in ("shelby", "peaky", "cillian")):
            return ["shelby"], True
        if any(k in hint_low for k in ("dark_mindset", "mixed", "psychology", "mind control", "social", "silent power")):
            return ["bateman", "shelby", "joker_heath", "joker_joaquin"], False
        return all_chars, False

    def _load_used_tracker(self) -> Dict[str, Dict[str, Any]]:
        if self.tracker_file.exists():
            try:
                data = json.loads(self.tracker_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    out: Dict[str, Dict[str, Any]] = {}
                    for k, v in data.items():
                        if isinstance(v, dict):
                            out[str(k)] = {
                                "last_used": int(v.get("last_used", 0)),
                                "use_count": int(v.get("use_count", 1)),
                                "last_offset": float(v.get("last_offset", 0.0)),
                            }
                        else:
                            out[str(k)] = {"last_used": int(v or 0), "use_count": 1, "last_offset": 0.0}
                    return out
            except Exception:
                pass
        return {}

    def mark_used(self, clip_ids: List[str], offsets: Optional[Dict[str, float]] = None) -> None:
        now_ts = int(time.time())
        offsets = offsets or {}
        for cid in clip_ids:
            prev = self.used_recent.get(cid, {})
            prev_cnt = int(prev.get("use_count", 0)) if isinstance(prev, dict) else 0
            self.used_recent[cid] = {
                "last_used": now_ts,
                "use_count": prev_cnt + 1,
                "last_offset": round(float(offsets.get(cid, 0.0)), 2),
            }
        try:
            self.tracker_file.parent.mkdir(parents=True, exist_ok=True)
            sorted_items = sorted(
                self.used_recent.items(),
                key=lambda x: x[1].get("last_used", 0) if isinstance(x[1], dict) else int(x[1] or 0),
                reverse=True,
            )[:600]
            self.tracker_file.write_text(json.dumps(dict(sorted_items), indent=2), encoding="utf-8")
        except Exception:
            pass

    def _usage_stats(self, cid: str, now_ts: int, cooldown_sec: int) -> tuple[int, int, bool, float]:
        rec = self.used_recent.get(cid)
        if not rec:
            return 0, 0, False, 0.0
        if isinstance(rec, dict):
            ts = int(rec.get("last_used", 0))
            cnt = int(rec.get("use_count", 1))
            off = float(rec.get("last_offset", 0.0))
        else:
            ts = int(rec or 0)
            cnt = 1
            off = 0.0
        return cnt, ts, (now_ts - ts) < cooldown_sec, off

    def count_fresh_clips(self, character_hint: Optional[str] = None, cooldown_hours: int = 48) -> int:
        """Count clips in the resolved actor pool that were never used or outside cooldown."""
        target_chars, _ = self._resolve_target_characters(character_hint)
        now_ts = int(time.time())
        cooldown_sec = cooldown_hours * 3600
        fresh = 0
        for item in self.entries:
            if item.get("category") in target_chars:
                cnt, _, is_recent, _ = self._usage_stats(item["id"], now_ts, cooldown_sec)
                if cnt == 0 or not is_recent:
                    fresh += 1
        return fresh

    def register_new_clips(self, new_entries: List[Dict[str, Any]]) -> None:
        """Append newly harvested verified clips to memory and manifest.json."""
        if not new_entries:
            return
        existing_ids = {e["id"] for e in self.entries}
        added = 0
        for item in new_entries:
            if item.get("id") and item["id"] not in existing_ids:
                self.entries.append(item)
                existing_ids.add(item["id"])
                added += 1
        if added > 0:
            try:
                self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
                self.manifest_path.write_text(json.dumps(self.entries, indent=2), encoding="utf-8")
                print_info(f"📚 [CinemaVault] Manifest updated (+{added} fresh verified clips, total={len(self.entries)}).")
            except Exception as exc:
                print_warning(f"Could not save manifest update: {exc}")

    @staticmethod
    def _clip_source_group(item: Dict[str, Any]) -> str:
        """Group multi-cut slices from the same underlying source video (e.g. tommy_shelby_short__sc_01..22)."""
        raw_id = str(item.get("id") or item.get("path") or "")
        stem = raw_id.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
        if "__" in stem:
            return stem.split("__", 1)[0]
        parts = stem.rsplit("_", 1)
        if len(parts) == 2 and parts[1].isdigit():
            return parts[0]
        return stem

    def _score_vault_candidate(
        self,
        item: Dict[str, Any],
        *,
        target_chars: List[str],
        want_stock: bool,
        scene_kws: Set[str],
        now_ts: int,
        cooldown_sec: int,
        used_groups: Dict[str, int],
        prefer_character_bonus: int = 90,
    ) -> tuple[float, bool, int, float]:
        """Score a candidate prioritizing never-used, least-used, oldest, and distinct-source clips."""
        cid = str(item.get("id") or "")
        cat = str(item.get("category") or "noir_stock")
        is_stock = (cat == "noir_stock")
        use_cnt, last_ts, is_recent, prev_off = self._usage_stats(cid, now_ts, cooldown_sec)

        score = 0.0
        if want_stock and is_stock:
            score += prefer_character_bonus
        elif not want_stock and cat in target_chars:
            score += prefer_character_bonus - target_chars.index(cat) * 6
        elif not want_stock and is_stock:
            score -= 45

        item_tags = {str(t).lower() for t in (item.get("tags") or [])}
        score += len(scene_kws & item_tags) * 14

        # Uncapped use-count penalty so over-played clips never tie fresh/less-used ones
        score -= use_cnt * 120

        # Strong recency decay so clips used recently drop cleanly below older ones
        if not is_recent:
            score += 260
        else:
            rem_sec = max(0, cooldown_sec - max(0, now_ts - last_ts))
            score -= max(60, min(650, int(rem_sec / 180)))

        # Avoid stacking consecutive cuts from the exact same harvested/sliced video file
        grp = self._clip_source_group(item)
        score -= used_groups.get(grp, 0) * 180

        return score + random.uniform(0, 4), is_recent, use_cnt, prev_off

    def select_clips_for_scenes(
        self,
        scene_count: int,
        keywords_per_scene: Optional[List[List[str]]] = None,
        character_hint: Optional[str] = None,
        prefer_mix: bool = True,
    ) -> List[Dict[str, Any]]:
        """Pick distinct, freshly rotated clips from vault matching strict single character & dark stock mood."""
        if not self.entries:
            return []

        target_chars, strict_lock = self._resolve_target_characters(character_hint)
        used_this_video: Set[str] = set()
        used_groups: Dict[str, int] = {}
        now_ts = int(time.time())
        cooldown_sec = 48 * 3600

        chosen: List[Dict[str, Any]] = []
        used_offsets: Dict[str, float] = {}
        for idx in range(scene_count):
            scene_kws = set(w.lower() for w in (keywords_per_scene[idx] if keywords_per_scene and idx < len(keywords_per_scene) else []))
            want_stock = prefer_mix and (idx % 3 == 2)

            scored: List[tuple] = []
            for item in self.entries:
                cid = item["id"]
                if cid in used_this_video:
                    continue
                cat = item.get("category", "noir_stock")
                if strict_lock and cat != "noir_stock" and cat not in target_chars:
                    continue
                score, _, _, prev_off = self._score_vault_candidate(
                    item,
                    target_chars=target_chars,
                    want_stock=want_stock,
                    scene_kws=scene_kws,
                    now_ts=now_ts,
                    cooldown_sec=cooldown_sec,
                    used_groups=used_groups,
                    prefer_character_bonus=45,
                )
                scored.append((score, item, prev_off))

            if not scored:
                used_this_video.clear()
                pool = [
                    it for it in self.entries
                    if (not strict_lock or it.get("category") == "noir_stock" or it.get("category") in target_chars)
                ] or self.entries
                scored = [(random.uniform(0, 10), item, 0.0) for item in pool]

            scored.sort(key=lambda x: x[0], reverse=True)
            _, pick, prev_off = scored[0]
            dur = float(pick.get("duration") or 3.0)
            alt_off = round((prev_off + 1.1) % max(0.5, dur - 2.0), 2) if dur > 2.8 else 0.0
            used_this_video.add(pick["id"])
            grp = self._clip_source_group(pick)
            used_groups[grp] = used_groups.get(grp, 0) + 1
            used_offsets[pick["id"]] = alt_off
            chosen.append({**pick, "abs_path": PROJECT_ROOT / pick["path"], "start_offset": alt_off, "source_group": grp})

        self.mark_used([c["id"] for c in chosen], offsets=used_offsets)
        print_info(f"🎞️ [CinemaVault] Selected {len(chosen)} unique noir/cinema cuts (chars={target_chars}, strict={strict_lock}).")
        return chosen

    def select_clips_to_fill_duration(
        self,
        total_duration: float,
        keywords_per_scene: Optional[List[List[str]]] = None,
        character_hint: Optional[str] = None,
        stock_speed: float = 0.80,
        min_cut: float = 1.85,
        max_cut: float = 3.40,
    ) -> List[Dict[str, Any]]:
        """Select 100% unique cuts whose natural un-looped durations sum to total_duration.

        - Character cuts run at 1.0x normal speed and never mix different actors when locked.
        - B-roll noir_stock footage runs at stock_speed (e.g. 0.80x subtle slow motion) and never loops.
        - Unused & least-used clips are strictly prioritized with varied start offsets on repeat.
        """
        if not self.entries:
            return []

        target_chars, strict_lock = self._resolve_target_characters(character_hint)
        used_this_video: Set[str] = set()
        used_groups: Dict[str, int] = {}
        now_ts = int(time.time())
        cooldown_sec = 48 * 3600

        chosen: List[Dict[str, Any]] = []
        used_offsets: Dict[str, float] = {}
        remaining = float(total_duration)
        idx = 0
        # Open with character hook, then alternate 1 character : 1 slow-mo noir footage
        while remaining > 0.15 and idx < 40:
            want_stock = (idx % 2 == 1)
            scene_kws = set(
                w.lower()
                for w in (
                    keywords_per_scene[idx % len(keywords_per_scene)]
                    if keywords_per_scene
                    else []
                )
            )
            min_needed_raw = max(min_cut, remaining if remaining < min_cut else min_cut)
            candidates = []
            for item in self.entries:
                cid = item["id"]
                if cid in used_this_video:
                    continue
                cat = item.get("category", "noir_stock")
                is_stock = (cat == "noir_stock")
                # Strict character lock: NEVER switch to a different actor when a specific character is chosen
                if strict_lock and not is_stock and cat not in target_chars:
                    continue
                spd = stock_speed if is_stock else 1.0
                raw_dur = float(item.get("duration") or 0.0)
                eff_max = max(0.0, (raw_dur / spd) - 0.05)
                if eff_max < min(1.75, min_needed_raw):
                    continue
                score, is_recent, use_cnt, prev_off = self._score_vault_candidate(
                    item,
                    target_chars=target_chars,
                    want_stock=want_stock,
                    scene_kws=scene_kws,
                    now_ts=now_ts,
                    cooldown_sec=cooldown_sec,
                    used_groups=used_groups,
                    prefer_character_bonus=90,
                )
                candidates.append((score, item, is_stock, spd, eff_max, prev_off, raw_dur, is_recent and use_cnt > 0))

            if not candidates:
                # Prefer least-recent clip of the SAME character/stock rather than crossing actors
                for item in self.entries:
                    if item["id"] in used_this_video:
                        continue
                    cat = item.get("category", "noir_stock")
                    if strict_lock and cat != "noir_stock" and cat not in target_chars:
                        continue
                    is_stock = (cat == "noir_stock")
                    spd = stock_speed if is_stock else 1.0
                    raw_dur = float(item.get("duration") or 2.0)
                    eff_max = max(0.5, (raw_dur / spd) - 0.05)
                    score, is_recent, use_cnt, prev_off = self._score_vault_candidate(
                        item,
                        target_chars=target_chars,
                        want_stock=want_stock,
                        scene_kws=scene_kws,
                        now_ts=now_ts,
                        cooldown_sec=cooldown_sec,
                        used_groups=used_groups,
                        prefer_character_bonus=90,
                    )
                    candidates.append((score, item, is_stock, spd, eff_max, prev_off, raw_dur, is_recent and use_cnt > 0))
                if not candidates:
                    used_this_video.clear()
                    continue

            candidates.sort(key=lambda x: x[0], reverse=True)
            _, pick, is_stock, spd, eff_max, prev_off, raw_dur, is_exhausted = candidates[0]

            if remaining <= eff_max and remaining <= max_cut + 0.8:
                cut_dur = round(remaining, 3)
            else:
                cut_dur = round(min(max_cut, eff_max), 3)
                # Avoid awkward tiny leftover < 1.8s on final beat
                leftover = round(remaining - cut_dur, 3)
                if 0 < leftover < 1.85:
                    if cut_dur + leftover <= eff_max:
                        cut_dur = round(remaining, 3)
                    else:
                        cut_dur = round(max(1.80, cut_dur - (1.85 - leftover)), 3)

            # Vary sub-clip start_offset if source clip is long enough for alternative framing
            needed_raw = cut_dur * spd
            slack_raw = max(0.0, raw_dur - needed_raw - 0.1)
            start_offset = round((prev_off + 0.9) % slack_raw, 2) if slack_raw >= 0.8 else 0.0

            used_this_video.add(pick["id"])
            grp = self._clip_source_group(pick)
            used_groups[grp] = used_groups.get(grp, 0) + 1
            used_offsets[pick["id"]] = start_offset
            chosen.append({
                **pick,
                "abs_path": PROJECT_ROOT / pick["path"],
                "speed_factor": spd,
                "assigned_duration": cut_dur,
                "is_stock_footage": is_stock,
                "start_offset": start_offset,
                "is_exhausted_repeat": is_exhausted,
                "source_group": grp,
            })
            remaining = round(remaining - cut_dur, 3)
            idx += 1

        self.mark_used([c["id"] for c in chosen], offsets=used_offsets)
        print_info(f"🎞️ [CinemaVault] Selected {len(chosen)} unique zero-loop cuts (chars={target_chars}, strict={strict_lock}, stock_speed={stock_speed:.2f}x).")
        return chosen
