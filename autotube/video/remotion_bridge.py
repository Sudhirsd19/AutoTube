"""OpenMontage Remotion Bridge for AutoTube.

Orchestrates ultra-realistic video generation combining:
1. OpenMontage Gemini 3.8 Flash TTS for natural human voiceover.
2. AutoTube MultiStockAggregator for exact-matched video clips from Pexels, Pixabay, Mixkit.
3. OpenMontage Remotion Engine for high-end kinetic motion graphics & 9:16 vertical reels.
"""

import os
import sys
import re
import json
import time
import shutil
import hashlib
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable

from autotube.config import PROJECT_ROOT, get_config
from autotube.utils.console import print_info, print_success, print_warning, print_error
from autotube.utils.file_utils import sanitize_filename
from autotube.utils.ffmpeg_helper import get_media_duration, get_media_dimensions
from autotube.voice.gemini_tts import GeminiTTSEngine
from autotube.media.multi_stock_aggregator import MultiStockAggregator

OPENMONTAGE_DIR = Path(
    os.getenv("OPENMONTAGE_DIR", "")
) if os.getenv("OPENMONTAGE_DIR") else (
    Path("/home/opc/OpenMontage") if Path("/home/opc/OpenMontage").exists()
    else (PROJECT_ROOT.parent / "OpenMontage" if (PROJECT_ROOT.parent / "OpenMontage").exists()
    else (PROJECT_ROOT / "remotion-composer" if (PROJECT_ROOT / "remotion-composer").exists()
    else Path(r"D:\OpenMontage")))
)

def get_remotion_dir() -> Path:
    env_dir = os.getenv("OPENMONTAGE_DIR")
    if env_dir:
        p = Path(env_dir)
        if (p / "remotion-composer").exists():
            return p / "remotion-composer"
        if (p / "package.json").exists():
            return p

    candidates = [
        Path("/home/opc/OpenMontage/remotion-composer"),
        Path("/home/opc/AutoTube/remotion-composer"),
        PROJECT_ROOT.parent / "OpenMontage" / "remotion-composer",
        PROJECT_ROOT / "remotion-composer",
        Path(r"D:\OpenMontage\remotion-composer"),
    ]
    for c in candidates:
        if c.exists() and (c / "package.json").exists():
            return c
    return Path(r"D:\OpenMontage\remotion-composer")

REMOTION_DIR = get_remotion_dir()
REMOTION_PUBLIC_DIR = REMOTION_DIR / "public"


