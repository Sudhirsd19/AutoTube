"""End-to-End 1080x1920 B&W Noir Dark Mindset Shorts Renderer (Voice + Cinema QA + Captions)."""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont

from autotube.config import PROJECT_ROOT
from autotube.media.background_music import BackgroundMusicManager
from autotube.media.cinema_vault import CinemaVaultManager
from autotube.media.visual_quality_gate import VisualQualityGate
from autotube.utils.console import print_info, print_success, print_warning
from autotube.utils.ffmpeg_helper import get_media_dimensions, get_media_duration
from autotube.utils.file_utils import sanitize_filename
from autotube.utils.title_utils import (
    format_youtube_title,
    strip_social_engagement_prefix,
    truncate_at_word_boundary,
)


OUTPUT_SHORTS_DIR = PROJECT_ROOT / "output" / "shorts"
DEFAULT_NOIR_BGM = PROJECT_ROOT / "assets" / "audio" / "noir_piano" / "bgm_lost_piano.mp3"
FONT_PRIMARY = PROJECT_ROOT / "assets" / "fonts" / "Poppins-Black.ttf"
FONT_WATERMARK = PROJECT_ROOT / "assets" / "fonts" / "Poppins-Bold.ttf"
USED_NOIR_STOCK_FILE = PROJECT_ROOT / "config" / "used_noir_stock_ids.json"
USED_NOIR_YT_FILE = PROJECT_ROOT / "config" / "used_noir_yt_ids.json"

_NOIR_BROLL_QUERIES = [
    "dark rainy night city street neon reflection",
    "man walking alone dark alley silhouette fog",
    "luxury car driving night city lights rain",
    "dark shadow silhouette window moody dramatic",
    "man standing rain dark moody night cinema",
    "chess king dark moody dramatic shadow",
    "smoke dark black background moody dramatic",
    "stormy night dark ocean waves dramatic",
]

_ACTOR_YT_QUERIES = {
    "joker_heath": [
        "Heath Ledger Joker Dark Knight iconic scenes 4K -joaquin -phoenix",
        "Heath Ledger Joker hospital interrogation scene 4K -joaquin",
        "The Dark Knight Joker best dark edits clean 4K -joaquin",
    ],
    "joker_joaquin": [
        "Joaquin Phoenix Joker 2019 Arthur Fleck scenes 4K -heath -ledger",
        "Joaquin Phoenix Joker stairs cigarette mirror scene -heath",
        "Arthur Fleck Joker transformation dark scene 4K -heath",
    ],
    "shelby": [
        "Thomas Shelby Peaky Blinders best scenes 4K -joker",
        "Cillian Murphy Tommy Shelby walking smoke dark scene",
        "Peaky Blinders Thomas Shelby cold moments 4K",
    ],
    "bateman": [
        "Patrick Bateman American Psycho suit walking 4K",
        "Christian Bale Patrick Bateman night office scene 4K",
        "American Psycho Patrick Bateman headphones rain scene",
    ],
}

GOLD_POWER_WORDS = {
    "TRUTH", "SILENCE", "SILENT", "RESPECT", "POWER", "CONTROL", "MIND",
    "ALONE", "MASK", "SMILE", "WEAK", "STRONG", "FAKE", "REAL", "FEAR",
    "CHARACTER", "LOST", "CONSEQUENCE", "DISCIPLINE", "NEVER", "ALWAYS",
    "PAUSE", "PSYCHOLOGY", "VALUE", "ENEMY", "WATCH", "LEAVE", "WALK",
}

_NOIR_KEYWORD_HASHTAGS = {
    "friend": "#FakeFriends",
    "friends": "#FakeFriends",
    "fake": "#FakePeople",
    "trust": "#TrustIssues",
    "silent": "#SilenceIsPower",
    "silence": "#SilenceIsPower",
    "respect": "#SelfRespect",
    "power": "#DarkPsychology",
    "control": "#EmotionalControl",
    "boundaries": "#Boundaries",
    "boundary": "#Boundaries",
    "loyal": "#Loyalty",
    "loyalty": "#Loyalty",
    "betray": "#Betrayal",
    "alone": "#Solitude",
    "lonely": "#Solitude",
    "fear": "#FearlessMindset",
    "discipline": "#Discipline",
    "focus": "#Focus",
    "weak": "#MentalStrength",
    "strong": "#MentalStrength",
    "react": "#Stoicism",
    "reacting": "#Stoicism",
    "calm": "#StoicMindset",
    "angry": "#EmotionalMastery",
    "anger": "#EmotionalMastery",
    "toxic": "#ToxicPeople",
    "truth": "#ColdTruth",
    "lie": "#HumanBehavior",
    "lies": "#HumanBehavior",
    "smile": "#ReadPeople",
    "watch": "#Observation",
    "observe": "#Observation",
    "leave": "#WalkAway",
    "walk": "#WalkAway",
}

_CHARACTER_HASHTAGS = {
    "shelby": "#ThomasShelby",
    "tommy": "#ThomasShelby",
    "peaky": "#PeakyBlinders",
    "joker": "#JokerMindset",
    "joker_heath": "#JokerMindset",
    "joker_joaquin": "#ArthurFleck",
    "heath": "#HeathLedger",
    "joaquin": "#JoaquinPhoenix",
    "bateman": "#SigmaMindset",
    "patrick": "#SigmaMindset",
}


