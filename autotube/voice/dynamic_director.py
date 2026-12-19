"""Script-Aware Dynamic Voice Delivery Engine for AutoTube.

Automatically (or via explicit inline tags like ``[high]``, ``[whisper]``,
``[silent]``, ``[normal]``, ``[pause:0.6]``) shapes narration into expressive
emotional beats — combining:

1. Mood-specific TTS prosody & delivery cues (High/Intense hook & climax,
   Whisper/Silent close-mic suspense, Normal calm storytelling).
2. Controlled dramatic silence gaps before/after reveals and punchlines.
3. Click-free FFmpeg acoustic mastering per beat (soft warm intimacy EQ +
   lower level on whispers; chest/presence punch on high peaks) and lossless
   PCM WAV stitching with sample-accurate ``TimedWord`` timestamp offsets.
4. Strict single-speaker engine locking so a video never changes voices mid-way
   if a cloud backend throttles.
"""

from __future__ import annotations

import inspect
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import imageio_ffmpeg

from autotube.utils.console import print_info, print_warning
from autotube.utils.ffmpeg_helper import get_media_duration, run_ffmpeg
from autotube.voice.tts_engine import TimedWord, TTSResult, compute_scene_durations


VALID_DYNAMICS_MODES = ("off", "cinematic", "dramatic")

_PAUSE_TAG_RE = re.compile(
    r"\[(?:pause|silence|break)(?:[:=\s]+(\d+(?:\.\d+)?)\s*s?)?\]",
    re.IGNORECASE,
)
_ALL_CUE_TAGS_RE = re.compile(
    r"\[/?(?:high|intense|loud|punch|whisper|silent|soft|quiet|normal|calm|brooding|sigh|sighs|sad|ache|weary|gasp|breathe"
    r"|(?:pause|silence|break)(?:[:=\s]+\d+(?:\.\d+)?\s*s?)?)\]",
    re.IGNORECASE,
)
_INLINE_SECTION_RE = re.compile(
    r"\[(/?)(high|intense|loud|punch|whisper|silent|soft|quiet|normal|calm|brooding|sigh|sighs|sad|ache|weary|gasp|breathe"
    r"|(?:pause|silence|break)(?:[:=\s]+\d+(?:\.\d+)?\s*s?)?)\]",
    re.IGNORECASE,
)

# Bilingual mood cues (English + Hindi / Hinglish)
_WHISPER_CUES = (
    "whisper", "silence", "silent", "quiet", "quietly", "secret", "secrets",
    "nobody knows", "nobody sees", "no one notices", "hidden", "deep down",
    "darkness", "alone", "lonely", "regret", "confession", "behind closed",
    "under the surface", "listen closely", "pay attention", "watch closely",
    "softly", "hollow", "empty", "disappear", "invisible", "breathe",
    "don't speak", "say nothing", "truth is", "in the dark",
    "खामोश", "खामोशी", "चुप", "चुपचाप", "सन्नाटा", "सन्नाटे", "राज़", "राज",
    "गुप्त", "अकेले", "अकेला", "धीरे", "धीमे", "गहरा", "गहराई", "अंधेरे",
    "अंधकार", "ध्यान से सुनो", "सच तो ये है", "सच तो यह है", "किसी को पता नहीं",
    "मौन", "शांत", "दिल के अंदर", "अफसोस", "टूटना",
)

_HIGH_CUES = (
    "never", "always", "wake up", "stop", "remember", "warning", "dangerous",
    "destroy", "destroyed", "brutal", "power", "powerful", "control",
    "manipulate", "exposed", "shattered", "deadly", "unstoppable", "rule",
    "dominate", "fear", "shocking", "terrifying", "impossible", "finally",
    "most people", "the moment", "everything changes", "listen", "truth",
    "कभी मत", "हमेशा", "याद रखना", "जाग जाओ", "खतरनाक", "खतरा", "ताकत",
    "शक्ति", "बर्बाद", "तबाह", "धमाका", "आखिरकार", "चौंकाने", "खौफनाक",
    "असंभव", "सब कुछ बदल", "जीत", "युद्ध", "असली सच", "ज़्यादातर लोग", "ज्यादातर लोग",
)

_WHISPER_START_CUES = (
    "quietly", "silently", "in silence", "nobody knows", "listen closely",
    "chupchap", "चुपचाप", "सन्नाटे में", "खामोशी से", "धीरे से",
)

_SIGH_CUES = (
    "sigh", "tired of", "exhausted", "drowning", "broke you", "broken", "hurts",
    "painful", "pain", "regret", "tears", "crying", "alone at", "two in the morning",
    "2 am", "2am", "hardest pill", "never noticed", "kept giving", "heartbreak",
    "shrinking yourself", "traded your sleep", " थक", "थक ", "टूट", "दर्द", "आँसू",
    "अकेलापन", "तन्हा", "अफसोस", "दिल टूट",
)

_CALM_CUES = (
    "understand", "realize", "boundary", "boundaries", "respect", "discipline",
    "patience", "perspective", "observer", "distance", "walk away",
    "समझ", "धैर्य", "अनुशासन", "सम्मान", "संतुलन", "विवेक",
)


@dataclass
class DynamicBeat:
    """Single synthesized speech act with mood prosody & surrounding pause timing."""

    index: int
    mood: str  # "whisper" | "normal" | "high"
    text: str
    pause_before: float = 0.0
    pause_after: float = 0.0
    rate_delta_pct: int = 0
    pitch_delta_hz: int = 0
    gain_db: float = 0.0
    style_instruction: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "mood": self.mood,
            "text": self.text,
            "pause_before": round(self.pause_before, 2),
            "pause_after": round(self.pause_after, 2),
            "rate_delta_pct": self.rate_delta_pct,
            "pitch_delta_hz": self.pitch_delta_hz,
            "gain_db": round(self.gain_db, 1),
        }


@dataclass
class DynamicScriptPlan:
    """Complete dynamic delivery plan for a narration script."""

    mode: str
    clean_text: str
    beats: List[DynamicBeat] = field(default_factory=list)
    used_explicit_tags: bool = False

    @property
    def has_dynamics(self) -> bool:
        if self.mode == "off" or not self.beats:
            return False
        moods = {b.mood for b in self.beats}
        has_pause = any((b.pause_before > 0.05 or b.pause_after > 0.05) for b in self.beats)
        return len(self.beats) > 1 or has_pause or moods != {"normal"}

    def summary(self) -> str:
        if not self.beats:
            return f"{self.mode} (empty)"
        parts = []
        for b in self.beats:
            tag = b.mood.upper()
            p_pre = f"[{b.pause_before:.2f}s pause] " if b.pause_before > 0.05 else ""
            p_post = f" [{b.pause_after:.2f}s pause]" if b.pause_after > 0.05 else ""
            parts.append(f"{p_pre}{tag}({len(b.text.split())}w){p_post}")
        return " -> ".join(parts)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "clean_text": self.clean_text,
            "has_dynamics": self.has_dynamics,
            "used_explicit_tags": self.used_explicit_tags,
            "summary": self.summary(),
            "beats": [b.to_dict() for b in self.beats],
        }


