import datetime
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from autotube.media.multi_stock_aggregator import MultiStockAggregator
from autotube.news.news_pipeline import DailyNewsPostPipeline
from autotube.news.trending_collector import TrendingNewsCollector
from autotube.scheduler import autopilot as autopilot_mod
from autotube.scripting.trend_finder import NICHE_FALLBACKS_HI, TrendFinder
from autotube.utils.file_utils import sanitize_filename
from autotube.video.remotion_bridge import REMOTION_PUBLIC_DIR, RemotionBridge


def test_remotion_bridge_pure_hindi_title_uses_safe_asset_slug_and_hashlib(tmp_path):
    """Pure Devanagari title (without ASCII chars) must stage narration under safe_asset_slug without NameError or 404."""
    bridge = RemotionBridge()
    title = "एलोरा का कैलाश मंदिर रहस्य"
    slug = sanitize_filename(title)
    props_path = REMOTION_PUBLIC_DIR / "demo-props" / f"{slug}.json"

    clip1 = tmp_path / "temple_1.mp4"
    clip2 = tmp_path / "temple_2.mp4"
    clip1.write_bytes(b"a" * 60000)
    clip2.write_bytes(b"b" * 62000)

    def fake_synth(text, output_audio_path, voice, scenes):
        Path(output_audio_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_audio_path).write_bytes(b"RIFF" + b"\x00" * 1024)
        return SimpleNamespace(duration_seconds=8.0, scene_durations=[4.0, 4.0], words=[])

    def fake_render(composition_id, props_path, output_path, progress_callback=None, is_vertical=True, **kwargs):
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"mp4data" * 10000)
        return output_path

    scenes = [
        {"scene_number": 1, "narration": "पहला दृश्य।", "visual_subject": "temple", "search_keywords": ["temple"]},
        {"scene_number": 2, "narration": "दूसरा दृश्य।", "visual_subject": "stone", "search_keywords": ["stone carving"]},
    ]

    try:
        with patch.object(bridge.tts, "synthesize", side_effect=fake_synth), \
             patch.object(bridge.multi_stock, "get_best_scene_asset", side_effect=[clip1, clip2]), \
             patch("autotube.media.youtube_harvester.YouTubeHarvester.acquire_clip_for_scene", return_value=None), \
             patch("autotube.media.visual_quality_gate.VisualQualityGate.verify", return_value={"accepted": True, "confidence": 95, "coverage": 92, "reason": "ok", "mode": "frame_qa"}), \
             patch.object(bridge, "_render_remotion_cli", side_effect=fake_render):
            out_video = bridge.render_reel(
                title=title,
                script_text="पहला दृश्य। दूसरा दृश्य।",
                scenes=scenes,
                output_dir=tmp_path,
                visual_mode="multi_cinematic",
            )

        assert out_video.exists()
        assert props_path.exists()
        props_data = json.loads(props_path.read_text(encoding="utf-8"))
        narration_src = props_data["audio"]["narration"]["src"]
        cut_src = props_data["cuts"][0]["source"]

        assert narration_src.startswith("assets/autotube_remotion/reel_")
        assert not any("\u0900" <= c <= "\u097f" for c in narration_src)
        assert narration_src.split("/")[2] == cut_src.split("/")[2]
        assert (REMOTION_PUBLIC_DIR / narration_src).exists()
    finally:
        props_path.unlink(missing_ok=True)
        if props_path.exists():
            props_path.unlink()
        try:
            for p in tmp_path.glob("*audit*"):
                if p.is_dir():
                    import shutil
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
        except Exception:
            pass


def test_remotion_bridge_preserves_clip_on_frame_qa_transient_error(tmp_path):
    """Valid stock clips are retained during Gemini 429/503 outages while hard rejections still fail."""
    clip = tmp_path / "space.mp4"
    clip.write_bytes(b"s" * 60000)

    transient_gate = MagicMock()
    transient_gate.verify.return_value = {
        "accepted": False,
        "mode": "frame_qa_transient_error",
        "reason": "429 RESOURCE_EXHAUSTED",
    }
    assert RemotionBridge._verify_scene_qa(
        transient_gate, clip, "space scene", {"subject": "space"}, 0, "Stock Visual QA", min_size=50000
    ) is True

    strict_reject_gate = MagicMock()
    strict_reject_gate.verify.return_value = {
        "accepted": False,
        "mode": "frame_qa",
        "reason": "Off-topic clip",
    }
    assert RemotionBridge._verify_scene_qa(
        strict_reject_gate, clip, "space scene", {"subject": "space"}, 0, "Stock Visual QA", min_size=50000
    ) is False