def generate_noir_seo_metadata(
    title: str = "",
    transcript: str = "",
    character_hint: str = "dark_mindset",
    source_title: str = "",
    preserve_user_title: bool = True,
) -> Dict[str, Any]:
    """Build English Dark Mindset YouTube title, description, tags, and pinned comment from voice transcript."""
    clean_transcript = " ".join((transcript or "").split()).strip()
    raw_title = " ".join((title or "").split()).strip()
    clean_source = strip_social_engagement_prefix(source_title or "").split("#")[0].strip()

    generic_titles = {
        "", "dark mindset", "dark mindset #shorts", "dark mindset short",
        "dark mindset short #shorts", "dark mindset replica", "custom short",
        "custom short #shorts", "custom video", "shorts", "video", "reel",
    }
    has_explicit_user_title = (
        preserve_user_title
        and bool(raw_title)
        and raw_title.lower().strip() not in generic_titles
        and len(re.sub(r"#\w+", "", raw_title).strip()) >= 6
    )

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        try:
            from autotube.config import get_config
            api_key = (getattr(get_config(), "gemini_api_key", "") or "").strip()
        except Exception:
            api_key = ""

    ai_title = ""
    ai_summary = ""
    ai_hashtags: List[str] = []
    ai_pinned = ""

    if api_key and (clean_transcript or raw_title or clean_source):
        try:
            from google import genai
            from autotube.scripting.generator import CANDIDATE_MODELS

            client = genai.Client(api_key=api_key)
            prompt = (
                "You are a viral YouTube Shorts strategist for '@cosmochro' (US English Dark Mindset, Stoic Philosophy & Dark Psychology).\n"
                f"Character visual vibe: {character_hint or 'dark_mindset'}.\n"
                f"Seed title: {raw_title or clean_source}\n"
                f"Spoken voiceover transcript: {clean_transcript[:1000]}\n\n"
                "Generate clean, authentic, high-retention metadata directly matching this exact spoken monologue.\n"
                "Return strict JSON only:\n"
                "{\n"
                '  "title": "piercing complete Dark Truth / Psychology title (50-85 chars, complete phrase, never cut mid-word) ending with #Shorts (no brackets like [Video], no fake numbers)",\n'
                '  "summary": "2 raw, emotionally resonant psychological sentences capturing the dark truth from the spoken words.",\n'
                '  "hashtags": ["#Shorts", "#DarkPsychology", "#DarkMindset", "#ColdTruth", "<4 more topic-specific hashtags>"],\n'
                '  "pinned_comment": "A heart-hitting confession or Type 1 vs Type 2 debate trigger tied to this exact pain/truth so viewers immediately reply with their story or choice (e.g., \'Be honest—did you learn this from betrayal or silence? Type 1 for Betrayal, 2 for Silence 👇\')."\n'
                "}"
            )
            for model_name in CANDIDATE_MODELS:
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config={"response_mime_type": "application/json"},
                    )
                    parsed = json.loads((resp.text or "").strip())
                    if isinstance(parsed, dict) and parsed.get("summary"):
                        ai_title = str(parsed.get("title") or "").strip()
                        ai_summary = str(parsed.get("summary") or "").strip()
                        raw_tags = parsed.get("hashtags") or []
                        if isinstance(raw_tags, list):
                            ai_hashtags = [
                                "#" + re.sub(r"[^A-Za-z0-9_]", "", str(t).lstrip("#"))
                                for t in raw_tags
                                if re.sub(r"[^A-Za-z0-9_]", "", str(t).lstrip("#"))
                            ]
                        ai_pinned = str(parsed.get("pinned_comment") or "").strip()
                        break
                except Exception:
                    continue
        except Exception:
            pass

    # 1. Resolve Final Title (always clean English + #Shorts, word-boundary safe <= 100 chars)
    if has_explicit_user_title:
        final_title = raw_title
    elif ai_title and len(ai_title) >= 8:
        final_title = ai_title
    elif clean_source and len(clean_source) >= 6 and not clean_source.lower().startswith(("video", "reel", "facebook")):
        final_title = truncate_at_word_boundary(clean_source, 88).rstrip(" .,:-")
    elif clean_transcript:
        first_sent = re.split(r"[.!?\n]", clean_transcript)[0].strip()
        words = first_sent.split()
        final_title = truncate_at_word_boundary(" ".join(words[:14]), 88).rstrip(" ,;:-") if words else "Cold Truth About Silence"
    else:
        final_title = "Silence Reveals Everything"

    final_title = format_youtube_title(final_title, is_short=True)

    # 2. Build Targeted English Hashtags (never Hindi/legacy filler)
    char_low = (character_hint or "").lower().strip()
    char_tag = next((v for k, v in _CHARACTER_HASHTAGS.items() if k in char_low), "#DarkMindset")
    base_tags = ["#Shorts", "#DarkPsychology", "#StoicMindset", "#Mindset", char_tag, "#ColdTruth"]

    kw_tags: List[str] = []
    blob_words = re.findall(r"[a-zA-Z]{4,}", f"{final_title} {clean_transcript}".lower())
    for w in blob_words:
        mapped = _NOIR_KEYWORD_HASHTAGS.get(w)
        if mapped and mapped not in kw_tags:
            kw_tags.append(mapped)

    banned_tags = {"#hindistories", "#hindi", "#bharathistory", "#mystery"}
    merged_tags: List[str] = []
    for tag in (["#Shorts", char_tag] + ai_hashtags + kw_tags + base_tags):
        clean_t = "#" + re.sub(r"[^A-Za-z0-9_]", "", tag.lstrip("#"))
        if len(clean_t) > 2 and clean_t.lower() not in banned_tags and clean_t.lower() not in {m.lower() for m in merged_tags}:
            merged_tags.append(clean_t)
        if len(merged_tags) >= 8:
            break

    # 3. Build Structured Shorts Description
    if ai_summary:
        summary_block = ai_summary
    elif clean_transcript:
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean_transcript) if len(s.strip()) > 6]
        excerpt = " ".join(sents[:3]).strip() or clean_transcript[:240]
        if len(excerpt) > 260:
            excerpt = excerpt[:257].rsplit(" ", 1)[0] + "..."
        summary_block = excerpt
    else:
        summary_block = "Watch closely, stay disciplined, and notice how silence exposes true intentions."

    hashtags_line = " ".join(merged_tags[:8])
    final_description = (
        f"{final_title}\n\n"
        f"{summary_block}\n\n"
        "💬 Do you agree with this mindset? Drop your thoughts below.\n"
        "🔔 Subscribe to @cosmochro for daily Dark Psychology & Stoic Mindset truths.\n\n"
        f"{hashtags_line}"
    )

    # 4. Build Engaging Pinned Comment (emotional confession / polarizing choice trigger)
    if ai_pinned and "jab aap" not in ai_pinned.lower():
        final_pinned = ai_pinned
    else:
        first_hook = re.split(r"[.!?]", clean_transcript)[0].strip() if clean_transcript else ""
        if first_hook and len(first_hook.split()) >= 4:
            final_pinned = (
                f'"{first_hook[:105].strip()}" — Be honest: did you learn this the hard way? '
                "Drop 'ME' if it still stings, or tell us why below 👇"
            )
        else:
            final_pinned = (
                "💔 Silence isn't empty—it's the moment you see everyone clearly. "
                "Type '1' if you cut people off quietly, or '2' if you confront them 👇"
            )

    return {
        "title": final_title,
        "description": final_description,
        "tags": merged_tags,
        "tags_string": ", ".join(merged_tags),
        "hashtags_line": hashtags_line,
        "pinned_comment": final_pinned,
        "channel": "english",
    }


_NOIR_STOPWORDS = {
    "this", "that", "with", "they", "from", "your", "when", "what", "just", "have",
    "will", "would", "people", "never", "always", "about", "more", "than", "into",
    "then", "them", "only", "their", "been", "were", "there", "which", "could",
    "should", "someone", "something", "everyone", "everything", "nothing", "because",
    "before", "after", "really", "actually", "most", "some", "make", "know", "think",
    "does", "doing", "done", "even", "much", "very", "want", "need", "like", "here",
    "where", "look", "looks", "thing", "things", "good", "best", "said", "says",
}

_NOIR_CONCEPT_MAP = [
    (("silence", "silent", "quiet", "mute", "nois"), "dark moody silent man rain window"),
    (("fake", "betray", "mask", "lie", "lies", "deceit", "manipul"), "dark shadow silhouette suit night"),
    (("alone", "lonely", "solitude", "walk", "leave", "distance"), "man walking alone dark alley fog"),
    (("time", "patience", "wait", "clock", "late"), "vintage pocket watch dark shadow"),
    (("power", "control", "mind", "ego", "chess", "strategy", "smart"), "chess king dark moody dramatic shadow"),
    (("anger", "react", "calm", "storm", "chaos", "fear"), "stormy night dark ocean waves dramatic"),
    (("money", "rich", "success", "grind", "luxury", "empire"), "luxury dark car city night lights"),
    (("focus", "work", "discipline", "night", "grind"), "silhouette thinker dark desk lamp"),
    (("mirror", "eye", "eyes", "reflect", "truth"), "dramatic man mirror shadow dark portrait"),
]