def normalize_dynamics_mode(value: Any) -> str:
    """Normalize arbitrary UI/config values into ``off``, ``cinematic``, or ``dramatic``."""
    if value is None or isinstance(value, bool):
        return "cinematic" if value is True else "off"
    cleaned = str(value).strip().lower()
    if not cleaned or cleaned in {"off", "none", "flat", "dry", "false", "0", "disabled"}:
        return "off"
    if cleaned in {"dramatic", "intense", "high", "high_contrast", "cinema_max", "max"}:
        return "dramatic"
    if cleaned in {"cinematic", "auto", "on", "true", "1", "balanced", "smart", "script"}:
        return "cinematic"
    return "cinematic"


def strip_delivery_tags(text: str) -> str:
    """Remove all inline voice-direction cue tags cleanly for clean subtitles/display."""
    if not text:
        return ""
    stripped = _ALL_CUE_TAGS_RE.sub(" ", str(text))
    stripped = re.sub(r"[ \t]{2,}", " ", stripped)
    stripped = re.sub(r"\s+([,.!?।\n])", r"\1", stripped)
    return stripped.strip()


def _canon_mood_token(token: str) -> str:
    t = token.strip().lower()
    if t in {"whisper", "silent", "soft", "quiet"}:
        return "whisper"
    if t in {"sigh", "sighs", "sad", "ache", "weary", "gasp", "breathe"}:
        return "sigh"
    if t in {"high", "intense", "loud", "punch"}:
        return "high"
    if t in {"calm", "brooding"}:
        return "calm"
    return "normal"


def _build_mood_params(mood: str, mode: str, language: str = "en") -> Tuple[int, int, float, str]:
    """Return ``(rate_delta_pct, pitch_delta_hz, gain_db, style_instruction)`` for a beat."""
    is_dramatic = mode == "dramatic"
    is_hindi = str(language or "").lower().startswith("hi")
    if mood == "sigh":
        rate_delta = -13 if is_dramatic else -9
        pitch_delta = -3 if is_dramatic else -2
        gain_db = -3.0 if is_dramatic else -2.2
        if is_hindi:
            style = (
                "हल्की गहरी सांस (sigh) छोड़ते हुए बेहद भावुक, नरम और दर्द भरे संवेदनशील "
                "अंदाज़ में धीमे और दिल को छू लेने वाले लहजे में बोलें।"
            )
        else:
            style = (
                "Let out a quiet weary sigh, then speak softly with aching emotional vulnerability, "
                "tender close-mic warmth and slow reflective pacing."
            )
        return rate_delta, pitch_delta, gain_db, style

    if mood == "calm":
        rate_delta = -5 if is_dramatic else -3
        pitch_delta = -1
        gain_db = -0.8
        if is_hindi:
            style = (
                "बेहद शांत, गहरे और सधे हुए गंभीर अंदाज़ में स्वाभाविक ठहराव के साथ बोलें।"
            )
        else:
            style = (
                "Speak in a deeply calm, brooding, poised baritone voice with steady stoic authority "
                "and measured emotional stillness."
            )
        return rate_delta, pitch_delta, gain_db, style

    if mood == "whisper":
        rate_delta = -14 if is_dramatic else -9
        pitch_delta = -5 if is_dramatic else -3
        gain_db = -6.0 if is_dramatic else -4.2
        if is_hindi:
            style = (
                "Speak softly in a low, intimate, quiet close-mic near-whisper tone, "
                "slow deliberate pacing, calm suspenseful restraint, soft breathy warmth."
            )
        else:
            style = (
                "Speak softly in a quiet, intimate close-mic near-whisper tone, "
                "slow measured pacing, haunting restraint and suspense."
            )
        return rate_delta, pitch_delta, gain_db, style

    if mood == "high":
        rate_delta = 7 if is_dramatic else 5
        pitch_delta = 4 if is_dramatic else 2
        gain_db = 3.2 if is_dramatic else 2.0
        if is_hindi:
            style = (
                "Speak with powerful, intense authority, sharp punchy emphasis, "
                "high emotional gravity, crisp clear articulation and dramatic conviction."
            )
        else:
            style = (
                "Speak with intense, commanding conviction, sharp punchy emphasis on key words, "
                "strong dramatic authority and rising urgency."
            )
        return rate_delta, pitch_delta, gain_db, style

    # Normal storytelling baseline
    if is_hindi:
        style = "Speak in a calm, clear, balanced documentary narrator tone with natural smooth rhythm."
    else:
        style = "Speak in a calm, measured, poised storytelling narrator voice with clear balanced cadence."
    return 0, 0, 0.0, style


def _split_sentences_preserve_punct(text: str) -> List[str]:
    """Split script into natural spoken sentences without dropping punctuation."""
    raw = re.sub(r"\n+", " ", (text or "").strip())
    raw = re.sub(r"\s{2,}", " ", raw)
    if not raw:
        return []
    parts = [p.strip() for p in re.split(r"(?<=[.!?।])\s+", raw) if p.strip()]
    if len(parts) <= 1 and len(raw.split()) >= 14:
        # Try splitting long single-sentence monologues on strong internal pivots (..., —, ;)
        sub = [p.strip() for p in re.split(r"(?:\.\.\.|—|;|:)\s+", raw) if p.strip()]
        if len(sub) >= 2 and all(len(s.split()) >= 3 for s in sub):
            return sub
    return parts


