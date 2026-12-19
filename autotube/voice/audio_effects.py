"""Shared studio-grade voice echo and spatial reverb DSP helpers for AutoTube."""

from __future__ import annotations

import hashlib
import inspect
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

import imageio_ffmpeg


DEFAULT_VOICE_SPEED: float = 0.90


def normalize_echo_level(value: Any) -> int:
    """Normalize echo intensity into an integer percentage in ``0..100``."""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, str):
        cleaned = value.strip().lower().replace("%", "")
        if not cleaned or cleaned in {"off", "none", "dry", "false"}:
            return 0
        try:
            num = float(cleaned)
        except ValueError:
            return 0
    else:
        try:
            num = float(value)
        except (TypeError, ValueError):
            return 0

    if num != num:  # NaN guard
        return 0
    return max(0, min(100, int(round(num))))


def build_voice_echo_filter(echo_level: Any, *, include_limiter: bool = True) -> str:
    """Build a multi-tap warm cinema echo FFmpeg filter string for a ``0..100`` level.

    Returns an empty string when ``echo_level <= 0`` so dry narrations incur zero
    re-encoding or filter overhead. Delay 0 is preserved on the direct signal so
    word onset timestamps stay aligned for kinetic subtitles.
    """
    level = normalize_echo_level(echo_level)
    if level <= 0:
        return ""

    ratio = level / 100.0
    in_gain = round(0.94 - 0.14 * ratio, 3)
    out_gain = 0.90

    d1 = int(round(68 + 42 * ratio))
    d2 = int(round(150 + 110 * ratio))
    d3 = int(round(240 + 160 * ratio))

    k1 = round(0.11 + 0.35 * ratio, 3)
    k2 = round(0.06 + 0.24 * ratio, 3)
    k3 = round(0.03 + 0.14 * ratio, 3)

    chain = f"aecho={in_gain}:{out_gain}:{d1}|{d2}|{d3}:{k1}|{k2}|{k3}"
    if include_limiter:
        chain += ",alimiter=limit=-1.2dB"
    return chain