class NoirShortsRenderer:
    """Produces monochrome dark cinema YouTube Shorts with mastered calm voice, BGM, and synced captions."""

    def __init__(self):
        self.ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        self.vault = CinemaVaultManager()
        self.qa_gate = VisualQualityGate()
        self.bgm_mgr = BackgroundMusicManager()

    def render_noir_short(
        self,
        title: str,
        script_text: str = "",
        scenes: Optional[List[Dict[str, Any]]] = None,
        voice: str = "voicestudio_cosmochro",
        custom_audio_path: Optional[Path] = None,
        bgm_path: Optional[Path] = None,
        bgm_volume: float = 0.25,
        character_hint: Optional[str] = "auto",
        watermark_text: str = "@cosmochro",
        output_dir: Optional[Path] = None,
        external_raw_clips: Optional[List[Path]] = None,
        strip_background_music: bool = False,
        voice_echo: int = 0,
        voice_dynamics: str = "off",
        voice_speed: float = 0.90,
        progress_callback: Optional[Callable[[int, str], None]] = None,
    ) -> Dict[str, Any]:
        """Thread-safe wrapper propagating ``voice_speed`` (default 0.90x) into Noir synthesis."""
        import threading
        from autotube.voice.audio_effects import DEFAULT_VOICE_SPEED, normalize_voice_speed

        tls = getattr(self, "_voice_speed_tls", None)
        if tls is None:
            tls = threading.local()
            self._voice_speed_tls = tls
        prev_speed = getattr(tls, "value", DEFAULT_VOICE_SPEED)
        tls.value = normalize_voice_speed(voice_speed, default=DEFAULT_VOICE_SPEED)
        try:
            return self._render_noir_short_core(
                title=title,
                script_text=script_text,
                scenes=scenes,
                voice=voice,
                custom_audio_path=custom_audio_path,
                bgm_path=bgm_path,
                bgm_volume=bgm_volume,
                character_hint=character_hint,
                watermark_text=watermark_text,
                output_dir=output_dir,
                external_raw_clips=external_raw_clips,
                strip_background_music=strip_background_music,
                voice_echo=voice_echo,
                voice_dynamics=voice_dynamics,
                progress_callback=progress_callback,
            )
        finally:
            tls.value = prev_speed

    def _render_noir_short_core(
        self,
        title: str,
        script_text: str = "",
        scenes: Optional[List[Dict[str, Any]]] = None,
        voice: str = "voicestudio_cosmochro",
        custom_audio_path: Optional[Path] = None,
        bgm_path: Optional[Path] = None,
        bgm_volume: float = 0.25,
        character_hint: Optional[str] = "auto",
        watermark_text: str = "@cosmochro",
        output_dir: Optional[Path] = None,
        external_raw_clips: Optional[List[Path]] = None,
        strip_background_music: bool = False,
        voice_echo: int = 0,
        voice_dynamics: str = "off",
        progress_callback: Optional[Callable[[int, str], None]] = None,
    ) -> Dict[str, Any]:
        """Render complete 1080x1920 B&W Dark Mindset Short from script or uploaded voiceover."""
        from autotube.voice.dynamic_director import normalize_dynamics_mode, strip_delivery_tags
        dyn_mode = normalize_dynamics_mode(voice_dynamics)
        slug = sanitize_filename(title or "noir_mindset_short")
        work_dir = PROJECT_ROOT / "temp" / f"noir_{slug}_{int(time.time())}"
        work_dir.mkdir(parents=True, exist_ok=True)
        out_dir = output_dir or OUTPUT_SHORTS_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        out_video = out_dir / f"{slug}_{int(time.time())}.mp4"

        def _prog(pct: int, msg: str) -> None:
            if progress_callback:
                try:
                    progress_callback(pct, msg)
                except Exception:
                    pass

        # 1. Resolve or synthesize clean voiceover WAV + word timestamps
        _prog(15, "Preparing calm voiceover & extracting speech timing...")
        voice_wav = work_dir / "voice_mastered.wav"
        raw_voice_path, timed_words, resolved_transcript = self._prepare_voice_and_words(
            script_text=script_text,
            voice=voice,
            custom_audio_path=custom_audio_path,
            scenes=scenes,
            work_dir=work_dir,
            voice_dynamics=dyn_mode,
        )
        from autotube.voice.voice_cloner import is_cloned_voice_id
        from autotube.voice.tts_engine import is_explicit_elevenlabs_voice
        clean_voice_flag = is_cloned_voice_id(voice) or is_explicit_elevenlabs_voice(voice)
        self._master_voice_wav(
            raw_voice_path,
            voice_wav,
            strip_background_music=strip_background_music,
            voice_echo=voice_echo,
            voice_dynamics=dyn_mode,
            preserve_clean_voice=clean_voice_flag,
        )
        audio_dur = max(4.0, float(get_media_duration(voice_wav) or 30.0))

        # 2. Mix voiceover with emotional Dark Piano BGM + normalize to -14 LUFS
        _prog(32, "Mixing Dark Piano BGM and normalizing loudness (-14 LUFS)...")
        active_bgm = self._resolve_noir_bgm(bgm_path)
        mixed_wav = work_dir / "master_mixed.wav"
        self._mix_and_loudnorm(
            voice_wav,
            active_bgm,
            mixed_wav,
            audio_dur,
            bgm_volume=bgm_volume,
            voice_dynamics=dyn_mode,
        )

        # 3. Build zero-repeat scene timeline covering exact audio_dur (characters 1.0x, stock footage 0.80x)
        _prog(50, "Selecting unique cinema & slow-mo noir footage cuts...")
        clean_script_text = strip_delivery_tags(script_text)
        scene_plan = self._build_scene_durations(scenes, resolved_transcript or clean_script_text, audio_dur)
        rendered_cuts = self._prepare_and_verify_scenes(
            scene_plan=scene_plan,
            total_dur=audio_dur,
            character_hint=character_hint,
            work_dir=work_dir,
            external_raw_clips=external_raw_clips,
        )

        # 4. Concatenate B&W scenes to exact audio duration
        _prog(72, "Concatenating monochrome Noir timeline...")
        base_mp4 = work_dir / "bw_montage.mp4"
        self._concat_scenes(rendered_cuts, base_mp4, work_dir)

        # 5. Burn minimalist White/Gold kinetic captions + watermark & mux final audio
        _prog(86, "Burning word-synced captions & mastering final 1080x1920 MP4...")
        self._render_final_with_captions(
            base_video=base_mp4,
            mixed_audio=mixed_wav,
            timed_words=timed_words,
            total_dur=audio_dur,
            out_video=out_video,
            watermark_text=watermark_text,
            work_dir=work_dir,
        )

        final_dur = float(get_media_duration(out_video) or audio_dur)
        size_mb = round(out_video.stat().st_size / (1024 * 1024), 2)
        final_text = resolved_transcript or clean_script_text
        seo_meta = generate_noir_seo_metadata(
            title=title,
            transcript=final_text,
            character_hint=character_hint or "dark_mindset",
            preserve_user_title=True,
        )
        _prog(100, f"Noir Short rendered ({final_dur:.1f}s, {size_mb} MB)")
        print_success(f"✅ [NoirRenderer] Rendered: {out_video.name} ({final_dur:.2f}s, {size_mb} MB)")
        return {
            "video_path": out_video,
            "video_filename": out_video.name,
            "duration": final_dur,
            "size_mb": size_mb,
            "transcript": final_text,
            "bgm_used": active_bgm.name if active_bgm else "none",
            "title": seo_meta["title"],
            "description": seo_meta["description"],
            "tags": seo_meta["tags"],
            "tags_string": seo_meta["tags_string"],
            "pinned_comment": seo_meta["pinned_comment"],
        }

    def _prepare_voice_and_words(
        self,
        script_text: str,
        voice: str,
        custom_audio_path: Optional[Path],
        scenes: Optional[List[Dict[str, Any]]],
        work_dir: Path,
        voice_dynamics: str = "off",
    ) -> Tuple[Path, List[Dict[str, Any]], str]:
        from autotube.voice.dynamic_director import (
            normalize_dynamics_mode,
            strip_delivery_tags,
            synthesize_dynamic_narration,
        )

        if custom_audio_path and Path(custom_audio_path).exists():
            src_audio = Path(custom_audio_path)
            print_info(f"🎙️ Using user's uploaded calm voiceover: {src_audio.name}")
            words, transcript = self._transcribe_with_whisper(src_audio, fallback_text=strip_delivery_tags(script_text))
            return src_audio, words, transcript

        raw_script = (script_text or "").strip()
        clean_text = strip_delivery_tags(raw_script)
        if not clean_text:
            raise ValueError("Either script_text or custom_audio_path is required to render Short.")

        synth_path = work_dir / "raw_synth.mp3"
        v_low = (voice or "").lower().strip()
        dyn_mode = normalize_dynamics_mode(voice_dynamics)
        tts_words: List[Dict[str, Any]] = []

        from autotube.voice.voice_cloner import VoiceCloneEngine, is_cloned_voice_id
        from autotube.voice.tts_engine import TTSEngine, is_explicit_elevenlabs_voice
        from autotube.voice.gemini_tts import is_gemini_voice_id

        from autotube.voice.audio_effects import (
            DEFAULT_VOICE_SPEED,
            normalize_voice_speed,
            scale_tts_result_speed,
            speed_to_edge_rate,
        )

        tls = getattr(self, "_voice_speed_tls", None)
        resolved_speed = normalize_voice_speed(
            getattr(tls, "value", DEFAULT_VOICE_SPEED) if tls is not None else DEFAULT_VOICE_SPEED,
            default=DEFAULT_VOICE_SPEED,
        )
        resolved_rate_str = speed_to_edge_rate(resolved_speed)

        if dyn_mode != "off":
            base_style = (
                "Calm, menacing, theatrical psychological storyteller with sharp intensity and measured pauses."
                if is_cloned_voice_id(v_low)
                else (
                    "Natural, expressive cinema narrator with warm studio presence and clear articulation."
                    if is_explicit_elevenlabs_voice(v_low)
                    else "Deep, slow, brooding dark psychology cinema narrator with rich low baritone bass, calm authority."
                )
            )
            target_v = (
                "voicestudio_cosmochro"
                if v_low in ("voicestudio_cosmochro", "cosmochro_calm", "voicestudio_local")
                else ("Algenib" if v_low in ("", "auto") else (voice or "Algenib"))
            )
            is_strict_clone = is_cloned_voice_id(v_low) or v_low in (
                "voicestudio_cosmochro",
                "cosmochro_calm",
                "voicestudio_local",
            )
            dyn_kwargs = dict(
                text=raw_script,
                output_audio_path=synth_path,
                voice=target_v,
                dynamics_mode=dyn_mode,
                language="auto",
                base_style=base_style,
                scenes=scenes,
                voice_speed=resolved_speed,
            )
            try:
                import inspect
                if "allow_clone_fallback" in inspect.signature(synthesize_dynamic_narration).parameters:
                    dyn_kwargs["allow_clone_fallback"] = not is_strict_clone
            except Exception:
                pass
            res = synthesize_dynamic_narration(**dyn_kwargs)
            tts_words = [{"word": w.word, "start": w.start, "end": w.end} for w in (res.words or [])]
        elif v_low in ("voicestudio_cosmochro", "cosmochro_calm", "voicestudio_local") or v_low.startswith("voicestudio"):
            from autotube.voice.voicestudio_engine import VoiceStudioEngine
            vs = VoiceStudioEngine(default_voice="cosmochro_calm")
            res = vs.synthesize(
                text=clean_text,
                output_audio_path=synth_path,
                voice=voice,
                instruct="[calm]",
                speed=resolved_speed,
                scenes=scenes,
                allow_fallback=False,
            )
            tts_words = [{"word": w.word, "start": w.start, "end": w.end} for w in (res.words or [])]
        elif is_cloned_voice_id(v_low):
            cloner = VoiceCloneEngine(default_voice=voice)
            res = cloner.synthesize(
                text=clean_text,
                output_audio_path=synth_path,
                voice=voice,
                scenes=scenes,
                rate=resolved_rate_str,
                allow_fallback=False,
            )
            tts_words = [{"word": w.word, "start": w.start, "end": w.end} for w in (res.words or [])]
        elif is_explicit_elevenlabs_voice(v_low) and (os.getenv("ELEVENLABS_API_KEY") or "").strip():
            el_engine = TTSEngine(default_voice=voice, rate=resolved_rate_str)
            res = el_engine.synthesize(
                text=clean_text,
                output_audio_path=synth_path,
                voice=voice,
                scenes=scenes,
            )
            tts_words = [{"word": w.word, "start": w.start, "end": w.end} for w in (res.words or [])]
        else:
            target_voice = "Algenib" if v_low in ("", "auto") else (voice or "Algenib")
            is_openmontage_gemini = v_low in ("", "auto") or is_gemini_voice_id(v_low)
            res = None
            if is_openmontage_gemini and (os.getenv("GEMINI_API_KEY") or "").strip():
                try:
                    from autotube.voice.gemini_tts import GeminiTTSEngine
                    g_tts = GeminiTTSEngine(default_voice=target_voice)
                    res = g_tts.synthesize(
                        text=clean_text,
                        output_audio_path=synth_path,
                        voice=target_voice,
                        scenes=scenes,
                        style="Deep, slow, brooding dark psychology cinema narrator with rich low baritone bass, calm authority, and measured pauses.",
                        voice_speed=resolved_speed,
                    )
                except Exception as g_err:
                    print_warning(f"Gemini TTS skipped ({g_err}); routing to Edge-TTS...")
            if res is None:
                edge_slug = "en_deep_cinematic_male" if is_openmontage_gemini else target_voice
                edge = TTSEngine(default_voice=edge_slug, rate=resolved_rate_str)
                res = edge.synthesize(text=clean_text, output_audio_path=synth_path, voice=edge_slug, scenes=scenes)
            tts_words = [{"word": w.word, "start": w.start, "end": w.end} for w in (res.words or [])]

        whisper_words, whisper_text = self._transcribe_with_whisper(synth_path, fallback_text=clean_text)
        final_words = whisper_words if len(whisper_words) >= max(4, len(clean_text.split()) // 2) else tts_words
        if not final_words:
            dur = float(get_media_duration(synth_path) or 25.0)
            final_words = self._estimate_word_timing(clean_text, dur)
        return synth_path, final_words, whisper_text or clean_text

    def _transcribe_with_whisper(self, audio_path: Path, fallback_text: str = "") -> Tuple[List[Dict[str, Any]], str]:
        try:
            from faster_whisper import WhisperModel
            model = WhisperModel("base", device="cpu", compute_type="int8")
            whisper_lang = None if any("\u0900" <= c <= "\u097f" for c in (fallback_text or "")) else "en"
            segments, _ = model.transcribe(str(audio_path), word_timestamps=True, language=whisper_lang)
            words: List[Dict[str, Any]] = []
            parts: List[str] = []
            for seg in segments:
                parts.append(seg.text.strip())
                for w in (seg.words or []):
                    txt = w.word.strip()
                    if txt:
                        words.append({"word": txt, "start": round(float(w.start), 3), "end": round(float(w.end), 3)})
            transcript = " ".join(parts).strip() or fallback_text
            if not words and transcript:
                words = self._estimate_word_timing(transcript, float(get_media_duration(audio_path) or 25.0))
            return words, transcript
        except Exception as exc:
            print_warning(f"Whisper timing skipped ({exc}); trying Gemini audio transcription fallback...")
            api_key = os.getenv("GEMINI_API_KEY", "").strip()
            dur = float(get_media_duration(audio_path) or 25.0)
            if api_key and audio_path.exists() and audio_path.stat().st_size < 18 * 1024 * 1024:
                try:
                    from google import genai
                    from google.genai import types
                    client = genai.Client(api_key=api_key)
                    mime = "audio/wav" if audio_path.suffix.lower() == ".wav" else "audio/mpeg"
                    for m_tr in ("gemini-3-flash-preview", "gemini-3.5-flash", "gemma-4-26b-a4b-it"):
                        try:
                            resp = client.models.generate_content(
                                model=m_tr,
                                contents=[
                                    types.Part.from_bytes(data=audio_path.read_bytes(), mime_type=mime),
                                    "Transcribe the exact spoken English words in plain text only, without timestamps or labels.",
                                ],
                            )
                            g_text = (resp.text or "").strip()
                            if g_text and len(g_text.split()) >= 3:
                                return self._estimate_word_timing(g_text, dur), g_text
                        except Exception:
                            continue
                except Exception as g_exc:
                    print_warning(f"Gemini audio fallback skipped ({g_exc})")
            txt = fallback_text.strip() or "Truth hits harder in silence."
            return self._estimate_word_timing(txt, dur), txt

    @staticmethod
    def _estimate_word_timing(text: str, duration: float) -> List[Dict[str, Any]]:
        tokens = text.split()
        if not tokens or duration <= 0:
            return []
        step = duration / len(tokens)
        return [
            {"word": tok, "start": round(i * step, 3), "end": round((i + 1) * step, 3)}
            for i, tok in enumerate(tokens)
        ]

    def _master_voice_wav(
        self,
        src_audio: Path,
        out_wav: Path,
        strip_background_music: bool = False,
        voice_echo: int = 0,
        voice_dynamics: str = "cinematic",
        preserve_clean_voice: bool = False,
    ) -> None:
        from autotube.voice.audio_effects import build_voice_echo_filter
        from autotube.voice.dynamic_director import normalize_dynamics_mode

        dyn_active = normalize_dynamics_mode(voice_dynamics) != "off" and not strip_background_music

        # Preserve exact speaker voice tone/pacing; optionally attenuate wide stereo old BGM when sourced from a link
        filters: List[str] = []
        if strip_background_music:
            filters.extend([
                "stereotools=mlev=1.0:slev=0.18",
                "highpass=f=85",
                "equalizer=f=150:t=q:w=1.2:g=-3.0",
                "equalizer=f=2400:t=q:w=1.1:g=2.5",
                "afftdn=nf=-28",
            ])
        elif preserve_clean_voice:
            # Keep natural ElevenLabs & cloned Joker vocal timbre untouched; only trim long dead air & sub-rumble
            stop_dur = "2.2" if dyn_active else "0.9"
            filters.extend([
                f"silenceremove=start_periods=1:start_duration=0.15:start_threshold=-46dB:"
                f"stop_periods=-1:stop_duration={stop_dur}:stop_threshold=-46dB:detection=peak",
                "highpass=f=55",
            ])
        else:
            stop_dur = "2.2" if dyn_active else "0.9"
            filters.extend([
                f"silenceremove=start_periods=1:start_duration=0.15:start_threshold=-45dB:"
                f"stop_periods=-1:stop_duration={stop_dur}:stop_threshold=-45dB:detection=peak",
                "highpass=f=48",
                "equalizer=f=92:t=q:w=1.4:g=3.6",
                "equalizer=f=180:t=q:w=1.2:g=1.6",
                "equalizer=f=320:t=q:w=1.3:g=-2.0",
                "equalizer=f=3400:t=q:w=1.1:g=1.8",
            ])
        echo_af = build_voice_echo_filter(voice_echo, include_limiter=False)
        if echo_af:
            filters.append(echo_af)
        comp = (
            "acompressor=threshold=-12dB:ratio=1.6:attack=15:release=180"
            if dyn_active
            else "acompressor=threshold=-18dB:ratio=3:attack=12:release=140"
        )
        filters.extend([
            comp,
            "alimiter=limit=-1.2dB",
        ])
        af = ",".join(filters)
        subprocess.run(
            [self.ffmpeg, "-y", "-i", str(src_audio), "-af", af, "-ar", "48000", "-ac", "2", str(out_wav)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def _resolve_noir_bgm(self, bgm_path: Optional[Path]) -> Optional[Path]:
        if bgm_path and str(bgm_path).lower() in ("none", "off", "false"):
            return None
        if bgm_path and Path(bgm_path).exists():
            return Path(bgm_path)
        tracks = self.bgm_mgr.get_music_tracks(category="noir_piano")
        if tracks:
            for t in tracks:
                if "lost" in t.name.lower():
                    return t
            return tracks[0]
        if DEFAULT_NOIR_BGM.exists():
            return DEFAULT_NOIR_BGM
        return self.bgm_mgr.get_music_for_subject(niche="dark_mindset", topic="dark psychology")

    def _mix_and_loudnorm(
        self,
        voice_wav: Path,
        bgm_path: Optional[Path],
        out_wav: Path,
        duration: float,
        bgm_volume: float = 0.25,
        voice_dynamics: str = "cinematic",
    ) -> None:
        from autotube.voice.dynamic_director import normalize_dynamics_mode

        lra = 8 if normalize_dynamics_mode(voice_dynamics) != "off" else 6
        if bgm_path and bgm_path.exists():
            vol = max(0.08, min(0.38, float(bgm_volume or 0.25)))
            fade_start = max(0.5, duration - 1.4)
            fc = (
                f"[1:a]aresample=48000,loudnorm=I=-15:TP=-2.0:LRA=6,volume={vol:.3f},"
                f"afade=t=in:st=0:d=0.6,afade=t=out:st={fade_start:.2f}:d=1.4[bgm_pre];"
                f"[0:a]aresample=48000,asplit=2[vo][vo_sc];"
                f"[bgm_pre][vo_sc]sidechaincompress=threshold=0.05:ratio=2.4:attack=25:release=320[bgm];"
                f"[vo][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
                f"loudnorm=I=-12.5:TP=-1.0:LRA={lra}[out]"
            )
            subprocess.run(
                [self.ffmpeg, "-y", "-i", str(voice_wav), "-stream_loop", "-1", "-i", str(bgm_path),
                 "-filter_complex", fc, "-map", "[out]", "-ar", "48000", "-ac", "2", str(out_wav)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        else:
            subprocess.run(
                [self.ffmpeg, "-y", "-i", str(voice_wav), "-af", f"loudnorm=I=-12.5:TP=-1.0:LRA={lra}",
                 "-ar", "48000", "-ac", "2", str(out_wav)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

    @staticmethod
    def _extract_noir_keywords(text: str, limit: int = 3) -> List[str]:
        """Extract non-stopword visual keywords for Noir script scenes."""
        words = re.findall(r"[a-zA-Z]{4,}", text or "")
        clean = [w.lower() for w in words if w.lower() not in _NOIR_STOPWORDS]
        return clean[:limit] if clean else [w.lower() for w in words[:limit]]

    @classmethod
    def _build_scene_query(cls, narration: str, kws: Optional[List[str]] = None) -> str:
        """Build a concrete dark-cinema visual query matching the narration beat."""
        low = (narration or "").lower()
        for triggers, visual_q in _NOIR_CONCEPT_MAP:
            if any(t in low for t in triggers):
                return visual_q
        usable_kws = [
            w.strip().lower()
            for w in (kws or cls._extract_noir_keywords(narration, limit=3))
            if w and w.isascii() and len(w.strip()) >= 3 and w.strip().lower() not in _NOIR_STOPWORDS
        ]
        if usable_kws:
            return f"dark moody {' '.join(usable_kws[:2])} silhouette night"
        return ""

    @staticmethod
    def _build_scene_durations(
        scenes: Optional[List[Dict[str, Any]]],
        script_text: str,
        total_dur: float,
    ) -> List[Dict[str, Any]]:
        if scenes and len(scenes) >= 2:
            raw_items = list(scenes)
        else:
            sentences = [s.strip() for s in re.split(r"[.!?\n]+", script_text or "") if len(s.strip()) > 6]
            if not sentences:
                sentences = [script_text or "Truth hits hardest in silence."]
            # Split into dynamic 2.5-3.8s beats
            target_beats = max(4, min(14, int(round(total_dur / 3.2))))
            raw_items = [
                {
                    "narration": sentences[i % len(sentences)],
                    "search_keywords": NoirShortsRenderer._extract_noir_keywords(sentences[i % len(sentences)], limit=3),
                }
                for i in range(target_beats)
            ]

        per_scene = total_dur / len(raw_items)
        out: List[Dict[str, Any]] = []
        acc = 0.0
        for idx, item in enumerate(raw_items):
            dur = round(total_dur - acc, 3) if idx == len(raw_items) - 1 else round(per_scene, 3)
            acc += dur
            out.append({
                "index": idx,
                "narration": item.get("narration", ""),
                "keywords": list(item.get("search_keywords") or []),
                "duration": max(0.8, dur),
            })
        return out

    @staticmethod
    def _load_id_history(file_path: Path) -> List[str]:
        try:
            if file_path.exists():
                data = json.loads(file_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return [str(x) for x in data if x]
        except Exception:
            pass
        return []

    @staticmethod
    def _save_id_history(file_path: Path, ids: List[str], limit: int = 600) -> None:
        try:
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_text(json.dumps(ids[-limit:], indent=2), encoding="utf-8")
        except Exception:
            pass

    @staticmethod
    def _live_fetch_allowed() -> bool:
        if os.getenv("AUTOTUBE_NOIR_LIVE_FETCH", "").strip() == "1":
            return True
        if os.getenv("AUTOTUBE_NOIR_LIVE_FETCH", "").strip() == "0":
            return False
        return not bool(os.getenv("PYTEST_CURRENT_TEST"))

    def _fetch_fresh_noir_broll_clips(
        self,
        count: int,
        work_dir: Path,
        keywords_hint: Optional[List[str]] = None,
        scene_queries: Optional[List[str]] = None,
    ) -> List[Path]:
        """Step 3: Download unseen dark noir B-roll clips from Pexels matched per script scene."""
        if count <= 0:
            return []
        try:
            from autotube.media.pexels_video import PexelsVideoFetcher
            fetcher = PexelsVideoFetcher()
            if not fetcher.is_configured():
                return []
        except Exception:
            return []

        broll_dir = work_dir / "fresh_broll"
        broll_dir.mkdir(parents=True, exist_ok=True)
        used_ids = self._load_id_history(USED_NOIR_STOCK_FILE)
        used_set = set(used_ids)

        query_pool: List[str] = []
        seen_q: set = set()
        for sq in (scene_queries or []):
            sq_clean = " ".join(w for w in str(sq).split() if w.isascii())[:42].strip()
            if sq_clean and sq_clean.lower() not in seen_q:
                seen_q.add(sq_clean.lower())
                query_pool.append(sq_clean)

        if keywords_hint:
            clean_kws = [
                w.strip() for w in keywords_hint
                if isinstance(w, str) and w.isascii() and len(w.strip()) > 2
            ]
            # Build rotating 2-word pairs from script keywords so queries stay distinct
            for k_idx in range(0, len(clean_kws), 2):
                chunk = " ".join(clean_kws[k_idx:k_idx + 2])[:36].strip()
                cand_q = f"dark moody {chunk} night".strip()
                if chunk and cand_q.lower() not in seen_q:
                    seen_q.add(cand_q.lower())
                    query_pool.append(cand_q)

        generic_pool = list(_NOIR_BROLL_QUERIES)
        random.shuffle(generic_pool)
        for gq in generic_pool:
            if gq.lower() not in seen_q:
                seen_q.add(gq.lower())
                query_pool.append(gq)

        downloaded: List[Path] = []
        overflow_candidates: List[Tuple[str, str]] = []
        overflow_seen: set = set()
        per_query_cap = 2 if len(query_pool) < count else 1
        max_queries = min(len(query_pool), max(5, count + 4))
        import inspect
        try:
            search_params = inspect.signature(fetcher.search_videos).parameters
            accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in search_params.values())
        except (TypeError, ValueError):
            search_params = {}
            accepts_var_kw = True

        def _try_add_clip(vid_id: str, dl_url: str, prefix: str) -> bool:
            if not vid_id or not dl_url or vid_id in used_set:
                return False
            target = broll_dir / f"{prefix}_{vid_id}.mp4"
            try:
                saved = fetcher.download_video(dl_url, target)
            except Exception:
                saved = None
            if saved and Path(saved).exists() and Path(saved).stat().st_size > 20_000:
                used_set.add(vid_id)
                used_ids.append(vid_id)
                downloaded.append(Path(saved))
                return True
            return False

        orientations = ["portrait", ""] if self._live_fetch_allowed() else ["portrait"]
        pages_to_try = [1, 2, 3, 4]

        for orient in orientations:
            if len(downloaded) >= count:
                break
            for q in query_pool[:max_queries]:
                if len(downloaded) >= count:
                    break
                for page in pages_to_try:
                    if len(downloaded) >= count:
                        break
                    try:
                        search_kw: Dict[str, Any] = {
                            "query": q,
                            "orientation": orient,
                            "per_page": 12,
                            "min_duration": 3,
                            "max_duration": 35,
                            "page": page,
                        }
                        if not accepts_var_kw:
                            search_kw = {k: v for k, v in search_kw.items() if k in search_params}
                        results = fetcher.search_videos(**search_kw)
                    except Exception:
                        results = []
                    picked_here = 0
                    for item in results or []:
                        vid_id = str(item.get("id") or "")
                        dl_url = item.get("download_url")
                        if not vid_id or not dl_url or vid_id in used_set:
                            continue
                        if picked_here < per_query_cap and len(downloaded) < count:
                            if _try_add_clip(vid_id, dl_url, "pexels_noir"):
                                picked_here += 1
                        elif vid_id not in overflow_seen:
                            overflow_seen.add(vid_id)
                            overflow_candidates.append((vid_id, dl_url))
                    if picked_here > 0 and per_query_cap == 1:
                        break

        for vid_id, dl_url in overflow_candidates:
            if len(downloaded) >= count:
                break
            _try_add_clip(vid_id, dl_url, "pexels_noir")

        # Supplement with Pixabay video search if Pexels pool still underfills count during live runs
        if len(downloaded) < count and self._live_fetch_allowed():
            try:
                from autotube.media.multi_stock_aggregator import MultiStockAggregator
                msa = MultiStockAggregator()
                for q in query_pool[:max(4, count - len(downloaded) + 2)]:
                    if len(downloaded) >= count:
                        break
                    pix_hits = msa.search_pixabay(query=q, orientation="portrait", limit=6)
                    for item in pix_hits or []:
                        if _try_add_clip(str(item.get("id") or ""), item.get("download_url") or "", "pixabay_noir"):
                            if len(downloaded) >= count:
                                break
            except Exception:
                pass

        if downloaded:
            self._save_id_history(USED_NOIR_STOCK_FILE, used_ids)
            print_info(f"🌧️ [NoirB-Roll] Fetched {len(downloaded)} fresh script-matched Pexels/Pixabay noir clip(s)")
        return downloaded

    def _harvest_fresh_character_clips(
        self,
        character_hint: Optional[str],
        needed_clips: int = 4,
    ) -> List[Dict[str, Any]]:
        """Step 4: Auto-harvest and Cinema-QA-verify fresh single-actor scenes from YouTube."""
        targets, _ = self.vault._resolve_target_characters(character_hint)
        if len(targets) != 1 or targets[0] not in _ACTOR_YT_QUERIES:
            return []
        target_char = targets[0]
        queries = list(_ACTOR_YT_QUERIES[target_char])
        random.shuffle(queries)

        try:
            import yt_dlp
            from autotube.media.youtube_harvester import YouTubeHarvester
        except Exception:
            return []

        used_yt = self._load_id_history(USED_NOIR_YT_FILE)
        used_set = set(used_yt)

        candidates: List[Tuple[str, str]] = []
        with tempfile.TemporaryDirectory(prefix=f"harvest_search_{target_char}_") as search_tmp:
            search_opts = YouTubeHarvester.build_ytdlp_base_opts(
                cookie_copy_dir=Path(search_tmp),
                use_proxy=False,
                quiet_logger=True,
            )
            search_opts.update({
                "extract_flat": True,
                "socket_timeout": 15,
                "ignoreerrors": True,
            })
            try:
                with yt_dlp.YoutubeDL(search_opts) as ydl:
                    for q in queries[:2]:
                        info = ydl.extract_info(f"ytsearch8:{q}", download=False)
                        for entry in (info or {}).get("entries") or []:
                            if not isinstance(entry, dict):
                                continue
                            vid = str(entry.get("id") or "").strip()
                            dur = float(entry.get("duration") or 0)
                            if not vid or vid in used_set or dur > 360:
                                continue
                            candidates.append((vid, entry.get("url") or f"https://www.youtube.com/watch?v={vid}"))
                            if len(candidates) >= 4:
                                break
                        if len(candidates) >= 4:
                            break
            except Exception as exc:
                print_warning(f"⚠️ [NoirHarvest] YT search skipped for {target_char}: {exc}")
                return []

        if not candidates:
            return []

        registered: List[Dict[str, Any]] = []
        target_dir = self.vault.vault_dir / target_char
        target_dir.mkdir(parents=True, exist_ok=True)
        dl_formats = [
            "bestvideo[height<=1080][ext=mp4]+bestaudio/bestvideo[height<=1080]+bestaudio/best[height<=1080]",
            "best",
        ]

        with tempfile.TemporaryDirectory(prefix=f"harvest_{target_char}_") as tmp_s:
            tmp_dir = Path(tmp_s)
            for vid, url in candidates[:2]:
                if len(registered) >= needed_clips:
                    break
                raw_tpl = str(tmp_dir / f"{vid}.%(ext)s")
                _, dl_err = YouTubeHarvester.download_url_resilient(
                    url=url,
                    out_template=raw_tpl,
                    formats=dl_formats,
                    timeout_seconds=20,
                    merge_output_format="mp4",
                    retries=2,
                )
                if dl_err:
                    if YouTubeHarvester.is_bot_check_error(dl_err):
                        c_info = YouTubeHarvester.inspect_cookies_file()
                        print_warning(
                            f"⚠️ [NoirHarvest] YouTube download blocked for {vid}; "
                            f"using CinemaVault fallback. ({c_info['summary']})"
                        )
                        break
                    print_warning(f"⚠️ [NoirHarvest] Skipping {vid}: {dl_err[:120]}")
                    continue

                dl_files = list(tmp_dir.glob(f"{vid}.*"))
                if not dl_files:
                    continue
                src_vid = dl_files[0]
                src_dur = float(get_media_duration(src_vid) or 0.0)
                if src_dur < 3.5:
                    continue

                used_set.add(vid)
                used_yt.append(vid)
                fracs = [0.22, 0.50, 0.74] if src_dur >= 14.0 else ([0.20, 0.60] if src_dur >= 8.0 else [0.15])
                for s_idx, frac in enumerate(fracs):
                    if len(registered) >= needed_clips:
                        break
                    start_s = max(0.0, min(src_dur - 3.2, src_dur * frac))
                    probe_chunk = tmp_dir / f"{vid}_probe_{s_idx}.mp4"
                    try:
                        subprocess.run(
                            [
                                self.ffmpeg, "-y", "-ss", f"{start_s:.2f}", "-i", str(src_vid),
                                "-t", "3.0", "-an", "-c:v", "libx264", "-preset", "ultrafast",
                                str(probe_chunk),
                            ],
                            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        )
                    except Exception:
                        continue

                    qa = self.qa_gate.verify_cinema_clip(
                        probe_chunk,
                        narration=f"{target_char} dramatic noir cinema character shot",
                        character_hint=target_char,
                    )
                    if not qa.get("accepted"):
                        continue

                    out_name = f"harvest_{target_char}_{vid}_{s_idx}.mp4"
                    out_vault = target_dir / out_name
                    cx = max(0.25, min(0.75, float(qa.get("subject_center_x") or 0.5)))
                    try:
                        self._transcode_to_bw_vertical(probe_chunk, out_vault, target_dur=3.0, center_x=cx, speed_factor=1.0)
                    except Exception:
                        continue

                    try:
                        rel_manifest_path = str(out_vault.relative_to(PROJECT_ROOT)).replace("\\", "/")
                    except Exception:
                        rel_manifest_path = f"assets/cinema_vault/{target_char}/{out_name}"

                    registered.append({
                        "id": f"{target_char}/{out_name}",
                        "path": rel_manifest_path,
                        "category": target_char,
                        "tags": [target_char, "cinema", "harvested", "dark", "moody"],
                        "duration": 3.0,
                        "width": 1080,
                        "height": 1920,
                        "verified_bw": True,
                        "visual_desc": str(qa.get("reason") or f"Verified {target_char} scene")[:140],
                    })

        if used_yt:
            self._save_id_history(USED_NOIR_YT_FILE, used_yt)
        if registered:
            self.vault.register_new_clips(registered)
            print_success(f"🎬 [NoirHarvest] Added {len(registered)} verified {target_char} clip(s) to CinemaVault")
        return registered

    def _prepare_and_verify_scenes(
        self,
        scene_plan: List[Dict[str, Any]],
        character_hint: Optional[str],
        work_dir: Path,
        external_raw_clips: Optional[List[Path]] = None,
        total_dur: Optional[float] = None,
    ) -> List[Path]:
        clips_dir = work_dir / "render_scenes"
        clips_dir.mkdir(parents=True, exist_ok=True)
        resolved_total = float(total_dur or sum(float(s.get("duration", 0.0)) for s in scene_plan) or 30.0)

        live_fetch = self._live_fetch_allowed()
        if live_fetch and self.vault.count_fresh_clips(character_hint, cooldown_hours=48) < 6:
            try:
                self._harvest_fresh_character_clips(character_hint, needed_clips=4)
            except Exception as exc:
                print_warning(f"⚠️ [NoirHarvest] Harvest fallback triggered: {exc}")

        vault_picks = self.vault.select_clips_to_fill_duration(
            total_duration=resolved_total,
            keywords_per_scene=[s.get("keywords", []) for s in scene_plan],
            character_hint=character_hint,
            stock_speed=0.80,
        )

        # Step 3: Replace ALL stock B-roll slots AND any over-cycled/exhausted character slots with unseen script-matched Pexels/Pixabay clips
        stock_indices = [i for i, p in enumerate(vault_picks) if p.get("is_stock_footage")]
        exhausted_char_indices = [
            i for i, p in enumerate(vault_picks)
            if not p.get("is_stock_footage") and p.get("is_exhausted_repeat")
        ]
        keep_char_anchors = 2 if (character_hint or "").lower().strip() in ("", "auto", "dark_mindset", "mixed") else 3
        replace_indices = list(stock_indices) + exhausted_char_indices[keep_char_anchors:]
        if replace_indices and live_fetch and not external_raw_clips:
            flat_kws = [kw for s in scene_plan for kw in (s.get("keywords") or [])]
            per_scene_queries = []
            for idx_s in replace_indices:
                sc_meta = scene_plan[idx_s % len(scene_plan)] if scene_plan else {}
                nar = str(sc_meta.get("narration") or "")
                sc_q = self._build_scene_query(nar, sc_meta.get("keywords"))
                if not sc_q and not vault_picks[idx_s].get("is_stock_footage"):
                    sc_q = "man suit shadow dramatic portrait dark noir"
                if sc_q:
                    per_scene_queries.append(sc_q)
            fresh_broll = self._fetch_fresh_noir_broll_clips(
                count=len(replace_indices),
                work_dir=work_dir,
                keywords_hint=flat_kws,
                scene_queries=per_scene_queries,
            )
            used_abs = {str(p.get("abs_path") or "") for p in vault_picks if p.get("is_fresh_pexels")}
            for idx_slot, broll_path in zip(replace_indices, fresh_broll):
                bp_str = str(broll_path)
                if bp_str in used_abs:
                    continue
                used_abs.add(bp_str)
                vault_picks[idx_slot] = {
                    **vault_picks[idx_slot],
                    "abs_path": bp_str,
                    "start_offset": 0.0,
                    "speed_factor": 0.80,
                    "is_fresh_pexels": True,
                }

        # Interleave any freshly QA-verified external clips only if explicitly supplied
        verified_ext: List[Tuple[Path, float]] = []
        for ext_p in (external_raw_clips or [])[:4]:
            qa = self.qa_gate.verify_cinema_clip(
                ext_p,
                narration="dark cinematic reaction or moody scene",
                character_hint=character_hint or "dark_mindset",
            )
            if qa.get("accepted"):
                cx = float(qa.get("subject_center_x") or 0.5)
                verified_ext.append((ext_p, max(0.25, min(0.75, cx))))

        outputs: List[Path] = []
        ext_cursor = 0
        if not vault_picks:
            for idx, sc in enumerate(scene_plan):
                dst = clips_dir / f"cut_{idx:02d}.mp4"
                self._render_noir_fallback_clip(dst, float(sc["duration"]), idx)
                outputs.append(dst)
            return outputs

        for idx, pick in enumerate(vault_picks):
            target_dur = float(pick["assigned_duration"])
            speed_factor = float(pick.get("speed_factor", 1.0))
            start_offset = float(pick.get("start_offset", 0.0) or 0.0)
            dst = clips_dir / f"cut_{idx:02d}.mp4"
            src_clip = Path(pick["abs_path"])
            center_x = 0.5
            needs_post_crop_qa = False

            if verified_ext and idx % 4 == 0 and ext_cursor < len(verified_ext):
                ext_src, ext_cx = verified_ext[ext_cursor]
                ext_dur = float(get_media_duration(ext_src) or 0.0)
                if ext_dur >= target_dur:
                    src_clip, center_x = ext_src, ext_cx
                    speed_factor = 1.0
                    start_offset = 0.0
                    ext_cursor += 1
                    needs_post_crop_qa = True

            if not src_clip.exists():
                self._render_noir_fallback_clip(dst, target_dur, idx)
                outputs.append(dst)
                continue

            self._transcode_to_bw_vertical(
                src_clip,
                dst,
                target_dur,
                center_x=center_x,
                speed_factor=speed_factor,
                start_offset=start_offset,
            )
            if needs_post_crop_qa:
                post_qa = self.qa_gate.verify_cropped_vertical_frame(dst, subject_desc=character_hint or "")
                if not post_qa.get("accepted") and post_qa.get("adjust_center_x") is not None:
                    adj_x = max(0.2, min(0.8, float(post_qa["adjust_center_x"])))
                    self._transcode_to_bw_vertical(
                        src_clip,
                        dst,
                        target_dur,
                        center_x=adj_x,
                        speed_factor=speed_factor,
                        start_offset=start_offset,
                    )
            outputs.append(dst)
        return outputs

    def _transcode_to_bw_vertical(
        self,
        src: Path,
        dst: Path,
        target_dur: float,
        center_x: float = 0.5,
        speed_factor: float = 1.0,
        start_offset: float = 0.0,
    ) -> None:
        src_dur = float(get_media_duration(src) or target_dur)
        w, h = get_media_dimensions(src)
        crop_bar = self.qa_gate.detect_letterbox_crop(src) if (w > h or w == 0) else None

        vf_parts: List[str] = []
        if crop_bar:
            vf_parts.append(f"crop={crop_bar}")

        if w == 1080 and h == 1920 and not crop_bar:
            vf_parts.append("hue=s=0")
        else:
            cw = "min(in_w,in_h*9/16)"
            cx = f"max(0,min(in_w-({cw}),in_w*{center_x:.3f}-({cw})/2))"
            vf_parts.extend([
                f"crop='{cw}':'in_h':'{cx}':'0'",
                "scale=1080:1920:flags=lanczos",
                "unsharp=5:5:0.7:3:3:0.3",
                "hue=s=0",
                "eq=contrast=1.22:brightness=-0.02:gamma=0.98",
            ])

        spd = max(0.65, min(1.25, float(speed_factor or 1.0)))
        if abs(spd - 1.0) > 0.02:
            # Slower atmospheric stock footage without changing character clip speed
            vf_parts.append(f"setpts={1.0 / spd:.3f}*PTS")

        vf_parts.append("fps=30,format=yuv420p")

        offset = max(0.0, float(start_offset or 0.0))
        eff_src_dur = max(0.2, (src_dur - offset) / spd)
        cmd = [self.ffmpeg, "-y"]
        if eff_src_dur + 0.08 < target_dur:
            cmd.extend(["-stream_loop", "-1"])
            offset = 0.0
        if offset > 0.05:
            cmd.extend(["-ss", f"{offset:.3f}"])
        cmd.extend([
            "-i", str(src),
            "-t", f"{target_dur:.3f}",
            "-vf", ",".join(vf_parts),
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            str(dst),
        ])
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _render_noir_fallback_clip(self, dst: Path, target_dur: float, seed: int) -> None:
        shade = ["0x0d0d0f", "0x151518", "0x111216"][seed % 3]
        subprocess.run(
            [
                self.ffmpeg, "-y", "-f", "lavfi",
                "-i", f"color=c={shade}:s=1080x1920:d={target_dur:.3f}:r=30,vignette=PI/4",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(dst),
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def _concat_scenes(self, cuts: List[Path], out_mp4: Path, work_dir: Path) -> None:
        concat_txt = work_dir / "concat.txt"
        lines = [f"file '{str(p.resolve()).replace(chr(92), '/')}'" for p in cuts]
        concat_txt.write_text("\n".join(lines), encoding="utf-8")
        subprocess.run(
            [self.ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(out_mp4)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def _render_final_with_captions(
        self,
        base_video: Path,
        mixed_audio: Path,
        timed_words: List[Dict[str, Any]],
        total_dur: float,
        out_video: Path,
        watermark_text: str,
        work_dir: Path,
    ) -> None:
        overlay_png = work_dir / "overlay.png"
        ass_path = work_dir / "captions.ass"
        self._write_watermark_png(overlay_png, watermark_text)
        self._write_noir_ass(timed_words, total_dur, ass_path)

        ass_escaped = str(ass_path.resolve()).replace("\\", "/").replace(":", r"\:")
        fc = f"[0:v][1:v]overlay=0:0,ass='{ass_escaped}'[v]"
        subprocess.run(
            [
                self.ffmpeg, "-y",
                "-i", str(base_video),
                "-i", str(overlay_png),
                "-i", str(mixed_audio),
                "-filter_complex", fc,
                "-map", "[v]", "-map", "2:a",
                "-t", f"{total_dur:.3f}",
                "-c:v", "libx264", "-preset", "medium", "-crf", "19",
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart",
                str(out_video),
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    @staticmethod
    def _write_watermark_png(out_png: Path, text: str) -> None:
        img = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
        if text:
            draw = ImageDraw.Draw(img)
            try:
                font = ImageFont.truetype(str(FONT_WATERMARK), 30) if FONT_WATERMARK.exists() else ImageFont.load_default()
            except Exception:
                font = ImageFont.load_default()
            bbox = draw.textbbox((0, 0), text, font=font)
            tw = bbox[2] - bbox[0]
            draw.text(((1080 - tw) // 2, 118), text, font=font, fill=(255, 255, 255, 115))
        img.save(out_png)

    @staticmethod
    def _write_noir_ass(timed_words: List[Dict[str, Any]], total_dur: float, ass_path: Path) -> None:
        font_name = "Poppins Black" if FONT_PRIMARY.exists() else "Arial"
        header = (
            "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 2\n\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: NoirCaption,{font_name},62,&H00FFFFFF,&H0000D7FF,&H00000000,&H99000000,-1,0,0,0,100,100,1.2,0,1,4.2,2,2,70,70,460,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        )

        def _ts(sec: float) -> str:
            sec = max(0.0, sec)
            h = int(sec // 3600)
            m = int((sec % 3600) // 60)
            s = sec % 60
            return f"{h}:{m:02d}:{s:05.2f}"

        # Pack 2-3 words per beat while keeping line length <= 17 chars so text never clips horizontally
        chunks: List[List[Dict[str, Any]]] = []
        idx = 0
        while idx < len(timed_words):
            grp = [timed_words[idx]]
            cur_len = len(str(timed_words[idx]["word"]).strip())
            while idx + len(grp) < len(timed_words) and len(grp) < 3:
                nxt = str(timed_words[idx + len(grp)]["word"]).strip()
                if cur_len + 1 + len(nxt) > 17 and len(grp) >= 2:
                    break
                if len(nxt) > 11 and len(grp) >= 1 and cur_len + 1 + len(nxt) > 16:
                    break
                grp.append(timed_words[idx + len(grp)])
                cur_len += 1 + len(nxt)
            chunks.append(grp)
            idx += len(grp)

        events: List[str] = []
        for ci, chunk in enumerate(chunks):
            st = float(chunk[0]["start"])
            en = float(chunks[ci + 1][0]["start"]) if ci + 1 < len(chunks) else min(total_dur, float(chunk[-1]["end"]) + 0.35)
            en = max(st + 0.18, en)
            styled_tokens: List[str] = []
            for item in chunk:
                raw_w = str(item["word"]).strip()
                clean_alpha = re.sub(r"[^A-Za-z]", "", raw_w).upper()
                if clean_alpha in GOLD_POWER_WORDS:
                    styled_tokens.append(r"{\c&H0015CCFA&}" + raw_w.upper() + r"{\c&H00FFFFFF&}")
                else:
                    styled_tokens.append(raw_w.upper())
            events.append(f"Dialogue: 0,{_ts(st)},{_ts(en)},NoirCaption,,0,0,0,,{' '.join(styled_tokens)}")
        ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