def test_multi_stock_heuristic_pick_passes_on_frame_qa_transient_error(tmp_path):
    """When Gemini semantic ranker and Vision both suffer 429/outage, high-scoring heuristic picks pass."""
    agg = object.__new__(MultiStockAggregator)
    agg.session_used_ids = set()
    agg.persistent_used_ids = set()
    agg.persistent_used_hashes = set()
    agg._is_used = lambda cid: False
    agg._is_persistent_used = lambda cid: False
    agg._get_gemini_client = lambda: None
    agg._record_asset_fingerprint = lambda *args, **kwargs: True
    agg.plan_visual_scene = lambda *args: {
        "subject": "nebula",
        "search_queries": ["deep space nebula"],
        "must_show": ["nebula"],
        "avoid": ["office"],
    }
    agg.generate_smart_queries = lambda *args: {
        "primary_query": "deep space nebula",
        "alternative_query": "",
        "mood_query": "",
        "scene_plan": {"subject": "nebula", "search_queries": ["deep space nebula"], "must_show": ["nebula"], "avoid": []},
    }

    cand = {
        "id": "pexels_999111",
        "source": "Pexels",
        "title": "deep space nebula cosmos stars",
        "tags": ["deep", "space", "nebula", "stars", "galaxy"],
        "orientation": "portrait",
        "width": 1080,
        "height": 1920,
        "duration": 10,
        "download_url": "https://example.com/nebula.mp4",
    }
    agg.gather_candidates = lambda *args, **kwargs: [dict(cand)]

    clip = tmp_path / "nebula.mp4"
    clip.write_bytes(b"n" * 60000)
    agg.download_candidate = lambda *args, **kwargs: clip

    mock_gate = MagicMock()
    mock_gate.verify.return_value = {
        "accepted": False,
        "mode": "frame_qa_transient_error",
        "reason": "429 RESOURCE_EXHAUSTED",
    }
    agg.visual_quality_gate = mock_gate

    res = agg.get_best_scene_asset(
        scene_text="Deep inside a glowing cosmic nebula.",
        title="Deep Space Nebula",
        scene_index=0,
        orientation="portrait",
    )
    assert res == clip


def test_trend_finder_cross_lingual_entities_and_exhausted_fallback(tmp_path):
    """Cross-lingual topics collide reliably and exhausted fallback pools never recycle covered topics."""
    hist_file = tmp_path / "published_history.json"
    used_pool = list(NICHE_FALLBACKS_HI["ancient_engineering"])
    hist_file.write_text(json.dumps({"topics": used_pool, "video_ids": []}, ensure_ascii=False), encoding="utf-8")

    tf = TrendFinder()
    tf.history_file = hist_file
    tf.cfg.gemini_api_key = None

    assert tf._is_topic_similar("गोबेक्लि तेपे: 12000 साल पुराना पत्थर का मंदिर", ["The 12000-Year-Old Gobekli Tepe Secret"]) is True
    assert tf._is_topic_similar("लोहे के खंभे पर जंग क्यों नहीं लगता?", ["The 1600-Year-Old Iron Pillar of Delhi Mystery"]) is True
    assert tf._is_topic_similar("धरती की ग्रेविटी 5 सेकंड के लिए खत्म हो जाए", ["What If Earth Lost Gravity For Exactly 5 Seconds"]) is True

    generated = [
        tf.get_single_topic(niche="ancient_engineering", language="hi"),
        tf.get_single_topic(niche="ancient_engineering", language="hi"),
        tf.get_single_topic(niche="ancient_engineering", language="hi"),
    ]
    assert len(set(generated)) == 3
    for idx, t in enumerate(generated):
        assert not tf._is_topic_similar(t, used_pool)
        others = generated[:idx] + generated[idx + 1:]
        assert not tf._is_topic_similar(t, others)