def apply_voice_echo(
    src_path: Path,
    echo_level: Any,
    output_path: Optional[Path] = None,
) -> Path:
    """Apply cinematic vocal echo to ``src_path`` (in-place by default).

    When ``normalize_echo_level(echo_level) == 0``, this is a fast no-op unless
    ``output_path`` differs from ``src_path``.
    """
    src = Path(src_path)
    target = Path(output_path) if output_path is not None else src
    level = normalize_echo_level(echo_level)
    if level <= 0 or not src.exists():
        return src

    af = build_voice_echo_filter(level, include_limiter=True)
    if not af:
        return src

    target.parent.mkdir(parents=True, exist_ok=True)
    ext = target.suffix.lower() or ".mp3"
    tmp = target.with_name(f".echo_{os.getpid()}_{target.stem}{ext}")
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()

    codec_args = (
        ["-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]
        if ext == ".wav"
        else ["-c:a", "libmp3lame", "-b:a", "192k", "-ar", "44100"]
    )
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(src),
        "-af",
        af,
        *codec_args,
        str(tmp),
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if res.returncode == 0 and tmp.exists() and tmp.stat().st_size > 256:
            tmp.replace(target)
            return target
    finally:
        tmp.unlink(missing_ok=True)
    return src


def get_cached_echo_preview_path(dry_audio: Path, echo_level: Any, cache_dir: Path) -> Path:
    """Return a deterministic cached preview path with echo applied when ``echo_level > 0``."""
    level = normalize_echo_level(echo_level)
    dry = Path(dry_audio)
    if level <= 0 or not dry.exists():
        return dry

    stat = dry.stat()
    key = hashlib.md5(f"{dry.resolve()}|{stat.st_mtime_ns}|{stat.st_size}|e{level}".encode()).hexdigest()[:12]
    ext = dry.suffix.lower() or ".mp3"
    out = cache_dir / f"{dry.stem}_echo{level}_{key}{ext}"
    if out.exists() and out.stat().st_size > 256:
        return out
    return apply_voice_echo(dry, level, output_path=out)


def normalize_voice_speed(value: Any, default: float = DEFAULT_VOICE_SPEED) -> float:
    """Normalize a playback/narration speed factor into ``[0.65, 1.50]``."""
    if value is None or isinstance(value, bool):
        num = float(default)
    elif isinstance(value, str):
        cleaned = value.strip().lower().rstrip("x").strip()
        if cleaned.endswith("%"):
            try:
                pct = float(cleaned[:-1].strip())
                num = 1.0 + (pct / 100.0)
            except ValueError:
                num = float(default)
        elif not cleaned or cleaned in {"default", "normal"}:
            num = float(default)
        else:
            try:
                num = float(cleaned)
            except ValueError:
                num = float(default)
    else:
        try:
            num = float(value)
        except (TypeError, ValueError):
            num = float(default)

    if num != num:  # NaN guard
        num = float(default)
    return round(max(0.65, min(1.50, num)), 2)


def speed_to_edge_rate(speed: Any, default: float = 1.0) -> str:
    """Convert numeric speed factor (e.g. ``0.90``) to Edge-TTS rate (``'-10%'``)."""
    s = normalize_voice_speed(speed, default=default)
    pct = int(round((s - 1.0) * 100))
    return f"+{pct}%" if pct >= 0 else f"{pct}%"


def build_voice_speed_filter(speed: Any) -> str:
    """Build an FFmpeg ``atempo`` filter chain for a speed factor, or ``''`` for ~1.0x."""
    s = normalize_voice_speed(speed, default=1.0)
    if abs(s - 1.0) < 0.015:
        return ""
    parts = []
    rem = s
    while rem < 0.5:
        parts.append("atempo=0.5")
        rem /= 0.5
    while rem > 2.0:
        parts.append("atempo=2.0")
        rem /= 2.0
    parts.append(f"atempo={rem:.3f}")
    return ",".join(parts)


def apply_voice_speed_checked(
    src_path: Path,
    speed: Any,
    output_path: Optional[Path] = None,
) -> Tuple[Path, bool]:
    """Apply FFmpeg ``atempo`` to ``src_path`` and return ``(result_path, was_modified)``."""
    src = Path(src_path)
    target = Path(output_path) if output_path is not None else src
    af = build_voice_speed_filter(speed)
    if not af or not src.exists() or src.stat().st_size <= 256:
        return src, False

    target.parent.mkdir(parents=True, exist_ok=True)
    ext = target.suffix.lower() or ".mp3"
    tmp = target.with_name(f".speed_{os.getpid()}_{target.stem}{ext}")
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    codec_args = (
        ["-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]
        if ext == ".wav"
        else ["-c:a", "libmp3lame", "-b:a", "192k", "-ar", "44100"]
    )
    cmd = [ffmpeg, "-y", "-i", str(src), "-af", af, *codec_args, str(tmp)]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if res.returncode == 0 and tmp.exists() and tmp.stat().st_size > 256:
            tmp.replace(target)
            return target, True
    finally:
        tmp.unlink(missing_ok=True)
    return src, False


def apply_voice_speed(
    src_path: Path,
    speed: Any,
    output_path: Optional[Path] = None,
) -> Path:
    """Apply FFmpeg ``atempo`` speed adjustment to ``src_path`` (no-op near 1.0x)."""
    out, _ = apply_voice_speed_checked(src_path, speed, output_path=output_path)
    return out


def scale_tts_result_speed(tts_res: Any, speed: Any, *, apply_audio: bool = True) -> Any:
    """Rescale ``TTSResult`` audio + word timestamps + scene durations to ``speed``."""
    s = normalize_voice_speed(speed, default=1.0)
    if tts_res is None or abs(s - 1.0) < 0.015:
        return tts_res

    audio_path = getattr(tts_res, "audio_path", None)
    if not audio_path:
        return tts_res
    audio_p = Path(audio_path)

    from autotube.utils.ffmpeg_helper import get_media_duration

    old_dur = float(getattr(tts_res, "duration_seconds", 0.0) or 0.0)
    measured_old = get_media_duration(audio_p) if audio_p.exists() else None
    if measured_old and measured_old > 0.05:
        old_dur = float(measured_old)

    modified = not apply_audio
    if apply_audio:
        _, modified = apply_voice_speed_checked(audio_p, s, output_path=audio_p)

    if not modified:
        return tts_res

    measured_new = get_media_duration(audio_p) if audio_p.exists() else None
    if measured_new and old_dur > 0.05 and measured_new > 0.05:
        scale_ratio = float(measured_new) / old_dur
        new_dur = float(measured_new)
    else:
        scale_ratio = 1.0 / s
        new_dur = round(old_dur * scale_ratio, 3)

    tts_res.duration_seconds = round(new_dur, 3)
    words = getattr(tts_res, "words", None) or []
    for w in words:
        try:
            w.start = round(float(w.start) * scale_ratio, 4)
            w.end = round(float(w.end) * scale_ratio, 4)
            if hasattr(w, "duration"):
                w.duration = round(max(0.01, float(w.end) - float(w.start)), 4)
        except Exception:
            pass

    scene_durs = getattr(tts_res, "scene_durations", None)
    if isinstance(scene_durs, list) and scene_durs:
        tts_res.scene_durations = [round(float(d) * scale_ratio, 3) for d in scene_durs]

    return tts_res


def invoke_tts_synthesize(
    synth_fn: Callable[..., Any],
    *,
    text: str,
    output_audio_path: Path,
    voice: Optional[str] = None,
    scenes: Optional[Any] = None,
    voice_speed: Optional[float] = None,
    **extra_kwargs: Any,
) -> Any:
    """Call ``synth_fn`` forwarding only kwargs it accepts; apply speed if callee cannot."""
    # Unwrap unittest.mock side_effect callables so fixed-signature fakes are respected
    sig_target = synth_fn
    mock_side = getattr(synth_fn, "side_effect", None)
    if callable(mock_side):
        sig_target = mock_side

    try:
        sig = inspect.signature(sig_target)
        params = sig.parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        params = {}
        accepts_var_kw = False

    base_kwargs = {
        "text": text,
        "output_audio_path": output_audio_path,
        "voice": voice,
        "scenes": scenes,
    }
    call_kwargs = dict(base_kwargs)
    speed_forwarded = False
    resolved_speed = normalize_voice_speed(voice_speed, default=1.0) if voice_speed is not None else 1.0

    if voice_speed is not None:
        if accepts_var_kw or "voice_speed" in params:
            call_kwargs["voice_speed"] = resolved_speed
            speed_forwarded = True
        elif "speed" in params:
            call_kwargs["speed"] = resolved_speed
            speed_forwarded = True
        elif "rate" in params:
            call_kwargs["rate"] = speed_to_edge_rate(resolved_speed)
            speed_forwarded = True

    for k, v in extra_kwargs.items():
        if accepts_var_kw or k in params:
            call_kwargs[k] = v

    try:
        res = synth_fn(**call_kwargs)
    except TypeError:
        speed_forwarded = False
        res = synth_fn(**base_kwargs)

    if voice_speed is not None and not speed_forwarded and abs(resolved_speed - 1.0) >= 0.015:
        res = scale_tts_result_speed(res, resolved_speed, apply_audio=True)
    return res
