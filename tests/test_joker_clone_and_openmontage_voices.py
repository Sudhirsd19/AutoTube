"""Tests for Joker Zero-Shot Voice Cloning, ElevenLabs v2/v3, Gemini 3.1 Clean Studio, and OpenMontage UI/API."""

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import imageio_ffmpeg
from fastapi.testclient import TestClient

from autotube.voice.dynamic_director import synthesize_dynamic_narration
from autotube.voice.gemini_tts import GeminiTTSEngine, is_gemini_voice_id
from autotube.voice.tts_engine import (
    TTSEngine,
    TTSResult,
    is_explicit_elevenlabs_voice,
    parse_elevenlabs_spec,
)
from autotube.voice.voice_cloner import (
    VoiceCloneEngine,
    is_cloned_voice_id,
    list_custom_cloned_voices,
    resolve_clone_spec,
)
from autotube.voice.voice_director import is_voice_language_compatible, resolve_voice_for_content
from autotube.web.app import app


def _make_wav(path: Path, seconds: float = 0.7, freq: int = 220) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    is_mp3 = path.suffix.lower() == ".mp3"
    codec = ["-c:a", "libmp3lame", "-b:a", "128k"] if is_mp3 else ["-c:a", "pcm_s16le"]
    subprocess.run(
        [
            ffmpeg, "-y",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds:.2f}",
            *codec, "-ar", "24000", "-ac", "1",
            str(path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return path


def test_voice_clone_spec_and_language_compatibility(tmp_path, monkeypatch):
    """Built-in Joker presets and custom clone refs resolve and work across EN & Hindi."""
    assert is_cloned_voice_id("joker_clone")
    assert is_cloned_voice_id("joker_clone_intense")
    assert is_cloned_voice_id("clone:joker_clone")
    assert not is_cloned_voice_id("el_brian")

    fake_ref_dir = tmp_path / "voice_references"
    fake_ref_dir.mkdir(parents=True)
    joker_ref = _make_wav(fake_ref_dir / "joker_clone_ref.wav")
    custom_ref = _make_wav(fake_ref_dir / "custom_clone_dark_king_ref.wav")

    monkeypatch.setattr("autotube.voice.voice_cloner.CLONE_REFS_DIR", fake_ref_dir)
    monkeypatch.setattr("autotube.voice.voice_cloner.DEFAULT_JOKER_REF", joker_ref)

    spec_joker = resolve_clone_spec("joker_clone")
    assert spec_joker["ref_path"] == joker_ref
    spec_custom = resolve_clone_spec("custom_clone_dark_king")
    assert spec_custom["ref_path"] == custom_ref

    catalog = list_custom_cloned_voices()
    ids = [c["id"] for c in catalog]
    assert "joker_clone" in ids
    assert "custom_clone_dark_king" in ids

    assert is_voice_language_compatible("joker_clone", "en")
    assert is_voice_language_compatible("joker_clone", "hi")
    assert resolve_voice_for_content("joker_clone", "Dark Truth", "कुछ सच खामोश रहते हैं", "hi") == "joker_clone"


def test_voice_clone_engine_en_hi_and_fallback(tmp_path, monkeypatch):
    """VoiceCloneEngine routes EN->Turbo/Chatterbox, HI->Multilingual, and falls back when requested."""
    ref_wav = _make_wav(tmp_path / "joker_clone_ref.wav", seconds=0.5)
    monkeypatch.setenv("HF_TOKEN", "hf_test_token")
    monkeypatch.setattr("autotube.voice.voice_cloner.CLONE_REFS_DIR", tmp_path)
    monkeypatch.setattr("autotube.voice.voice_cloner.DEFAULT_JOKER_REF", ref_wav)

    calls = []
    synth_wav = _make_wav(tmp_path / "chatter_out.wav", seconds=0.65)

    class _FakeClient:
        def __init__(self, space_id, **kwargs):
            self.space_id = space_id

        def predict(self, **kwargs):
            calls.append((self.space_id, kwargs))
            return str(synth_wav)

    fake_gc = SimpleNamespace(Client=_FakeClient, handle_file=lambda p: p)
    with patch.dict(sys.modules, {"gradio_client": fake_gc}):
        engine = VoiceCloneEngine(default_voice="joker_clone")

        out_en = tmp_path / "joker_en.mp3"
        res_en = engine.synthesize("They only fear your silence.", out_en, voice="joker_clone", language="en")
        assert res_en.audio_path == out_en and out_en.exists() and res_en.duration_seconds > 0.3
        assert any("chatterbox-turbo-demo" in sp for sp, _ in calls)

        calls.clear()
        out_hi = tmp_path / "joker_hi.mp3"
        res_hi = engine.synthesize("असली ताकत शोर मचाने में नहीं होती।", out_hi, voice="joker_clone", language="hi")
        assert res_hi.audio_path == out_hi and out_hi.exists()
        assert any("Chatterbox-Multilingual-TTS" in sp and kw.get("language_id") == "hi" for sp, kw in calls)

    # Failure handling: allow_fallback=False raises; allow_fallback=True routes cleanly to fallback speaker
    class _FailingClient:
        def __init__(self, space_id, **kwargs):
            raise RuntimeError("ZeroGPU quota exhausted")

    fake_fail_gc = SimpleNamespace(Client=_FailingClient, handle_file=lambda p: p)
    with patch.dict(sys.modules, {"gradio_client": fake_fail_gc}), \
         patch.object(VoiceCloneEngine, "_synthesize_cpu_pocket_tts", side_effect=RuntimeError("CPU clone unavailable")):
        engine = VoiceCloneEngine(default_voice="joker_clone")
        try:
            engine.synthesize("Test fail", tmp_path / "fail.mp3", allow_fallback=False)
            assert False, "Expected RuntimeError when allow_fallback=False"
        except RuntimeError:
            pass

        fb_file = _make_wav(tmp_path / "fb.mp3", seconds=0.6)
        fake_res = TTSResult(audio_path=fb_file, subtitles_srt_path=None, subtitles_ass_path=None, words=[], duration_seconds=0.6)
        with patch("autotube.voice.tts_engine.TTSEngine.synthesize", return_value=fake_res) as m_fb:
            res_fb = engine.synthesize("Fallback line", tmp_path / "fb_req.mp3", allow_fallback=True)
            assert res_fb.audio_path == fb_file
            assert m_fb.called


def test_elevenlabs_spec_hindi_and_v3_fallback(tmp_path, monkeypatch):
    """Explicit el_* and el_v3:* support EN & HI natively while generic 'madhur' retains guard."""
    assert parse_elevenlabs_spec("el_brian") == ("el_brian", "eleven_multilingual_v2", True)
    assert parse_elevenlabs_spec("el_v3:el_george") == ("el_george", "eleven_v3", True)
    assert parse_elevenlabs_spec("madhur") == ("madhur", "eleven_multilingual_v2", False)
    assert is_explicit_elevenlabs_voice("adam")
    assert is_explicit_elevenlabs_voice("el_v3:el_matilda")
    assert not is_explicit_elevenlabs_voice("Charon")
    assert not is_explicit_elevenlabs_voice("hi_deep_cinematic_male")

    assert is_voice_language_compatible("el_brian", "hi")
    assert is_voice_language_compatible("el_v3:el_george", "en")

    sample_mp3 = _make_wav(tmp_path / "el_payload.mp3", seconds=0.6)
    sample_bytes = sample_mp3.read_bytes()

    posted = []

    class _FakeResp:
        def __init__(self, raw_bytes: bytes):
            self._b = raw_bytes
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return self._b

    def _fake_urlopen(req, timeout=None):
        import json as _json
        import urllib.error
        url = req.full_url
        body = _json.loads(req.data.decode("utf-8"))
        posted.append((url, body))
        if "/with-timestamps" in url and body.get("model_id") == "eleven_v3":
            raise urllib.error.HTTPError(url, 400, "timestamps unsupported on v3", {}, None)
        if "/with-timestamps" in url:
            import base64
            payload_json = _json.dumps({
                "audio_base64": base64.b64encode(sample_bytes).decode("ascii"),
                "alignment": {
                    "characters": list("नमस्ते"),
                    "character_start_times_seconds": [0.0, 0.1, 0.2, 0.3, 0.4, 0.5],
                    "character_end_times_seconds": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
                },
            }).encode("utf-8")
            return _FakeResp(payload_json)
        return _FakeResp(sample_bytes)

    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test_el_key")
    monkeypatch.delenv("ELEVENLABS_HINDI_VOICE_ID", raising=False)

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        tts = TTSEngine(default_voice="el_brian")
        tts.elevenlabs_api_key = "sk_test_el_key"
        # 1. Explicit ElevenLabs voice works on Hindi Devanagari text
        out_hi = tmp_path / "el_hi.mp3"
        res_hi = tts.synthesize("इतिहास हमेशा शांत दिमाग को याद रखता है।", out_hi, voice="el_brian")
        assert out_hi.exists() and res_hi.duration_seconds > 0.2
        assert posted[-1][1]["model_id"] == "eleven_multilingual_v2"

        # 2. el_v3 falls back seamlessly from /with-timestamps 400 to plain /v1/text-to-speech/{id}
        posted.clear()
        out_v3 = tmp_path / "el_v3.mp3"
        res_v3 = tts.synthesize("One quiet decision changes everything.", out_v3, voice="el_v3:el_george")
        assert out_v3.exists() and res_v3.duration_seconds > 0.2
        assert len(posted) == 2
        assert "/with-timestamps" in posted[0][0] and "/with-timestamps" not in posted[1][0]
        assert posted[1][1]["model_id"] == "eleven_v3"


def test_gemini_clean_studio_and_31_cascade(tmp_path, monkeypatch):
    """Gemini engine supports 30 named voices, gemini-3.1-flash-tts-preview cascade, and style='clean'."""
    import base64

    assert is_gemini_voice_id("Enceladus")
    assert is_gemini_voice_id("Rasalgethi")
    assert is_gemini_voice_id("Sadachbia")
    assert is_gemini_voice_id("Algenib")
    assert not is_gemini_voice_id("el_brian")

    sample_wav = _make_wav(tmp_path / "gem_src.wav", seconds=0.55)
    wav_b64 = base64.b64encode(sample_wav.read_bytes()).decode("ascii")
    monkeypatch.setenv("GEMINI_API_KEY", "test_gemini_key")

    seen_payloads = []

    def _fake_gem_post(url, json=None, timeout=None):
        seen_payloads.append(json)
        if json.get("model") == "gemini-3.8-flash-tts":
            return SimpleNamespace(status_code=429, text="RESOURCE_EXHAUSTED quota metric per day", json=lambda: {})
        return SimpleNamespace(
            status_code=200,
            text="",
            json=lambda: {"steps": [{"content": [{"type": "audio", "data": wav_b64}]}]},
        )

    with patch("autotube.voice.gemini_tts.requests.post", side_effect=_fake_gem_post):
        g = GeminiTTSEngine(default_voice="Enceladus")
        out_clean = tmp_path / "enceladus_clean.mp3"
        res = g.synthesize("Real power needs no noise.", out_clean, voice="Enceladus", style="clean")
        assert res.audio_path == out_clean and out_clean.exists()
        assert any(p.get("model") == "gemini-3.1-flash-tts-preview" for p in seen_payloads)
        clean_item = seen_payloads[-1]["input"][0]["content"][0]
        assert "annotations" not in clean_item


def test_dynamic_director_single_speaker_fallback_for_clone(tmp_path, monkeypatch):
    """If cloned Joker fails on beat 2 during dynamic delivery, all beats fall back cleanly to one voice."""
    monkeypatch.setenv("HF_TOKEN", "hf_dummy")
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    ref_wav = _make_wav(tmp_path / "joker_clone_ref.wav", seconds=0.5)
    monkeypatch.setattr("autotube.voice.voice_cloner.CLONE_REFS_DIR", tmp_path)
    monkeypatch.setattr("autotube.voice.voice_cloner.DEFAULT_JOKER_REF", ref_wav)

    clone_attempt_texts = []
    fallback_voices_used = []

    def _mock_clone_synth(self, text, output_audio_path, **kwargs):
        clone_attempt_texts.append(text)
        if len(clone_attempt_texts) >= 2:
            raise RuntimeError("ZeroGPU connection reset mid-script")
        p = _make_wav(Path(output_audio_path), seconds=0.5)
        return TTSResult(audio_path=p, subtitles_srt_path=None, subtitles_ass_path=None, words=[], duration_seconds=0.5)

    def _mock_edge_synth(self, text, output_audio_path, voice=None, **kwargs):
        fallback_voices_used.append(voice or self.default_voice)
        p = _make_wav(Path(output_audio_path), seconds=0.5)
        return TTSResult(audio_path=p, subtitles_srt_path=None, subtitles_ass_path=None, words=[], duration_seconds=0.5)

    script = "[high] Most people underestimate quiet minds! [/high] [pause:0.4] [whisper] Wait until they see you move. [/whisper]"
    out_mp3 = tmp_path / "dyn_fallback.mp3"

    with patch("autotube.voice.voice_cloner.VoiceCloneEngine.synthesize", autospec=True, side_effect=_mock_clone_synth), \
         patch("autotube.voice.tts_engine.TTSEngine.synthesize", autospec=True, side_effect=_mock_edge_synth):
        res = synthesize_dynamic_narration(
            text=script,
            output_audio_path=out_mp3,
            voice="joker_clone",
            dynamics_mode="cinematic",
            language="en",
        )

    assert res.audio_path == out_mp3 and out_mp3.exists()
    assert len(fallback_voices_used) == 2
    assert len(set(fallback_voices_used)) == 1


def test_web_catalog_preview_and_audition_routes(tmp_path, monkeypatch):
    """Web endpoints serve OpenMontage catalog, clean/v3 previews (no stale adam.mp3), and Windows-safe auditions."""
    client = TestClient(app)

    cat = client.get("/api/voice/catalog")
    assert cat.status_code == 200
    payload = cat.json()
    assert any(c["id"] == "joker_clone" for c in payload["cloned"])
    assert any(e["id"] == "el_brian" for e in payload["elevenlabs"])
    assert any(g["id"] == "Enceladus" for g in payload["gemini"])

    # Clean audition request with el_v3:el_brian (colon must not crash Windows temp filename!)
    aud_wav = _make_wav(tmp_path / "audition_el_v3_el_brian_123.mp3", seconds=0.5)
    with patch("autotube.media.director_engine.DirectorEngine.generate_voice_audition", return_value=aud_wav) as m_aud:
        res_aud = client.post(
            "/api/director/test_voice",
            json={
                "voice_id": "el_v3:el_brian",
                "sample_text": "Quiet power always wins.",
                "echo": 0,
                "dynamics": "off",
                "model_id": "eleven_v3",
                "eq_mode": "clean",
                "language": "en",
            },
        )
        assert res_aud.status_code == 200
        assert res_aud.json()["success"] is True
        assert m_aud.call_args.kwargs["model_id"] == "eleven_v3"
        assert m_aud.call_args.kwargs["eq_mode"] == "clean"

    # Preview route bypasses stale legacy assets/previews/voices/adam.mp3 when ELEVENLABS_API_KEY is present
    fake_proj = tmp_path / "proj"
    legacy_dir = fake_proj / "assets" / "previews" / "voices"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "adam.mp3").write_bytes(b"STALE_EDGE_ADAM")

    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test_el")
    with patch("autotube.web.app.PROJECT_ROOT", fake_proj):
        def _el_preview(self, text, output_audio_path, **kwargs):
            _make_wav(Path(output_audio_path), seconds=0.5)
            return TTSResult(audio_path=Path(output_audio_path), subtitles_srt_path=None, subtitles_ass_path=None, words=[], duration_seconds=0.5)

        with patch("autotube.voice.tts_engine.TTSEngine.synthesize", autospec=True, side_effect=_el_preview):
            prev = client.get("/api/audio/preview/voice/adam?lang=en&model=eleven_v3&eq=clean")
            assert prev.status_code == 200
            assert prev.content != b"STALE_EDGE_ADAM"
            cached_v3 = fake_proj / "assets" / "previews" / "voices" / "openmontage_cache" / "adam_eleven_v3_en.mp3"
            assert cached_v3.exists() and cached_v3.stat().st_size > 1500


def test_voice_catalog_with_custom_clones_and_voicestudio_status(tmp_path, monkeypatch):
    """Custom clones in CLONE_REFS_DIR must never 500 /api/voice/catalog, and /api/voicestudio/status returns 200."""
    fake_ref_dir = tmp_path / "voice_references"
    fake_ref_dir.mkdir(parents=True)
    _make_wav(fake_ref_dir / "joker_clone_ref.wav", seconds=0.4)
    _make_wav(fake_ref_dir / "custom_clone_joker_voice_ref.wav", seconds=0.4)
    monkeypatch.setattr("autotube.voice.voice_cloner.CLONE_REFS_DIR", fake_ref_dir)
    monkeypatch.setattr("autotube.voice.voice_cloner.DEFAULT_JOKER_REF", fake_ref_dir / "joker_clone_ref.wav")

    client = TestClient(app)
    res_cat = client.get("/api/voice/catalog")
    assert res_cat.status_code == 200
    data = res_cat.json()
    assert data["success"] is True
    assert any(c["id"] == "custom_clone_joker_voice" for c in data["cloned"])

    res_vs = client.get("/api/voicestudio/status")
    assert res_vs.status_code == 200
    assert "online" in res_vs.json()


def test_gemini_429_prefers_elevenlabs_over_edge_tts(tmp_path, monkeypatch):
    """When Gemini 429s and ELEVENLABS_API_KEY is present, prefer realistic ElevenLabs over Edge-TTS."""
    monkeypatch.setenv("GEMINI_API_KEY", "dummy_gem")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "dummy_el")

    called_voices = []

    def _fake_tts(self, text, output_audio_path, voice=None, **kwargs):
        called_voices.append(voice or self.default_voice)
        p = _make_wav(Path(output_audio_path), seconds=0.5)
        return TTSResult(audio_path=p, subtitles_srt_path=None, subtitles_ass_path=None, words=[], duration_seconds=0.5)

    with patch("autotube.voice.gemini_tts.requests.post", return_value=SimpleNamespace(status_code=429, text="limit per day", json=lambda: {})), \
         patch("autotube.voice.tts_engine.TTSEngine.synthesize", autospec=True, side_effect=_fake_tts):
        g = GeminiTTSEngine(default_voice="Algenib")
        out = tmp_path / "gem_to_el.mp3"
        res = g.synthesize("Real power needs no noise.", out, voice="Algenib")
        assert res.audio_path == out
        assert called_voices == ["el_brian"]

    # Dynamic multi-beat also upgrades Gemini 429 fallback to ElevenLabs when key is configured
    called_voices.clear()
    with patch("autotube.voice.gemini_tts.GeminiTTSEngine.synthesize", side_effect=RuntimeError("429 quota")), \
         patch("autotube.voice.tts_engine.TTSEngine.synthesize", autospec=True, side_effect=_fake_tts):
        out_dyn = tmp_path / "dyn_gem_to_el.mp3"
        res_dyn = synthesize_dynamic_narration(
            text="[high] First beat. [/high] [pause:0.4] [whisper] Quiet second beat. [/whisper]",
            output_audio_path=out_dyn,
            voice="Charon",
            dynamics_mode="cinematic",
            language="en",
        )
        assert res_dyn.audio_path == out_dyn
        assert len(called_voices) == 2 and set(called_voices) == {"el_brian"}

    # Hindi text on Gemini 429 must NEVER fall back to ElevenLabs English narrator (el_brian);
    # it must route directly to native Indian Hindi Edge-TTS (hi_deep_cinematic_male)
    called_voices.clear()
    with patch("autotube.voice.gemini_tts.requests.post", return_value=SimpleNamespace(status_code=429, text="limit per day", json=lambda: {})), \
         patch("autotube.voice.tts_engine.TTSEngine.synthesize", autospec=True, side_effect=_fake_tts):
        g_hi = GeminiTTSEngine(default_voice="Charon")
        out_hi = tmp_path / "gem_hi_to_edge.mp3"
        res_hi = g_hi.synthesize("अंतरिक्ष में ब्लैक होल का रहस्य बहुत गहरा है।", out_hi, voice="Charon")
        assert res_hi.audio_path == out_hi
        assert called_voices == ["hi_deep_cinematic_male"]

    called_voices.clear()
    with patch("autotube.voice.gemini_tts.GeminiTTSEngine.synthesize", side_effect=RuntimeError("429 quota")), \
         patch("autotube.voice.tts_engine.TTSEngine.synthesize", autospec=True, side_effect=_fake_tts):
        out_dyn_hi = tmp_path / "dyn_gem_hi_to_edge.mp3"
        res_dyn_hi = synthesize_dynamic_narration(
            text="अंतरिक्ष के इस रहस्य को समझना बेहद रोचक है। [pause:0.3] वैज्ञानिक भी इससे हैरान हैं।",
            output_audio_path=out_dyn_hi,
            voice="Charon",
            dynamics_mode="cinematic",
            language="hi",
        )
        assert res_dyn_hi.audio_path == out_dyn_hi
        assert all(v == "hi_deep_cinematic_male" for v in called_voices)