def test_autopilot_ignores_stale_non_paired_topic_and_skips_succeeded_slots(tmp_path, monkeypatch):
    """Non-paired slots never reuse stale daily_paired_topics entries, and batch runs skip tracker-succeeded slots."""
    paired_file = tmp_path / "daily_paired_topics.json"
    tracker_file = tmp_path / "slot_execution_tracker.json"
    monkeypatch.setattr(autopilot_mod, "PAIRED_TOPICS_FILE", paired_file)
    monkeypatch.setattr(autopilot_mod, "TRACKER_FILE", tracker_file)

    slot1 = {
        "id": "slot_1",
        "hour": 9,
        "minute": 0,
        "tz": "ist",
        "language": "hi",
        "channel": "hindi",
        "niche": "space",
        "format": "short",
    }
    slot2 = {
        "id": "slot_2",
        "hour": 14,
        "minute": 0,
        "tz": "ist",
        "language": "hi",
        "channel": "hindi",
        "niche": "space",
        "format": "short",
        "pair_with": "slot_1",
    }
    slot1_date = autopilot_mod._slot_local_date_str(slot1)
    paired_file.write_text(
        json.dumps({slot1_date: {"slot_1": "पुराना घिसा-पिटा विषय"}}, ensure_ascii=False),
        encoding="utf-8",
    )

    pilot = autopilot_mod.AutoPilot(niche="daily", language="mixed", engine="openmontage")
    pub_hist = tmp_path / "published_history.json"
    pub_hist.write_text('{"topics": [], "video_ids": []}', encoding="utf-8")
    pilot.trend_finder.history_file = pub_hist
    monkeypatch.setattr(pilot, "load_configured_slots", lambda slot_id=None: [slot1, slot2])
    monkeypatch.setattr(pilot.trend_finder, "get_single_topic", lambda niche, language="en": "ताज़ा नया अंतरिक्ष रहस्य")

    fake_video = tmp_path / "rendered.mp4"
    fake_video.write_bytes(b"v" * 70000)

    fake_script = SimpleNamespace(
        title="ताज़ा नया अंतरिक्ष रहस्य",
        narration="यह नया वीडियो है।",
        scenes=[{"scene_number": 1, "narration": "यह नया वीडियो है।"}],
        tags=["#space"],
        pinned_comment="",
        chapters=[],
    )

    monkeypatch.setattr(pilot.script_gen, "generate_short_script", lambda *args, **kwargs: fake_script)
    monkeypatch.setattr(pilot, "_publish_facebook_reel_if_needed", lambda *args, **kwargs: None)
    monkeypatch.setattr(pilot, "_cleanup_temp", lambda *args, **kwargs: None)
    monkeypatch.setattr(pilot.uploader, "upload_video", lambda **kwargs: f"https://youtube.com/shorts/{kwargs['title'][:5]}")
    monkeypatch.setattr("autotube.media.visual_hook.VisualHookManager.generate_hook_text", lambda *args, **kwargs: "नया रहस्य")
    monkeypatch.setattr("autotube.video.thumbnail.ThumbnailGenerator.generate_high_ctr_thumbnail", lambda *args, **kwargs: None)
    monkeypatch.setattr("autotube.utils.ffmpeg_helper.get_media_duration", lambda *args, **kwargs: 25.0)

    mock_bridge = MagicMock()
    mock_bridge.render_reel.return_value = fake_video
    mock_bridge.last_fb_video = None

    monkeypatch.setattr("autotube.video.remotion_bridge.RemotionBridge", lambda: mock_bridge)

    urls1 = pilot.run_daily_batch(count=2, upload=True, schedule=False, slot_id=None)
    assert len(urls1) == 2
    rendered_titles = [c.kwargs["title"] for c in mock_bridge.render_reel.call_args_list]
    assert rendered_titles == ["ताज़ा नया अंतरिक्ष रहस्य", "ताज़ा नया अंतरिक्ष रहस्य"]
    assert autopilot_mod._is_slot_tracker_succeeded("slot_1", slot1_date) is True
    assert autopilot_mod._is_slot_tracker_succeeded("slot_2", autopilot_mod._slot_local_date_str(slot2)) is True
    tracker_data = json.loads(tracker_file.read_text(encoding="utf-8"))
    assert tracker_data["version"] == 1
    assert f"{slot1_date}::slot_1" in tracker_data["jobs"]

    # Running full batch again on the same day skips already-succeeded slots cleanly
    pilot.trend_finder.get_single_topic = MagicMock(side_effect=AssertionError("Should not generate topics for completed slots"))
    urls2 = pilot.run_daily_batch(count=2, upload=True, schedule=False, slot_id=None)
    assert urls2 == []


