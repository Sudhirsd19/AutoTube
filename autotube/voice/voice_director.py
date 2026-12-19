"""Subject-aware voice selection for AutoTube narration."""

import re

# Sacred-text and spiritual-motivation topics use a calmer, devotional narrator.
# These markers deliberately avoid the generic word "motivation", which is not
# sufficient evidence that a video is about a scripture.
SPIRITUAL_KEYS = (
    "bhagavad gita", "bhagwat gita", "gita", "geeta", "गीता", "श्रीमद्भगवद्गीता",
    "granth", "ग्रंथ", "scripture", "shloka", "shlok", "श्लोक",
    "upanishad", "उपनिषद", "chanakya niti", "चाणक्य नीति", "sanatan", "सनातन",
    "spiritual", "adhyatm", "आध्यात्म", "आध्यात्मिक", "vedas", "वेद",
    "karma yoga", "कर्मयोग", "nishkama karma", "निष्काम कर्म",
    "krishna", "कृष्ण", "arjuna", "अर्जुन",
)

DARK_MINDSET_KEYS = (
    "dark mindset", "dark psychology", "joker", "batman", "thomas shelby",
    "peaky blinders", "patrick bateman", "stoic", "sigma", "self respect",
    "self-respect", "silent power", "manipulation", "frame control",
    "cold truth", "discipline", "outrank", "outgrow", "loneliness", "guilt-trip",
)


SPACE_KEYS = (
    "black hole", "blackhole", "space", "antariksh", "brahmand", "galaxy",
    "universe", "cosmos", "planet", "solar system", "astronomy", "astronaut",
    "rocket", "moon", "mars", "sun", "nebula", "supernova", "gravity",
    "event horizon", "singularity", "spaghettification", "time dilation",
)
SCIENCE_KEYS = (
    "science", "scientific", "physics", "chemistry", "biology", "experiment",
    "quantum", "atom", "ai", "artificial intelligence", "technology",
    "machine learning", "robot", "brain", "neuron", "psychology",
)
HISTORY_KEYS = (
    "history", "historical", "ancient", "medieval", "empire", "war", "battle",
    "mahabharat", "ramayan", "mughal", "ashoka", "gandhi", "bose", "netaji",
    "independence", "archaeology", "temple", "civilization",
)
MYSTERY_KEYS = (
    "mystery", "mysterious", "unsolved", "secret", "hidden", "unknown",
    "paranormal", "ghost", "haunted", "conspiracy", "alien", "ufo",
    "bermuda", "roswell", "strange", "unexplained", "real incident",
    "true crime", "crime", "case",
)
EMOTIONAL_KEYS = (
    "emotional", "love", "heartbreaking", "survivor", "inspiring", "inspiration",
    "life story", "tragedy", "family", "childhood",
)
TECH_KEYS = (
    "coding", "software", "programming", "computer", "startup", "app",
    "database", "cloud", "cyber", "internet", "iphone", "android",
)
VIRAL_KEYS = (
    "facts", "fact", "did you know", "amazing", "mind blowing", "viral",
    "shorts", "quick facts", "top", "list",
)


VOICE_RULES: dict[str, dict[str, str]] = {
    "hi": {
        "spiritual": "Charon",
        "space": "Charon",
        "science": "Charon",
        "history": "Fenrir",
        "mystery": "Fenrir",
        "emotional": "Aoede",
        "technology": "Puck",
        "viral": "Puck",
        "default": "Charon",
    },
    "en": {
        "dark_mindset": "Algenib",
        "spiritual": "Charon",
        "space": "Charon",
        "science": "Puck",
        "history": "Fenrir",
        "mystery": "Fenrir",
        "emotional": "Aoede",
        "technology": "Puck",
        "viral": "Puck",
        "default": "Puck",
    },
}


def _has_any(text: str, keys: tuple[str, ...]) -> bool:
    """Match short ASCII abbreviations as whole words (e.g. AI, not the 'ai' in daily)."""
    lowered = text.lower()
    for key in keys:
        normalized = key.lower()
        if normalized.isascii() and normalized.isalpha() and len(normalized) <= 3:
            if re.search(rf"\b{re.escape(normalized)}\b", lowered):
                return True
        elif normalized in lowered:
            return True
    return False