def test_replica_ytdlp_opts_and_slots_ui_markers(tmp_path):
    """Replica downloader configures vertical 1080x1920 format & remote_components; Slots UI does not squish voice select."""
    from autotube.media.replica_pipeline import ShortReplicaPipeline

    captured_opts = []

    class _FakeYDL:
        def __init__(self, opts):
            captured_opts.append(dict(opts))
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def extract_info(self, url, download=True):
            (tmp_path / "ref_abc123.mp4").write_bytes(b"FAKE_MP4")
            return {"title": "Test Short"}

    with patch("yt_dlp.YoutubeDL", _FakeYDL):
        p, title = ShortReplicaPipeline()._download_reference_video("https://www.youtube.com/shorts/abc123", tmp_path)
        assert p.name == "ref_abc123.mp4" and title == "Test Short"
        assert "height<=1920" in captured_opts[0]["format"]
        assert "ejs:github" in captured_opts[0].get("remote_components", set())

    html = (Path(__file__).resolve().parent.parent / "autotube" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    assert "flex-1 min-w-0 w-full bg-slate-950 border border-slate-800" in html
    assert "const dynVal = isHindi ? 'off'" in html


def test_voicestudio_cosmochro_routes_to_clone_engine_when_daemon_offline(tmp_path, monkeypatch):
    """When VoiceStudio daemon (:3900) is offline, voicestudio_cosmochro clones cosmochro_calm_ref.mp3 via VoiceCloneEngine instead of switching to Charon."""
    import sys
    from autotube.voice.dynamic_director import synthesize_dynamic_narration
    from autotube.voice.voice_cloner import resolve_clone_spec
    from autotube.voice.voicestudio_engine import VoiceStudioEngine

    ref_mp3 = _make_wav(tmp_path / "cosmochro_calm_ref.mp3", seconds=0.5)
    out_wav = _make_wav(tmp_path / "clone_cosmo_out.wav", seconds=0.7)
    monkeypatch.setenv("HF_TOKEN", "hf_test_token")
    monkeypatch.setattr("autotube.voice.voice_cloner.CLONE_REFS_DIR", tmp_path)
    monkeypatch.setattr("autotube.voice.voice_cloner.FALLBACK_CALM_REF", ref_mp3)
    monkeypatch.setattr("autotube.voice.voicestudio_engine.COSMOCHRO_REF_AUDIO", ref_mp3)

    assert resolve_clone_spec("voicestudio_cosmochro")["ref_path"] == ref_mp3

    cloned_spaces = []

    class _FakeCosmoClient:
        def __init__(self, space_id, **kwargs):
            self.space_id = space_id

        def predict(self, **kwargs):
            cloned_spaces.append(self.space_id)
            return str(out_wav)

    fake_gc = SimpleNamespace(Client=_FakeCosmoClient, handle_file=lambda p: p)
    with patch("autotube.voice.voicestudio_engine.VoiceStudioEngine.is_available", return_value=False), \
         patch.dict(sys.modules, {"gradio_client": fake_gc}):
        # 1. Dynamic director route
        res_dyn = synthesize_dynamic_narration(
            text="[calm] Silence reveals everything. [/calm] [pause:0.35] [whisper] Watch closely. [/whisper]",
            output_audio_path=tmp_path / "cosmo_dyn.mp3",
            voice="voicestudio_cosmochro",
            dynamics_mode="cinematic",
            language="en",
        )
        assert res_dyn.audio_path.exists()
        assert any("chatterbox" in s.lower() for s in cloned_spaces)

        # 2. Direct VoiceStudioEngine offline fallback route
        cloned_spaces.clear()
        res_vs = VoiceStudioEngine().synthesize(
            text="They only respect quiet strength.",
            output_audio_path=tmp_path / "cosmo_direct.mp3",
            voice="voicestudio_cosmochro",
            allow_fallback=True,
        )
        assert res_vs.audio_path.exists()
        assert any("chatterbox" in s.lower() for s in cloned_spaces)


def test_voice_clone_token_zerogpu_fails_over_to_anon_then_cpu_pocket_tts(tmp_path, monkeypatch):
    """Exhausted HF_TOKEN ZeroGPU quota fails over to anonymous ZeroGPU, then unlimited CPU Pocket-TTS."""
    import sys
    from autotube.voice.voice_cloner import VoiceCloneEngine, clear_clone_cooldowns

    clear_clone_cooldowns()
    ref_wav = _make_wav(tmp_path / "joker_clone_ref.wav", seconds=0.5)
    synth_wav = _make_wav(tmp_path / "anon_turbo_out.wav", seconds=0.6)
    monkeypatch.setenv("HF_TOKEN", "hf_exhausted_token")
    monkeypatch.setattr("autotube.voice.voice_cloner.CLONE_REFS_DIR", tmp_path)
    monkeypatch.setattr("autotube.voice.voice_cloner.DEFAULT_JOKER_REF", ref_wav)

    seen_tokens = []

    class _TokenQuotaThenAnonClient:
        def __init__(self, space_id, **kwargs):
            tok = kwargs.get("token")
            seen_tokens.append((space_id, tok))
            if tok is not None:
                raise RuntimeError(
                    "You have exceeded your ZeroGPU runs limit. Subscribe to Hugging Face PRO"
                )

        def predict(self, **kwargs):
            return str(synth_wav)

    fake_gc = SimpleNamespace(Client=_TokenQuotaThenAnonClient, handle_file=lambda p: p)
    with patch.dict(sys.modules, {"gradio_client": fake_gc}):
        eng = VoiceCloneEngine(default_voice="joker_clone")
        out_anon = tmp_path / "anon_ok.mp3"
        res_anon = eng.synthesize("Silence is power.", out_anon, voice="joker_clone", language="en", allow_fallback=False)
        assert res_anon.audio_path == out_anon and out_anon.exists()
        assert any(t is None for _, t in seen_tokens)

    # Now both token & anonymous ZeroGPU hit quota -> failover to unlimited CPU Pocket-TTS endpoint
    gradio_calls = []

    class _AllZeroGPUQuotaClient:
        def __init__(self, space_id, **kwargs):
            gradio_calls.append((space_id, kwargs.get("token")))
            raise RuntimeError("You have exceeded your ZeroGPU runs limit.")

    cpu_wav_bytes = _make_wav(tmp_path / "pocket_ref_src.wav", seconds=0.7).read_bytes()
    posted = []

    def _fake_requests_post(url, data=None, files=None, timeout=None):
        posted.append((url, data))
        return SimpleNamespace(status_code=200, content=cpu_wav_bytes, text="")

    fake_fail_gc = SimpleNamespace(Client=_AllZeroGPUQuotaClient, handle_file=lambda p: p)
    with patch.dict(sys.modules, {"gradio_client": fake_fail_gc}), \
         patch("autotube.voice.voice_cloner.requests.post", side_effect=_fake_requests_post):
        eng2 = VoiceCloneEngine(default_voice="joker_clone")
        out_cpu = tmp_path / "cpu_ok.mp3"
        res_cpu = eng2.synthesize(
            "[sigh] Most people talk too much.",
            out_cpu,
            voice="joker_clone",
            rate="-15%",
            pitch="-4Hz",
            language="en",
            allow_fallback=False,
        )
        assert res_cpu.audio_path == out_cpu and out_cpu.exists()
        assert res_cpu.duration_seconds >= 0.75  # 24kHz source at -15% must never chipmunk-halve (~0.39s)
        assert len(posted) == 1
        assert "[sigh]" not in (posted[0][1]["input_text"] or "").lower()

        # Second call reuses process cooldown -> skips ZeroGPU calls cleanly in 0ms
        calls_before = len(gradio_calls)
        out_cpu2 = tmp_path / "cpu_ok2.mp3"
        eng2.synthesize("Second beat stays identical.", out_cpu2, voice="joker_clone", language="en", allow_fallback=False)
        assert len(gradio_calls) == calls_before
        assert out_cpu2.exists()
    clear_clone_cooldowns()


def test_dynamic_director_strict_no_brian_swap_when_clone_fails(tmp_path, monkeypatch):
    """Strict render mode (allow_clone_fallback=False) raises cleanly instead of silently swapping in el_brian."""
    from autotube.voice.dynamic_director import synthesize_dynamic_narration

    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_dummy_el")
    ref_wav = _make_wav(tmp_path / "joker_clone_ref.wav", seconds=0.5)
    monkeypatch.setattr("autotube.voice.voice_cloner.CLONE_REFS_DIR", tmp_path)
    monkeypatch.setattr("autotube.voice.voice_cloner.DEFAULT_JOKER_REF", ref_wav)

    el_calls = []
    with patch("autotube.voice.voice_cloner.VoiceCloneEngine.synthesize", side_effect=RuntimeError("all clones down")), \
         patch("autotube.voice.tts_engine.TTSEngine.synthesize", autospec=True, side_effect=lambda *a, **kw: el_calls.append(kw)):
        try:
            synthesize_dynamic_narration(
                text="[high] Silence wins. [/high] [pause:0.3] [whisper] Always. [/whisper]",
                output_audio_path=tmp_path / "strict_fail.mp3",
                voice="joker_clone",
                dynamics_mode="cinematic",
                language="en",
                allow_clone_fallback=False,
            )
            assert False, "Expected RuntimeError when allow_clone_fallback=False"
        except RuntimeError as err:
            assert "strict no-speaker-swap" in str(err)
        assert el_calls == []


def test_preview_route_never_caches_brian_on_clone_failure(tmp_path, monkeypatch):
    """Voice preview endpoint for joker_clone never writes el_brian into openmontage_cache on failure."""
    client = TestClient(app)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_dummy_el")

    fake_proj = tmp_path / "proj"
    ref_dir = fake_proj / "assets" / "voice_references"
    ref_wav = _make_wav(ref_dir / "joker_clone_ref.wav", seconds=0.6)
    monkeypatch.setattr("autotube.web.app.PROJECT_ROOT", fake_proj)
    monkeypatch.setattr("autotube.voice.voice_cloner.CLONE_REFS_DIR", ref_dir)
    monkeypatch.setattr("autotube.voice.voice_cloner.DEFAULT_JOKER_REF", ref_wav)

    el_called = []
    with patch("autotube.voice.voice_cloner.VoiceCloneEngine.synthesize", side_effect=RuntimeError("clone failed")), \
         patch("autotube.voice.tts_engine.TTSEngine.synthesize", side_effect=lambda *a, **kw: el_called.append(kw)):
        resp = client.get("/api/audio/preview/voice/joker_clone?lang=en&dynamics=off&eq=clean")
        assert resp.status_code == 200
        assert resp.content == ref_wav.read_bytes()
        assert el_called == []
        cache_file = fake_proj / "assets" / "previews" / "voices" / "openmontage_cache" / "joker_clone_en.mp3"
        assert not cache_file.exists()


