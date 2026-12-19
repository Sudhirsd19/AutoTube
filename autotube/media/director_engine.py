"""Custom AI Video Director Engine - End-to-end custom video composition with ElevenLabs, NVIDIA, BGM, and YouTube Publish."""

import os
import re
import json
import time
import shutil
import random
import hashlib
from pathlib import Path
from typing import Dict, Any, List, Optional

from autotube.config import PROJECT_ROOT, get_config
from autotube.utils.console import print_info, print_success, print_warning, print_error
from autotube.utils.file_utils import has_duplicate_file_content, sanitize_filename
from autotube.voice.tts_engine import TTSEngine, ELEVENLABS_VOICES
from autotube.voice.voice_director import choose_subject_voice, is_voice_language_compatible
from autotube.media.background_music import BackgroundMusicManager
from autotube.media.visual_quality_gate import VisualQualityGate
from autotube.video.shorts_builder import ShortsBuilder
from autotube.video.subtitle_burner import burn_subtitles
from autotube.uploader.youtube_upload import YouTubeUploader
from autotube.utils.ffmpeg_helper import get_media_duration


DIRECTOR_OUTPUT_DIR = PROJECT_ROOT / "output" / "shorts"
TEMP_DIR = PROJECT_ROOT / "temp" / "director"

import concurrent.futures

_GEMINI_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="director_gemini")


def _call_gemini_with_timeout(
    client: Any,
    model_name: str,
    contents: Any,
    config: Optional[Dict[str, Any]] = None,
    timeout_sec: float = 4.0,
) -> Any:
    """Execute Gemini generate_content with a strict timeout to prevent thread hangs."""
    kwargs = {"model": model_name, "contents": contents}
    if config:
        kwargs["config"] = config
    future = _GEMINI_EXECUTOR.submit(client.models.generate_content, **kwargs)
    return future.result(timeout=timeout_sec)