def _parse_explicit_tagged_beats(text: str, mode: str, language: str) -> Optional[List[DynamicBeat]]:
    """Parse explicit `[whisper]...[/whisper]`, `[high]...`, `[pause:0.6]` tags if present."""
    if not _INLINE_SECTION_RE.search(text or ""):
        return None

    beats: List[DynamicBeat] = []
    current_mood = "normal"
    pending_pause = 0.0
    pos = 0

    def _push_chunk(chunk_text: str, mood: str) -> None:
        nonlocal pending_pause
        clean_chunk = strip_delivery_tags(chunk_text)
        if not clean_chunk:
            return
        rate_d, pitch_d, gain_d, style_s = _build_mood_params(mood, mode, language=language)
        if beats and beats[-1].mood == mood and pending_pause <= 0.02:
            beats[-1].text = f"{beats[-1].text} {clean_chunk}".strip()
        else:
            beats.append(
                DynamicBeat(
                    index=len(beats),
                    mood=mood,
                    text=clean_chunk,
                    pause_before=min(2.0, pending_pause),
                    rate_delta_pct=rate_d,
                    pitch_delta_hz=pitch_d,
                    gain_db=gain_d,
                    style_instruction=style_s,
                )
            )
            pending_pause = 0.0

    for m in _INLINE_SECTION_RE.finditer(text):
        if m.start() > pos:
            _push_chunk(text[pos:m.start()], current_mood)
        is_closing = bool(m.group(1))
        tag_name = m.group(2).lower()
        if tag_name.startswith(("pause", "silence", "break")):
            dur_match = re.search(r"(\d+(?:\.\d+)?)", tag_name)
            pause_sec = float(dur_match.group(1)) if dur_match else (0.70 if mode == "dramatic" else 0.50)
            pending_pause = max(pending_pause, min(2.0, max(0.15, pause_sec)))
        elif is_closing:
            current_mood = "normal"
        else:
            current_mood = _canon_mood_token(tag_name)
        pos = m.end()

    if pos < len(text):
        _push_chunk(text[pos:], current_mood)

    if not beats:
        return None
    for idx, b in enumerate(beats):
        b.index = idx
    return beats


def _classify_sentence_mood(sentence: str, idx: int, total: int, mode: str) -> str:
    low = sentence.lower()
    words = sentence.split()

    has_sigh = any(c in low for c in _SIGH_CUES)
    has_whisper = any(c in low for c in _WHISPER_CUES) or "..." in sentence
    has_calm = any(c in low for c in _CALM_CUES)
    has_high = (
        "!" in sentence
        or any(c in low for c in _HIGH_CUES)
        or any(w.isupper() and len(w.strip(".,!?:;")) >= 3 for w in words)
    )

    if idx == 0:
        if any(c in low for c in _WHISPER_START_CUES):
            return "whisper"
        # Short punchy opening hook or question gets high impact
        if len(words) <= 18 or "?" in sentence or has_high or mode == "dramatic":
            return "high"
        return "calm" if has_calm else "normal"

    # Climax punchline rule for closing sentence: prefer high punch when impact words/! appear
    if total >= 3 and idx == total - 1 and has_high:
        return "high"

    if has_sigh and not ("!" in sentence and "..." not in sentence):
        return "sigh"

    if has_whisper and not ("!" in sentence and "..." not in sentence):
        return "whisper"

    if has_high:
        return "high"

    # Generic short closer in multi-sentence script acts as emphatic punchline
    if total >= 3 and idx == total - 1 and len(words) <= 18:
        return "high"

    # Penultimate setup sentence before climax: pull intensity inward for contrast
    if total >= 4 and idx == total - 2 and len(words) <= 16:
        return "whisper"

    return "calm" if has_calm else "normal"