def test_news_pipeline_persists_story_and_blocks_cross_lingual_duplicate(tmp_path, monkeypatch):
    """FB news history persists `story` metadata and detects Hindi/English overlap for OpenAI robotics."""
    hist_path = tmp_path / "fb_news_history.json"
    monkeypatch.setattr("autotube.news.news_pipeline.POSTS_LOG_FILE", hist_path)
    monkeypatch.setattr("autotube.news.trending_collector.HISTORY_FILE", hist_path)

    DailyNewsPostPipeline._record_post_history({
        "title": "ओपनएआई ने बंद की अपनी रोबोटिक्स टीम",
        "card_path": "card.jpg",
        "caption": "cap",
        "story": {
            "headline_en": "OpenAI Shuts Down Robotics Division",
            "subject": "OpenAI",
            "category": "TECH & AI UPDATE",
        },
        "facebook_published": True,
        "post_id": "123",
        "post_url": "https://fb.com/123",
        "timestamp": 9999999999,
    })

    saved = json.loads(hist_path.read_text(encoding="utf-8"))
    assert saved[0]["story"]["headline_en"] == "OpenAI Shuts Down Robotics Division"

    collector = TrendingNewsCollector()
    collector.client = None
    assert "openai" in collector.extract_keywords("ओपनएआई ने बंद की अपनी रोबोटिक्स टीम")
    assert "robotics" in collector.extract_keywords("ओपनएआई ने बंद की अपनी रोबोटिक्स टीम")

    past_records = collector.get_past_published_history(days=36500)
    curated = collector.curate_top_story(
        candidates=[{"title": "OpenAI Disbands Robotics Team After Shift", "link": "https://example.com"}],
        past_records=past_records,
    )
    assert "openai" not in curated["headline_en"].lower()


def test_autopilot_no_upload_does_not_crash_with_unbound_video_url(tmp_path, monkeypatch):
    """Running AutoPilot with upload=False must not raise UnboundLocalError on video_url or render unnecessary FB variant."""
    monkeypatch.setattr(autopilot_mod, "PAIRED_TOPICS_FILE", tmp_path / "paired.json")
    monkeypatch.setattr(autopilot_mod, "TRACKER_FILE", tmp_path / "tracker.json")

    slot_hi = {
        "id": "slot_2",
        "hour": 13,
        "minute": 30,
        "tz": "ist",
        "language": "hi",
        "channel": "hindi",
        "niche": "quantum_matrix",
        "format": "short",
    }

    pilot = autopilot_mod.AutoPilot(niche="daily", language="hi", engine="openmontage")
    pub_hist = tmp_path / "published_history.json"
    pub_hist.write_text('{"topics": [], "video_ids": []}', encoding="utf-8")
    pilot.trend_finder.history_file = pub_hist
    monkeypatch.setattr(pilot, "load_configured_slots", lambda slot_id=None: [slot_hi])
    monkeypatch.setattr(pilot.trend_finder, "get_single_topic", lambda niche, language="hi": "क्वांटम समय रहस्य")

    fake_video = tmp_path / "rendered_hi.mp4"
    fake_video.write_bytes(b"v" * 70000)
    fake_script = SimpleNamespace(
        title="क्वांटम समय रहस्य",
        narration="समय और क्वांटम भौतिकी का अद्भुत रहस्य।",
        scenes=[SimpleNamespace(narration="समय और क्वांटम भौतिकी।", visual_subject="quantum time", search_keywords=["quantum physics"])],
        tags=["#quantum"],
        pinned_comment="",
        chapters=[],
    )
    monkeypatch.setattr(pilot.script_gen, "generate_short_script", lambda *args, **kwargs: fake_script)
    monkeypatch.setattr(pilot, "_cleanup_temp", lambda *args, **kwargs: None)
    monkeypatch.setattr("autotube.media.visual_hook.VisualHookManager.generate_hook_text", lambda *args, **kwargs: "रहस्य")
    monkeypatch.setattr("autotube.utils.ffmpeg_helper.get_media_duration", lambda *args, **kwargs: 28.0)

    mock_bridge = MagicMock()
    mock_bridge.render_reel.return_value = fake_video
    mock_bridge.last_fb_video = None
    monkeypatch.setattr("autotube.video.remotion_bridge.RemotionBridge", lambda: mock_bridge)

    fb_calls = []
    monkeypatch.setattr(pilot, "_publish_facebook_reel_if_needed", lambda *args, **kwargs: fb_calls.append(kwargs) or False)

    # upload=False must NOT trigger UnboundLocalError and must skip redundant FB variant rendering
    res_no_upload = pilot.run_daily_batch(count=1, upload=False, schedule=False, slot_id="slot_2")
    assert res_no_upload == []
    assert mock_bridge.render_reel.call_args.kwargs["render_fb_variant"] is False
    assert len(fb_calls) == 1 and fb_calls[0]["upload"] is False

    # upload=True for Hindi short MUST request render_fb_variant=True and invoke YT + FB
    monkeypatch.setattr("autotube.video.thumbnail.ThumbnailGenerator.generate_high_ctr_thumbnail", lambda *args, **kwargs: None)
    monkeypatch.setattr(pilot.uploader, "upload_video", lambda **kwargs: "https://youtu.be/test_hi_1")
    res_upload = pilot.run_daily_batch(count=1, upload=True, schedule=False, slot_id="slot_2")
    assert res_upload == ["https://youtu.be/test_hi_1"]
    assert mock_bridge.render_reel.call_args.kwargs["render_fb_variant"] is True
    assert len(fb_calls) == 2 and fb_calls[1]["upload"] is True