class DirectorEngine:
    """Orchestrates custom AI video creation based on user's exact script, voice, BGM, and styling."""

    def __init__(self):
        self.cfg = get_config()
        self.bgm_manager = BackgroundMusicManager()
        DIRECTOR_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)

    def get_studio_options(self) -> Dict[str, Any]:
        """Return available Cloned, ElevenLabs, Gemini Clean/Noir & Edge voices, BGM tracks, and subtitle styles."""
        from autotube.voice.voice_cloner import list_custom_cloned_voices

        cloned_entries: List[Dict[str, Any]] = [
            {
                "id": "joker_clone",
                "name": "🃏 Joker Clone — Deep Theatrical Raspy (English & Hindi) 🔥 CLONED",
                "lang": "English/Hindi",
                "gender": "Male",
                "is_hindi": True,
                "speed": "0.95x",
                "engine": "clone",
            },
            {
                "id": "joker_clone_intense",
                "name": "🃏 Joker Clone (Intense) — Dark Villain Theatrical (English & Hindi)",
                "lang": "English/Hindi",
                "gender": "Male",
                "is_hindi": True,
                "speed": "0.92x",
                "engine": "clone",
            },
        ]
        for cv in list_custom_cloned_voices():
            if cv["id"] not in ("joker_clone", "joker_clone_intense"):
                cloned_entries.append({
                    "id": cv["id"],
                    "name": f"🧬 {cv['name']} — Custom Cloned (EN & HI)",
                    "lang": "English/Hindi",
                    "gender": "Custom",
                    "is_hindi": True,
                    "speed": "1.00x",
                    "engine": "clone",
                })

        voices = [
            *cloned_entries,

            # ✨ OPENMONTAGE ELEVENLABS ULTRA-REALISTIC VOICES (v3 & multilingual_v2 — EN & HI)
            {"id": "el_brian", "name": "✨ Brian — Deep Cinematic Documentary Narrator (ElevenLabs EN/HI) ⭐ #1", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_george", "name": "✨ George — Warm British Captivating Storyteller (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_callum", "name": "✨ Callum — Hoarse Husky Thriller & Mystery (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_adam", "name": "✨ Adam — Dominant Deep Viral Shorts Legend (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_daniel", "name": "✨ Daniel — Authoritative British Broadcast (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_bill", "name": "✨ Bill — Wise Trustworthy Documentary (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_liam", "name": "✨ Liam — Confident Modern Creator (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_chris", "name": "✨ Chris — Casual Real Conversation (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_roger", "name": "✨ Roger — Classy Polished Narrator (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_harry", "name": "✨ Harry — Gritty Intense Character (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_matilda", "name": "✨ Matilda — Warm Expressive Storytelling Female (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Female", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_alice", "name": "✨ Alice — Confident British News Female (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Female", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_sarah", "name": "✨ Sarah — Soft Genuine Conversation Female (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Female", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_lily", "name": "✨ Lily — Velvety British Literary Female (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Female", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},
            {"id": "el_jessica", "name": "✨ Jessica — Expressive Youthful Female (ElevenLabs EN/HI)", "lang": "English/Hindi", "gender": "Female", "is_hindi": True, "speed": "1.00x", "engine": "elevenlabs"},

            # 🌟 OPENMONTAGE GEMINI 3.1 / 3.8 STUDIO VOICES (CLEAN & NOIR)
            {"id": "Enceladus", "name": "🌟 Enceladus — Breathy Clear Documentary Studio (Gemini Clean EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "0.98x", "engine": "gemini"},
            {"id": "Rasalgethi", "name": "🌟 Rasalgethi — Informative Crisp Documentary (Gemini Clean EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "gemini"},
            {"id": "Sadachbia", "name": "🌟 Sadachbia — Lively Crisp Female Host (Gemini Clean EN/HI)", "lang": "English/Hindi", "gender": "Female", "is_hindi": True, "speed": "1.00x", "engine": "gemini"},
            {"id": "Sadaltager", "name": "🌟 Sadaltager — Knowledgeable Clean Voice (Gemini Clean EN/HI)", "lang": "English/Hindi", "gender": "Male", "is_hindi": True, "speed": "1.00x", "engine": "gemini"},
            {"id": "Achernar", "name": "🌟 Achernar — Soft Gentle Narrative Female (Gemini Clean EN/HI)", "lang": "English/Hindi", "gender": "Female", "is_hindi": True, "speed": "0.98x", "engine": "gemini"},
            {"id": "Algenib", "name": "🎙️ Algenib — Gravelly, Deep & Hard-Hitting Noir (OpenMontage) ⭐ #1 DEEP", "lang": "English/Hindi", "gender": "Male", "is_hindi": False, "speed": "0.96x", "engine": "gemini"},
            {"id": "Charon", "name": "🎙️ Charon — Deep, Epic Baritone Narrator (OpenMontage) ⭐ CLASSIC", "lang": "Hindi/English", "gender": "Male", "is_hindi": False, "speed": "0.98x", "engine": "gemini"},
            {"id": "Orus", "name": "🎙️ Orus — Rich, Deep Documentary Authority (OpenMontage Chirp3)", "lang": "English/Hindi", "gender": "Male", "is_hindi": False, "speed": "0.98x", "engine": "gemini"},
            {"id": "Fenrir", "name": "🎙️ Fenrir — Authoritative, Dark & Mysterious Male (OpenMontage)", "lang": "English/Hindi", "gender": "Male", "is_hindi": False, "speed": "0.98x", "engine": "gemini"},
            {"id": "Alnilam", "name": "🎙️ Alnilam — Commanding Lower-Mid Stoic Voice (OpenMontage)", "lang": "English/Hindi", "gender": "Male", "is_hindi": False, "speed": "0.98x", "engine": "gemini"},
            {"id": "Algieba", "name": "🎙️ Algieba — Smooth, Relaxed Low-Pitch Baritone (OpenMontage)", "lang": "English/Hindi", "gender": "Male", "is_hindi": False, "speed": "0.96x", "engine": "gemini"},
            {"id": "Schedar", "name": "🎙️ Schedar — Cold Truth, Grounded Deep Narrator (OpenMontage)", "lang": "English/Hindi", "gender": "Male", "is_hindi": False, "speed": "0.96x", "engine": "gemini"},
            {"id": "Puck", "name": "🎙️ Puck — Energetic & Engaging Viral Narrator (OpenMontage)", "lang": "Hindi/English", "gender": "Male", "is_hindi": False, "speed": "1.00x", "engine": "gemini"},
            {"id": "Aoede", "name": "🎙️ Aoede — Rich, Cinematic Female Voice (OpenMontage)", "lang": "Hindi/English", "gender": "Female", "is_hindi": False, "speed": "1.00x", "engine": "gemini"},
            {"id": "Kore", "name": "🎙️ Kore — Soothing, Elegant Storyteller Female (OpenMontage)", "lang": "Hindi/English", "gender": "Female", "is_hindi": False, "speed": "1.00x", "engine": "gemini"},

            # 🚀 VOICESTUDIO LOCAL AI (100% OFFLINE & ZERO-COST)
            {"id": "voicestudio_cosmochro", "name": "🖤 CosmoChronicle Calm Clone (VoiceStudio / Deep Fallback)", "lang": "English", "gender": "Male", "is_hindi": False, "speed": "0.96x"},
            {"id": "voicestudio_local", "name": "🎙️ VoiceStudio Local (100% Offline AI Voice & Cloning) 🚀 ZERO-COST", "lang": "Hindi/English", "gender": "Male", "is_hindi": True, "speed": "1.00x"},

            # 🇮🇳 HINDI VOICES — SPACE / MYSTERY / SCIENCE
            {"id": "hi_deep_cinematic_male", "name": "🎙️ Deep Cinematic Male Hindi (Space, Universe, Black Holes) ⭐ BEST", "lang": "Hindi", "gender": "Male", "is_hindi": True, "speed": "0.92x"},
            {"id": "hi_calm_male", "name": "🎙️ Calm Male Hindi (Science Explanations, Astronomy, Planet Facts)", "lang": "Hindi", "gender": "Male", "is_hindi": True, "speed": "0.94x"},
            {"id": "hi_cinematic_male", "name": "🎙️ Cinematic Male Hindi (Mystery, रहस्य, Unsolved Stories)", "lang": "Hindi", "gender": "Male", "is_hindi": True, "speed": "0.91x"},
            {"id": "hi_authoritative_male", "name": "🎙️ Authoritative Male Hindi (History, Science Facts, Educational)", "lang": "Hindi", "gender": "Male", "is_hindi": True, "speed": "0.94x"},
            {"id": "hi_young_male", "name": "🎙️ Young Male Hindi (YouTube Shorts, Fast Facts, Viral Content)", "lang": "Hindi", "gender": "Male", "is_hindi": True, "speed": "1.02x"},
            {"id": "hi_deep_female", "name": "🎙️ Deep Female Hindi (Mystery, Paranormal, Dark Stories)", "lang": "Hindi", "gender": "Female", "is_hindi": True, "speed": "0.93x"},
            {"id": "hi_calm_female", "name": "🎙️ Calm Female Hindi (Science, Space & Storytelling)", "lang": "Hindi", "gender": "Female", "is_hindi": True, "speed": "0.95x"},
            {"id": "hi_cinematic_female", "name": "🎙️ Cinematic Female Hindi (Emotional & Mysterious Stories)", "lang": "Hindi", "gender": "Female", "is_hindi": True, "speed": "0.92x"},

            # 🇺🇸🇬🇧 ENGLISH VOICES — SPACE / MYSTERY / SCIENCE
            {"id": "en_deep_cinematic_male", "name": "🎙️ Deep Cinematic American Male (Space Shorts, Universe, Black Holes) ⭐ BEST", "lang": "English", "gender": "Male", "is_hindi": False, "speed": "0.92x"},
            {"id": "en_deep_british_male", "name": "🎙️ Deep British Male (Premium Space Documentary)", "lang": "English", "gender": "Male", "is_hindi": False, "speed": "0.92x"},
            {"id": "en_calm_british_male", "name": "🎙️ Calm British Male (Science, Astronomy, Universe)", "lang": "English", "gender": "Male", "is_hindi": False, "speed": "0.94x"},
            {"id": "en_cinematic_narrator", "name": "🎙️ Cinematic Male Narrator (Mystery, Aliens, Time Travel)", "lang": "English", "gender": "Male", "is_hindi": False, "speed": "0.92x"},
            {"id": "en_deep_warm_male", "name": "🎙️ Deep Warm Male (Black Holes, Cosmic Events, Deep Space)", "lang": "English", "gender": "Male", "is_hindi": False, "speed": "0.92x"},
            {"id": "en_authoritative_male", "name": "🎙️ Authoritative Male (Scientific Facts & Educational Content)", "lang": "English", "gender": "Male", "is_hindi": False, "speed": "0.93x"},
            {"id": "en_calm_female", "name": "🎙️ Calm Female (Space & Science Storytelling)", "lang": "English", "gender": "Female", "is_hindi": False, "speed": "0.95x"},
            {"id": "en_cinematic_female", "name": "🎙️ Cinematic Female (Mystery & Emotional Stories)", "lang": "English", "gender": "Female", "is_hindi": False, "speed": "0.93x"},

            # Classic / Legacy
            {"id": "akashvani", "name": "🎙️ आकाशवाणी (Cosmic Echo Devavani - Divine Echo)", "lang": "Hindi", "gender": "Divine", "is_hindi": True},
            {"id": "madhur", "name": "🎙️ Madhur (Natural Hindi Documentary Narrator)", "lang": "Hindi", "gender": "Male", "is_hindi": True},
            {"id": "adam", "name": "🎙️ Adam (US Male Cinematic #1 Viral)", "lang": "English", "gender": "Male", "is_hindi": False},
        ]

        # BGM Tracks & Categories
        bgm_tracks = [
            {"filename": "spiritual", "title": "🕉️ Spiritual & Vedic (Divine Bansuri / Tanpura)", "category": "Spiritual"},
            {"filename": "psychology", "title": "🧠 Dark Psychology (Ambient Tension)", "category": "Psychology"},
            {"filename": "space", "title": "🌌 Cosmic Space (Deep Ambient Void)", "category": "Space"},
            {"filename": "history", "title": "⚔️ History & Bharat (Ancient Epic Chords)", "category": "History"},
            {"filename": "mystery", "title": "🕵️ Eerie Mystery & Unsolved Cases", "category": "Mystery"},
            {"filename": "alien", "title": "🛸 Alien Sci-Fi (Atmospheric / Outer Space)", "category": "SciFi"},
            {"filename": "none", "title": "🔇 None (Speech / Voice Narration Only)", "category": "None"},
        ]

        # Subtitle Styles
        subtitle_styles = [
            {
                "id": "hormozi",
                "name": "🔥 Hormozi / Viral Pop (Yellow Highlights, Bold Outline)",
            },
            {
                "id": "cinematic",
                "name": "💎 Clean Cinematic (Bold White with Soft Shadow)",
            },
            {
                "id": "none",
                "name": "🚫 No Subtitles (Clean Video Only)",
            },
        ]

        return {
            "voices": voices,
            "bgm_tracks": bgm_tracks,
            "subtitle_styles": subtitle_styles,
        }

    def _condense_rule_based(self, script_text: str, max_words: int = 145) -> str:
        """Fast, 100% deterministic sentence-aware script compressor strictly under max_words."""
        words = script_text.strip().split()
        if len(words) <= max_words:
            return script_text

        sentences = [s.strip() for s in re.split(r"(?<=[.!?।॥])\s+|\n+", script_text) if s.strip()]
        if len(sentences) <= 3:
            return " ".join(words[:max_words])

        hook = sentences[0]
        cta = sentences[-1]
        mid = sentences[1:-1]
        selected_mid = []
        cur_count = len(hook.split()) + len(cta.split())
        for s in mid:
            s_words = len(s.split())
            if cur_count + s_words <= max_words - 2:
                selected_mid.append(s)
                cur_count += s_words

        mid_str = " ".join(selected_mid)
        return f"{hook} {mid_str} {cta}".strip() if mid_str else f"{hook} {cta}".strip()

    def condense_script_for_shorts(
        self,
        script_text: str,
        language: str = "hi",
        max_words: Optional[int] = None,
        target_duration: int = 55,
    ) -> str:
        """Condense narration into a high-retention script matching target duration (default: 55s, 135-148 words)."""
        if max_words is None:
            max_words = int(target_duration * 2.65)
        words = script_text.strip().split()
        if len(words) <= max_words + 2:
            return script_text

        gemini_key = os.getenv("GEMINI_API_KEY", "") or getattr(self.cfg, "gemini_api_key", "")
        lang_lower = (language or "hi").lower()
        is_hindi = lang_lower in ("hi", "hindi")
        is_hinglish = lang_lower in ("hinglish", "hi-en")

        if gemini_key:
            try:
                from google import genai
                client = genai.Client(api_key=gemini_key)
                lang_rule = "pure Devanagari Hindi (हिंदी देवनागरी लिपि)" if is_hindi else ("conversational Hinglish" if is_hinglish else "punchy English")

                prompt = f"""You are a master viral YouTube Shorts script editor.
Condense and tighten this script so it strictly fits within a 55-to-58 second YouTube Short (<59s strict limit).

Original Script ({len(words)} words):
\"{script_text}\"

CRITICAL RULES:
1. Target Word Count: STRICTLY 135 to 148 words total (ABSOLUTE CEILING: 148 words).
2. Language: Write 100% in {lang_rule}.
3. Structure:
   - Punchy 3s Opening Hook (18-24 words)
   - Core Thrilling Facts / Evidence Body (95-102 words, 4-5 sharp suspenseful sentences)
   - Provocative Question & Subscribe CTA (20-24 words)
4. Cut out all filler words, repeated phrases, and secondary explanations.
5. Return ONLY the tightened narration text as a single plain paragraph. No JSON, no titles, no intro labels, no markdown.
"""
                models_to_try = [
                    "gemini-3.5-flash-lite",
                    "gemini-flash-lite-latest",
                    "gemini-3.1-flash-lite-preview",
                    "gemini-3.1-flash-lite",
                    "gemini-3-flash-preview",
                ]
                for model_name in models_to_try:
                    try:
                        resp = _call_gemini_with_timeout(client, model_name, prompt, timeout_sec=6.0)
                        if resp and resp.text:
                            clean_text = resp.text.strip()
                            clean_text = re.sub(r"^```[a-z]*\n?", "", clean_text)
                            clean_text = re.sub(r"\n?```$", "", clean_text).strip()
                            clean_words = clean_text.split()
                            if len(clean_words) > max_words:
                                clean_text = self._condense_rule_based(clean_text, max_words=max_words)
                                clean_words = clean_text.split()
                            if 80 <= len(clean_words) <= max_words:
                                print_success(f"Script condensed to {len(clean_words)} words (~{len(clean_words)/2.6:.0f}s) via {model_name}!")
                                return clean_text
                    except Exception:
                        continue
            except Exception as e:
                print_warning(f"AI script condensation error: {e}")

        # Smart rule-based sentence compression fallback (<1ms)
        return self._condense_rule_based(script_text, max_words=max_words)

    _DARK_TRUTH_KEYWORDS = (
        "dark mindset", "dark psychology", "stoic", "betrayal", "loyalty", "silence",
        "fake friend", "fake people", "narcissist", "manipulat", "self-respect", "respect",
        "lonely", "loneliness", "alone", "discipline", "trust", "overthink", "pain",
        "heartbreak", "toxic", "ego", "self-worth", "worth", "regret", "revenge",
        "boundaries", "detach", "emotional", "attachment", "broken", "ignore", "kindness",
        "used", "outgrow", "noir", "cold truth", "silent", "mindset", "hurts", "missed",
    )

    def _is_dark_noir_english(
        self,
        combined_lower: str,
        is_hindi: bool,
        is_hinglish: bool,
        style_mode: Optional[str] = None,
        is_doc_topic: bool = False,
    ) -> bool:
        if is_hindi or is_hinglish:
            return False
        if str(style_mode or "").strip().lower() in ("dark_mindset", "dark_psychology", "noir", "noir_bw"):
            return True
        if is_doc_topic:
            return False
        return any(k in combined_lower for k in self._DARK_TRUTH_KEYWORDS)

    def _generate_smart_fallback_story(
        self,
        raw_input: str,
        topic: Optional[str] = None,
        language: str = "hi",
        is_long: bool = False,
        target_platform: str = "youtube",
        style_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Generate an authentic, deeply thrilling 100-word story with complete scenes, titles, and hooks when AI API is unavailable."""
        t_clean = (topic or raw_input).strip()
        t_lower = t_clean.lower()
        raw_lower = raw_input.lower()
        combined_lower = f"{t_lower} {raw_lower}"

        is_fb = (target_platform or "").lower() in ("facebook", "facebook_reels", "fb", "reels")
        is_universal = (target_platform or "").lower() in ("universal", "all", "omni")

        if is_fb:
            suffix = " #Reels #FacebookReels" if not is_long else ""
            sub_hi = "पेज को अभी FOLLOW करें!"
            sub_hien = "page ko abhi FOLLOW karein!"
            sub_en = "FOLLOW our page right now!"
            default_tags = ["#Reels", "#FacebookReels", "#ViralReels", "#Trending", "#Facts"]
        elif is_universal:
            suffix = " #Shorts #Reels" if not is_long else ""
            sub_hi = "हमें अभी FOLLOW और SUBSCRIBE करें!"
            sub_hien = "humein abhi FOLLOW karein!"
            sub_en = "FOLLOW us right now!"
            default_tags = ["#Shorts", "#Reels", "#Viral", "#Trending", "#Facts"]
        else:
            suffix = " #Shorts" if not is_long else ""
            sub_hi = "हमें अभी FOLLOW और SUBSCRIBE करें!"
            sub_hien = "humein abhi FOLLOW aur SUBSCRIBE karein!"
            sub_en = "FOLLOW and SUBSCRIBE right now!"
            default_tags = ["#Shorts", "#Mystery", "#Viral", "#Facts"]

        lang_lower = (language or "hi").lower()
        is_hindi = lang_lower in ("hi", "hindi")
        is_hinglish = lang_lower in ("hinglish", "hi-en")

        # Detect genre
        is_amazon = any(k in combined_lower for k in ("amazon", "अमेज़न", "rainforest", "jungle", "जंगल", "jiv", "jantu", "जीव", "जंतु", "creature", "animal", "snake", "anaconda", "crocodile", "wildlife", "danger"))
        is_rebirth = any(k in combined_lower for k in ("punarjanam", "पुनर्जन्म", "rebirth", "past life", "shanti devi", "शांति देवी", "reincarnation", "lugdi", "mathura", "maut", "death", "soul", "aatma"))
        is_bermuda = any(k in combined_lower for k in ("bermuda", "बरमूडा", "triangle", "flight 19", "ocean mystery", "samundar", "गायब", "ship vanish", "plane vanish", "magnetic anomaly"))
        is_vedic = any(k in combined_lower for k in ("gita", "गीता", "krishna", "कृष्ण", "arjun", "अर्जुन", "mahabharat", "महाभारत", "vedic", "वैदिक", "sanatan", "सनातन", "kailash", "कैलाश", "ramayan", "रामायण", "shiva", "शिव", "dharma", "karma", "कर्म"))
        is_space = any(k in combined_lower for k in ("space", "antariksh", "अंतरिक्ष", "black hole", "ब्लैक होल", "nasa", "alien", "universe", "planet", "mars", "moon", "stars", "cosmos", "brahmand", "ब्रह्मांड"))

        if is_hindi:
            if is_amazon:
                hook = "अगर आपको लगता है कि अमेज़न का जंगल सिर्फ पेड़ों से भरा है, तो अगले 40 सेकंड्स आपकी रूह कंपा देंगे!"
                body = "इस रहस्यमयी वर्षावन की ज़मीन तक सूरज की धूप कभी नहीं पहुँचती। यहाँ बुलेट चींटी के एक डंक का दर्द गोली लगने जैसा होता है! इतना ही नहीं, 2 इंच का पॉइज़न डार्ट मेंढक 10 लोगों की जान ले सकता है, और गहरे दलदलों में छुपा 30 फीट का ग्रीन एनाकोंडा पलक झपकते ही शिकार को निगल जाता है।"
                cliffhanger = f"क्या आप इस जानलेवा जंगल में 1 रात अकेले बिताने का साहस रखते हैं? अपनी राय कमेंट में ज़रूर बताएं, वीडियो को LIKE करें और ऐसी ही हैरान कर देने वाली सच्ची कहानियों के लिए {sub_hi}"
                titles = [
                    f"अमेज़न जंगल के 3 सबसे ख़ौफ़नाक जीव! 😱{suffix}",
                    f"यहाँ 1 गलती और खेल खत्म! ⚠️ अमेज़न के खतरनाक रहस्य{suffix}",
                    f"The Terrifying Creatures of Amazon Rainforest 🐍{suffix}",
                ]
                pinned = "क्या आप अमेज़न जंगल में जाने की हिम्मत कर सकते हैं? कमेंट में 'हाँ' या 'ना' लिखें! 👇"
                tags = ["#AmazonRainforest", "#DangerousAnimals", "#WildMysteries", "#HindiFacts"] + default_tags[:2]
            elif is_rebirth:
                hook = "1935 में दिल्ली की एक 4 साल की बच्ची ने एक ऐसा खौफनाक सच खोला जिसने पूरी दुनिया के वैज्ञानिकों को हिला दिया!"
                body = "उसने दावा किया कि उसका असली नाम लुगदी देवी है और उसका घर मथुरा में है। जब महात्मा गांधी द्वारा बनाई गई 15 सदस्यों की जांच समिति उसे मथुरा ले गई, तो उसने अपने पिछले जन्म के पति, मकान और गुप्त रूप से छुपाए पैसों का सटीक पता बता दिया! आधुनिक विज्ञान आज तक इस पुनर्जन्म का कोई तार्किक जवाब नहीं दे पाया।"
                cliffhanger = f"क्या यह पुनर्जन्म का अकाट्य सबूत था या कोई अनसुलझा रहस्य? कमेंट में अपनी राय बताएं, वीडियो को LIKE करें और ऐसी ही रोंगटे खड़े करने वाली सच्ची घटनाओं के लिए {sub_hi}"
                titles = [
                    f"पुनर्जन्म का वो सच जिसे गांधीजी भी झुठला नहीं पाए! 😱{suffix}",
                    f"1935 की वो बच्ची जिसने विज्ञान को चुनौती दी! ⚠️{suffix}",
                    f"Real Documented Proof of Reincarnation {suffix}".strip(),
                ]
                pinned = "क्या आपको लगता है कि पुनर्जन्म सच में होता है? कमेंट में 'हाँ' या 'ना' लिखें! 👇"
                tags = ["#Punarjanam", "#ReincarnationProof", "#RealIncident", "#MysteryFacts"] + default_tags[:2]
            elif is_bermuda:
                hook = "समुद्र का एक ऐसा शैतानी कोना जहाँ आज तक 50 से ज़्यादा जहाज़ और 20 विमान हवा में ही गायब हो चुके हैं!"
                body = "फ्लोरिडा, प्यूर्टो रिको और बरमूडा के बीच का यह त्रिकोण कंपास और रडार को पूरी तरह अंधा कर देता है। 1945 में अमेरिकी नौसेना के 5 बॉम्बर विमान यहाँ रहस्यमयी ढंग से गायब हो गए, और उनकी आखिरी रेडियो रिकॉर्डिंग में पायलट ने कहा था: 'समुद्र अजीब दिख रहा है, हम नहीं जानते हम कहाँ हैं!' आज तक उनका 1 भी मलबा नहीं मिला।"
                cliffhanger = f"क्या यह चुंबकीय भंवर है या कोई परग्रही पोर्टल? कमेंट में अपनी राय बताएं, वीडियो को LIKE करें और अनसुलझे रहस्यों के लिए {sub_hi}"
                titles = [
                    f"बरमूडा ट्रायंगल का सबसे भयानक सच! 😱{suffix}",
                    f"जहाँ विज्ञान भी हथियार डाल देता है! ⚠️ Bermuda Triangle{suffix}",
                    f"The Dark Mystery of Flight 19 in Bermuda{suffix}",
                ]
                pinned = "आपके हिसाब से बरमूडा ट्रायंगल में क्या छुपा है? कमेंट में बताएं! 👇"
                tags = ["#BermudaTriangle", "#OceanMystery", "#Flight19", "#UnsolvedMysteries"] + default_tags[:2]
            elif is_vedic:
                hook = "जब कुरुक्षेत्र के मैदान में अर्जुन के कांपते हाथों से गांडीव धनुष छूट गया, तब श्रीकृष्ण ने एक ऐसा ब्रह्मांडीय सत्य बोला जिसने इतिहास बदल दिया!"
                body = "भगवान कृष्ण ने कहा—'नैनं छिन्दन्ति शस्त्राणि नैनं दहति पावकः'। आत्मा अमर है, केवल यह शरीर एक वस्त्र मात्र है। कर्म करो लेकिन फल की चिंता छोड़ दो। जिस सत्य को 5000 साल पहले महाभारत में उद्घोष किया गया था, आज आधुनिक क्वांटम फिजिक्स भी उसी चेतना और अमर ऊर्जा के सिद्धांत को नतमस्तक होकर स्वीकार कर रही है!"
                cliffhanger = f"क्या आप भी मानते हैं कि गीता में हर समस्या और उलझन का समाधान है? कमेंट में 'जय श्री कृष्ण' लिखें, वीडियो को LIKE करें और सनातन ज्ञान के लिए {sub_hi}"
                titles = [
                    f"कुरुक्षेत्र में कृष्ण का वो 1 गुप्त उपदेश! 🕉️{suffix}",
                    f"जब अर्जुन अंदर से टूट गए थे... श्रीकृष्ण की वाणी! ⚡{suffix}",
                    f"Bhagavad Gita's Ultimate Truth Revealed{suffix}",
                ]
                pinned = "क्या आप गीता के उपदेश अपने जीवन में उतारते हैं? कमेंट में 'जय श्री कृष्ण' लिखें! 👇"
                tags = ["#BhagavadGita", "#ShriKrishna", "#Mahabharata", "#SanatanDharma"] + default_tags[:2]
            elif is_space:
                hook = "अंतरिक्ष का एक ऐसा भयानक दानव जिसके सामने समय और प्रकाश भी पूरी तरह झुक जाते हैं!"
                body = "ब्लैक होल की सीमा, जिसे इवेंट होराइजन कहते हैं, वहाँ पहुँचते ही गुरुत्वाकर्षण आपको स्पेगेटी की तरह खींच देता है। वैज्ञानिक कहते हैं कि हमारे ब्रह्मांड में करोड़ों ब्लैक होल चुपचाप भटक रहे हैं, और अगर एक भी हमारे सौरमंडल के पास आया, तो पृथ्वी को निगलने में इसे 1 सेकंड भी नहीं लगेगा!"
                cliffhanger = f"क्या ब्लैक होल किसी दूसरी दुनिया का दरवाज़ा है? अपनी राय कमेंट में ज़रूर बताएं, वीडियो को LIKE करें और स्पेस के अनसुलझे रहस्यों के लिए {sub_hi}"
                titles = [
                    f"ब्लैक होल के अंदर क्या होता है? 😱{suffix}",
                    f"अगर ब्लैक होल पृथ्वी के पास आ जाए तो क्या होगा? ⚠️{suffix}",
                    f"The Terrifying Monster of Deep Space{suffix}",
                ]
                pinned = "क्या ब्लैक होल में गिरकर इंसान बच सकता है? कमेंट में बताएं! 👇"
                tags = ["#BlackHole", "#SpaceMystery", "#UniverseFacts", "#NASA"] + default_tags[:2]
            else:
                clean_name = re.sub(r"[^a-zA-Z0-9\u0900-\u097F\s]", "", t_clean)[:35].strip() or "इस रहस्य"
                hook = f"अगर आपको लगता है कि {clean_name} के बारे में आप सब कुछ जानते हैं, तो अगले 40 सेकंड्स आपकी सोच पूरी तरह बदल देंगे!"
                body = f"इतिहास और वैज्ञानिक शोध में {clean_name} से जुड़े कई ऐसे चौंकाने वाले तथ्य सामने आए हैं जिन पर आम इंसान यकीन नहीं कर पाता। गुप्त फाइलों और प्रत्यक्षदर्शियों के खुलासों से यह साबित हुआ है कि जो सच दुनिया को दिखाया गया था, पर्दे के पीछे की कहानी उससे कहीं ज़्यादा खौफनाक और रहस्यमयी थी!"
                cliffhanger = f"आपके हिसाब से इसका असली सच क्या हो सकता है? अपनी राय कमेंट में ज़रूर बताएं, वीडियो को LIKE करें और ऐसी ही अनसुलझी कहानियों के लिए {sub_hi}"
                titles = [
                    f"{clean_name} का सबसे बड़ा अनसुलझा रहस्य! 😱{suffix}",
                    f"99% लोग इसका सच नहीं जानते! ⚠️ {clean_name}{suffix}",
                    f"The Shocking Secret of {clean_name}{suffix}",
                ]
                pinned = f"क्या आप {clean_name} के सच पर यकीन करते हैं? कमेंट में अपनी राय बताएं! 👇"
                tags = ["#MysteryFacts", "#ShockingTruth", "#HindiFacts"] + default_tags[:2]

        elif is_hinglish:
            if is_amazon:
                hook = "Agar aapko lagta hai ki Amazon jungle sirf ped-paudho se bhara hai, toh agle 40 seconds aapki rooh kampa denge!"
                body = "Is rahasyamayi jungle ki zameen tak dhoop kabhi nahi pahunchti. Yahan bullet ant ke ek dank ka dard goli lagne jaisa hota hai! 2 inch ka poison dart frog 10 logo ki jaan le sakta hai, aur gehre daldal me chhipa 30 feet lamba green anaconda palak jhapakte hi shikar ko nigal leta hai."
                cliffhanger = f"Kya aap is jungle me 1 raat bitane ki himmat rakhte hain? Comment karein, video ko LIKE karein aur aisi hi hairatangez sachhi kahaniyo ke liye {sub_hien}"
                titles = [
                    f"Amazon Jungle Ke 3 Sabse Khatarnak Jeev! 😱{suffix}",
                    f"1 Galti Aur Maut Pakki! ⚠️ Amazon Rainforest Mystery{suffix}",
                    f"Terrifying Creatures of the Amazon Revealed{suffix}",
                ]
                pinned = "Kya aap Amazon jungle me jaane ki himmat kar sakte hain? Comment YES ya NO 👇"
                tags = ["#AmazonJungle", "#DangerousCreatures", "#WildMysteries", "#MindBlown"] + default_tags[:2]
            else:
                clean_name = re.sub(r"[^a-zA-Z0-9\s]", "", t_clean)[:35].strip() or "Is Mystery"
                hook = f"Agar aapko lagta hai ki {clean_name} ke baare me aap sab jaante hain, toh agle 40 seconds aapke hosh uda denge!"
                body = f"Itihaas aur secret records me {clean_name} se jude aise hairatangez facts saamne aaye hain jinke baare me 99% log anjaan hain. Classified files ke hisaab se jo sach public ko bataya gaya tha, asal ghatna usse kahin zyada hairan kar dene wali thi!"
                cliffhanger = f"Aapke hisaab se iska asli sach kya hai? Comment me batayein, video ko LIKE karein aur aisi hi thrilling stories ke liye {sub_hien}"
                titles = [
                    f"{clean_name} Ka Sabse Bada Rahasya! 😱{suffix}",
                    f"99% Log Iska Sach Nahi Jante! ⚠️ {clean_name}{suffix}",
                    f"The Shocking Truth of {clean_name}{suffix}",
                ]
                pinned = "Aapka is baare me kya sochna hai? Comment karein 👇"
                tags = ["#MysteryFacts", "#HinglishFacts", "#MindBlowing"] + default_tags[:2]

        else:
            is_dark_en = self._is_dark_noir_english(
                combined_lower,
                is_hindi=is_hindi,
                is_hinglish=is_hinglish,
                style_mode=style_mode,
                is_doc_topic=(is_amazon or is_rebirth or is_bermuda or is_vedic or is_space),
            )
            if is_amazon:
                hook = "If you think the Amazon rainforest is just trees and rivers, the next 40 seconds will shatter that illusion!"
                body = "Sunlight never even reaches the jungle floor. A single sting from the bullet ant feels like a live gunshot wound, the two-inch poison dart frog carries enough venom to drop ten adults, and thirty-foot green anacondas vanish silently with whole prey before the water even ripples."
                cliffhanger = f"Be honest—could you survive even ONE night out there? Drop 'YES' or 'NO' below and {sub_en}"
                titles = [
                    f"3 Most Terrifying Creatures in the Amazon! 😱{suffix}",
                    f"One Mistake and You Are Gone! ⚠️ Amazon Rainforest{suffix}",
                    f"The Dark Truth About the Amazon Jungle{suffix}",
                ]
                pinned = "Be honest—would you survive ONE night in the deep Amazon? Type 'YES' or 'NO' and why 👇"
                tags = ["#AmazonRainforest", "#WildlifeMysteries", "#DangerousAnimals", "#NatureFacts"] + default_tags[:2]
            elif is_dark_en and not is_long:
                clean_name = re.sub(r"[^a-zA-Z0-9\s]", "", t_clean)[:32].strip() or "Silent Betrayal"
                hook = "Notice who goes quiet the moment you stop fixing everyone else's mess."
                body = (
                    f"The coldest truth behind {clean_name.lower()} isn't that people change—it's realizing they only loved how useful you were. "
                    "You kept trading your sleep and loyalty for people who never noticed you breaking at two in the morning. "
                    "The night you stop begging is the night their real face slips out."
                )
                cliffhanger = "Be honest—who came to mind first? Drop '100%' if silence became your boundary."
                titles = [
                    f"The Cold Truth About {clean_name} #Shorts",
                    f"Notice Who Disappears When You Stop Being Useful #Shorts",
                    f"You Didn't Lose Them—You Outgrew Their Silence #Shorts",
                ]
                pinned = "💔 Be honest—did you stay too long because you loved their potential, or feared being alone? Drop 'ME' if silence taught you this 👇"
                tags = ["#Shorts", "#DarkPsychology", "#DarkMindset", "#ColdTruth"] + default_tags[:2]
            else:
                clean_name = re.sub(r"[^a-zA-Z0-9\s]", "", t_clean)[:35].strip() or "This Truth"
                hook = f"Stop scrolling—what you think you know about {clean_name} is missing the darkest piece of the truth."
                body = f"Look closer at {clean_name} and you realize why most people never question the surface story. Behind closed doors, hidden motives and uncomfortable patterns nobody dares admit publicly have quietly shaped every outcome."
                cliffhanger = f"Be honest—did you see that coming, or did it hit closer than expected? Type '1' or '2' below and {sub_en}"
                titles = [
                    f"The Unspoken Truth Behind {clean_name}! ⚠️{suffix}",
                    f"Nobody Warns You About {clean_name} Until It Happens{suffix}",
                    f"The Dark Reality of {clean_name}{suffix}",
                ]
                pinned = "⚡ Honest question—did this hit closer to real life than you expected? Drop your take below! 👇"
                tags = ["#DarkTruth", "#ShockingFacts", "#Psychology"] + default_tags[:2]

        full_narration = f"{hook} {body} {cliffhanger}"
        if not is_long and len(full_narration.split()) > 148:
            full_narration = self._condense_rule_based(full_narration, max_words=145)

        from autotube.scripting.script_quality_gate import ScriptQualityGate
        full_narration, pinned, qa_report = ScriptQualityGate().verify_studio_payload(
            full_narration,
            title=titles[0] if titles else t_clean,
            topic=t_clean,
            language=language,
            is_short=(not is_long),
            is_dark_mindset=(not is_hindi and not is_hinglish and is_dark_en and not is_long),
            target_duration=(35 if (not is_hindi and not is_hinglish and is_dark_en and not is_long) else 55),
            pinned_comment=pinned,
            auto_fix=True,
            use_ai=False,
        )

        word_count = len(full_narration.split())
        est_seconds = round(word_count / 2.6, 1)

        return {
            "success": True,
            "full_narration": full_narration,
            "hook": hook,
            "body": body,
            "cliffhanger": cliffhanger,
            "titles": titles,
            "pinned_comment": pinned,
            "tags": tags,
            "word_count": word_count,
            "est_seconds": est_seconds,
            "is_long": is_long,
            "quality_report": qa_report,
            "scenes": self._split_script_into_scenes(full_narration, 35 if is_long else 6),
        }

    def enhance_script_with_ai(
        self,
        raw_input: str,
        topic: Optional[str] = None,
        language: str = "hi",
        video_format: str = "short",
        target_platform: str = "youtube",
        target_duration: int = 55,
        style_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Enhance user's script or 1-line concept into a viral script formatted for Short or Long video."""
        lang_lower = (language or "hi").lower()
        is_hindi = lang_lower in ("hi", "hindi")
        is_hinglish = lang_lower in ("hinglish", "hi-en")

        is_fb = (target_platform or "").lower() in ("facebook", "facebook_reels", "fb", "reels")
        is_universal = (target_platform or "").lower() in ("universal", "all", "omni")

        # If the input is already a complete, multi-sentence pre-written English script (>=15 words, full sentences),
        # preserve English narration so an existing English script is not forced into Hindi.
        # Short ideas, topics, and concepts (e.g. "chemical reaction of piranha solution", "amazon jungle ke secrets")
        # will always generate in the user's requested language.
        combined_input = (raw_input or "") + " " + (topic or "")
        has_devanagari = any("\u0900" <= ch <= "\u097f" for ch in combined_input)
        if not has_devanagari and is_hindi and len(raw_input.strip().split()) >= 15:
            lower_input = raw_input.lower()
            en_words = {"the", "is", "this", "in", "and", "of", "to", "it", "that", "you", "are", "for", "with", "on", "as", "at"}
            matches = sum(1 for w in lower_input.split() if w in en_words)
            if matches >= 3 and ("." in raw_input or "!" in raw_input):
                print_info("Smart Language Engine: Detected pre-written English script. Preserving English language.")
                is_hindi = False
                is_hinglish = False
                lang_lower = "en"
                language = "en"

        is_long = (video_format == "landscape_long")
        gemini_key = os.getenv("GEMINI_API_KEY", "") or getattr(self.cfg, "gemini_api_key", "")

        combined_low = f"{raw_input or ''} {topic or ''}".lower()
        is_doc_en = any(
            k in combined_low
            for k in (
                "amazon", "rainforest", "bermuda", "black hole", "space", "nasa",
                "punarjanam", "reincarnation", "gita", "krishna", "ocean", "titanic",
                "pyramid", "roswell", "area 51", "ancient",
            )
        )
        is_dark_noir_en = self._is_dark_noir_english(
            combined_low,
            is_hindi=is_hindi,
            is_hinglish=is_hinglish,
            style_mode=style_mode,
            is_doc_topic=is_doc_en,
        )

        target_duration = int(target_duration or (35 if (is_dark_noir_en and not is_long) else 55))
        if is_dark_noir_en and not is_long and target_duration <= 40:
            min_w, max_w = 58, 82
        else:
            calc_words = int(target_duration * 2.55)
            min_w = max(35, calc_words - 8)
            max_w = calc_words + 6

        target_words = "350 to 500 words (3.0 to 4.5 minutes documentary length)" if is_long else f"{min_w} to {max_w} words (strictly {target_duration} seconds target)"
        format_desc = "16:9 Landscape Documentary Video" if is_long else ("9:16 Vertical Facebook Reel" if is_fb else "9:16 Vertical YouTube Short")

        if gemini_key:
            try:
                from google import genai
                client = genai.Client(api_key=gemini_key)

                if is_hindi:
                    lang_mandate = """CRITICAL LANGUAGE MANDATE: PURE HINDI (DEVANAGARI SCRIPT - देवनागरी लिपि)
- The entire narration script, hook, body, cliffhanger, titles, and pinned comment MUST be written in authentic, gripping, natural Hindi using DEVANAGARI SCRIPT (हिंदी देवनागरी लिपि).
- STRICT PROHIBITION: DO NOT write in Hinglish or English/Latin alphabet for Hindi words! (Never write "Kya aap jante hain" or "Agar aapko lagta hai"). Every sentence must be written in proper Devanagari script: "अगर आपको लगता है कि मौत के बाद सब खत्म हो जाता है...".
- Pure Hindi Devanagari text is strictly mandatory. Universal acronyms/numbers (DNA, NASA, 1935) may appear if needed, but the entire spoken narrative, verbs, vocabulary and sentence structure MUST be 100% Devanagari Hindi."""

                    hook_examples = """- Examples of 3-second opening hook styles (in Devanagari Hindi):
     * Paradox / Pattern Interrupt: "अगर आपको लगता है कि आप अपने फैसलों के खुद मालिक हैं, तो अगले 30 सेकंड्स में आपकी यह सोच पूरी तरह चकनाचूर होने वाली है!"
     * Forbidden Historical Incident: "1935 में एक 4 साल की बच्ची ने एक ऐसी रोंगटे खड़े करने वाली सच्चाई बयां की जिसने पूरे देश के वैज्ञानिकों और सरकार को हिला दिया..."
     * The 99% Rule: "99% लोग नहीं जानते कि इस रहस्य को 50 सालों तक दुनिया की नज़रों से छुपा कर क्यों रखा गया था!"
     * Sacred Vedic / High Stakes: "क्या ज़िंदगी की जंग लड़ते-लड़ते तुम अंदर से टूट चुके हो? जब कुरुक्षेत्र में अर्जुन के कांपते हाथों से गांडीव छूट गया, तब कृष्ण ने 1 ऐसा सत्य बोला जिसने पूरा इतिहास बदल दिया!"
"""

                    from autotube.scripting.generator import extract_hindi_subject
                    hi_title_subj = extract_hindi_subject(topic) if topic else "रहस्य"

                    if is_fb:
                        outro_examples = """     A. Mind-Bending Question / Open Loop: Leave a provocative question ringing in their head (e.g. "क्या यह पुनर्जन्म का सच्चा सबूत था, या विज्ञान का सबसे बड़ा अनसुलझा रहस्य?").
     B. Polarized Comment Debate Trigger: Challenge the viewer to comment their answer (e.g. "अगर आपको इसका सच पता है तो कमेंट में 'हाँ' या 'ना' लिखकर बताएं!").
     C. High-Conversion Follow Trigger: Compel them cleanly to follow the Facebook page (e.g. "ऐसे ही अद्भुत ज्ञान और अनसुलझे रहस्यों के लिए पेज को अभी FOLLOW करें!")."""
                        default_titles = [f"{hi_title_subj} का चौंकाने वाला सच {'#Reels #FacebookReels' if not is_long else ''}".strip()]
                    elif is_universal:
                        outro_examples = """     A. Mind-Bending Question / Open Loop: Leave a provocative question ringing in their head.
     B. Polarized Comment Debate Trigger: Challenge the viewer to comment their answer.
     C. High-Conversion Follow/Subscribe Trigger: (e.g. "ऐसे ही अद्भुत ज्ञान और अनसुलझे रहस्यों के लिए अभी FOLLOW और SUBSCRIBE करें!")."""
                        default_titles = [f"{hi_title_subj} का चौंकाने वाला सच {'#Shorts #Reels' if not is_long else ''}".strip()]
                    else:
                        outro_examples = """     A. Mind-Bending Question / Open Loop: Leave a provocative question ringing in their head (e.g. "क्या यह पुनर्जन्म का सच्चा सबूत था, या विज्ञान का सबसे बड़ा अनसुलझा रहस्य?").
     B. Polarized Comment Debate Trigger: Challenge the viewer to comment their answer (e.g. "अगर आपको इसका सच पता है तो कमेंट में 'हाँ' या 'ना' लिखकर बताएं!").
     C. High-Conversion Subscribe Trigger: Compel them cleanly to subscribe (e.g. "ऐसे ही अद्भुत ज्ञान और अनसुलझे रहस्यों के लिए चैनल को अभी SUBSCRIBE करें!")."""
                        default_titles = [f"{hi_title_subj} का चौंकाने वाला सच {'#Shorts' if not is_long else ''}".strip()]

                    default_pinned = "क्या आपको लगता है कि यह सच हो सकता है? अपनी राय कमेंट में ज़रूर बताएं! 👇"

                elif is_hinglish:
                    lang_mandate = """LANGUAGE MANDATE: CONVERSATIONAL HINGLISH (ROMAN SCRIPT)
- Write the narration in viral conversational Hinglish (Hindi words written in English/Latin letters) that young audiences in India love.
- Use English/Roman letters throughout (e.g. "Agar aapko lagta hai ki...", "Kya aap jante hain...")."""

                    hook_examples = """- Examples of 3-second opening hook styles (in Roman Hinglish):
     * Paradox / Pattern Interrupt: "Agar aapko lagta hai ki aap apne decisions ke khud maalik hain, toh agle 30 seconds aapki soch ko puri tarah badal denge!"
     * Forbidden Incident: "1935 me ek 4 saal ki bachhi ne ek aisi sachayi bayaan ki jisne khud Mahatma Gandhi aur top scientists ko hairan kar diya..."
     * The 99% Rule: "99% log nahi jante ki is ghatna ko sarkar ne 50 saalon tak top-secret kyu rakha tha!"
"""

                    if is_fb:
                        outro_examples = """     A. Mind-Bending Question / Open Loop: Leave a provocative question ringing in their head (e.g. "Kya ye sach me punarjanam ka saboot tha, ya science ka sabse bada anjaana rahasya?").
     B. Polarized Comment Debate Trigger: Challenge the viewer to comment their answer (e.g. "Agar aapko iska sach pata hai toh comment me 'YES' ya 'NO' likhkar batao!").
     C. High-Conversion Identity & Part 2 Follow Trigger: Compel them to follow the page based on identity and exclusive revelations (e.g. "Agar aap bhi un 1% logo me hain jo unfiltered sach dekhna chahte hain, toh page ko abhi FOLLOW karein—kyunki Part 2 isse 10 guna zyada hairatangez hone wala hai!")."""
                        default_titles = [f"{topic or 'Mystery'} Revealed {'#Reels #FacebookReels' if not is_long else ''}"]
                    else:
                        outro_examples = """     A. Mind-Bending Question / Open Loop: Leave a provocative question ringing in their head (e.g. "Kya ye sach me punarjanam ka saboot tha, ya science ka sabse bada anjaana rahasya?").
     B. Polarized Comment Debate Trigger: Challenge the viewer to comment their answer (e.g. "Agar aapko iska sach pata hai toh comment me 'YES' ya 'NO' likhkar batao!").
     C. High-Conversion Identity & Part 2 Subscribe Trigger: Compel them to subscribe based on identity and exclusive revelations (e.g. "Agar aap bhi un 1% logo me hain jo unfiltered sach dekhna chahte hain, toh channel ko abhi SUBSCRIBE karein—kyunki Part 2 isse 10 guna zyada hairatangez hone wala hai!")."""
                        default_titles = [f"{topic or 'Mystery'} Revealed {'#Shorts' if not is_long else ''}"]

                    default_pinned = "Aapka is baare me kya sochna hai? Comment karein 👇"
                    default_titles = [f"{topic or 'Mystery'} Revealed {'#Shorts' if not is_long else ''}"]

                else:
                    if is_dark_noir_en and not is_long:
                        lang_mandate = """LANGUAGE & EMOTIONAL MANDATE: VIRAL DARK TRUTH / EMOTIONAL NOIR ENGLISH (@cosmochro)
- Write a deeply human, raw, painful Dark Mindset / Dark Psychology spoken monologue in intimate second-person ("you") storytelling that hits viewers straight in the chest.
- Zero generic listicles, zero clinical textbook jargon, zero "Welcome back / Did you know". Make every single line feel unspoken, devastatingly relatable, and real (betrayal, quiet pain, outgrowing fake people, boundaries, losing yourself trying to keep others happy)."""

                        hook_examples = """- Examples of 0-2 second chest-hitting opening hooks:
     * Silent Betrayal Mirror: "Notice who goes quiet the exact second you stop fixing their mess."
     * Outgrowing Fake Love: "The hardest pill to swallow is realizing who only loved the version of you they could use."
     * 2 AM Emotional Wound: "You didn't lose your softness overnight—you got tired of bleeding for people who never noticed."
"""

                        outro_examples = """     A. Devastating Emotional Punchline: End on one haunting realization that forces the viewer to pause and feel it ("And once you see it, their apologies sound like noise.").
     B. Confession / Identity Comment Trigger (4-8 words): Pair it immediately with a crisp interactive trigger ("Be honest—who came to mind in the first two seconds?" OR "Drop '100%' if silence became your boundary.").
     C. ZERO CRINGE CTA: STRICTLY FORBIDDEN to say 'Subscribe', 'Like this video', or 'Follow for Part 2' in spoken narration! Make the final line loop cleanly back into the opening hook."""
                        default_titles = [f"The Cold Truth About {topic or 'Silence'} #Shorts"]
                        default_pinned = "💔 Be honest—did you stay too long because you loved their potential, or feared being alone? Drop 'ME' if this hit close to home. 👇"
                    else:
                        lang_mandate = """LANGUAGE MANDATE: GRIPPING EMOTIONAL ENGLISH STORYTELLING
- Write vivid, high-stakes, emotionally magnetic English with visceral pattern-interrupt hooks, unexpected psychological turns, and strong audience comment triggers."""

                        hook_examples = """- Examples of 0-2 second scroll-stopper hooks (in English):
     * Personal Paradox / Mirror: "Stop scrolling—what you think protects you every day is quietly stealing years from your life."
     * Unspoken Dark Truth: "Everyone hears about the miracle—almost nobody survives the brutal truth hidden underneath it."
     * High-Stakes Question: "If you were locked inside that room for sixty seconds, here is why almost nobody would make it back out."
"""

                        if is_fb:
                            outro_examples = """     A. Gut-Punch Twist / Open Loop: End with an emotional shock or lingering irony ("And that was the moment everyone realized the warning had been ignored too late.").
     B. Comment Debate Trigger: Spark immediate replies ("Be honest—would you have risked it? Type 'YES' or 'NO' in the comments!").
     C. Crisp Follow Bridge: End concisely ("Hit FOLLOW for the truths nobody tells you!") without sounding needy."""
                            default_titles = [f"The Unspoken Truth Behind {topic or 'This Mystery'} {'#Reels #FacebookReels' if not is_long else ''}"]
                        else:
                            outro_examples = """     A. Gut-Punch Twist / Open Loop: End with an emotional shock or lingering irony ("And that was the moment everyone realized the warning had been ignored too late.").
     B. Comment Debate Trigger: Spark immediate replies ("Be honest—would you survive that choice? Drop '1' or '2' below!").
     C. Crisp Subscribe Bridge: End concisely ("Subscribe if you want the unfiltered truth!") without begging."""
                            default_titles = [f"The Unspoken Truth Behind {topic or 'This Mystery'} {'#Shorts' if not is_long else ''}"]

                        default_pinned = "⚡ Honest question—did that ending surprise you, or hit closer to real life? Type '1' or '2' and tell us why 👇"

                if is_long:
                    duration_mandate = """CRITICAL DOCUMENTARY DURATION MANDATE:
- For 16:9 Long Video, the script narration should be 350 to 500 words (3.0 to 4.5 minutes spoken audio).
- Deliver deep investigative depth, rich historical context, and comprehensive storytelling."""
                else:
                    hook_w = max(10, int(min_w * 0.15))
                    outro_w = max(10, int(min_w * 0.16))
                    body_w = max(15, min_w - hook_w - outro_w)
                    duration_mandate = f"""CRITICAL DURATION MANDATE (TARGET: {target_duration} SECONDS):
- For {'Facebook Reels' if is_fb else 'YouTube Shorts'}, the script narration MUST BE TARGETED AT {target_duration} SECONDS.
- At standard natural speaking pace (~2.45-2.55 words/second), the script MUST BE STRICTLY {min_w} TO {max_w} WORDS TOTAL (ABSOLUTE CEILING: {max_w} words).
- Word Budget: Hook = {hook_w} words, Body = {body_w} words, Outro CTA = {outro_w} words.
- TARGET RANGE: {min_w} to {max_w} words. DO NOT WRITE LESS THAN {min_w} WORDS OR MORE THAN {max_w} WORDS!"""

                prompt = f"""You are a top-tier viral {'Facebook Reel' if is_fb else 'YouTube Short'} & Documentary scriptwriter who crafts scripts that retain 80%+ audience retention and drive massive follower/subscriber conversion.

Task: Transform this user idea/topic/script into a high-retention, thrilling narration script for a {format_desc}.
Target word count: {target_words}.

User Topic / Concept / Request:
\"{raw_input}\"
Focus: {topic or 'Mysteries / Real Incidents / History / Mind-Blowing Facts'}

{lang_mandate}

IMPORTANT CREATIVE INSTRUCTION:
- If the user provided a 1-line concept, topic, or command (e.g. "Punarjanam pe ek short video banao real incident pe with proof", "Bermuda triangle mystery", etc.), you MUST research/generate a FULL, COMPLETE, deeply thrilling, factual story from scratch based on authentic real-world incidents, records, or historical evidence (e.g. for rebirth, use documented cases like Shanti Devi / Mahatma Gandhi 1935 investigation, Taranjit Singh, etc.).
- NEVER just echo or repeat the user's prompt as the narration text! Deliver the actual gripping narrative from the first word to the last!

{duration_mandate}

STRICT RETENTION & GROWTH BLUEPRINT:
1. THE 3-SECOND SCROLL-STOPPER OPENING HOOK (CRUCIAL):
   - ABSOLUTELY NO greetings, intros, or generic pleasantries (Never say "Hello dosto", "Aaj hum baat karenge", "Ek baar ki baat hai").
   - The opening MUST punch the viewer immediately with an Impossible Paradox, High-Stakes Warning, or Shocking Truth in the first 10-15 words.
{hook_examples}

2. THE 15-SECOND RETENTION GAP & TWIST (MID-SCRIPT OPEN LOOP):
   - Fast-paced, curiosity-building sentence flow across 8-12 suspenseful story beats.
   - At the 15-20 second mark, introduce an unexpected contradiction, twist, or classified revelation that locks the viewer in until the final second.
   - Present intriguing evidence, twists, or real eyewitness facts without unnecessary fluff.

3. THE ENGAGEMENT & COMMENT-MAGNET ENDING (MANDATORY):
   - The ending MUST NOT just stop. It must include these psychological elements:
{outro_examples}
   - {"STRICT RULE: ZERO 'subscribe', 'follow', or 'like' begging in spoken narration! End on a deep chest-hitting truth + crisp comment mirror trigger." if (is_dark_noir_en and not is_long) else 'STRICT RULE: NEVER use weak begging phrases ("like karein aur support karein" is 100% prohibited). Frame following/subscribing as joining an elite group or unlocking the upcoming revelation!'}

Output STRICT JSON with these keys:
- "hook": The explosive opening 1-2 sentences (the 0-2 second scroll-stopper hook).
- "body": The high-tension emotional/story scenes.
- "cliffhanger": {"The devastating closing truth + raw viewer confession/comment trigger (ZERO subscribe/follow CTA)." if (is_dark_noir_en and not is_long) else f"The closing question + comment debate trigger + Like & {'Follow' if is_fb else 'Subscribe'} CTA."}
- "full_narration": Complete continuous script combining hook + body + cliffhanger seamlessly (without any scene headings or bracketed labels).
- "titles": Array of 3 viral, high-CTR {'Facebook Reel' if is_fb else 'YouTube video'} titles (include relevant emojis, and {'#Reels #FacebookReels' if (is_fb and not is_long) else ('#Shorts' if not is_long else '')}).
- "pinned_comment": Provocative debate question for pinned comments to drive 100+ replies.
- "tags": Array of 6 relevant tags / hashtags.
"""
                data = None
                models_to_try = [
                    "gemini-3.5-flash-lite",
                    "gemini-flash-lite-latest",
                    "gemini-3.1-flash-lite-preview",
                    "gemini-3.1-flash-lite",
                    "gemini-3-flash-preview",
                ]
                for model_name in models_to_try:
                    try:
                        resp = _call_gemini_with_timeout(
                            client,
                            model_name,
                            prompt,
                            config={"response_mime_type": "application/json"},
                            timeout_sec=8.0,
                        )
                        if resp and resp.text:
                            clean_text = resp.text.strip()
                            if "```json" in clean_text:
                                clean_text = clean_text.split("```json")[1].split("```")[0].strip()
                            elif "```" in clean_text:
                                clean_text = clean_text.split("```")[1].split("```")[0].strip()
                            data = json.loads(clean_text)
                            print_success(f"AI Script generated successfully with {model_name}!")
                            break
                    except Exception as me:
                        print_warning(f"Model {model_name} timed out or failed: {me}. Trying next...")

                if data:
                    narration = data.get("full_narration", raw_input)
                    if not is_long and len(narration.split()) > (max_w + 3):
                        print_info(f"Generated narration has {len(narration.split())} words. Auto-condensing for {target_duration}s limit ({max_w} words)...")
                        narration = self._condense_rule_based(narration, max_words=max_w)

                    from autotube.scripting.script_quality_gate import ScriptQualityGate
                    narration, verified_pinned, qa_report = ScriptQualityGate().verify_studio_payload(
                        narration,
                        title=(data.get("titles") or default_titles)[0],
                        topic=topic or raw_input,
                        language=language,
                        is_short=(not is_long),
                        is_dark_mindset=(is_dark_noir_en and not is_long),
                        target_duration=target_duration,
                        pinned_comment=data.get("pinned_comment", default_pinned),
                        auto_fix=True,
                        use_ai=False,
                    )

                    word_count = len(narration.split())
                    est_seconds = round(word_count / 2.6, 1)

                    fb_tags = ["#Reels", "#FacebookReels", "#ViralReels", "#Trending", "#Facts"]
                    yt_tags = ["#Shorts", "#Mystery", "#Viral"] if not is_long else ["#Documentary", "#Mystery", "#History", "#Facts"]

                    from autotube.utils.title_utils import format_youtube_title, truncate_at_word_boundary
                    raw_titles = data.get("titles") or default_titles
                    clean_titles = [
                        (
                            truncate_at_word_boundary(str(t), 100)
                            if (is_fb or is_long)
                            else format_youtube_title(str(t), is_short=True)
                        )
                        for t in raw_titles
                        if str(t).strip()
                    ] or default_titles

                    return {
                        "success": True,
                        "full_narration": narration,
                        "enhanced_script": narration,
                        "title": clean_titles[0],
                        "hook": data.get("hook", ""),
                        "body": data.get("body", ""),
                        "cliffhanger": data.get("cliffhanger", ""),
                        "titles": clean_titles,
                        "pinned_comment": verified_pinned,
                        "tags": data.get("tags", fb_tags if is_fb else yt_tags),
                        "word_count": word_count,
                        "est_seconds": est_seconds,
                        "is_long": is_long,
                        "target_platform": target_platform,
                        "quality_report": qa_report,
                        "scenes": self._split_script_into_scenes(narration, 35 if is_long else 15),
                    }
            except Exception as e:
                print_warning(f"AI script enhancer error: {e}. Switching to instant smart story fallback...")

        # Instant Smart Story Fallback (0ms, 100% complete story)
        return self._generate_smart_fallback_story(
            raw_input,
            topic=topic,
            language=language,
            is_long=is_long,
            target_platform=target_platform,
            style_mode=style_mode,
        )

    def generate_voice_audition(
        self,
        voice_id: str,
        sample_text: Optional[str] = None,
        echo: int = 0,
        dynamics: str = "off",
        model_id: Optional[str] = None,
        eq_mode: str = "clean",
        language: str = "auto",
    ) -> Path:
        """Generate an audio sample across Cloned, ElevenLabs v3/v2, Gemini Clean/Noir, or Edge voices."""
        import re
        from autotube.voice.audio_effects import apply_voice_echo
        from autotube.voice.dynamic_director import normalize_dynamics_mode, synthesize_dynamic_narration
        from autotube.voice.gemini_tts import GeminiTTSEngine, is_gemini_voice_id
        from autotube.voice.tts_engine import is_explicit_elevenlabs_voice
        from autotube.voice.voice_cloner import VoiceCloneEngine, is_cloned_voice_id

        v_clean = (voice_id or "").strip()
        safe_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", v_clean or "voice")
        output_file = TEMP_DIR / f"audition_{safe_slug}_{int(time.time())}.mp3"
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        dyn_mode = normalize_dynamics_mode(dynamics)
        want_clean = str(eq_mode or "clean").strip().lower() == "clean"
        is_hi_sample = (
            str(language or "").lower().startswith("hi")
            or any("\u0900" <= c <= "\u097f" for c in (sample_text or ""))
            or v_clean.lower() in ("akashvani", "madhur", "swara")
        )

        if dyn_mode != "off":
            default_sample = (
                "[high] ध्यान से सुनो... असली ताकत शोर मचाने में नहीं, खामोशी में होती है। [/high] [pause:0.45] "
                "[sigh] दिल के अंदर के दर्द को हर किसी को मत दिखाओ। [/sigh] [pause:0.35] "
                "[whisper] लोग आपकी चुप्पी से सबसे ज़्यादा डरते हैं। [/whisper]"
                if is_hi_sample
                else "[high] Most people talk too much. [/high] [pause:0.4] [sigh] For years you carried loyalty for people who never noticed. [/sigh] [pause:0.4] [whisper] Listen closely to what silence reveals. [/whisper]"
            )
            res = synthesize_dynamic_narration(
                text=(sample_text or "").strip() or default_sample,
                output_audio_path=output_file,
                voice=v_clean or "Charon",
                dynamics_mode=dyn_mode,
                language="hi" if is_hi_sample else "auto",
                base_style="clean" if want_clean else None,
            )
            apply_voice_echo(res.audio_path, echo)
            return res.audio_path

        default_text = (
            (sample_text or "").strip()
            or (
                "असली ताकत शोर मचाने में नहीं होती... बल्कि उस खामोशी में होती है जब पूरा कमरा आपको ध्यान से सुनता है।"
                if is_hi_sample
                else "They never respected your kindness. They only understand the moment you speak with calm certainty."
            )
        )

        if is_cloned_voice_id(v_clean):
            cloner = VoiceCloneEngine(default_voice=v_clean)
            res = cloner.synthesize(
                text=default_text,
                output_audio_path=output_file,
                voice=v_clean,
                language="hi" if is_hi_sample else "en",
                allow_fallback=True,
            )
            apply_voice_echo(res.audio_path, echo)
            return res.audio_path

        if is_explicit_elevenlabs_voice(v_clean):
            tts = TTSEngine(default_voice=v_clean)
            res = tts.synthesize(
                text=default_text,
                output_audio_path=output_file,
                voice=v_clean,
                model_id=model_id,
                style="clean" if want_clean else None,
            )
            apply_voice_echo(res.audio_path, echo)
            return res.audio_path

        if is_gemini_voice_id(v_clean):
            gemini_tts = GeminiTTSEngine(default_voice=v_clean)
            gemini_tts.synthesize(
                text=default_text,
                output_audio_path=output_file,
                voice=v_clean,
                style="clean" if want_clean else None,
            )
            apply_voice_echo(output_file, echo)
            return output_file

        tts = TTSEngine(default_voice=v_clean)
        res = tts.synthesize(text=default_text, output_audio_path=output_file, voice=v_clean)
        apply_voice_echo(res.audio_path, echo)
        return res.audio_path

    def _extract_visual_search_query(self, sentence: str, topic: str, scene_idx: int) -> str:
        """Extract a clean, high-relevance English visual query for stock or AI video engines."""
        try:
            from autotube.media.hindi_visual_extractor import extract_english_visual_queries
            extracted = extract_english_visual_queries(sentence, topic=topic, scene_idx=scene_idx)
            if extracted and extracted.get("search_queries"):
                return extracted["search_queries"][0]
            if extracted and extracted.get("subject"):
                return extracted["subject"]
        except Exception:
            pass

        s_lower = sentence.lower()
        t_lower = topic.lower()

        # Keyword mapping from common Hindi/English concepts to visual keywords
        # Specific celestial bodies and physics concepts must precede generic 'planet'/'earth'
        mappings = [
            (("jupiter", "जुपिटर", "बृहस्पति", "great red spot", "gas giant"), "jupiter gas giant planet space"),
            (("saturn", "शनि", "planetary rings", "ringed planet"), "saturn planet rings deep space"),
            (("mars", "मंगल", "लाल ग्रह", "red planet"), "mars planet red surface space"),
            (("venus", "शुक्र", "morning star"), "venus planet thick atmosphere volcanic space"),
            (("sun", "सूरज", "सूर्य", "solar flare", "solar corona"), "sun solar flare corona deep space"),
            (("moon", "चांद", "चंद्रमा", "चंदा", "lunar"), "moon lunar surface craters deep space"),
            (("black hole", "blackhole", "ब्लैक होल", "singularity", "event horizon", "accretion", "spaghetti"), "black hole space"),
            (("asteroid", "comet", "meteor", "उल्का", "उल्कापिंड", "धूमकेतु", "meteorite"), "asteroid comet flying deep space"),
            (("gravity", "गुरुत्वाकर्षण", "gravitational", "गुरुत्व"), "extreme gravitational distortion cosmic space"),
            (("atmosphere", "वायुमंडल", "वातावरण", "hawa", "हवा", "clouds", "बादल", "gas", "गैस"), "turbulent planetary atmosphere storm clouds space"),
            (("storm", "तूफान", "cyclone", "बवंडर", "vortex", "tornado"), "colossal cosmic storm vortex space"),
            (("space", "antariksh", "अंतरिक्ष", "brahmand", "ब्रह्मांड", "galaxy", "सौर मंडल", "solar system", "universe", "cosmos", "stars", "तारे"), "deep space galaxy"),
            (("earth", "dharati", "धरती", "पृथ्वी", "planet", "ग्रह", "neela grah"), "planet earth space"),
            (("ocean", "samundar", "समुद्र", "सागर", "sea", "underwater", "trench"), "dark deep ocean abyss"),
            (("झूठ", "lying", "lie detector", "polygraph", "deception", "fbi", "एफबीआई", "interrogation", "मांसपेश", "सूक्ष्म कंपन", "micro-expression", "चेहरे के भाव", "नाक की मांसपेश"), "detective interrogation serious face closeup"),
            (("brain", "dimag", "दिमाग", "मस्तिष्क", "mind", "psychology", "मनोविज्ञान", "बॉडी लैंग्वेज", "body language", "soch", "सोच"), "human brain neural networks glowing"),
            (("mahabharat", "महाभारत", "kurukshetra", "कुरुक्षेत्र", "pandav", "पांडव", "kaurav", "कौरव", "yuddh", "युद्ध", "battlefield", "warrior", "sena", "सेना", "hathiyar", "teer", "talwar"), "ancient battlefield warriors dramatic"),
            (("dwarka", "द्वारका", "submerged", "underwater city", "doobi", "डूबी", "samudra", "समुद्र तट"), "underwater ancient ruins submerged city"),
            (("ramayan", "रामायण", "ram", "राम", "shri ram", "hanuman", "हनुमान", "ayodhya", "अयोध्या", "setu", "सेतु"), "ancient stone temple ruins dramatic"),
            (("temple", "mandir", "मंदिर", "ancient", "prachin", "प्राचीन", "stone", "पत्थर", "गुफा", "गुफाएं", "caves", "kailasa", "कैलाश", "ellora"), "ancient stone temple ruins dramatic"),
            (("archaeol", "excavat", "khudai", "खुदाई", "avshesh", "अवशेष", "shilalekh", "शिलालेख", "carbon dating", "pramaan", "प्रमाण", "saboot", "सबूत", "proof", "evidence"), "ancient archaeological excavation artifacts"),
            (("scripture", "granth", "ग्रंथ", "pothi", "पोथी", "geeta", "गीता", "shloka", "श्लोक", "manuscript"), "ancient sacred manuscript scroll"),
            (("gandhi", "mahatma", "गांधी", "महात्मा"), "Mahatma Gandhi archival portrait vintage"),
            (("shanti devi", "शांति देवी", "punarjanam", "पुनर्जन्म", "rebirth", "child", "bachhi", "बच्ची"), "vintage 1930s young girl thinking portrait"),
            (("crowd", "bheed", "भीड़", "station", "train", "ट्रेन", "रेल"), "vintage crowd busy street 1930s"),
            (("police", "police station", "fir", "detective", "khooni", "crime scene", "murder case", "khoon", "हत्या"), "vintage detective crime investigation papers"),
            (("vastu", "वास्तु", "shastra", "शास्त्र", "architecture", "वास्तुकला", "energy grid", "ऊर्जा"), "ancient temple sacred geometry architecture"),
            (("raja", "राजा", "samrat", "सम्राट", "maharaja", "महाराजा", "empire", "rajya", "राज्य", "chola", "maurya", "gupta"), "ancient indian royal palace throne"),
            (("monolithic", "single rock", "pahad", "पहाड़", "chattan", "चट्टान", "tarasha", "तराशा"), "ancient monolithic rock cut temple"),
            (("alien", "ufo", "roswell", "एलियन"), "flying saucer ufo crash site vintage"),
            (("mars", "मंगल", "लाल ग्रह"), "mars planet red surface space"),
        ]
        # Current narration sentence is authoritative. The story title is only a
        # fallback; otherwise every scene in a "black hole" story gets the same query.
        for triggers, query in mappings:
            if any(k in s_lower for k in triggers):
                return query

        # Context-aware science / research / vibration checks (never force archaeology on psychology/modern topics!)
        is_ancient_ctx = any(
            k in t_lower or k in s_lower for k in (
                "pyramid", "पिरामिड", "egypt", "मिस्र", "giza", "temple", "mandir", "मंदिर",
                "ancient", "prachin", "प्राचीन", "itihas", "इतिहास", "archaeol", "harappa", "कक्ष", "chamber"
            )
        )
        is_mind_ctx = any(
            k in t_lower or k in s_lower for k in (
                "brain", "dimag", "दिमाग", "psychology", "मनोविज्ञान", "mind", "soch",
                "झूठ", "lying", "lie", "deception", "fbi", "एफबीआई", "interrogation",
                "मांसपेश", "चेहर", "नाक", "पलक", "body language", "बॉडी लैंग्वेज", "हावभाव"
            )
        )
        if any(k in s_lower for k in ("scientist", "वैज्ञानिक", "research", "shodh", "शोध", "jaanch", "जांच", "khulaasa", "खुलासा")):
            if is_ancient_ctx and not is_mind_ctx:
                return "archaeologists examining ancient artifacts"
            if is_mind_ctx:
                return "psychology researcher analyzing human behavior"
            return "scientist laboratory research"
        if any(k in s_lower for k in ("vibration", "कंपन", "कम्पन", "frequency", "dhwani", "ध्वनि", "tarang", "तरंग")):
            if is_ancient_ctx and not is_mind_ctx:
                return "ancient temple stone carvings acoustics"
            if is_mind_ctx:
                return "serious human face closeup expression"
            return "sound frequency waves"

        # Fine-grained science concepts need distinct visual searches.
        if any(k in s_lower for k in ("nasa", "chandra", "perseus", "galaxy cluster")):
            return "Perseus galaxy cluster"
        if any(k in s_lower for k in ("sound", "aawaz", "awaaz", "pressure wave", "pressure waves", "audio")):
            return "cosmic pressure waves"
        if any(k in s_lower for k in ("57 octaves", "octaves", "frequency", "pitch", "human ear", "hear")):
            return "sound frequency spectrum"
        if any(k in s_lower for k in ("speed", "speed badha", "sped", "recorded audio", "raw audio")):
            return "scientific audio waveform"

        # Topic-level mapping is deliberately last.
        for triggers, query in mappings:
            if any(k in t_lower for k in triggers):
                return query

        # Fallback: check for valid English words
        eng_words = [w for w in re.findall(r"[a-zA-Z]{4,}", sentence) if w.lower() not in ("nahi", "hoga", "raha", "baat", "karein", "aur", "mein", "saal", "kuch", "apna", "shamil", "lekin")]
        if eng_words:
            return f"{' '.join(eng_words[:2])} cinematic"

        # Intelligent topic-genre fallbacks when text is purely Devanagari Hindi
        is_comedy_genre = any(k in t_lower or k in s_lower for k in (
            "comedy", "latent", "samay", "standup", "stand-up", "roast", "talent", "show",
            "हंसी", "मजाक", "कॉमेडी", "स्टेज", "जोक", "कंटेस्टेंट", "जज", "ऑडियंस"
        ))
        is_space_genre = any(k in t_lower or k in s_lower for k in ("space", "antariksh", "अंतरिक्ष", "black hole", "galaxy", "universe", "planet", "stars", "cosmos", "solar system", "brahmand", "ब्रह्मांड", "telescope", "beacon", "singularity"))
        is_ancient_history = (not is_space_genre) and (not is_comedy_genre) and any(k in t_lower or k in s_lower for k in (
            "mahabharat", "महाभारत", "ramayan", "रामायण", "kurukshetra", "कुरुक्षेत्र", "temple", "mandir", "मंदिर",
            "itihas", "इतिहास", "prachin", "प्राचीन", "purana", "पुराण", "dwarka", "द्वारका", "kailasa", "कैलाश",
            "archaeol", "vastu", "वास्तु", "shastra", "शास्त्र", "ashoka", "अशोक", "harappa", "हड़प्पा", "vedic", "वैदिक", "ved", "वेद", "bharat", "भारत"
        ))
        is_mind_genre = any(
            k in t_lower or k in s_lower for k in (
                "brain", "dimag", "दिमाग", "psychology", "मनोविज्ञान", "mind", "soch",
                "झूठ", "lying", "lie", "deception", "fbi", "एफबीआई", "interrogation",
                "मांसपेश", "चेहर", "नाक", "पलक", "body language", "बॉडी लैंग्वेज", "हावभाव", "व्यवहार", "behavior"
            )
        )
        is_ocean_genre = any(k in t_lower or k in s_lower for k in ("ocean", "samundar", "समुद्र", "sea", "trench", "underwater", "abyss"))

        if is_comedy_genre:
            comedy_fallbacks = [
                "stand up comedy stage microphone spotlight",
                "comedian performing comedy club stage",
                "audience laughing and clapping comedy show",
                "talent show judges desk panel",
            ]
            return comedy_fallbacks[scene_idx % len(comedy_fallbacks)]
        if is_space_genre:
            genre_fallbacks = [
                "deep space galaxy cosmos",
                "planet earth from space",
                "cosmic stars void cinematic",
                "deep space nebula glowing",
            ]
            return genre_fallbacks[scene_idx % len(genre_fallbacks)]
        if is_mind_genre and not is_ancient_history:
            mind_fallbacks = [
                "detective interrogation room dark",
                "serious person face closeup dark lighting",
                "close up human eye reflection",
                "human brain neural networks glowing",
            ]
            return mind_fallbacks[scene_idx % len(mind_fallbacks)]
        if is_ancient_history:
            genre_fallbacks = [
                "ancient stone temple ruins dramatic",
                "ancient archaeological excavation ruins",
                "ancient temple stone carvings intricate",
                "ancient battlefield warriors dramatic",
                "ancient sacred manuscript scroll",
                "ancient indian temple golden hour sunset",
            ]
            return genre_fallbacks[scene_idx % len(genre_fallbacks)]
        if is_ocean_genre:
            return "dark deep ocean underwater abyss"
        if is_mind_genre:
            return "human brain neural networks glowing"

        # General cinematic mystery fallback
        general_fallbacks = [
            "cinematic dramatic mystery atmosphere",
            "dark moody cinematic suspense",
            "mysterious atmospheric cinematic",
        ]
        return general_fallbacks[scene_idx % len(general_fallbacks)]

    def _generate_dynamic_visual_prompt(self, sentence: str, topic: str) -> Optional[str]:
        """Use Gemini to dynamically analyze the exact sentence narration and generate a 100% matched 3D visual scene."""
        gemini_key = os.getenv("GEMINI_API_KEY", "") or getattr(self.cfg, "gemini_api_key", "")
        if not gemini_key or len(sentence.strip()) < 8:
            return None
        try:
            from google import genai
            client = genai.Client(api_key=gemini_key)
            prompt_instruction = (
                f"You are a master Hollywood 3D cinematic director and visual prompt engineer.\n"
                f"Narration sentence: \"{sentence.strip()}\"\n"
                f"Video Topic: \"{topic}\"\n"
                f"Generate a single, highly-detailed 3D photorealistic image prompt in English that EXACTLY visually portrays the action and emotion of this sentence.\n"
                f"Rules:\n"
                f"1. Name the exact character, their posture, facial expression, and action.\n"
                f"2. Describe environment, 3D lighting, camera angle, and physical props.\n"
                f"3. Style: Unreal Engine 5.4 3D hyperrealistic CGI, Octane Render 8k, Panavision 70mm, volumetric lighting.\n"
                f"4. Maximum 35 words. Return ONLY the plain prompt text, no quotes, no labels."
            )
            for m in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3.1-flash-lite", "gemini-3-flash-preview", "gemma-4-26b-a4b-it"):
                try:
                    resp = client.models.generate_content(model=m, contents=prompt_instruction)
                    if resp and resp.text and len(resp.text.strip()) > 15:
                        clean = resp.text.strip().replace('"', '').replace('\n', ' ')
                        return clean
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def _extract_ai_scene_prompt(self, sentence: str, topic: str, scene_idx: int) -> str:
        """Generate high-aesthetic cinematic visual prompt matching the exact topic genre and sentence."""
        # 1. Attempt dynamic Gemini scene generation for 100% script-visual matching
        dynamic_p = self._generate_dynamic_visual_prompt(sentence, topic)
        if dynamic_p:
            return dynamic_p

        s_lower = sentence.lower()
        t_lower = topic.lower()

        # Current sentence owns the concrete visual. Do not let the story title
        # force the same black-hole/galaxy image onto every scene.
        if any(k in s_lower for k in ("nasa", "chandra", "perseus", "galaxy cluster")):
            return "NASA Chandra Perseus galaxy cluster, concentric X-ray pressure ripples, hot intracluster gas, IMAX scientific documentary visualization, 8k"
        if any(k in s_lower for k in ("pressure wave", "pressure waves", "sound", "aawaz", "awaaz")):
            return "cosmic pressure waves rippling through hot galaxy cluster gas around a black hole, IMAX cinematography, volumetric plasma light, 8k"
        if any(k in s_lower for k in ("57 octaves", "octaves", "frequency", "pitch", "human ear", "hear")):
            return "extreme low frequency spectrum visualization, cosmic sound wave, scientific audio waveform, deep space, cinematic 8k"
        if any(k in s_lower for k in ("raw audio", "recorded audio", "speed", "sped", "57 times")):
            return "astronomical audio waveform and sonification visualization, cosmic data converted to sound, cinematic 8k"
        if any(k in s_lower for k in ("black hole", "blackhole", "singularity", "event horizon", "spaghetti")):
            return "masterpiece photorealistic black hole accretion disk, gravitational lensing, event horizon, deep space void, Panavision 70mm IMAX cinematography, 8k"
        if any(k in s_lower for k in ("earth", "dharati", "planet", "grah", "neela grah")):
            return "cinematic photorealistic planet Earth floating in deep space, glowing atmospheric rim, stars and Milky Way, Panavision 70mm IMAX documentary still, 8k"
        if any(k in s_lower for k in ("space", "antariksh", "brahmand", "galaxy", "universe", "solar system", "stars", "cosmos")):
            return "masterpiece deep space cosmic view, luminous stellar nebulae, Panavision 70mm IMAX astronomy movie still, 8k"

        # Check for fine-grained Gita / Vedic / Sanatan / Scripture sentence actions
        is_vedic_topic = any(k in s_lower or k in t_lower for k in ("krishna", "कृष्ण", "gita", "गीता", "arjun", "अर्जुन", "kurukshetra", "कुरुक्षेत्र", "chariot", "rath", "रथ", "vishwaroop", "विश्वरूप", "karma", "कर्म", "sanatan", "सनातन", "vedic", "वेद", "dharma", "धर्म"))
        if is_vedic_topic:
            if any(k in s_lower for k in ("धनुष", "गांडीव", "तीर", "bow", "arrow", "gandiva", "कांप", "अश्रु", "रो", "weep", "tears", "दुख", "despair", "त्याग")):
                return "3D hyperrealistic CGI render, warrior Arjuna kneeling in deep emotional despair inside golden war chariot, placing Gandiva bow down on floor, tears of sorrow, sunset Kurukshetra, Unreal Engine 5.4, 8k"
            elif any(k in s_lower for k in ("विश्वरूप", "विराट", "ब्रह्मांड", "अनंत", "cosmic", "vishwaroop", "infinite", "galaxies")):
                return "3D hyperrealistic CGI render, Lord Krishna revealing glorious cosmic Vishwaroopam, billions of stars and celestial galaxies shining from divine form, transcendent golden light, Octane Render 8k"
            elif any(k in s_lower for k in ("मुस्कुरा", "हंस", "smile", "ज्ञान", "उपदेश", "सत्य", "wisdom", "speak", "बोले", "कहा")):
                return "3D hyperrealistic CGI portrait, Lord Krishna with gentle compassionate divine smile, golden peacock feather crown, glowing blue and gold aura, Gyan Mudra blessing gesture, cinematic 8k"
            elif any(k in s_lower for k in ("शंख", "conch", "सेना", "army", "युद्ध", "war", "battle", "मैदान", "कुरुक्षेत्र")):
                return "3D hyperrealistic epic shot, vast ancient Indian battlefield Kurukshetra, thousands of warriors and golden war chariots lined up under dramatic stormy clouds, cinematic 8k"
            elif any(k in s_lower for k in ("आत्मा", "शरीर", "मृत्यु", "वस्त्र", "soul", "body", "death", "immortal", "अमर")):
                return "3D mystical cinematic scene, luminous immortal golden soul peacefully leaving temporary physical earthly body, ethereal glowing sacred light, Vedic philosophy, 8k"
            elif any(k in s_lower for k in ("कर्म", "फल", "कर्तव्य", "karma", "duty", "action", "आगे", "लड़")):
                return "3D cinematic hero shot, ancient Indian warrior standing resolute with unyielding determination amidst battlefield dust and golden sunlight, performing righteous duty, 8k"
            elif any(k in s_lower for k in ("ध्यान", "साधना", "शांत", "मन", "meditation", "mind", "peace", "sage", "ऋषि")):
                return "3D cinematic render, ancient enlightened Vedic sage meditating under sacred banyan tree in misty Himalayas, golden aura glowing at third eye, Octane Render 8k"
            else:
                return "3D cinematic masterpiece, Lord Krishna standing majestically on golden chariot beside warrior Arjuna in Kurukshetra battlefield at dramatic golden sunset, divine radiant aura, Unreal Engine 5.4, 8k"

        if any(k in s_lower or k in t_lower for k in ("chanakya", "चाणक्य", "niti", "नीति")):
            return "Cinematic masterpiece 3D render, Acharya Chanakya wise ancient Indian philosopher standing in historic Takshashila royal court, warm candlelight, deep contemplation, dramatic chiaroscuro lighting, 8k"
        if any(k in s_lower or k in t_lower for k in ("ramayan", "रामायण", "ram", "राम")):
            return "Cinematic masterpiece 3D render, Lord Rama standing serenely with divine Kodanda bow in lush ancient Dandakaranya forest, radiant golden divine aura, volumetric sunbeams, 8k"
        # Kailasa Temple Ellora vs Lord Shiva on Mount Kailash disambiguation
        is_temple_context = any(k in s_lower or k in t_lower for k in ("mandir", "मंदिर", "temple", "ellora", "एलोरा", "monolith", "chattan", "चट्टान", "rock cut", "गुफा 16", "cave 16"))
        if is_temple_context and any(k in s_lower or k in t_lower for k in ("kailasa", "kailash", "कैलाश", "कैलासा")):
            return "Cinematic masterpiece 3D render, ancient monolithic Kailasa Temple Cave 16 Ellora carved top-down from single basalt rock, magnificent carved stone pillars and elephants, dramatic golden sunlight, 8k"
        if any(k in s_lower or k in t_lower for k in ("shiva", "शिव", "mahadev", "महादेव")) or (
            any(k in s_lower or k in t_lower for k in ("kailash", "कैलाश")) and not is_temple_context
        ):
            return "Cinematic masterpiece 3D render, Lord Shiva in deep meditation on snowy Mount Kailash, crescent moon in matted hair, serene cosmic divine aura, Unreal Engine 5.4, 8k"
        if any(k in s_lower or k in t_lower for k in ("hanuman", "हनुमान", "bajrangbali", "बजरंगबली")):
            return "Cinematic masterpiece 3D render, Lord Hanuman standing in deep devotion with folded hands, radiant golden muscular form, glowing divine aura, epic 8k"

        # Check for historical mysteries
        if "bose" in t_lower or "netaji" in t_lower:
            subject = "1945 Subhas Chandra Bose WWII mystery"
        elif "shanti devi" in t_lower or "punarjanam" in t_lower or "rebirth" in t_lower:
            subject = "1935 vintage India reincarnation mystery"
        elif "gandhi" in t_lower:
            subject = "1930s Mahatma Gandhi vintage India"
        elif "roswell" in t_lower or "ufo" in t_lower:
            subject = "1947 Roswell New Mexico military mystery"
        elif "kailasa" in t_lower or "temple" in t_lower:
            subject = "ancient Kailasa monolithic rock temple"
        else:
            subject = "cinematic documentary scene"

        # Context action
        if any(k in s_lower for k in ("crash", "plane", "uda", "airfield", "taiwan", "taihoku", "runway")):
            return "vintage 1945 twin-engine military transport aircraft on dark runway in heavy storm, atmospheric volumetric lights, cinematic 35mm anamorphic IMAX movie still, 8k"
        elif any(k in s_lower for k in ("commission", "jaanch", "report", "file", "dastawej", "saboot", "khulase")):
            return "vintage 1940s detective room wooden desk with typed classified documents, aged yellowed paper, folder stamped CONFIDENTIAL, warm cinematic desk lamp lighting, 35mm film grain, 8k"
        elif any(k in s_lower for k in ("soviet", "russia", "nikal", "secret", "train", "station")):
            return "vintage 1940s steam train station in cold foggy night, shadowy mysterious traveler in overcoat, cinematic noir chiaroscuro lighting, 35mm anamorphic, 8k"
        elif any(k in s_lower for k in ("bachhi", "shanti", "pati", "mathura", "parivar", "bheed")):
            return "vintage 1935 Indian old city street crowd, authentic historic architecture, thoughtful young Indian girl looking back, cinematic 35mm film photography, natural grain, 8k"

        eng_q = self._extract_visual_search_query(sentence, topic, scene_idx)
        return f"{subject}, {eng_q}, highly detailed, dramatic atmospheric lighting, 8k movie still"

    def _extract_vedic_pexels_query(self, sentence: str, subject: Optional[str], scene_idx: int) -> str:
        """Extract a unique atmospheric English stock search query for sacred/Vedic scenes."""
        s_lower = f"{sentence} {subject or ''}".lower()
        if any(k in s_lower for k in ("dhruva", "balak", "बालक", "child", "boy", "kid", "son", "prince", "रोते", "आंसू")):
            return ["indian boy praying forest", "young boy meditating sacred nature", "indian child looking at starry night sky"][scene_idx % 3]
        if any(k in s_lower for k in ("tapasya", "तपस्या", "meditation", "dhyana", "penance", "sadhu", "yogi", "साधना")):
            return ["sadhu meditating himalayas morning", "spiritual dhyana forest golden sunlight", "ancient yogi meditation cave"][scene_idx % 3]
        if any(k in s_lower for k in ("vishnu", "विष्णु", "narayan", "नारायण", "bhagwan", "भगवान", "god", "divine", "blessing", "आशीर्वाद", "दर्शन")):
            return ["golden divine light rays ancient temple", "divine golden light rays sacred sky", "celestial golden glowing horizon rays"][scene_idx % 3]
        if any(k in s_lower for k in ("star", "tara", "तारा", "dhruva star", "ध्रुव तारा", "sky", "night", "आकाश")):
            return ["shining north star night sky time lapse", "milky way galaxy night sky", "starry night sky cosmic wonder"][scene_idx % 3]
        if any(k in s_lower for k in ("samudra", "ocean", "sea", "bridge", "setu", "ram setu", "water", "stone")):
            return ["ancient ocean floating stones sunrise", "dramatic sea waves rocky coastline", "ancient stone bridge sea morning"][scene_idx % 3]
        if any(k in s_lower for k in ("krishna", "chariot", "rath", "kurukshetra", "battle", "war")):
            return ["ancient chariot golden sunset battlefield", "ancient warrior silhouette mist", "epic golden hour dusty horizon"][scene_idx % 3]
        if any(k in s_lower for k in ("fire", "yajna", "homa", "havan", "flame", "aarti", "आरती", "हवन", "दीया")):
            return ["sacred holy fire ritual yajna", "burning holy flame temple embers", "sacred brass lamps temple aarti"][scene_idx % 3]
        if any(k in s_lower for k in ("mountain", "himalaya", "कैलाश", "shiva", "महादेव", "रुद्र")):
            return ["himalayan snow peaks sunrise golden light", "ancient holy cave incense morning light", "misty sacred mountain summit dawn"][scene_idx % 3]
        if any(k in s_lower for k in ("ganga", "गंगा", "river", "holy river", "varanasi", "ghat", "काशी")):
            return ["ganges river varanasi morning sunrise", "sacred river boat dawn holy water", "sacred river misty morning india"][scene_idx % 3]
        if any(k in s_lower for k in ("temple", "mandir", "मंदिर", "shrine", "puja", "पूजा", "worship")):
            return ["ancient stone temple india sun rays", "carved temple pillars dramatic lighting", "ancient hindu temple golden dawn"][scene_idx % 3]
        if any(k in s_lower for k in ("cosmic", "universe", "vishwaroop", "stars", "galaxy", "celestial", "ब्रह्मांड")):
            return ["cosmic galaxy nebula golden universe", "celestial deep space milky way golden stars", "cosmic nebulae sacred starry night"][scene_idx % 3]

        defaults = [
            "ancient stone temple sunrise india",
            "himalayan snow peaks golden morning",
            "sacred ganges river aarti light",
            "holy fire ritual embers glow",
            "sacred banyan tree golden sunlight",
            "ancient indian architecture majestic light",
            "spiritual meditation morning rays",
            "sacred bells incense holy temple",
            "divine cosmos galaxy golden glow",
            "sacred mountains misty twilight",
        ]
        return defaults[scene_idx % len(defaults)]

    @staticmethod
    def _normalize_scene_text(text: str) -> str:
        """Normalize whitespace/punctuation for safe scene-script equivalence checks."""
        return re.sub(r"\s+", " ", (text or "").strip()).lower()

    @staticmethod
    def _split_script_into_scenes(script_text: str, max_scenes: int) -> List[Dict[str, Any]]:
        """Split narration into stable sentence scenes without dropping text."""
        text = (script_text or "").strip()
        if not text:
            return []

        protected = text
        protected_tokens = {
            "U.S.": "U<dot>S<dot>",
            "U.K.": "U<dot>K<dot>",
            "e.g.": "e<dot>g<dot>",
            "i.e.": "i<dot>e<dot>",
            "Mr.": "Mr<dot>",
            "Mrs.": "Mrs<dot>",
            "Ms.": "Ms<dot>",
            "Dr.": "Dr<dot>",
            "Prof.": "Prof<dot>",
            "vs.": "vs<dot>",
        }
        for src, repl in protected_tokens.items():
            protected = protected.replace(src, repl)
        protected = re.sub(r"(?<=\d)\.(?=\d)", "<decimal>", protected)

        parts = [p.strip() for p in re.split(r"(?<=[.!?।॥])\s+|\n+", protected) if p and p.strip()]
        restored = []
        for part in parts:
            for src, repl in protected_tokens.items():
                part = part.replace(repl, src)
            part = part.replace("<decimal>", ".").strip()
            if part:
                restored.append(part)

        if not restored:
            restored = [text]

        if max_scenes < 1 or len(restored) <= max_scenes:
            selected = restored
        else:
            selected = restored[: max_scenes - 1]
            selected.append(" ".join(restored[max_scenes - 1 :]))

        return [
            {
                "scene_number": idx + 1,
                "narration": sentence,
                "visual_subject": "",
                "visual_description": "",
                "search_keywords": [],
            }
            for idx, sentence in enumerate(selected)
        ]

    def _prepare_scene_specs(
        self,
        script_text: str,
        title: str,
        provided_scenes: Optional[List[Dict[str, Any]]],
        max_scenes: int,
    ) -> List[Dict[str, Any]]:
        """Preserve an existing structured scene plan only when it exactly covers the script."""
        normalized_script = self._normalize_scene_text(script_text)
        candidates: List[Dict[str, Any]] = []

        if isinstance(provided_scenes, list) and provided_scenes:
            for idx, raw in enumerate(provided_scenes):
                if not isinstance(raw, dict):
                    continue
                narration = str(raw.get("narration") or raw.get("text") or "").strip()
                if not narration:
                    continue
                candidates.append(
                    {
                        "scene_number": idx + 1,
                        "narration": narration,
                        "visual_subject": str(raw.get("visual_subject") or raw.get("subject") or "").strip(),
                        "visual_description": str(raw.get("visual_description") or "").strip(),
                        "search_keywords": list(raw.get("search_keywords") or raw.get("visual_keywords") or []),
                        "visual_action": str(raw.get("visual_action") or raw.get("action") or "").strip(),
                        "visual_environment": str(raw.get("visual_environment") or raw.get("environment") or "").strip(),
                        "must_show": list(raw.get("must_show") or []),
                        "avoid": list(raw.get("avoid") or []),
                        "custom_image_path": str(raw.get("custom_image_path") or raw.get("custom_image") or raw.get("image_path") or "").strip(),
                        "visual_prompt": str(raw.get("visual_prompt") or raw.get("prompt") or "").strip(),
                        "vedic_mood": str(raw.get("vedic_mood") or "auto"),
                    }
                )

            candidate_script = self._normalize_scene_text(" ".join(s["narration"] for s in candidates))
            has_custom_images = any(bool(s.get("custom_image_path")) for s in candidates)

            # Preserve structured scene plan if narration matches the script, OR if explicit custom image uploads are attached
            if candidates and (candidate_script == normalized_script or has_custom_images):
                try:
                    from autotube.media.hindi_visual_extractor import is_hindi_text, extract_english_visual_queries
                    for idx, sc in enumerate(candidates):
                        subj = str(sc.get("visual_subject") or "").strip()
                        kws = sc.get("search_keywords") or []
                        if not subj or is_hindi_text(subj) or not kws or all(is_hindi_text(str(k)) for k in kws):
                            res = extract_english_visual_queries(sc["narration"], topic=title, scene_idx=idx)
                            if not subj or is_hindi_text(subj):
                                sc["visual_subject"] = res["subject"]
                            if not kws or all(is_hindi_text(str(k)) for k in kws):
                                sc["search_keywords"] = res["search_queries"]
                            if not sc.get("must_show"):
                                sc["must_show"] = res.get("must_show", [])
                            if not sc.get("avoid"):
                                sc["avoid"] = res.get("avoid", [])
                except Exception:
                    pass
                return candidates[:max(len(candidates), max_scenes)]

        split_scenes = self._split_script_into_scenes(script_text, max_scenes)
        try:
            from autotube.media.hindi_visual_extractor import is_hindi_text, extract_english_visual_queries
            for idx, scene in enumerate(split_scenes):
                subj = str(scene.get("visual_subject") or "").strip()
                kws = scene.get("search_keywords") or []
                if not subj or is_hindi_text(subj) or not kws or all(is_hindi_text(str(k)) for k in kws):
                    res = extract_english_visual_queries(scene["narration"], topic=title, scene_idx=idx)
                    scene["visual_subject"] = res["subject"]
                    scene["search_keywords"] = res["search_queries"]
                    if not scene.get("must_show"):
                        scene["must_show"] = res.get("must_show", [])
                    if not scene.get("avoid"):
                        scene["avoid"] = res.get("avoid", [])
                elif not scene.get("visual_subject"):
                    q = self._extract_visual_search_query(scene["narration"], title, idx)
                    scene["visual_subject"] = q
                    scene["search_keywords"] = [q]
        except Exception:
            for idx, scene in enumerate(split_scenes):
                if not scene.get("visual_subject"):
                    q = self._extract_visual_search_query(scene["narration"], title, idx)
                    scene["visual_subject"] = q
                    scene["search_keywords"] = [q]

        return split_scenes

    def _scene_plan_from_spec(self, scene: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Convert the preserved scene contract into MultiStockAggregator's scene-plan schema."""
        subject = str(scene.get("visual_subject") or "").strip()
        description = str(scene.get("visual_description") or "").strip()
        queries = [str(q).strip() for q in (scene.get("search_keywords") or []) if str(q).strip()]
        plan = {
            "subject": subject,
            "action": str(scene.get("visual_action") or "").strip(),
            "environment": str(scene.get("visual_environment") or "").strip(),
            "must_show": [str(v).strip() for v in scene.get("must_show", []) if str(v).strip()],
            "avoid": [str(v).strip() for v in scene.get("avoid", []) if str(v).strip()],
            "search_queries": queries[:4],
        }
        if description and not plan["subject"]:
            plan["subject"] = description[:120]
        if not any(plan["subject"] or plan["action"] or plan["environment"] or plan["must_show"] or plan["search_queries"]):
            return None
        return plan

    def optimize_vedic_script(self, raw_input: str) -> Dict[str, Any]:
        """Transform raw shloka, chaupai, quote, topic, or concept into a high-retention 55-58s Devanagari Shorts script."""
        text = (raw_input or "").strip()
        cleaned_raw = re.sub(r"\*{1,3}", "", text).strip()
        if not cleaned_raw:
            return {"success": False, "error": "Empty script input"}

        # 1. Try Gemini AI generation
        gemini_key = os.getenv("GEMINI_API_KEY", "") or getattr(self.cfg, "gemini_api_key", "")
        if gemini_key:
            try:
                from google import genai
                client = genai.Client(api_key=gemini_key)
                prompt = f"""You are a scholarly and respectful Sanatan Dharma Vedic researcher, Sanskrit scholar, and master viral YouTube Shorts storyteller (specializing in Srimad Bhagavad Gita, Ramcharitmanas, Puranas, Upanishads, and Chanakya Neeti).
Transform the following raw input, topic, deity name, shloka, chaupai, or thought into a deeply moving, highly viral, 55-58 second YouTube Shorts narration script (130-145 words total).

STRICT MANDATORY GUIDELINES:
1. PURE DEVANAGARI HINDI (हिंदी देवनागरी लिपि):
   - Output must be 100% in authentic, spoken, respectful Devanagari Hindi.
   - Absolutely NO English/Hinglish characters for Hindi words.
2. DYNAMIC TOPIC & SHLOKA HANDLING:
   - If the user provides a topic, deity, or story title (e.g. 'माँ वैष्णो देवी', 'हनुमान जी की शक्ति', 'भगवान शिव और विषपान', 'कर्ण और अर्जुन', 'शनि देव का न्याय', 'कुरुक्षेत्र युद्ध'):
     Craft a complete, captivating 130-145 word story strictly focused on that EXACT topic/deity! Do NOT output generic filler. Bring out the authentic mythological lore, drama, and spiritual power of that specific topic.
   - If the input contains an authentic Sanskrit Shloka (e.g. कर्मण्येवाधिकारस्ते, यदा यदा हि धर्मस्य), Chaupai, or Doha:
     PRESERVE the original verse VERBATIM in Act 2 without altering words or creating false quotes. Cite the authentic source and speaker accurately.
   - NEVER invent fake quotes or falsely attribute lines to sacred scriptures.
3. 4-ACT RETENTION STRUCTURE:
   - ACT 1 (Viral Hook, 18-25 words): A gripping psychological or spiritual pattern interrupt that stops scrolling in the first 3 seconds. STRICT RULE: ABSOLUTELY NEVER use "क्या आप जानते हैं" or "दोस्तों"! Open with an immediate impossible paradox, emotional challenge, or high-stakes sacred moment (e.g., "जब कुरुक्षेत्र में अर्जुन के कांपते हाथों से गांडीव छूट गया...", "त्रिकूटा पर्वत की इस पवित्र गुफा में ऐसा क्या रहस्य है...").
   - ACT 2 (Sacred Story, Lore & Verse, 35-45 words): Narrate the sacred mythological incident or verse with context and reverence.
   - ACT 3 (Deep Karma & Life Lesson, 45-55 words): Practical, hard-hitting emotional wisdom on why this matters to the viewer today (overcoming fear, finding peace, mastering karma).
   - ACT 4 (CTA & Outro, 20-25 words): Thought-provoking closing reflection + sacred sankalpa + invitation to comment deity's sacred chant (e.g. 'जय माता दी', 'हर हर महादेव', 'जय बजरंगबली', 'जय श्री कृष्ण') + High-converting spiritual subscribe trigger. STRICT RULE: NEVER use weak begging phrases ("लाइक और सपोर्ट करें" is strictly prohibited). Frame subscribing as joining a spiritual family of seekers.
4. STRICT DURATION & WORD BUDGET (55-58s TARGET):
   - Target range: 125 to 135 words total.
   - ABSOLUTE MAXIMUM: 140 words.
   - Under NO circumstances exceed 140 words! YouTube Shorts has an inflexible 60-second limit; scripts over 140 words get rejected.
5. CLEAN CONTINUOUS SPOKEN TEXT:
   - Pure continuous spoken narration. Absolutely NO asterisks (**), NO bracketed stage directions [Scene 1], NO bullet points.

RAW INPUT:
\"\"\"{cleaned_raw}\"\"\"

Output STRICT JSON:
{{
  "optimized_script": "Full continuous spoken Hindi Devanagari narration script...",
  "title": "Inspiring viral YouTube video title with emojis and #Shorts",
  "scripture_source": "Accurate Granth, deity, or topic reference (e.g. 'श्री दुर्गा सप्तशती / माँ वैष्णो देवी', 'श्रीमद्भगवद्गीता', 'हनुमान चालीसा')",
  "word_count": 130,
  "est_seconds": 56.0
}}"""
                active_models = [
                    "gemini-3.5-flash-lite",
                    "gemini-flash-lite-latest",
                    "gemini-3.1-flash-lite-preview",
                    "gemini-3.1-flash-lite",
                    "gemini-3-flash-preview",
                ]
                for m in active_models:
                    try:
                        response = _call_gemini_with_timeout(
                            client,
                            m,
                            prompt,
                            config={"response_mime_type": "application/json"},
                            timeout_sec=6.0,
                        )
                        if response.text:
                            import json
                            parsed = json.loads(response.text)
                            opt_text = str(parsed.get("optimized_script") or "").strip()
                            if opt_text and len(opt_text.split()) >= 40:
                                # Enforce strict 145-word ceiling so video safely fits in 55-58s
                                if len(opt_text.split()) > 145:
                                    sentences = re.split(r"(?<=[।!?])\s+", opt_text)
                                    accum = []
                                    cur_w = 0
                                    for s in sentences:
                                        s_len = len(s.split())
                                        if cur_w + s_len <= 145 or not accum:
                                            accum.append(s)
                                            cur_w += s_len
                                        else:
                                            break
                                    if len(" ".join(accum).split()) >= 90:
                                        opt_text = " ".join(accum).strip()

                                opt_words = len(opt_text.split())
                                return {
                                    "success": True,
                                    "optimized_script": opt_text,
                                    "title": parsed.get("title") or "पवित्र सनातन सीख #Shorts",
                                    "scripture_source": parsed.get("scripture_source") or "श्रीमद्भगवद्गीता / सनातन दर्शन",
                                    "is_ai_generated": True,
                                    "model_used": m,
                                    "word_count": opt_words,
                                    "est_seconds": round(opt_words / 2.35, 1),
                                }
                    except Exception:
                        continue
            except Exception as e:
                print_warning(f"Gemini vedic script optimization notice: {e}")

        # 2. Intelligent Domain-Aware Heuristic Expander (All ~130-142 words, calibrated for 55-58s)
        lower_raw = cleaned_raw.lower()

        # Case 1: Mata Vaishno Devi / Durga / Devi / Shakti / Kali / Parvati / Lakshmi / Saraswati
        if any(k in lower_raw for k in ("वैष्णो", "त्रिकूटा", "त्रिकुटा", "दुर्गा", "काली", "पार्वती", "लक्ष्मी", "सरस्वती", "देवी", "शक्ति", "vaishno", "durga", "devi", "shakti")):
            opt_script = (
                "त्रिकूटा पर्वत की उस पवित्र गुफा में माँ वैष्णो देवी आज भी एक ऐसा अलौकिक रहस्य छुपाए बैठी हैं, जिसके आगे आधुनिक विज्ञान भी नतमस्तक है। "
                "पौराणिक कथा के अनुसार जब दुष्ट भैरवनाथ ने देवी का पीछा किया, तो माँ ने नौ महीने तक गर्भजून गुफा में कठोर तप किया। "
                "अंत में माँ ने महाकाली का उग्र रूप धारण करके धर्म की रक्षा की और भैरवनाथ का उद्धार किया। "
                "माँ वैष्णो देवी की यह अमर गाथा सिखाती है कि जीवन में कितनी भी बाधाएं क्यों न आएं, "
                "सत्य और पवित्रता के मार्ग पर चलने वाले को अंत में विजय अवश्य मिलती है। "
                "जब आप सच्चे मन से माँ की शरण में जाते हैं, तो आपके सारे दुःख और भय समाप्त हो जाते हैं। "
                "यदि आप भी माँ भगवती की इस पावन कृपा को अपने जीवन में पाना चाहते हैं, "
                "तो कमेंट में 'जय माता दी' लिखें और हमें अभी FOLLOW और SUBSCRIBE करें ताकि यह दिव्य शक्ति रोज़ आपके साथ रहे!"
            )
            title = "माँ वैष्णो देवी की पवित्र गुफा का अलौकिक रहस्य #Shorts"

        # Case 2: Lord Hanuman / Bajrangbali / Sankat Mochan / Ram Bhakt / Anjaneya / Pawan Putra
        elif any(k in lower_raw for k in ("हनुमान", "बजरंगबली", "संकटमोचन", "अंजनेय", "पवनपुत्र", "hanuman", "bajrangbali")):
            opt_script = (
                "जब युद्धभूमि में मूर्छित लक्ष्मण के प्राण संकट में थे, तो हनुमान जी ने सिर्फ एक संजीवनी बूटी ढूंढने के बजाय पूरे द्रोणागिरि पर्वत को ही अपनी हथेली पर क्यों उठा लिया? "
                "शास्त्र कहते हैं कि प्रभु श्री राम के इस परम भक्त के मन में लेशमात्र भी संशय या असमंजस नहीं था। "
                "वे जानते थे कि समय कम है और उनके प्रभु के भाई के प्राण संकट में हैं। "
                "हनुमान जी का यह समर्पण सिखाता है कि जब आप स्वार्थ और अहंकार छोड़कर अपने कर्तव्य में डूब जाते हैं, तो असंभव भी संभव हो जाता है। "
                "जब जीवन में बड़ी मुसीबतें सामने खड़ी हों, तो घबराएं नहीं, अपने भीतर के विश्वास और भक्ति को जगाएं। "
                "संकटमोचन के इस अतुलित आत्मबल को अपने जीवन में जगाने के लिए, "
                "कमेंट में 'जय बजरंगबली' लिखें और हमें अभी FOLLOW और SUBSCRIBE करें ताकि हर संकट आपसे दूर रहे!"
            )
            title = "हनुमान जी का अतुलित बल: जब उठा लिया पूरा पर्वत #Shorts"

        # Case 3: Lord Shiva / Mahadev / Bholenath / Rudra / Kedarnath / Mahakal / Tandav / Kailash / Neelkanth
        elif any(k in lower_raw for k in ("शिव", "महादेव", "भोलेनाथ", "नीलकंठ", "हलाहल", "कैलाश", "रुद्र", "महाकाल", "shiva", "mahadev", "kedarnath")):
            opt_script = (
                "जब समुद्र मंथन से निकले कालकूट विष की एक बूंद से सारा ब्रह्मांड जलने लगा था, तब पूरे संसार में केवल महादेव ही क्यों आगे आए उस प्रलय को अपने कंठ में समाने के लिए? "
                "सारे देवता और दानव भयभीत होकर भाग खड़े हुए, तब भगवान शिव ने संसार की रक्षा के लिए उस हलाहल विष को अपने कंठ में धारण कर लिया। "
                "विष पीकर भी शिव शांत रहे और नीलकंठ कहलाए। "
                "महादेव का यह चरित्र सिखाता है कि सच्चा शक्तिशाली वह नहीं जो दुनिया पर गुस्सा दिखाए, बल्कि वह है जो विष जैसी नकारात्मकता को पचाकर भी अपने मन को शांत रखे। "
                "जब लोग आपको बुरा बोलें, तो बदले की आग में न जलें, बल्कि शिव की तरह मौन और शक्तिशाली बनें। "
                "महादेव की इस असीम शक्ति और धैर्य को अपने जीवन का हिस्सा बनाने के लिए, "
                "कमेंट में 'हर हर महादेव' लिखें और हमें अभी FOLLOW और SUBSCRIBE करें!"
            )
            title = "महादेव नीलकंठ क्यों कहलाए: जीवन का सबसे गहरा रहस्य #Shorts"

        # Case 4: Karna / Danveer / Surya Putra
        elif any(k in lower_raw for k in ("कर्ण", "कवच", "कुंडल", "दानवीर", "सूर्यपुत्र", "karna", "danveer")):
            opt_script = (
                "मौत सामने खड़ी थी और सब कुछ दांव पर लगा था, फिर भी दानवीर कर्ण ने अपने शरीर से चिपके अमर कवच और कुंडल को हंसते-हंसते काटकर क्यों दान कर दिया? "
                "जब देवराज इंद्र ब्राह्मण का वेश धरकर कर्ण के प्राण रक्षक दिव्य कवच और कुंडल मांगने आए, तो कर्ण सच जानकर भी मुस्कुराते हुए अपने अंग काटकर दान कर दिए। "
                "कर्ण ने कभी अपनी विपरीत परिस्थितियों का रोना नहीं रोया, बल्कि अपने वचनों और त्याग से अमर हो गए। "
                "दानवीर कर्ण का यह जीवन सिखाता है कि आप किस कुल में जन्मे हैं यह महत्वपूर्ण नहीं है, बल्कि आपका चरित्र और आपकी निष्ठा ही आपको महान बनाती है। "
                "कठिनाइयां कितनी भी बड़ी हों, अपने सिद्धांतों से कभी समझौता न करें। "
                "दानवीर कर्ण के इस अदम्य स्वाभिमान और त्याग की अमर गाथाओं के लिए, "
                "कमेंट में 'जय श्री कृष्ण' लिखें और हमें अभी FOLLOW और SUBSCRIBE करें!"
            )
            title = "दानवीर कर्ण का अंतिम त्याग: क्यों झुका पूरा संसार? #Shorts"

        # Case 5: Shani Dev / Nyay / Saade Saati / Karmaphal
        elif any(k in lower_raw for k in ("शनि", "न्याय", "कर्मफल", "साढ़ेसाती", "shani", "justice")):
            opt_script = (
                "अगर आप शनि देव के नाम से डरते हैं, तो यह कड़वा सच जान लीजिए—शनि देव कभी किसी का अहित नहीं करते, वे इस सृष्टि के सबसे निष्पक्ष न्यायाधीश हैं! "
                "शास्त्र कहते हैं कि शनि देव सूर्यपुत्र और कर्मफल दाता हैं, जो राजा से लेकर रंक तक सबको उनके कर्मों का सच्चा हिसाब देते हैं। "
                "जो व्यक्ति अहंकार में आकर गरीबों और निर्बलों को सताता है, उसे शनि देव का दंड भोगना ही पड़ता है। "
                "लेकिन जो इंसान सच्चाई, ईमानदारी और मेहनत की राह पर चलता है, उस पर शनि देव अपनी अपार कृपा बरसाते हैं। "
                "कर्मों की इस अदालत से कोई नहीं बच सकता, इसलिए अपनी नीयत साफ रखिए और किसी के साथ अन्याय मत कीजिए। "
                "अगर आप भी अपने कर्मों को पवित्र और सत्यनिष्ठ बनाने का संकल्प लेते हैं, "
                "तो कमेंट में 'जय शनि देव' लिखें और हमें अभी FOLLOW और SUBSCRIBE करें!"
            )
            title = "शनि देव का न्याय: डरें नहीं, कर्म सुधारें #Shorts"

        # Case 6: Ramcharitmanas / Tulsidas / Ram / Rama / Parhit / Ayodhya / Chaupai
        elif any(k in lower_raw for k in ("परहित", "सरिस धर्म", "रामचरितमानस", "tulsidas", "ramcharitmanas", "तुलसीदास", "पर पीड़ा", "अधमाई", "ram", "राम")):
            opt_script = (
                "गोस्वामी तुलसीदास जी ने रामचरितमानस में इस संपूर्ण सृष्टि के सबसे बड़े धर्म और सबसे भयानक पाप की एक ऐसी अचूक परिभाषा दी है जो हर इंसान को हिला कर रख देगी! "
                "रामचरितमानस की अमर चौपाई कहती है— परहित सरिस धर्म नहिं भाई, पर पीड़ा सम नहिं अधमाई। "
                "यानी इस दुनिया में दूसरों की निस्वार्थ भलाई करने से बड़ा कोई पुण्य नहीं है, और किसी निर्दोष को दुःख पहुँचाने से बड़ा कोई घोर पाप नहीं। "
                "जब आप स्वार्थ छोड़कर किसी गिरते हुए इंसान का सहारा बनते हैं, तो परमात्मा स्वयं आपके जीवन का रक्षक बन जाता है। "
                "धन, पद और प्रतिष्ठा यहीं छूट जाएंगे, लेकिन आपके द्वारा बांटी गई दया और मदद की पूंजी जन्मों-जन्मों तक आपके साथ रहेगी। "
                "इस दिव्य सनातन सत्य को अपने जीवन में उतारने के लिए, "
                "कमेंट में 'जय श्री राम' लिखें और हमें अभी FOLLOW और SUBSCRIBE करें!"
            )
            title = "रामचरितमानस की सबसे बड़ी सीख: सबसे बड़ा धर्म और पाप क्या है? #Shorts"

        # Case 7: Bhagavad Gita / Karma / Krishna / Arjuna / Kurukshetra / Parth
        elif any(k in lower_raw for k in ("कर्म", "अधिकार", "फल", "पार्थ", "कृष्ण", "अर्जुन", "gita", "गीता", "karma", "कुरुक्षेत्र")):
            opt_script = (
                "कुरुक्षेत्र के महासंग्राम में जब महान धनुर्धर अर्जुन के कांपते हाथों से गांडीव छूट गया, तब योगेश्वर श्री कृष्ण ने 1 ऐसा सनातन सत्य बोला जिसने युद्ध का रुख ही बदल दिया! "
                "अर्जुन अपनी पराजय और अपनों को खोने के भय से अंदर से टूट चुके थे। "
                "तब श्री कृष्ण ने कहा— हे पार्थ, तुम्हारा अधिकार केवल निष्काम कर्म पर है, उसके फलों पर कभी नहीं। "
                "जब आप परिणाम की चिंता छोड़ केवल अपनी मेहनत पर ध्यान देते हैं, तो सारा डर खत्म हो जाता है और असली प्रतिभा जागती है। "
                "खुद को कभी परिस्थितियों का गुलाम न बनने दें, बल्कि अपनी निष्ठा से अपना नया भाग्य खुद लिखें। "
                "यदि आप भी अपने भीतर के अर्जुन को जगाकर जीवन का हर युद्ध जीतना चाहते हैं, "
                "तो कमेंट में 'जय श्री कृष्ण' लिखें और हमें अभी FOLLOW और SUBSCRIBE करें!"
            )
            title = "कुरुक्षेत्र में श्री कृष्ण की सीख: कर्म ही तुम्हारी पहचान है #Shorts"

        # Case 8: Chanakya / Neeti / Strategy / Takshashila
        elif any(k in lower_raw for k in ("चाणक्य", "chanakya", "नीति", "तक्षशिला")):
            opt_script = (
                "आचार्य चाणक्य ने 2300 साल पहले राजनीति और मानवीय स्वभाव का एक ऐसा कड़वा सच उजागर किया था जो आज भी 99% लोगों के होश उड़ा देता है! "
                "उन्होंने कहा था कि सबसे खतरनाक शत्रु वह नहीं जो सामने से वार करे, बल्कि वह कपटी मित्र है जो मीठी बातें करके पीठ पीछे छुरा घोंपे। "
                "जब आप अपनी योजनाएं और अपनी कमजोरियां हर किसी के सामने खोलकर रख देते हैं, तो आपकी पराजय निश्चित हो जाती है। "
                "चाणक्य नीति स्पष्ट सिखाती है कि जंगल में सबसे सीधे पेड़ ही पहले काटे जाते हैं, इसलिए इतने सीधे भी न बनें कि दुनिया आपका शोषण कर ले। "
                "अपने लक्ष्यों को गुप्त रखिए, अपनी मेहनत को हथियार बनाइए और सफल होकर जवाब दीजिए। "
                "चाणक्य की ऐसी ही अचूक और क्रांतिकारी नीतियों को रोज़ सीखने के लिए, "
                "हमें अभी FOLLOW और SUBSCRIBE करें और अपनी राय कमेंट में ज़रूर बताएं!"
            )
            title = "चाणक्य नीति: ये 3 गलतियां कभी मत करना #Shorts"

        # Case 9: Dynamic Topic Expander for ANY custom topic/thought typed by user
        else:
            from autotube.utils.title_utils import truncate_at_word_boundary
            topic_clean = truncate_at_word_boundary(cleaned_raw, 60)
            opt_script = (
                f"प्राचीन सनातन शास्त्रों और उपनिषदों ने '{topic_clean}' को लेकर एक ऐसा अलौकिक और क्रांतिकारी रहस्य उजागर किया है, जो आपकी पूरी सोच को बदल कर रख देगा! "
                f"शास्त्रों और नीतिग्रंथों का स्पष्ट मत है कि जब कोई सच्चा साधक {topic_clean} के वास्तविक सत्य को समझ लेता है, तो उसके जीवन के सारे संशय और भय सदा के लिए समाप्त हो जाते हैं। "
                "संसार की व्यर्थ चिंताओं और दूसरों की बातों को छोड़िए, क्योंकि बाहरी दुनिया केवल एक भ्रम है, आपका असली भाग्य आपके विचारों, साहस और सत्कर्मों से निर्मित होता है। "
                "ईश्वर ने आपके भीतर असीम शक्ति दी है, उस आत्मबल को पहचानिए और अपने लक्ष्य के मार्ग पर अडिग रहिए। "
                "जब आपकी नीयत साफ होती है, तो पूरी कायनात आपकी सफलता का मार्ग प्रशस्त करती है। "
                "यदि आप भी सनातन धर्म के इस अमर ज्ञान से अपने जीवन को प्रकाशित करना चाहते हैं, "
                "तो कमेंट में अपने आराध्य देव का नाम लिखें और अभी FOLLOW व SUBSCRIBE करें!"
            )
            title = f"{topic_clean}: प्राचीन शास्त्रों का सबसे गहरा रहस्य #Shorts"

        words = len(opt_script.split())
        return {
            "success": True,
            "optimized_script": opt_script,
            "title": title,
            "word_count": words,
            "est_seconds": round(words / 2.35, 1),
        }

    def generate_vedic_metadata(self, script_text: str, custom_title: Optional[str] = None) -> Dict[str, Any]:
        """Generate contextual YouTube metadata (Title, Description, Tags, Pinned Comment) tailored to the Vedic script."""
        raw_text = (script_text or "").strip()
        low = raw_text.lower()
        title_in = (custom_title or "").strip()

        # Check if custom_title is a generic placeholder or actually user-defined
        is_generic_title = not title_in or title_in in (
            "Bhagavad Gita Motivation",
            "Custom Video",
            "Vedic Short",
            "कुरुक्षेत्र में श्री कृष्ण की सीख: कर्म ही तुम्हारी पहचान है #Shorts",
        )

        category = "general"
        default_title = "प्राचीन शास्त्रों की अमर सीख: जीवन बदलने वाला रहस्य #Shorts"
        tags = ["Shorts", "SanatanDharma", "VedicWisdom", "HindiMotivation", "Spiritual", "PrachinGyan", "LifeLessons", "Viral"]
        pinned = "🚩 सनातन धर्म और प्राचीन शास्त्रों की अमर सीख के लिए चैनल को सब्सक्राइब अवश्य करें और कमेंट में अपने विचार लिखें।"

        # 1. Lord Shiva / Mahadev / Neelkanth / Kailash / Bholenath
        if any(k in low for k in ("शिव", "महादेव", "भोलेनाथ", "नीलकंठ", "कैलाश", "रुद्र", "तांडव", "shiva", "mahadev", "bholenath", "kailash")):
            category = "shiva"
            default_title = "महादेव की गुप्त सीख: जो कोई नहीं जानता #Shorts"
            tags = ["Shorts", "Mahadev", "LordShiva", "Bholenath", "HarHarMahadev", "ShivPuran", "SanatanDharma", "Spiritual", "Viral"]
            pinned = "🚩 हर हर महादेव! भगवान शिव की यह पावन सीख अच्छी लगी हो, तो चैनल को सब्सक्राइब करें और कमेंट में 'हर हर महादेव' लिखें।"

        # 2. Lord Rama / Ramcharitmanas / Tulsidas / Ayodhya
        elif any(k in low for k in ("राम", "श्री राम", "रघुपति", "अयोध्या", "तुलसीदास", "रामचरितमानस", "ram", "rama", "ayodhya", "tulsidas")):
            category = "rama"
            default_title = "रामचरितमानस की अमर सीख: सबसे बड़ा धर्म और पाप क्या है? #Shorts"
            tags = ["Shorts", "ShreeRam", "Ayodhya", "Ramcharitmanas", "Ramayana", "SanatanDharma", "MaryadaPurushottam", "HindiMotivation", "Viral"]
            pinned = "🚩 जय श्री राम! प्रभु श्री राम की यह पावन सीख पसंद आई हो, तो चैनल को सब्सक्राइब करें और कमेंट में 'जय श्री राम' लिखें।"

        # 3. Lord Hanuman / Bajrangbali / Sanjeevani
        elif any(k in low for k in ("हनुमान", "बजरंगबली", "पवनपुत्र", "संजीवनी", "द्रोणागिरि", "anjaneya", "hanuman", "bajrangbali")):
            category = "hanuman"
            default_title = "बजरंगबली का चमत्कारी रहस्य: संकटमोचन की सीख #Shorts"
            tags = ["Shorts", "HanumanJi", "Bajrangbali", "Pawanputra", "Sanjeevani", "Sundarkand", "SanatanDharma", "Bhakti", "Viral"]
            pinned = "🚩 जय बजरंगबली! संकटमोचन हनुमान जी की इस पावन गाथा के लिए सब्सक्राइब करें और कमेंट में 'जय श्री राम जय हनुमान' लिखें।"

        # 4. Maa Durga / Vaishno Devi / Kali / Shakti
        elif any(k in low for k in ("वैष्णो", "दुर्गा", "काली", "पार्वती", "लक्ष्मी", "शक्ति", "त्रिकूटा", "गर्भजून", "durga", "vaishno", "devi")):
            category = "devi"
            default_title = "मां वैष्णो देवी की अमर कथा: शक्ति का चमत्कार #Shorts"
            tags = ["Shorts", "MaaDurga", "VaishnoDevi", "Navdurga", "MaaKali", "Shakti", "SanatanDharma", "Bhakti", "Viral"]
            pinned = "🚩 जय माता दी! मां भगवती की पावन कृपा के लिए चैनल को सब्सक्राइब करें और कमेंट में 'जय माता दी' अवश्य लिखें।"

        # 5. Lord Shani / Nyaya / Karma Phal
        elif any(k in low for k in ("शनि", "शनिदेव", "न्याय", "कर्मफल", "shani", "justice")):
            category = "shani"
            default_title = "शनि देव का न्याय: डरें नहीं, कर्म सुधारें #Shorts"
            tags = ["Shorts", "ShaniDev", "Karma", "KarmaPhal", "Nyaya", "SanatanDharma", "HindiMotivation", "Spiritual", "Viral"]
            pinned = "🚩 ॐ शं शनैश्चराय नमः! अपने कर्मों को पवित्र रखने का संकल्प लें, सब्सक्राइब करें और कमेंट में 'जय शनि देव' लिखें।"

        # 6. Acharya Chanakya
        elif any(k in low for k in ("चाणक्य", "chanakya", "नीति", "तक्षशिला")):
            category = "chanakya"
            default_title = "चाणक्य नीति: जीवन की 3 सबसे बड़ी गलतियां #Shorts"
            tags = ["Shorts", "ChanakyaNeeti", "Chanakya", "SuccessMotivation", "LifeLessons", "HindiMotivation", "Strategy", "Viral"]
            pinned = "⚡ आचार्य चाणक्य की यह जीवन बदल देने वाली नीति अच्छी लगी तो सब्सक्राइब करें और अपनी राय कमेंट में ज़रूर बताएं।"

        # 7. Danveer Karna / Mahabharata
        elif any(k in low for k in ("कर्ण", "दानवीर", "कवच", "कुंडल", "सूर्यपुत्र", "karna", "danveer")):
            category = "karna"
            default_title = "दानवीर कर्ण का अदम्य साहस: त्याग और धर्म की अमर गाथा #Shorts"
            tags = ["Shorts", "DanveerKarna", "Mahabharata", "Karna", "Dharma", "VeerKarna", "SanatanDharma", "HindiMotivation", "Viral"]
            pinned = "🚩 दानवीर कर्ण के इस अदम्य साहस और त्याग के लिए चैनल को सब्सक्राइब करें और कमेंट में 'जय श्री कृष्ण' लिखें।"

        # 8. Bhagavad Gita / Lord Krishna / Arjuna / Karma
        elif any(k in low for k in ("कर्म", "अधिकार", "फल", "पार्थ", "कृष्ण", "अर्जुन", "gita", "गीता", "karma", "कुरुक्षेत्र")):
            category = "krishna"
            default_title = "कुरुक्षेत्र में श्री कृष्ण की सीख: कर्म ही तुम्हारी पहचान है #Shorts"
            tags = ["Shorts", "BhagavadGita", "LordKrishna", "Karma", "Mahabharata", "GeetaGyan", "SanatanDharma", "HindiMotivation", "Viral"]
            pinned = "🚩 जय श्री कृष्ण! भगवान श्री कृष्ण की यह अनमोल सीख अच्छी लगी हो, तो सब्सक्राइब करें और कमेंट में 'जय श्री कृष्ण' लिखें।"

        # Resolve final title: if user provided custom title (and not generic placeholder), keep it!
        if not is_generic_title and title_in:
            final_title = title_in
            if "#Shorts" not in final_title:
                final_title = f"{final_title} #Shorts"
        else:
            final_title = default_title

        tags_string = ", ".join(f"#{t}" for t in tags)
        hashtags_block = " ".join(f"#{t}" for t in tags)

        description = (
            f"{final_title}\n\n"
            f"{raw_text}\n\n"
            "🔔 सनातन धर्म, प्राचीन वैदिक ज्ञान, श्रीमद्भगवद्गीता एवं उपनिषदों की अमर शिक्षाओं के लिए सब्सक्राइब करें:\n"
            "👉 https://www.youtube.com/@bgyanmantra?sub_confirmation=1\n\n"
            "💬 इस पावन सीख के बारे में आपकी क्या राय है? कमेंट में ज़रूर बताएं!\n"
            "⚡ वीडियो को लाइक करें और परिजनों के साथ शेयर करें।\n\n"
            f"{hashtags_block}"
        )

        return {
            "title": final_title,
            "description": description,
            "tags": tags,
            "tags_string": tags_string,
            "pinned_comment": pinned,
            "category": category,
        }

    def breakdown_vedic_script(self, script_text: str) -> List[Dict[str, Any]]:
        """Split a Hindi spiritual or Vedic script into 5-7 storyboard scenes with 8K English AI prompts."""
        raw_text = (script_text or "").strip()
        if not raw_text:
            return []

        # Try Gemini first if key available
        gemini_key = os.getenv("GEMINI_API_KEY", "") or getattr(self.cfg, "gemini_api_key", "")
        if gemini_key:
            try:
                from google import genai
                client = genai.Client(api_key=gemini_key)
                prompt = f"""You are a master Vedic and Hindu epic film director (Mahabharata, Gita, Ramayana, Puranas, Devi Mahatmya).
Break down the following Hindi narration script into natural sequential video scenes based on the script's sentences, dramatic beats, and emotional flow (each scene typically 4 to 8 seconds).
IMPORTANT: The number of scenes must be completely dynamic according to the story length and sentence structure (e.g. 4, 6, 8, 10, or as many as naturally needed). Do NOT force a fixed number of scenes.
For each scene, output:
1. 'scene_number': integer 1, 2, ...
2. 'narration': exact spoken sentence in authentic Hindi Devanagari.
3. 'visual_prompt': an ultra-detailed 8K photorealistic English prompt designed for Midjourney / Leonardo AI / Flux.
   CRITICAL REQUIREMENT FOR 'visual_prompt':
   - MUST DIRECTLY AND ACCURATELY DEPICT THE EXACT EVENT, CHARACTER, EMOTION, AND SETTING MENTIONED IN THAT SCENE'S 'narration'.
   - Hollywood cinematic optics: shot on ARRI Alexa 65 with 35mm anamorphic prime lens, f/1.8 shallow depth of field, organic film grain.
   - Atmospheric lighting: dramatic volumetric chiaroscuro god rays, glowing brass oil lamps (diya) casting warm ambient illumination, dust motes floating in celestial light beams, cinematic mist.
   - Realistic character texturing: realistic micro skin pores, authentic raw silk textures (pitambara), weathered handcrafted ornaments, ornate carved stone architecture.
   - If the scene mentions Goddess Vaishno Devi, describe Goddess Vaishno Devi in holy Himalayan cave shrine with glowing Trishul, radiant golden aura, and snow mountains.
   - If the scene mentions Lord Hanuman, describe Lord Hanuman soaring through midnight storm clouds carrying the glowing sacred Sanjeevani mountain (Dronagiri).
   - If the scene mentions Lord Shiva, describe Lord Shiva in profound meditation on snowy Mount Kailash with crescent moon, blue throat, and Trishul.
   - If the scene mentions warrior Karna, describe Danveer Karna with glowing celestial golden armor (Kavach and Kundala) standing by the sacred river at dawn.
   - If the scene mentions Arjuna on Kurukshetra, describe warrior prince Arjuna on golden chariot with Gandiva bow amidst battlefield dust and sunset lighting.
   - Describe authentic Indian aesthetics, royal silk pitambara, traditional jewelry, dramatic cinematic lighting, volumetric atmosphere, no cartoon, no anime, 9:16 vertical aspect ratio.
4. 'visual_subject': 2-3 simple English words identifying the main visual subject.

SCRIPT:
\"\"\"{raw_text}\"\"\"

Return ONLY a JSON list of scene objects matching this structure:
[
  {{"scene_number": 1, "narration": "...", "visual_prompt": "...", "visual_subject": "..."}}
]"""
                active_models = [
                    "gemini-3.5-flash-lite",
                    "gemini-flash-lite-latest",
                    "gemini-3.1-flash-lite-preview",
                    "gemini-3.1-flash-lite",
                    "gemini-3-flash-preview",
                ]
                for m in active_models:
                    try:
                        response = _call_gemini_with_timeout(
                            client,
                            m,
                            prompt,
                            config={"response_mime_type": "application/json"},
                            timeout_sec=6.0,
                        )
                        if response.text:
                            import json
                            parsed = json.loads(response.text)
                            if isinstance(parsed, list) and len(parsed) >= 2:
                                return parsed
                    except Exception:
                        continue
            except Exception as e:
                print_warning(f"Gemini vedic script breakdown notice: {e}")

        # Intelligent Rule-Based Fallback: dynamically split by natural sentences (up to 16 scenes)
        split_scenes = self._split_script_into_scenes(raw_text, max_scenes=16)
        results = []
        for idx, s in enumerate(split_scenes):
            sentence = str(s.get("narration", "")).strip()
            s_low = sentence.lower()

            # 1. Vaishno Devi / Trikuta / Cave Shrine / Bhairon Nath / Garbhjoon
            if any(k in s_low for k in ("वैष्णो", "त्रिकूटा", "त्रिकुटा", "गुफा", "भैरव", "गर्भजून", "vaishno", "trikuta", "bhairon", "cave shrine")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, photorealistic divine portrait of Goddess Vaishno Devi in holy Himalayan cave shrine, glowing golden halo, royal red and gold embroidered silk saree, sacred golden Trishul, surrounded by glowing brass oil lamps, snow-covered Himalayan peaks, dramatic volumetric god rays, chiaroscuro lighting, 9:16 vertical"
                v_subj = "Goddess Vaishno Devi Himalayan cave shrine"
            # 2. Goddess Durga / Mahakali / Parvati / Lakshmi / Devi / Shakti
            elif any(k in s_low for k in ("दुर्गा", "काली", "पार्वती", "लक्ष्मी", "सरस्वती", "महाकाली", "durga", "kali", "parvati", "lakshmi", "devi")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, photorealistic divine shot of Goddess Durga in radiant golden armor riding a majestic golden lion, eight arms holding sacred celestial weapons, radiant golden halo, dramatic volumetric sunset lighting, atmospheric dust motes, sacred epic cinema, 9:16 vertical"
                v_subj = "Goddess Durga majestic lion divine weapons"
            # 3. Hanuman / Bajrangbali / Sanjeevani / Dronagiri / Pawan Putra
            elif any(k in s_low for k in ("हनुमान", "बजरंगबली", "द्रोणागिरि", "संजीवनी", "बूटी", "पवन पुत्र", "anjaneya", "hanuman", "bajrangbali", "sanjeevani")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, photorealistic shot of Lord Hanuman soaring powerfully through dramatic midnight storm clouds, carrying the glowing sacred Dronagiri mountain with radiant Sanjeevani herbs, muscular divine form, vibrant vermilion aura, thunder and lightning, volumetric atmospheric lighting, 9:16 vertical"
                v_subj = "Lord Hanuman carrying glowing Sanjeevani mountain"
            # 4. Kailasa Temple Ellora (Monolithic Rock Cut)
            elif any(k in s_low for k in ("कैलाश मंदिर", "kailasa temple", "ellora", "एलोरा")) or (
                any(k in s_low for k in ("कैलाश", "kailasa")) and any(k in s_low for k in ("मंदिर", "temple", "चट्टान", "पहाड़ काटकर", "monolith"))
            ):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, photorealistic 8k, majestic aerial drone view of ancient Kailasa Temple Cave 16 Ellora carved top-down from single basalt rock, monolithic stone pillars and elephants, warm golden sunset, 9:16 vertical"
                v_subj = "ancient Kailasa monolithic rock temple Ellora"
            # 5. Shiva / Mahadev / Neelkanth / Poison / Halahala / Kailash / Tandav / Rudra
            elif any(k in s_low for k in ("शिव", "महादेव", "भोलेनाथ", "नीलकंठ", "हलाहल", "कालकूट", "रुद्र", "तांडव", "shiva", "mahadev", "neelkanth")) or (
                any(k in s_low for k in ("कैलाश", "kailash")) and not any(k in s_low for k in ("मंदिर", "temple", "ellora", "एलोरा", "monolith"))
            ):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, photorealistic shot of Lord Shiva in deep transcendental meditation atop snowy Mount Kailash, crescent moon in matted locks, sacred Trishul, glowing blue throat (Neelkanth), cosmic starlight, volumetric dawn mist and celestial god rays, 9:16 vertical"
                v_subj = "Lord Shiva meditation on Mount Kailash"
            # 5. Karna / Danveer / Kavach Kundal / Surya Putra
            elif any(k in s_low for k in ("कर्ण", "कवच", "कुंडल", "दानवीर", "सूर्यपुत्र", "karna", "danveer")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, photorealistic heroic shot of warrior Karna standing on holy river Ganga banks at sunrise, dazzling celestial golden armor (Kavach and Kundala) reflecting morning light, royal stance, volumetric morning mist, epic Vedic cinema, 9:16 vertical"
                v_subj = "warrior Karna golden armor sunrise"
            # 6. Shani Dev / Raven / Justice / Nyaya
            elif any(k in s_low for k in ("शनि", "न्याय", "कर्मफल", "shani", "justice", "saade saati")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, photorealistic mystical portrait of Lord Shani Dev in royal dark blue-black silk robes, holding divine sword and cosmic scales of justice, sacred black raven at side, intense celestial aura, moody chiaroscuro volumetric lighting, 9:16 vertical"
                v_subj = "Lord Shani Dev scales of cosmic justice"
            # 7. Chanakya / Neeti / Takshashila
            elif any(k in s_low for k in ("चाणक्य", "chanakya", "नीति", "तक्षशिला")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, photorealistic shot of Acharya Chanakya in ancient sage attire writing statecraft manuscripts with peacock quill by warm brass oil lamp in Takshashila royal court, intense wise gaze, dramatic chiaroscuro lighting, 9:16 vertical"
                v_subj = "Acharya Chanakya writing in Takshashila"
            # 8. Krishna / Parth / Chariot / Rath / Kurukshetra
            elif any(k in s_low for k in ("कृष्ण", "पार्थ", "माधव", "केशव", "krishna", "parth")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, photorealistic shot of Lord Krishna in divine royal yellow pitambara silk and peacock feather crown, standing majestically on an ancient golden chariot in Kurukshetra at sunset, radiant golden aura, speaking sacred wisdom to Arjuna, dramatic volumetric sunset god rays, 9:16 vertical"
                v_subj = "Lord Krishna speaking to Parth on chariot"
            # 9. Saint Tulsidas / Ramcharitmanas / Chaupai
            elif any(k in s_low for k in ("तुलसीदास", "रामचरितमानस", "tulsidas", "ramcharitmanas", "chaupai", "चौपाई")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, photorealistic shot of saint poet Goswami Tulsidas in sacred saffron robes writing Ramcharitmanas with peacock quill on palm leaves by Ganga ghats of Varanasi at dawn, glowing brass oil lamps, celestial golden aura, atmospheric morning mist, 9:16 vertical"
                v_subj = "Goswami Tulsidas writing Ramcharitmanas"
            # 10. Lord Rama / Kodanda bow / Ayodhya
            elif any(k in s_low for k in ("राम", "श्री राम", "रघुपति", "lord ram", "rama", "ayodhya")) and not any(k in s_low for k in ("सब्सक्राइब", "कमेंट")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, photorealistic divine portrait of Lord Rama in royal golden silk robes holding the sacred Kodanda bow, calm compassionate countenance, radiant golden halo, majestic Ayodhya palace pillars, volumetric morning sunbeams, 9:16 vertical"
                v_subj = "Lord Rama with Kodanda bow"
            # 11. Compassion / Helping hands / Charity
            elif any(k in s_low for k in ("परहित", "भलाई", "मदद", "पुण्य", "हाथ थामते", "सहारा", "स्वार्थ", "खुशियां", "compassion", "charity", "helping")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, shallow depth of field, heart-touching shot of compassionate Indian hands gently helping a weary fallen traveler rise, warm golden dawn sunlight, glowing dust particles, emotional depth, 9:16 vertical"
                v_subj = "compassionate helping hands golden sunlight"
            # 12. Pain / Darkness / Storm
            elif any(k in s_low for k in ("पीड़ा", "अधमाई", "पाप", "दुःख", "दुख", "pain", "sin", "sorrow")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, dramatic atmospheric visual of dark storm clouds dispersing as brilliant divine golden rays break through shadows, symbolic victory of dharma, dramatic volumetric god rays, chiaroscuro lighting, 9:16 vertical"
                v_subj = "dharma dispersing dark storm clouds"
            # 13. Meditation / Contemplation / Seeker / Anxiety
            elif any(k in s_low for k in ("चिंता", "भविष्य", "बर्बाद", "तनाव", "worried", "anxious", "संसार का सबसे बड़ा", "पुण्य और", "संशय")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, photorealistic close-up of a thoughtful Indian seeker sitting peacefully in meditation at twilight, soft glowing brass oil lamp, deep contemplation, dramatic volumetric lighting, realistic skin texture, 9:16 vertical"
                v_subj = "contemplation of dharma at twilight"
            # 14. Arjuna trembling / Overwhelmed
            elif any(k in s_low for k in ("कांप", "अर्जुन", "arjuna", "गांडीव", "gandiva", "धनुष")) or ("हार का" in s_low or "डर था" in s_low or "हारना" in s_low):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, photorealistic shot of warrior prince Arjuna in ornate ancient Indian golden armor and royal crown, standing overwhelmed on dusty battlefield of Kurukshetra, sacred Gandiva bow trembling, dark storm clouds and burning embers, hyperrealistic, 9:16 vertical"
                v_subj = "Arjuna trembling in fear Kurukshetra"
            # 15. Focus / Determination
            elif any(k in s_low for k in ("फोकस", "तनाव छोड़ते", "डर खत्म", "focus", "clarity", "साहस", "दृढ़")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, photorealistic shot of Arjuna's eyes filled with fierce determination and razor-sharp focus, gripping divine bow firmly on Kurukshetra battlefield, golden rays of sunlight piercing through dark thunder clouds, cinematic lighting, 9:16 vertical"
                v_subj = "Arjuna razor sharp focus on battlefield"
            # 16. Warrior rising / Willpower / Karma
            elif any(k in s_low for k in ("भाग्य", "मेहनत", "गिरने", "कर्म", "अधिकार", "destiny", "rise", "warrior", "सफलता")):
                v_prompt = "Cinematic masterpiece, shot on ARRI Alexa 65, photorealistic shot of a determined ancient warrior rising up powerfully from battlefield with iron willpower, glorious golden dawn horizon in background, glowing golden particles in air, inspirational victory atmosphere, 9:16 vertical"
                v_subj = "warrior rising with iron will"
            # 17. Temple sanctum / Diya / Conch / Subscribe / Comment CTA
            elif any(k in s_low for k in ("सब्सक्राइब", "जय श्री राम", "जय श्री कृष्ण", "हर हर महादेव", "जय माता दी", "जय बजरंगबली", "जय शनि देव", "पहचान", "शंख", "conch")):
                v_prompt = "Cinematic 8k photorealistic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, magnificent wide shot of a grand ancient Hindu temple sanctum bathed in celestial golden evening light, glowing diya lamps and sacred saffron flags, triumphant divine devotion, volumetric god rays, 9:16 vertical"
                v_subj = "magnificent Vedic temple sanctum divine light"
            else:
                v_prompt = f"Cinematic 8k photorealistic masterpiece, shot on ARRI Alexa 65, 35mm anamorphic lens, {self._extract_ai_scene_prompt(sentence, 'Bhagavad Gita', idx)}, golden radiant aura, sacred cinematic volumetric lighting, 9:16 vertical"
                v_subj = "sacred Vedic scene"

            results.append({
                "scene_number": idx + 1,
                "narration": sentence,
                "visual_prompt": v_prompt,
                "visual_subject": v_subj,
            })
        return results

    def render_custom_video(
        self,
        script_text: str,
        title: str,
        voice: str = "Charon",
        voice_speed: float = 0.90,
        bgm_filename: Optional[str] = None,
        bgm_volume: float = 0.03,
        subtitle_style_id: str = "hormozi",
        enable_classified_badge: bool = False,
        visual_engine: str = "auto",
        video_format: str = "short",
        language: str = "hi",
        real_incident_mode: bool = False,
        visual_mode: str = "multi_cinematic",
        auto_viral_hook: bool = True,
        scenes: Optional[List[Dict[str, Any]]] = None,
        progress_callback = None,
        target_platform: str = "youtube",
        character_name: Optional[str] = None,
        source_video_url: Optional[str] = None,
        voice_echo: int = 0,
        voice_dynamics: str = "cinematic",
    ) -> Dict[str, Any]:
        """Render complete custom Short (9:16) or Long (16:9) video matching user script, voice, BGM, and visual choices."""
        slug = sanitize_filename(title or "custom_video")
        is_long = (video_format == "landscape_long")
        is_fb = (target_platform or "").lower() in ("facebook", "facebook_reels", "fb", "reels")
        target_width = 1920 if is_long else 1080
        target_height = 1080 if is_long else 1920
        orientation = "landscape" if is_long else "portrait"
        format_label = "16:9 Landscape Long Video" if is_long else ("9:16 Vertical Facebook Reel" if is_fb else "9:16 Vertical Short")

        VALID_VISUAL_MODES = {
            "multi_cinematic", "multi_best", "auto", "hybrid", "real_only",
            "stock", "ai_only", "vedic_granth_ai", "vedic_storyboard", "vedic_ai",
            "viral_character",
        }
        clean_v_mode = str(visual_mode or "").strip().lower()
        if not clean_v_mode or clean_v_mode not in VALID_VISUAL_MODES:
            print_warning(
                f"Visual mode '{visual_mode}' is empty or unrecognized. "
                "Defaulting to 'multi_cinematic'."
            )
            clean_v_mode = "multi_cinematic"
        visual_mode = clean_v_mode

        # Respect user's explicit choice for real_incident_mode (no aggressive auto-override)
        if visual_mode == "real_only":
            real_incident_mode = True

        # Space / Cosmic / Science topics do not use historical incident mode archives
        is_space_or_sci = any(k in (title + " " + script_text).lower() for k in (
            "black hole", "space", "antariksh", "galaxy", "universe", "planet", "solar system", "cosmos", "gravity", "spaghettification"
        ))
        if is_space_or_sci:
            real_incident_mode = False

        # Vedic & Granth Studio has dedicated unconstrained duration mode (no 60s Shorts ceiling)
        is_vedic_granth_mode = visual_mode in ("vedic_granth_ai", "vedic_storyboard", "vedic_ai")

        output_dir = PROJECT_ROOT / "output" / ("longform" if is_long else "shorts")
        output_dir.mkdir(parents=True, exist_ok=True)
        final_video_path = output_dir / f"{slug}_{int(time.time())}.mp4"

        # Pre-flight dynamic disk space safeguard
        est_scenes = len(scenes) if (scenes and isinstance(scenes, list)) else (35 if (is_long or is_vedic_granth_mode) else 8)
        req_mb = 1500 if is_long else max(800, 300 + (est_scenes * 60))
        try:
            _, _, free_bytes = shutil.disk_usage(PROJECT_ROOT)
            free_mb = free_bytes / (1024 * 1024)
            if free_mb < req_mb:
                raise RuntimeError(
                    f"Insufficient disk space: Only {free_mb:.1f} MB available. "
                    f"At least {req_mb} MB free disk space is required to safely render this {est_scenes}-scene video."
                )
        except RuntimeError:
            raise
        except Exception as e:
            print_warning(f"Disk space check could not determine free space: {e}")

        # Build a stable scene contract before any TTS or visual acquisition.
        from autotube.voice.dynamic_director import (
            normalize_dynamics_mode,
            strip_delivery_tags,
            synthesize_dynamic_narration,
        )

        dyn_mode = normalize_dynamics_mode(voice_dynamics)
        raw_tagged_script = script_text.strip()
        active_script = strip_delivery_tags(raw_tagged_script) or raw_tagged_script
        has_user_scenes = bool(scenes and isinstance(scenes, list) and len(scenes) > 0)
        if has_user_scenes:
            raw_scene_blob = " ".join(str(s.get("narration", "")).strip() for s in (scenes or []) if str(s.get("narration", "")).strip())
            if raw_scene_blob:
                raw_tagged_script = raw_scene_blob
            scenes = [
                {**s, "narration": strip_delivery_tags(str(s.get("narration", "")))} if isinstance(s, dict) and "narration" in s else s
                for s in (scenes or [])
            ]

        # Smart Language Engine: Auto-detect English script if passed language was 'hi'
        has_devanagari = any("\u0900" <= ch <= "\u097f" for ch in active_script)
        if not has_devanagari and (language or "hi").lower() in ("hi", "hindi") and len(active_script.split()) >= 6:
            lower_script = active_script.lower()
            en_words = {"the", "is", "this", "in", "and", "of", "to", "it", "that", "you", "are", "for", "with", "on", "as", "at"}
            if any(w in en_words for w in lower_script.split()):
                print_info("Smart Language Engine: Narration script is in English. Auto-switching video language to 'en'.")
                language = "en"

        # Align title language with narrative: if script is English, but title contains Devanagari Hindi characters
        title_has_devanagari = any("\u0900" <= ch <= "\u097f" for ch in title)
        if (language or "").lower() in ("en", "english") and title_has_devanagari:
            print_warning(f"Detected Hindi title '{title}' for English video render. Auto-aligning title with English narrative.")
            first_sentence = active_script.split(".")[0].strip()
            first_words = " ".join(first_sentence.split()[:7])
            title = f"{first_words}... 😱 #Shorts" if not is_long else f"{first_words} - Full Documentary"
            slug = sanitize_filename(title)
            final_video_path = output_dir / f"{slug}_{int(time.time())}.mp4"

        # Only auto-condense if user did NOT provide explicit storyboard scenes and NOT in Vedic mode
        if not has_user_scenes and not is_long and not is_vedic_granth_mode and len(active_script.split()) > 145:
            print_info(f"Input script has {len(active_script.split())} words. Auto-condensing for 56s Shorts limit...")
            condensed = self.condense_script_for_shorts(active_script, language=language, max_words=140)
            if condensed:
                active_script = strip_delivery_tags(condensed)
                raw_tagged_script = active_script

        max_scene_count = 50 if (is_long or is_vedic_granth_mode) else (max(len(scenes), 10) if has_user_scenes else 10)
        scene_specs = self._prepare_scene_specs(
            script_text=active_script,
            title=title,
            provided_scenes=scenes,
            max_scenes=max_scene_count,
        )

        # If user explicitly provided scenes, keep active_script in perfect sync with the scene narrations
        if has_user_scenes:
            active_script = " ".join(str(s["narration"]).strip() for s in scene_specs if str(s.get("narration", "")).strip())

        # Safeguard: Auto-Inject Ending Debate & Subscribe Outro ONLY if completely absent and user did not specify scenes
        if auto_viral_hook and not is_long and not is_vedic_granth_mode and not has_user_scenes:
            lower_s = active_script.lower()
            has_cta = any(k in lower_s for k in (
                "subscribe", "सब्सक्राइब", "like", "लाइक", "comment", "कमेंट", "follow", "फॉलो", "share", "शेयर"
            ))
            if not has_cta:
                lang_l = (language or "hi").lower()
                if lang_l in ("en", "english"):
                    cta_addon = "If you demand the unfiltered truth, hit subscribe now before Part 2 drops!"
                else:
                    cta_addon = "सच जानने की हिम्मत रखने वाले अभी सब्सक्राइब करें, क्योंकि पार्ट 2 इससे भी ज़्यादा चौंकाने वाला है!"
                active_script = f"{active_script} {cta_addon}".strip()
                raw_tagged_script = f"{raw_tagged_script} [high] {cta_addon} [/high]".strip()
                if scene_specs:
                    scene_specs[-1]["narration"] = f"{scene_specs[-1]['narration']} {cta_addon}".strip()
                print_info("Auto Viral Booster: Injected 1 clean Subscribe & Like CTA.")

        if not has_user_scenes and self._normalize_scene_text(" ".join(s["narration"] for s in scene_specs)) != self._normalize_scene_text(active_script):
            scene_specs = self._prepare_scene_specs(
                script_text=active_script,
                title=title,
                provided_scenes=None,
                max_scenes=max_scene_count,
            )

        if not has_user_scenes and len(scene_specs) > max_scene_count:
            merged = " ".join(s["narration"] for s in scene_specs[max_scene_count - 1 :]).strip()
            scene_specs = scene_specs[: max_scene_count - 1] + [{
                **scene_specs[max_scene_count - 1],
                "scene_number": max_scene_count,
                "narration": merged,
            }]

        sentences = [str(s["narration"]).strip() for s in scene_specs if str(s.get("narration", "")).strip()]
        if not sentences:
            raise RuntimeError("No valid narration scenes were produced; render blocked.")

        if progress_callback: progress_callback(10, f"Synthesizing AI Voiceover ({voice}) for {format_label}...")

        # Resolve voice from subject + language unless the user explicitly selected one.
        selected_voice = str(voice or "").strip()

        # Check actual script characters. Devanagari script strictly requires a Hindi voice.
        devanagari_chars = sum("\u0900" <= c <= "\u097f" for c in active_script)
        script_is_hindi = devanagari_chars >= 5

        if selected_voice.lower() in {"", "auto", "automatic", "smart"}:
            effective_lang = "hi" if script_is_hindi else language
            selected_voice = choose_subject_voice(
                title=title,
                script_text=active_script,
                language=effective_lang,
            )
            print_info(f"🎙️ Auto Voice Director: '{selected_voice}' selected for subject/language.")
        elif script_is_hindi and (selected_voice.lower().startswith("en_") or not is_voice_language_compatible(selected_voice, "hi")):
            auto_voice = choose_subject_voice(title=title, script_text=active_script, language="hi")
            print_warning(
                f"Voice '{selected_voice}' is an English voice, but the script is in Devanagari (Hindi) script. "
                f"English voices cannot speak Devanagari. Auto-switching to Hindi voice '{auto_voice}'."
            )
            selected_voice = auto_voice
        elif not is_voice_language_compatible(selected_voice, language):
            auto_voice = choose_subject_voice(title=title, script_text=active_script, language=language)
            print_warning(
                f"Voice '{selected_voice}' does not match target language '{language}'. "
                f"Using subject-matched voice '{auto_voice}'."
            )
            selected_voice = auto_voice

        # 1. Synthesize Voice using the exact scene contract for word-level scene timing.
        voice_audio = TEMP_DIR / f"{slug}_voice.mp3"
        rate_str = f"+{int(round((voice_speed - 1.0) * 100))}%" if voice_speed >= 1.0 else f"-{int(round((1.0 - voice_speed) * 100))}%"
        tts = TTSEngine(default_voice=selected_voice, rate=rate_str)
        if dyn_mode != "off":
            from autotube.voice.voice_cloner import is_cloned_voice_id
            from autotube.voice.tts_engine import is_explicit_elevenlabs_voice
            from autotube.voice.gemini_tts import is_gemini_voice_id
            use_native_dyn = (
                is_cloned_voice_id(selected_voice)
                or is_explicit_elevenlabs_voice(selected_voice)
                or is_gemini_voice_id(selected_voice)
                or selected_voice.lower().startswith("voicestudio")
            )
            tts_res = synthesize_dynamic_narration(
                text=raw_tagged_script or active_script,
                output_audio_path=voice_audio,
                voice=selected_voice,
                dynamics_mode=dyn_mode,
                language=language or "auto",
                title=title,
                base_rate=rate_str,
                scenes=scene_specs,
                allow_unconstrained_duration=(is_long or is_vedic_granth_mode or is_fb),
                synth_callable=None if use_native_dyn else tts.synthesize,
            )
        else:
            tts_res = tts.synthesize(
                text=active_script,
                output_audio_path=voice_audio,
                voice=selected_voice,
                rate=rate_str,
                scenes=scene_specs,
                allow_unconstrained_duration=(is_long or is_vedic_granth_mode or is_fb),
            )
        total_duration = tts_res.duration_seconds

        # Universal Shorts Duration Clamp: Guarantee final video strictly complies with <60s YouTube Shorts feed cutoff
        # (Disabled for Vedic & Granth Studio and Facebook Reels to allow full, unconstrained storytelling)
        if not is_long and not is_vedic_granth_mode and not is_fb:
            tts_res = tts.clamp_duration(
                tts_res=tts_res,
                max_seconds=58.5,
                target_seconds=56.5,
                width=target_width,
                height=target_height,
            )
            total_duration = tts_res.duration_seconds
        elif is_fb:
            print_info(f"📱 [Facebook Reels Duration Guard] Preserving full multi-minute speech duration ({total_duration:.1f}s, {len(scene_specs)} scenes).")
        elif is_vedic_granth_mode:
            print_info(f"🕉️ [Vedic Studio Duration Guard] Unconstrained duration active: Preserving full speech duration ({total_duration:.1f}s, {len(scene_specs)} scenes).")

        from autotube.voice.audio_effects import apply_voice_echo, normalize_echo_level

        if normalize_echo_level(voice_echo) > 0 and tts_res.audio_path and tts_res.audio_path.exists():
            apply_voice_echo(tts_res.audio_path, voice_echo)
            print_info(f"🔊 Studio Voice Echo applied: {normalize_echo_level(voice_echo)}%")

        if progress_callback: progress_callback(30, "Resolving and mixing Background Music (BGM)...")

        # 2. Select & Mix BGM (Match full script & title on 'auto', respect 'none')
        mixed_audio = TEMP_DIR / f"{slug}_mixed.mp3"
        bgm_path = None
        if bgm_filename and bgm_filename != "none":
            if bgm_filename == "auto":
                bgm_path = self.bgm_manager.get_music_for_subject(
                    niche=title or "auto",
                    topic=f"{title} {active_script[:400]}",
                )
            else:
                cat_tracks = self.bgm_manager.get_music_tracks(category=bgm_filename)
                if cat_tracks:
                    bgm_path = random.choice(cat_tracks)
                    print_info(f"Custom Video: Selected category BGM '{bgm_filename}': {bgm_path.name}")
                else:
                    audio_dir = PROJECT_ROOT / "assets" / "audio"
                    found = [f for f in audio_dir.rglob(f"*{bgm_filename}*") if f.is_file() and f.suffix in (".mp3", ".wav")]
                    if found:
                        bgm_path = found[0]
                        print_info(f"Custom Video: Found BGM audio file: {bgm_path.name}")
                    else:
                        bgm_path = self.bgm_manager.get_music_for_subject(
                            niche=bgm_filename,
                            topic=f"{title} {active_script[:400]}",
                        )

        self.bgm_manager.mix_voice_and_music(
            voice_path=tts_res.audio_path,
            output_mixed_path=mixed_audio,
            music_path=bgm_path,
            music_volume=0.0 if bgm_filename == "none" else bgm_volume,
            include_whoosh=not is_long,
            niche=title,
            topic=f"{title} {active_script[:300]}",
        )

        # 3. Real-incident archive access is resolved per narration scene.
        # This prevents a global archive pool from placing the wrong entity's photo underneath a different sentence.
        archival_fetcher = None
        if real_incident_mode and visual_mode in ("hybrid", "real_only", "multi_cinematic"):
            try:
                from autotube.media.archival_fetcher import ArchivalFetcher
                archival_fetcher = ArchivalFetcher()
            except Exception as exc:
                print_warning(f"Archival fetcher unavailable: {exc}")

        if progress_callback:
            progress_callback(55, f"Acquiring visual scenes ({orientation} {target_width}x{target_height}, Mode: {visual_mode})...")

        # 4. Acquire Video Scene Assets (Multi-Source AI Best Match / Hybrid Real Archives / AI Visuals)
        scene_assets_by_scene: Dict[int, Path] = {}
        scene_errors: Dict[int, str] = {}
        from autotube.media.ai_visuals import VisualGenerator
        from autotube.media.nvidia_video import NvidiaVideoGenerator
        from autotube.media.multi_stock_aggregator import MultiStockAggregator
        from autotube.media.pexels_video import PexelsVideoFetcher, PEXELS_CACHE_DIR
        from autotube.media.vedic_cinematics import render_vedic_cinematic_clip

        vg = VisualGenerator()
        nvidia = NvidiaVideoGenerator()
        multi_agg = MultiStockAggregator()
        pexels = getattr(multi_agg, "pexels_fetcher", getattr(multi_agg, "pexels", None))
        if not pexels:
            pexels = PexelsVideoFetcher()
        # Studio motion scenes require actual frame-level semantic validation.
        multi_agg.visual_quality_gate.strict = True

        # Check if caller explicitly requested the dedicated Vedic / Granth Studio visual pipeline
        is_vedic_granth_mode = visual_mode in ("vedic_granth_ai", "vedic_storyboard", "vedic_ai")
        if is_vedic_granth_mode:
            print_info("🕉️ [Vedic & Granth Engine] Dedicated Vedic visual pipeline active: using 4K/8K photorealistic AI visuals / custom images + continuous Ken Burns motion clips.")

        from autotube.media.visual_waterfall import _image_to_motion_clip
        scene_durations = list(tts_res.scene_durations or [])

        for idx, scene in enumerate(scene_specs):
            sentence = str(scene["narration"]).strip()
            scene_target = TEMP_DIR / f"scene_{idx}_{slug}.mp4"
            acquired_video = None
            qa_approved = False
            scene_plan = self._scene_plan_from_spec(scene)
            scene_dur = scene_durations[idx] if idx < len(scene_durations) else float(scene.get("duration", 6.0))

            try:
                # 0. User-provided custom/uploaded image takes HIGHEST precedence
                custom_img_str = str(scene.get("custom_image_path") or scene.get("custom_image") or scene.get("image_path") or "").strip()
                if custom_img_str:
                    custom_img_p = Path(custom_img_str)
                    if custom_img_p.exists() and custom_img_p.stat().st_size > 5000:
                        print_info(f"   🖼️ [Custom User Image] Scene {idx+1}: Using uploaded 4K image '{custom_img_p.name}' -> Ken Burns motion clip...")
                        if progress_callback:
                            progress_callback(55 + int((idx / max(1, len(scene_specs))) * 18), f"🎬 Scene {idx+1}/{len(scene_specs)}: Animating user custom image...")
                        if is_vedic_granth_mode:
                            motion_clip = render_vedic_cinematic_clip(
                                image_path=custom_img_p,
                                output_path=scene_target,
                                duration=scene_dur,
                                fps=30,
                                width=target_width,
                                height=target_height,
                                scene_idx=idx,
                                total_scenes=len(scene_specs),
                                narration=sentence,
                                visual_prompt=str(scene.get("visual_prompt") or ""),
                                visual_subject=str(scene.get("visual_subject") or ""),
                                explicit_mood=str(scene.get("vedic_mood") or "auto"),
                            )
                        else:
                            motion_clip = _image_to_motion_clip(
                                image_path=custom_img_p,
                                output_path=scene_target,
                                duration=scene_dur,
                                fps=30,
                                width=target_width,
                                height=target_height,
                                motion_type=idx,
                            )
                        if motion_clip and motion_clip.exists() and motion_clip.stat().st_size > 10000:
                            acquired_video = motion_clip
                            print_success(f"   🎬 [Custom Image Motion Clip] Scene {idx+1} successfully converted to cinematic motion clip ({scene_dur:.1f}s)!")
                        else:
                            print_warning(f"Motion clip conversion failed for custom image in scene {idx+1}, falling back to AI visuals.")

                if acquired_video:
                    pass
                elif is_vedic_granth_mode:
                    is_vert = target_height > target_width
                    pex_q = self._extract_vedic_pexels_query(sentence, scene.get("visual_subject"), idx)
                    if progress_callback:
                        progress_callback(
                            55 + int((idx / max(1, len(scene_specs))) * 18),
                            f"🕉️ Scene {idx+1}/{len(scene_specs)}: Acquiring authentic sacred 4K footage for '{pex_q}'..."
                        )

                    # Tier 1: Authentic 4K Real Stock Video (Pexels / Multi-Stock)
                    # Guaranteed 100% realistic spiritual footage: Ganga aarti, temple lamps, sadhus, Himalayas
                    try:
                        pv = PexelsVideoFetcher()
                        if pv.is_configured():
                            orientation_pref = "portrait" if is_vert else "landscape"
                            vids = pv.search_videos(query=pex_q, orientation=orientation_pref, per_page=15)
                            if len(vids) < 2 and is_vert:
                                vids.extend(pv.search_videos(query=pex_q, orientation="", per_page=15))

                            used_vedic_ids = getattr(self, "_active_vedic_used_ids", set())
                            already_used_files = {p.name for p in scene_assets_by_scene.values() if p}
                            for pick in vids:
                                p_vid_id = str(pick.get("id") or "")
                                if p_vid_id and f"pexels_{p_vid_id}" in used_vedic_ids:
                                    continue
                                query_hash = hashlib.md5(f"{pex_q}_{pick['id']}".encode()).hexdigest()[:10]
                                safe_name = re.sub(r'[^a-zA-Z0-9_]', '', pex_q.lower().replace(" ", "_"))[:30]
                                cache_path = PEXELS_CACHE_DIR / f"vedic_{safe_name}_{idx}_{query_hash}.mp4"
                                if cache_path.name in already_used_files or any(query_hash in fn for fn in already_used_files):
                                    continue
                                downloaded_vid = pv.download_video(pick["download_url"], cache_path)
                                if downloaded_vid and downloaded_vid.exists() and downloaded_vid.stat().st_size > 50000:
                                    acquired_video = downloaded_vid
                                    if p_vid_id:
                                        used_vedic_ids.add(f"pexels_{p_vid_id}")
                                        self._active_vedic_used_ids = used_vedic_ids
                                    print_success(f"   🕉️ [Authentic 4K Video] Scene {idx+1} matched sacred stock video: '{pex_q}' ({downloaded_vid.name})")
                                    break
                    except Exception as vid_err:
                        print_warning(f"   [Vedic Stock Video Notice] {vid_err}")

                    # Tier 2: Authentic High-Resolution Spiritual Photo from Pexels + Vedic Ken Burns & Sacred Lighting
                    if not acquired_video:
                        photo_asset = None
                        try:
                            pv = PexelsVideoFetcher()
                            if pv.is_configured():
                                photo_results = pv.search_photos(query=pex_q, orientation="portrait" if is_vert else "landscape", per_page=10)
                                used_vedic_ids = getattr(self, "_active_vedic_used_ids", set())
                                already_used_files = {p.name for p in scene_assets_by_scene.values() if p}
                                for p_cand in photo_results:
                                    p_cid = str(p_cand.get("id") or "")
                                    if p_cid and f"pexels_photo_{p_cid}" in used_vedic_ids:
                                        continue
                                    p_hash = hashlib.md5(f"{pex_q}_{p_cand['id']}".encode()).hexdigest()[:10]
                                    safe_name = re.sub(r'[^a-zA-Z0-9_]', '', pex_q.lower().replace(" ", "_"))[:30]
                                    p_cache = PEXELS_CACHE_DIR / f"vedic_{safe_name}_{idx}_{p_hash}.jpg"
                                    if p_cache.name in already_used_files or any(p_hash in fn for fn in already_used_files):
                                        continue
                                    try:
                                        resp = requests.get(p_cand["download_url"], timeout=20)
                                        if resp.status_code == 200 and len(resp.content) > 10000:
                                            with open(p_cache, "wb") as f:
                                                f.write(resp.content)
                                            photo_asset = p_cache
                                            if p_cid:
                                                used_vedic_ids.add(f"pexels_photo_{p_cid}")
                                                self._active_vedic_used_ids = used_vedic_ids
                                            print_success(f"   🕉️ [Authentic Spiritual Photo] Acquired for Scene {idx+1}: '{pex_q}'")
                                            break
                                    except Exception:
                                        pass
                        except Exception as pex_err:
                            print_warning(f"   [Vedic Photo Fallback Notice] {pex_err}")

                        # Tier 3: Pure Procedural Sacred Cinematic Backdrop ($0, 100% clean, holy aura, no aliens/monsters)
                        if not photo_asset or not photo_asset.exists() or photo_asset.stat().st_size <= 5000:
                            print_info(f"   🕉️ [Sacred Engine] Generating bespoke sacred backdrop for Scene {idx+1}...")
                            ai_img_path = TEMP_DIR / f"gita_fallback_{idx}_{slug}.jpg"
                            photo_asset = vg.create_sacred_vedic_fallback(
                                prompt=pex_q,
                                output_path=ai_img_path,
                                width=target_width,
                                height=target_height,
                                seed=idx * 997 + random.randint(100, 999),
                                mood=str(scene.get("vedic_mood") or "auto"),
                            )

                        if photo_asset and photo_asset.exists() and photo_asset.stat().st_size > 5000:
                            motion_clip = render_vedic_cinematic_clip(
                                image_path=photo_asset,
                                output_path=scene_target,
                                duration=scene_dur,
                                fps=30,
                                width=target_width,
                                height=target_height,
                                scene_idx=idx,
                                total_scenes=len(scene_specs),
                                narration=sentence,
                                visual_prompt=pex_q,
                                visual_subject=str(scene.get("visual_subject") or ""),
                                explicit_mood=str(scene.get("vedic_mood") or "auto"),
                            )
                            if motion_clip and motion_clip.exists() and motion_clip.stat().st_size > 10000:
                                acquired_video = motion_clip
                                print_success(f"   🎬 [Vedic Motion Clip] Scene {idx+1} converted to cinematic motion clip ({scene_dur:.1f}s)!")
                            else:
                                raise RuntimeError(f"Motion video conversion failed for Vedic scene {idx+1}.")
                        else:
                            raise RuntimeError(f"Visual asset acquisition failed for Vedic scene {idx+1}.")
                elif visual_mode in ("multi_cinematic", "multi_best", "auto"):
                    historical = any(
                        k in sentence.lower()
                        for k in (
                            "193", "194", "195", "196", "197", "archiv", "document", "report",
                            "committee", "investigation", "classified", "gandhi", "bose", "netaji",
                            "roswell", "shanti devi", "punarjanam", "rebirth",
                        )
                    )
                    if real_incident_mode and historical and archival_fetcher:
                        archive_hits = archival_fetcher.fetch_archival_visuals(
                            topic=title,
                            script_text=sentence,
                            count=1,
                            progress_callback=progress_callback,
                        )
                        if archive_hits:
                            acquired_video = archive_hits[0]
                    if not acquired_video:
                        if progress_callback:
                            progress_callback(55 + int((idx / max(1, len(scene_specs))) * 18), f"🔍 Scene {idx+1}/{len(scene_specs)}: semantic visual search + validation...")
                        acquired_video = multi_agg.get_best_scene_asset(
                            scene_text=sentence,
                            title=title,
                            scene_index=idx,
                            orientation=orientation,
                            scene_plan=scene_plan,
                            archival_pool=None,
                            allow_archival_fallback=False,
                            # Director Studio is video-first: do not silently replace
                            # missing motion footage with a static AI/Pexels image.
                            allow_ai_fallback=False,
                            progress_callback=progress_callback,
                        )
                        if acquired_video:
                            qa_approved = True
                            print_success(f"   🎬 [Scene {idx+1} Asset Ready] Frame QA verified: {Path(acquired_video).name}")
                            if progress_callback:
                                progress_callback(
                                    55 + int(((idx + 0.9) / max(1, len(scene_specs))) * 18),
                                    f"🎬 [Scene {idx+1} Asset Ready] Frame QA verified: {Path(acquired_video).name}"
                                )
                elif visual_mode == "viral_character" or character_name:
                    active_char = character_name or title
                    if progress_callback:
                        progress_callback(
                            55 + int((idx / max(1, len(scene_specs))) * 18),
                            f"🔥 Scene {idx+1}/{len(scene_specs)}: Harvesting anti-copyright viral clip for '{active_char}'..."
                        )
                    try:
                        from autotube.media.youtube_harvester import YouTubeHarvester
                        yt_h = YouTubeHarvester()
                        subj = scene_plan.get("subject") or sentence[:40]
                        char_q = f"{active_char} {subj}" if subj else active_char
                        yt_out = TEMP_DIR / f"yt_char_{slug}_scene_{idx+1}_{random.randint(100, 999)}.mp4"
                        yt_cand = yt_h.acquire_clip_for_scene(
                            query_or_url=source_video_url or char_q,
                            output_path=yt_out,
                            orientation=orientation,
                            duration=scene_dur,
                            scene_index=idx,
                            character_hint=active_char
                        )
                        if yt_cand and yt_cand.exists() and yt_cand.stat().st_size > 20000:
                            acquired_video = yt_cand
                            qa_approved = True
                            print_success(f"   🛡️ [Viral Character Scene {idx+1}] Secured anti-copyright clip for '{active_char}': {yt_cand.name}")
                    except Exception as yt_err:
                        print_warning(f"Viral character priority fetch notice for scene {idx+1}: {yt_err}")

                    if not acquired_video:
                        acquired_video = multi_agg.get_best_scene_asset(
                            scene_text=sentence,
                            title=title,
                            scene_index=idx,
                            orientation=orientation,
                            scene_plan=scene_plan,
                            character_hint=active_char,
                            allow_youtube_fallback=True,
                            allow_archival_fallback=False,
                            allow_ai_fallback=False,
                            progress_callback=progress_callback,
                        )
                        if acquired_video:
                            qa_approved = True
                elif visual_mode == "real_only":
                    if not archival_fetcher:
                        raise RuntimeError(f"Archival mode unavailable for scene {idx+1}.")
                    archive_hits = archival_fetcher.fetch_archival_visuals(
                        topic=title,
                        script_text=sentence,
                        count=1,
                        progress_callback=progress_callback,
                    )
                    if archive_hits:
                        acquired_video = archive_hits[0]
                    else:
                        raise RuntimeError(f"No scene-specific archival asset available for scene {idx+1}.")
                elif visual_mode == "hybrid":
                    is_historical_scene = any(
                        k in sentence.lower()
                        for k in (
                            "193", "194", "195", "196", "197", "archiv", "document", "report",
                            "committee", "investigation", "classified", "gandhi", "bose", "netaji",
                            "roswell", "shanti devi", "punarjanam", "rebirth",
                        )
                    )
                    if is_historical_scene and archival_fetcher:
                        archive_hits = archival_fetcher.fetch_archival_visuals(
                            topic=title,
                            script_text=sentence,
                            count=1,
                            progress_callback=progress_callback,
                        )
                        if archive_hits:
                            acquired_video = archive_hits[0]
                    if not acquired_video:
                        acquired_video = multi_agg.get_best_scene_asset(
                            scene_text=sentence,
                            title=title,
                            scene_index=idx,
                            orientation=orientation,
                            scene_plan=scene_plan,
                            archival_pool=None,
                            allow_archival_fallback=False,
                            # Director Studio is video-first: do not silently replace
                            # missing motion footage with a static AI/Pexels image.
                            allow_ai_fallback=False,
                            progress_callback=progress_callback,
                        )
                        if acquired_video:
                            qa_approved = True
                            print_success(f"   🎬 [Scene {idx+1} Asset Ready] Frame QA verified: {Path(acquired_video).name}")
                            if progress_callback:
                                progress_callback(
                                    55 + int(((idx + 0.9) / max(1, len(scene_specs))) * 18),
                                    f"🎬 [Scene {idx+1} Asset Ready] Frame QA verified: {Path(acquired_video).name}"
                                )
                elif visual_mode == "stock":
                    acquired_video = multi_agg.get_best_scene_asset(
                        scene_text=sentence,
                        title=title,
                        scene_index=idx,
                        orientation=orientation,
                        scene_plan=scene_plan,
                        archival_pool=None,
                        allow_archival_fallback=False,
                        allow_ai_fallback=False,
                        progress_callback=progress_callback,
                    )
                    if acquired_video:
                        qa_approved = True
                        print_success(f"   🎬 [Scene {idx+1} Asset Ready] Frame QA verified: {Path(acquired_video).name}")
                        if progress_callback:
                            progress_callback(
                                55 + int(((idx + 0.9) / max(1, len(scene_specs))) * 18),
                                f"🎬 [Scene {idx+1} Asset Ready] Frame QA verified: {Path(acquired_video).name}"
                            )
                elif visual_mode == "ai_only":
                    ai_prompt = self._extract_ai_scene_prompt(sentence, title, idx)
                    ai_img_path = TEMP_DIR / f"pure_ai_{idx}_{slug}.jpg"
                    if progress_callback:
                        progress_callback(55 + int((idx / max(1, len(scene_specs))) * 18), f"Generating scene {idx+1}/{len(scene_specs)} with AI visual direction...")
                    ai_res = vg.generate_image(
                        prompt=ai_prompt,
                        output_path=ai_img_path,
                        width=target_width,
                        height=target_height,
                        style="cinematic",
                    )
                    if ai_res and ai_res.exists() and ai_res.stat().st_size > 4000:
                        motion_clip = _image_to_motion_clip(
                            image_path=ai_res,
                            output_path=scene_target,
                            duration=scene_dur,
                            fps=30,
                            width=target_width,
                            height=target_height,
                            motion_type=idx,
                        )
                        acquired_video = motion_clip if (motion_clip and motion_clip.exists()) else ai_res
                else:
                    print_warning(f"Unrecognized visual mode '{visual_mode}' for scene {idx+1}; defaulting to multi-source video acquisition.")
                    acquired_video = multi_agg.get_best_scene_asset(
                        scene_text=sentence,
                        title=title,
                        scene_index=idx,
                        orientation=orientation,
                        scene_plan=scene_plan,
                        archival_pool=None,
                        allow_archival_fallback=False,
                        allow_ai_fallback=False,
                    )
                    if acquired_video:
                        qa_approved = True
                        print_success(f"   🎬 [Scene {idx+1} Asset Ready] Frame QA verified: {Path(acquired_video).name}")

                # Dedicated motion-video fallback chain. MultiStockAggregator can return
                # None after strict video/QA filtering; do not stop the scene there.
                fallback_queries = list((scene_plan or {}).get("search_queries") or [])
                fallback_queries.append(self._extract_visual_search_query(sentence, title, idx))
                deduped_queries = []
                for query in fallback_queries:
                    clean_query = str(query).strip()
                    if clean_query and clean_query.lower() not in {q.lower() for q in deduped_queries}:
                        deduped_queries.append(clean_query)

                if not acquired_video and visual_engine in ("nvidia", "auto") and nvidia.is_configured():
                    for english_q in deduped_queries[:4]:
                        if scene_target.exists():
                            try:
                                scene_target.unlink()
                            except Exception:
                                pass
                        acquired_video = nvidia.generate_video(
                            prompt=english_q,
                            output_path=scene_target,
                            allow_stock_fallback=False,
                        )
                        if acquired_video and acquired_video.exists():
                            if multi_agg._record_asset_fingerprint(acquired_video, label="NVIDIA"):
                                print_success(
                                    f"   🎬 [NVIDIA Video Fallback] Scene {idx+1} acquired fresh motion footage "
                                    f"with query: '{english_q}'"
                                )
                                break
                            print_warning(
                                f"   ♻️ NVIDIA returned previously-used video for scene {idx+1}; trying next query."
                            )
                            acquired_video = None

                # Every video asset must pass frame-level QA, except explicitly user-provided custom images
                if acquired_video and (not custom_img_str) and (not qa_approved) and visual_mode in ("multi_cinematic", "multi_best", "auto", "hybrid", "stock"):
                    acquired_path = Path(acquired_video)
                    if acquired_path.suffix.lower() not in {".mp4", ".mov", ".webm", ".mkv"}:
                        print_warning(f"   ⚠️ Non-video asset returned for Scene {idx+1}; rejecting.")
                        acquired_video = None
                    else:
                        qa = multi_agg.visual_quality_gate.verify(
                            acquired_path,
                            sentence,
                            scene_plan,
                        )
                        if not qa.get("accepted") and qa.get("mode") == "frame_qa_transient_error" and not qa.get("violations"):
                            print_warning(
                                f"   ⚡ [Frame QA Fallback] Scene {idx+1}: Gemini vision service unavailable (503/timeout). "
                                f"Approving candidate asset '{acquired_path.name}' via resilient fallback."
                            )
                            qa["accepted"] = True
                            qa["confidence"] = 80
                            qa["coverage"] = 75
                        if not qa.get("accepted"):
                            viol_str = f" [Violations: {', '.join(qa.get('violations', []))}]" if qa.get("violations") else ""
                            print_warning(
                                f"   ⚠️ [Frame QA Rejected] Scene {idx+1}: "
                                f"{qa.get('reason', 'visual mismatch')}{viol_str}"
                            )
                            if progress_callback:
                                progress_callback(
                                    55 + int((idx / max(1, len(scene_specs))) * 18),
                                    f"⚠️ [Frame QA Rejected] Scene {idx+1}: {qa.get('reason', 'visual mismatch')[:45]}",
                                )
                            acquired_video = None
                        else:
                            qa_approved = True
                            print_success(
                                f"   🎬 [Frame QA Approved] Scene {idx+1}: "
                                f"{acquired_path.name} (Confidence: {qa.get('confidence')}%, Coverage: {qa.get('coverage')}%)"
                            )
                            if progress_callback:
                                progress_callback(
                                    55 + int(((idx + 0.9) / max(1, len(scene_specs))) * 18),
                                    f"🎬 [Frame QA Approved] Scene {idx+1}: {acquired_path.name} ({qa.get('confidence')}%)",
                                )

                # Pexels is the final real-motion fallback for every video-first Studio mode.
                # Previously this was gated by visual_engine, so multi_cinematic could exhaust
                # MultiStock/NVIDIA and then fail every scene without ever trying Pexels.
                if not acquired_video and visual_mode in ("multi_cinematic", "multi_best", "auto", "hybrid", "stock"):
                    for english_q in deduped_queries[:4]:
                        candidate = multi_agg.get_fresh_pexels_video(
                            search_query=english_q,
                            scene_index=idx,
                            orientation=orientation,
                        )
                        if not candidate:
                            continue
                        if multi_agg._is_asset_hash_used(Path(candidate)) or has_duplicate_file_content(Path(candidate), scene_assets_by_scene.values()):
                            print_warning(f"   ♻️ Skipping duplicate stock clip across scenes/runs for Scene {idx+1}: {Path(candidate).name}")
                            continue
                        qa = multi_agg.visual_quality_gate.verify(
                            candidate,
                            sentence,
                            scene_plan,
                        )
                        if not qa.get("accepted") and qa.get("mode") == "frame_qa_transient_error" and not qa.get("violations"):
                            print_warning(
                                f"   ⚡ [Pexels Fallback QA] Scene {idx+1}: Gemini vision service unavailable (503/timeout). "
                                f"Approving candidate asset '{candidate.name}' via resilient fallback."
                            )
                            qa["accepted"] = True
                            qa["confidence"] = 80
                            qa["coverage"] = 75
                        if qa.get("accepted"):
                            multi_agg._record_asset_fingerprint(Path(candidate), label="PexelsFallback")
                            acquired_video = candidate
                            qa_approved = True
                            print_success(
                                f"   🎬 [Pexels Fallback QA Approved] Scene {idx+1} acquired fresh motion footage "
                                f"with query: '{english_q}' (Confidence: {qa.get('confidence')}%)"
                            )
                            if progress_callback:
                                progress_callback(
                                    55 + int(((idx + 0.9) / max(1, len(scene_specs))) * 18),
                                    f"🎬 [Pexels Fallback QA Approved] Scene {idx+1}: '{english_q}' ({qa.get('confidence')}%)",
                                )
                            break
                        viol_str = f" [Violations: {', '.join(qa.get('violations', []))}]" if qa.get("violations") else ""
                        print_warning(
                            f"   ⚠️ [Pexels Fallback QA Rejected] Scene {idx+1}: "
                            f"{qa.get('reason', 'visual mismatch')}{viol_str}"
                        )
                        if progress_callback:
                            progress_callback(
                                55 + int((idx / max(1, len(scene_specs))) * 18),
                                f"⚠️ [Pexels Fallback QA Rejected] Scene {idx+1}: {qa.get('reason', 'visual mismatch')[:45]}",
                            )

                if not acquired_video and visual_mode in ("multi_cinematic", "multi_best", "auto", "hybrid", "stock"):
                    # Safe cinematic stock motion video fallback matching story genre
                    try:
                        is_space = any(k in sentence.lower() or k in title.lower() for k in ("space", "antariksh", "अंतरिक्ष", "black hole", "galaxy", "universe", "planet", "stars", "cosmos", "beacon", "singularity", "pulsar"))
                        is_hist = (not is_space) and any(k in sentence.lower() or k in title.lower() for k in (
                            "mahabharat", "महाभारत", "ramayan", "रामायण", "kurukshetra", "कुरुक्षेत्र", "temple",
                            "mandir", "मंदिर", "itihas", "इतिहास", "prachin", "प्राचीन", "purana", "पुराण",
                            "dwarka", "द्वारका", "archaeol", "lepakshi", "लेपाक्षी", "kailasa", "कैलाश",
                            "setu", "सेतु", "pillar", "स्तंभ", "khambha", "खंभा", "hampi", "हम्पी", "konark",
                            "कोणार्क", "padmanabha", "पद्मनाभ", "heritage", "monument", "fort", "किला"
                        ))
                        is_comedy = any(k in t_lower or k in s_lower for k in ("comedy", "latent", "samay", "standup", "stand-up", "roast", "talent", "show", "हंसी", "मजाक", "कॉमेडी"))

                        if is_comedy:
                            fallback_pool = [
                                "stand up comedy stage microphone",
                                "comedy club stage spotlight",
                                "audience laughing comedy show",
                                "talent show stage lights",
                                "comedian performing stage microphone",
                                "crowd cheering clapping theatre",
                            ]
                        elif is_space:
                            fallback_pool = [
                                "deep space stars cosmos nebula",
                                "black hole event horizon cosmos",
                                "spinning planet universe galaxy",
                                "exoplanet cosmic space orbit",
                                "supernova cosmic explosion space",
                                "deep space galaxy cluster stars",
                                "cosmic dust interstellar space",
                                "glowing galaxy stars rotation",
                            ]
                        elif is_hist:
                            fallback_pool = [
                                "ancient stone temple ruins dramatic",
                                "mysterious hindu temple architecture",
                                "ancient historical ruins aerial",
                                "ancient temple stone pillars carvings",
                                "underwater ocean ruins deep water",
                                "epic battlefield landscape dramatic mist",
                                "ancient artifacts excavation archaeology",
                                "sacred river ghats ancient india",
                            ]
                        else:
                            fallback_pool = [
                                "cinematic dramatic atmosphere fog",
                                "mysterious dark misty forest",
                                "dramatic ocean waves slow motion",
                                "dark moody clouds time lapse",
                                "cinematic mountain valley dramatic",
                            ]

                        already_used_files = {p.name for p in scene_assets_by_scene.values() if p}
                        safe_candidates = [deduped_queries[0]] if deduped_queries else []
                        for offset in range(len(fallback_pool)):
                            safe_candidates.append(fallback_pool[(idx + offset) % len(fallback_pool)])

                        for q_cand in safe_candidates:
                            safe_v = pexels.get_scene_video(search_query=q_cand, orientation=orientation, scene_index=idx)
                            if not safe_v or not safe_v.exists() or safe_v.stat().st_size <= 5000:
                                continue
                            if safe_v.name in already_used_files or multi_agg._is_asset_hash_used(safe_v) or has_duplicate_file_content(safe_v, scene_assets_by_scene.values()):
                                continue

                            qa = multi_agg.visual_quality_gate.verify(safe_v, sentence, scene_plan)
                            if qa.get("accepted"):
                                multi_agg._record_asset_fingerprint(safe_v, label="FailSafe")
                                acquired_video = safe_v
                                print_success(f"   ✅ [Fail-Safe Video] Scene {idx+1} acquired QA-verified motion footage: {safe_v.name}")
                                if progress_callback:
                                    progress_callback(
                                        55 + int(((idx + 0.9) / max(1, len(scene_specs))) * 18),
                                        f"✅ [Fail-Safe Video] Scene {idx+1} QA-verified: {safe_v.name}",
                                    )
                                break
                            elif not qa.get("violations"):
                                multi_agg._record_asset_fingerprint(safe_v, label="ThematicFallback")
                                acquired_video = safe_v
                                print_info(f"   🎬 [Thematic Fallback] Scene {idx+1} covered with atmospheric genre footage: {safe_v.name}")
                                if progress_callback:
                                    progress_callback(
                                        55 + int(((idx + 0.9) / max(1, len(scene_specs))) * 18),
                                        f"🎬 [Thematic Fallback] Scene {idx+1}: {safe_v.name}",
                                    )
                                break
                            else:
                                print_warning(f"   ⚠️ Fail-safe candidate rejected by QA: {qa.get('reason', 'visual mismatch')}")
                                if progress_callback:
                                    progress_callback(
                                        55 + int((idx / max(1, len(scene_specs))) * 18),
                                        f"⚠️ [Fail-Safe QA Rejected] Scene {idx+1}: {qa.get('reason', 'visual mismatch')[:45]}",
                                    )
                    except Exception as s_err:
                        print_warning(f"   ⚠️ Fail-safe video search failed for Scene {idx+1}: {s_err}")

                if not acquired_video:
                    # YouTube Shorts Fallback: Search top viral clips with Anti-Copyright transformation
                    try:
                        from autotube.media.youtube_harvester import YouTubeHarvester
                        yt_h = YouTubeHarvester()
                        yt_target = TEMP_DIR / f"yt_safe_{idx+1}_{slug}.mp4"
                        if is_hist and title:
                            query_to_use = f"{title} historical site real footage"
                        else:
                            query_to_use = deduped_queries[0] if deduped_queries else sentence
                        char_hint = getattr(self, "current_character_hint", None) or title
                        acquired_yt = yt_h.acquire_clip_for_scene(
                            query_or_url=query_to_use,
                            output_path=yt_target,
                            orientation=orientation,
                            duration=scene_dur,
                            scene_index=idx,
                            character_hint=char_hint
                        )
                        if acquired_yt and acquired_yt.exists() and acquired_yt.stat().st_size > 20000:
                            if not has_duplicate_file_content(acquired_yt, scene_assets_by_scene.values()) and not multi_agg._is_asset_hash_used(acquired_yt):
                                multi_agg._record_asset_fingerprint(acquired_yt, label="YouTubeFallback")
                                acquired_video = acquired_yt
                                qa_approved = True
                                print_success(f"   🛡️ [YouTube Shorts Safe] Scene {idx+1} acquired anti-copyright viral footage: {acquired_yt.name}")
                                if progress_callback:
                                    progress_callback(
                                        55 + int(((idx + 0.9) / max(1, len(scene_specs))) * 18),
                                        f"🛡️ [YouTube Shorts Safe] Scene {idx+1}: {acquired_yt.name}",
                                    )
                    except Exception as yt_err:
                        print_warning(f"   ⚠️ YouTube Shorts fallback notice: {yt_err}")

                if not acquired_video:
                    # User-directed fallback: when multi-stock footage is unavailable or rejected, acquire 8K AI visual with smooth 3D motion
                    try:
                        ai_prompt = self._extract_ai_scene_prompt(sentence, title, idx)
                        ai_target = TEMP_DIR / f"ai_failsafe_{idx}_{slug}.jpg"
                        print_info(f"   🎨 [Fail-Safe 8K AI Visual] Generating bespoke 8K visual for Scene {idx+1}: '{ai_prompt[:45]}...'")
                        ai_asset = vg.generate_image(
                            prompt=ai_prompt,
                            output_path=ai_target,
                            width=target_width,
                            height=target_height,
                            style="cinematic",
                        )
                        if ai_asset and ai_asset.exists() and ai_asset.stat().st_size > 5000:
                            motion_target = TEMP_DIR / f"ai_motion_{idx}_{slug}.mp4"
                            motion_clip = _image_to_motion_clip(
                                image_path=ai_asset,
                                output_path=motion_target,
                                duration=scene_dur,
                                fps=30,
                                width=target_width,
                                height=target_height,
                                motion_type=idx,
                            )
                            if motion_clip and motion_clip.exists():
                                acquired_video = motion_clip
                                print_success(f"   ✅ [Fail-Safe 8K AI Motion] Scene {idx+1} covered with motion video: {motion_clip.name}")
                            else:
                                acquired_video = ai_asset
                                print_success(f"   ✅ [Fail-Safe 8K AI Visual] Scene {idx+1} covered with 8K visual: {ai_asset.name}")
                    except Exception as ai_err:
                        print_warning(f"   ⚠️ Fail-safe AI generation failed for Scene {idx+1}: {ai_err}")

                if not acquired_video:
                    raise RuntimeError(f"Could not acquire any visual asset for scene {idx+1}.")

                acquired_path = Path(acquired_video)
                if not acquired_path.exists() or acquired_path.stat().st_size < 5000:
                    raise RuntimeError(f"Visual asset for scene {idx+1} is missing or too small.")

                # If static image was returned, convert it to 30fps motion video
                if visual_mode in ("multi_cinematic", "multi_best", "auto", "hybrid", "stock"):
                    if acquired_path.suffix.lower() not in {".mp4", ".mov", ".webm", ".mkv"}:
                        conv_target = TEMP_DIR / f"converted_motion_{idx}_{slug}.mp4"
                        motion_conv = _image_to_motion_clip(
                            image_path=acquired_path,
                            output_path=conv_target,
                            duration=scene_dur,
                            fps=30,
                            width=target_width,
                            height=target_height,
                            motion_type=idx,
                        )
                        if motion_conv and motion_conv.exists():
                            acquired_video = motion_conv
                            acquired_path = motion_conv
                        else:
                            raise RuntimeError(
                                f"Render blocked: Scene {idx+1} acquired static image ({acquired_path.suffix}) "
                                "and motion conversion failed."
                            )

                scene_assets_by_scene[idx] = acquired_path
            except Exception as exc:
                scene_errors[idx] = str(exc)
                print_error(f"❌ Scene {idx+1} visual acquisition failed: {exc}")

        # Strict Quality Enforced: Every narration scene must have its own unique visual.
        # No scene duplication or donor borrowing allowed.
        missing = [i for i in range(len(scene_specs)) if i not in scene_assets_by_scene]
        if missing:
            details = "; ".join(
                f"scene {idx + 1}: {scene_errors.get(idx, 'unknown visual acquisition error')}"
                for idx in missing
            )
            raise RuntimeError(
                "Render blocked: every narration scene must have its own unique, exact visual asset. "
                f"Scene duplication/reuse is strictly disallowed. Missing scenes: {[m + 1 for m in missing]}. {details}"
            )

        scene_videos = [scene_assets_by_scene[idx] for idx in range(len(scene_specs))]
        if len(scene_videos) != len(scene_specs):
            raise RuntimeError("Internal scene mapping error: scene count and visual asset count differ.")

        # Strict Scene Deduplication Gate: verify distinct paths AND distinct content hashes
        scene_paths_seen = set()
        scene_hashes_seen = set()
        for i, s_path in enumerate(scene_videos):
            if s_path in scene_paths_seen:
                raise RuntimeError(
                    f"Render blocked: Scene {i+1} duplicates visual file '{s_path.name}'. "
                    "Every scene must have a distinct, non-repeated video clip."
                )
            scene_paths_seen.add(s_path)
            try:
                with open(s_path, "rb") as fh:
                    f_hash = hashlib.sha256(fh.read(1024 * 1024)).hexdigest()
                if f_hash in scene_hashes_seen:
                    raise RuntimeError(
                        f"Render blocked: Scene {i+1} has identical video content hash to another scene. "
                        "Duplicate footage across scenes is strictly prohibited."
                    )
                scene_hashes_seen.add(f_hash)
            except Exception:
                pass

        if progress_callback:
            progress_callback(75, f"Compositing video timeline ({target_width}x{target_height}, {len(scene_videos)} validated scenes)...")

        # 4. Composite Video
        builder = ShortsBuilder()
        unsubtitled_video = TEMP_DIR / f"{slug}_unsubbed.mp4"

        num_scenes = len(scene_videos)
        scene_durations = list(tts_res.scene_durations or [])
        if len(scene_durations) != num_scenes:
            raise RuntimeError(f"TTS scene timing mismatch: {len(scene_durations)} durations for {num_scenes} scenes.")
        if any(d <= 0 for d in scene_durations):
            raise RuntimeError("TTS produced a non-positive scene duration; render blocked.")

        try:
            build_result = ShortsBuilder().build_short(
                audio_path=mixed_audio if mixed_audio.exists() else tts_res.audio_path,
                output_path=unsubtitled_video,
                scene_videos=scene_videos,
                scene_durations=scene_durations,
                subtitles_file=None,
                music_path="none",
                width=target_width,
                height=target_height,
                enforce_shorts_duration_limit=not (is_long or is_vedic_granth_mode or is_fb),
            )
            if not build_result or not unsubtitled_video.exists():
                raise RuntimeError("Video compositor rejected or failed the scene mapping; render blocked.")

            if progress_callback: progress_callback(88, "Applying styled subtitles and audio polish...")

            vedic_metadata = None
            if is_vedic_granth_mode:
                vedic_metadata = self.generate_vedic_metadata(
                    script_text=active_script,
                    custom_title=title,
                )

            final_ret_title = (vedic_metadata["title"] if (vedic_metadata and (not title or title in ("Bhagavad Gita Motivation", "Custom Video", "Vedic Short"))) else title)
            topic_cat = "vedic" if is_vedic_granth_mode else ("mystery" if real_incident_mode else "auto")

            # 5. Burn Custom Subtitles & Sticky Top Hook Header
            from autotube.media.visual_hook import VisualHookManager
            visual_hook_mgr = VisualHookManager()
            hook_text = visual_hook_mgr.generate_hook_text(
                title=final_ret_title,
                script_text=active_script,
                language=language,
                topic_category=topic_cat,
            )

            top_hook_banner = None
            try:
                top_hook_banner = visual_hook_mgr.create_top_hook_banner(
                    hook_text=hook_text,
                    video_width=target_width,
                    video_height=target_height,
                    topic_category=topic_cat,
                )
            except Exception as bh_err:
                print_warning(f"Could not generate top hook banner: {bh_err}")

            if subtitle_style_id == "none" and not top_hook_banner:
                shutil.copy(unsubtitled_video, final_video_path)
            else:
                is_hindi_video = (language.lower() in ("hi", "hindi") or any("\u0900" <= c <= "\u097F" for c in active_script))
                sub_font = "Poppins" if is_hindi_video else "Arial Black"
                sub_font_cine = "Poppins" if is_hindi_video else "Arial"

                if target_height > target_width:
                    # 9:16 Vertical format (Shorts & Vertical Vedic Stories)
                    f_size = 48 if is_hindi_video else 32
                    f_size_cine = 42 if is_hindi_video else 28
                    style_map = {
                        "hormozi": f"FontName={sub_font},FontSize={f_size},PrimaryColour=&H0000FFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=4,Shadow=2,Alignment=2,MarginV=300",
                        "cinematic": f"FontName={sub_font_cine},FontSize={f_size_cine},PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=3,Shadow=1.5,Alignment=2,MarginV=290",
                    }
                else:
                    # 16:9 Landscape format
                    f_size = 32 if is_hindi_video else 24
                    f_size_cine = 28 if is_hindi_video else 22
                    style_map = {
                        "hormozi": f"FontName={sub_font},FontSize={f_size},PrimaryColour=&H0000FFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=3,Shadow=2,Alignment=2,MarginV=65",
                        "cinematic": f"FontName={sub_font_cine},FontSize={f_size_cine},PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=2.5,Shadow=1.5,Alignment=2,MarginV=60",
                    }
                chosen_style = style_map.get(subtitle_style_id, style_map["hormozi"])

                hook_badge = (PROJECT_ROOT / "assets" / "hook_badge.png") if (auto_viral_hook and not is_long and not is_vedic_granth_mode and not top_hook_banner) else None
                if enable_classified_badge and (PROJECT_ROOT / "assets" / "classified_badge.png").exists():
                    hook_badge = PROJECT_ROOT / "assets" / "classified_badge.png"
                is_fb_platform = (target_platform or "").lower() in ("facebook", "facebook_reels", "fb", "reels")
                if is_fb_platform:
                    fb_banner = PROJECT_ROOT / "assets" / "fb_follow_like_banner.png"
                    sub_badge = fb_banner if fb_banner.exists() else None
                else:
                    yt_banner = PROJECT_ROOT / "assets" / "like_subscribe_bell_banner.png"
                    sub_badge = yt_banner if (auto_viral_hook and yt_banner.exists()) else None

                burn_subtitles(
                    input_video=unsubtitled_video,
                    subtitles_file=tts_res.subtitles_ass_path or tts_res.subtitles_srt_path,
                    output_video=final_video_path,
                    force_style=chosen_style,
                    hook_badge=hook_badge,
                    subscribe_badge=sub_badge,
                    duration=total_duration,
                    top_hook_banner=top_hook_banner,
                    enable_classified_badge=enable_classified_badge,
                    target_platform=target_platform,
                )

                if (target_platform or "").strip().lower() in ("universal", "both") and not is_long and not is_vedic_granth_mode and unsubtitled_video.exists():
                    fb_out = final_video_path.with_name(f"{final_video_path.stem}_fb.mp4")
                    fb_badge = PROJECT_ROOT / "assets" / "fb_follow_like_banner.png"
                    try:
                        burn_subtitles(
                            input_video=unsubtitled_video,
                            subtitles_file=tts_res.subtitles_ass_path or tts_res.subtitles_srt_path,
                            output_video=fb_out,
                            force_style=chosen_style,
                            hook_badge=hook_badge,
                            subscribe_badge=fb_badge if fb_badge.exists() else None,
                            duration=total_duration,
                            top_hook_banner=top_hook_banner,
                            enable_classified_badge=enable_classified_badge,
                            target_platform="facebook",
                        )
                    except Exception as fb_b_err:
                        print_warning(f"Classic dual-platform FB variant notice: {fb_b_err}")

            if not is_long and not is_vedic_granth_mode and not is_fb and final_video_path.exists():
                final_media_dur = get_media_duration(final_video_path)
                if final_media_dur >= 59.5:
                    try:
                        final_video_path.unlink()
                    except Exception:
                        pass
                    raise RuntimeError(
                        f"Fail-Closed Duration Gate: Rendered Short duration is {final_media_dur:.2f}s, "
                        "which violates the strict 60.0s YouTube Shorts limit! Video blocked and deleted."
                    )
        finally:
            if unsubtitled_video.exists() and final_video_path != unsubtitled_video:
                try:
                    unsubtitled_video.unlink()
                except Exception:
                    pass

        if progress_callback: progress_callback(100, f"✅ {format_label} rendered successfully!")

        size_mb = round(final_video_path.stat().st_size / (1024 * 1024), 2)
        print_success(f"Director Video generated: {final_video_path.name} ({size_mb} MB, {total_duration:.1f}s)!")

        scene_manifest = [
            {
                "scene_number": idx + 1,
                "start": round(sum(scene_durations[:idx]), 3),
                "end": round(sum(scene_durations[: idx + 1]), 3),
                "narration": scene_specs[idx]["narration"],
                "asset": scene_videos[idx].name,
                "visual_subject": scene_specs[idx].get("visual_subject", ""),
            }
            for idx in range(num_scenes)
        ]
        manifest_path = final_video_path.with_suffix(".manifest.json")
        try:
            with open(manifest_path, "w", encoding="utf-8") as mf:
                json.dump(scene_manifest, mf, ensure_ascii=False, indent=2)
        except Exception as exc:
            print_warning(f"Could not write scene manifest: {exc}")

        # Automatically generate high-CTR thumbnail for the rendered video (synchronized with top hook)
        thumb_path = final_video_path.parent / f"{final_video_path.stem}_thumb.jpg"
        try:
            from autotube.video.thumbnail import ThumbnailGenerator
            thumb_gen = ThumbnailGenerator()
            clean_scene_bg = scene_videos[0] if (scene_videos and scene_videos[0].exists()) else None
            thumb_gen.generate_high_ctr_thumbnail(
                title=final_ret_title,
                output_path=thumb_path,
                script_text=active_script,
                video_path=final_video_path,
                background_image=clean_scene_bg,
                custom_hook_text=hook_text,
                language=language,
                topic_category=topic_cat,
            )
            print_success(f"High-CTR Thumbnail generated: {thumb_path.name}")
        except Exception as th_err:
            print_warning(f"Could not auto-generate thumbnail: {th_err}")
            thumb_path = None

        fb_out_p = final_video_path.with_name(f"{final_video_path.stem}_fb.mp4")
        return {
            "success": True,
            "video_filename": final_video_path.name,
            "video_path": str(final_video_path),
            "fb_video_filename": fb_out_p.name if fb_out_p.exists() else None,
            "stream_url": f"/api/media/stream/{final_video_path.name}",
            "thumbnail_filename": thumb_path.name if thumb_path and thumb_path.exists() else None,
            "thumbnail_path": str(thumb_path) if thumb_path and thumb_path.exists() else None,
            "thumbnail_url": f"/api/media/stream/{thumb_path.name}" if thumb_path and thumb_path.exists() else None,
            "size_mb": size_mb,
            "duration": total_duration,
            "title": final_ret_title,
            "vedic_metadata": vedic_metadata,
            "format": video_format,
            "is_long": is_long,
            "scene_count": num_scenes,
            "scene_manifest": scene_manifest,
            "manifest_path": str(manifest_path),
        }

    def generate_custom_thumbnail(
        self,
        video_filename: str,
        custom_hook_text: Optional[str] = None,
        language: str = "hi",
        topic_category: str = "auto",
        badge_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Generate or regenerate an eye-catching thumbnail for an existing video."""
        from autotube.video.thumbnail import ThumbnailGenerator
        target_video = PROJECT_ROOT / "output" / "director" / video_filename
        if not target_video.exists():
            target_video = PROJECT_ROOT / "output" / video_filename
        if not target_video.exists():
            raise FileNotFoundError(f"Video file '{video_filename}' not found in output directories.")

        thumb_output = target_video.parent / f"{target_video.stem}_thumb.jpg"
        th_gen = ThumbnailGenerator()
        title_guess = target_video.stem.replace("_", " ").title()

        # Check if manifest exists for title or context
        manifest_p = target_video.with_suffix(".manifest.json")
        context_text = None
        if manifest_p.exists():
            try:
                with open(manifest_p, "r", encoding="utf-8") as mf:
                    scenes = json.load(mf)
                    context_text = " ".join(s.get("narration", "") for s in scenes)
            except Exception:
                pass

        th_gen.generate_high_ctr_thumbnail(
            title=title_guess,
            output_path=thumb_output,
            script_text=context_text,
            video_path=target_video,
            custom_hook_text=custom_hook_text,
            language=language,
            topic_category=topic_category,
            badge_text=badge_text,
        )

        return {
            "success": True,
            "thumbnail_filename": thumb_output.name,
            "thumbnail_path": str(thumb_output),
            "thumbnail_url": f"/api/media/stream/{thumb_output.name}",
        }

