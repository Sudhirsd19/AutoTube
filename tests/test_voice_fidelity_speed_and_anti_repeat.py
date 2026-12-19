"""Regression tests for strict voice fidelity, 0.90x default voice speed, clip anti-repetition, and script/BGM matching."""

import base64
import inspect
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import imageio_ffmpeg

from autotube.config import PROJECT_ROOT, VoiceConfig
from autotube.media.pexels_video import PexelsVideoFetcher
from autotube.scheduler import autopilot as autopilot_mod
from autotube.scheduler.autopilot import AutoPilot
from autotube.utils.ffmpeg_helper import get_media_duration
from autotube.video.noir_shorts_renderer import NoirShortsRenderer
from autotube.video.remotion_bridge import REMOTION_PUBLIC_DIR, RemotionBridge
from autotube.voice.audio_effects import normalize_voice_speed, speed_to_edge_rate
from autotube.voice.gemini_tts import GeminiTTSEngine
from autotube.voice.tts_engine import TTSEngine, TTSResult, TimedWord
from autotube.web.app import DirectorRenderRequest


def _make_sine_audio(path: Path, seconds: float = 1.8, freq: int = 220) -> Path:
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


def test_default_voice_speed_is_090_across_config_api_tts_and_ui():
    """VoiceConfig, TTSEngine, API request defaults, NoirShortsRenderer, RemotionBridge, and UI all default to 0.90x."""
    assert VoiceConfig().rate == "-10%"
    assert speed_to_edge_rate(0.90) == "-10%"
    assert normalize_voice_speed(None) == 0.90

    tts_hi = TTSEngine(default_voice="hi_deep_cinematic_male")
    assert tts_hi.rate == "-10%"

    req = DirectorRenderRequest(title="Test", script_text="Test script.")
    assert req.voice_speed == 0.90

    noir_sig = inspect.signature(NoirShortsRenderer.render_noir_short)
    assert noir_sig.parameters["voice_speed"].default == 0.90

    rb_sig = inspect.signature(RemotionBridge.render_reel)
    assert rb_sig.parameters["voice_speed"].default == 0.90

    html = (PROJECT_ROOT / "autotube" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    assert 'id="slider-voice-speed" min="0.80" max="1.25" step="0.01" value="0.90"' in html
    assert 'id="slot-speed-${slot.id}"' in html
    assert "slot.voice_speed = parseFloat(speedSelect.value) || (isHindiSlot ? 1.00 : 0.90);" in html

    slots_cfg = json.loads((PROJECT_ROOT / "config" / "slots_config.json").read_text(encoding="utf-8"))
    for s in slots_cfg.get("slots", []):
        if s.get("format") == "fb_post":
            continue
        is_hi = str(s.get("channel") or s.get("language") or "").lower().startswith("hi")
        if is_hi:
            assert s.get("voice_speed") == 1.0
            assert s.get("voice_dynamics") == "off"
        else:
            assert s.get("voice_speed") == 0.9


def test_gemini_tts_applies_real_090x_speed_and_delegates_non_gemini_voices(tmp_path, monkeypatch):
    """GeminiTTSEngine scales duration + word/scene timings at 0.90x and delegates explicit non-Gemini voices."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")
    src_wav = _make_sine_audio(tmp_path / "gem_raw.wav", seconds=4.0)
    raw_b64 = base64.b64encode(src_wav.read_bytes()).decode("ascii")

    out_slow = tmp_path / "charon_slow.mp3"
    scenes = [
        {"narration": "First cosmic secret."},
        {"narration": "Second cosmic secret."},
    ]
    with patch(
        "autotube.voice.gemini_tts.requests.post",
        return_value=SimpleNamespace(
            status_code=200,
            text="",
            json=lambda: {"output_audio": {"data": raw_b64}},
        ),
    ):
        g = GeminiTTSEngine(default_voice="Charon")
        res = g.synthesize(
            text="First cosmic secret. Second cosmic secret.",
            output_audio_path=out_slow,
            voice="Charon",
            scenes=scenes,
            voice_speed=0.90,
        )

    measured = get_media_duration(out_slow) or 0.0
    assert 4.25 <= measured <= 4.65, f"Expected 4.0s slowed at 0.90x (~4.44s), got {measured}"
    assert res.words and res.words[-1].end > 4.20
    assert res.scene_durations and abs(sum(res.scene_durations) - res.duration_seconds) < 0.25

    # Explicit non-Gemini voice must delegate to TTSEngine rather than becoming 'Algenib'
    captured = []
    stub_res = TTSResult(audio_path=out_slow, words=[], duration_seconds=2.0)

    def _fake_tts_synth(self, text, output_audio_path, voice=None, **kwargs):
        captured.append((voice, self.rate))
        return stub_res

    with patch("autotube.voice.tts_engine.TTSEngine.synthesize", autospec=True, side_effect=_fake_tts_synth):
        g.synthesize("नमस्ते मित्रों।", tmp_path / "delegated.mp3", voice="hi_deep_female", voice_speed=0.90)

    assert captured == [("hi_deep_female", "-10%")]


def test_remotion_bridge_strict_voice_routing_anti_repeat_and_bgm(tmp_path):
    """RemotionBridge honors exact selected voice (never coerces to Algenib), catches raw duplicate clips, and respects 'none'/'auto' BGM."""
    bridge = RemotionBridge()
    clip_a = tmp_path / "clip_a.mp4"
    clip_b = tmp_path / "clip_b.mp4"
    clip_a.write_bytes(b"a_video_content_" * 4000)
    clip_b.write_bytes(b"b_video_content_" * 4200)

    voice_routes = []

    def _fake_clone(self, text, output_audio_path, voice=None, rate=None, **kwargs):
        voice_routes.append(("clone", voice, rate))
        Path(output_audio_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_audio_path).write_bytes(b"RIFF" + b"\x00" * 1024)
        return SimpleNamespace(duration_seconds=6.0, scene_durations=[3.0, 3.0], words=[])

    def _fake_vs(self, text, output_audio_path, voice=None, speed=None, **kwargs):
        voice_routes.append(("voicestudio", voice, speed))
        Path(output_audio_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_audio_path).write_bytes(b"RIFF" + b"\x00" * 1024)
        return SimpleNamespace(duration_seconds=6.0, scene_durations=[3.0, 3.0], words=[])

    def _fake_edge_or_el(self, text, output_audio_path, voice=None, **kwargs):
        voice_routes.append(("ttse", voice, self.rate))
        Path(output_audio_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_audio_path).write_bytes(b"RIFF" + b"\x00" * 1024)
        return SimpleNamespace(duration_seconds=6.0, scene_durations=[3.0, 3.0], words=[])

    def _fake_gem(text, output_audio_path, voice=None, scenes=None, voice_speed=1.0, **kwargs):
        voice_routes.append(("gemini", voice, voice_speed))
        Path(output_audio_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_audio_path).write_bytes(b"RIFF" + b"\x00" * 1024)
        return SimpleNamespace(duration_seconds=6.0, scene_durations=[3.0, 3.0], words=[])

    def _fake_stage(src_path, dst_path, **kwargs):
        # Simulate ffmpeg re-encoding producing unique output bytes & filename per scene
        Path(dst_path).write_bytes(Path(dst_path).name.encode("utf-8") + b"_" * 60000)
        return Path(dst_path)

    def _fake_cli(composition_id, props_path, output_path, **kwargs):
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"mp4" * 20000)
        return Path(output_path)

    scenes = [
        {"scene_number": 1, "narration": "Black holes warp spacetime deeply.", "visual_subject": "black hole", "search_keywords": ["black hole"]},
        {"scene_number": 2, "narration": "Light bends near the event horizon.", "visual_subject": "event horizon", "search_keywords": ["nebula stars"]},
    ]
    props_to_clean = []

    try:
        with patch("autotube.voice.voice_cloner.VoiceCloneEngine.synthesize", autospec=True, side_effect=_fake_clone), \
             patch("autotube.voice.voicestudio_engine.VoiceStudioEngine.synthesize", autospec=True, side_effect=_fake_vs), \
             patch("autotube.voice.tts_engine.TTSEngine.synthesize", autospec=True, side_effect=_fake_edge_or_el), \
             patch.object(bridge.tts, "synthesize", side_effect=_fake_gem), \
             patch.object(bridge, "_prepare_staged_clip", side_effect=_fake_stage), \
             patch.object(bridge.multi_stock.pexels_fetcher, "get_scene_video", return_value=None), \
             patch("autotube.media.youtube_harvester.YouTubeHarvester.acquire_clip_for_scene", return_value=None), \
             patch("autotube.media.visual_quality_gate.VisualQualityGate.verify", return_value={"accepted": True, "confidence": 95, "coverage": 95, "mode": "frame_qa"}), \
             patch("autotube.video.video_verifier.verify_rendered_video_screenshots", return_value={"passed": True, "blank_scenes": [], "mismatched_scenes": [], "scenes": []}), \
             patch("autotube.video.remotion_bridge.get_media_duration", return_value=3.0), \
             patch.object(bridge, "_render_remotion_cli", side_effect=_fake_cli):

            # 1. Joker clone -> VoiceCloneEngine at -10%, and Scene 2 duplicate clip_a must be discarded & recovered with clip_b
            with patch.object(bridge.multi_stock, "get_best_scene_asset", side_effect=[clip_a, clip_a]), \
                 patch.object(bridge, "_acquire_recovery_visual_clip", return_value=clip_b) as m_recov:
                t1 = "Test Voice AntiRepeat One"
                props_to_clean.append(REMOTION_PUBLIC_DIR / "demo-props" / f"{t1.replace(' ', '_')}.json")
                bridge.render_reel(
                    title=t1,
                    script_text="Black holes warp spacetime deeply. Light bends near the event horizon.",
                    voice="joker_clone",
                    scenes=scenes,
                    bgm_path=Path("none"),
                    output_dir=tmp_path,
                    visual_mode="multi_cinematic",
                )
                assert m_recov.called, "Duplicate raw clip_a for Scene 2 was NOT caught after Scene 1 staging!"
                props_json = json.loads(props_to_clean[-1].read_text(encoding="utf-8"))
                assert not props_json.get("audio", {}).get("bgm"), "BGM 'none' must remain silent!"

            # 2. VoiceStudio, ElevenLabs, Edge-TTS, and Gemini routes all preserve exact voice + 0.90x
            with patch.object(bridge.multi_stock, "get_best_scene_asset", side_effect=[clip_a, clip_b] * 4):
                for idx, v_name in enumerate(("voicestudio_cosmochro", "el_brian", "hi_deep_female", "Charon")):
                    t_v = f"Test Voice Route {idx}"
                    props_to_clean.append(REMOTION_PUBLIC_DIR / "demo-props" / f"{t_v.replace(' ', '_')}.json")
                    bridge.render_reel(
                        title=t_v,
                        script_text="Black holes warp spacetime deeply. Light bends near the event horizon.",
                        voice=v_name,
                        scenes=scenes,
                        output_dir=tmp_path,
                        visual_mode="multi_cinematic",
                    )

        assert voice_routes == [
            ("clone", "joker_clone", "-10%"),
            ("voicestudio", "voicestudio_cosmochro", 0.90),
            ("ttse", "el_brian", "-10%"),
            ("ttse", "hi_deep_female", "-10%"),
            ("gemini", "Charon", 0.90),
        ]
    finally:
        for pp in props_to_clean:
            pp.unlink(missing_ok=True)


def test_pexels_video_fetcher_dedup_persists_and_blocks_cache_repeat(tmp_path, monkeypatch):
    """PexelsVideoFetcher records selected IDs in USED_STOCK_HISTORY and blocks cache/ID reuse on subsequent scenes."""
    hist_file = tmp_path / "used_stock_history.json"
    cache_dir = tmp_path / "pexels_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("autotube.media.multi_stock_aggregator.USED_STOCK_HISTORY", hist_file)
    monkeypatch.setattr("autotube.media.pexels_video.PEXELS_CACHE_DIR", cache_dir)

    fetcher = PexelsVideoFetcher(api_key="test-key")
    monkeypatch.setattr(
        fetcher,
        "search_videos",
        lambda **kw: [
            {"id": 501, "duration": 10, "width": 1080, "height": 1920, "download_url": "https://ex/501.mp4"},
            {"id": 502, "duration": 10, "width": 1080, "height": 1920, "download_url": "https://ex/502.mp4"},
        ],
    )
    monkeypatch.setattr(fetcher, "download_video", lambda url, out: (Path(out).write_bytes(b"v" * 60000), Path(out))[1])

    p0 = fetcher.get_scene_video("black hole cosmos", scene_index=0)
    p1 = fetcher.get_scene_video("black hole cosmos", scene_index=1)
    assert p0 is not None and p1 is not None and p0 != p1
    saved = json.loads(hist_file.read_text(encoding="utf-8"))["used_ids"]
    assert "pexels_501" in saved and "pexels_502" in saved

    # Even if scene_index resets to 0 on the next video, cache hit MUST NOT return already-used pexels_501 clip!
    p0_next = fetcher.get_scene_video("black hole cosmos", scene_index=0)
    assert p0_next != p0 or "502" in str(p0_next)


def test_autopilot_passes_voice_speed_and_matches_auto_bgm_to_script(tmp_path, monkeypatch):
    """AutoPilot forwards slot voice_speed (default 0.90) and matches 'auto' BGM to generated script + title."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    slots_file = cfg_dir / "slots_config.json"
    slots = [
        {
            "id": "slot_1",
            "hour": 18,
            "minute": 30,
            "tz": "EST",
            "niche": "Daily Rotating Dark Psychology (Day-Wise)",
            "language": "English",
            "channel": "english",
            "voice": "joker_clone",
            "voice_speed": 0.90,
            "voice_dynamics": "off",
            "format": "short",
            "style": "noir_bw",
            "status": "ready",
            "bgm": "auto",
        }
    ]
    slots_file.write_text(json.dumps({"active_preset": "custom", "slots": slots, "presets": {}}), encoding="utf-8")

    import autotube.web.app as web_app_mod
    monkeypatch.setattr(web_app_mod, "SLOTS_CONFIG_FILE", slots_file)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(autopilot_mod, "_load_paired_topics", lambda *a, **kw: {})
    monkeypatch.setattr(autopilot_mod, "_save_paired_topic", lambda *a, **kw: None)

    dummy_mp4 = tmp_path / "noir.mp4"
    dummy_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    captured = []
    bgm_queries = []

    def _fake_get_music(self, niche="auto", topic=""):
        bgm_queries.append((niche, topic))
        p = tmp_path / "bgm_fading_dark.mp3"
        p.write_bytes(b"mp3" * 200)
        return p

    fake_script = SimpleNamespace(
        title="Why People Fear Your Silence",
        narration="When Fake friends realize you see through their manipulation, silence destroys their ego.",
        scenes=[SimpleNamespace(narration="Fake friends fear silence.", visual_subject="dark silhouette", search_keywords=["shadow"])],
    )

    with patch("autotube.media.background_music.BackgroundMusicManager.get_music_for_subject", autospec=True, side_effect=_fake_get_music), \
         patch("autotube.video.noir_shorts_renderer.NoirShortsRenderer.render_noir_short", side_effect=lambda *a, **kw: captured.append(kw) or {"video_path": str(dummy_mp4)}), \
         patch("autotube.media.visual_hook.VisualHookManager.generate_hook_text", return_value="SILENCE"), \
         patch("autotube.utils.ffmpeg_helper.get_media_duration", return_value=32.0):
        pilot = AutoPilot(niche="mixed", language="mixed", engine="openmontage")
        pilot.trend_finder.get_single_topic = MagicMock(return_value="Silence and Dark Psychology")
        pilot.script_gen.generate_short_script = MagicMock(return_value=fake_script)
        pilot.run_daily_batch(count=1, upload=False, schedule=False, slot_id="slot_1")

    assert len(captured) == 1
    assert captured[0]["voice"] == "joker_clone"
    assert captured[0]["voice_speed"] == 0.90
    assert bgm_queries and "Why People Fear Your Silence" in bgm_queries[0][1]
    assert "manipulation" in bgm_queries[0][1]


def test_noir_renderer_voice_fidelity_090x_and_script_matched_broll(tmp_path, monkeypatch):
    """NoirShortsRenderer preserves requested voices at 0.90x and prioritizes script-matched queries for fresh B-roll."""
    import autotube.video.noir_shorts_renderer as nsr_mod
    from autotube.video.noir_shorts_renderer import NoirShortsRenderer

    renderer = NoirShortsRenderer()
    seen_calls = []

    def _fake_clone(self, text, output_audio_path, voice=None, rate=None, **kwargs):
        seen_calls.append(("clone", voice, rate))
        _make_sine_audio(Path(output_audio_path), seconds=1.2)
        return TTSResult(audio_path=Path(output_audio_path), words=[], duration_seconds=1.2)

    def _fake_vs(self, text, output_audio_path, voice=None, speed=None, **kwargs):
        seen_calls.append(("vs", voice, speed))
        _make_sine_audio(Path(output_audio_path), seconds=1.2)
        return TTSResult(audio_path=Path(output_audio_path), words=[], duration_seconds=1.2)

    def _fake_ttse(self, text, output_audio_path, voice=None, **kwargs):
        seen_calls.append(("ttse", voice, self.rate))
        _make_sine_audio(Path(output_audio_path), seconds=1.2)
        return TTSResult(audio_path=Path(output_audio_path), words=[], duration_seconds=1.2)

    with patch("autotube.voice.voice_cloner.VoiceCloneEngine.synthesize", autospec=True, side_effect=_fake_clone), \
         patch("autotube.voice.voicestudio_engine.VoiceStudioEngine.synthesize", autospec=True, side_effect=_fake_vs), \
         patch("autotube.voice.tts_engine.TTSEngine.synthesize", autospec=True, side_effect=_fake_ttse), \
         patch.object(renderer, "_transcribe_with_whisper", return_value=([{"word": "Quiet", "start": 0.1, "end": 0.9}], "Quiet")), \
         patch.object(renderer, "_prepare_and_verify_scenes", return_value=[tmp_path / "cut.mp4"]), \
         patch.object(renderer, "_concat_scenes"), \
         patch.object(renderer, "_render_final_with_captions", side_effect=lambda **kw: Path(kw["out_video"]).write_bytes(b"mp4" * 20000)), \
         patch("autotube.video.noir_shorts_renderer.get_media_duration", return_value=1.2), \
         patch("autotube.video.noir_shorts_renderer.generate_noir_seo_metadata", return_value={"title": "Noir", "description": "desc", "tags": ["#Shorts"], "tags_string": "#Shorts", "pinned_comment": "c"}):
        for v_req in ("joker_clone", "voicestudio_cosmochro", "akashvani"):
            renderer.render_noir_short(
                title=f"Noir Voice {v_req}",
                script_text="Stay quiet and watch closely.",
                scenes=[{"narration": "Stay quiet and watch closely."}],
                voice=v_req,
                strip_background_music=True,
                voice_speed=0.90,
                output_dir=tmp_path / f"out_{v_req}",
            )

    assert seen_calls == [
        ("clone", "joker_clone", "-10%"),
        ("vs", "voicestudio_cosmochro", 0.90),
        ("ttse", "akashvani", "-10%"),
    ]

    # Script-matched queries must run FIRST before generic fallback pool
    monkeypatch.setattr(nsr_mod, "USED_NOIR_STOCK_FILE", tmp_path / "used_noir.json")
    searched_queries = []

    class _FakePex:
        def is_configured(self):
            return True

        def search_videos(self, query="", **kwargs):
            searched_queries.append(query)
            idx = len(searched_queries)
            return [{"id": 900 + idx, "download_url": f"https://ex/{900 + idx}.mp4"}]

        def download_video(self, url, out_path):
            Path(out_path).write_bytes(b"\x00" * 30000)
            return Path(out_path)

    with patch("autotube.media.pexels_video.PexelsVideoFetcher", return_value=_FakePex()):
        clips = renderer._fetch_fresh_noir_broll_clips(
            count=2,
            work_dir=tmp_path / "broll",
            scene_queries=["dark moody mirror shadow night", "dark moody chess strategy night"],
        )

    assert len(clips) == 2
    assert searched_queries[0] == "dark moody mirror shadow night"
    assert searched_queries[1] == "dark moody chess strategy night"


def test_slots_api_persists_voice_speed_090(tmp_path, monkeypatch):
    """/api/autopilot/slots/save and /api/autopilot/slots persist slot voice_speed cleanly."""
    from fastapi.testclient import TestClient
    import autotube.web.app as web_app_mod
    from autotube.web.app import app

    cfg_file = tmp_path / "slots_config.json"
    slots = [
        {
            "id": "slot_3",
            "hour": 18,
            "minute": 30,
            "tz": "EST",
            "niche": "Daily Rotating Dark Psychology (Day-Wise)",
            "language": "English",
            "channel": "english",
            "voice": "joker_clone",
            "voice_speed": 0.90,
            "voice_echo": 0,
            "voice_dynamics": "off",
            "format": "short",
            "style": "noir_bw",
            "status": "ready",
            "bgm": "noir_piano",
        }
    ]
    cfg_file.write_text(json.dumps({"active_preset": "custom", "slots": slots, "presets": {}}), encoding="utf-8")
    monkeypatch.setattr(web_app_mod, "SLOTS_CONFIG_FILE", cfg_file)

    client = TestClient(app)
    r_save = client.post("/api/autopilot/slots/save", json={"active_preset": "custom", "slots": slots})
    assert r_save.status_code == 200
    r_get = client.get("/api/autopilot/slots")
    assert r_get.status_code == 200
    got_slot = r_get.json()["slots"][0]
    assert got_slot["voice"] == "joker_clone"
    assert got_slot["voice_speed"] == 0.90


def test_replica_scenes_and_cinemavault_exhaustion_upgrade_to_fresh_broll(tmp_path, monkeypatch):
    """Link-to-Replica passes clean scenes + speed=0.90, and NoirRenderer upgrades exhausted char/stock repeats to fresh online B-roll."""
    import autotube.video.noir_shorts_renderer as nsr_mod
    from autotube.media.cinema_vault import CinemaVaultManager
    from autotube.media.replica_pipeline import ShortReplicaPipeline

    # 1. CinemaVaultManager prefers unused/oldest source groups over heavily used recent ones
    tracker = tmp_path / "vault_tracker.json"
    vault = CinemaVaultManager(tracker_file=tracker)
    shelby_entries = [e for e in vault.entries if e.get("category") == "shelby"]
    stock_entries = [e for e in vault.entries if e.get("category") == "noir_stock"]
    assert len(shelby_entries) >= 4
    # Simulate a busy day where local shelby & noir_stock vault clips were already used recently except 2 fresh shelby clips
    now_ts = int(__import__("time").time())
    stale_rec = {
        e["id"]: {"last_used": now_ts - 60, "use_count": 6, "last_offset": 0.0}
        for e in (shelby_entries[:-2] + stock_entries)
    }
    tracker.write_text(json.dumps(stale_rec), encoding="utf-8")
    vault_fresh = CinemaVaultManager(tracker_file=tracker)
    picks = vault_fresh.select_clips_to_fill_duration(total_duration=32.0, character_hint="shelby")
    char_picks = [p for p in picks if not p.get("is_stock_footage")]
    # Unused shelby clips MUST be placed first, and repeated ones marked is_exhausted_repeat
    fresh_ids = {shelby_entries[-2]["id"], shelby_entries[-1]["id"]}
    assert any(p["id"] in fresh_ids for p in char_picks[:2])
    assert any(p.get("is_exhausted_repeat") for p in char_picks)

    # 2. NoirShortsRenderer replaces stock + excess exhausted character clips with unique online Pexels clips
    renderer = NoirShortsRenderer()
    renderer.vault = vault_fresh
    monkeypatch.setattr(nsr_mod, "USED_NOIR_STOCK_FILE", tmp_path / "used_noir.json")
    monkeypatch.setattr(nsr_mod.NoirShortsRenderer, "_live_fetch_allowed", staticmethod(lambda: True))

    fetched_batches = []
    class _FakePex:
        def is_configured(self):
            return True
        def search_videos(self, query="", **kwargs):
            n = len(fetched_batches) + 1
            fetched_batches.append(query)
            return [
                {"id": n * 100 + k, "download_url": f"https://ex/{n * 100 + k}.mp4"}
                for k in range(1, 5)
            ]
        def download_video(self, url, out_path):
            Path(out_path).write_bytes(b"\x00" * 30_000)
            return Path(out_path)

    captured_clips = []
    scene_plan = renderer._build_scene_durations(
        scenes=None,
        script_text="When they betray your quiet trust, silence and distance reveal everything.",
        total_dur=32.0,
    )
    assert all("they" not in (s.get("keywords") or []) for s in scene_plan)

    with patch("autotube.media.pexels_video.PexelsVideoFetcher", return_value=_FakePex()), \
         patch.object(renderer, "_harvest_fresh_character_clips", return_value=[]), \
         patch.object(renderer, "_transcode_to_bw_vertical", side_effect=lambda src, dst, *a, **kw: (captured_clips.append(Path(src)), Path(dst).write_bytes(b"v" * 25000))):
        out_cuts = renderer._prepare_and_verify_scenes(
            scene_plan=scene_plan,
            character_hint="shelby",
            work_dir=tmp_path / "work",
            total_dur=32.0,
        )

    assert len(out_cuts) == len(captured_clips) and len(captured_clips) >= 6
    assert len({p.name for p in captured_clips}) == len(captured_clips)
    assert sum(1 for p in captured_clips if p.name.startswith("pexels_noir_")) >= 4

    # 3. ShortReplicaPipeline builds structured stopword-free scenes + forwards voice_speed
    pipe = ShortReplicaPipeline()
    ref_mp4 = tmp_path / "ref.mp4"
    subprocess.run(
        [
            imageio_ffmpeg.get_ffmpeg_exe(), "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:duration=2.0:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=220:duration=2.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(ref_mp4),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    with patch.object(pipe, "_download_reference_video", return_value=(ref_mp4, "Thomas Shelby Silent Power")), \
         patch.object(pipe.renderer, "_transcribe_with_whisper", return_value=([], "People fear silence when fake friends betray your boundaries.")), \
         patch.object(pipe.renderer, "render_noir_short", return_value={"video_path": str(ref_mp4), "video_filename": ref_mp4.name, "duration": 2.0, "size_mb": 0.1}) as m_render:
        pipe.build_replica_from_url(url="https://www.youtube.com/shorts/abc123", voice_speed=0.90)

    kw = m_render.call_args.kwargs
    assert kw["voice_speed"] == 0.90
    assert kw["scenes"] and isinstance(kw["scenes"], list)
    assert "when" not in kw["scenes"][0]["search_keywords"]