def test_hindi_extractor_word_boundary_prevents_substring_hijacks(monkeypatch):
    """Short triggers like 'sun', 'dna', or 'सन' must not hijack unrelated words like 'sunbeams', 'kidnap', or 'इंसान'."""
    from autotube.media.hindi_visual_extractor import extract_english_visual_queries

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("autotube.media.hindi_visual_extractor.get_config", lambda: SimpleNamespace(gemini_api_key=""))

    res_hi = extract_english_visual_queries(
        "इंसान सुबह के समय शांत वातावरण में आगे बढ़ता है।",
        topic="प्राचीन ज्ञान और रहस्य",
        scene_idx=0,
    )
    assert "solar" not in res_hi["subject"].lower()
    assert "sun surface" not in " ".join(res_hi["must_show"]).lower()

    res_en = extract_english_visual_queries(
        "Notice how sunbeams illuminate ancient stone ruins after kidnap attempts fail.",
        topic="Ancient Machu Picchu Walls",
        scene_idx=1,
    )
    assert "solar flares" not in " ".join(res_en["must_show"]).lower()
    assert "rotating dna" not in " ".join(res_en["must_show"]).lower()


def test_pexels_fetcher_prefers_1080p_over_huge_4k_streams():
    """Portrait Pexels selection chooses 1080x1920 HD instead of 2160x3840 4K when both exist."""
    from autotube.media.pexels_video import PexelsVideoFetcher

    files = [
        {"id": 1, "width": 2160, "height": 3840, "link": "https://example.com/4k.mp4"},
        {"id": 2, "width": 720, "height": 1280, "link": "https://example.com/720p.mp4"},
        {"id": 3, "width": 1080, "height": 1920, "link": "https://example.com/1080p.mp4"},
    ]
    picked = PexelsVideoFetcher._select_preferred_video_file(files, "portrait")
    assert picked is not None
    assert picked["id"] == 3


def test_multi_stock_gemini_json_cooldown_skips_rate_limited_model(monkeypatch):
    """A model hitting 429 RESOURCE_EXHAUSTED enters cooldown and subsequent calls skip directly to fallback."""
    from autotube.media import multi_stock_aggregator as msa_mod

    agg = object.__new__(MultiStockAggregator)
    tried = []

    class _FakeModels:
        def generate_content(self, model, contents, config):
            tried.append(model)
            if model == msa_mod.CANDIDATE_GEMINI_MODELS[0]:
                raise RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded")
            return SimpleNamespace(text='{"subject": "deep ocean"}')

    fake_client = SimpleNamespace(models=_FakeModels())
    with msa_mod._QUOTA_COOLDOWN_LOCK:
        msa_mod._MODEL_QUOTA_COOLDOWN_UNTIL.clear()

    out1 = agg._call_gemini_json(fake_client, "prompt 1", "Test")
    assert out1 == {"subject": "deep ocean"}
    assert tried == [msa_mod.CANDIDATE_GEMINI_MODELS[0], msa_mod.CANDIDATE_GEMINI_MODELS[1]]

    tried.clear()
    out2 = agg._call_gemini_json(fake_client, "prompt 2", "Test")
    assert out2 == {"subject": "deep ocean"}
    assert tried == [msa_mod.CANDIDATE_GEMINI_MODELS[1]]