def detect_language(text: str, requested: str = "hi") -> str:
    """Return hi/en using explicit request first, then script content."""
    req = (requested or "").lower().strip()
    if req in {"hi", "hindi", "hinglish", "hi-en"}:
        return "hi"
    if req in {"en", "english"}:
        return "en"
    devanagari = sum("\u0900" <= ch <= "\u097f" for ch in text)
    latin = sum(("a" <= ch.lower() <= "z") for ch in text)
    return "hi" if devanagari >= max(5, latin * 0.25) else "en"


def choose_subject_voice(title: str, script_text: str, language: str = "hi") -> str:
    """Select the best catalog voice for the topic while keeping gender consistent."""
    lang = detect_language(f"{title}\n{script_text}", language)
    text = f"{title} {script_text}".lower()

    if any(
        re.search(rf"\b{re.escape(key)}\b", text) if key.isascii() else key in text
        for key in SPIRITUAL_KEYS
    ):
        category = "spiritual"
    elif lang == "en" and _has_any(text, DARK_MINDSET_KEYS):
        category = "dark_mindset"
    elif _has_any(text, SPACE_KEYS):
        category = "space"
    elif _has_any(text, HISTORY_KEYS):
        category = "history"
    elif _has_any(text, MYSTERY_KEYS):
        category = "mystery"
    elif _has_any(text, TECH_KEYS):
        category = "technology"
    elif _has_any(text, SCIENCE_KEYS):
        category = "science"
    elif _has_any(text, EMOTIONAL_KEYS):
        category = "emotional"
    elif _has_any(text, VIRAL_KEYS):
        category = "viral"
    else:
        category = "default"

    return VOICE_RULES[lang][category]


def resolve_voice_for_content(
    configured_voice: str | None,
    title: str,
    script_text: str,
    language: str,
) -> str:
    """Resolve automatic or incompatible voices from the complete narration context."""
    requested = (configured_voice or "").strip()
    if requested.lower() in {"", "auto", "automatic", "smart", "default"}:
        return choose_subject_voice(title=title, script_text=script_text, language=language)
    if not is_voice_language_compatible(requested, language):
        return choose_subject_voice(title=title, script_text=script_text, language=language)
    return requested


def is_voice_language_compatible(voice_id: str, language: str) -> bool:
    """Check if voice ID is compatible with target language without spurious overrides."""
    key = (voice_id or "").lower().strip()
    lang = detect_language("", language)

    from autotube.voice.gemini_tts import is_gemini_voice_id
    from autotube.voice.tts_engine import is_explicit_elevenlabs_voice
    from autotube.voice.voice_cloner import is_cloned_voice_id

    # Cloned voices (Chatterbox EN/HI), ElevenLabs multilingual/v3, Gemini 3.1/3.8, & VoiceStudio support EN & HI
    if (
        is_cloned_voice_id(key)
        or is_explicit_elevenlabs_voice(key)
        or is_gemini_voice_id(key)
        or key in {"cosmochro_calm", "custom_audio"}
        or key.startswith(("gemini", "voicestudio", "openmontage"))
    ):
        return True

    from autotube.voice.voices import get_voice_profile
    profile = get_voice_profile(key)
    if profile:
        prof_lang = (profile.language or "").lower()
        if lang == "hi" and prof_lang in ("hindi", "hi"):
            return True
        if lang == "en" and prof_lang in ("english", "en"):
            return True

    if lang == "hi":
        return (
            key.startswith("hi_")
            or key.startswith("hi-")
            or "hindi" in key
            or key in {"madhur", "swara", "akashvani", "thanos"}
        )

    return (
        key.startswith("en_")
        or key.startswith("en-")
        or "english" in key
        or key in {"adam", "christopher", "guy", "aria", "andrew", "ryan", "en", "thanos"}
    )


def voice_family(voice_id: str) -> str:
    key = (voice_id or "").lower()
    if "female" in key or key in {"swara", "aria"}:
        return "female"
    return "male"
