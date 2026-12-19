"""Link-to-Replica Engine: Preserves the link's exact voiceover while replacing 100% of footage, captions & BGM."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import imageio_ffmpeg

from autotube.config import PROJECT_ROOT
from autotube.utils.console import print_info, print_success, print_warning
from autotube.utils.ffmpeg_helper import get_media_duration
from autotube.utils.file_utils import sanitize_filename
from autotube.utils.title_utils import (
    format_youtube_title,
    strip_social_engagement_prefix,
    truncate_at_word_boundary,
)
from autotube.video.noir_shorts_renderer import NoirShortsRenderer, generate_noir_seo_metadata


class ShortReplicaPipeline:
    """Downloads reference Short/Reel, keeps exact original voiceover, and replaces 100% of footage & BGM."""

    def __init__(self):
        self.ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        self.renderer = NoirShortsRenderer()

    def build_replica_from_url(
        self,
        url: str,
        title: str = "",
        script_override: str = "",
        custom_audio_path: Optional[Path] = None,
        preserve_original_voice: bool = True,
        voice: str = "Algenib",
        character_hint: str = "auto",
        bgm_path: Optional[Path] = None,
        bgm_volume: float = 0.18,
        voice_echo: int = 0,
        voice_dynamics: str = "off",
        voice_speed: float = 0.90,
        watermark_text: str = "@cosmochro",
        progress_callback: Optional[Callable[[int, str], None]] = None,
    ) -> Dict[str, Any]:
        """Download URL -> keep exact original audio/voice -> swap B&W cinema footage & BGM -> render 9:16 Short."""
        clean_url = (url or "").strip()
        if not clean_url:
            raise ValueError("Reference video URL is required for Link-to-Replica.")

        work_dir = PROJECT_ROOT / "temp" / f"replica_job_{int(time.time())}"
        work_dir.mkdir(parents=True, exist_ok=True)

        def _prog(pct: int, msg: str) -> None:
            if progress_callback:
                try:
                    progress_callback(pct, msg)
                except Exception:
                    pass

        _prog(8, "Downloading reference Short / Reel via yt-dlp...")
        ref_video, meta_title = self._download_reference_video(clean_url, work_dir)
        ref_dur = float(get_media_duration(ref_video) or 30.0) if ref_video else 30.0

        # Extract exact audio track from the link
        extracted_wav = work_dir / "link_original_audio.wav"
        has_extracted_audio = False
        if ref_video and ref_video.exists():
            try:
                subprocess.run(
                    [self.ffmpeg, "-y", "-i", str(ref_video), "-vn", "-ar", "48000", "-ac", "2", str(extracted_wav)],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                has_extracted_audio = extracted_wav.exists() and (get_media_duration(extracted_wav) or 0.0) > 1.0
            except Exception as exc:
                print_warning(f"Audio extraction notice ({exc})")

        chosen_audio_path: Optional[Path] = None
        should_strip_old_bgm = False

        if custom_audio_path and Path(custom_audio_path).exists():
            chosen_audio_path = Path(custom_audio_path)
            print_info(f"🎙️ Using uploaded custom voiceover instead of link audio: {chosen_audio_path.name}")
        elif preserve_original_voice and has_extracted_audio:
            chosen_audio_path = extracted_wav
            should_strip_old_bgm = True
            print_info("🎙️ [Replica] Preserving EXACT original voiceover from link (only replacing footage & BGM).")
        elif preserve_original_voice and not has_extracted_audio:
            raise RuntimeError("Could not extract valid audio/voiceover track from the provided link.")

        # Transcribe link audio / prepare script & clean title
        ref_transcript = ""
        if has_extracted_audio:
            _prog(16, "Transcribing voiceover for synced captions & scene matching...")
            _, ref_transcript = self.renderer._transcribe_with_whisper(extracted_wav, fallback_text="")

        clean_script = (script_override or "").strip()
        resolved_title = (title or "").strip()
        if not chosen_audio_path and not clean_script:
            # Speak exact reference narration when clearly transcribed; otherwise adapt a Dark Mindset monologue
            if ref_transcript and len(ref_transcript.split()) >= 8 and ref_transcript.isascii():
                _prog(22, f"Preparing OpenMontage deep voiceover ({voice}) for link narration...")
                clean_script = " ".join(ref_transcript.split())[:650]
            else:
                _prog(22, "Adapting reference structure into Dark Mindset AI script...")
                adapted = self._adapt_replica_script(
                    reference_transcript=ref_transcript,
                    reference_title=meta_title or resolved_title,
                    target_duration=min(38, max(24, int(round(ref_dur)))),
                )
                clean_script = adapted["narration"]
                if not resolved_title:
                    resolved_title = adapted["title"]
        if not resolved_title:
            resolved_title = self._make_clean_title(clean_script or ref_transcript, meta_title)

        resolved_title = format_youtube_title(resolved_title, is_short=True)

        resolved_character = character_hint
        if not resolved_character or str(resolved_character).lower().strip() in ("auto", "detect", "match_link"):
            _prog(19, "Detecting exact character from reference Short / Reel...")
            resolved_character = self._detect_source_character(ref_video=ref_video, meta_title=meta_title, transcript=ref_transcript)
            print_info(f"🎭 [Replica] Auto-detected link character: '{resolved_character}' (strict lock enabled).")

        # Build clean stopword-free visual scenes from transcript/script so B-roll matches every beat
        effective_text = clean_script or ref_transcript or resolved_title
        raw_sentences = [
            s.strip()
            for s in re.split(r"[.!?\n]+", effective_text)
            if len(s.strip()) > 6
        ] or [effective_text]
        replica_scenes = [
            {
                "scene_number": s_idx + 1,
                "narration": sent,
                "search_keywords": self.renderer._extract_noir_keywords(sent, limit=3),
            }
            for s_idx, sent in enumerate(raw_sentences)
        ]

        # 100% fresh footage from Cinema Vault + online Noir B-roll (never reuse the source URL's video frames)
        result = self.renderer.render_noir_short(
            title=resolved_title,
            script_text=clean_script or ref_transcript,
            scenes=replica_scenes,
            voice=voice,
            custom_audio_path=chosen_audio_path,
            bgm_path=bgm_path,
            bgm_volume=bgm_volume,
            character_hint=resolved_character,
            watermark_text=watermark_text,
            external_raw_clips=None,
            strip_background_music=should_strip_old_bgm,
            voice_echo=voice_echo,
            voice_dynamics=voice_dynamics,
            voice_speed=voice_speed,
            progress_callback=progress_callback,
        )
        result["reference_url"] = clean_url
        result["reference_transcript"] = ref_transcript
        result["transcript"] = result.get("transcript") or ref_transcript or clean_script
        result["character_detected"] = resolved_character
        if not result.get("description") or not result.get("tags"):
            fallback_seo = generate_noir_seo_metadata(
                title=resolved_title,
                transcript=result["transcript"],
                character_hint=resolved_character,
                source_title=meta_title,
                preserve_user_title=bool((title or "").strip()),
            )
            result["title"] = result.get("title") or fallback_seo["title"]
            result["description"] = fallback_seo["description"]
            result["tags"] = fallback_seo["tags"]
            result["tags_string"] = fallback_seo["tags_string"]
            result["pinned_comment"] = fallback_seo["pinned_comment"]
        else:
            result["title"] = result.get("title") or resolved_title
        result["preserved_link_voice"] = bool(chosen_audio_path == extracted_wav)
        print_success(f"✅ [ShortReplica] Built fresh-footage Replica with preserved voiceover: {result['video_filename']}")
        return result

    @staticmethod
    def _get_ytdlp_cookie_opts() -> Dict[str, Any]:
        """Return yt-dlp cookie options if a cookies.txt file is configured/present."""
        from autotube.media.youtube_harvester import YouTubeHarvester

        cookie_file = YouTubeHarvester.resolve_cookies_file()
        if cookie_file:
            return {"cookiefile": str(cookie_file)}
        return {}

    def _download_reference_video(self, url: str, work_dir: Path) -> tuple[Optional[Path], str]:
        from autotube.media.youtube_harvester import YouTubeHarvester

        out_tpl = str(work_dir / "ref_%(id)s.%(ext)s")
        # Format priority: separate streams -> single mp4 -> any webm/mp4 -> absolute best
        # Allow height<=1920 so vertical 1080x1920 Shorts preserve crisp 1080p HD streams
        FORMAT_CHAIN = [
            "bestvideo[ext=mp4][height<=1920]+bestaudio[ext=m4a]/bestvideo[ext=mp4]+bestaudio/best[ext=mp4]/bestvideo+bestaudio/best",
            "bestvideo+bestaudio/best",
            "best",
        ]
        info, err = YouTubeHarvester.download_url_resilient(
            url=url,
            out_template=out_tpl,
            formats=FORMAT_CHAIN,
            timeout_seconds=30,
            merge_output_format="mp4",
            retries=2,
        )
        if err is not None:
            raise RuntimeError(f"yt-dlp could not download video after all format attempts: {err}")

        title = str((info or {}).get("title") or "")
        files = [p for p in work_dir.glob("ref_*") if p.is_file() and p.suffix.lower() in {".mp4", ".webm", ".mkv", ".mov"}]
        if not files:
            raise RuntimeError("Could not download video file from the provided Short/Reel link.")
        return files[0], title

    def _detect_source_character(self, ref_video: Optional[Path], meta_title: str, transcript: str) -> str:
        """Identify exact character featured in source Short/Reel (distinguishing Heath vs Joaquin Joker)."""
        blob = f"{meta_title} {transcript}".lower()
        if any(k in blob for k in ("shelby", "peaky", "cillian")):
            return "shelby"
        if any(k in blob for k in ("bateman", "american psycho", "christian bale", "sigma suit")):
            return "bateman"
        if any(k in blob for k in ("joaquin", "arthur fleck", "joker 2019", "folie")):
            return "joker_joaquin"
        if any(k in blob for k in ("heath", "dark knight", "jokerwithpain", "joker")):
            return "joker_heath"

        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if api_key and ref_video and ref_video.exists():
            try:
                from google import genai
                from google.genai import types
                from autotube.scripting.generator import CANDIDATE_MODELS

                dur = float(get_media_duration(ref_video) or 8.0)
                sample_pts = [min(dur * 0.15, 1.5), min(dur * 0.55, 6.0)]
                parts: list[Any] = [
                    "Inspect these video frames (including any burned @handle or actor on screen). "
                    "Which single Dark Mindset cinema character matches best? "
                    "Pick strictly one JSON value:\n"
                    "- joker_heath (Heath Ledger The Dark Knight Joker)\n"
                    "- joker_joaquin (Joaquin Phoenix Arthur Fleck 2019 Joker)\n"
                    "- shelby (Cillian Murphy Thomas Shelby Peaky Blinders)\n"
                    "- bateman (Christian Bale Patrick Bateman American Psycho)\n"
                    "- dark_mindset (no specific actor / generic noir or motivational reel)\n"
                    'Return JSON only: {"character": "dark_mindset"}'
                ]
                frame_paths = []
                for idx, ts in enumerate(sample_pts):
                    fp = ref_video.parent / f"_char_probe_{idx}.jpg"
                    subprocess.run(
                        [self.ffmpeg, "-y", "-ss", f"{ts:.2f}", "-i", str(ref_video), "-vframes", "1", "-q:v", "5", str(fp)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                    if fp.exists() and fp.stat().st_size > 2000:
                        frame_paths.append(fp)
                        parts.append(types.Part.from_bytes(data=fp.read_bytes(), mime_type="image/jpeg"))

                if frame_paths:
                    client = genai.Client(api_key=api_key)
                    for m in CANDIDATE_MODELS:
                        try:
                            resp = client.models.generate_content(
                                model=m, contents=parts, config={"response_mime_type": "application/json"}
                            )
                            parsed = json.loads((resp.text or "").strip())
                            ch = str(parsed.get("character") or "").lower().strip()
                            if ch == "joker":
                                ch = "joker_heath"
                            if ch in ("joker_heath", "joker_joaquin", "shelby", "bateman", "dark_mindset"):
                                return ch
                        except Exception:
                            continue
            except Exception:
                pass
        return "dark_mindset"

    @staticmethod
    def _make_clean_title(transcript: str, meta_title: str) -> str:
        raw = strip_social_engagement_prefix(meta_title or "")
        raw = raw.split("#")[0].strip()
        if raw and len(raw) >= 6 and not raw.lower().startswith(("video", "reel", "facebook")):
            return truncate_at_word_boundary(raw, 88)
        clean_tr = " ".join((transcript or "").strip().split())
        if clean_tr:
            first_sentence = re.split(r"[.!?\n]", clean_tr)[0].strip()
            words = (first_sentence or clean_tr).split()
            return truncate_at_word_boundary(" ".join(words[:14]), 88).rstrip(",.")
        fallback = sanitize_filename(meta_title or "Dark Mindset Replica").replace("_", " ").title()
        return truncate_at_word_boundary(fallback, 88)

    def _adapt_replica_script(
        self,
        reference_transcript: str,
        reference_title: str,
        target_duration: int = 32,
    ) -> Dict[str, str]:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if api_key and (reference_transcript or reference_title):
            try:
                from google import genai
                from autotube.scripting.generator import CANDIDATE_MODELS

                client = genai.Client(api_key=api_key)
                prompt = (
                    f"Adapt this reference viral Short/Reel into a copyright-safe, original, deeply emotional Dark Truth / Stoic Mindset monologue (~62-78 words, ~{target_duration}s at 0.90x slow delivery).\n"
                    f"Make it hit the viewer straight in the chest: open in the first 2 seconds with a raw second-person 'you' pain/truth hook that makes them stop scrolling, deliver an unforgettable emotional shift in the middle, and finish with a devastating closing reflection + 4-7 word viewer confession mirror (e.g. 'Be honest—who came to mind first?' or 'Drop 100% if you learned this alone.') that loops seamlessly back into the opening line.\n"
                    "STRICTLY ZERO 'subscribe', 'follow', or 'like' begging. Keep the emotional angle and rhythm sharp without copying word-for-word.\n"
                    f"Reference title: {reference_title}\n"
                    f"Reference transcript: {reference_transcript[:1200]}\n\n"
                    'Return JSON only: {"title": "piercing complete Dark Truth title (50-85 chars, never cut mid-word) #Shorts", "narration": "clean spoken monologue"}'
                )
                for m in CANDIDATE_MODELS:
                    try:
                        resp = client.models.generate_content(
                            model=m, contents=prompt, config={"response_mime_type": "application/json"}
                        )
                        data = json.loads((resp.text or "").strip())
                        if data.get("narration"):
                            adapted_title = str(data.get("title") or "Cold Truth Hits Harder #Shorts")
                            adapted_narr = str(data["narration"]).strip()
                            try:
                                from autotube.scripting.script_quality_gate import ScriptQualityGate
                                adapted_narr, _, qa_rep = ScriptQualityGate().verify_studio_payload(
                                    adapted_narr,
                                    title=adapted_title,
                                    topic=reference_title or adapted_title,
                                    language="en",
                                    is_short=True,
                                    is_dark_mindset=True,
                                    target_duration=target_duration,
                                    auto_fix=True,
                                    use_ai=False,
                                )
                                print_info(f"🛡️ [Replica ScriptQA] Score {qa_rep['score']}/100")
                            except Exception:
                                pass
                            return {
                                "title": adapted_title,
                                "narration": adapted_narr,
                            }
                    except Exception:
                        continue
            except Exception:
                pass

        base = (reference_transcript or "").strip()
        if base and len(base.split()) >= 12:
            return {
                "title": format_youtube_title(reference_title or "Cold Reality Check", is_short=True),
                "narration": " ".join(base.split()[:85]),
            }
        return {
            "title": "You Outgrew People Who Needed You Weak #Shorts",
            "narration": (
                "Notice who goes quiet the exact second you stop fixing their mess. "
                "For years you gave loyalty, late nights, and pieces of your peace to people who only loved how useful you were. "
                "The hardest truth isn't that they walked away—it's realizing they never even noticed you were drowning. "
                "Be honest—did you stay silent just to keep peace for someone else? "
                "Stop shrinking yourself."
            ),
        }