def test_visual_waterfall_youtube_heal_no_sc_gate_or_orientation_errors(tmp_path, monkeypatch):
    """YouTube healing and Tier 3.5/last-resort AI motion recovery in visual_waterfall must not hit sc/gate/orientation/PROJECT_ROOT errors."""
    from autotube.media import visual_waterfall as vw

    assert hasattr(vw, "PROJECT_ROOT")

    s1 = SimpleNamespace(
        narration="धरती के भीतर छिपी चुंबकीय नदियाँ।",
        visual_subject="earth molten iron core",
        visual_description="Molten iron core inside planet earth",
        search_keywords=["earth iron core"],
        must_show=["molten core"],
        avoid=["person"],
    )
    script = SimpleNamespace(
        topic="Earth Magnetic Field",
        title="धरती का चुंबकीय रहस्य",
        narration=s1.narration,
        scenes=[s1],
        visual_keywords=["earth magnetic field"],
        character=None,
    )

    bad_stock = tmp_path / "bad_stock.mp4"
    bad_stock.write_bytes(b"s" * 20000)
    healed_yt = tmp_path / "healed_yt.mp4"
    healed_yt.write_bytes(b"y" * 25000)

    class _FakeGate:
        strict = True

        def __init__(self, *a, **kw):
            pass

        def verify(self, clip_path, narration, plan=None):
            if "bad_stock" in str(clip_path):
                return {"accepted": False, "reason": "wrong lava"}
            return {"accepted": True, "confidence": 90, "coverage": 90, "reason": "ok"}

    # MultiStockAggregator fails QA (returns None), then StockFetcher returns [bad_stock],
    # bypassing missing_for_yt / missing_slot_indices / missing_ai_indices so gate wasn't bound earlier.
    # Then _find_unapproved_scene_indices flags [0], and YouTubeHarvester heals it with healed_yt.
    monkeypatch.setattr("autotube.media.multi_stock_aggregator.MultiStockAggregator.get_best_scene_asset", lambda *a, **kw: None)
    monkeypatch.setattr("autotube.media.stock_fetcher.StockFetcher.fetch_best_visual_for_scene", lambda *a, **kw: None)
    monkeypatch.setattr("autotube.media.stock_fetcher.StockFetcher.fetch_scene_visual_assets", lambda *a, **kw: [bad_stock])
    monkeypatch.setattr(vw, "VisualQualityGate", _FakeGate)
    monkeypatch.setattr(vw, "_find_unapproved_scene_indices", lambda *a, **kw: [0])
    monkeypatch.setattr(
        "autotube.media.youtube_harvester.YouTubeHarvester.acquire_clip_for_scene",
        lambda self, query_or_url, output_path, **kw: (Path(output_path).write_bytes(b"y" * 25000), Path(output_path))[1],
    )

    assets = vw.acquire_scene_visuals_waterfall(
        script=script,
        output_dir=tmp_path,
        slug="earth_test",
        orientation="portrait",
        max_scenes=1,
    )
    assert len(assets) == 1
    assert assets[0].exists()
    assert "_yt_healed_scene_01.mp4" in assets[0].name


def test_visual_waterfall_ai_motion_uses_width_height_not_orientation(tmp_path, monkeypatch):
    """Tier 3.5 AI recovery and last-resort healing call _image_to_motion_clip with width/height, never invalid orientation kwarg."""
    from autotube.media import visual_waterfall as vw

    s1 = SimpleNamespace(
        narration="Deep ocean glowing jellyfish.",
        visual_subject="bioluminescent jellyfish",
        visual_description="Glowing jellyfish in deep ocean",
        search_keywords=["jellyfish"],
    )
    script = SimpleNamespace(topic="Ocean Jellyfish", title="Ocean Jellyfish", narration=s1.narration, scenes=[s1], visual_keywords=["jellyfish"])
    fake_img = tmp_path / "ai.jpg"
    fake_img.write_bytes(b"\xff\xd8\xff" + b"0" * 15000)

    seen_calls = []

    def strict_motion_clip(image_path, output_path, duration=6.0, fps=30, width=1080, height=1920, motion_type=0):
        seen_calls.append((width, height))
        Path(output_path).write_bytes(b"m" * 25000)
        return Path(output_path)

    monkeypatch.setattr("autotube.media.multi_stock_aggregator.MultiStockAggregator.get_best_scene_asset", lambda *a, **kw: None)
    monkeypatch.setattr("autotube.media.stock_fetcher.StockFetcher.fetch_best_visual_for_scene", lambda *a, **kw: None)
    monkeypatch.setattr("autotube.media.stock_fetcher.StockFetcher.fetch_scene_visual_assets", lambda *a, **kw: None)
    monkeypatch.setattr("autotube.media.youtube_harvester.YouTubeHarvester.acquire_clip_for_scene", lambda *a, **kw: None)
    monkeypatch.setattr("autotube.media.ai_visuals.VisualGenerator.generate_image", lambda *a, **kw: fake_img)
    monkeypatch.setattr(vw, "_image_to_motion_clip", strict_motion_clip)
    monkeypatch.setattr(vw, "_find_unapproved_scene_indices", lambda *a, **kw: [])

    res = vw.acquire_scene_visuals_waterfall(script=script, output_dir=tmp_path, slug="jelly", orientation="portrait", max_scenes=1)
    assert len(res) == 1
    assert seen_calls == [(1080, 1920)]


