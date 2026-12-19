"""Text-to-speech engine using ElevenLabs with automatic Thanos Edge-TTS fallback."""

import asyncio
import os
import re
import base64
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
import urllib.error
import urllib.request
import edge_tts
from pydantic import BaseModel
from autotube.utils.console import print_info, print_success, print_warning
from autotube.utils.ffmpeg_helper import get_media_duration, run_ffmpeg
from autotube.voice.voices import get_voice_id, get_voice_profile
from autotube.voice.voice_director import choose_subject_voice


ELEVENLABS_VOICES: Dict[str, str] = {
    # Most Popular Viral Premade Studio Voices (Verified HTTP 200 on Free & Paid APIs)
    "adam": "pNInz6obpgDQGcFmaJgB",          # US Male Cinematic #1 Viral
    "el_adam": "pNInz6obpgDQGcFmaJgB",
    "george": "JBFqnCBsd6RMkjVDRZzb",        # Warm British Storyteller (Mystery / Storytelling)
    "el_george": "JBFqnCBsd6RMkjVDRZzb",
    "brian": "nPczCjzI2devNBz1zQrb",         # Deep Resonant American Documentary Narrator
    "el_brian": "nPczCjzI2devNBz1zQrb",
    "daniel": "onwK4e9ZLuTAKqWW03F9",        # Deep Authoritative British Broadcaster
    "el_daniel": "onwK4e9ZLuTAKqWW03F9",
    "bill": "pqHfZKP75CvOlQylNhV4",          # Wise Mature Documentary Narrator
    "el_bill": "pqHfZKP75CvOlQylNhV4",
    "callum": "N2lVS1w4EtoT3dr4eOWO",        # Gritty, Hoarse Intense Storyteller
    "el_callum": "N2lVS1w4EtoT3dr4eOWO",
    "liam": "TX3LPaxmHKxFdv7VOQHJ",          # Crisp Confident Youthful Narrator
    "el_liam": "TX3LPaxmHKxFdv7VOQHJ",
    "chris": "iP95p4xoKVk53GoZ742B",         # Natural Casual Podcast Host
    "el_chris": "iP95p4xoKVk53GoZ742B",
    "antoni": "ErXwobaYiN019PkySvjV",        # Upbeat Energetic Storytelling
    "el_antoni": "ErXwobaYiN019PkySvjV",
    "roger": "CwhRBWXzGAHq8TQ4Fs17",         # Classy Laid-Back Baritone
    "el_roger": "CwhRBWXzGAHq8TQ4Fs17",
    "will": "bIHbv24MWmeRgasZH58o",          # Warm Friendly Storyteller
    "el_will": "bIHbv24MWmeRgasZH58o",
    "eric": "cjVigY5qzO86Huf0OWal",          # Friendly Conversational Male
    "el_eric": "cjVigY5qzO86Huf0OWal",
    "charlie": "IKne3meq5aSn9XLyUdCD",       # Natural Australian Storyteller
    "el_charlie": "IKne3meq5aSn9XLyUdCD",
    "harry": "SOYHLrjzK2X1ezoPC6cr",         # Intense Dramatic Youth Male
    "el_harry": "SOYHLrjzK2X1ezoPC6cr",
    "arnold": "VR6AewLTigWG4xSOukaG",        # Action / Gruff Voice
    "el_arnold": "VR6AewLTigWG4xSOukaG",
    "thanos": "VR6AewLTigWG4xSOukaG",
    "matilda": "XrExE9yKIg1WjnnlVkGX",       # Warm Expressive Female Storyteller
    "el_matilda": "XrExE9yKIg1WjnnlVkGX",
    "alice": "Xb7hH8MSUJpSbSDYk0k2",         # Confident Clear British Female
    "el_alice": "Xb7hH8MSUJpSbSDYk0k2",
    "sarah": "EXAVITQu4vr4xnSDxMaL",         # Soft Intimate Female Narrator
    "el_sarah": "EXAVITQu4vr4xnSDxMaL",
    "lily": "pFZP5JQG7iQjIQuC4Bku",          # Velvety British Female Storyteller
    "el_lily": "pFZP5JQG7iQjIQuC4Bku",
    "jessica": "cgSgspJ2msm6clMCkdW9",       # Expressive Conversational Female
    "el_jessica": "cgSgspJ2msm6clMCkdW9",
    "laura": "FGY2WhTYpPnrIDTdsKH5",         # Upbeat Clear Female
    "el_laura": "FGY2WhTYpPnrIDTdsKH5",
    "river": "SAz9YHcvj6GT2YYXdXww",         # Calm Non-Binary Narrator
    "el_river": "SAz9YHcvj6GT2YYXdXww",
    # Legacy aliases
    "madhur": "pNInz6obpgDQGcFmaJgB",
    "rachel": "21m00Tcm4TlvDq8ikWAM",
    "christopher": "pNInz6obpgDQGcFmaJgB",
    "guy": "ErXwobaYiN019PkySvjV",
    "swara": "21m00Tcm4TlvDq8ikWAM",
}


def parse_elevenlabs_spec(
    voice: Optional[str],
    default_model: str = "eleven_multilingual_v2",
) -> tuple[str, str, bool]:
    """Return (resolved_slug, model_id, is_explicit_elevenlabs) for a voice identifier."""
    raw = (voice or "").strip()
    low = raw.lower()
    model_id = default_model or "eleven_multilingual_v2"

    for prefix, forced_model in (("el_v3:", "eleven_v3"), ("el_v2:", "eleven_multilingual_v2"), ("elevenlabs:", default_model)):
        if low.startswith(prefix):
            raw = raw[len(prefix):].strip()
            low = raw.lower()
            model_id = forced_model
            break

    if low.startswith("el_v3_"):
        low = "el_" + low[len("el_v3_"):]
        model_id = "eleven_v3"

    raw_id = len(raw) >= 18 and raw.isalnum()
    explicit_slug = low.startswith("el_") or low in (
        "george", "brian", "bill", "callum", "liam", "chris", "antoni",
        "roger", "will", "eric", "charlie", "harry", "arnold",
        "matilda", "alice", "sarah", "lily", "jessica", "laura", "river",
        "adam", "daniel",
    )
    return raw if raw_id else low, model_id, bool(raw_id or explicit_slug)


def is_explicit_elevenlabs_voice(voice: Optional[str]) -> bool:
    """True when the voice is explicitly an ElevenLabs OpenMontage studio voice."""
    _, _, is_el = parse_elevenlabs_spec(voice)
    return is_el


class TimedWord(BaseModel):
    word: str
    start: float  # in seconds
    end: float  # in seconds
    duration: float  # in seconds


class TTSResult(BaseModel):
    audio_path: Path
    subtitles_srt_path: Optional[Path] = None
    subtitles_ass_path: Optional[Path] = None
    words: List[TimedWord]
    duration_seconds: float
    scene_durations: Optional[List[float]] = None


def _normalize_scene_token(w: str) -> str:
    """Normalize word token for speech-to-script alignment (strips punctuation & virams)."""
    import re
    if not w:
        return ""
    return re.sub(r"[^\w]", "", w.lower(), flags=re.UNICODE)


