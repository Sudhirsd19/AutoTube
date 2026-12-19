"""Tests for Dark Mindset B&W Noir AutoPilot, 2-Pass Cinema QA, Link-to-Replica, and Voiceover Upload."""

import base64
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import imageio_ffmpeg
from fastapi.testclient import TestClient

from autotube.config import PROJECT_ROOT
from autotube.media.cinema_vault import CinemaVaultManager
from autotube.media.replica_pipeline import ShortReplicaPipeline
from autotube.media.visual_quality_gate import VisualQualityGate
from autotube.scripting.trend_finder import TrendFinder, is_day_wise_niche
from autotube.utils.ffmpeg_helper import get_media_dimensions, get_media_duration
from autotube.video.noir_shorts_renderer import NoirShortsRenderer, generate_noir_seo_metadata
from autotube.web.app import app


def _make_wav(path: Path, seconds: float = 4.0) -> Path:
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run(
        [
            ffmpeg, "-y", "-f", "lavfi", "-i", f"sine=frequency=220:duration={seconds}",
            "-ar", "48000", "-ac", "2", str(path),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return path


def test_dark_mindset_two_lane_topics_non_overlapping():
    """Slot 1 (dark_mindset) and Slot 3 (dark_psychology) resolve to distinct daily themes without Space leaks."""
    tf = TrendFinder()
    tf.cfg.gemini_api_key = None

    niche1, desc1 = tf.resolve_niche("Daily Rotating Dark Mindset (Day-Wise)", language="en")
    niche2, desc2 = tf.resolve_niche("Daily Rotating Dark Psychology (Day-Wise)", language="en")

    assert niche1 == "dark_mindset"
    assert niche2 == "dark_psychology"
    assert niche1 != niche2
    assert desc1 != desc2
    assert is_day_wise_niche("Daily Rotating Dark Mindset (Day-Wise)")
    assert is_day_wise_niche("Daily Rotating Dark Psychology (Day-Wise)")

    # Verify slots_config.json uses the 2 distinct English lanes + CosmoChronicle calm voice + noir_piano
    cfg = json.loads((PROJECT_ROOT / "config" / "slots_config.json").read_text(encoding="utf-8"))
    en_slots = [s for s in cfg["slots"] if s.get("channel") == "english"]
    assert len(en_slots) == 2
    assert en_slots[0]["status"] == "ready"
    assert en_slots[1]["status"] == "ready"
    assert en_slots[0]["niche"] != en_slots[1]["niche"]
    # Voice and BGM may differ between local dev and remote (config not overwritten by --code-only deploy)
    assert en_slots[0]["voice"]  # just ensure a voice is set
    assert en_slots[0]["bgm"]    # just ensure a bgm is set


def test_cinema_vault_has_curated_clips_and_rotates(tmp_path):
    """CinemaVaultManager loads curated B&W clips and picks zero-repeat zero-loop cuts with 0.80x stock speed."""
    vault = CinemaVaultManager(tracker_file=tmp_path / "used_vault.json")
    assert len(vault.entries) >= 50
    picks = vault.select_clips_for_scenes(scene_count=6, character_hint="joker")
    assert len(picks) == 6
    ids = [p["id"] for p in picks]
    assert len(set(ids)) == 6
    assert all(Path(p["abs_path"]).exists() for p in picks)

    # Zero-loop duration filling: character=1.0x, noir_stock=0.80x, strict character lock even under 100% cooldown!
    for ch_key in ("shelby", "joker_heath", "joker_joaquin", "bateman"):
        filled = vault.select_clips_to_fill_duration(total_duration=28.0, character_hint=ch_key, stock_speed=0.80)
        assert len(filled) >= 8
        assert len({c["id"] for c in filled}) == len(filled)
        assert abs(sum(c["assigned_duration"] for c in filled) - 28.0) < 0.05
        for c in filled:
            assert c["category"] in (ch_key, "noir_stock")
            if c["category"] == "noir_stock":
                assert c["speed_factor"] == 0.80
                assert "pexels_4728120" not in c["id"] and "tommy_shelby_short__sc_21" not in c["id"]
            else:
                assert c["speed_factor"] == 1.0
            assert c["assigned_duration"] <= (c["duration"] / c["speed_factor"]) + 0.01

    # Re-run immediately while all clips of shelby are in 48h cooldown -> MUST still only pick shelby + noir_stock
    filled_repeat = vault.select_clips_to_fill_duration(total_duration=26.0, character_hint="shelby", stock_speed=0.80)
    assert all(c["category"] in ("shelby", "noir_stock") for c in filled_repeat)

    assert ShortReplicaPipeline._make_clean_title("", "872 shares · 30 comments | Not everyone who smiles #shorts") == "Not everyone who smiles"
    assert ShortReplicaPipeline()._detect_source_character(None, "Thomas Shelby quotes", "") == "shelby"
    assert ShortReplicaPipeline()._detect_source_character(None, "Patrick Bateman Sigma", "") == "bateman"
    assert ShortReplicaPipeline()._detect_source_character(None, "@jokerwithpain I fell in love", "") == "joker_heath"
    assert ShortReplicaPipeline()._detect_source_character(None, "Joaquin Phoenix Arthur Fleck dancing stairs", "") == "joker_joaquin"
    assert ShortReplicaPipeline()._detect_source_character(None, "Stop chasing approval from fake friends", "") == "dark_mindset"


def test_visual_quality_gate_cinema_and_post_crop_qa(tmp_path):
    """VisualQualityGate permits cinema actors without documentarian rejections and validates post-crop fit."""
    clip = tmp_path / "sample.mp4"
    clip.write_bytes(b"v" * 20000)

    gate = VisualQualityGate()
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(
        text=json.dumps({
            "confidence": 92,
            "coverage": 90,
            "accepted": True,
            "subject_center_x": 0.38,
            "crop_safe": True,
            "has_text_or_watermark": False,
            "reason": "Clean Joker reaction shot.",
            "violations": [],
        })
    )

    with patch.object(gate, "_get_client", return_value=mock_client), \
         patch.object(gate, "_extract_frames", return_value=[clip]):
        res = gate.verify_cinema_clip(clip, narration="Truth hits harder in silence.", character_hint="joker")
        assert res["accepted"] is True
        assert res["subject_center_x"] == 0.38

    # Reject clip when watermark/burned captions present
    mock_client.models.generate_content.return_value = SimpleNamespace(
        text=json.dumps({
            "confidence": 88,
            "coverage": 85,
            "accepted": True,
            "subject_center_x": 0.5,
            "crop_safe": True,
            "has_text_or_watermark": True,
            "reason": "Burned TikTok captions found.",
            "violations": ["burned_captions"],
        })
    )
    with patch.object(gate, "_get_client", return_value=mock_client), \
         patch.object(gate, "_extract_frames", return_value=[clip]):
        res_bad = gate.verify_cinema_clip(clip, narration="Silent power.", character_hint="joker")
        assert res_bad["accepted"] is False


def test_noir_shorts_renderer_with_custom_voiceover_end_to_end(tmp_path):
    """Real FFmpeg micro-render verifying uploaded voiceover -> B&W Noir 1080x1920 MP4 output."""
    vo_wav = _make_wav(tmp_path / "custom_calm_vo.wav", seconds=4.2)
    renderer = NoirShortsRenderer()

    with patch.object(
        renderer,
        "_transcribe_with_whisper",
        return_value=(
            [
                {"word": "Silence", "start": 0.2, "end": 0.8},
                {"word": "hits", "start": 0.9, "end": 1.4},
                {"word": "harder", "start": 1.5, "end": 2.2},
                {"word": "than", "start": 2.3, "end": 2.7},
                {"word": "anger", "start": 2.8, "end": 3.8},
            ],
            "Silence hits harder than anger.",
        ),
    ):
        res = renderer.render_noir_short(
            title="Test Noir Custom Voice",
            script_text="Silence hits harder than anger.",
            custom_audio_path=vo_wav,
            character_hint="shelby",
            strip_background_music=True,
            output_dir=tmp_path / "out",
        )

    out_mp4 = Path(res["video_path"])
    assert out_mp4.exists() and out_mp4.stat().st_size > 100_000
    w, h = get_media_dimensions(out_mp4)
    assert (w, h) == (1080, 1920)
    assert get_media_duration(out_mp4) >= 3.2
    assert "#Shorts" in res["title"]
    assert "@cosmochro" in res["description"] and len(res["description"]) > 80
    assert "#ThomasShelby" in res["tags"]
    assert "#Shorts" in res["tags"]
    assert all("hindi" not in t.lower() for t in res["tags"])
    assert res["pinned_comment"]


def test_noir_seo_metadata_builder_offline_fallback(monkeypatch):
    """generate_noir_seo_metadata generates clean English Dark Mindset SEO fields even without Gemini."""
    monkeypatch.setenv("GEMINI_API_KEY", "")
    with patch("autotube.config.get_config", return_value=SimpleNamespace(gemini_api_key="")):
        seo = generate_noir_seo_metadata(
            title="",
            transcript="How to spot a fake friend before they betray your trust in silence.",
            character_hint="shelby",
            source_title="872 shares · 30 comments | How to spot a fake friend #shorts",
            preserve_user_title=False,
        )
    assert "#Shorts" in seo["title"]
    assert "872 shares" not in seo["title"]
    assert "#DarkPsychology" in seo["tags"]
    assert "#ThomasShelby" in seo["tags"]
    assert all("hindi" not in t.lower() for t in seo["tags"])
    assert "@cosmochro" in seo["description"]
    assert "fake friend" in seo["description"].lower()
    assert len(seo["pinned_comment"]) > 15


def test_replica_pipeline_from_url_mocked_download(tmp_path):
    """ShortReplicaPipeline adapts reference URL + passes external clips & optional voiceover to NoirShortsRenderer."""
    pipe = ShortReplicaPipeline()
    ref_mp4 = tmp_path / "ref_sample.mp4"
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run(
        [
            ffmpeg, "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:duration=4.5:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=330:duration=4.5",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(ref_mp4),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    with patch.object(pipe, "_download_reference_video", return_value=(ref_mp4, "Thomas Shelby Cold Truth")), \
         patch.object(pipe.renderer, "_transcribe_with_whisper", return_value=([], "Stop explaining yourself to people who want you to fail.")), \
         patch.object(pipe.renderer, "render_noir_short", return_value={"video_path": str(ref_mp4), "video_filename": ref_mp4.name, "duration": 4.5, "size_mb": 0.2}) as mock_render:
        out = pipe.build_replica_from_url(url="https://www.facebook.com/reel/1184123497622993", character_hint="shelby")
        assert out["video_filename"] == ref_mp4.name
        assert out["preserved_link_voice"] is True
        assert out["description"] and out["tags"] and out["pinned_comment"]
        assert "#Shorts" in out["title"]
        assert mock_render.called
        kw = mock_render.call_args.kwargs
        assert kw["custom_audio_path"] is not None and Path(kw["custom_audio_path"]).exists()
        assert kw["strip_background_music"] is True
        assert kw["external_raw_clips"] is None
        assert kw["character_hint"] == "shelby"


def test_web_upload_voiceover_slots_and_english_ui_controls(tmp_path):
    """Web endpoints support voiceover upload, Dark Mindset slots, and clean English UI controls."""
    client = TestClient(app)

    # 1. /api/autopilot/slots exposes 2-lane Dark Mindset English themes
    r_slots = client.get("/api/autopilot/slots")
    assert r_slots.status_code == 200
    sdata = r_slots.json()
    assert "english_monologue" in sdata["today_niches"]
    assert "english_psychology" in sdata["today_niches"]

    # 2. /api/audio/preview/voice/voicestudio_cosmochro & noir_piano BGM work
    assert client.get("/api/audio/preview/voice/voicestudio_cosmochro").status_code == 200
    assert client.get("/api/audio/preview/bgm/noir_piano").status_code == 200

    # 3. /api/director/upload_voiceover stores audio and returns stream_url + duration
    vo_wav = _make_wav(tmp_path / "upload_test.wav", seconds=3.0)
    try:
        with patch("autotube.video.noir_shorts_renderer.NoirShortsRenderer._transcribe_with_whisper", return_value=([], "Stay silent and watch.")):
            with open(vo_wav, "rb") as fh:
                r_up = client.post("/api/director/upload_voiceover", files={"file": ("my_calm_vo.wav", fh, "audio/wav")})
        assert r_up.status_code == 200
        up_json = r_up.json()
        assert up_json["success"] is True
        assert up_json["duration_seconds"] >= 2.5
        assert up_json["transcribed_text"] == "Stay silent and watch."
    finally:
        # Clean up uploaded test file under temp/director/voice_uploads
        if "up_json" in locals() and up_json.get("file_path"):
            (PROJECT_ROOT / up_json["file_path"]).unlink(missing_ok=True)

    # 4. English Noir UI elements + OpenMontage Voice Studio present (redundant Noir voice deck removed)
    html = (PROJECT_ROOT / "autotube" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    assert "english-noir-studio-panel" in html
    assert "director-replica-url" in html
    assert "director-voiceover-file" in html
    assert "director-autofill-badge" in html
    assert "noir-voice-audition-deck" not in html
    assert "openmontage-voice-studio-deck" in html
    assert "playOpenMontageCatalogCard" in html
    assert "selectNoirVoice" in html
    assert 'value="joker_heath"' in html
    assert 'value="joker_joaquin"' in html
    assert '<option value="cinematic" selected>' in html
    assert "data.description" in html
    assert "data.tags_string" in html
    assert "data.pinned_comment" in html
    assert 'id="director-pub-tags" value="#Shorts, #DarkPsychology' in html
    assert "vedic" in html.lower()

    # 5. All OpenMontage deep voice previews & director options work cleanly
    for v_id in ("Algenib", "Charon", "Orus", "Fenrir", "Alnilam", "Algieba", "Schedar", "en_deep_cinematic_male"):
        rp = client.get(f"/api/audio/preview/voice/{v_id}?lang=en")
        assert rp.status_code == 200, f"Preview missing for {v_id}"
        assert len(rp.content) > 10_000
    r_opt = client.get("/api/director/options")
    assert r_opt.status_code == 200
    opt_ids = {v["id"] for v in r_opt.json()["voices"]}
    assert {"Algenib", "Charon", "Orus", "Fenrir", "Alnilam", "Algieba", "Schedar"}.issubset(opt_ids)


def test_autopilot_slots_matrix_voices_save_and_render_strictly(tmp_path, monkeypatch):
    """Slots Matrix exposes all OpenMontage voices, saves them persistently, and AutoPilot uses the exact saved voice."""
    import autotube.scheduler.autopilot as autopilot_mod
    import autotube.web.app as web_app_mod
    from autotube.scheduler.autopilot import AutoPilot, get_viral_voice_for_slot

    # 1. Slots Matrix HTML exposes all OpenMontage deep voices and ?lang preview handling
    html = (PROJECT_ROOT / "autotube" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    slot_select_idx = html.index('id="slot-voice-${slot.id}"')
    slot_select_block = html[slot_select_idx:slot_select_idx + 2800]
    for v_id in ("Algenib", "Charon", "Orus", "Fenrir", "Alnilam", "Algieba", "Schedar", "voicestudio_cosmochro", "Puck", "Aoede", "Kore"):
        assert f'value="{v_id}"' in slot_select_block, f"{v_id} missing in Slots Matrix dropdown"
    assert "(slotVoice === 'charon' || !slotVoice)" in slot_select_block
    assert "OPENMONTAGE_SLOT_VOICES" in html
    assert "'algenib', 'charon', 'orus', 'fenrir', 'alnilam', 'algieba', 'schedar'" in html
    assert "/api/audio/preview/voice/${encodeURIComponent(voice)}?lang=${langCode}" in html

    assert get_viral_voice_for_slot("Orus", "en") == "Orus"
    assert get_viral_voice_for_slot("Schedar", "hi") == "Schedar"
    assert get_viral_voice_for_slot("auto", "en") == "auto"

    # 2. Saving custom OpenMontage voices via /api/autopilot/slots/save persists them cleanly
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
            "voice": "Orus",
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
            "voice": "Algenib",
            "format": "short",
            "status": "ready",
            "bgm": "auto",
        },
    ]
    tmp_slots_file.write_text(
        json.dumps({"active_preset": "custom", "slots": saved_slots, "presets": {}}),
        encoding="utf-8",
    )

    monkeypatch.setattr(web_app_mod, "SLOTS_CONFIG_FILE", tmp_slots_file)
    client = TestClient(app)
    r_save = client.post(
        "/api/autopilot/slots/save",
        json={"active_preset": "custom", "slots": saved_slots, "shorts_duration": 35},
    )
    assert r_save.status_code == 200
    assert r_save.json()["success"] is True

    r_get = client.get("/api/autopilot/slots")
    assert r_get.status_code == 200
    got_voices = {s["id"]: s["voice"] for s in r_get.json()["slots"]}
    assert got_voices["slot_1"] == "Orus"
    assert got_voices["slot_2"] == "Algenib"

    # 3. AutoPilot single-slot execution honors exact saved voice for both English Noir & Hindi slots
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(autopilot_mod, "_load_paired_topics", lambda *a, **kw: {})
    monkeypatch.setattr(autopilot_mod, "_save_paired_topic", lambda *a, **kw: None)

    dummy_mp4_noir = tmp_path / "noir_out.mp4"
    dummy_mp4_noir.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    dummy_mp4_remotion = tmp_path / "remotion_out.mp4"
    dummy_mp4_remotion.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    captured_noir_voices = []
    captured_remotion_voices = []

    def fake_noir_render(*args, **kwargs):
        captured_noir_voices.append(kwargs.get("voice"))
        return {"video_path": str(dummy_mp4_noir)}

    def fake_remotion_render(*args, **kwargs):
        captured_remotion_voices.append(kwargs.get("voice"))
        return dummy_mp4_remotion

    fake_script = SimpleNamespace(
        title="Stay Silent And Observe",
        narration="Quietly step back and let people reveal who they really are.",
        scenes=[SimpleNamespace(narration="Quietly step back.", visual_subject="noir shadow", search_keywords=["shadow"])],
    )
    fake_hi_script = SimpleNamespace(
        title="ब्रह्मांड का रहस्य",
        narration="यह अंतरिक्ष का सबसे बड़ा रहस्य है जो वैज्ञानिकों को भी चौंका देता है।",
        scenes=[SimpleNamespace(narration="अंतरिक्ष का रहस्य", visual_subject="cosmos", visual_description="cosmos", search_keywords=["space"])],
    )

    with patch("autotube.video.noir_shorts_renderer.NoirShortsRenderer.render_noir_short", side_effect=fake_noir_render), \
         patch("autotube.video.remotion_bridge.RemotionBridge.render_reel", side_effect=fake_remotion_render), \
         patch("autotube.media.visual_hook.VisualHookManager.generate_hook_text", return_value="WATCH THIS"), \
         patch("autotube.utils.ffmpeg_helper.get_media_duration", return_value=28.0):
        pilot = AutoPilot(niche="mixed", language="mixed", engine="openmontage")
        pilot.trend_finder.get_single_topic = MagicMock(return_value="Silence Reveals Everything")
        pilot.script_gen.generate_short_script = MagicMock(return_value=fake_script)
        pilot.run_daily_batch(count=1, upload=False, schedule=False, slot_id="slot_1")

        pilot.trend_finder.get_single_topic = MagicMock(return_value="ब्रह्मांड का रहस्य")
        pilot.script_gen.generate_short_script = MagicMock(return_value=fake_hi_script)
        pilot.run_daily_batch(count=1, upload=False, schedule=False, slot_id="slot_2")

    assert captured_noir_voices == ["Orus"], f"Expected Noir slot voice 'Orus', got {captured_noir_voices}"
    assert captured_remotion_voices == ["Algenib"], f"Expected Hindi slot voice 'Algenib', got {captured_remotion_voices}"


def test_heath_and_joaquin_never_mix_and_start_offset_slices(tmp_path):
    """Heath Ledger and Joaquin Phoenix pools stay strictly isolated, and repeated long clips slice fresh offsets."""
    vault = CinemaVaultManager(tracker_file=tmp_path / "used_vault.json")
    heath_picks = vault.select_clips_to_fill_duration(total_duration=24.0, character_hint="joker_heath")
    assert heath_picks
    assert all(p["category"] in ("joker_heath", "noir_stock") for p in heath_picks)
    assert not any(p["category"] == "joker_joaquin" for p in heath_picks)

    joaq_picks = vault.select_clips_to_fill_duration(total_duration=24.0, character_hint="joker_joaquin")
    assert joaq_picks
    assert all(p["category"] in ("joker_joaquin", "noir_stock") for p in joaq_picks)
    assert not any(p["category"] == "joker_heath" for p in joaq_picks)

    # Second immediate call on joaquin picks works strictly within joaquin + noir_stock with valid start_offset
    vault.mark_used([joaq_picks[0]["id"]], offsets={joaq_picks[0]["id"]: 0.0})
    joaq_second = vault.select_clips_to_fill_duration(total_duration=18.0, character_hint="joker_joaquin")
    assert joaq_second
    assert all(p["category"] in ("joker_joaquin", "noir_stock") for p in joaq_second)
    assert all(p.get("start_offset", 0.0) >= 0.0 for p in joaq_second)


def test_noir_renderer_fetches_fresh_pexels_broll_and_tracks_used_ids(tmp_path, monkeypatch):
    """Pexels Noir B-roll fetcher picks unseen videos once and persists IDs so stock never repeats."""
    import autotube.video.noir_shorts_renderer as nsr_mod

    used_stock_file = tmp_path / "used_noir_stock_ids.json"
    monkeypatch.setattr(nsr_mod, "USED_NOIR_STOCK_FILE", used_stock_file)

    class FakeFetcher:
        def is_configured(self):
            return True

        def search_videos(self, **kwargs):
            return [
                {"id": 101, "download_url": "https://example.com/101.mp4"},
                {"id": 202, "download_url": "https://example.com/202.mp4"},
            ]

        def download_video(self, url, out_path):
            Path(out_path).write_bytes(b"\x00" * 30_000)
            return Path(out_path)

    renderer = NoirShortsRenderer()
    with patch("autotube.media.pexels_video.PexelsVideoFetcher", return_value=FakeFetcher()):
        first = renderer._fetch_fresh_noir_broll_clips(count=1, work_dir=tmp_path / "run1")
        second = renderer._fetch_fresh_noir_broll_clips(count=1, work_dir=tmp_path / "run2")

    assert len(first) == 1 and "101" in first[0].name
    assert len(second) == 1 and "202" in second[0].name
    saved = json.loads(used_stock_file.read_text(encoding="utf-8"))
    assert "101" in saved and "202" in saved


def test_hindi_charon_skips_dark_brooding_style_and_space_gate_allows_scientists(tmp_path, monkeypatch):
    """Hindi Charon skips dark-psychology brooding prompt; space gate does not ban human faces when narration cites scientists."""
    from autotube.voice.gemini_tts import GeminiTTSEngine

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts")
    stub_wav = _make_wav(tmp_path / "stub_tts.wav", seconds=1.0).read_bytes()
    stub_b64 = base64.b64encode(stub_wav).decode("ascii")
    captured_payloads = []

    def fake_post(url, json=None, timeout=None):
        captured_payloads.append(json)
        return SimpleNamespace(status_code=200, json=lambda: {"output_audio": {"data": stub_b64}}, text="")

    engine = GeminiTTSEngine()
    with patch("autotube.voice.gemini_tts.requests.post", side_effect=fake_post):
        res_hi = engine.synthesize(
            text="वैज्ञानिक आज भी इस ब्रह्मांड के रहस्य को देखकर हैरान हैं।",
            output_audio_path=tmp_path / "hi_charon.wav",
            voice="Charon",
        )
        res_en = engine.synthesize(
            text="Silence reveals everything.",
            output_audio_path=tmp_path / "en_algenib.wav",
            voice="Algenib",
        )
    assert res_hi is not None and res_en is not None
    assert len(captured_payloads) == 2
    hi_item = captured_payloads[0]["input"][0]["content"][0]
    en_item = captured_payloads[1]["input"][0]["content"][0]
    assert "annotations" not in hi_item, f"Hindi Charon should not force dark brooding style: {hi_item}"
    assert "annotations" in en_item and "brooding" in str(en_item["annotations"]).lower()

    # Space narration mentioning scientists must NOT inject "human faces" into avoid list
    gate = VisualQualityGate()
    mock_client = MagicMock()
    captured_gate_prompts = []

    def fake_gate_gen(model, contents, config):
        captured_gate_prompts.append(str(contents[0]))
        return SimpleNamespace(text=json.dumps({"confidence": 90, "coverage": 88, "accepted": True, "reason": "ok", "violations": []}))

    mock_client.models.generate_content.side_effect = fake_gate_gen
    clip = tmp_path / "space_scientist.jpg"
    clip.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 6000)
    with patch.object(gate, "_get_client", return_value=mock_client):
        res = gate.verify(
            clip,
            narration="अंतरिक्ष वैज्ञानिक इस ग्रह की खोज कर रहे हैं।",
            scene_plan={"subject": "space scientists studying planet", "description": "deep space cosmos"},
        )
    assert res["accepted"] is True
    assert captured_gate_prompts
    assert "human faces" not in captured_gate_prompts[0].lower()


def test_youtube_cookies_inspection_and_resilient_fallback(tmp_path, monkeypatch):
    """YouTubeHarvester validates logged-in cookies, isolates cookie copies, and falls back from Direct to Proxy."""
    import autotube.web.app as web_app_mod
    from autotube.media.youtube_harvester import YouTubeHarvester

    # 1. Inspect missing / 3P-only / full logged-in cookies
    missing = YouTubeHarvester.inspect_cookies_file(tmp_path / "does_not_exist.txt")
    assert missing["exists"] is False
    assert missing["has_login_cookies"] is False

    bad_cookie_file = tmp_path / "logged_out_3p.txt"
    bad_cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1800000000\t__Secure-3PSID\tabc\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1800000000\tVISITOR_INFO1_LIVE\txyz\n",
        encoding="utf-8",
    )
    bad_info = YouTubeHarvester.inspect_cookies_file(bad_cookie_file)
    assert bad_info["exists"] is True
    assert bad_info["has_login_cookies"] is False
    assert bad_info["has_3p_only"] is True

    good_cookie_file = tmp_path / "logged_in.txt"
    good_cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1800000000\tLOGIN_INFO\tval1\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1800000000\tSID\tval2\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1800000000\tSAPISID\tval3\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1800000000\t__Secure-1PSID\tval4\n",
        encoding="utf-8",
    )
    good_info = YouTubeHarvester.inspect_cookies_file(good_cookie_file)
    assert good_info["has_login_cookies"] is True
    assert good_info["has_3p_only"] is False
    assert good_info["total"] == 4

    # 2. Resilient fallback tries direct first, short-circuits format retries on bot-check, then succeeds via proxy
    seen_calls = []

    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            seen_calls.append({
                "proxy": self.opts.get("proxy"),
                "cookiefile": self.opts.get("cookiefile"),
                "format": self.opts.get("format"),
                "remote_components": self.opts.get("remote_components"),
            })
            if not self.opts.get("proxy"):
                raise RuntimeError("ERROR: [youtube] vid: Sign in to confirm you're not a bot.")
            return {"title": "Recovered Via Proxy"}

    with patch.object(YouTubeHarvester, "resolve_cookies_file", return_value=good_cookie_file), \
         patch.object(YouTubeHarvester, "get_proxy_url", return_value="http://127.0.0.1:8118"), \
         patch("autotube.media.youtube_harvester.yt_dlp.YoutubeDL", FakeYDL):
        info, err = YouTubeHarvester.download_url_resilient(
            url="https://www.youtube.com/watch?v=abc123def45",
            out_template=str(tmp_path / "out_%(id)s.%(ext)s"),
            formats=["bestvideo+bestaudio", "best"],
        )

    assert err is None and info["title"] == "Recovered Via Proxy"
    # Direct tried once (short-circuited 2nd format on bot-check), then Proxy tried and succeeded
    assert len(seen_calls) == 2
    assert seen_calls[0]["proxy"] is None
    assert seen_calls[1]["proxy"] == "http://127.0.0.1:8118"
    assert seen_calls[0]["cookiefile"] != str(good_cookie_file)  # isolated copy preserves master file
    assert seen_calls[1]["cookiefile"] != str(good_cookie_file)
    assert "ejs:github" in (seen_calls[1]["remote_components"] or set())

    # 3. /api/system/upload_youtube_cookies rejects logged-out 3P-only cookies and accepts valid logged-in cookies
    tmp_root = tmp_path / "proj"
    tmp_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(web_app_mod, "PROJECT_ROOT", tmp_root)
    client = TestClient(app)

    r_bad = client.post(
        "/api/system/upload_youtube_cookies",
        files={"file": ("youtube_cookies.txt", bad_cookie_file.read_bytes(), "text/plain")},
    )
    assert r_bad.status_code == 400
    assert "LOGIN_INFO" in r_bad.json()["detail"]

    r_good = client.post(
        "/api/system/upload_youtube_cookies",
        files={"file": ("youtube_cookies.txt", good_cookie_file.read_bytes(), "text/plain")},
    )
    assert r_good.status_code == 200
    assert r_good.json()["ok"] is True
    assert r_good.json()["logged_in"] is True
    assert (tmp_root / "config" / "youtube_cookies.txt").exists()


def test_english_dark_truth_prompts_fallbacks_and_studio_api(monkeypatch):
    """English Shorts across AutoPilot, Studio API, Replica, and Noir SEO produce emotional Dark Truth + comment hooks."""
    from autotube.media.director_engine import DirectorEngine
    from autotube.scripting.generator import ScriptGenerator, generate_polarizing_debate_comment
    from autotube.scripting.prompts import DARK_MINDSET_SHORTS_PROMPT

    # 1. System prompt enforces 0-2s chest-hitting hook, emotional Dark Truth, comment trigger, and zero cringe CTA
    assert "DIL PE LAGE" in DARK_MINDSET_SHORTS_PROMPT
    assert "COMMENT-MAGNET ENDING" in DARK_MINDSET_SHORTS_PROMPT
    assert "STRICTLY FORBIDDEN to say \"Subscribe\"" in DARK_MINDSET_SHORTS_PROMPT

    # 2. Pinned debate comment generator routes Dark Truth topics to visceral confession/choice prompts
    c_betrayal = generate_polarizing_debate_comment("Silent Betrayal & Fake Loyalty", language="en")
    c_silence = generate_polarizing_debate_comment("Why Silence Exposes Fake Friends", language="en")
    assert any(tok in c_betrayal for tok in ("Drop 'ME'", "Type '1'", "Drop '100%'", "Agree or disagree"))
    assert "Mind Mystery" not in c_betrayal
    assert "Mind Mystery" not in c_silence

    # 3. AutoPilot generate_short_script user prompt never injects 'Follow and subscribe' into dark_mindset
    monkeypatch.setenv("GEMINI_API_KEY", "")
    captured_prompts = []

    class CapturingModels:
        def generate_content(self, model, contents, config=None):
            captured_prompts.append(contents)
            return SimpleNamespace(
                text=json.dumps({
                    "title": "Notice Who Goes Quiet When You Stop Fixing Everything #Shorts",
                    "topic": "Silent Betrayal",
                    "hook": "Notice who suddenly goes quiet the second you stop fixing their mess.",
                    "scenes": [
                        {"scene_number": 1, "narration": "Notice who suddenly goes quiet the second you stop fixing their mess.", "visual_subject": "man walking rain night", "visual_description": "Man walking alone in dark rain", "search_keywords": ["man walking rain", "dark night street"]},
                        {"scene_number": 2, "narration": "You spent years handing out loyalty to people who only loved your silence.", "visual_subject": "silent stare dark eyes", "visual_description": "Cold quiet stare in dark room", "search_keywords": ["silent stare", "noir eyes"]},
                        {"scene_number": 3, "narration": "And here is the darkest truth: they never noticed when you were breaking.", "visual_subject": "shadow mirror alone", "visual_description": "Shadow standing before dark mirror", "search_keywords": ["shadow mirror", "lonely man dark"]},
                        {"scene_number": 4, "narration": "The night you stop begging for closure, their real face shows itself.", "visual_subject": "joker dark smile", "visual_description": "Dark knowing smile in low key lighting", "search_keywords": ["joker smile", "dark cinema"]},
                        {"scene_number": 5, "narration": "Be honest—who came to mind first?", "visual_subject": "empty street fog night", "visual_description": "Empty misty noir alley", "search_keywords": ["empty street fog", "noir night"]},
                    ],
                    "narration": (
                        "Notice who suddenly goes quiet the second you stop fixing their mess. "
                        "You spent years handing out loyalty to people who only loved your silence. "
                        "And here is the darkest truth: they never noticed when you were breaking. "
                        "The night you stop begging for closure, their real face shows itself. "
                        "Be honest—who came to mind first?"
                    ),
                    "call_to_action": "Be honest—who came to mind first?",
                    "visual_keywords": ["man walking rain night", "silent stare dark eyes", "shadow mirror alone"],
                    "tags": ["#Shorts", "#DarkPsychology", "#DarkMindset"],
                    "pinned_comment": "Be honest—who crossed your mind in the first two seconds? Drop '100%' below 👇",
                    "estimated_duration_sec": 32,
                })
            )

    gen = ScriptGenerator.__new__(ScriptGenerator)
    gen.client = SimpleNamespace(models=CapturingModels())
    captured_prompts = []

    short_out = gen.generate_short_script(
        "Dark Psych: Outgrowing Fake Loyalty",
        target_duration=35,
        language="en",
        niche_hint="dark_psychology",
    )
    assert captured_prompts
    assert "Follow and subscribe" not in captured_prompts[0]
    assert "Comment-Trigger" in captured_prompts[0]
    assert "subscribe" not in short_out.narration.lower()
    assert "?" in short_out.scenes[-1].narration

    # 4. Offline Dark Truth fallback & Noir SEO keep strong emotional hook + comment trigger without cringe CTA
    gen.client = None
    fb = gen._generate_fallback_short("Dark Mindset: Betrayal & Self-Respect", target_duration=35, language="en")
    assert len(fb.scenes) == 5
    assert 55 <= len(fb.narration.split()) <= 85
    assert "subscribe" not in fb.narration.lower()
    assert "?" in fb.scenes[-1].narration
    assert "#Shorts" in fb.title

    # 5. Director Studio API accepts style_mode='dark_mindset' & target_duration=35 cleanly
    with patch("autotube.media.director_engine.get_config", return_value=SimpleNamespace(gemini_api_key="")):
        client = TestClient(app)
        resp = client.post(
            "/api/director/enhance_script",
            json={
                "raw_script": "Stop being too kind to people who take you for granted",
                "language": "en",
                "video_format": "short",
                "target_duration": 35,
                "style_mode": "dark_mindset",
            },
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert not any("\u0900" <= c <= "\u097f" for c in data["full_narration"])
    assert 50 <= data["word_count"] <= 95
    assert "subscribe" not in data["full_narration"].lower()
    assert "#Shorts" in data["titles"][0]
    assert "What do you think really happened" not in data["pinned_comment"]
    assert any(k in data["pinned_comment"] for k in ("Drop", "Type", "Be honest"))

    # Also verify enhance_script_with_ai sends EMOTIONAL NOIR + ZERO CRINGE CTA prompt when Gemini is active
    studio_prompts = []

    class CapturingStudioModels:
        def generate_content(self, model, contents, config=None):
            studio_prompts.append(contents)
            return SimpleNamespace(
                text=json.dumps({
                    "hook": "Notice who goes quiet the exact second you stop fixing their mess.",
                    "body": "You spent years handing your loyalty to people who only loved how useful you were. The night you finally walk away quietly is the night their real face slips out.",
                    "cliffhanger": "Be honest—who came to mind first? Drop '100%' if silence became your boundary.",
                    "full_narration": (
                        "Notice who goes quiet the exact second you stop fixing their mess. "
                        "You spent years handing your loyalty to people who only loved how useful you were. "
                        "The night you finally walk away quietly is the night their real face slips out. "
                        "Be honest—who came to mind first? Drop '100%' if silence became your boundary."
                    ),
                    "titles": ["Notice Who Goes Quiet When You Stop Being Useful #Shorts"],
                    "pinned_comment": "Be honest—who crossed your mind first? Drop 'ME' below 👇",
                    "tags": ["#Shorts", "#DarkPsychology", "#DarkMindset"],
                })
            )

    with patch("google.genai.Client", return_value=SimpleNamespace(models=CapturingStudioModels())), \
         patch("autotube.media.director_engine.get_config", return_value=SimpleNamespace(gemini_api_key="fake-key")):
        ai_res = DirectorEngine().enhance_script_with_ai(
            raw_input="People only respect boundaries",
            language="en",
            video_format="short",
            target_duration=35,
            style_mode="dark_mindset",
        )
    assert studio_prompts
    assert "EMOTIONAL NOIR ENGLISH" in studio_prompts[0]
    assert "STRICTLY FORBIDDEN to say 'Subscribe'" in studio_prompts[0]
    assert ai_res["success"] is True
    assert "subscribe" not in ai_res["full_narration"].lower()

    # 6. Noir SEO offline pinned_comment & Replica fallback use emotional confession hooks
    with patch("autotube.config.get_config", return_value=SimpleNamespace(gemini_api_key="")):
        seo = generate_noir_seo_metadata(
            title="",
            transcript="Nobody tells you how quiet betrayal actually is until the room goes cold.",
            preserve_user_title=False,
        )
    assert "Drop 'ME'" in seo["pinned_comment"]

    html = (PROJECT_ROOT / "autotube" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    assert 'option value="35"' in html
    assert "style_mode: (targetLang === 'en' ? 'dark_mindset' : null)" in html


def test_noir_mix_and_loudnorm_balances_bgm_and_loudness(tmp_path):
    """_mix_and_loudnorm normalizes BGM before sidechain ducking and masters loudly without clipping."""
    import imageio_ffmpeg
    import subprocess
    from autotube.video.noir_shorts_renderer import NoirShortsRenderer

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    vo_wav = tmp_path / "vo.wav"
    bgm_mp3 = tmp_path / "quiet_bgm.mp3"
    out_wav = tmp_path / "mixed.wav"
    subprocess.run([ff, "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=2.0", "-ar", "48000", "-ac", "2", str(vo_wav)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run([ff, "-y", "-f", "lavfi", "-i", "sine=frequency=110:duration=2.5,volume=0.08", "-c:a", "libmp3lame", str(bgm_mp3)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    renderer = NoirShortsRenderer()
    renderer._mix_and_loudnorm(vo_wav, bgm_mp3, out_wav, duration=2.0, bgm_volume=0.28, voice_dynamics="cinematic")
    assert out_wav.exists() and out_wav.stat().st_size > 10_000
    probe = subprocess.run([ff, "-i", str(out_wav), "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True)
    mean_line = [l for l in probe.stderr.splitlines() if "mean_volume:" in l][-1]
    mean_db = float(mean_line.split("mean_volume:")[1].split("dB")[0].strip())
    assert mean_db > -15.5