def test_remotion_recovery_and_pexels_offset_avoid_rejected_cache_repeat(tmp_path, monkeypatch):
    """PexelsVideoFetcher skip_cache+pick_offset advances candidates, and _acquire_recovery_visual_clip avoids human figures and retries Pixabay/Pexels photos."""
    from PIL import Image
    from autotube.media.pexels_video import PexelsVideoFetcher
    from autotube.video.remotion_bridge import RemotionBridge

    monkeypatch.setattr("autotube.media.pexels_video.PEXELS_CACHE_DIR", tmp_path / "pexels_cache")
    (tmp_path / "pexels_cache").mkdir(parents=True, exist_ok=True)
    fetcher = PexelsVideoFetcher(api_key="test-key")
    monkeypatch.setattr(
        fetcher,
        "search_videos",
        lambda *a, **kw: [
            {"id": 111, "duration": 10, "width": 1080, "height": 1920, "download_url": "https://ex/111.mp4"},
            {"id": 222, "duration": 10, "width": 1080, "height": 1920, "download_url": "https://ex/222.mp4"},
        ],
    )
    monkeypatch.setattr(fetcher, "download_video", lambda url, out: (Path(out).write_bytes(b"v" * 60000), Path(out))[1])
    v0 = fetcher.get_scene_video("deep ocean", scene_index=0, skip_cache=False, pick_offset=0)
    v1 = fetcher.get_scene_video("deep ocean", scene_index=0, skip_cache=True, pick_offset=1)
    assert v0 is not None and v1 is not None and v0 != v1

    # Test recovery clip builder uses photo offset & converts approved non-blank image to motion clip
    bridge = RemotionBridge()
    bridge.multi_stock.pexels_fetcher = fetcher
    monkeypatch.setattr(fetcher, "get_scene_video", lambda *a, **kw: None)
    bad_img = tmp_path / "bad_diver.jpg"
    good_img = tmp_path / "good_jellyfish.jpg"
    Image.new("RGB", (600, 900), (20, 40, 80)).save(bad_img)
    # Give good_img rich visual contrast so inspect_screenshot_pixels approves it
    im_g = Image.new("RGB", (600, 900), (15, 35, 75))
    for y in range(100, 800, 40):
        for x in range(50, 550):
            im_g.putpixel((x, y), (180, 220, 255))
    im_g.save(good_img)

    monkeypatch.setattr(bridge.multi_stock.ai_visuals, "generate_image", lambda *a, **kw: bad_img)
    monkeypatch.setattr(
        fetcher,
        "get_scene_photo",
        lambda *a, pick_offset=0, **kw: bad_img if pick_offset == 0 else good_img,
    )
    monkeypatch.setattr(
        "autotube.media.visual_waterfall._image_to_motion_clip",
        lambda image_path, output_path, **kw: (Path(output_path).write_bytes(b"m" * 30000), Path(output_path))[1],
    )

    mock_gate = MagicMock()
    mock_gate.min_confidence = 85
    mock_gate.min_coverage = 80
    mock_gate.verify.side_effect = lambda p, *a, **kw: (
        {"accepted": False, "mode": "frame_qa", "reason": "unwanted_human_actor"}
        if "bad_diver" in str(p)
        else {"accepted": True, "mode": "frame_qa", "confidence": 90, "coverage": 90, "reason": "ok"}
    )
    monkeypatch.setattr("autotube.media.visual_quality_gate.VisualQualityGate.verify", mock_gate.verify)

    mot = bridge._acquire_recovery_visual_clip(
        scene_idx=0,
        sentence="अगर आपको लगता है कि समंदर की गहराइयों में सिर्फ मछलियां तैरती हैं, तो इस पारदर्शी शिकारी को देखिए।",
        scene_plan={"subject": "deep ocean trench", "search_queries": ["deep ocean trench"]},
        staging_dir=tmp_path,
        dur_s=4.5,
        is_vertical=True,
        gate=mock_gate,
        orientation="portrait",
        fallback_query="deep ocean trench",
        title="समंदर के पाताल का सबसे खौफनाक शिकारी",
    )
    assert mot is not None and mot.exists()


