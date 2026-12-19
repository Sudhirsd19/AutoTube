"""Zero-Shot Voice Cloning Engine for AutoTube (Joker Character & Custom Clones).

Extracts BGM-free vocal references via Hugging Face Audio Separation (Demucs /
BS-Roformer / UVR with local FFmpeg speech-filter fallback) and synthesizes
ultra-realistic cloned speech using ResembleAI Chatterbox Turbo (English) and
Chatterbox Multilingual (Hindi & cross-lingual) via HF ZeroGPU (`HF_TOKEN`),
with seamless single-speaker fallback to ElevenLabs / Gemini TTS if HF quota
is exhausted.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import imageio_ffmpeg

from autotube.config import PROJECT_ROOT
from autotube.utils.console import print_info, print_success, print_warning
from autotube.utils.ffmpeg_helper import get_media_duration, run_ffmpeg
from autotube.voice.tts_engine import TimedWord, TTSResult, compute_scene_durations


CLONE_REFS_DIR = PROJECT_ROOT / "assets" / "voice_references"
DEFAULT_JOKER_REF = CLONE_REFS_DIR / "joker_clone_ref.wav"
FALLBACK_CALM_REF = CLONE_REFS_DIR / "cosmochro_calm_ref.mp3"

VOICE_CLONE_PRESETS: Dict[str, Dict[str, Any]] = {
    "joker_clone": {
        "id": "joker_clone",
        "name": "🃏 Joker Clone — Deep Smoky Gravelly Voice (EN & Hindi) ⭐ CLONED",
        "ref_filename": "joker_clone_ref.wav",
        "exaggeration": 0.50,
        "temperature": 0.72,
        "cfg_weight": 0.50,
        "fallback_voice": "el_brian",
    },
    "joker_clone_intense": {
        "id": "joker_clone_intense",
        "name": "🃏 Joker Clone (Intense Dramatic Peaks — Dark Monologue)",
        "ref_filename": "joker_clone_ref.wav",
        "exaggeration": 0.72,
        "temperature": 0.78,
        "cfg_weight": 0.45,
        "fallback_voice": "el_callum",
    },
    "voicestudio_cosmochro": {
        "id": "voicestudio_cosmochro",
        "name": "🖤 CosmoChronicle Calm Clone — Deep Stoic (EN & Hindi) ⭐ CLONED",
        "ref_filename": "cosmochro_calm_ref.mp3",
        "exaggeration": 0.42,
        "temperature": 0.68,
        "cfg_weight": 0.55,
        "fallback_voice": "el_brian",
    },
    "cosmochro_calm": {
        "id": "cosmochro_calm",
        "name": "🖤 CosmoChronicle Calm Clone — Deep Stoic (EN & Hindi) ⭐ CLONED",
        "ref_filename": "cosmochro_calm_ref.mp3",
        "exaggeration": 0.42,
        "temperature": 0.68,
        "cfg_weight": 0.55,
        "fallback_voice": "el_brian",
    },
}


def _clean_slug(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", (raw or "").strip().lower()).strip("_")


def list_custom_cloned_voices() -> List[Dict[str, Any]]:
    """Return built-in and user-uploaded zero-shot cloned voice profiles."""
    items: List[Dict[str, Any]] = []
    for key, meta in VOICE_CLONE_PRESETS.items():
        ref_path = CLONE_REFS_DIR / meta["ref_filename"]
        items.append({
            "id": key,
            "name": meta["name"],
            "lang": "English/Hindi",
            "gender": "Male",
            "is_hindi": True,
            "is_cloned": True,
            "ref_path": str(ref_path),
            "ref_ready": ref_path.exists() or FALLBACK_CALM_REF.exists(),
        })

    if CLONE_REFS_DIR.exists():
        for p in sorted(CLONE_REFS_DIR.glob("custom_clone_*_ref.wav")):
            slug = p.stem.replace("_ref", "")
            pretty = slug.replace("custom_clone_", "").replace("_", " ").title()
            items.append({
                "id": slug,
                "name": f"🎙️ {pretty} — Custom Cloned Voice (EN & Hindi)",
                "lang": "English/Hindi",
                "gender": "Custom",
                "is_hindi": True,
                "is_cloned": True,
                "ref_path": str(p),
                "ref_ready": True,
            })
    return items


def is_cloned_voice_id(voice_id: Optional[str]) -> bool:
    """Return True if voice_id refers to a cloned voice profile."""
    clean = (voice_id or "").strip().lower()
    if not clean:
        return False
    if clean in ("joker_clone", "joker_clone_intense"):
        return True
    if clean.startswith(("custom_clone_", "clone:")):
        return True
    if clean in ("joker_voice", "joker_cloned"):
        return True
    return (CLONE_REFS_DIR / f"{_clean_slug(clean)}_ref.wav").exists()


def resolve_clone_spec(voice_id: Optional[str]) -> Dict[str, Any]:
    """Resolve reference audio path & synthesis tuning for a cloned voice ID."""
    raw = (voice_id or "joker_clone").strip()
    low = raw.lower()
    if low.startswith("clone:"):
        raw = raw.split(":", 1)[1].strip()
        low = raw.lower()
    if low in ("joker_voice", "joker_cloned"):
        low = "joker_clone"

    preset = VOICE_CLONE_PRESETS.get(low)
    if preset:
        ref_path = CLONE_REFS_DIR / preset["ref_filename"]
        if not ref_path.exists() and FALLBACK_CALM_REF.exists():
            ref_path = FALLBACK_CALM_REF
        return {**preset, "ref_path": ref_path}

    slug = _clean_slug(low)
    candidates = [
        CLONE_REFS_DIR / f"{slug}_ref.wav",
        CLONE_REFS_DIR / f"custom_clone_{slug}_ref.wav",
        CLONE_REFS_DIR / f"{slug}.wav",
        CLONE_REFS_DIR / f"{slug}.mp3",
    ]
    ref_path = next((p for p in candidates if p.exists()), None)
    if ref_path is None:
        ref_path = DEFAULT_JOKER_REF if DEFAULT_JOKER_REF.exists() else FALLBACK_CALM_REF
    return {
        "id": slug or "joker_clone",
        "name": f"Cloned ({raw})",
        "ref_path": ref_path,
        "exaggeration": 0.50,
        "temperature": 0.72,
        "cfg_weight": 0.50,
        "fallback_voice": "el_brian",
    }


def _find_clean_cut_duration(ffmpeg_exe: str, wav_path: Path, target_seconds: float = 15.5) -> float:
    """Pick a trailing silence gap near target_seconds so the reference clip never cuts mid-word."""
    dur = float(get_media_duration(wav_path) or 0.0)
    if dur <= 0.5 or dur <= target_seconds:
        return dur or target_seconds
    try:
        proc = subprocess.run(
            [ffmpeg_exe, "-i", str(wav_path), "-af", "silencedetect=n=-34dB:d=0.22", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        mids: List[float] = []
        starts: List[float] = []
        for line in proc.stderr.splitlines():
            m_s = re.search(r"silence_start:\s*([0-9.]+)", line)
            m_e = re.search(r"silence_end:\s*([0-9.]+)", line)
            if m_s:
                starts.append(float(m_s.group(1)))
            if m_e and starts:
                mid = (starts[-1] + float(m_e.group(1))) * 0.5
                if 8.0 <= mid <= min(dur, target_seconds + 3.5):
                    mids.append(mid)
        if mids:
            return min(mids, key=lambda x: abs(x - target_seconds))
    except Exception:
        pass
    return min(dur, target_seconds)


def isolate_clean_vocal_reference(
    source_audio_path: Path,
    output_ref_path: Path,
    max_seconds: float = 15.5,
    hf_token: Optional[str] = None,
) -> Path:
    """Strip background music/reverb from an uploaded clip and save a clean 24kHz mono WAV ref."""
    src = Path(source_audio_path)
    if not src.exists():
        raise FileNotFoundError(f"Reference audio file not found: {src}")

    output_ref_path = Path(output_ref_path)
    output_ref_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    token = (hf_token or os.getenv("HF_TOKEN") or "").strip() or None

    isolated_raw: Optional[Path] = None
    temp_work = output_ref_path.with_suffix(".sep_tmp.wav")

    # Convert arbitrary input (.mp3/.m4a/.mp4) to clean PCM WAV first for separation
    subprocess.run(
        [ffmpeg_exe, "-y", "-i", str(src), "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(temp_work)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    sep_input = temp_work if temp_work.exists() and temp_work.stat().st_size > 1000 else src

    try:
        from gradio_client import Client, handle_file

        # Try Dereverb + Vocal separation first, then BS-Roformer fallback
        for space_id, kwargs, api_name in (
            (
                "r3gm/Audio_separator",
                {
                    "media_file": handle_file(str(sep_input)),
                    "stem": ["vocal"],
                    "main": True,
                    "dereverb": True,
                    "vocal_effects": False,
                    "background_effects": False,
                    "target_format": "WAV",
                },
                "/sound_separate",
            ),
            (
                "hugging-apps/bs-roformer-leap-audio-separator",
                {
                    "audio_file": handle_file(str(sep_input)),
                    "variant": "Standard — Vocals",
                },
                "/separate",
            ),
        ):
            try:
                client = Client(space_id, token=token, verbose=False)
                res = client.predict(api_name=api_name, **kwargs)
                candidate = res[0] if isinstance(res, (list, tuple)) and res else res
                if isinstance(candidate, dict):
                    candidate = candidate.get("path") or candidate.get("url")
                if candidate and Path(str(candidate)).exists():
                    isolated_raw = Path(str(candidate))
                    print_success(f"Isolated dry studio vocals via {space_id}")
                    break
            except Exception as sep_err:
                print_warning(f"Vocal separation via {space_id} skipped: {sep_err}")
    except Exception:
        pass

    clean_src = isolated_raw if isolated_raw else sep_input
    full_mono = output_ref_path.with_suffix(".full_mono.wav")
    subprocess.run(
        [
            ffmpeg_exe, "-y", "-i", str(clean_src),
            "-af", "highpass=f=65" + ("" if isolated_raw else ",pan=mono|c0=0.5*FL+0.5*FR,afftdn=nf=-22"),
            "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(full_mono),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    cut_dur = _find_clean_cut_duration(ffmpeg_exe, full_mono, target_seconds=max_seconds)
    subprocess.run(
        [
            ffmpeg_exe, "-y", "-ss", "0.0", "-t", f"{cut_dur:.3f}",
            "-i", str(full_mono), "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le",
            str(output_ref_path),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    for tmp in (temp_work, full_mono):
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
    return output_ref_path


def _split_speech_chunks(text: str, max_chars: int = 230) -> List[str]:
    """Split narration into sentence/clause chunks <= max_chars for stable zero-shot cloning."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    sentences = [s.strip() for s in re.split(r"(?<=[.!?।॥])\s+", cleaned) if s.strip()]
    chunks: List[str] = []
    cur = ""
    for sent in sentences:
        if len(sent) > max_chars:
            if cur:
                chunks.append(cur)
                cur = ""
            parts = [p.strip() for p in re.split(r"(?<=[,;:])\s+", sent) if p.strip()]
            sub = ""
            for part in parts:
                if len(part) > max_chars:
                    if sub:
                        chunks.append(sub)
                        sub = ""
                    words = part.split()
                    wbuf = ""
                    for w in words:
                        cand = f"{wbuf} {w}".strip() if wbuf else w
                        if len(cand) > max_chars and wbuf:
                            chunks.append(wbuf)
                            wbuf = w
                        else:
                            wbuf = cand
                    if wbuf:
                        chunks.append(wbuf)
                elif sub and len(sub) + 1 + len(part) > max_chars:
                    chunks.append(sub)
                    sub = part
                else:
                    sub = f"{sub} {part}".strip() if sub else part
            if sub:
                chunks.append(sub)
        elif cur and len(cur) + 1 + len(sent) > max_chars:
            chunks.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip() if cur else sent
    if cur:
        chunks.append(cur)
    return chunks


