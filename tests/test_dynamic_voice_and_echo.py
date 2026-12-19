"""Tests for Voice Echo DSP and Script-Aware Dynamic Voice Delivery (Silent / Normal / High)."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import imageio_ffmpeg
from fastapi.testclient import TestClient

from autotube.config import PROJECT_ROOT
from autotube.utils.ffmpeg_helper import get_media_duration
from autotube.voice.audio_effects import (
    apply_voice_echo,
    build_voice_echo_filter,
    normalize_echo_level,
)
from autotube.voice.dynamic_director import (
    analyze_script_dynamics,
    build_mood_audio_filter,
    normalize_dynamics_mode,
    strip_delivery_tags,
    synthesize_dynamic_narration,
)
from autotube.voice.tts_engine import TimedWord, TTSResult
from autotube.web.app import app


def _make_sine_wav(path: Path, seconds: float = 0.8, freq: int = 240) -> Path:
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    codec_args = (
        ["-c:a", "libmp3lame", "-b:a", "128k", "-ar", "44100", "-ac", "2"]
        if Path(path).suffix.lower() == ".mp3"
        else ["-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]
    )
    subprocess.run(
        [
            ffmpeg, "-y",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds:.2f}",
            *codec_args,
            str(path),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return path


def test_echo_helpers_and_real_ffmpeg(tmp_path):
    """Echo normalizer, filter builder, and FFmpeg processing behave cleanly."""
    assert normalize_echo_level(None) == 0
    assert normalize_echo_level(True) == 0
    assert normalize_echo_level("off") == 0
    assert normalize_echo_level("45%") == 45
    assert normalize_echo_level(150) == 100

    assert build_voice_echo_filter(0) == ""
    f_mid = build_voice_echo_filter(40)
    assert "aecho=" in f_mid and "alimiter=" in f_mid
    f_no_lim = build_voice_echo_filter(40, include_limiter=False)
    assert "aecho=" in f_no_lim and "alimiter=" not in f_no_lim

    wav = _make_sine_wav(tmp_path / "dry.wav", seconds=1.0)
    out = tmp_path / "wet.wav"
    apply_voice_echo(wav, 50, output_path=out)
    assert out.exists() and out.stat().st_size > 10_000
    assert (get_media_duration(out) or 0.0) >= 0.9


def test_script_dynamics_analysis_and_tag_stripping():
    """Analyze English/Hindi scripts and inline tags while keeping caption text tag-free."""
    assert normalize_dynamics_mode(None) == "off"
    assert normalize_dynamics_mode("off") == "off"
    assert normalize_dynamics_mode("auto") == "cinematic"
    assert normalize_dynamics_mode("dramatic") == "dramatic"

    tagged = (
        "[high] Most people talk too fast! [/high] [pause:0.6] "
        "[whisper] Listen closely to silence... [/whisper] [pause:0.5] "
        "[high] Never give away your plan! [/high]"
    )
    clean = strip_delivery_tags(tagged)
    assert "[" not in clean and "]" not in clean
    assert "Most people talk too fast!" in clean
    assert "Never give away your plan!" in clean

    plan = analyze_script_dynamics(tagged, mode="cinematic", language="en")
    assert plan.used_explicit_tags is True
    assert len(plan.beats) == 3
    assert [b.mood for b in plan.beats] == ["high", "whisper", "high"]
    assert plan.beats[1].pause_before == 0.6
    assert plan.beats[2].pause_before == 0.5

    # Automatic bilingual Hindi/English classification
    en_auto = analyze_script_dynamics(
        "Most people respect your loud voice! Wait. Nobody notices the quiet person in the dark... Until silence destroys their ego.",
        mode="dramatic",
        language="en",
    )
    assert en_auto.has_dynamics is True
    assert en_auto.beats[0].mood == "high"
    assert any(b.mood == "whisper" for b in en_auto.beats)
    assert en_auto.beats[-1].mood == "high"
    assert any(b.pause_before >= 0.3 for b in en_auto.beats)

    hi_auto = analyze_script_dynamics(
        "ज़्यादातर लोग सबसे बड़ी गलती यहीं करते हैं! ध्यान से सुनो, असली ताकत खामोशी में छुपी होती है। कभी मत भूलना!",
        mode="cinematic",
        language="hi",
    )
    assert hi_auto.has_dynamics is True
    assert hi_auto.beats[0].mood == "high"
    assert any(b.mood == "whisper" for b in hi_auto.beats)
    assert hi_auto.beats[-1].mood == "high"
    assert "volume=-4.2dB" in build_mood_audio_filter("whisper", "cinematic")
    assert "volume=+2.0dB" in build_mood_audio_filter("high", "cinematic")


def test_dynamic_synthesis_stitches_pauses_and_shifts_word_timings(tmp_path):
    """Per-beat synthesis splices dramatic silences and accurately offsets TimedWord timestamps."""
    tagged = (
        "[high] Strike first. [/high] [pause:0.6] "
        "[whisper] Stay quiet in shadows. [/whisper]"
    )
    calls = []

    def fake_beat_synth(text, output_audio_path, voice=None, rate=None, pitch=None, **kwargs):
        calls.append({"text": text, "rate": rate, "pitch": pitch})
        freq = 320 if len(calls) == 1 else 180
        _make_sine_wav(Path(output_audio_path), seconds=0.65, freq=freq)
        tokens = text.split()
        words = [
            TimedWord(word=tok, start=round(i * 0.2, 3), end=round((i + 1) * 0.2, 3), duration=0.2)
            for i, tok in enumerate(tokens)
        ]
        return TTSResult(
            audio_path=Path(output_audio_path),
            words=words,
            duration_seconds=0.65,
        )

    out_wav = tmp_path / "dynamic_final.wav"
    res = synthesize_dynamic_narration(
        text=tagged,
        output_audio_path=out_wav,
        voice="en_deep_cinematic_male",
        dynamics_mode="cinematic",
        language="en",
        synth_callable=fake_beat_synth,
    )

    assert len(calls) == 2
    assert out_wav.exists()
    # Two ~0.65s beats + 0.60s dramatic pause
    assert res.duration_seconds >= 1.5
    # Words in the 2nd beat ("Stay", "quiet", ...) must start AFTER beat 1 + 0.6s pause
    stay_word = next(w for w in res.words if w.word == "Stay")
    assert stay_word.start >= 1.0


def test_dynamic_synthesis_single_speaker_consistency_on_gemini_429(tmp_path, monkeypatch):
    """If Gemini fails/rate-limits on beat 2, ALL beats cleanly switch to ONE Edge voice without mixing."""
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")
    edge_calls = []

    def fake_gemini_synth(self, text, output_audio_path, voice=None, scenes=None, style=None, allow_edge_fallback=True):
        assert allow_edge_fallback is False
        if len(edge_calls) == 0 and "first" in text.lower():
            # Succeed on beat 0
            wav = _make_sine_wav(Path(output_audio_path), seconds=0.5)
            return TTSResult(
                audio_path=wav,
                words=[TimedWord(word="First", start=0.0, end=0.4, duration=0.4)],
                duration_seconds=0.5,
            )
        raise RuntimeError("Gemini Flash TTS unavailable (Model 429)")

    def fake_edge_synth(self, text, output_audio_path, voice=None, rate=None, pitch=None, **kwargs):
        edge_calls.append({"voice": voice, "text": text, "rate": rate, "pitch": pitch})
        wav = _make_sine_wav(Path(output_audio_path), seconds=0.5)
        return TTSResult(
            audio_path=wav,
            words=[TimedWord(word=w, start=round(i * 0.1, 2), end=round((i + 1) * 0.1, 2), duration=0.1) for i, w in enumerate(text.split())],
            duration_seconds=0.5,
        )

    out_mp3 = tmp_path / "consistent.mp3"
    with patch("autotube.voice.gemini_tts.GeminiTTSEngine.synthesize", fake_gemini_synth), \
         patch("autotube.voice.tts_engine.TTSEngine.synthesize", fake_edge_synth):
        res = synthesize_dynamic_narration(
            text="[high] First beat now! [/high] [pause:0.4] [whisper] Quiet second beat here. [/whisper]",
            output_audio_path=out_mp3,
            voice="Algenib",
            dynamics_mode="cinematic",
            language="en",
        )

    assert len(edge_calls) == 2
    assert len({c["voice"] for c in edge_calls}) == 1
    assert out_mp3.exists() and res.duration_seconds > 1.0


def test_web_api_and_autopilot_persist_and_forward_echo_and_dynamics(tmp_path, monkeypatch):
    """Web endpoints, UI HTML, and AutoPilot forward voice_echo and voice_dynamics consistently."""
    import autotube.scheduler.autopilot as autopilot_mod
    import autotube.web.app as web_app_mod
    from autotube.scheduler.autopilot import AutoPilot

    client = TestClient(app)
    r_an = client.post(
        "/api/director/analyze_dynamics",
        json={
            "script_text": "Stop trusting everyone! Keep silent about your moves... Watch them panic!",
            "mode": "dramatic",
            "language": "en",
        },
    )
    assert r_an.status_code == 200
    body = r_an.json()
    assert body["success"] is True
    assert len(body["beats"]) >= 2

    html = (PROJECT_ROOT / "autotube" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    for marker in (
        'id="slot-echo-${slot.id}"',
        'id="slot-dynamics-${slot.id}"',
        'id="slider-voice-echo"',
        'id="studio-voice-dynamics"',
        'id="vedic-voice-echo"',
        'id="vedic-voice-dynamics"',
        "analyzeScriptVoiceBeats",
    ):
        assert marker in html, f"Missing UI control marker: {marker}"

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    tmp_slots_file = cfg_dir / "slots_config.json"
    saved_slots = [
        {
            "id": "slot_1",
            "hour": 9,
            "minute": 0,
            "tz": "EST",
            "niche": "Daily Rotating Dark Mindset (Day-Wise)",
            "language": "English",
            "channel": "english",
            "voice": "Algenib",
            "voice_echo": 35,
            "voice_dynamics": "dramatic",
            "format": "short",
            "style": "noir_bw",
            "status": "ready",
            "bgm": "noir_piano",
        },
        {
            "id": "slot_2",
            "hour": 13,
            "minute": 30,
            "tz": "IST",
            "niche": "Mystery",
            "language": "Hindi",
            "channel": "hindi",
            "voice": "Charon",
            "voice_echo": 20,
            "voice_dynamics": "cinematic",
            "format": "short",
            "status": "ready",
            "bgm": "auto",
        },
    ]
    tmp_slots_file.write_text(json.dumps({"active_preset": "custom", "slots": saved_slots, "presets": {}}), encoding="utf-8")
    monkeypatch.setattr(web_app_mod, "SLOTS_CONFIG_FILE", tmp_slots_file)

    r_save = client.post("/api/autopilot/slots/save", json={"active_preset": "custom", "slots": saved_slots})
    assert r_save.status_code == 200
    r_get = client.get("/api/autopilot/slots")
    got = {s["id"]: s for s in r_get.json()["slots"]}
    assert got["slot_1"]["voice_echo"] == 35
    assert got["slot_1"]["voice_dynamics"] == "dramatic"
    assert got["slot_2"]["voice_echo"] == 20
    assert got["slot_2"]["voice_dynamics"] == "cinematic"

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(autopilot_mod, "_load_paired_topics", lambda *a, **kw: {})
    monkeypatch.setattr(autopilot_mod, "_save_paired_topic", lambda *a, **kw: None)

    dummy_mp4 = tmp_path / "out.mp4"
    dummy_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    noir_kwargs = []
    rem_kwargs = []

    with patch("autotube.video.noir_shorts_renderer.NoirShortsRenderer.render_noir_short", side_effect=lambda *a, **kw: noir_kwargs.append(kw) or {"video_path": str(dummy_mp4)}), \
         patch("autotube.video.remotion_bridge.RemotionBridge.render_reel", side_effect=lambda *a, **kw: rem_kwargs.append(kw) or dummy_mp4), \
         patch("autotube.media.visual_hook.VisualHookManager.generate_hook_text", return_value="HOOK"), \
         patch("autotube.utils.ffmpeg_helper.get_media_duration", return_value=28.0):
        pilot = AutoPilot(niche="mixed", language="mixed", engine="openmontage")
        pilot.trend_finder.get_single_topic = MagicMock(return_value="Silence Reveals Everything")
        pilot.script_gen.generate_short_script = MagicMock(return_value=SimpleNamespace(
            title="Stay Silent",
            narration="Keep quiet and watch closely.",
            scenes=[SimpleNamespace(narration="Keep quiet.", visual_subject="shadow", search_keywords=["shadow"])],
        ))
        pilot.run_daily_batch(count=1, upload=False, schedule=False, slot_id="slot_1")
        pilot.run_daily_batch(count=1, upload=False, schedule=False, slot_id="slot_2")

    assert noir_kwargs[0]["voice_echo"] == 35
    assert noir_kwargs[0]["voice_dynamics"] == "dramatic"
    assert rem_kwargs[0]["voice_echo"] == 20
    assert rem_kwargs[0]["voice_dynamics"] == "cinematic"


def test_sigh_and_calm_emotions_and_cloned_chatterbox_turbo_cue(tmp_path, monkeypatch):
    """Dynamic Voice Director supports [sigh] and [calm] cues cleanly and passes [sigh] natively to Chatterbox-Turbo."""
    tagged = (
        "[high] Stop shrinking yourself! [/high] [pause:0.4] "
        "[sigh] For years you traded your sleep and loyalty. [/sigh] [pause:0.35] "
        "[calm] Watch how silence exposes fake people. [/calm]"
    )
    clean = strip_delivery_tags(tagged)
    assert "[sigh]" not in clean and "[calm]" not in clean

    plan = analyze_script_dynamics(tagged, mode="dramatic", language="en")
    assert [b.mood for b in plan.beats] == ["high", "sigh", "calm"]
    assert "volume=-3.0dB" in build_mood_audio_filter("sigh", "dramatic")
    assert "volume=-0.8dB" in build_mood_audio_filter("calm", "cinematic")

    # Auto classification picks up heartbreak / sigh phrases automatically
    auto_plan = analyze_script_dynamics(
        "Notice who disappears first! You are tired of drowning for people who never noticed at two in the morning. Respect your boundaries.",
        mode="cinematic",
        language="en",
    )
    assert any(b.mood == "sigh" for b in auto_plan.beats)

    # Verify VoiceCloneEngine keeps [sigh] on Turbo prompt while stripping it from captions/timings
    import sys
    from autotube.voice.voice_cloner import VoiceCloneEngine

    ref_wav = _make_sine_wav(tmp_path / "joker_clone_ref.wav", seconds=0.5)
    synth_wav = _make_sine_wav(tmp_path / "turbo_out.wav", seconds=0.7)
    monkeypatch.setenv("HF_TOKEN", "hf_test_token")
    monkeypatch.setattr("autotube.voice.voice_cloner.CLONE_REFS_DIR", tmp_path)
    monkeypatch.setattr("autotube.voice.voice_cloner.DEFAULT_JOKER_REF", ref_wav)

    turbo_calls = []

    class _FakeTurboClient:
        def __init__(self, space_id, **kwargs):
            self.space_id = space_id

        def predict(self, **kwargs):
            turbo_calls.append((self.space_id, dict(kwargs)))
            return str(synth_wav)

    fake_gc = SimpleNamespace(Client=_FakeTurboClient, handle_file=lambda p: p)
    with patch.dict(sys.modules, {"gradio_client": fake_gc}):
        out_mp3 = tmp_path / "clone_sigh_dynamic.mp3"
        res = synthesize_dynamic_narration(
            text="[sigh] Nobody tells you how heavy false loyalty gets. [/sigh] [pause:0.35] [whisper] Stay quiet and watch. [/whisper]",
            output_audio_path=out_mp3,
            voice="joker_clone",
            dynamics_mode="cinematic",
            language="en",
        )
        assert out_mp3.exists() and res.duration_seconds > 1.0
        # Chatterbox-Turbo received [sigh] cue on beat 1 while word timings/captions remain completely tag-free
        assert any("[sigh]" in c[1].get("text", "") for c in turbo_calls if "turbo" in c[0])
        assert all("[" not in w.word and "]" not in w.word for w in res.words)

    html = (PROJECT_ROOT / "autotube" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    assert "applyVoiceCueTag('sigh')" in html
    assert "applyVoiceCueTag('calm')" in html
    assert "_isBilingualCloneVoice" in html