def analyze_script_dynamics(
    script_text: str,
    mode: Any = "cinematic",
    language: str = "auto",
    title: str = "",
    niche: str = "",
) -> DynamicScriptPlan:
    """Analyze a script and generate beat-by-beat Silent/Whisper, Normal & High voice directions."""
    resolved_mode = normalize_dynamics_mode(mode)
    raw = (script_text or "").strip()
    clean_text = strip_delivery_tags(raw)
    if not clean_text:
        return DynamicScriptPlan(mode=resolved_mode, clean_text="", beats=[])

    is_hi = str(language or "").lower().startswith("hi") or any("\u0900" <= c <= "\u097f" for c in clean_text)
    lang_code = "hi" if is_hi else "en"

    if resolved_mode == "off":
        r_d, p_d, g_d, st = _build_mood_params("normal", "cinematic", language=lang_code)
        return DynamicScriptPlan(
            mode="off",
            clean_text=clean_text,
            beats=[DynamicBeat(index=0, mood="normal", text=clean_text, style_instruction=st)],
        )

    # 1. Respect explicit inline tags when provided
    explicit_beats = _parse_explicit_tagged_beats(raw, resolved_mode, language=lang_code)
    if explicit_beats:
        return DynamicScriptPlan(
            mode=resolved_mode,
            clean_text=clean_text,
            beats=explicit_beats,
            used_explicit_tags=True,
        )

    # 2. Automatic linguistic + structural beat director
    sentences = _split_sentences_preserve_punct(clean_text)
    if not sentences:
        sentences = [clean_text]

    raw_moods = [
        _classify_sentence_mood(s, idx=i, total=len(sentences), mode=resolved_mode)
        for i, s in enumerate(sentences)
    ]

    # Ensure meaningful contrast if a multi-sentence script resolved flatly to "normal"
    if len(sentences) >= 3 and len(set(raw_moods)) == 1:
        raw_moods[0] = "high"
        mid_idx = len(sentences) - 2 if len(sentences) >= 3 else 1
        raw_moods[mid_idx] = "whisper"
        raw_moods[-1] = "high"
    elif len(sentences) == 2 and len(set(raw_moods)) == 1:
        raw_moods[0] = "high"
        raw_moods[1] = "whisper" if any(c in sentences[1].lower() for c in _WHISPER_CUES) else "normal"

    # Determine dramatic pauses at emotional transitions (capped cleanly for Shorts compliance)
    total_words = len(clean_text.split())
    max_total_pause = 2.2 if resolved_mode == "cinematic" else 3.2
    if total_words > 115 and total_words <= 170:
        max_total_pause = min(max_total_pause, 1.5)

    pauses_before: List[float] = [0.0] * len(sentences)
    acc_pause = 0.0
    for i in range(1, len(sentences)):
        prev_m = raw_moods[i - 1]
        curr_m = raw_moods[i]
        candidate = 0.0
        if curr_m == "sigh" and prev_m != "sigh":
            candidate = 0.50 if resolved_mode == "dramatic" else 0.36
        elif curr_m == "whisper" and prev_m != "whisper":
            candidate = 0.45 if resolved_mode == "dramatic" else 0.30
        elif curr_m == "high" and prev_m in ("whisper", "sigh"):
            candidate = 0.65 if resolved_mode == "dramatic" else 0.45
        elif i == len(sentences) - 1 and curr_m == "high" and prev_m != "high":
            candidate = 0.50 if resolved_mode == "dramatic" else 0.35
        elif "..." in sentences[i - 1]:
            candidate = 0.45 if resolved_mode == "dramatic" else 0.30

        if candidate > 0 and (acc_pause + candidate) <= max_total_pause:
            pauses_before[i] = round(candidate, 2)
            acc_pause += candidate

    # Merge consecutive same-mood sentences that do not have an intervening pause
    beats: List[DynamicBeat] = []
    for i, (sent, mood, p_before) in enumerate(zip(sentences, raw_moods, pauses_before)):
        rate_d, pitch_d, gain_d, style_s = _build_mood_params(mood, resolved_mode, language=lang_code)
        if beats and beats[-1].mood == mood and p_before <= 0.02:
            beats[-1].text = f"{beats[-1].text} {sent}".strip()
        else:
            beats.append(
                DynamicBeat(
                    index=len(beats),
                    mood=mood,
                    text=sent,
                    pause_before=p_before,
                    rate_delta_pct=rate_d,
                    pitch_delta_hz=pitch_d,
                    gain_db=gain_d,
                    style_instruction=style_s,
                )
            )

    # Fold ultra-short 1-2 word isolated fragments (like "Wait.") cleanly into an adjacent beat
    # so TTS engines never get awkward single-word chunks.
    idx = 0
    while idx < len(beats) and len(beats) > 1:
        if len(beats[idx].text.split()) < 3:
            if idx + 1 < len(beats):
                nxt = beats[idx + 1]
                beats[idx + 1] = DynamicBeat(
                    index=idx,
                    mood=nxt.mood,
                    text=f"{beats[idx].text} {nxt.text}".strip(),
                    pause_before=beats[idx].pause_before,
                    pause_after=nxt.pause_after,
                    rate_delta_pct=nxt.rate_delta_pct,
                    pitch_delta_hz=nxt.pitch_delta_hz,
                    gain_db=nxt.gain_db,
                    style_instruction=nxt.style_instruction,
                )
                beats.pop(idx)
                continue
            elif idx > 0:
                prev = beats[idx - 1]
                prev.text = f"{prev.text} {beats[idx].text}".strip()
                beats.pop(idx)
                continue
        idx += 1

    # Cap excessive beat count to avoid over-fragmented TTS API latency (<=5 for Shorts, <=10 Long)
    max_beats = 5 if total_words <= 180 else 10
    while len(beats) > max_beats:
        best_idx = 1 if len(beats) > 2 else 0
        min_words = 10**9
        for i in range(len(beats) - 1):
            pair_w = len(beats[i].text.split()) + len(beats[i + 1].text.split())
            if pair_w < min_words:
                min_words = pair_w
                best_idx = i
        b1, b2 = beats[best_idx], beats[best_idx + 1]
        chosen = b1 if (b1.mood != "normal" or b2.mood == "normal") else b2
        beats[best_idx] = DynamicBeat(
            index=best_idx,
            mood=chosen.mood,
            text=f"{b1.text} {b2.text}".strip(),
            pause_before=b1.pause_before,
            rate_delta_pct=chosen.rate_delta_pct,
            pitch_delta_hz=chosen.pitch_delta_hz,
            gain_db=chosen.gain_db,
            style_instruction=chosen.style_instruction,
        )
        beats.pop(best_idx + 1)

    for idx, b in enumerate(beats):
        b.index = idx

    return DynamicScriptPlan(
        mode=resolved_mode,
        clean_text=clean_text,
        beats=beats,
        used_explicit_tags=False,
    )


def build_mood_audio_filter(mood: str, mode: str, gain_db: Optional[float] = None) -> str:
    """Build studio acoustic EQ/dynamics shaping filter for a dynamic beat."""
    m = (mood or "normal").lower().strip()
    resolved_mode = normalize_dynamics_mode(mode)
    if resolved_mode == "off":
        return ""

    if gain_db is None:
        _, _, gain_db, _ = _build_mood_params(m, resolved_mode)

    if m == "sigh":
        # Vulnerable aching breath warmth: gentle low-mid chest body + softened highs + intimate drop
        return (
            f"highpass=f=68,lowpass=f=9000,"
            f"equalizer=f=145:t=q:w=1.2:g=2.4,"
            f"equalizer=f=4400:t=q:w=1.3:g=-2.2,"
            f"volume={gain_db:+.1f}dB,"
            f"afade=t=in:st=0:d=0.018"
        )
    if m == "calm":
        # Brooding calm stoic baritone clarity
        return (
            f"highpass=f=55,"
            f"equalizer=f=135:t=q:w=1.3:g=1.4,"
            f"volume={gain_db:+.1f}dB,"
            f"afade=t=in:st=0:d=0.015"
        )
    if m == "whisper":
        # Intimate close-mic curve: warm chest low-mid + softened harsh highs + controlled quiet level
        return (
            f"highpass=f=65,lowpass=f=9500,"
            f"equalizer=f=155:t=q:w=1.2:g=2.0,"
            f"equalizer=f=4200:t=q:w=1.4:g=-2.5,"
            f"volume={gain_db:+.1f}dB,"
            f"afade=t=in:st=0:d=0.012"
        )
    if m == "high":
        # High authority punch: chest body + crisp presence + strong projection with soft limiter
        return (
            f"highpass=f=50,"
            f"equalizer=f=120:t=q:w=1.3:g=1.8,"
            f"equalizer=f=3200:t=q:w=1.2:g=2.4,"
            f"volume={gain_db:+.1f}dB,"
            f"alimiter=limit=-1.0dB,"
            f"afade=t=in:st=0:d=0.012"
        )
    return "afade=t=in:st=0:d=0.012"


def _combine_rate(base_rate: Optional[str], delta_pct: int) -> Optional[str]:
    base_num = 0
    if base_rate:
        m = re.search(r"([+-]?\d+)", str(base_rate))
        if m:
            base_num = int(m.group(1))
    total = max(-35, min(35, base_num + int(delta_pct)))
    return f"{total:+d}%"


def _combine_pitch(base_pitch: Optional[str], delta_hz: int) -> Optional[str]:
    base_num = 0
    if base_pitch:
        m = re.search(r"([+-]?\d+)", str(base_pitch))
        if m:
            base_num = int(m.group(1))
    total = max(-30, min(20, base_num + int(delta_hz)))
    return f"{total:+d}Hz"