def _download_or_copy_result(result_item: Any, dest_path: Path) -> bool:
    if isinstance(result_item, (list, tuple)) and result_item:
        result_item = result_item[0]
    if isinstance(result_item, dict):
        result_item = result_item.get("path") or result_item.get("url")
    if not result_item:
        return False
    val = str(result_item)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if val.startswith(("http://", "https://")):
        urllib.request.urlretrieve(val, str(dest_path))
        return dest_path.exists() and dest_path.stat().st_size > 400
    src = Path(val)
    if src.exists() and src.stat().st_size > 400:
        shutil.copy2(src, dest_path)
        return True
    return False


def _parse_rate_multiplier(rate: Optional[str]) -> float:
    if not rate:
        return 1.0
    m = re.match(r"^([+-]?\d+(?:\.\d+)?)%$", str(rate).strip())
    if not m:
        return 1.0
    pct = float(m.group(1))
    return max(0.84, min(1.25, 1.0 + pct / 100.0))


class VoiceCloneEngine:
    """Zero-shot voice cloning synthesizer backed by HF Chatterbox / OmniVoice & local VoiceStudio."""

    def __init__(self, default_voice: str = "joker_clone"):
        self.default_voice = default_voice or "joker_clone"
        self.hf_token = (os.getenv("HF_TOKEN") or "").strip() or None

    def synthesize(
        self,
        text: str,
        output_audio_path: Path,
        voice: Optional[str] = None,
        scenes: Optional[List[Dict[str, Any]]] = None,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
        style: Optional[str] = None,
        language: Optional[str] = None,
        allow_fallback: bool = True,
    ) -> TTSResult:
        """Synthesize narration in the target cloned voice (English or Hindi)."""
        output_audio_path = Path(output_audio_path)
        output_audio_path.parent.mkdir(parents=True, exist_ok=True)
        spec = resolve_clone_spec(voice or self.default_voice)
        ref_path: Path = spec["ref_path"]
        if not ref_path or not ref_path.exists():
            raise RuntimeError(f"Cloned voice reference file missing: {ref_path}")

        # Preserve native Chatterbox-Turbo paralinguistic cues ([sigh], [gasp], [chuckle]) cleanly
        # while stripping them from captions, word timings, and non-turbo models.
        _PARA_RE = re.compile(r"\[(?:sigh|sighs|gasp|chuckle|cough|groan)\]", re.IGNORECASE)
        raw_input_text = (text or "").strip()
        if not raw_input_text:
            raise ValueError("Cannot synthesize empty narration text.")
        clean_text = re.sub(r"\s{2,}", " ", _PARA_RE.sub(" ", raw_input_text)).strip()
        if not clean_text:
            raise ValueError("Cannot synthesize empty narration text.")

        has_devanagari = sum("\u0900" <= c <= "\u097f" for c in clean_text) >= 3
        is_hindi = bool(language and language.lower().startswith("hi")) or has_devanagari
        if is_hindi:
            try:
                from autotube.voice.hindi_normalizer import normalize_hindi_for_tts
                clean_text = normalize_hindi_for_tts(clean_text)
            except Exception:
                pass

        # Mood-aware exaggeration / pace mapping from dynamic_director
        style_low = (style or "").lower()
        exaggeration = float(spec.get("exaggeration", 0.50))
        is_sigh_mood = "[sigh" in raw_input_text.lower() or "sigh" in style_low or "vulnerable" in style_low or "sad" in style_low
        if any(k in style_low for k in ("whisper", "soft", "hushed", "quiet", "intimate")):
            exaggeration = 0.28
        elif is_sigh_mood:
            exaggeration = 0.34
        elif "calm" in style_low or "brooding" in style_low:
            exaggeration = min(exaggeration, 0.44)
        elif any(k in style_low for k in ("commanding", "forceful", "sharp", "punch", "intense")):
            exaggeration = max(exaggeration, 0.72)

        speed_mult = _parse_rate_multiplier(rate)
        pitch_hz = 0
        if pitch:
            pm = re.search(r"([+-]?\d+)", str(pitch))
            if pm:
                pitch_hz = max(-10, min(10, int(pm.group(1))))

        # Normalize inline cue token syntax cleanly for Chatterbox-Turbo ([sighs] -> [sigh])
        turbo_text = re.sub(r"\[sighs\]", "[sigh]", raw_input_text, flags=re.IGNORECASE)
        if is_sigh_mood and not is_hindi and "[sigh]" not in turbo_text.lower():
            turbo_text = f"[sigh] {clean_text}"

        chunks = _split_speech_chunks(clean_text, max_chars=230)
        turbo_chunks = _split_speech_chunks(turbo_text, max_chars=240) if not is_hindi else chunks
        if len(turbo_chunks) != len(chunks):
            turbo_chunks = chunks
            if is_sigh_mood and not is_hindi and "[sigh]" not in turbo_chunks[0].lower():
                turbo_chunks[0] = f"[sigh] {turbo_chunks[0]}"

        print_info(
            f"🃏 Synthesizing Cloned Voice '{spec['id']}' ({'Hindi' if is_hindi else 'English'}, "
            f"{len(chunks)} chunk(s), exag={exaggeration:.2f})..."
        )

        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        temp_dir = output_audio_path.parent / f".clone_tmp_{int(time.time() * 1000)}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        chunk_wavs: List[Path] = []

        try:
            from gradio_client import Client, handle_file

            client_en_turbo = None
            client_en_expressive = None
            client_multi = None
            use_expressive_en = exaggeration >= 0.60

            for idx, chunk_text in enumerate(chunks):
                turbo_chunk = turbo_chunks[idx] if idx < len(turbo_chunks) else chunk_text
                raw_dl = temp_dir / f"chunk_{idx:02d}_raw.wav"
                norm_wav = temp_dir / f"chunk_{idx:02d}_norm.wav"
                ok = False
                last_err: Optional[Exception] = None

                if is_hindi:
                    try:
                        if client_multi is None:
                            client_multi = Client("ResembleAI/Chatterbox-Multilingual-TTS", token=self.hf_token, verbose=False)
                        res = client_multi.predict(
                            text_input=chunk_text,
                            language_id="hi",
                            audio_prompt_path_input=handle_file(str(ref_path)),
                            exaggeration_input=exaggeration,
                            temperature_input=float(spec.get("temperature", 0.72)),
                            seed_num_input=42 + idx,
                            cfgw_input=float(spec.get("cfg_weight", 0.50)),
                            api_name="/generate_tts_audio",
                        )
                        ok = _download_or_copy_result(res, raw_dl)
                    except Exception as e:
                        last_err = e
                else:
                    # Try primary English cloner (Expressive Chatterbox for dramatic intensity, Turbo for sighs/whispers/calm)
                    order = (
                        ("expressive", "turbo") if (use_expressive_en and not is_sigh_mood) else ("turbo", "expressive")
                    )
                    for mode in order:
                        try:
                            if mode == "turbo":
                                if client_en_turbo is None:
                                    client_en_turbo = Client("ResembleAI/chatterbox-turbo-demo", token=self.hf_token, verbose=False)
                                res = client_en_turbo.predict(
                                    text=turbo_chunk,
                                    audio_prompt_path=handle_file(str(ref_path)),
                                    temperature=float(spec.get("temperature", 0.72)),
                                    seed_num=42 + idx,
                                    min_p=0.0,
                                    top_p=0.95,
                                    top_k=1000,
                                    repetition_penalty=1.2,
                                    norm_loudness=True,
                                    api_name="/generate",
                                )
                            else:
                                if client_en_expressive is None:
                                    client_en_expressive = Client("ResembleAI/Chatterbox", token=self.hf_token, verbose=False)
                                res = client_en_expressive.predict(
                                    text_input=chunk_text,
                                    audio_prompt_path_input=handle_file(str(ref_path)),
                                    exaggeration_input=exaggeration,
                                    temperature_input=float(spec.get("temperature", 0.75)),
                                    seed_num_input=42 + idx,
                                    cfgw_input=float(spec.get("cfg_weight", 0.50)),
                                    vad_trim_input=False,
                                    api_name="/generate_tts_audio",
                                )
                            ok = _download_or_copy_result(res, raw_dl)
                            if ok:
                                break
                        except Exception as e:
                            last_err = e

                if not ok:
                    raise RuntimeError(f"Cloned voice synthesis failed on chunk {idx + 1}: {last_err}")

                af_parts = ["highpass=f=60"]
                # Subtle organic pitch inflection for whispers/sighs/peaks without losing speaker identity
                if abs(pitch_hz) >= 1:
                    pitch_factor = max(0.95, min(1.05, 1.0 + (pitch_hz * 0.004)))
                    inv_tempo = speed_mult / pitch_factor
                    af_parts.append(f"asetrate=48000*{pitch_factor:.4f},aresample=48000,atempo={inv_tempo:.3f}")
                elif abs(speed_mult - 1.0) > 0.02:
                    af_parts.append(f"atempo={speed_mult:.3f}")
                subprocess.run(
                    [
                        ffmpeg_exe, "-y", "-i", str(raw_dl),
                        "-ar", "48000", "-ac", "2",
                        "-af", ",".join(af_parts),
                        "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
                        str(norm_wav),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                )
                chunk_wavs.append(norm_wav)

            if len(chunk_wavs) == 1:
                src_final = chunk_wavs[0]
            else:
                list_file = temp_dir / "concat.txt"
                list_file.write_text(
                    "\n".join(f"file '{p.resolve().as_posix()}'" for p in chunk_wavs) + "\n",
                    encoding="utf-8",
                )
                src_final = temp_dir / "stitched.wav"
                run_ffmpeg(
                    ["-f", "concat", "-safe", "0", "-i", str(list_file), "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(src_final)],
                    desc="Stitching cloned voice segments",
                )

            is_wav = output_audio_path.suffix.lower() == ".wav"
            codec_args = (
                ["-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]
                if is_wav
                else ["-c:a", "libmp3lame", "-b:a", "192k", "-ar", "48000"]
            )
            run_ffmpeg(["-i", str(src_final), *codec_args, str(output_audio_path)], desc="Encoding cloned Joker voiceover")

            duration = float(get_media_duration(output_audio_path) or 0.0)
            if duration <= 0.1:
                raise RuntimeError("Cloned voice output audio was empty.")

            words = self._build_word_timings(clean_text, duration)
            scene_durations = compute_scene_durations(scenes, words, duration) if scenes else None

            from autotube.voice.tts_engine import TTSEngine
            tts_helper = TTSEngine()
            srt_path = output_audio_path.with_suffix(".srt")
            ass_path = output_audio_path.with_suffix(".ass")
            try:
                tts_helper._export_srt(words, srt_path)
                tts_helper._export_karaoke_ass(words, ass_path)
            except Exception:
                pass

            print_success(f"✅ Cloned Voice '{spec['id']}' ready ({duration:.2f}s): {output_audio_path.name}")
            return TTSResult(
                audio_path=output_audio_path,
                subtitles_srt_path=srt_path if srt_path.exists() else None,
                subtitles_ass_path=ass_path if ass_path.exists() else None,
                words=words,
                duration_seconds=duration,
                scene_durations=scene_durations,
            )

        except Exception as exc:
            if not allow_fallback:
                raise
            fallback_voice = str(spec.get("fallback_voice") or "el_brian")
            print_warning(
                f"Cloned voice unavailable ({exc}). Seamlessly falling back to '{fallback_voice}'..."
            )
            from autotube.voice.tts_engine import TTSEngine
            fallback_tts = TTSEngine(default_voice=fallback_voice)
            return fallback_tts.synthesize(
                text=clean_text,
                output_audio_path=output_audio_path,
                voice=fallback_voice,
                scenes=scenes,
                rate=rate,
                pitch=pitch,
            )
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    @staticmethod
    def _build_word_timings(text: str, total_duration: float) -> List[TimedWord]:
        raw_tokens = text.split()
        if not raw_tokens or total_duration <= 0:
            return []
        weights = [max(2.0, float(len(re.sub(r"[^\w]", "", w)))) for w in raw_tokens]
        total_w = sum(weights) or float(len(raw_tokens))
        cursor = 0.0
        timed: List[TimedWord] = []
        for idx, (tok, wgt) in enumerate(zip(raw_tokens, weights)):
            dur = (total_duration - cursor) if idx == len(raw_tokens) - 1 else (total_duration * (wgt / total_w))
            dur = max(0.05, round(dur, 3))
            end = round(min(total_duration, cursor + dur), 3)
            timed.append(TimedWord(word=tok, start=round(cursor, 3), end=end, duration=round(max(0.05, end - cursor), 3)))
            cursor = end
        return timed