def test_remotion_auto_heal_resolves_english_plan_for_hindi_scenes(tmp_path, monkeypatch):
    """Post-Render Auto-Heal and render_reel persist English subject/queries onto Hindi scene dicts."""
    from autotube.video.remotion_bridge import REMOTION_PUBLIC_DIR, RemotionBridge

    bridge = RemotionBridge()
    title = "ब्लैक होल होलोग्राम हील टेस्ट"
    slug = sanitize_filename(title)
    good_clip = tmp_path / "bh_good.mp4"
    good_clip.write_bytes(b"ftyp" + b"\x01" * 60000)

    monkeypatch.setattr(bridge.tts, "synthesize", lambda *a, **kw: SimpleNamespace(duration_seconds=5.0, scene_durations=[5.0], words=[]))
    monkeypatch.setattr(bridge.multi_stock, "get_best_scene_asset", lambda *a, **kw: good_clip)
    monkeypatch.setattr("autotube.media.youtube_harvester.YouTubeHarvester.acquire_clip_for_scene", lambda *a, **kw: None)
    monkeypatch.setattr("autotube.media.visual_quality_gate.VisualQualityGate.verify", lambda *a, **kw: {"accepted": True, "confidence": 92, "coverage": 90, "mode": "frame_qa"})
    monkeypatch.setattr(bridge, "_prepare_staged_clip", lambda src_path, dst_path, **kw: (Path(dst_path).write_bytes(b"s" * 60000), Path(dst_path))[1])
    monkeypatch.setattr("autotube.video.remotion_bridge.get_media_duration", lambda p: 5.0)
    monkeypatch.setattr(
        bridge,
        "_render_remotion_cli",
        lambda composition_id, props_path, output_path, **kw: (Path(output_path).parent.mkdir(parents=True, exist_ok=True), Path(output_path).write_bytes(b"v" * 60000), Path(output_path))[2],
    )

    captured_heal_plans = []
    monkeypatch.setattr(
        bridge,
        "_acquire_recovery_visual_clip",
        lambda **kw: (captured_heal_plans.append(kw["scene_plan"]), good_clip)[1],
    )
    audit_seq = iter([
        {"passed": False, "blank_scenes": [], "mismatched_scenes": [1], "scenes": [{"scene": 1, "passed": False, "reason": "wrong ruins"}]},
        {"passed": True, "blank_scenes": [], "mismatched_scenes": [], "scenes": [{"scene": 1, "passed": True}]},
    ])
    monkeypatch.setattr("autotube.video.video_verifier.verify_rendered_video_screenshots", lambda *a, **kw: next(audit_seq))

    scenes = [{"scene_number": 1, "narration": "ब्लैक होल के भीतर क्वांटम मैट्रिक्स कोड और प्रकाश की किरणें।", "visual_subject": "", "search_keywords": []}]
    try:
        # Force auto-heal stock step to return None so _acquire_recovery_visual_clip receives heal_plan
        stock_calls = {"n": 0}
        def fake_stock(*a, **kw):
            stock_calls["n"] += 1
            return good_clip if stock_calls["n"] == 1 else None
        monkeypatch.setattr(bridge.multi_stock, "get_best_scene_asset", fake_stock)

        out = bridge.render_reel(
            title=title,
            script_text=scenes[0]["narration"],
            scenes=scenes,
            output_dir=tmp_path,
            visual_mode="multi_cinematic",
        )
        assert out.exists()
        assert len(captured_heal_plans) == 1
        hp = captured_heal_plans[0]
        assert hp["subject"] and not any("\u0900" <= c <= "\u097f" for c in hp["subject"])
        assert len(hp["search_queries"]) > 0
        assert "ancient ruins" in hp["avoid"]
    finally:
        (REMOTION_PUBLIC_DIR / "demo-props" / f"{slug}.json").unlink(missing_ok=True)


def test_ai_visuals_pollinations_402_aborts_without_sleeping(tmp_path, monkeypatch):
    """Without POLLINATIONS_API_KEY, a 402 response must abort retries immediately without sleeping."""
    from autotube.media.ai_visuals import VisualGenerator

    monkeypatch.delenv("POLLINATIONS_API_KEY", raising=False)
    sleeps = []
    monkeypatch.setattr("autotube.media.ai_visuals.time.sleep", lambda s: sleeps.append(s))
    calls = []

    class _Resp402:
        status_code = 402
        headers = {"content-type": "application/json"}
        content = b"{}"

    monkeypatch.setattr("autotube.media.ai_visuals.requests.get", lambda *a, **kw: (calls.append(a[0]) or _Resp402()))
    gen = VisualGenerator()
    ok = gen._fetch_pollinations_image("deep sea creature", tmp_path / "x.jpg", 1080, 1920, allow_photo_fallback=False)
    assert ok is False
    assert sleeps == []
    assert len(calls) == 1


def test_hindi_earth_title_never_poisons_magma_scene_with_earth_from_space(monkeypatch):
    """'धरती' in title must not overwrite a 'magma chamber' scene's must_show/queries with 'Earth from space'."""
    from autotube.media.hindi_visual_extractor import extract_english_visual_queries

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("autotube.media.hindi_visual_extractor.get_config", lambda: SimpleNamespace(gemini_api_key=""))

    res = extract_english_visual_queries(
        "धरती की गहरी परतों में मैग्मा चैंबर और उबलता लावा मौजूद है।",
        topic="धरती की सबसे गहरी और रहस्यमयी परतें",
        scene_idx=1,
    )
    assert "earth from space" not in [m.lower() for m in res.get("must_show", [])]
    assert any(k in res["subject"].lower() for k in ("magma", "lava", "volcan"))