class RemotionBridge:
    """Bridges AutoTube's scripting, assets, and scheduling with OpenMontage's Remotion engine."""

    def __init__(self):
        self.cfg = get_config()
        self.tts = GeminiTTSEngine()
        self.multi_stock = MultiStockAggregator()
        self.last_fb_video: Optional[Path] = None
        self.last_clean_thumb_frame: Optional[Path] = None
        self._ensure_environment()

    def _ensure_environment(self) -> None:
        """Verify Node.js and Remotion workspace are ready."""
        if not REMOTION_DIR.exists():
            raise RuntimeError(f"OpenMontage remotion-composer not found at: {REMOTION_DIR}")

        node_cmd = shutil.which("node") or shutil.which("node.exe")
        npx_cmd = shutil.which("npx.cmd") or shutil.which("npx") or shutil.which("npx.exe")

        if not node_cmd or not npx_cmd:
            raise RuntimeError("Node.js and npx are required for OpenMontage Remotion rendering.")

    @staticmethod
    def _verify_scene_qa(
        gate,
        clip_path: Path,
        scene_text: str,
        scene_plan: Dict[str, Any],
        scene_idx: int,
        source_label: str,
        min_size: int = 20000,
        unlink_on_reject: bool = False,
    ) -> bool:
        """Run Frame QA and preserve valid clips when Gemini Vision suffers transient quota/503 outages."""
        qa = gate.verify(clip_path, scene_text, scene_plan)
        if qa.get("accepted"):
            print_success(
                f"   🎬 [{source_label} Approved] Scene {scene_idx+1}: {Path(clip_path).name} "
                f"(Score: {qa.get('confidence')}%)"
            )
            return True

        if (
            qa.get("mode") == "frame_qa_transient_error"
            and Path(clip_path).exists()
            and Path(clip_path).stat().st_size > min_size
        ):
            print_warning(
                f"   ⚡ [Visual QA Transient Fallback] Scene {scene_idx+1}: {source_label} "
                f"retained ({Path(clip_path).name}) during Gemini outage: {qa.get('reason')}"
            )
            return True

        print_warning(
            f"   ⚠️ [{source_label} Rejected] Scene {scene_idx+1}: {Path(clip_path).name} rejected ({qa.get('reason')})."
        )
        if unlink_on_reject:
            try:
                Path(clip_path).unlink(missing_ok=True)
            except Exception:
                pass
        return False

    @staticmethod
    def _is_same_clip_file(path_a: Path, path_b: Path) -> bool:
        """Detect identical filenames or identical binary content without false-positiving on equal-length distinct files."""
        if path_a.name == path_b.name:
            return True
        try:
            if path_a.stat().st_size != path_b.stat().st_size:
                return False
            with open(path_a, "rb") as fa, open(path_b, "rb") as fb:
                return hashlib.sha256(fa.read(65536)).hexdigest() == hashlib.sha256(fb.read(65536)).hexdigest()
        except Exception:
            return False

    @staticmethod
    def _clip_key(path: Path) -> str:
        """Canonical string key for a clip path so Path and str never diverge in sets."""
        try:
            return str(Path(path).resolve())
        except Exception:
            return str(path)

    @classmethod
    def _is_rejected_or_duplicate(
        cls,
        cand_path: Path,
        used_clips: List[Path],
        rejected_keys: Optional[set] = None,
    ) -> bool:
        """Return True if ``cand_path`` was rejected earlier or duplicates any clip in ``used_clips``."""
        cand = Path(cand_path)
        if not cand.exists():
            return True
        if rejected_keys:
            if cand in rejected_keys or str(cand) in rejected_keys or cls._clip_key(cand) in rejected_keys:
                return True
        return any(
            ep is not None and Path(ep).exists() and cls._is_same_clip_file(cand, Path(ep))
            for ep in used_clips
        )

    @staticmethod
    def _is_facebook_platform(platform: Optional[str]) -> bool:
        return (platform or "").strip().lower() in ("facebook", "facebook_reels", "fb", "reels")

    @staticmethod
    def _resolve_fb_page_name() -> str:
        creds_file = PROJECT_ROOT / "config" / "facebook_credentials.json"
        if creds_file.exists():
            try:
                data = json.loads(creds_file.read_text(encoding="utf-8-sig"))
                raw_name = str(data.get("page_name") or "").strip()
                if raw_name == "CosmoCronicle":
                    return "CosmoChronicle"
                if raw_name:
                    return raw_name
            except Exception:
                pass
        return "CosmoChronicle"

    def _acquire_recovery_visual_clip(
        self,
        scene_idx: int,
        sentence: str,
        scene_plan: Dict[str, Any],
        staging_dir: Path,
        dur_s: float,
        is_vertical: bool,
        gate: Any,
        orientation: str,
        fallback_query: str,
        title: str = "",
        rejected_paths: Optional[set] = None,
        existing_clips: Optional[List[Path]] = None,
    ) -> Optional[Path]:
        """Acquire a genuine visual clip (never solid blank color) when primary searches fail."""
        from autotube.media.visual_waterfall import _image_to_motion_clip
        from autotube.video.video_verifier import inspect_screenshot_pixels
        from autotube.media.visual_quality_gate import VisualQualityGate

        target_w = 1080 if is_vertical else 1920
        target_h = 1920 if is_vertical else 1080
        rejected_set = rejected_paths if rejected_paths is not None else set()
        used_clips = list(existing_clips or [])
        subj = str(scene_plan.get("subject") or scene_plan.get("visual_subject") or fallback_query or "documentary scene").strip()
        desc = str(scene_plan.get("description") or scene_plan.get("visual_description") or sentence or subj).strip()

        # Enrich recovery queries with narration-derived English keywords WITHOUT letting broad title words hijack a concrete subject
        extra_queries: List[str] = []
        subj_is_ascii = bool(subj) and not any("\u0900" <= c <= "\u097f" for c in subj)
        if sentence:
            try:
                from autotube.media.hindi_visual_extractor import extract_english_visual_queries
                ext_topic = subj if subj_is_ascii else (title or subj)
                ext = extract_english_visual_queries(sentence, topic=ext_topic, scene_idx=scene_idx)
                ext_subj = str(ext.get("subject") or "").strip()
                # Never overwrite a concrete Earth/ocean/geology subject with "planet Earth viewed from space"
                if ext_subj and ext_subj.lower() != subj.lower():
                    if not (subj_is_ascii and "from space" in ext_subj.lower() and "space" not in subj.lower()):
                        extra_queries.append(ext_subj)
                for eq in ext.get("search_queries") or []:
                    eq_s = str(eq or "").strip()
                    if eq_s and eq_s not in extra_queries:
                        if subj_is_ascii and "earth" in eq_s.lower() and "space" in eq_s.lower() and "space" not in subj.lower():
                            continue
                        extra_queries.append(eq_s)
            except Exception:
                pass
            try:
                if hasattr(self.multi_stock, "plan_visual_scene"):
                    planned = self.multi_stock.plan_visual_scene(
                        scene_text=sentence, title=(subj if subj_is_ascii else (title or subj)), idx=scene_idx
                    )
                    for pq in (planned or {}).get("search_queries") or []:
                        pq_s = str(pq or "").strip()
                        if pq_s and pq_s not in extra_queries:
                            extra_queries.append(pq_s)
            except Exception:
                pass

        # 1. Try caller's primary subject & search queries FIRST, then narration-derived queries
        noun_tokens = [w for w in re.findall(r"[a-zA-Z]{3,}", subj)][:2]
        vid_queries: List[str] = []
        primary_vq_sources = (
            ([subj] if subj_is_ascii else [])
            + list(scene_plan.get("search_queries") or [])
            + ([" ".join(noun_tokens)] if noun_tokens else [])
            + extra_queries
        )
        for cand_vq in primary_vq_sources:
            q_str = str(cand_vq or "").strip()
            if q_str and q_str not in vid_queries:
                vid_queries.append(q_str)

        for short_q in vid_queries[:4]:
            for pick_offset in range(2):
                try:
                    vid = self.multi_stock.pexels_fetcher.get_scene_video(
                        search_query=short_q,
                        orientation=orientation,
                        scene_index=scene_idx + 4,
                        skip_cache=True,
                        pick_offset=pick_offset,
                    )
                    if vid and Path(vid).exists():
                        vid_p = Path(vid)
                        if self._is_rejected_or_duplicate(vid_p, used_clips, rejected_set):
                            continue
                        if self._verify_scene_qa(
                            gate, vid_p, sentence, scene_plan, scene_idx,
                            source_label="Simplified Stock Recovery QA", min_size=50000, unlink_on_reject=False,
                        ):
                            return vid_p
                        rejected_set.add(self._clip_key(vid_p))
                except Exception:
                    pass

        # 2. Try photorealistic AI image or real editorial stock photo -> Ken Burns MP4 motion clip
        is_human_scene = VisualQualityGate._is_human_subject_scene(sentence, scene_plan) if hasattr(VisualQualityGate, "_is_human_subject_scene") else False
        neg_clause = "no text, no watermark" if is_human_scene else "no people, no human figure, no scuba diver, no text, no watermark"
        effective_subj = extra_queries[0] if extra_queries else subj
        ai_prompt = f"{effective_subj}, {desc[:120]}, photorealistic cinematic still, dramatic natural lighting, {neg_clause}"
        img_candidates: List[Path] = []
        seen_img_paths = set()
        try:
            ai_img_path = staging_dir / f"recovery_ai_{scene_idx+1}.jpg"
            ai_img_path.unlink(missing_ok=True)
            ai_img = self.multi_stock.ai_visuals.generate_image(
                prompt=ai_prompt,
                output_path=ai_img_path,
                width=target_w,
                height=target_h,
                style="realistic",
                allow_fallback=False,
                allow_photo_fallback=True,
            )
            if ai_img and Path(ai_img).exists() and Path(ai_img).stat().st_size > 10000:
                p_ai = Path(ai_img)
                img_candidates.append(p_ai)
                seen_img_paths.add(p_ai.resolve())
        except Exception as ai_err:
            print_warning(f"   ⚠️ Recovery AI image notice for Scene {scene_idx+1}: {ai_err}")

        photo_queries: List[str] = []
        photo_sources = (
            ([subj] if subj_is_ascii else [])
            + list(scene_plan.get("search_queries") or [])
            + [fallback_query, " ".join(noun_tokens) if noun_tokens else ""]
            + extra_queries
        )
        for cand_q in photo_sources:
            q_clean = str(cand_q or "").strip()
            if q_clean and q_clean not in photo_queries:
                photo_queries.append(q_clean)
        try:
            for q_idx, p_q in enumerate(photo_queries[:4]):
                for p_off in range(2):
                    p_img = self.multi_stock.pexels_fetcher.get_scene_photo(
                        search_query=p_q,
                        orientation=orientation,
                        scene_index=scene_idx + q_idx,
                        skip_cache=(p_off > 0),
                        pick_offset=p_off,
                    )
                    if p_img and Path(p_img).exists() and Path(p_img).stat().st_size > 10000:
                        p_path = Path(p_img)
                        if p_path not in rejected_set and p_path.resolve() not in seen_img_paths:
                            img_candidates.append(p_path)
                            seen_img_paths.add(p_path.resolve())
        except Exception:
            pass

        # Additional Pixabay photo recovery when Pexels/AI photo candidates are limited or rejected
        try:
            import requests
            pb_key = os.getenv("PIXABAY_API_KEY", "").strip()
            if pb_key and photo_queries:
                pb_orient = "vertical" if is_vertical else "horizontal"
                for pb_qi, pb_q in enumerate(photo_queries[:2]):
                    resp = requests.get(
                        "https://pixabay.com/api/",
                        params={"key": pb_key, "q": pb_q[:80], "image_type": "photo", "orientation": pb_orient, "safesearch": "true", "per_page": 6},
                        timeout=12,
                    )
                    if resp.status_code == 200:
                        for h_i, hit in enumerate((resp.json() or {}).get("hits", [])[:3]):
                            img_u = hit.get("largeImageURL") or hit.get("webformatURL")
                            if not img_u:
                                continue
                            pb_out = staging_dir / f"recovery_pb_{scene_idx+1}_{pb_qi}_{h_i}.jpg"
                            if not pb_out.exists():
                                r_img = requests.get(img_u, timeout=15)
                                if r_img.status_code == 200 and len(r_img.content) > 12000:
                                    pb_out.write_bytes(r_img.content)
                            if pb_out.exists() and pb_out.stat().st_size > 12000 and pb_out.resolve() not in seen_img_paths:
                                img_candidates.append(pb_out)
                                seen_img_paths.add(pb_out.resolve())
        except Exception:
            pass

        recovery_gate = (
            VisualQualityGate(
                min_confidence=min(72, getattr(gate, "min_confidence", 85)),
                min_coverage=min(68, getattr(gate, "min_coverage", 80)),
            )
            if isinstance(gate, VisualQualityGate)
            else gate
        )
        for img_cand in img_candidates:
            if self._is_rejected_or_duplicate(img_cand, used_clips, rejected_set):
                continue
            pix = inspect_screenshot_pixels(img_cand)
            if not pix.get("ok"):
                rejected_set.add(self._clip_key(img_cand))
                continue
            if not self._verify_scene_qa(
                recovery_gate, img_cand, sentence, scene_plan, scene_idx,
                source_label="Recovery Image QA", min_size=10000, unlink_on_reject=False,
            ):
                rejected_set.add(self._clip_key(img_cand))
                continue
            motion_out = staging_dir / f"recovery_motion_{scene_idx+1}.mp4"
            mot = _image_to_motion_clip(
                image_path=img_cand,
                output_path=motion_out,
                duration=max(3.5, dur_s + 0.5),
                fps=30,
                width=target_w,
                height=target_h,
                motion_type=scene_idx,
            )
            if mot and Path(mot).exists() and Path(mot).stat().st_size > 20000:
                print_success(f"   🎬 [Recovery Motion Ready] Scene {scene_idx+1}: {mot.name}")
                return Path(mot)

        return None

    def _prepare_staged_clip(
        self,
        src_path: Path,
        dst_path: Path,
        min_duration: float,
        is_vertical: bool,
        scene_idx: int,
        gate: Optional[Any] = None,
    ) -> Path:
        """Stage a clip guaranteed to fill target aspect ratio & >= min_duration without black cuts or EOF blanks."""
        from autotube.media.visual_waterfall import _image_to_motion_clip
        from autotube.utils.ffmpeg_helper import run_ffmpeg

        target_w = 1080 if is_vertical else 1920
        target_h = 1920 if is_vertical else 1080
        target_len = max(2.0, float(min_duration) + 0.5)

        if src_path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            mot = _image_to_motion_clip(
                image_path=src_path,
                output_path=dst_path,
                duration=target_len,
                fps=30,
                width=target_w,
                height=target_h,
                motion_type=scene_idx,
            )
            if mot and dst_path.exists() and dst_path.stat().st_size > 15000:
                return dst_path
            raise RuntimeError(f"Could not convert image {src_path.name} into motion scene {scene_idx+1}")

        src_dur = float(get_media_duration(src_path) or 0.0)
        if src_dur <= 0.0:
            # Dummy/unprobed byte stub (unit tests): stage directly without invoking ffmpeg re-encode
            shutil.copy2(src_path, dst_path)
            return dst_path

        from autotube.media.visual_quality_gate import VisualQualityGate

        clip_w, clip_h = get_media_dimensions(src_path)
        cbar = None
        crop_prefix = ""
        eff_w, eff_h = clip_w, clip_h
        try:
            cbar = (
                gate.detect_letterbox_crop(src_path)
                if (gate and hasattr(gate, "detect_letterbox_crop"))
                else VisualQualityGate.detect_letterbox_crop(src_path)
            )
            if cbar and clip_w > 0 and clip_h > 0:
                parts = [int(x) for x in cbar.split(":")]
                if len(parts) == 4 and parts[0] >= 120 and parts[1] >= 120 and (
                    parts[0] < int(clip_w * 0.96) or parts[1] < int(clip_h * 0.96)
                ):
                    eff_w, eff_h = parts[0], parts[1]
                    crop_prefix = f"crop={cbar},"
        except Exception:
            crop_prefix = ""

        need_loop = src_dur < (min_duration + 0.35)
        is_landscape_into_vertical = is_vertical and eff_w > 0 and eff_h > 0 and (eff_w / eff_h) >= 1.15
        need_res = (clip_w != target_w or clip_h != target_h or bool(crop_prefix))

        if not need_loop and not need_res and not is_landscape_into_vertical and src_path.suffix.lower() == ".mp4":
            shutil.copy2(src_path, dst_path)
            return dst_path

        print_info(
            f"   🔄 [Stage Normalize] Scene {scene_idx+1}: {clip_w}×{clip_h} (eff {eff_w}×{eff_h}, {src_dur:.1f}s) → "
            f"{target_w}×{target_h} (>= {target_len:.1f}s, landscape_fit={is_landscape_into_vertical})..."
        )
        tmp_out = dst_path.with_name(f"{dst_path.stem}_norm.mp4")
        in_args = ["-stream_loop", "-1", "-i", str(src_path)] if need_loop else ["-i", str(src_path)]

        if is_landscape_into_vertical:
            fc = (
                f"[0:v]{crop_prefix}split=2[vbg][vfg];"
                f"[vbg]scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
                f"crop={target_w}:{target_h},boxblur=24:5,eq=brightness=-0.10:saturation=1.12,setsar=1[bg];"
                f"[vfg]scale={target_w}:-2:flags=lanczos,setsar=1[fg];"
                f"[bg][fg]overlay=0:(H-h)/2:shortest=1,fps=30,format=yuv420p[outv]"
            )
            ff_args = [
                *in_args,
                "-filter_complex", fc,
                "-map", "[outv]",
                "-t", f"{target_len:.2f}",
                "-r", "30",
                "-c:v", "libx264", "-crf", "22", "-preset", "fast",
                "-an", "-movflags", "+faststart", "-y", str(tmp_out),
            ]
        else:
            vf = (
                f"{crop_prefix}"
                f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
                f"crop={target_w}:{target_h},fps=30,setsar=1,format=yuv420p"
            )
            ff_args = [
                *in_args,
                "-vf", vf,
                "-t", f"{target_len:.2f}",
                "-r", "30",
                "-c:v", "libx264", "-crf", "22", "-preset", "fast",
                "-an", "-movflags", "+faststart", "-y", str(tmp_out),
            ]

        ok_re = run_ffmpeg(ff_args, desc=f"Normalizing staged scene {scene_idx+1}")
        if ok_re and tmp_out.exists() and tmp_out.stat().st_size > 15000:
            dst_path.unlink(missing_ok=True)
            tmp_out.rename(dst_path)
            return dst_path

        raise RuntimeError(f"Failed to normalize scene clip {scene_idx+1} ({src_path.name}) to playable {target_w}x{target_h}")

    def _render_remotion_cli(
        self,
        composition_id: str,
        props_path: Path,
        output_path: Path,
        progress_callback: Optional[Callable[[int, str], None]] = None,
        is_vertical: bool = True,
        timeout: int = 600,
        **kwargs: Any,
    ) -> Path:
        """Execute Remotion headless CLI render with real-time log streaming and robust output location checks."""
        remotion_bin = REMOTION_DIR / "node_modules" / ".bin" / ("remotion.cmd" if sys.platform.startswith("win") else "remotion")
        if remotion_bin.exists():
            render_cmd = [
                str(remotion_bin),
                "render",
                "src/index.tsx",
                composition_id,
                str(output_path),
                "--props",
                str(props_path),
                "--codec",
                "h264",
            ]
        else:
            if sys.platform.startswith("win"):
                npx_cmd = shutil.which("npx.cmd") or shutil.which("npx") or "npx.cmd"
            else:
                npx_cmd = shutil.which("npx") or "npx"
            render_cmd = [
                npx_cmd,
                "remotion",
                "render",
                "src/index.tsx",
                composition_id,
                str(output_path),
                "--props",
                str(props_path),
                "--codec",
                "h264",
            ]

        # Headless Linux server optimizations & Chromium binding
        if sys.platform.startswith("linux"):
            for chrom_bin in ["/usr/bin/chromium-browser", "/usr/bin/chromium", "/usr/bin/google-chrome"]:
                if os.path.exists(chrom_bin):
                    render_cmd.extend(["--browser-executable", chrom_bin])
                    break
            render_cmd.extend(["--gl", "angle", "--enable-multiprocess-on-linux"])

        # Studio Master Quality Settings (1080x1920 Full HD, 95% JPEG Frame Fidelity)
        scale_val = str(os.getenv("REMOTION_SCALE", "1.0"))
        render_cmd.extend([
            "--scale", scale_val,
            "--jpeg-quality", "95",
        ])
        if os.getenv("REMOTION_CONCURRENCY"):
            render_cmd.extend(["--concurrency", str(os.getenv("REMOTION_CONCURRENCY"))])

        print_info(f"🚀 Executing Remotion headless render: {composition_id} -> {output_path.name}")
        process = subprocess.Popen(
            render_cmd,
            cwd=str(REMOTION_DIR),
            shell=sys.platform.startswith("win"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )

        last_progress_log = 0.0
        output_lines: List[str] = []
        if process.stdout:
            for line in iter(process.stdout.readline, ""):
                output_lines.append(line)
                clean_line = line.strip()
                if clean_line:
                    now = time.time()
                    if "Rendered" in clean_line or "Encoded" in clean_line:
                        if now - last_progress_log >= 5.0:
                            print_info(f"   ⏳ [Remotion Progress] {clean_line}")
                            last_progress_log = now
                    elif any(k in clean_line for k in ("Bundled", "Finished", "Error", "Warning")):
                        print_info(f"   ℹ️ {clean_line}")

        process.wait()
        returncode = process.returncode

        # Safety Fallback: Check if Remotion saved relative to its own cwd
        if not output_path.exists():
            rel_remotion_target = REMOTION_DIR / "output" / ("shorts" if is_vertical else "longform") / output_path.name
            if rel_remotion_target.exists():
                shutil.move(str(rel_remotion_target), str(output_path))
            elif (REMOTION_DIR / output_path.name).exists():
                shutil.move(str(REMOTION_DIR / output_path.name), str(output_path))

        if returncode != 0 or not output_path.exists():
            tail_err = "".join(output_lines[-20:])
            print_error(f"Remotion render failed with code {returncode}:\n{tail_err}")
            raise RuntimeError(f"Remotion render failed. Check stdout logs above.")

        return output_path

    @staticmethod
    def _ensure_dynamic_vertical_scenes(
        scenes: List[Dict[str, Any]],
        active_script: str,
        title: str,
        is_vertical: bool,
    ) -> List[Dict[str, Any]]:
        """Keep YouTube Shorts & Reels pacing dynamic (6-8+ visual cuts) even on sparse 3-4 scene inputs."""
        if not is_vertical or not scenes or len(scenes) >= 6:
            return scenes

        working: List[Dict[str, Any]] = []
        for idx, sc in enumerate(scenes):
            base = dict(sc) if isinstance(sc, dict) else {"narration": str(sc)}
            txt = str(base.get("narration") or base.get("text") or "").strip()
            if not txt:
                continue
            # Split multi-sentence scene blocks on sentence boundaries (skip decimals like 3.5)
            sents = [
                p.strip()
                for p in re.split(r"(?<=[।॥!\?]|(?<!\d)\.(?!\d))\s+", txt)
                if len(p.strip()) > 8
            ]
            if len(sents) > 1:
                for p_idx, part in enumerate(sents):
                    entry = dict(base) if p_idx == 0 else {"narration": part}
                    entry["narration"] = part
                    working.append(entry)
            else:
                base["narration"] = txt
                working.append(base)

        def _split_long_clause(text: str) -> Optional[tuple[str, str]]:
            words = text.split()
            if len(words) < 12:
                return None
            # Prefer a natural punctuation pause or conjunction near the middle third
            mid_char = len(text) // 2
            clause_matches = list(
                re.finditer(
                    r"(?:[,;—–:]\s+|\s+(?:और|लेकिन|क्योंकि|जहाँ|जबकि|ताकि|इसलिए|मगर|परंतु|and|but|because|while|where|so)\s+)",
                    text,
                    flags=re.IGNORECASE,
                )
            )
            best_pair: Optional[tuple[str, str]] = None
            best_dist = 10**9
            for m in clause_matches:
                # Keep delimiter end on left or before conjunction word
                split_pos = m.end() if m.group(0).lstrip()[0] in ",;—–:" else m.start()
                left = text[:split_pos].strip().rstrip(",;—–:").strip()
                right = text[split_pos:].strip().lstrip(",;—–:").strip()
                if len(left.split()) >= 5 and len(right.split()) >= 5:
                    dist = abs(split_pos - mid_char)
                    if dist < best_dist:
                        best_dist = dist
                        best_pair = (left, right)
            if best_pair:
                return best_pair
            mid_w = len(words) // 2
            if mid_w >= 5 and (len(words) - mid_w) >= 5:
                return " ".join(words[:mid_w]), " ".join(words[mid_w:])
            return None

        while len(working) < 6:
            # Find the longest splittable scene
            best_idx = -1
            best_words = 0
            best_split: Optional[tuple[str, str]] = None
            for i, sc in enumerate(working):
                txt = str(sc.get("narration") or "").strip()
                w_cnt = len(txt.split())
                if w_cnt >= 12 and w_cnt > best_words:
                    cand = _split_long_clause(txt)
                    if cand:
                        best_idx = i
                        best_words = w_cnt
                        best_split = cand
            if best_idx < 0 or not best_split:
                break
            left_txt, right_txt = best_split
            left_sc = dict(working[best_idx])
            left_sc["narration"] = left_txt
            right_sc = {"narration": right_txt}
            working = working[:best_idx] + [left_sc, right_sc] + working[best_idx + 1:]

        # Ensure freshly split Hindi slices don't inherit stale visual metadata and renumber cleanly
        for i, sc in enumerate(working):
            sc["scene_number"] = i + 1
        return working[:8] if len(working) > 8 else working

    def render_reel(
        self,
        title: str,
        script_text: str,
        voice: str = "Charon",
        scenes: Optional[List[Dict[str, Any]]] = None,
        bgm_path: Optional[Path] = None,
        bgm_volume: float = 0.14,
        output_format: str = "vertical_9x16",
        theme: str = "flat-motion-graphics",
        hook_text: Optional[str] = None,
        enable_subscribe_cta: bool = True,
        target_platform: str = "youtube",
        output_dir: Optional[Path] = None,
        progress_callback: Optional[Callable[[int, str], None]] = None,
        character_hint: Optional[str] = None,
        visual_mode: str = "multi_cinematic",
        render_fb_variant: bool = False,
        voice_echo: int = 0,
        voice_dynamics: str = "off",
        voice_speed: float = 0.90,
    ) -> Path:
        """Render a complete viral Short or Reel using Multi-Stock clips + Remotion motion graphics."""
        self.last_fb_video = None
        self.last_clean_thumb_frame = None
        if character_hint:
            self.multi_stock.current_character_hint = character_hint
        self.multi_stock.visual_mode = visual_mode
        slug = sanitize_filename(title or "hybrid_reel")
        clean_ascii = re.sub(r"[^a-zA-Z0-9_-]", "", slug)
        clean_alnum = re.sub(r"[^a-zA-Z0-9]", "", slug)
        safe_asset_slug = clean_ascii if len(clean_alnum) >= 3 else f"reel_{hashlib.md5((title or 'reel').encode()).hexdigest()[:10]}"
        is_vertical = output_format in ("vertical_9x16", "portrait", "short", "reel")
        plat_norm = (target_platform or "").strip().lower()
        if is_vertical and plat_norm in ("universal", "both"):
            render_fb_variant = True
        target_comp = "ExplainerVertical" if is_vertical else "Explainer"
        orientation = "portrait" if is_vertical else "landscape"

        raw_out_dir = output_dir or (PROJECT_ROOT / "output" / ("shorts" if is_vertical else "longform"))
        out_directory = (PROJECT_ROOT / raw_out_dir).resolve() if not Path(raw_out_dir).is_absolute() else Path(raw_out_dir).resolve()
        out_directory.mkdir(parents=True, exist_ok=True)
        final_video_path = (out_directory / f"{slug}_{int(time.time())}.mp4").resolve()

        # Clean up old staging folders in public assets to keep Remotion bundle ultra-fast
        try:
            parent_remotion_assets = REMOTION_PUBLIC_DIR / "assets" / "autotube_remotion"
            if parent_remotion_assets.exists():
                for sub in parent_remotion_assets.iterdir():
                    if sub.is_dir() and sub.name != safe_asset_slug:
                        shutil.rmtree(sub, ignore_errors=True)
        except Exception:
            pass

        # Unique staging folder inside Remotion public/assets
        staging_dir = REMOTION_PUBLIC_DIR / "assets" / "autotube_remotion" / safe_asset_slug
        staging_dir.mkdir(parents=True, exist_ok=True)

        if progress_callback:
            progress_callback(10, f"Synthesizing voice with Gemini 3.8 Flash TTS ({voice})...")

        # 1. Prepare Storyboard Scene Specs if not explicitly provided
        from autotube.voice.dynamic_director import (
            normalize_dynamics_mode,
            strip_delivery_tags,
            synthesize_dynamic_narration,
        )

        raw_script = script_text.strip()
        active_script = strip_delivery_tags(raw_script) or raw_script
        dyn_mode = normalize_dynamics_mode(voice_dynamics)

        if scenes:
            for sc in scenes:
                if isinstance(sc, dict) and sc.get("narration"):
                    sc["narration"] = strip_delivery_tags(str(sc["narration"]))

        if not scenes:
            try:
                from autotube.media.director_engine import DirectorEngine
                de = DirectorEngine()
                scenes = de._prepare_scene_specs(
                    script_text=active_script,
                    title=title,
                    provided_scenes=None,
                    max_scenes=15 if is_vertical else 30
                )
            except Exception:
                raw_sentences = [
                    s.strip() for s in re.split(r"[।\.\!\?]+", active_script) if len(s.strip()) > 8
                ]
                if not raw_sentences:
                    raw_sentences = [active_script]
                scenes = [
                    {"scene_number": i + 1, "narration": sent}
                    for i, sent in enumerate(raw_sentences[:8])
                ]

        scenes = self._ensure_dynamic_vertical_scenes(
            scenes=scenes or [],
            active_script=active_script,
            title=title,
            is_vertical=is_vertical,
        )

        # 2. Synthesize Voice with Cloned Joker / ElevenLabs / Gemini 3.1/3.8 TTS / VoiceStudio (+ Dynamic Delivery)
        local_voice_path = staging_dir / "narration.wav"
        v_clean = str(voice or "").strip().lower()
        from autotube.voice.audio_effects import (
            DEFAULT_VOICE_SPEED,
            invoke_tts_synthesize,
            normalize_voice_speed,
            scale_tts_result_speed,
            speed_to_edge_rate,
        )
        from autotube.voice.voice_cloner import is_cloned_voice_id
        from autotube.voice.tts_engine import TTSEngine, is_explicit_elevenlabs_voice
        from autotube.voice.gemini_tts import GEMINI_PREBUILT_NAMES, GEMINI_VOICES, is_gemini_voice_id

        resolved_voice_speed = normalize_voice_speed(voice_speed, default=DEFAULT_VOICE_SPEED)
        resolved_rate_str = speed_to_edge_rate(resolved_voice_speed)
        is_cloned = is_cloned_voice_id(v_clean)
        is_vs = (
            v_clean in ("voicestudio", "local_voice", "omnivoice", "voicestudio_local", "voicestudio_cosmochro", "cosmochro_calm")
            or v_clean.startswith("voicestudio")
        )
        is_el = is_explicit_elevenlabs_voice(v_clean)
        is_gem = (
            v_clean in ("", "auto", "default")
            or is_gemini_voice_id(v_clean)
            or v_clean in GEMINI_VOICES
            or v_clean in {n.lower() for n in GEMINI_PREBUILT_NAMES}
        )
        is_special_engine = is_cloned or is_el or is_gem or is_vs

        if dyn_mode != "off":
            import inspect
            dyn_kwargs = dict(
                text=raw_script,
                output_audio_path=local_voice_path,
                voice=voice,
                dynamics_mode=dyn_mode,
                language="auto",
                title=title,
                scenes=scenes,
                synth_callable=self.tts.synthesize if is_gem else None,
            )
            try:
                dyn_params = inspect.signature(synthesize_dynamic_narration).parameters
                accepts_speed = "voice_speed" in dyn_params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in dyn_params.values()
                )
            except (TypeError, ValueError):
                accepts_speed = False
            if accepts_speed:
                dyn_kwargs["voice_speed"] = resolved_voice_speed
            if "allow_clone_fallback" in dyn_params:
                dyn_kwargs["allow_clone_fallback"] = not (is_cloned or is_vs)
            tts_res = synthesize_dynamic_narration(**dyn_kwargs)
            if not accepts_speed and abs(resolved_voice_speed - 1.0) >= 0.015:
                tts_res = scale_tts_result_speed(tts_res, resolved_voice_speed, apply_audio=True)
        elif is_cloned:
            from autotube.voice.voice_cloner import VoiceCloneEngine
            cloner = VoiceCloneEngine(default_voice=voice)
            tts_res = cloner.synthesize(
                text=active_script,
                output_audio_path=local_voice_path,
                voice=voice,
                scenes=scenes,
                rate=resolved_rate_str,
                allow_fallback=False,
            )
        elif is_vs:
            from autotube.voice.voicestudio_engine import VoiceStudioEngine
            vs_engine = VoiceStudioEngine(default_voice=voice or "cosmochro_calm")
            tts_res = vs_engine.synthesize(
                text=active_script,
                output_audio_path=local_voice_path,
                voice=voice,
                speed=resolved_voice_speed,
                scenes=scenes,
                allow_fallback=False,
            )
        elif is_el or not is_gem:
            # Strict non-Gemini routing (ElevenLabs v2/v3, Edge-TTS hi_*/en_*, Akashvani, Madhur, etc.)
            edge_or_el = TTSEngine(default_voice=voice, rate=resolved_rate_str)
            tts_res = edge_or_el.synthesize(
                text=active_script,
                output_audio_path=local_voice_path,
                voice=voice,
                scenes=scenes,
            )
        else:
            tts_res = invoke_tts_synthesize(
                self.tts.synthesize,
                text=active_script,
                output_audio_path=local_voice_path,
                voice=voice,
                scenes=scenes,
                voice_speed=resolved_voice_speed,
            )

        from autotube.voice.audio_effects import apply_voice_echo, normalize_echo_level

        if normalize_echo_level(voice_echo) > 0:
            apply_voice_echo(local_voice_path, voice_echo)

        total_duration = tts_res.duration_seconds
        if is_vertical and not self._is_facebook_platform(target_platform) and total_duration >= 59.5 and local_voice_path.exists():
            if total_duration > 75.0:
                raise RuntimeError(
                    f"Fail-Closed Duration Gate: Narration duration is {total_duration:.2f}s (>75.0s), "
                    "violating the strict 60.0s YouTube Shorts limit."
                )
            fit_factor = round(total_duration / 57.0, 4)
            print_info(
                f"⚡ [Remotion Shorts Fit] Narration is {total_duration:.2f}s (>=59.5s); "
                f"compressing audio {fit_factor:.2f}x to fit 57.0s YouTube Shorts limit..."
            )
            if not getattr(tts_res, "audio_path", None):
                tts_res.audio_path = local_voice_path
            tts_res = scale_tts_result_speed(tts_res, fit_factor, apply_audio=True)
            total_duration = float(getattr(tts_res, "duration_seconds", total_duration) or total_duration)

        scene_durations = list(tts_res.scene_durations or [])
        if len(scene_durations) != len(scenes):
            avg_dur = round(total_duration / len(scenes), 2)
            scene_durations = [avg_dur] * len(scenes)

        if progress_callback:
            progress_callback(35, f"Acquiring exact-matched stock videos across Pexels, Pixabay, Mixkit...")

        # 3. Multi-Stock Video Acquisition (Pexels + Pixabay + Mixkit)
        scene_video_assets: List[Path] = []
        acquired_source_clips: List[Path] = []
        acquired_source_by_scene: Dict[int, Path] = {}
        rejected_asset_paths: set = set()
        for idx, sc in enumerate(scenes):
            sentence = str(sc.get("narration") or sc.get("text") or "").strip()
            print_info(f"   🎬 [Scene {idx+1}/{len(scenes)}] Searching multi-stock footage for: '{sentence[:45]}...'")

            # Extract or retrieve crisp English visual keywords aligned 1-to-1 with each scene sentence
            subject = str(sc.get("visual_subject") or "").strip()
            visual_desc = str(sc.get("visual_description") or "").strip()
            keywords = [str(k) for k in (sc.get("search_keywords") or []) if str(k).strip()]
            must_show = list(sc.get("must_show") or [])
            avoid = list(sc.get("avoid") or [])

            try:
                from autotube.media.hindi_visual_extractor import is_hindi_text, extract_english_visual_queries
                missing_or_hindi_subj = (not subject or is_hindi_text(subject))
                missing_or_hindi_kws = (not keywords or all(is_hindi_text(str(k)) for k in keywords))
                if missing_or_hindi_subj or missing_or_hindi_kws:
                    topic_ctx = f"{title} | {visual_desc}" if visual_desc and not is_hindi_text(visual_desc) else title
                    extracted = extract_english_visual_queries(sentence, topic=topic_ctx, scene_idx=idx)
                    if missing_or_hindi_subj:
                        subject = extracted["subject"]
                    if missing_or_hindi_kws:
                        keywords = list(extracted["search_queries"])
                    if not must_show:
                        must_show = extracted.get("must_show", [])
                    if not avoid:
                        avoid = extracted.get("avoid", [])
                elif not must_show and subject:
                    # Script already supplied a concrete English visual_subject & keywords; keep must_show anchored to THIS scene!
                    must_show = [subject]
            except Exception:
                pass

            scene_plan_dict = {
                "narration": sentence,
                "scene_number": idx + 1,
                "subject": subject,
                "description": visual_desc or subject,
                "search_queries": keywords,
                "must_show": must_show,
                "avoid": avoid,
            }
            # Persist normalized English metadata onto sc so post-render Auto-Heal has full search context
            if isinstance(sc, dict):
                sc["subject"] = subject
                if not str(sc.get("visual_subject") or "").strip() or any("\u0900" <= c <= "\u097f" for c in str(sc.get("visual_subject") or "")):
                    sc["visual_subject"] = subject
                sc["description"] = visual_desc or subject
                sc["search_keywords"] = keywords
                sc["search_queries"] = keywords
                sc["must_show"] = must_show
                sc["avoid"] = avoid

            candidate = None
            # Priority 0: YouTube Documentary / Viral Priority for concrete wildlife species, marine life, space & ancient monuments.
            # Abstract psychology / body language / lie-detection scenes prioritize clean caption-free multi-stock first.
            doc_keywords = (
                "falcon", "cheetah", "lion", "tiger", "leopard", "eagle", "hawk", "predator", "hunt", "stoop",
                "diving", "shark", "whale", "squid", "octopus", "jellyfish", "deep sea", "ocean", "snake",
                "black hole", "neutron star", "supernova", "galaxy", "telescope", "nasa", "spacewalk",
                "temple", "kailash", "monolithic", "dholavira", "mohenjo", "pyramid", "ancient", "ruins",
                "archaeology", "excavation", "fossil", "dinosaur",
            )
            is_documentary_scene = any(
                m in (sentence or "").lower() or m in (subject or "").lower() or m in (title or "").lower() or any(m in str(k).lower() for k in keywords)
                for m in doc_keywords
            )
            is_viral_yt = (visual_mode in ("viral_character", "youtube") or bool(character_hint) or bool(getattr(self.multi_stock, "current_character_hint", None)))

            from autotube.media.visual_quality_gate import VisualQualityGate
            gate = VisualQualityGate(min_confidence=85, min_coverage=80)
            en_subj = str(subject or "")
            en_action = str(keywords[0] if keywords else "")
            fallback_query = str(keywords[0] if keywords else (subject or "wildlife"))

            if is_documentary_scene or is_viral_yt:
                active_char = character_hint or getattr(self.multi_stock, "current_character_hint", None)
                try:
                    from autotube.media.youtube_harvester import YouTubeHarvester
                    yt_h = YouTubeHarvester()
                    yt_out = staging_dir / f"yt_safe_scene_{idx+1}.mp4"

                    # Build crisp 3-5 word English search query matching THIS scene (never mash multi-word keywords into 12-word noise)
                    en_keywords = [str(k).strip() for k in keywords if str(k).strip() and not any('\u0900' <= c <= '\u097f' for c in str(k))]
                    is_hindi_subj = any('\u0900' <= c <= '\u097f' for c in str(subject or ""))

                    if en_subj and not is_hindi_subj:
                        en_subj = " ".join(en_subj.split()[:4])
                        en_action = en_keywords[idx % len(en_keywords)] if en_keywords else ""
                    elif en_keywords:
                        en_subj = en_keywords[0]
                        en_action = en_keywords[1] if len(en_keywords) > 1 else ""
                    else:
                        from autotube.media.hindi_visual_extractor import extract_english_visual_queries
                        h_res = extract_english_visual_queries(sentence, topic=title, scene_idx=idx)
                        en_subj = str(h_res.get("subject") or "cinematic documentary")[:45]
                        en_action = h_res.get("search_queries")[0] if h_res.get("search_queries") else ""

                    if is_documentary_scene:
                        core_q = en_action if (en_action and len(en_action.split()) >= 2) else en_subj
                        yt_search = f"{core_q} 4k documentary".strip()
                    else:
                        active_char = character_hint or getattr(self.multi_stock, "current_character_hint", None)
                        yt_search = f"{active_char} {en_action}" if (active_char and en_action) else f"{en_subj}".strip()

                    print_info(f"   🛡️ [YouTube Documentary Priority] Sourcing authentic footage for scene {idx+1}: '{yt_search}'...")
                    yt_cand = yt_h.acquire_clip_for_scene(
                        query_or_url=yt_search,
                        output_path=yt_out,
                        orientation=orientation,
                        duration=max(3.8, scene_durations[idx] if idx < len(scene_durations) else 4.0),
                        scene_index=idx,
                        character_hint=active_char or title
                    )
                    if yt_cand and yt_cand.exists() and yt_cand.stat().st_size > 20000:
                        if self._verify_scene_qa(
                            gate, yt_cand, sentence, scene_plan_dict, idx,
                            source_label="YouTube Documentary QA", min_size=20000, unlink_on_reject=True,
                        ):
                            candidate = yt_cand
                except Exception as yt_err:
                    print_warning(f"   ⚠️ Remotion YouTube priority notice: {yt_err}")

            if not candidate or not Path(candidate).exists():
                # Query multi-stock aggregator with full scene duration
                cur_dur = float(scene_durations[idx] if idx < len(scene_durations) else 4.5)
                stock_cand = self.multi_stock.get_best_scene_asset(
                    scene_text=sentence,
                    title=title,
                    scene_index=idx,
                    orientation=orientation,
                    scene_plan=scene_plan_dict,
                    allow_archival_fallback=False,
                    allow_ai_fallback=False,
                    character_hint=character_hint,
                    scene_duration=cur_dur,
                )
                if stock_cand and Path(stock_cand).exists():
                    if self._verify_scene_qa(
                        gate, Path(stock_cand), sentence, scene_plan_dict, idx,
                        source_label="Stock Visual QA", min_size=50000, unlink_on_reject=False,
                    ):
                        candidate = stock_cand
                    else:
                        candidate = None

            # Priority Fallback 1: YouTube Shorts Anti-Copyright Harvester Rescue if stock failed QA
            if not candidate or not Path(candidate).exists():
                try:
                    from autotube.media.youtube_harvester import YouTubeHarvester
                    yt_h = YouTubeHarvester()
                    yt_out = staging_dir / f"yt_rescue_scene_{idx+1}.mp4"
                    en_rescue = en_subj if en_subj else "wildlife"
                    yt_query = f"{en_rescue} {en_action} real 4k footage".strip()
                    print_info(f"   🔍 [YouTube Harvester Rescue] Sourcing authentic viral clip for scene {idx+1}: '{yt_query}'...")
                    yt_cand = yt_h.acquire_clip_for_scene(
                        query_or_url=yt_query,
                        output_path=yt_out,
                        orientation=orientation,
                        duration=max(3.8, scene_durations[idx] if idx < len(scene_durations) else 4.0),
                        scene_index=idx,
                        character_hint=character_hint or title
                    )
                    if yt_cand and yt_cand.exists() and yt_cand.stat().st_size > 20000:
                        if self._verify_scene_qa(
                            gate, yt_cand, sentence, scene_plan_dict, idx,
                            source_label="YouTube Rescue QA", min_size=20000, unlink_on_reject=True,
                        ):
                            candidate = yt_cand
                except Exception as yt_err:
                    print_warning(f"   ⚠️ Remotion YouTube Shorts harvester rescue notice: {yt_err}")

            # Fallback 2: Direct Pexels query if YouTube Harvester returned None
            if not candidate or not Path(candidate).exists():
                print_warning(f"   ⚠️ MultiStock fallback triggered for Scene {idx+1}...")
                fallback_query = keywords[0] if keywords else (subject or "wildlife")
                for p_off in range(2):
                    pexels_cand = self.multi_stock.pexels_fetcher.get_scene_video(
                        search_query=fallback_query,
                        orientation=orientation,
                        scene_index=idx,
                        skip_cache=(p_off > 0 or bool(rejected_asset_paths)),
                        pick_offset=p_off,
                    )
                    if pexels_cand and not self._is_rejected_or_duplicate(
                        Path(pexels_cand), scene_video_assets + acquired_source_clips, rejected_asset_paths
                    ):
                        if self._verify_scene_qa(
                            gate, Path(pexels_cand), sentence, scene_plan_dict, idx,
                            source_label="Direct Stock QA", min_size=50000, unlink_on_reject=False,
                        ):
                            candidate = pexels_cand
                            break
                        rejected_asset_paths.add(self._clip_key(Path(pexels_cand)))
                        candidate = None

            # Strict Anti-Repetition Guard: Never reuse a clip already assigned to an earlier scene
            if candidate and Path(candidate).exists():
                cand_p = Path(candidate)
                if self._is_rejected_or_duplicate(cand_p, scene_video_assets + acquired_source_clips, None):
                    print_warning(f"   ⚠️ Discarding duplicate clip across scenes for Scene {idx+1}: {cand_p.name}")
                    rejected_asset_paths.add(self._clip_key(cand_p))
                    candidate = None

            # Fallback 3: Query alternative scene keywords or visual description if still missing
            if not candidate or not Path(candidate).exists():
                alt_queries = [k for k in (keywords[1:] if len(keywords) > 1 else []) if k and k != fallback_query]
                if not alt_queries and scene_plan_dict.get("must_show"):
                    alt_queries = [str(m) for m in scene_plan_dict.get("must_show") if str(m) != fallback_query]
                for alt_q in alt_queries[:3]:
                    alt_cand = self.multi_stock.pexels_fetcher.get_scene_video(
                        search_query=alt_q,
                        orientation=orientation,
                        scene_index=idx + 3,
                        skip_cache=bool(rejected_asset_paths),
                    )
                    if alt_cand and Path(alt_cand).exists():
                        alt_p = Path(alt_cand)
                        if self._is_rejected_or_duplicate(
                            alt_p, scene_video_assets + acquired_source_clips, rejected_asset_paths
                        ):
                            continue
                        if self._verify_scene_qa(
                            gate, alt_p, sentence, scene_plan_dict, idx,
                            source_label="Alternative Keyword Stock QA", min_size=50000, unlink_on_reject=False,
                        ):
                            candidate = alt_p
                            break
                        rejected_asset_paths.add(self._clip_key(alt_p))

            # Visual Recovery Ladder (Real AI Visual / Stock Photo -> Ken Burns Motion MP4; NEVER solid blank blue!)
            dur_s = max(4.0, float(scene_durations[idx] if idx < len(scene_durations) else 5.0))
            if not candidate or not Path(candidate).exists():
                candidate = self._acquire_recovery_visual_clip(
                    scene_idx=idx,
                    sentence=sentence,
                    scene_plan=scene_plan_dict,
                    staging_dir=staging_dir,
                    dur_s=dur_s,
                    is_vertical=is_vertical,
                    gate=gate,
                    orientation=orientation,
                    fallback_query=fallback_query,
                    title=title,
                    rejected_paths=rejected_asset_paths,
                    existing_clips=scene_video_assets + acquired_source_clips,
                )

            if not candidate or not Path(candidate).exists():
                raise RuntimeError(
                    f"Could not acquire any verified visual footage for Scene {idx+1} ('{sentence[:60]}'); "
                    "aborting render instead of generating a blank solid-color scene."
                )

            # Stage and normalize clip (loop if shorter than scene dur, blur-backdrop landscape->portrait, -an)
            staged_clip = staging_dir / f"scene_{idx+1}.mp4"
            self._prepare_staged_clip(
                src_path=Path(candidate),
                dst_path=staged_clip,
                min_duration=dur_s,
                is_vertical=is_vertical,
                scene_idx=idx,
                gate=gate,
            )

            if candidate and Path(candidate).exists():
                cand_path = Path(candidate)
                acquired_source_clips.append(cand_path)
                acquired_source_by_scene[idx] = cand_path
            scene_video_assets.append(staged_clip)

        # Save one clean text-free frame from Scene 1 so thumbnails never double-print over Remotion banners
        self.last_clean_thumb_frame = None
        if scene_video_assets and scene_video_assets[0].exists():
            try:
                if float(get_media_duration(scene_video_assets[0]) or 0.0) > 0.25:
                    from autotube.utils.ffmpeg_helper import run_ffmpeg
                    clean_thumb_candidate = staging_dir / "clean_thumb_frame.jpg"
                    if run_ffmpeg(
                        ["-ss", "0.8", "-i", str(scene_video_assets[0]), "-vframes", "1", "-q:v", "2", "-y", str(clean_thumb_candidate)],
                        desc="Extracting clean Scene 1 thumbnail frame",
                    ) and clean_thumb_candidate.exists() and clean_thumb_candidate.stat().st_size > 5000:
                        self.last_clean_thumb_frame = clean_thumb_candidate
            except Exception:
                self.last_clean_thumb_frame = None

        # 4. Handle Background Music (Respect explicit 'none' vs script/subject matching)
        staged_bgm_rel: Optional[str] = None
        bgm_str = str(bgm_path).strip().lower() if bgm_path is not None else ""
        if bgm_str in ("none", "off", "silent", "no_bgm"):
            staged_bgm_rel = None
        elif bgm_path and Path(bgm_path).exists() and Path(bgm_path).is_file():
            staged_bgm = staging_dir / "bgm.mp3"
            shutil.copy2(Path(bgm_path), staged_bgm)
            staged_bgm_rel = f"assets/autotube_remotion/{safe_asset_slug}/bgm.mp3"
        else:
            from autotube.media.background_music import BackgroundMusicManager
            bgm_mgr = BackgroundMusicManager()
            picked_bgm = None
            if bgm_path and bgm_str not in ("", "auto"):
                cat_tracks = bgm_mgr.get_music_tracks(category=Path(bgm_path).name)
                if cat_tracks:
                    picked_bgm = random.choice(cat_tracks)
            if not picked_bgm:
                picked_bgm = bgm_mgr.get_music_for_subject(
                    niche=theme or "auto",
                    topic=f"{title} {active_script[:350]}",
                )
            if picked_bgm and Path(picked_bgm).exists():
                staged_bgm = staging_dir / "bgm.mp3"
                shutil.copy2(Path(picked_bgm), staged_bgm)
                staged_bgm_rel = f"assets/autotube_remotion/{safe_asset_slug}/bgm.mp3"

        # 5. Build Remotion Cuts & Dynamic Overlays
        cuts: List[Dict[str, Any]] = []
        elapsed = 0.0
        for idx, (v_path, dur) in enumerate(zip(scene_video_assets, scene_durations)):
            in_s = round(elapsed, 2)
            out_s = round(elapsed + dur, 2)
            if idx == len(scene_video_assets) - 1:
                out_s = round(max(elapsed + dur, total_duration) + 0.10, 2)
            cuts.append({
                "id": f"scene-{idx+1}",
                "source": f"assets/autotube_remotion/{safe_asset_slug}/{v_path.name}",
                "in_seconds": in_s,
                "out_seconds": out_s,
                "transition_in": "cut",
                "transition_out": "cut",
                "transition_duration": 0.0,
            })
            elapsed += dur

        # Resolve Viral Hook & Typography
        display_hook = (hook_text or "").strip() or title.strip()
        is_hindi = any("\u0900" <= c <= "\u097F" for c in display_hook)
        hook_subtitle = "सच जानकर होश उड़ जाएंगे • पूरा देखें" if is_hindi else "Watch Till The End • Truth Revealed"

        # Dynamic Overlays:
        # A. Hero Title (for horizontal Explainers only when TopHookBanner is not active,
        # avoiding double overlapping hook text & center scrim on 9:16 vertical Shorts)
        overlays: List[Dict[str, Any]] = []
        if not (is_vertical and display_hook):
            hero_duration = min(5.5, max(3.0, scene_durations[0] if scene_durations else 4.0))
            overlays.append({
                "type": "hero_title",
                "in_seconds": 0.3,
                "out_seconds": hero_duration,
                "text": display_hook,
                "subtitle": hook_subtitle,
                "accentColor": "#F59E0B",
            })

        # B. Persistent Top Curiosity Header Banner (Classic AutoTube Hook Banner)
        if is_vertical and display_hook:
            overlays.append({
                "type": "top_hook_banner",
                "in_seconds": 0.0,
                "out_seconds": min(round(total_duration, 2), 8.5),
                "text": display_hook,
                "badge": "🚨 पूरा देखें" if is_hindi else "🚨 WATCH TILL END",
                "bgColor": "#FACC15",
                "textColor": "#000000",
            })

        # C. Mid-Video Shocking Fact Card
        if len(scene_durations) >= 3:
            mid_start = scene_durations[0] + 0.5
            mid_end = scene_durations[0] + scene_durations[1] - 0.2
            overlays.append({
                "type": "section_title",
                "in_seconds": round(mid_start, 2),
                "out_seconds": round(mid_end, 2),
                "text": "चौंकाने वाला सच" if is_hindi else "SHOCKING FACT",
                "subtitle": "रहस्य का खुलासा" if is_hindi else "Truth Revealed",
                "accentColor": "#22D3EE",
                "position": "bottom-left",
            })

        # D. Outro Channel Subscribe / Like / Bell Icon CTA (AutoTube Signature Feature)
        if enable_subscribe_cta and total_duration > 5.0:
            sub_start = max(1.0, round(total_duration - 5.5, 2))
            sub_end = max(2.0, round(total_duration - 0.2, 2))

            is_fb = self._is_facebook_platform(target_platform)
            fb_page_name = self._resolve_fb_page_name()
            banner_name = "fb_follow_like_banner.png" if is_fb else "like_subscribe_bell_banner.png"
            banner_rel = f"assets/{banner_name}"
            local_banner = PROJECT_ROOT / "assets" / banner_name
            target_public_banner = REMOTION_PUBLIC_DIR / "assets" / banner_name
            if local_banner.exists() and not target_public_banner.exists():
                target_public_banner.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(local_banner, target_public_banner)
            cta_title = ("लाइक और फॉलो करें" if is_hindi else "LIKE & FOLLOW PAGE") if is_fb else ("लाइक और सब्सक्राइब करें" if is_hindi else "SUBSCRIBE FOR MORE")
            cta_sub = (f"🔔 {fb_page_name} पेज को अभी फॉलो करें" if is_hindi else f"🔔 Follow {fb_page_name}") if is_fb else ("🔔 नए वीडियो के लिए सब्सक्राइब करें" if is_hindi else "🔔 Daily Facts & Viral Stories")

            overlays.append({
                "type": "subscribe_cta",
                "in_seconds": sub_start,
                "out_seconds": sub_end,
                "text": cta_title,
                "subtitle": cta_sub,
                "imageSrc": banner_rel if target_public_banner.exists() else None,
                "accentColor": "#EF4444",
            })

        # Build kinetic word-level captions for Remotion
        captions: List[Dict[str, Any]] = []
        if hasattr(tts_res, "words") and tts_res.words:
            for w in tts_res.words:
                captions.append({
                    "word": w.word,
                    "startMs": int(round(w.start * 1000)),
                    "endMs": int(round(w.end * 1000)),
                })

        remotion_props = {
            "theme": theme,
            # ── Duration anchors ─────────────────────────────────────────────
            # Explicitly tell Remotion how long the composition is so it never
            # defaults to narration-audio length and leaves trailing blank frames.
            "totalDurationSeconds": round(total_duration, 3),
            "durationInFrames": max(1, round(total_duration * 30)),   # 30 fps
            # ─────────────────────────────────────────────────────────────────
            "audio": {
                "narration": {
                    "src": f"assets/autotube_remotion/{safe_asset_slug}/narration.wav",
                    "volume": 1.0,
                },
                **(
                    {"music": {"src": staged_bgm_rel, "volume": bgm_volume}}
                    if staged_bgm_rel
                    else {}
                ),
            },
            "cuts": cuts,
            "overlays": overlays,
            "captions": captions,
        }

        props_path = REMOTION_PUBLIC_DIR / "demo-props" / f"{slug}.json"
        props_path.parent.mkdir(parents=True, exist_ok=True)
        with open(props_path, "w", encoding="utf-8") as fh:
            json.dump(remotion_props, fh, indent=2, ensure_ascii=False)

        if progress_callback:
            progress_callback(75, f"Rendering {output_format} video timeline via OpenMontage Remotion Engine...")

        # 6. Run Remotion Render (Headless & Autonomous)
        final_video_path = self._render_remotion_cli(
            composition_id=target_comp,
            props_path=props_path,
            output_path=final_video_path,
            progress_callback=progress_callback,
            is_vertical=is_vertical,
        )

        final_size_mb = final_video_path.stat().st_size / (1024 * 1024)
        print_success(f"🎉 OpenMontage Reel rendered successfully! File: {final_video_path.name} ({final_size_mb:.1f} MB)")

        # Automated Multi-Point Post-Render Screenshot Verification Audit (Start / Mid / End)
        real_playable = float(get_media_duration(final_video_path) or 0.0) > 0.25
        if real_playable:
            from autotube.media.visual_quality_gate import VisualQualityGate
            from autotube.video.video_verifier import verify_rendered_video_screenshots

            print_info(f"📸 Running Post-Render Screenshot & Script Verification on {final_video_path.name}...")
            audit_dir = final_video_path.parent / f"{slug}_audit"
            audit_log_path = final_video_path.parent / f"{slug}_audit_report.json"
            audit_gate = VisualQualityGate(min_confidence=80, min_coverage=75)

            audit_summary = verify_rendered_video_screenshots(
                video_path=final_video_path,
                scenes=scenes or [],
                audit_dir=audit_dir,
                cuts=cuts,
                gate=audit_gate,
                tag="audit",
                log_report_path=audit_log_path,
            )
            audit_results = audit_summary.get("scenes", [])
            failed_scenes = [r for r in audit_results if not r.get("passed")]

            if failed_scenes:
                print_warning(
                    f"🚨 [Visual Audit Detected Issue] {len(failed_scenes)} scene(s) failed verification "
                    f"(Blanks={audit_summary.get('blank_scenes')}, Mismatch={audit_summary.get('mismatched_scenes')})! Initiating Auto-Healing..."
                )
                healed_any = False
                for fail in failed_scenes:
                    sc_idx = fail["scene"] - 1
                    sc_obj = dict(scenes[sc_idx]) if (scenes and sc_idx < len(scenes) and isinstance(scenes[sc_idx], dict)) else {}
                    sentence = str(sc_obj.get("narration") or sc_obj.get("text") or "").strip()
                    subject = str(sc_obj.get("subject") or sc_obj.get("visual_subject") or "").strip()
                    search_kws = [str(k) for k in (sc_obj.get("search_queries") or sc_obj.get("search_keywords") or []) if str(k).strip()]
                    must_show = list(sc_obj.get("must_show") or [])
                    avoid_list = list(sc_obj.get("avoid") or [])

                    try:
                        from autotube.media.hindi_visual_extractor import is_hindi_text, extract_english_visual_queries
                        if not subject or is_hindi_text(subject) or not search_kws or all(is_hindi_text(k) for k in search_kws):
                            ext = extract_english_visual_queries(sentence, topic=title, scene_idx=sc_idx)
                            if not subject or is_hindi_text(subject):
                                subject = ext["subject"]
                            if not search_kws or all(is_hindi_text(k) for k in search_kws):
                                search_kws = ext["search_queries"]
                            if not must_show:
                                must_show = ext.get("must_show", [])
                            if not avoid_list:
                                avoid_list = ext.get("avoid", [])
                    except Exception:
                        pass

                    fail_reason = str(fail.get("reason") or "")
                    if "unwanted_human_actor" in fail_reason.lower() or "human" in fail_reason.lower():
                        if "human figure" not in avoid_list:
                            avoid_list.extend(["human figure", "person"])
                    if "ruins" in fail_reason.lower() and "ancient ruins" not in avoid_list:
                        avoid_list.append("ancient ruins")

                    heal_plan = {
                        "narration": sentence,
                        "scene_number": sc_idx + 1,
                        "subject": subject or (search_kws[0] if search_kws else "documentary scene"),
                        "visual_subject": subject or (search_kws[0] if search_kws else "documentary scene"),
                        "description": str(sc_obj.get("description") or sc_obj.get("visual_description") or sentence),
                        "search_queries": search_kws,
                        "search_keywords": search_kws,
                        "must_show": must_show,
                        "avoid": avoid_list,
                    }
                    dur_sc = max(4.0, float(scene_durations[sc_idx] if sc_idx < len(scene_durations) else 4.5))
                    print_info(f"   🔄 Auto-Healing Scene {sc_idx + 1}: '{fail_reason[:70]}'...")

                    other_clips = [
                        a for i, a in enumerate(scene_video_assets) if i != sc_idx and a is not None
                    ] + [
                        a for i, a in acquired_source_by_scene.items() if i != sc_idx and a is not None
                    ]
                    replacement = None
                    # 1. Search Multi-Stock for exact match
                    try:
                        stock_cand = self.multi_stock.get_best_scene_asset(
                            scene_text=sentence,
                            title=title,
                            scene_index=sc_idx + 5,
                            orientation=orientation,
                            scene_plan=heal_plan,
                            allow_archival_fallback=False,
                            allow_ai_fallback=False,
                            character_hint=character_hint,
                            scene_duration=dur_sc,
                        )
                        if stock_cand and not self._is_rejected_or_duplicate(Path(stock_cand), other_clips, rejected_asset_paths):
                            if self._verify_scene_qa(
                                audit_gate, Path(stock_cand), sentence, heal_plan, sc_idx,
                                source_label="Auto-Heal Stock QA", min_size=50000, unlink_on_reject=False,
                            ):
                                replacement = stock_cand
                    except Exception as st_err:
                        print_warning(f"Stock auto-heal error: {st_err}")

                    # 2. If stock fails, search YouTube documentary footage with strict QA
                    if not replacement or not Path(replacement).exists():
                        try:
                            from autotube.media.youtube_harvester import YouTubeHarvester
                            yt_h = YouTubeHarvester()
                            yt_heal_out = staging_dir / f"yt_healed_scene_{sc_idx + 1}.mp4"
                            en_subj = heal_plan["subject"]
                            is_comedy_heal = any(k in (str(en_subj) + " " + title).lower() for k in ("comedy", "latent", "samay", "standup", "stand-up", "roast", "talent", "show", "funny"))
                            doc_query = (
                                f"{character_hint or title or en_subj} comedy show".strip()
                                if is_comedy_heal
                                else f"{en_subj} 4k documentary".strip()
                            )
                            print_info(f"   🛡️ [Auto-Heal] Sourcing YouTube footage replacement for Scene {sc_idx + 1}: '{doc_query}'...")
                            yt_cand = yt_h.acquire_clip_for_scene(
                                query_or_url=doc_query,
                                output_path=yt_heal_out,
                                orientation=orientation,
                                duration=max(4.0, dur_sc + 0.5),
                                scene_index=sc_idx,
                                character_hint=character_hint or title
                            )
                            if yt_cand and yt_cand.exists() and yt_cand.stat().st_size > 20000 and not self._is_rejected_or_duplicate(yt_cand, other_clips, rejected_asset_paths):
                                if self._verify_scene_qa(
                                    audit_gate, yt_cand, sentence, heal_plan, sc_idx,
                                    source_label="Auto-Heal YouTube QA", min_size=20000, unlink_on_reject=True,
                                ):
                                    replacement = yt_cand
                        except Exception as yt_h_err:
                            print_warning(f"YouTube auto-heal error: {yt_h_err}")

                    # 3. AI / Photo motion recovery if both Stock & YouTube failed
                    if not replacement or not Path(replacement).exists():
                        replacement = self._acquire_recovery_visual_clip(
                            scene_idx=sc_idx,
                            sentence=sentence,
                            scene_plan=heal_plan,
                            staging_dir=staging_dir,
                            dur_s=dur_sc,
                            is_vertical=is_vertical,
                            gate=audit_gate,
                            orientation=orientation,
                            fallback_query=heal_plan["subject"] or "cinematic scene",
                            title=title,
                            rejected_paths=rejected_asset_paths,
                            existing_clips=other_clips,
                        )

                    if replacement and Path(replacement).exists() and not self._is_rejected_or_duplicate(Path(replacement), other_clips, None):
                        repl_path = Path(replacement)
                        target_staged = staging_dir / f"scene_{sc_idx + 1}.mp4"
                        self._prepare_staged_clip(
                            src_path=repl_path,
                            dst_path=target_staged,
                            min_duration=dur_sc,
                            is_vertical=is_vertical,
                            scene_idx=sc_idx,
                            gate=audit_gate,
                        )
                        acquired_source_clips.append(repl_path)
                        acquired_source_by_scene[sc_idx] = repl_path
                        try:
                            self.multi_stock._record_asset_fingerprint(repl_path, label="AutoHeal")
                        except Exception:
                            pass
                        healed_any = True

                if healed_any:
                    print_info(f"🎬 [Auto-Heal] Re-rendering {final_video_path.name} with verified & normalized clips...")
                    final_video_path = self._render_remotion_cli(
                        composition_id=target_comp,
                        props_path=props_path,
                        output_path=final_video_path,
                        progress_callback=progress_callback,
                        is_vertical=is_vertical,
                    )
                    print_info("📸 Re-verifying all screenshots (start/mid/end) of healed video...")
                    audit_summary = verify_rendered_video_screenshots(
                        video_path=final_video_path,
                        scenes=scenes or [],
                        audit_dir=audit_dir,
                        cuts=cuts,
                        gate=audit_gate,
                        tag="audit_healed",
                        log_report_path=audit_log_path,
                    )

            if audit_summary.get("blank_scenes"):
                raise RuntimeError(
                    f"Fail-Closed Render Verification Gate: Blank/empty frames remained in scene(s) "
                    f"{audit_summary['blank_scenes']} of {final_video_path.name}; refusing to publish broken video."
                )
            if audit_summary.get("mismatched_scenes"):
                raise RuntimeError(
                    f"Fail-Closed Render Verification Gate: Off-script/mismatched frames remained in scene(s) "
                    f"{audit_summary['mismatched_scenes']} of {final_video_path.name}; refusing to publish off-script video."
                )

        if render_fb_variant and is_vertical:
            try:
                print_info(f"🎨 Auto-rendering dedicated Facebook Reel variant with FB Follow Hook for '{slug}'...")
                fb_path = self.render_facebook_variant(slug=slug, original_video_path=final_video_path)
                if fb_path and fb_path != final_video_path and float(get_media_duration(fb_path) or 0.0) > 0.25:
                    from autotube.video.video_verifier import verify_rendered_video_screenshots
                    fb_audit = verify_rendered_video_screenshots(
                        video_path=fb_path,
                        scenes=scenes or [],
                        audit_dir=final_video_path.parent / f"{slug}_audit",
                        cuts=cuts,
                        gate=VisualQualityGate(min_confidence=80, min_coverage=75),
                        tag="fb_audit",
                    )
                    if fb_audit.get("blank_scenes") or fb_audit.get("mismatched_scenes"):
                        print_warning(
                            f"FB variant failed audit (blanks={fb_audit.get('blank_scenes')}, "
                            f"mismatches={fb_audit.get('mismatched_scenes')}); using verified base video."
                        )
                        try:
                            fb_path.unlink(missing_ok=True)
                        except Exception:
                            pass
                        self.last_fb_video = final_video_path
                    else:
                        self.last_fb_video = fb_path
                else:
                    self.last_fb_video = fb_path
            except Exception as fb_err:
                print_warning(f"Could not render Facebook variant in render_reel ({fb_err}); falling back to base video.")
                self.last_fb_video = final_video_path

        final_size_mb = final_video_path.stat().st_size / (1024 * 1024)
        if progress_callback:
            progress_callback(100, f"Render complete: {final_video_path.name} ({final_size_mb:.1f} MB)")

        return final_video_path

    def render_facebook_variant(self, slug: str, original_video_path: Path, force_rebuild: bool = False) -> Path:
        """Render a dedicated Facebook Reels variant of an existing Short.
        Replaces YouTube subscribe/bell overlay with Facebook follow/like hook banner (fb_follow_like_banner.png).
        Reuses all already-downloaded scene cuts, narration audio, and word captions (fast ~15-20s render).
        """
        props_path = REMOTION_PUBLIC_DIR / "demo-props" / f"{slug}.json"
        if not props_path.exists():
            return original_video_path

        fb_video_path = original_video_path.parent / f"{original_video_path.stem}_fb.mp4"
        if not force_rebuild and fb_video_path.exists() and fb_video_path.stat().st_size > 50000:
            return fb_video_path

        try:
            with open(props_path, "r", encoding="utf-8") as f:
                props_data = json.load(f)

            fb_banner_name = "fb_follow_like_banner.png"
            local_fb_banner = PROJECT_ROOT / "assets" / fb_banner_name
            target_public_fb_banner = REMOTION_PUBLIC_DIR / "assets" / fb_banner_name
            if local_fb_banner.exists() and not target_public_fb_banner.exists():
                target_public_fb_banner.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(local_fb_banner, target_public_fb_banner)

            # Check if Hindi
            is_hindi = any("\u0900" <= c <= "\u097F" for c in str(props_data))
            fb_page_name = self._resolve_fb_page_name()

            # Modify or add subscribe_cta overlay to Facebook Follow Hook
            has_fb_img = target_public_fb_banner.exists()
            has_cta = False
            for overlay in props_data.get("overlays", []):
                if overlay.get("type") in ("subscribe_cta", "subscribe_badge"):
                    overlay["text"] = "लाइक और फॉलो करें" if is_hindi else "LIKE & FOLLOW PAGE"
                    overlay["subtitle"] = f"🔔 {fb_page_name} पेज को अभी फॉलो करें" if is_hindi else f"🔔 Follow {fb_page_name}"
                    if has_fb_img:
                        overlay["imageSrc"] = f"assets/{fb_banner_name}"
                    else:
                        overlay.pop("imageSrc", None)
                    overlay["accentColor"] = "#2563EB"
                    has_cta = True

            if not has_cta:
                cuts = props_data.get("cuts", [])
                total_dur = max(
                    float(props_data.get("totalDurationSeconds") or 0.0),
                    float(cuts[-1].get("out_seconds", 25.0)) if cuts else 25.0,
                )
                new_overlay = {
                    "type": "subscribe_cta",
                    "in_seconds": max(1.0, round(total_dur - 5.5, 2)),
                    "out_seconds": max(2.0, round(total_dur - 0.2, 2)),
                    "text": "लाइक और फॉलो करें" if is_hindi else "LIKE & FOLLOW PAGE",
                    "subtitle": f"🔔 {fb_page_name} पेज को अभी फॉलो करें" if is_hindi else f"🔔 Follow {fb_page_name}",
                    "accentColor": "#2563EB",
                }
                if has_fb_img:
                    new_overlay["imageSrc"] = f"assets/{fb_banner_name}"
                props_data.setdefault("overlays", []).append(new_overlay)

            fb_props_path = REMOTION_PUBLIC_DIR / "demo-props" / f"{slug}_fb.json"
            with open(fb_props_path, "w", encoding="utf-8") as f:
                json.dump(props_data, f, indent=2, ensure_ascii=False)

            print_info(f"🎨 Rendering dedicated Facebook Reel variant with FB Follow Hook: {fb_video_path.name}...")
            target_comp = "ExplainerVertical"
            self._render_remotion_cli(
                composition_id=target_comp,
                props_path=fb_props_path,
                output_path=fb_video_path,
                is_vertical=True,
            )

            if fb_video_path.exists() and fb_video_path.stat().st_size > 50000:
                print_success(f"✅ Facebook Reel variant successfully rendered: {fb_video_path.name}")
                return fb_video_path
            else:
                print_warning("Remotion FB variant render incomplete; using base video.")
                return original_video_path
        except Exception as e:
            print_warning(f"Error rendering Facebook variant ({e}); falling back to base video.")
            return original_video_path