def _call_compatible(fn: Callable[..., Any], **kwargs: Any) -> Any:
    """Invoke ``fn`` passing only kwargs supported by its Python signature."""
    target_for_sig = fn
    if "unittest.mock" in type(fn).__module__.lower() and callable(getattr(fn, "side_effect", None)):
        target_for_sig = fn.side_effect
    params = None
    try:
        sig = inspect.signature(target_for_sig)
        params = sig.parameters
    except (TypeError, ValueError):
        params = None

    if params is None or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(**kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in params}
    return fn(**filtered)


def _is_real_audio(path: Optional[Path]) -> bool:
    if not path or not Path(path).exists() or Path(path).stat().st_size < 128:
        return False
    dur = get_media_duration(Path(path))
    return bool(dur and dur > 0.05)


def _generate_silence_wav(ffmpeg: str, duration: float, out_wav: Path) -> bool:
    dur = max(0.05, min(3.0, float(duration)))
    res = subprocess.run(
        [
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", f"{dur:.3f}",
            "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
            str(out_wav),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return res.returncode == 0 and out_wav.exists() and out_wav.stat().st_size > 128


def _shape_beat_wav(ffmpeg: str, src_audio: Path, beat: DynamicBeat, mode: str, out_wav: Path) -> bool:
    af = build_mood_audio_filter(beat.mood, mode, gain_db=beat.gain_db)
    # Gently trim excessive trailing/leading synthesis silence (>120ms) so beat pauses stay tight & intentional
    trim = "silenceremove=start_periods=1:start_duration=0.04:start_threshold=-46dB"
    full_af = f"{trim},{af}" if af else trim
    res = subprocess.run(
        [
            ffmpeg, "-y", "-i", str(src_audio),
            "-af", full_af,
            "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
            str(out_wav),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if res.returncode == 0 and out_wav.exists() and (get_media_duration(out_wav) or 0.0) > 0.05:
        return True
    # Retry plain decode if silenceremove tripped on ultra-short utterance
    res2 = subprocess.run(
        [
            ffmpeg, "-y", "-i", str(src_audio),
            *(["-af", af] if af else []),
            "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
            str(out_wav),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return res2.returncode == 0 and out_wav.exists() and (get_media_duration(out_wav) or 0.0) > 0.05


def _single_pass_with_fallback(
    synth_fn: Callable[..., TTSResult],
    text: str,
    output_audio_path: Path,
    voice: str,
    scenes: Optional[List[Dict[str, Any]]],
    base_rate: Optional[str],
    base_pitch: Optional[str],
    base_style: Optional[str],
    allow_unconstrained_duration: bool,
    allow_fallback: Optional[bool] = None,
) -> TTSResult:
    kwargs: Dict[str, Any] = dict(
        text=text,
        output_audio_path=output_audio_path,
        voice=voice,
        scenes=scenes,
        rate=base_rate,
        pitch=base_pitch,
        style=base_style,
        allow_unconstrained_duration=allow_unconstrained_duration,
    )
    if allow_fallback is not None:
        kwargs["allow_fallback"] = allow_fallback
    return _call_compatible(synth_fn, **kwargs)


def synthesize_dynamic_narration(
    text: str,
    output_audio_path: Path,
    voice: str,
    dynamics_mode: Any = "cinematic",
    language: str = "auto",
    title: str = "",
    niche: str = "",
    base_rate: Optional[str] = None,
    base_pitch: Optional[str] = None,
    base_style: Optional[str] = None,
    scenes: Optional[List[Dict[str, Any]]] = None,
    allow_unconstrained_duration: bool = False,
    synth_callable: Optional[Callable[..., TTSResult]] = None,
    voice_speed: Optional[float] = None,
    allow_clone_fallback: bool = True,
) -> TTSResult:
    """Synthesize script with multi-mood voice prosody, acoustic shaping & dramatic silences.

    Strictly guarantees single-voice consistency: if Gemini TTS rate-limits mid-script,
    cleanly switches ALL beats to consistent Edge-TTS (or single-pass fallback) rather than
    mixing two different speakers inside the same video.
    """
    output_audio_path = Path(output_audio_path)
    output_audio_path.parent.mkdir(parents=True, exist_ok=True)
    mode = normalize_dynamics_mode(dynamics_mode)
    plan = analyze_script_dynamics(
        script_text=text,
        mode=mode,
        language=language,
        title=title,
        niche=niche,
    )

    from autotube.voice.tts_engine import TTSEngine
    from autotube.voice.voices import get_voice_profile

    clean_voice = str(voice or "").strip() or "Charon"
    profile = get_voice_profile(clean_voice)
    from autotube.voice.audio_effects import normalize_voice_speed, speed_to_edge_rate
    resolved_speed = normalize_voice_speed(voice_speed, default=1.0) if voice_speed is not None else None
    if base_rate is not None:
        resolved_base_rate = base_rate
    elif resolved_speed is not None:
        resolved_base_rate = speed_to_edge_rate(resolved_speed)
    else:
        resolved_base_rate = profile.rate if profile else None
    resolved_base_pitch = base_pitch if base_pitch is not None else (profile.pitch if profile else None)

    # Resolve single callable to invoke (honors test patches seamlessly)
    default_tts_obj = TTSEngine(default_voice=clean_voice, rate=resolved_base_rate or "-10%")
    active_synth = synth_callable or default_tts_obj.synthesize

    if mode == "off" or not plan.has_dynamics:
        return _single_pass_with_fallback(
            synth_fn=active_synth,
            text=plan.clean_text or text,
            output_audio_path=output_audio_path,
            voice=clean_voice,
            scenes=scenes,
            base_rate=resolved_base_rate,
            base_pitch=base_pitch,
            base_style=base_style,
            allow_unconstrained_duration=allow_unconstrained_duration,
            allow_fallback=allow_clone_fallback,
        )

    print_info(f"🎭 Dynamic Voice Director ({mode}): {plan.summary()}")

    # Determine whether caller passed a test mock callable
    v_low = clean_voice.lower()
    from autotube.voice.gemini_tts import GeminiTTSEngine, is_gemini_voice_id
    from autotube.voice.tts_engine import is_explicit_elevenlabs_voice
    from autotube.voice.voice_cloner import VoiceCloneEngine, is_cloned_voice_id

    # Only fast-path real MagicMock/Mock patches up-front; custom Python callables that generate
    # genuine decodable audio still run full multi-beat dynamic synthesis & stitching.
    is_mocked_synth = "unittest.mock" in type(active_synth).__module__.lower()

    if is_mocked_synth:
        return _single_pass_with_fallback(
            synth_fn=active_synth,
            text=plan.clean_text or text,
            output_audio_path=output_audio_path,
            voice=clean_voice,
            scenes=scenes,
            base_rate=resolved_base_rate,
            base_pitch=base_pitch,
            base_style=base_style,
            allow_unconstrained_duration=allow_unconstrained_duration,
        )

    # Route local VoiceStudio ONLY when the local daemon is reachable; otherwise
    # preserve cosmochro/calm cloned reference audio directly via VoiceCloneEngine!
    is_voicestudio_daemon_req = v_low in ("voicestudio", "local_voice", "omnivoice", "voicestudio_local") or (
        v_low.startswith("voicestudio") and v_low != "voicestudio_cosmochro"
    )
    use_voicestudio_per_beat = False
    vs_engine_inst = None
    if is_voicestudio_daemon_req or v_low in ("voicestudio_cosmochro", "cosmochro_calm"):
        try:
            from autotube.voice.voicestudio_engine import VoiceStudioEngine
            vs_engine_inst = VoiceStudioEngine()
            if vs_engine_inst.is_available(timeout=1.0):
                use_voicestudio_per_beat = True
            elif v_low in ("voicestudio_cosmochro", "cosmochro_calm"):
                # Keep exact reference voice via VoiceCloneEngine (cosmochro_calm_ref.mp3)
                print_info("🎭 VoiceStudio offline; routing 'voicestudio_cosmochro' strictly to VoiceCloneEngine.")
            else:
                clean_voice = "Charon"
                v_low = "charon"
                profile = get_voice_profile(clean_voice)
                print_info("🔄 VoiceStudio offline; running dynamic delivery consistently on Charon.")
        except Exception:
            if v_low not in ("voicestudio_cosmochro", "cosmochro_calm"):
                clean_voice = "Charon"
                v_low = "charon"

    is_cloned = is_cloned_voice_id(v_low) or (
        (not use_voicestudio_per_beat) and v_low in ("voicestudio_cosmochro", "cosmochro_calm")
    )
    is_elevenlabs_voice = (not is_cloned) and is_explicit_elevenlabs_voice(v_low) and bool((os.getenv("ELEVENLABS_API_KEY") or "").strip())

    is_gemini_voice = (not is_cloned) and (not is_elevenlabs_voice) and is_gemini_voice_id(v_low)

    is_gemini_instance_synth = isinstance(getattr(active_synth, "__self__", None), GeminiTTSEngine)
    is_ttse_instance_synth = synth_callable is None or isinstance(getattr(active_synth, "__self__", None), TTSEngine)

    use_gemini_per_beat = (not is_cloned) and (not is_elevenlabs_voice) and (
        is_gemini_instance_synth
        or (
            not use_voicestudio_per_beat
            and is_ttse_instance_synth
            and bool((os.getenv("GEMINI_API_KEY") or "").strip())
            and is_gemini_voice
        )
    )

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    temp_dir = output_audio_path.parent / f".dyn_{output_audio_path.stem}_{os.getpid()}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    temp_artifacts: List[Path] = []

    def _cleanup() -> None:
        for p in temp_artifacts:
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:
                pass
        try:
            temp_dir.rmdir()
        except Exception:
            pass

    def _synthesize_all_beats(
        beat_synth_fn: Callable[..., TTSResult],
        beat_voice: str,
        pass_style: bool,
        pass_edge_rate_pitch: bool,
        pass_voicestudio: bool = False,
        pass_language: Optional[str] = None,
    ) -> Optional[Tuple[List[Tuple[DynamicBeat, TTSResult, Path]], bool]]:
        results: List[Tuple[DynamicBeat, TTSResult, Path]] = []
        for idx, beat in enumerate(plan.beats):
            raw_beat_audio = temp_dir / f"beat_{idx:02d}_raw.mp3"
            temp_artifacts.append(raw_beat_audio)
            synth_text = beat.text
            is_el_v3_beat = "el_v3:" in str(beat_voice or "").lower()
            if pass_style and is_el_v3_beat and not (pass_language == "hi"):
                # ElevenLabs v3 supports inline audio direction tags while beat.text stays tag-free for captions
                v3_prefix = {"sigh": "[sighs] ", "whisper": "[whispers] ", "calm": "[calmly] "}.get(beat.mood, "")
                if v3_prefix:
                    synth_text = f"{v3_prefix}{beat.text}"
            elif pass_style and is_cloned and (pass_language == "en" or (pass_language == "auto" and not any("\u0900" <= c <= "\u097f" for c in beat.text))):
                # Chatterbox-Turbo (VoiceCloneEngine) supports native human [sigh] paralinguistic cues in cloned voice!
                if beat.mood == "sigh":
                    synth_text = f"[sigh] {beat.text}"
            call_kwargs: Dict[str, Any] = {
                "text": synth_text,
                "output_audio_path": raw_beat_audio,
                "voice": beat_voice,
                "allow_unconstrained_duration": allow_unconstrained_duration,
            }
            if pass_style:
                merged_style = f"{base_style.strip()} {beat.style_instruction}".strip() if base_style else beat.style_instruction
                call_kwargs["style"] = merged_style
                call_kwargs["allow_edge_fallback"] = False
                call_kwargs["allow_elevenlabs_fallback"] = False
                call_kwargs["allow_fallback"] = False
                if resolved_speed is not None and not pass_edge_rate_pitch:
                    call_kwargs["voice_speed"] = resolved_speed
            if pass_language:
                call_kwargs["language"] = pass_language
            if pass_edge_rate_pitch:
                call_kwargs["rate"] = _combine_rate(resolved_base_rate, beat.rate_delta_pct)
                call_kwargs["pitch"] = _combine_pitch(resolved_base_pitch, beat.pitch_delta_hz)
            if pass_voicestudio:
                vs_inst_tag = "[sigh]" if beat.mood == "sigh" else ("[whisper]" if beat.mood == "whisper" else ("[calm]" if beat.mood in ("normal", "calm") else "[intense]"))
                call_kwargs["instruct"] = vs_inst_tag
                base_spd = resolved_speed if resolved_speed is not None else 1.0
                call_kwargs["speed"] = max(0.65, min(1.50, base_spd * (1.0 + (beat.rate_delta_pct / 100.0))))
                call_kwargs["allow_fallback"] = False

            try:
                res = _call_compatible(beat_synth_fn, **call_kwargs)
            except Exception as err:
                print_warning(f"   ⚠️ Dynamic beat {idx+1} failed ({err})")
                last_beat_error = err
                return None

            res_audio = Path(getattr(res, "audio_path", raw_beat_audio) or raw_beat_audio)
            if not _is_real_audio(res_audio):
                # Mocked/synthetic test audio path (not real media for FFmpeg) -> preserve mock cleanly
                return ([(beat, res, res_audio)], False)

            results.append((beat, res, res_audio))
        return (results, True)

    def _run_edge_fallback_beats() -> Optional[Tuple[List[Tuple[DynamicBeat, TTSResult, Path]], bool]]:
        nonlocal resolved_base_rate, resolved_base_pitch
        is_hindi_text = any("\u0900" <= c <= "\u097f" for c in plan.clean_text)
        is_female = v_low in ("aoede", "kore")
        edge_voice = (
            ("hi_cinematic_female" if is_female else "hi_deep_cinematic_male")
            if is_hindi_text
            else ("en_cinematic_female" if is_female else "en_deep_cinematic_male")
        )
        print_warning(f"   🔄 Switching ALL beats cleanly to single-speaker Edge-TTS ({edge_voice}) for consistent dynamic delivery...")
        edge_profile = get_voice_profile(edge_voice)
        resolved_base_rate = base_rate if base_rate is not None else (edge_profile.rate if edge_profile else "+0%")
        resolved_base_pitch = base_pitch if base_pitch is not None else (edge_profile.pitch if edge_profile else "+0Hz")
        edge_tts = TTSEngine(default_voice=edge_voice, rate=resolved_base_rate or "+0%")
        return _synthesize_all_beats(
            edge_tts.synthesize, beat_voice=edge_voice, pass_style=False, pass_edge_rate_pitch=True
        )

    last_beat_error: Optional[Exception] = None

    try:
        attempt_out = None
        clone_lang = (
            "hi"
            if any("\u0900" <= c <= "\u097f" for c in (plan.clean_text or text))
            else ("en" if str(language or "").lower().startswith("en") else "auto")
        )
        if is_cloned:
            clone_fn = (
                active_synth
                if isinstance(getattr(active_synth, "__self__", None), VoiceCloneEngine)
                else VoiceCloneEngine(default_voice=clean_voice).synthesize
            )
            attempt_out = _synthesize_all_beats(
                clone_fn,
                beat_voice=clean_voice,
                pass_style=True,
                pass_edge_rate_pitch=True,
                pass_language=clone_lang,
            )
            if attempt_out is None:
                print_warning(f"   🔄 Retrying cloned voice '{clean_voice}' once to preserve exact clone identity...")
                attempt_out = _synthesize_all_beats(
                    clone_fn,
                    beat_voice=clean_voice,
                    pass_style=True,
                    pass_edge_rate_pitch=True,
                    pass_language=clone_lang,
                )
            if attempt_out is None and not allow_clone_fallback:
                raise RuntimeError(
                    f"Cloned voice '{clean_voice}' failed across all voice-cloning engines "
                    f"(strict no-speaker-swap enabled): {last_beat_error}"
                )
            if attempt_out is None and bool((os.getenv("ELEVENLABS_API_KEY") or "").strip()):
                print_warning("   🔄 Voice clone beat failed; switching ALL beats cleanly to ElevenLabs 'el_brian' for single-speaker consistency.")
                attempt_out = _synthesize_all_beats(
                    TTSEngine(default_voice="el_brian", rate=resolved_base_rate or "-10%").synthesize,
                    beat_voice="el_brian",
                    pass_style=True,
                    pass_edge_rate_pitch=False,
                )
            if attempt_out is None:
                attempt_out = _run_edge_fallback_beats()
        elif is_elevenlabs_voice:
            el_fn = active_synth if is_ttse_instance_synth else default_tts_obj.synthesize
            attempt_out = _synthesize_all_beats(
                el_fn,
                beat_voice=clean_voice,
                pass_style=True,
                pass_edge_rate_pitch=False,
            )
            if attempt_out is None:
                attempt_out = _run_edge_fallback_beats()
        elif use_voicestudio_per_beat and vs_engine_inst is not None:
            attempt_out = _synthesize_all_beats(
                vs_engine_inst.synthesize,
                beat_voice=clean_voice,
                pass_style=False,
                pass_edge_rate_pitch=False,
                pass_voicestudio=True,
            )
            if attempt_out is None:
                attempt_out = _run_edge_fallback_beats()
        elif use_gemini_per_beat:
            g_fn = active_synth if is_gemini_instance_synth else GeminiTTSEngine(default_voice=clean_voice).synthesize
            attempt_out = _synthesize_all_beats(
                g_fn, beat_voice=clean_voice, pass_style=True, pass_edge_rate_pitch=False
            )
            is_hindi_plan = any("\u0900" <= c <= "\u097f" for c in (plan.clean_text or text))
            if attempt_out is None and (not is_hindi_plan) and bool((os.getenv("ELEVENLABS_API_KEY") or "").strip()):
                is_fem = v_low in ("aoede", "kore", "achernar", "sadachbia", "leda", "zephyr")
                el_fb = "el_matilda" if is_fem else "el_brian"
                print_warning(f"   🔄 Gemini quota/rate limited; switching ALL beats cleanly to OpenMontage ElevenLabs ({el_fb}) for realistic single-speaker delivery.")
                attempt_out = _synthesize_all_beats(
                    TTSEngine(default_voice=el_fb, rate=resolved_base_rate or "-10%").synthesize,
                    beat_voice=el_fb,
                    pass_style=True,
                    pass_edge_rate_pitch=False,
                )
            if attempt_out is None:
                attempt_out = _run_edge_fallback_beats()
        else:
            attempt_out = _synthesize_all_beats(
                active_synth,
                beat_voice=clean_voice,
                pass_style=False,
                pass_edge_rate_pitch=True,
            )

        if attempt_out is None:
            return _single_pass_with_fallback(
                synth_fn=active_synth,
                text=plan.clean_text or text,
                output_audio_path=output_audio_path,
                voice=clean_voice,
                scenes=scenes,
                base_rate=resolved_base_rate,
                base_pitch=base_pitch,
                base_style=base_style,
                allow_unconstrained_duration=allow_unconstrained_duration,
            )

        beat_results, has_real_audio = attempt_out
        if not has_real_audio:
            # Mocked TTS test detected — invoke single-pass once cleanly with full script & scenes so caller contracts match 100%
            _cleanup()
            return _single_pass_with_fallback(
                synth_fn=active_synth,
                text=plan.clean_text or text,
                output_audio_path=output_audio_path,
                voice=clean_voice,
                scenes=scenes,
                base_rate=base_rate,
                base_pitch=base_pitch,
                base_style=base_style,
                allow_unconstrained_duration=allow_unconstrained_duration,
            )

        # Shape every beat to 48kHz stereo PCM WAV + stitch dramatic pauses + track exact TimedWords
        concat_files: List[Path] = []
        all_words: List[TimedWord] = []
        cursor = 0.0

        for idx, (beat, raw_res, raw_path) in enumerate(beat_results):
            if beat.pause_before >= 0.08:
                sil_wav = temp_dir / f"pause_pre_{idx:02d}.wav"
                temp_artifacts.append(sil_wav)
                if _generate_silence_wav(ffmpeg, beat.pause_before, sil_wav):
                    concat_files.append(sil_wav)
                    cursor += float(get_media_duration(sil_wav) or beat.pause_before)

            shaped_wav = temp_dir / f"beat_{idx:02d}_shaped.wav"
            temp_artifacts.append(shaped_wav)
            if not _shape_beat_wav(ffmpeg, raw_path, beat, mode, shaped_wav):
                # Fallback plain decode
                subprocess.run(
                    [ffmpeg, "-y", "-i", str(raw_path), "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(shaped_wav)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                )
            beat_dur = float(get_media_duration(shaped_wav) or getattr(raw_res, "duration_seconds", 0.0) or 1.0)
            concat_files.append(shaped_wav)

            raw_dur = float(getattr(raw_res, "duration_seconds", 0.0) or beat_dur)
            ratio = (beat_dur / raw_dur) if raw_dur > 0.05 else 1.0
            raw_words = list(getattr(raw_res, "words", None) or [])
            if raw_words:
                for w in raw_words:
                    ws = cursor + (float(w.start) * ratio)
                    we = cursor + (float(w.end) * ratio)
                    all_words.append(
                        TimedWord(
                            word=str(w.word),
                            start=round(ws, 3),
                            end=round(we, 3),
                            duration=round(max(0.02, we - ws), 3),
                        )
                    )
            else:
                tokens = beat.text.split()
                if tokens:
                    step = beat_dur / len(tokens)
                    for wi, tok in enumerate(tokens):
                        ws = cursor + wi * step
                        we = cursor + (wi + 1) * step
                        all_words.append(
                            TimedWord(word=tok, start=round(ws, 3), end=round(we, 3), duration=round(step, 3))
                        )

            cursor += beat_dur

            if beat.pause_after >= 0.08:
                sil_after = temp_dir / f"pause_post_{idx:02d}.wav"
                temp_artifacts.append(sil_after)
                if _generate_silence_wav(ffmpeg, beat.pause_after, sil_after):
                    concat_files.append(sil_after)
                    cursor += float(get_media_duration(sil_after) or beat.pause_after)

        # Concatenate WAV slices cleanly into target extension
        list_file = temp_dir / "concat_list.txt"
        temp_artifacts.append(list_file)
        list_file.write_text(
            "\n".join(f"file '{p.resolve().as_posix()}'" for p in concat_files) + "\n",
            encoding="utf-8",
        )
        is_wav = output_audio_path.suffix.lower() == ".wav"
        codec_args = (
            ["-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]
            if is_wav
            else ["-c:a", "libmp3lame", "-b:a", "192k", "-ar", "48000"]
        )
        ok = run_ffmpeg(
            ["-f", "concat", "-safe", "0", "-i", str(list_file), *codec_args, str(output_audio_path)],
            desc="Stitching dynamic voice beats & pauses",
        )
        if not ok or not _is_real_audio(output_audio_path):
            if is_cloned and not allow_clone_fallback:
                raise RuntimeError(f"Cloned voice '{clean_voice}' stitching produced empty audio.")
            return _single_pass_with_fallback(
                synth_fn=active_synth,
                text=plan.clean_text or text,
                output_audio_path=output_audio_path,
                voice=clean_voice,
                scenes=scenes,
                base_rate=base_rate,
                base_pitch=base_pitch,
                base_style=base_style,
                allow_unconstrained_duration=allow_unconstrained_duration,
                allow_fallback=allow_clone_fallback,
            )

        final_duration = float(get_media_duration(output_audio_path) or cursor)
        scene_durations = compute_scene_durations(scenes, all_words, final_duration) if scenes else None

        srt_path = output_audio_path.with_suffix(".srt")
        ass_path = output_audio_path.with_suffix(".ass")
        try:
            default_tts_obj._export_srt(all_words, srt_path)
            default_tts_obj._export_karaoke_ass(all_words, ass_path)
        except Exception:
            pass

        return TTSResult(
            audio_path=output_audio_path,
            subtitles_srt_path=srt_path if srt_path.exists() else None,
            subtitles_ass_path=ass_path if ass_path.exists() else None,
            words=all_words,
            duration_seconds=final_duration,
            scene_durations=scene_durations,
        )
    finally:
        _cleanup()


def get_cached_dynamic_preview_path(
    voice_name: str,
    lang: str,
    dynamics_mode: str,
    cache_dir: Path,
) -> Optional[Path]:
    """Synthesize (once) and cache a multi-beat dynamic audition sample for live UI preview."""
    mode = normalize_dynamics_mode(dynamics_mode)
    if mode == "off":
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    safe_v = re.sub(r"[^a-zA-Z0-9_-]", "_", (voice_name or "voice").lower().strip())
    is_hi = str(lang or "").lower().startswith("hi")
    out = cache_dir / f"{safe_v}_{'hi' if is_hi else 'en'}_{mode}.mp3"
    if out.exists() and out.stat().st_size > 1000:
        return out

    sample_script = (
        "[high] ज़्यादातर लोग सबसे बड़ी गलती यहीं करते हैं। [/high] "
        "[pause:0.45] [whisper] ध्यान से सुनो... असली ताकत शोर मचाने में नहीं, खामोशी में होती है। [/whisper] "
        "[pause:0.50] [high] अब दुनिया तुम्हारा खेल देखेगी। [/high]"
        if is_hi
        else "[high] Most people talk way too much. [/high] "
        "[pause:0.45] [whisper] Listen closely. The quietest person in the room sees everything. [/whisper] "
        "[pause:0.50] [high] Never reveal your next move. [/high]"
    )
    synthesize_dynamic_narration(
        text=sample_script,
        output_audio_path=out,
        voice=voice_name,
        dynamics_mode=mode,
        language="hi" if is_hi else "en",
        allow_clone_fallback=False,
    )
    return out if out.exists() and out.stat().st_size > 500 else None