def _get_scene_narration(scene: Any) -> str:
    """Safely retrieve narration or spoken text from any scene object or dictionary."""
    if isinstance(scene, dict):
        return str(scene.get("narration") or scene.get("text") or "").strip()
    return str(getattr(scene, "narration", "") or getattr(scene, "text", "") or "").strip()


def compute_scene_durations(
    scenes: List[Any],
    words: List[TimedWord],
    total_duration: float,
) -> List[float]:
    """Calculate the precise spoken duration for each scene using semantic token alignment and speech pauses.

    Eliminates scene-to-voice drift by:
    1. Semantically matching scene boundary words against Edge-TTS TimedWord tokens.
    2. Detecting natural acoustic breath/sentence pauses between scene transitions.
    3. Placing cuts right in the pause window after the scene's last spoken syllable.
    4. Exact drift compensation so the cumulative sum matches total_duration to the millisecond.
    """
    if not scenes:
        return [round(total_duration, 2)] if total_duration > 0 else [5.0]

    num_scenes = len(scenes)
    if num_scenes == 1:
        return [round(total_duration, 2)]

    # Extract scene narrations and normalized tokens
    scene_token_lists = []
    for s in scenes:
        narr = _get_scene_narration(s)
        toks = [_normalize_scene_token(w) for w in narr.split() if _normalize_scene_token(w)]
        scene_token_lists.append(toks)

    scene_word_counts = [max(1, len(toks)) for toks in scene_token_lists]
    total_words = sum(scene_word_counts)

    if not words or len(words) < num_scenes:
        # Fallback to proportional duration based on word count
        proportions = [count / total_words for count in scene_word_counts]
        durations = []
        accum = 0.0
        for idx, p in enumerate(proportions):
            if idx == num_scenes - 1:
                dur = max(1.5, round(total_duration - accum, 2))
            else:
                dur = max(1.5, round(total_duration * p, 2))
                accum += dur
            durations.append(dur)
        diff = round(total_duration - sum(durations), 2)
        durations[-1] = round(durations[-1] + diff, 2)
        return durations

    word_tokens = [_normalize_scene_token(w.word) for w in words]
    num_words = len(words)

    cut_timestamps: List[float] = []
    curr_idx = 0

    for s_idx in range(num_scenes - 1):
        s_toks = scene_token_lists[s_idx]
        next_toks = scene_token_lists[s_idx + 1]

        target_last = s_toks[-1] if s_toks else ""
        target_prev_last = s_toks[-2] if len(s_toks) >= 2 else ""
        target_first = next_toks[0] if next_toks else ""
        target_second = next_toks[1] if len(next_toks) >= 2 else ""

        est_len = len(s_toks) if s_toks else max(1, total_words // num_scenes)
        expected_end = curr_idx + est_len - 1

        remaining_scenes = (num_scenes - 1) - s_idx
        min_k = curr_idx
        max_k = num_words - 1 - remaining_scenes

        # Search window centered around expected_end
        win_radius = max(6, int(est_len * 0.45))
        win_start = max(min_k, expected_end - win_radius)
        win_end = min(max_k, expected_end + win_radius)

        if win_start > win_end:
            win_start = min_k
            win_end = max_k

        best_k = expected_end
        best_score = -99999.0

        for k in range(win_start, win_end + 1):
            score = 0.0
            wk = word_tokens[k]
            wk_next = word_tokens[k + 1] if k + 1 < num_words else ""

            # 1. Match last word of current scene
            if target_last and wk == target_last:
                score += 16.0
            elif target_last and (target_last in wk or wk in target_last):
                score += 8.0

            # 2. Match second-to-last word of current scene
            if k > curr_idx and target_prev_last and word_tokens[k - 1] == target_prev_last:
                score += 9.0

            # 3. Match first word of next scene
            if target_first and wk_next == target_first:
                score += 16.0
            elif target_first and (target_first in wk_next or wk_next in target_first):
                score += 8.0

            # 4. Match second word of next scene
            if k + 2 < num_words and target_second and word_tokens[k + 2] == target_second:
                score += 9.0

            # 5. Natural acoustic pause between sentences in TTS voiceover
            pause = (words[k + 1].start - words[k].end) if k + 1 < num_words else 0.0
            if pause >= 0.20:
                score += 12.0
            elif pause >= 0.10:
                score += 6.0
            elif pause < -0.05:
                score -= 6.0

            # 6. Proximity penalty to expected length
            dist = abs(k - expected_end)
            score -= 0.6 * dist

            if score > best_score:
                best_score = score
                best_k = k

        # Clamp best_k within [min_k, max_k]
        best_k = max(min_k, min(max_k, best_k))

        # Calculate exact cut timestamp (with micro-cushion during acoustic pause)
        word_end_time = words[best_k].end
        next_word_start = words[best_k + 1].start if best_k + 1 < num_words else word_end_time
        pause_gap = max(0.0, next_word_start - word_end_time)

        # Place cut slightly after word ends (50ms - 150ms buffer) but strictly before next sentence
        cut_time = word_end_time + min(0.15, pause_gap * 0.5)
        cut_timestamps.append(cut_time)

        curr_idx = best_k + 1

    # Convert cut timestamps to scene durations
    durations: List[float] = []
    prev_time = 0.0
    for cut in cut_timestamps:
        dur = max(1.5, cut - prev_time)
        durations.append(round(dur, 2))
        prev_time = cut

    final_dur = max(1.5, total_duration - prev_time)
    durations.append(round(final_dur, 2))

    # Exact drift compensation to ensure sum(durations) == round(total_duration, 2)
    diff = round(total_duration - sum(durations), 2)
    durations[-1] = round(durations[-1] + diff, 2)

    print_info(
        f"Synchronized speech-to-scene durations ({len(durations)} scenes, total {total_duration:.2f}s): {durations}"
    )
    return durations


class TTSEngine:
    """Generates audio voiceover with word-level synchronization timestamps."""

    def __init__(
        self,
        default_voice: Optional[str] = None,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
    ):
        from autotube.config import get_config
        cfg = get_config()
        voice_key = default_voice or cfg.voice.default_voice
        self.default_voice = get_voice_id(voice_key)
        # Default pacing respects configured speed (0.90x / -10% unless caller overrides)
        default_rate = cfg.voice.rate or "-10%"
        self.rate = rate or default_rate
        self.pitch = pitch or cfg.voice.pitch or "+0Hz"
        self.elevenlabs_api_key = cfg.elevenlabs_api_key

    def _synthesize_elevenlabs(
        self,
        text: str,
        output_audio_path: Path,
        voice: Optional[str] = None,
        api_key: Optional[str] = None,
        scenes: Optional[List[Any]] = None,
        allow_unconstrained_duration: bool = False,
        model_id: Optional[str] = None,
        style: Optional[str] = None,
    ) -> TTSResult:
        """Synthesize voiceover using ElevenLabs API (v2 with timestamps or v3 expressive)."""
        has_devanagari = any("\u0900" <= c <= "\u097f" for c in text)
        v_key, parsed_model, is_explicit_el = parse_elevenlabs_spec(
            voice, default_model=model_id or "eleven_multilingual_v2"
        )
        chosen_model = model_id or parsed_model or "eleven_multilingual_v2"

        if len(v_key) >= 18 and v_key.isalnum() and v_key not in ELEVENLABS_VOICES:
            voice_id = v_key
        elif v_key in ELEVENLABS_VOICES and is_explicit_el:
            voice_id = ELEVENLABS_VOICES[v_key]
        elif has_devanagari or v_key in ("madhur", "swara", "hindi", "hi"):
            voice_id = os.getenv("ELEVENLABS_HINDI_VOICE_ID", "").strip()
            if not voice_id:
                raise RuntimeError(
                    "A native Hindi ElevenLabs voice ID is not configured; native Edge-TTS Hindi will be used."
                )
        else:
            voice_id = ELEVENLABS_VOICES.get(v_key, "pNInz6obpgDQGcFmaJgB")

        active_key = api_key or self.elevenlabs_api_key
        print_info(f"🎙️ Synthesizing ElevenLabs voiceover (Voice: {voice_id}, Model: {chosen_model})...")

        # Strip non-v3 audio tags so v2 never speaks "[sighs]" literally, while eleven_v3 keeps them natively
        _EL_TAG_RE = re.compile(r"\[(?:sigh|sighs|whispers?|calmly|gasp|scoffs?|exhales?)\]", re.IGNORECASE)
        req_text = text if chosen_model == "eleven_v3" else re.sub(r"\s{2,}", " ", _EL_TAG_RE.sub(" ", text)).strip()

        language_code = "hi" if has_devanagari or v_key in {"madhur", "swara", "akashvani", "hindi", "hi"} else "en"
        style_low = (style or "").lower()
        el_stability = 0.35 if any(k in style_low for k in ("whisper", "soft", "intimate", "sigh", "vulnerable", "sad")) else (
            0.35 if any(k in style_low for k in ("commanding", "intense", "punch")) else 0.48
        )
        el_style = 0.25 if chosen_model != "eleven_v3" else 0.0

        req_body: Dict[str, Any] = {
            "text": req_text,
            "model_id": chosen_model,
            "voice_settings": {
                "stability": el_stability,
                "similarity_boost": 0.78,
                "style": el_style,
                "use_speaker_boost": True,
            },
        }
        if chosen_model != "eleven_v3" or has_devanagari:
            req_body["language_code"] = language_code
        payload = json.dumps(req_body).encode("utf-8")

        output_audio_path.parent.mkdir(parents=True, exist_ok=True)
        align: Dict[str, Any] = {}
        used_plain = False

        if chosen_model == "eleven_v3":
            # eleven_v3 supports standard endpoint cleanly; fallback if needed
            try:
                url_wt = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/with-timestamps"
                req = urllib.request.Request(
                    url_wt,
                    data=payload,
                    headers={"xi-api-key": active_key, "Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                raw_audio = base64.b64decode(data["audio_base64"])
                align = data.get("alignment", {})
            except urllib.error.HTTPError as herr:
                if herr.code not in (400, 404, 422):
                    raise
                used_plain = True
        else:
            url_wt = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/with-timestamps"
            req = urllib.request.Request(
                url_wt,
                data=payload,
                headers={"xi-api-key": active_key, "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw_audio = base64.b64decode(data["audio_base64"])
            align = data.get("alignment", {})

        if used_plain:
            url_plain = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
            req_plain = urllib.request.Request(
                url_plain,
                data=payload,
                headers={"xi-api-key": active_key, "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req_plain, timeout=60) as resp:
                raw_audio = resp.read()

        with open(output_audio_path, "wb") as f:
            f.write(raw_audio)

        duration = get_media_duration(output_audio_path)

        chars = align.get("characters", [])
        starts = align.get("character_start_times_seconds", [])
        ends = align.get("character_end_times_seconds", [])

        words: List[TimedWord] = []
        current_word = []
        current_start = None
        current_end = None

        for c, s, e in zip(chars, starts, ends):
            if c.isspace():
                if current_word:
                    words.append(
                        TimedWord(
                            word="".join(current_word),
                            start=round(current_start, 3),
                            end=round(current_end, 3),
                            duration=round(current_end - current_start, 3),
                        )
                    )
                    current_word = []
                    current_start = None
                    current_end = None
            else:
                if current_start is None:
                    current_start = s
                current_end = e
                current_word.append(c)

        if current_word and current_start is not None and current_end is not None:
            words.append(
                TimedWord(
                    word="".join(current_word),
                    start=round(current_start, 3),
                    end=round(current_end, 3),
                    duration=round(current_end - current_start, 3),
                )
            )
        words = [w for w in words if not _EL_TAG_RE.fullmatch(w.word.strip())]

        if not words and duration > 0:
            tokens = text.split()
            if tokens:
                step = duration / len(tokens)
                for idx_t, tok in enumerate(tokens):
                    ws = round(idx_t * step, 3)
                    we = round(min(duration, (idx_t + 1) * step), 3)
                    words.append(TimedWord(word=tok, start=ws, end=we, duration=round(max(0.05, we - ws), 3)))

        is_vertical_short = not allow_unconstrained_duration and (scenes is not None and len(scenes) <= 9)
        if is_vertical_short and duration > 58.5:
            tempo_factor = round(duration / 56.5, 3)
            tempo_factor = min(1.40, max(1.05, tempo_factor))
            temp_tempo = output_audio_path.with_name(f"tempo_{output_audio_path.name}")
            ok = run_ffmpeg(["-i", str(output_audio_path), "-af", f"atempo={tempo_factor}", "-y", str(temp_tempo)])
            if ok and temp_tempo.exists() and temp_tempo.stat().st_size > 1000:
                temp_tempo.replace(output_audio_path)
                new_dur = get_media_duration(output_audio_path)
                print_info(
                    f"⚡ Shorts Tempo Guard: Scaled ElevenLabs audio {tempo_factor:.2f}x "
                    f"({duration:.2f}s -> {new_dur:.2f}s) to guarantee strict 55-58s Shorts compliance."
                )
                duration = new_dur
                time_scale = 1.0 / tempo_factor
                for w in words:
                    w.start = round(w.start * time_scale, 3)
                    w.end = round(w.end * time_scale, 3)
                    w.duration = round(w.duration * time_scale, 3)

        srt_path = output_audio_path.with_suffix(".srt")
        ass_path = output_audio_path.with_suffix(".ass")

        self._export_srt(words, srt_path)
        self._export_karaoke_ass(words, ass_path)

        computed_scene_durations = None
        if scenes:
            computed_scene_durations = compute_scene_durations(scenes, words, duration)

        print_success(
            f"ElevenLabs voiceover generated: {output_audio_path.name} ({duration:.2f}s, {len(words)} words, voice: {voice_id})"
        )
        return TTSResult(
            audio_path=output_audio_path,
            subtitles_srt_path=srt_path,
            subtitles_ass_path=ass_path,
            words=words,
            duration_seconds=duration,
            scene_durations=computed_scene_durations,
        )

    @staticmethod
    def _preprocess_for_naturalness(text: str) -> str:
        """Add subtle punctuation and pauses to make TTS sound more human and less robotic.

        Edge-TTS Neural voices respond to punctuation for natural pacing:
        - Periods, purna viram (।), and commas create breathing pauses
        - Ellipsis (...) creates dramatic pauses
        - Question marks add rising intonation
        - Commas before conjunctions create natural human speech rhythm
        """
        import re
        if not text:
            return ""

        # Normalize dashes to micro-pauses
        text = text.replace(" - ", "... ")
        text = text.replace(" — ", "... ")

        # Ensure space after Devanagari purna viram (।) and punctuation
        text = re.sub(r'([।॥!?.,])(?=[^\s\d])', r'\1 ', text)

        # Conjunction words across English, Hindi (Devanagari), and Hinglish
        break_words = {
            # English
            'and', 'but', 'or', 'that', 'which', 'because', 'when', 'where', 'while', 'so', 'yet', 'then', 'however', 'although', 'actually', 'instead',
            # Hindi (Devanagari)
            'और', 'लेकिन', 'मगर', 'परंतु', 'क्योंकि', 'इसलिए', 'ताकि', 'बल्कि', 'हालांकि', 'जब', 'तब', 'जैसे', 'अगर', 'तो', 'जिसने', 'जिसका', 'जिसके', 'शायद', 'दरअसल',
            # Hinglish
            'aur', 'lekin', 'magar', 'kyunki', 'isliye', 'balki', 'jaise', 'agar', 'toh', 'shayad',
        }

        # Split into sentences considering English and Devanagari full stops
        sentences = re.split(r'(?<=[.!?।॥])\s+', text)
        processed = []
        for sentence in sentences:
            words = sentence.split()
            # If clause is long (>10 words), insert natural breathing commas before conjunctions
            if len(words) > 10:
                new_words = []
                words_since_pause = 0
                for w in words:
                    clean_w = w.lower().strip('.,!?।॥"\'')
                    if clean_w in break_words and words_since_pause >= 5:
                        # Add comma before conjunction if previous word didn't end with punctuation
                        if new_words and not any(new_words[-1].endswith(p) for p in (',', '.', '!', '?', '।', '॥', '...')):
                            new_words[-1] = new_words[-1] + ','
                        words_since_pause = 0
                    else:
                        words_since_pause += 1
                    new_words.append(w)
                sentence = ' '.join(new_words)
            processed.append(sentence)

        result = ' '.join(processed)
        # Clean up any duplicate commas or awkward spaces
        result = re.sub(r',\s*,+', ',', result)
        result = re.sub(r'\s+', ' ', result).strip()
        return result

    def synthesize(
        self,
        text: str,
        output_audio_path: Path,
        voice: Optional[str] = None,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
        width: int = 1080,
        height: int = 1920,
        scenes: Optional[List[Any]] = None,
        allow_unconstrained_duration: bool = False,
        style: Optional[str] = None,
        model_id: Optional[str] = None,
        allow_elevenlabs_fallback: bool = True,
    ) -> TTSResult:
        """Synchronous wrapper to run async synthesis (safe inside running event loops)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as executor:
                future = executor.submit(
                    asyncio.run,
                    self.synthesize_async(
                        text=text,
                        output_audio_path=output_audio_path,
                        voice=voice,
                        rate=rate,
                        pitch=pitch,
                        width=width,
                        height=height,
                        scenes=scenes,
                        allow_unconstrained_duration=allow_unconstrained_duration,
                        style=style,
                        model_id=model_id,
                        allow_elevenlabs_fallback=allow_elevenlabs_fallback,
                    )
                )
                return future.result()

        return asyncio.run(
            self.synthesize_async(
                text=text,
                output_audio_path=output_audio_path,
                voice=voice,
                rate=rate,
                pitch=pitch,
                width=width,
                height=height,
                scenes=scenes,
                allow_unconstrained_duration=allow_unconstrained_duration,
                style=style,
                model_id=model_id,
                allow_elevenlabs_fallback=allow_elevenlabs_fallback,
            )
        )

    async def synthesize_async(
        self,
        text: str,
        output_audio_path: Path,
        voice: Optional[str] = None,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
        width: int = 1080,
        height: int = 1920,
        scenes: Optional[List[Any]] = None,
        allow_unconstrained_duration: bool = False,
        style: Optional[str] = None,
        model_id: Optional[str] = None,
        allow_elevenlabs_fallback: bool = True,
    ) -> TTSResult:
        """Synthesize text into speech and extract word & sentence boundaries."""
        # Resolve auto voice here too, so scheduled/batch paths are safe even when
        # they call TTSEngine directly without passing through DirectorEngine.
        requested_voice = str(voice or "").strip()

        from autotube.voice.voice_cloner import VoiceCloneEngine, is_cloned_voice_id
        if is_cloned_voice_id(requested_voice):
            cloner = VoiceCloneEngine(default_voice=requested_voice)
            return await asyncio.to_thread(
                cloner.synthesize,
                text=text,
                output_audio_path=output_audio_path,
                voice=requested_voice,
                scenes=scenes,
                rate=rate,
                pitch=pitch,
                style=style,
            )

        from autotube.voice.gemini_tts import is_gemini_voice_id
        if is_gemini_voice_id(requested_voice):
            from autotube.voice.gemini_tts import GeminiTTSEngine
            gemini_engine = GeminiTTSEngine()
            return gemini_engine.synthesize(
                text=text,
                output_audio_path=output_audio_path,
                voice=requested_voice,
                scenes=scenes,
                style=style,
                rate=rate or self.rate,
            )

        req_low = requested_voice.lower()
        if req_low in ("voicestudio", "local_voice", "omnivoice", "voicestudio_local", "voicestudio_cosmochro", "cosmochro_calm") or req_low.startswith("voicestudio"):
            from autotube.voice.voicestudio_engine import VoiceStudioEngine
            from autotube.voice.audio_effects import DEFAULT_VOICE_SPEED, normalize_voice_speed
            vs_engine = VoiceStudioEngine()
            return vs_engine.synthesize(
                text=text,
                output_audio_path=output_audio_path,
                voice=requested_voice,
                speed=normalize_voice_speed(rate if rate is not None else self.rate, default=DEFAULT_VOICE_SPEED),
                scenes=scenes,
            )

        if requested_voice.lower() in {"", "auto", "automatic", "smart"}:
            voice = choose_subject_voice("", text, language="auto")
        has_devanagari = sum("\u0900" <= c <= "\u097f" for c in text) >= 5
        _, _, is_explicit_el = parse_elevenlabs_spec(voice, default_model=model_id or "eleven_multilingual_v2")
        # If text is in Devanagari script, an English-only Edge voice will fail in Edge-TTS.
        # Seamlessly auto-switch to an equivalent Hindi catalog voice (unless explicit ElevenLabs).
        if has_devanagari and not is_explicit_el:
            v_key = str(voice or "").lower().strip()
            if v_key.startswith("en_") or any(k in v_key for k in ("christopher", "guy", "aria", "andrew", "ryan")):
                matched_hi = "hi_cinematic_female" if ("female" in v_key or "aria" in v_key) else (
                    "hi_deep_cinematic_male" if "deep" in v_key else "hi_authoritative_male"
                )
                print_warning(
                    f"Narration text contains Devanagari (Hindi) script, which English voice '{voice}' cannot read. "
                    f"Auto-switching voice to '{matched_hi}'."
                )
                voice = matched_hi

        # Smart Hindi Phonetic Normalization (Devanagari, Number Expansion, Acronyms, Loanwords)
        is_hindi_target = has_devanagari or (
            not is_explicit_el and (
                "hi-in" in str(voice or "").lower()
                or str(voice or "").lower().startswith("hi")
                or any(k in str(voice or "").lower() for k in ("hindi", "madhur", "swara", "akashvani"))
            )
        )
        if is_hindi_target:
            from autotube.voice.hindi_normalizer import normalize_hindi_for_tts
            text = normalize_hindi_for_tts(text)
            if scenes:
                for s in scenes:
                    if isinstance(s, dict):
                        if "narration" in s:
                            s["narration"] = normalize_hindi_for_tts(str(s["narration"]))
                        elif "text" in s:
                            s["text"] = normalize_hindi_for_tts(str(s["text"]))
                    elif hasattr(s, "narration") and getattr(s, "narration"):
                        try:
                            s.narration = normalize_hindi_for_tts(str(s.narration))
                        except Exception:
                            pass
                    elif hasattr(s, "text") and getattr(s, "text"):
                        try:
                            s.text = normalize_hindi_for_tts(str(s.text))
                        except Exception:
                            pass

        # Tier 1: ElevenLabs for explicit studio voices (el_*, george, brian, adam, etc.) or raw voice IDs.
        v_key, _, is_explicit_el = parse_elevenlabs_spec(voice, default_model=model_id or "eleven_multilingual_v2")
        raw_elevenlabs_id = bool(v_key) and len(v_key) >= 18 and v_key.isalnum()
        legacy_elevenlabs_alias = v_key in set(ELEVENLABS_VOICES) and not v_key.startswith(("hi_", "en_"))
        use_elevenlabs = bool(self.elevenlabs_api_key) and (is_explicit_el or raw_elevenlabs_id or legacy_elevenlabs_alias)

        # Generic Hindi aliases (like 'madhur'/'swara') must not silently route to English ElevenLabs unless configured.
        if is_hindi_target and not is_explicit_el and not raw_elevenlabs_id:
            use_elevenlabs = bool(
                self.elevenlabs_api_key
                and os.getenv("ELEVENLABS_HINDI_VOICE_ID", "").strip()
            )

        if use_elevenlabs:
            try:
                el_res = await asyncio.to_thread(
                    self._synthesize_elevenlabs,
                    text=text,
                    output_audio_path=output_audio_path,
                    voice=voice,
                    api_key=self.elevenlabs_api_key,
                    scenes=scenes,
                    allow_unconstrained_duration=allow_unconstrained_duration,
                    model_id=model_id,
                    style=style,
                )
                from autotube.voice.audio_effects import normalize_voice_speed, scale_tts_result_speed
                resolved_speed = normalize_voice_speed(rate if rate is not None else self.rate, default=1.0)
                if abs(resolved_speed - 1.0) >= 0.015:
                    el_res = scale_tts_result_speed(el_res, resolved_speed, apply_audio=True)
                return el_res
            except Exception as e:
                if not allow_elevenlabs_fallback:
                    raise
                print_warning(
                    f"ElevenLabs synthesis unavailable or quota reached ({e}). Falling back to native Edge-TTS..."
                )

        profile = get_voice_profile(voice)
        selected_voice = profile.edge_voice_id if profile else (get_voice_id(voice) if voice else self.default_voice)
        # Only auto-fix to Hindi Edge-TTS when:
        # 1. Text has Devanagari AND
        # 2. The resolved Edge voice is English-only (not hi-IN already) AND
        # 3. The original voice wasn't a Gemini/ElevenLabs/clone/explicit voice (those route before this code)
        from autotube.voice.gemini_tts import is_gemini_voice_id as _is_gemini
        _is_non_edge_voice = (
            _is_gemini(str(voice or ""))
            or is_explicit_el
            or raw_elevenlabs_id
            or str(voice or "").startswith(("joker_clone", "clone_"))
        )
        if has_devanagari and not _is_non_edge_voice and "hi-in" not in str(selected_voice or "").lower():
            is_fem = (profile and str(profile.gender or "").lower() == "female") or ("female" in str(voice or "").lower())
            selected_voice = "hi-IN-SwaraNeural" if is_fem else "hi-IN-MadhurNeural"
        is_akashvani = any(k in (voice or "").lower() for k in ("akashvani", "akashwani"))
        is_thanos = any(k in (voice or "").lower() for k in ("thanos", "warlord", "titan")) or any(k in selected_voice.lower() for k in ("roger", "thanos"))
        is_hindi = "hi-IN" in selected_voice or (voice and any(k in voice.lower() for k in ("hi", "hindi", "madhur", "swara", "akashvani")))

        if is_akashvani:
            selected_rate = rate or (self.rate if self.rate != "+0%" else "+4%")
            selected_pitch = pitch or "-14Hz"
        elif is_thanos:
            selected_rate = rate or (self.rate if self.rate != "+0%" else ("-4%" if is_hindi else "-8%"))
            selected_pitch = pitch or ("-25Hz" if is_hindi else "-22Hz")
        elif profile:
            # Use explicit rate if passed, or self.rate if custom tuned, otherwise profile's tuned rate
            selected_rate = rate or (self.rate if self.rate != "+0%" else profile.rate)
            selected_pitch = pitch or profile.pitch
        else:
            selected_rate = rate or (self.rate if self.rate != "+0%" else ("+5%" if is_hindi else "-4%"))
            selected_pitch = pitch or ("-10Hz" if is_hindi else self.pitch)

        output_audio_path.parent.mkdir(parents=True, exist_ok=True)
        print_info(f"Synthesizing voiceover with voice: '{selected_voice}' (Pitch: {selected_pitch}, Rate: {selected_rate})...")

        # Preprocess text for natural breathing pauses and cadence
        processed_text = self._preprocess_for_naturalness(text)

        submaker = edge_tts.SubMaker()
        total_audio_bytes = bytearray()
        raw_boundaries = []
        max_attempts = 3
        last_error = None
        succeeded = False

        for attempt in range(1, max_attempts + 1):
            try:
                # Preserve the resolved voice on every retry. A retry must never silently
                # switch to a different narrator profile.
                curr_voice = selected_voice

                communicate = edge_tts.Communicate(
                    text=processed_text,
                    voice=curr_voice,
                    rate=selected_rate,
                    pitch=selected_pitch,
                )

                submaker = edge_tts.SubMaker()
                total_audio_bytes = bytearray()
                raw_boundaries = []

                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        total_audio_bytes.extend(chunk["data"])
                    elif chunk["type"] in ("WordBoundary", "SentenceBoundary"):
                        submaker.feed(chunk)
                        raw_boundaries.append(chunk)

                if len(total_audio_bytes) < 500:
                    raise RuntimeError("Edge-TTS returned empty or truncated audio stream")

                succeeded = True
                break
            except Exception as e:
                last_error = e
                print_warning(f"Edge-TTS attempt {attempt}/{max_attempts} failed ({e}). Retrying in {attempt * 2}s...")
                await asyncio.sleep(attempt * 2)

        if not succeeded:
            raise RuntimeError(f"Edge-TTS failed after {max_attempts} attempts: {last_error}")

        with open(output_audio_path, "wb") as f:
            f.write(total_audio_bytes)

        # Apply Voice Acoustic Filter (Deep Bass, Cinematic Studio Equalizer, or Subtle Echo)
        audio_filter_to_apply = None
        if is_akashvani:
            audio_filter_to_apply = "aecho=0.85:0.75:100|220:0.35|0.2,equalizer=f=120:width_type=o:width=1.5:g=4,equalizer=f=3500:width_type=o:width=1.2:g=2"
        elif profile and profile.audio_filter:
            audio_filter_to_apply = profile.audio_filter

        if audio_filter_to_apply:
            temp_filtered = output_audio_path.with_name(f"fx_{output_audio_path.name}")
            ok = run_ffmpeg(["-i", str(output_audio_path), "-af", audio_filter_to_apply, str(temp_filtered)])
            if ok and temp_filtered.exists() and temp_filtered.stat().st_size > 1000:
                temp_filtered.replace(output_audio_path)

        # Get authoritative duration using ffmpeg
        duration = get_media_duration(output_audio_path)

        # Convert boundaries to TimedWords.
        # Prefer authoritative WordBoundary events when available. Edge-TTS can emit
        # both WordBoundary and SentenceBoundary events; processing both duplicates
        # spoken tokens and can corrupt scene-cut calculations.
        words: List[TimedWord] = []
        word_boundaries = [b for b in raw_boundaries if b.get("type") == "WordBoundary"]
        sentence_boundaries = [b for b in raw_boundaries if b.get("type") == "SentenceBoundary"]

        if word_boundaries:
            for b in word_boundaries:
                start_sec = b["offset"] / 10_000_000.0
                dur_sec = b["duration"] / 10_000_000.0
                b_text = b["text"].strip()
                if not b_text:
                    continue
                words.append(
                    TimedWord(
                        word=b_text,
                        start=round(start_sec, 3),
                        end=round(start_sec + dur_sec, 3),
                        duration=round(dur_sec, 3),
                    )
                )
        else:
            # SentenceBoundary fallback only when WordBoundary events are unavailable.
            for b in sentence_boundaries:
                start_sec = b["offset"] / 10_000_000.0
                dur_sec = b["duration"] / 10_000_000.0
                sentence_words = b["text"].split()
                if not sentence_words:
                    continue
                total_chars = max(1, sum(len(w) for w in sentence_words))
                current_time = start_sec
                for w in sentence_words:
                    w_dur = dur_sec * (len(w) / total_chars)
                    words.append(
                        TimedWord(
                            word=w,
                            start=round(current_time, 3),
                            end=round(current_time + w_dur, 3),
                            duration=round(w_dur, 3),
                        )
                    )
                    current_time += w_dur

        # Shorts Auto-Tempo Guard (Hard YouTube 60s Ceiling):
        # YouTube Shorts algorithm immediately disqualifies any vertical video that reaches 60.0s.
        # If spoken audio duration exceeds 54.0s, dynamically scale tempo via ffmpeg atempo
        # and scale word timestamps so karaoke subtitles and scene cuts stay 100% frame-perfect!
        is_vertical_short = not allow_unconstrained_duration and ((width < height) or (scenes is not None and len(scenes) <= 9))
        tempo_adjusted = False
        if is_vertical_short and duration > 58.5:
            tempo_factor = round(duration / 56.5, 3)  # Target comfortable 56.5s to fit 55-60s Shorts ceiling
            tempo_factor = min(1.40, max(1.05, tempo_factor))
            temp_tempo = output_audio_path.with_name(f"tempo_{output_audio_path.name}")
            ok = run_ffmpeg(["-i", str(output_audio_path), "-af", f"atempo={tempo_factor}", "-y", str(temp_tempo)])
            if ok and temp_tempo.exists() and temp_tempo.stat().st_size > 1000:
                temp_tempo.replace(output_audio_path)
                new_dur = get_media_duration(output_audio_path)
                print_info(
                    f"⚡ Shorts Tempo Guard: Scaled audio {tempo_factor:.2f}x "
                    f"({duration:.2f}s -> {new_dur:.2f}s) to guarantee strict 55-58s Shorts compliance."
                )
                duration = new_dur
                time_scale = 1.0 / tempo_factor
                for w in words:
                    w.start = round(w.start * time_scale, 3)
                    w.end = round(w.end * time_scale, 3)
                    w.duration = round(w.duration * time_scale, 3)
                tempo_adjusted = True

        # Export SRT and Karaoke ASS
        srt_path = output_audio_path.with_suffix(".srt")
        ass_path = output_audio_path.with_suffix(".ass")

        # Save SRT from SubMaker or scaled words
        if tempo_adjusted:
            self._export_srt(words, srt_path)
        else:
            srt_content = submaker.get_srt()
            if srt_content.strip():
                with open(srt_path, "w", encoding="utf-8") as f:
                    f.write(srt_content)
            else:
                self._export_srt(words, srt_path)

        self._export_karaoke_ass(words, ass_path, width=width, height=height)

        computed_scene_durations = None
        if scenes:
            computed_scene_durations = compute_scene_durations(scenes, words, duration)

        print_success(
            f"Voiceover generated: {output_audio_path.name} ({duration:.2f}s, {len(words)} words)"
        )
        return TTSResult(
            audio_path=output_audio_path,
            subtitles_srt_path=srt_path,
            subtitles_ass_path=ass_path,
            words=words,
            duration_seconds=duration,
            scene_durations=computed_scene_durations,
        )

    def _export_srt(
        self, words: List[TimedWord], srt_path: Path, words_per_chunk: int = 4
    ) -> None:
        """Group words into small readable subtitle chunks and export as SRT."""
        if not words:
            return

        def format_time(seconds: float) -> str:
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            secs = int(seconds % 60)
            millis = int(round((seconds - int(seconds)) * 1000))
            return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"

        lines = []
        chunk_idx = 1
        for i in range(0, len(words), words_per_chunk):
            group = words[i : i + words_per_chunk]
            start_str = format_time(group[0].start)
            end_str = format_time(group[-1].end)
            text_str = " ".join(w.word for w in group)
            lines.append(f"{chunk_idx}\n{start_str} --> {end_str}\n{text_str}\n")
            chunk_idx += 1

        with open(srt_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

    def _export_karaoke_ass(
        self,
        words: List[TimedWord],
        ass_path: Path,
        words_per_line: int = 3,
        width: int = 1080,
        height: int = 1920,
    ) -> None:
        """Export Advanced SubStation Alpha (.ass) with viral Hormozi-style word-by-word karaoke highlighting."""
        if not words:
            return

        def format_ass_time(seconds: float) -> str:
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            secs = int(seconds % 60)
            centis = int(round((seconds - int(seconds)) * 100))
            if centis >= 100:
                centis = 99
            return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"

        # Check if words contain Devanagari (Hindi) characters
        has_devanagari = any(
            any("\u0900" <= c <= "\u097f" for c in w.word) for w in words
        )
        font_name = "Noto Sans Devanagari" if has_devanagari else "Arial"

        is_landscape = width > height
        res_x = 1920 if is_landscape else 1080
        res_y = 1080 if is_landscape else 1920
        font_size = 52 if is_landscape else 68
        margin_v = 110 if is_landscape else 780

        # Safe zone positioning: MarginV 780 for 9:16 Shorts, 110 for 16:9 Landscape Widescreen
        header = f"""[Script Info]
Title: AutoTube Animated Subtitles
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: None
PlayResX: {res_x}
PlayResY: {res_y}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{font_size},&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,3,2,60,60,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        events = []
        for i in range(0, len(words), words_per_line):
            group = words[i : i + words_per_line]
            line_start = group[0].start
            line_end = group[-1].end + 0.1

            karaoke_text = ""
            for w in group:
                duration_cs = max(1, int(round(w.duration * 100)))
                clean_word = (
                    w.word.replace("{", "")
                    .replace("}", "")
                    .strip()
                    .upper()
                )
                karaoke_text += f"{{\\k{duration_cs}}}{clean_word} "

            events.append(
                f"Dialogue: 0,{format_ass_time(line_start)},{format_ass_time(line_end)},Default,,0,0,0,,{karaoke_text.strip()}"
            )

        with open(ass_path, "w", encoding="utf-8") as f:
            f.write(header + "\n".join(events))

    def clamp_duration(
        self,
        tts_res: TTSResult,
        max_seconds: float = 58.5,
        target_seconds: float = 56.5,
        width: int = 1080,
        height: int = 1920,
    ) -> TTSResult:
        """Enforce strict duration ceiling for YouTube Shorts (<60s).
        If audio duration exceeds max_seconds, speeds up audio via ffmpeg atempo filter,
        scales all TimedWord and scene timestamps, and re-exports synchronized subtitles.
        """
        if tts_res.duration_seconds <= max_seconds:
            return tts_res

        speed_factor = tts_res.duration_seconds / target_seconds
        speed_factor = max(speed_factor, 1.05)
        if speed_factor > 1.8:
            raise RuntimeError(
                f"Audio duration ({tts_res.duration_seconds:.1f}s) is too long for YouTube Shorts "
                f"(requires excessive {speed_factor:.2f}x speedup). Script must be under 160 words to qualify for Shorts."
            )

        print_warning(
            f"⚡ Audio duration ({tts_res.duration_seconds:.1f}s) exceeds Shorts safety threshold ({max_seconds:.1f}s). "
            f"Clamping to target {target_seconds:.1f}s using {speed_factor:.2f}x speedup..."
        )

        in_audio = tts_res.audio_path
        clamped_audio = in_audio.parent / f"{in_audio.stem}_clamped{in_audio.suffix}"

        success = run_ffmpeg(
            ["-i", str(in_audio), "-filter:a", f"atempo={speed_factor:.4f}", "-vn", str(clamped_audio)],
            desc="Clamping audio duration for YouTube Shorts compliance",
        )
        if not success or not clamped_audio.exists():
            raise RuntimeError(
                f"Audio duration clamping failed: cannot bring {tts_res.duration_seconds:.1f}s audio under "
                f"the strict Shorts limit ({max_seconds:.1f}s)."
            )

        new_duration = get_media_duration(clamped_audio)
        if new_duration > max_seconds:
            raise RuntimeError(
                f"Clamped audio duration ({new_duration:.1f}s) exceeds strict Shorts limit ({max_seconds:.1f}s). "
                "Render blocked."
            )

        actual_ratio = tts_res.duration_seconds / max(new_duration, 0.1)

        # Scale word timestamps
        scaled_words = []
        for w in tts_res.words:
            scaled_words.append(
                TimedWord(
                    word=w.word,
                    start=round(w.start / actual_ratio, 3),
                    end=round(w.end / actual_ratio, 3),
                    duration=round(w.duration / actual_ratio, 3),
                )
            )

        # Scale scene durations
        scaled_scenes = None
        if tts_res.scene_durations:
            scaled_scenes = [round(d / actual_ratio, 3) for d in tts_res.scene_durations]

        # Re-export subtitles
        srt_path = tts_res.subtitles_srt_path or clamped_audio.with_suffix(".srt")
        ass_path = tts_res.subtitles_ass_path or clamped_audio.with_suffix(".ass")
        self._export_srt(scaled_words, srt_path)
        self._export_karaoke_ass(scaled_words, ass_path, width=width, height=height)

        print_success(
            f"✅ Audio clamped successfully: {tts_res.duration_seconds:.1f}s -> {new_duration:.1f}s (Shorts feed compliant <60s)"
        )

        return TTSResult(
            audio_path=clamped_audio,
            subtitles_srt_path=srt_path,
            subtitles_ass_path=ass_path,
            words=scaled_words,
            duration_seconds=new_duration,
            scene_durations=scaled_scenes,
        )

    def synthesize_dialogue(
        self,
        scenes: List[Any],
        output_audio_path: Path,
        language: str = "en",
    ) -> TTSResult:
        """Synthesize real two-character dialogue interview (Nurse Matilda + Alien Airl)."""
        import subprocess
        import imageio_ffmpeg

        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        output_audio_path.parent.mkdir(parents=True, exist_ok=True)
        is_hindi = language.lower() in ("hi", "hindi")

        # Map speakers to character voices
        if is_hindi:
            voice_map = {
                "nurse": "swara",    # Female Nurse Matilda in Hindi
                "alien": "madhur",   # Alien Airl in Hindi (with telepathic resonance)
                "narrator": "madhur",  # Documentarian Narrator in Hindi (clean broadcast)
            }
        else:
            voice_map = {
                "nurse": "rachel",   # Female Nurse Matilda in English (JennyNeural)
                "alien": "daniel",   # Alien Airl in English (ChristopherNeural with telepathic resonance)
                "narrator": "guy",   # Documentarian Narrator in English (GuyNeural)
            }

        scene_audio_files = []
        scene_durations: List[float] = []
        all_words: List[TimedWord] = []
        scene_events_data = []
        current_time_offset = 0.0

        print_info(f"🎙️ Synthesizing Real Dialogue Interview ({len(scenes)} scenes, {'Hindi' if is_hindi else 'English'})...")

        for idx, scene in enumerate(scenes):
            speaker_raw = getattr(scene, "speaker", "").lower().strip()
            if "narrator" in speaker_raw:
                role = "narrator"
            elif "nurse" in speaker_raw or "matilda" in speaker_raw:
                role = "nurse"
            elif "alien" in speaker_raw or "airl" in speaker_raw:
                role = "alien"
            elif idx % 2 == 0:
                role = "nurse"
            else:
                role = "alien"

            chosen_voice = voice_map.get(role, voice_map.get("alien" if idx % 2 != 0 else "nurse"))
            scene_text = getattr(scene, "narration", "").strip()
            if not scene_text:
                continue

            scene_raw_path = output_audio_path.parent / f"dialogue_scene_{idx:02d}_{role}_raw.mp3"
            scene_final_path = output_audio_path.parent / f"dialogue_scene_{idx:02d}_{role}.mp3"

            print_info(f"  Scene {idx+1}/{len(scenes)} [{role.upper()}]: Speaking with voice '{chosen_voice}'...")
            res = self.synthesize(
                text=scene_text,
                output_audio_path=scene_raw_path,
                voice=chosen_voice,
            )

            # If Alien, apply telepathic mind-resonance filter
            if role == "alien":
                filter_str = "aecho=0.8:0.88:60:0.35,equalizer=f=3000:t=q:w=1:g=2"
                cmd = [
                    ffmpeg_exe, "-y", "-i", str(scene_raw_path),
                    "-af", filter_str,
                    str(scene_final_path),
                ]
                try:
                    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                except Exception:
                    scene_final_path = scene_raw_path
            else:
                if scene_final_path.exists():
                    scene_final_path.unlink()
                scene_raw_path.rename(scene_final_path)

            actual_duration = get_media_duration(scene_final_path)
            scene_durations.append(round(actual_duration, 2))

            # Adjust word timestamps to global timeline
            duration_ratio = (actual_duration / res.duration_seconds) if res.duration_seconds > 0 else 1.0
            scene_timed_words = []
            for w in res.words:
                w_start = current_time_offset + (w.start * duration_ratio)
                w_end = current_time_offset + (w.end * duration_ratio)
                tw = TimedWord(
                    word=w.word,
                    start=round(w_start, 3),
                    end=round(w_end, 3),
                    duration=round(w_end - w_start, 3),
                )
                all_words.append(tw)
                scene_timed_words.append(tw)

            scene_events_data.append((role, scene_timed_words))
            scene_audio_files.append(scene_final_path)
            current_time_offset += actual_duration

        # Concatenate scene audio files into single final audio
        concat_list_file = output_audio_path.parent / f"concat_{output_audio_path.stem}.txt"
        with open(concat_list_file, "w", encoding="utf-8") as f:
            for sf in scene_audio_files:
                f.write(f"file '{sf.resolve().as_posix()}'\n")

        cmd_concat = [
            ffmpeg_exe, "-y", "-f", "concat", "-safe", "0",
            "-i", str(concat_list_file),
            "-c:a", "libmp3lame", "-q:a", "2",
            str(output_audio_path),
        ]
        subprocess.run(cmd_concat, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

        final_duration = get_media_duration(output_audio_path)

        # Export SRT and Dialogue-styled Karaoke ASS
        srt_path = output_audio_path.with_suffix(".srt")
        ass_path = output_audio_path.with_suffix(".ass")
        self._export_srt(all_words, srt_path)
        self._export_dialogue_karaoke_ass(scene_events_data, ass_path)

        # Clean up temporary scene audio slices
        for sf in scene_audio_files:
            try:
                sf.unlink(missing_ok=True)
            except Exception:
                pass
        concat_list_file.unlink(missing_ok=True)

        print_success(
            f"🎬 Real Dual-Voice Interview Audio Generated: {output_audio_path.name} ({final_duration:.2f}s, {len(all_words)} words across {len(scenes)} scenes)"
        )
        return TTSResult(
            audio_path=output_audio_path,
            subtitles_srt_path=srt_path,
            subtitles_ass_path=ass_path,
            words=all_words,
            duration_seconds=final_duration,
            scene_durations=scene_durations,
        )

    def _export_dialogue_karaoke_ass(
        self,
        scene_events_data: List[Any],
        ass_path: Path,
        words_per_line: int = 3,
    ) -> None:
        """Export Advanced SubStation Alpha (.ass) with character-specific styles:
        - Nurse: Crisp White with bright Gold/Cyan highlight
        - Alien: Eerie Neon Green with Cyan highlight
        """
        def format_ass_time(seconds: float) -> str:
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            secs = int(seconds % 60)
            centis = int(round((seconds - int(seconds)) * 100))
            if centis >= 100:
                centis = 99
            return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"

        # Check for Devanagari characters
        has_devanagari = False
        for _, words in scene_events_data:
            if any(any("\u0900" <= c <= "\u097f" for c in w.word) for w in words):
                has_devanagari = True
                break

        font_name = "Noto Sans Devanagari" if has_devanagari else "Arial"

        header = f"""[Script Info]
Title: AutoTube Alien Interview Animated Subtitles
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: None
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},68,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,3,2,60,60,780,1
Style: Nurse,{font_name},68,&H00FFFFFF,&H00FFFF00,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,3,2,60,60,780,1
Style: Alien,{font_name},68,&H0039FF14,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,3,2,60,60,780,1
Style: HUD_REC,Arial,34,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,2,7,50,50,80,1
Style: HUD_TOPSECRET,Arial,30,&H0000D7FF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,2,9,50,50,82,1
Style: HUD_STAMP,Arial,46,&H000000FF,&H000000FF,&H00FFFFFF,&H90000000,-1,0,0,0,100,100,0,0,1,5,3,8,40,40,240,1
Style: HUD_NEXT,Arial,38,&H0000FFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4,2,2,40,40,1180,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        events = []
        
        # Calculate total video duration for permanent HUD overlay
        all_ends = [w.end for _, words in scene_events_data for w in words]
        max_duration = max(all_ends) if all_ends else 70.0
        hud_end_str = format_ass_time(max_duration + 0.5)

        # 1. Permanent Leaked Military HUD (Top-Left REC timestamp & Top-Right Classified watermark)
        events.append(
            f"Dialogue: 1,0:00:00.00,{hud_end_str},HUD_REC,,0,0,0,,{{\\c&H0000FF&}}● {{\\c&HFFFFFF&}}REC  08-JUL-1947"
        )
        events.append(
            f"Dialogue: 1,0:00:00.00,{hud_end_str},HUD_TOPSECRET,,0,0,0,,[TOP SECRET // MAJESTIC-12]"
        )

        # 2. Instant Curiosity Hook: Opening Classified Stamp (First 2.5 seconds)
        events.append(
            f"Dialogue: 2,0:00:00.10,0:00:02.50,HUD_STAMP,,0,0,0,,[ RESTRICTED - EYES ONLY ]"
        )

        # 3. Next Part Teaser & Subscriber CTA (Final 4.5 seconds)
        cta_start = max(0.0, max_duration - 4.5)
        events.append(
            f"Dialogue: 2,{format_ass_time(cta_start)},{hud_end_str},HUD_NEXT,,0,0,0,,🔥 NEXT PART UNLOCKING SOON! SUBSCRIBE 👇"
        )

        # 4. Spoken Dialogue Lines (Dual-Styled Karaoke)
        for role, words in scene_events_data:
            if not words:
                continue
            style_name = "Alien" if role == "alien" else "Nurse"
            prefix = "[AIRL]: " if role == "alien" else "[MATILDA]: "

            for i in range(0, len(words), words_per_line):
                group = words[i : i + words_per_line]
                line_start = group[0].start
                line_end = group[-1].end + 0.1

                karaoke_text = ""
                if i == 0:
                    karaoke_text += f"{prefix}"

                for w in group:
                    duration_cs = max(1, int(round(w.duration * 100)))
                    clean_word = (
                        w.word.replace("{", "")
                        .replace("}", "")
                        .strip()
                        .upper()
                    )
                    karaoke_text += f"{{\\k{duration_cs}}}{clean_word} "

                events.append(
                    f"Dialogue: 0,{format_ass_time(line_start)},{format_ass_time(line_end)},{style_name},,0,0,0,,{karaoke_text.strip()}"
                )

        with open(ass_path, "w", encoding="utf-8") as f:
            f.write(header + "\n".join(events))


