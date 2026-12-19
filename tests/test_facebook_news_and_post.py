"""Unit and integration tests for Facebook News Post & Photo Publishing Engine."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest

from autotube.config import PROJECT_ROOT
from autotube.uploader.facebook_upload import FacebookReelsUploader, FacebookPageManager
from autotube.news.trending_collector import TrendingNewsCollector
from autotube.news.news_card_generator import NewsCardGenerator
from autotube.news.news_post_generator import NewsPostGenerator


def test_facebook_uploader_has_publish_photo():
    """Verify FacebookReelsUploader and alias have publish_photo method."""
    uploader = FacebookReelsUploader()
    assert hasattr(uploader, "publish_photo")
    assert callable(uploader.publish_photo)
    assert FacebookPageManager is FacebookReelsUploader


def test_facebook_slots_config_has_fb_post_slot():
    """Verify slots_config.json contains the 05:30 PM (17:30) IST Facebook News Post slot."""
    config_path = PROJECT_ROOT / "config" / "slots_config.json"
    assert config_path.exists()
    with open(config_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    growth_slots = data.get("presets", {}).get("growth_4", [])
    fb_slot = next((s for s in growth_slots if s.get("id") == "slot_fb_post"), None)
    assert fb_slot is not None, "slot_fb_post not found in growth_4 preset"
    assert fb_slot.get("hour") == 17
    assert fb_slot.get("minute") == 30
    assert fb_slot.get("tz") == "IST"
    assert fb_slot.get("channel") == "facebook"
    assert fb_slot.get("format") == "fb_post"


def test_news_card_generator_finds_browser():
    """Verify NewsCardGenerator detects a browser binary for headless rendering."""
    card_gen = NewsCardGenerator()
    assert card_gen.browser_bin is not None
    assert Path(card_gen.browser_bin).exists() or card_gen.browser_bin in ["chromium-browser", "chromium", "google-chrome"]


def test_news_card_render_1080x1080():
    """Verify NewsCardGenerator renders an exact 1080x1080 image."""
    card_gen = NewsCardGenerator()
    sample_img = PROJECT_ROOT / "assets" / "news_fallback" / "jensen_huang.jpg"
    if not sample_img.exists():
        pytest.skip("Sample image not found for card test")

    content = {
        "card_category": "TECH & AI UPDATE",
        "card_tag_hindi": "NVIDIA CEO का बड़ा ऐलान",
        "card_headline_line1": "“अब बच्चों को कोडिंग मत सिखाओ!",
        "card_headline_line2": "AI खुद सॉफ्टवेयर बनाएगा”",
        "card_highlight_text": "AI खुद सॉफ्टवेयर बनाएगा",
        "card_speaker": "— जेन्सन हुआंग (Jensen Huang, CEO - NVIDIA)",
    }
    out_path = PROJECT_ROOT / "temp" / "test_rendered_card.jpg"
    res_path = card_gen.render_card(image_path=sample_img, content=content, output_path=out_path)
    assert res_path.exists()

    from PIL import Image
    im = Image.open(res_path)
    assert im.size == (1080, 1080)


def test_trending_collector_rss():
    """Verify TrendingNewsCollector can fetch RSS items."""
    collector = TrendingNewsCollector()
    items = collector.fetch_rss_items(query="NVIDIA", max_items=5)
    assert isinstance(items, list)
    if items:
        assert "title" in items[0]
        assert "link" in items[0]


def test_post_generator_structure():
    """Verify NewsPostGenerator produces required fields and Hindi content."""
    gen = NewsPostGenerator()
    dummy_story = {
        "headline_en": "NVIDIA CEO Says Coding is Obsolete in AI Era",
        "summary": "Jensen Huang tells World Government Summit that AI will write software so kids do not need to code.",
        "subject": "Jensen Huang",
        "category": "TECH & AI UPDATE",
        "tag_hindi": "NVIDIA CEO का बड़ा ऐलान",
        "photo_credit": "Reuters",
    }
    content = gen.generate_post_content(dummy_story)
    assert "card_headline_line1" in content
    assert "card_headline_line2" in content
    assert "post_caption" in content
    assert len(content["post_caption"]) > 100
    # Caption must have poll question
    assert "1️⃣" in content["post_caption"] or "2️⃣" in content["post_caption"] or "1" in content["post_caption"]


def test_facebook_reel_caption_strips_shorts_and_youtube_tags():
    """Verify Facebook Reel caption generator removes #Shorts and YouTube tags."""
    uploader = FacebookReelsUploader()
    raw_title = "प्रशांत महासागर का रहस्य! The Pacific Mystery #Shorts"
    raw_desc = "चैनल को सब्सक्राइब करें और पूरा वीडियो देखें। #Shorts"
    raw_tags = ["#Shorts", "#YouTubeShorts", "#Mystery", "#Ocean"]

    caption = uploader._build_reel_caption(title=raw_title, description=raw_desc, tags=raw_tags)
    assert "#Shorts" not in caption
    assert "#shorts" not in caption
    assert "#YouTubeShorts" not in caption
    assert "#Reels" in caption
    assert "#FacebookReels" in caption
    assert "चैनल को सब्सक्राइब" not in caption


def test_facebook_reel_scheduled_payload(tmp_path):
    """Verify FacebookReelsUploader sends video_state='SCHEDULED' and scheduled_publish_time."""
    uploader = FacebookReelsUploader()
    uploader.history_path = tmp_path / "fb_published_history.json"
    import time
    future_time = int(time.time()) + 3600  # 1 hour in future

    with patch.object(uploader, "load_credentials", return_value={"page_id": "test_page_123", "access_token": "fake_token"}), \
         patch("autotube.uploader.facebook_upload.requests.post") as mock_post:

        mock_post.side_effect = [
            # Phase 1
            MagicMock(json=lambda: {"video_id": "vid_999", "upload_url": "https://rupload.facebook.com/vid_999"}),
            # Phase 2
            MagicMock(content=b"{}", json=lambda: {}),
            # Phase 3
            MagicMock(json=lambda: {"post_id": "post_999", "success": True}),
        ]

        dummy_video = tmp_path / "dummy_reel.mp4"
        dummy_video.write_bytes(b"dummy video bytes content" * 100)

        res = uploader.upload_reel(
            video_path=dummy_video,
            title="रहस्यमयी दुनिया का सच",
            description="शानदार वीडियो",
            language="hi",
            scheduled_publish_time=future_time,
        )

        assert res.get("success") is True
        assert res.get("video_state") == "SCHEDULED"
        assert res.get("scheduled_publish_time") == future_time

        # Verify Phase 3 payload
        phase3_call = mock_post.call_args_list[2]
        payload = phase3_call[1]["data"]
        assert payload["video_state"] == "SCHEDULED"
        assert payload["scheduled_publish_time"] == future_time


def test_trending_collector_deduplication():
    """Verify TrendingNewsCollector detects duplicate stories and filters them."""
    collector = TrendingNewsCollector()
    past_records = [
        {
            "title": "🔴 OpenAI का चौंकाने वाला फैसला: रोबोटिक्स टीम बंद! 🤖",
            "headline_en": "OpenAI Abruptly Disbands Robotics Team Right After Offering 3.3 Million Yuan Annual Pay Package",
            "subject": "OpenAI",
            "tokens": {"openai", "disbands", "robotics", "team", "package"},
        }
    ]

    # Duplicate headlines should return True
    dup_cand1 = "OpenAI reportedly folds robotics team into core research"
    dup_cand2 = "OpenAI Disbands Dedicated Robotics Team In Sudden Pivot"
    assert collector.is_duplicate_story(dup_cand1, past_records) is True
    assert collector.is_duplicate_story(dup_cand2, past_records) is True

    # Fresh stories should return False
    fresh_cand1 = "SpaceX Catches Starship on the First Try in Milestone Aerospace Triumph"
    fresh_cand2 = "James Webb Telescope Detects Immense Cosmic Structure in Deep Space"
    assert collector.is_duplicate_story(fresh_cand1, past_records) is False
    assert collector.is_duplicate_story(fresh_cand2, past_records) is False


def test_facebook_uploader_has_delete_post():
    """Verify FacebookReelsUploader has delete_post method."""
    uploader = FacebookReelsUploader()
    assert hasattr(uploader, "delete_post")
    assert callable(uploader.delete_post)

    with patch.object(uploader, "load_credentials", return_value={"access_token": "fake_token"}), \
         patch("autotube.uploader.facebook_upload.requests.delete") as mock_del:
        mock_del.return_value = MagicMock(status_code=200, json=lambda: {"success": True}, content=b"{}")
        res = uploader.delete_post("1319257467944992_122110447845524838")
        assert res["success"] is True
        assert res["post_id"] == "1319257467944992_122110447845524838"


def test_trending_collector_freshness_and_interleaving(tmp_path, monkeypatch):
    """Verify TrendingNewsCollector drops >48h stale items, skips unpublished history, and interleaves pillars."""
    import time
    from email.utils import formatdate
    import autotube.news.trending_collector as tc_mod

    hist_file = tmp_path / "news_hist.json"
    hist_file.write_text(json.dumps([
        {
            "timestamp": time.time(),
            "facebook_published": False,
            "story": {"headline_en": "ISRO Announces New Gaganyaan Abort Test Milestone"},
        }
    ]), encoding="utf-8")
    monkeypatch.setattr(tc_mod, "HISTORY_FILE", hist_file)

    collector = TrendingNewsCollector()
    assert collector.get_past_published_history() == []

    fresh_1h = formatdate(time.time() - 3600, usegmt=True)
    stale_2024 = "Thu, 15 Feb 2024 10:00:00 GMT"

    def fake_fetch(query=None, max_items=40, urls_override=None):
        if urls_override and any("gl=IN" in u for u in urls_override):
            return [
                {"title": "Old 2024 Stale Story Should Be Dropped", "date": stale_2024, "link": "https://old"},
                {"title": "India Rolls Out New UPI Global Settlement Corridor Today", "date": fresh_1h, "link": "https://in"},
            ]
        if query and "OpenAI OR NVIDIA" in query:
            return [{"title": "Google DeepMind Releases Open Medical AI Model Today", "date": fresh_1h, "link": "https://ai"}]
        if query and "NASA" in query:
            return [
                {"title": f"NASA Space Telescope Deep Field Discovery Number {i} Reported", "date": fresh_1h, "link": f"https://s{i}"}
                for i in range(15)
            ]
        return []

    captured = {}

    def fake_curate(candidates, past_records=None):
        captured["candidates"] = candidates
        return {
            "headline_en": candidates[0]["title"],
            "category": "INDIA TRENDING",
            "tag_hindi": "ताज़ा खबर",
            "subject": "UPI Global",
            "summary": "Summary",
            "search_query": "UPI India",
            "photo_credit": "PTI",
        }

    with patch.object(collector, "fetch_rss_items", side_effect=fake_fetch), \
         patch.object(collector, "curate_top_story", side_effect=fake_curate), \
         patch.object(collector, "fetch_high_res_photo", return_value=tmp_path / "p.jpg"):
        story = collector.get_todays_featured_story()

    titles = [c["title"] for c in captured["candidates"]]
    assert all("2024 Stale Story" not in t for t in titles)
    # India Trending & AI Trending appear in top 3 (not starved behind 15 NASA stories)
    assert "India Rolls Out New UPI Global Settlement Corridor Today" in titles[:3]
    assert "Google DeepMind Releases Open Medical AI Model Today" in titles[:3]
    assert story["headline_en"] == titles[0]


def test_curate_and_generator_no_static_jensen_fallback():
    """Verify curate_top_story and NewsPostGenerator never emit static 2024 Jensen Huang news."""
    collector = TrendingNewsCollector()
    empty_res = collector.curate_top_story(candidates=[], past_records=[])
    assert empty_res.get("error")
    assert empty_res.get("headline_en") == ""

    gen = NewsPostGenerator()
    gen.client = None
    story = {
        "headline_en": "ISRO Tests Next Generation Semicryogenic Engine Successfully",
        "summary": "ISRO completed a crucial hot test for LVM3 heavy lift propulsion.",
        "subject": "ISRO",
        "category": "INDIA TECH UPDATE",
        "tag_hindi": "इसरो की नई उड़ान",
        "photo_credit": "ISRO Press",
    }
    content = gen.generate_post_content(story)
    assert "ISRO" in content["post_title"]
    assert "Jensen Huang" not in content["post_caption"]
    assert "कोडिंग का ज़माना खत्म" not in content["post_caption"]
    assert "1:" in content["post_caption"] and "2:" in content["post_caption"]


def test_news_pipeline_fails_closed_on_error(tmp_path):
    """Verify DailyNewsPostPipeline returns success=False when no news is found or Facebook publish fails."""
    from autotube.news.news_pipeline import DailyNewsPostPipeline

    pipe = DailyNewsPostPipeline()

    # Case 1: Empty/errored story fails immediately
    with patch.object(pipe.collector, "get_todays_featured_story", return_value={"error": "No fresh news", "headline_en": ""}):
        res_empty = pipe.run(publish=True)
    assert res_empty["success"] is False
    assert res_empty["facebook_published"] is False

    # Case 2: Failed publish_photo sets success=False and still records facebook_published=False
    img = tmp_path / "raw.jpg"
    img.write_bytes(b"img")
    card = tmp_path / "card.jpg"
    card.write_bytes(b"card")
    story = {
        "headline_en": "Breaking Quantum Chip Tested in Bengaluru",
        "summary": "Research lab announces stable qubit milestone.",
        "subject": "IISc Bengaluru",
        "category": "INDIA TECH UPDATE",
        "tag_hindi": "बेंगलुरु की बड़ी खोज",
        "photo_credit": "PTI",
        "image_path": str(img),
    }
    recorded = []
    with patch.object(pipe.collector, "get_todays_featured_story", return_value=story), \
         patch.object(pipe.post_gen, "generate_post_content", return_value={"post_title": "Test", "post_caption": "Caption 1: Ha 2: Na"}), \
         patch.object(pipe.card_gen, "render_card", return_value=card), \
         patch.object(pipe.fb_uploader, "is_configured", return_value=True), \
         patch.object(pipe.fb_uploader, "publish_photo", return_value={"success": False, "error": "Graph API 500"}), \
         patch.object(pipe, "_record_post_history", side_effect=lambda r: recorded.append(r)):
        res_fail = pipe.run(publish=True)

    assert res_fail["success"] is False
    assert res_fail["facebook_published"] is False
    assert res_fail["facebook_error"] == "Graph API 500"
    assert len(recorded) == 1 and recorded[0]["facebook_published"] is False


def test_autopilot_facebook_reel_publishes_immediately_after_slot_time(tmp_path):
    """Verify Reels rendered past today's slot time publish immediately instead of +24h delay, and skip retries by slot_key."""
    import datetime
    import time
    from types import SimpleNamespace
    from autotube.scheduler.autopilot import AutoPilot, get_timezone

    pilot = AutoPilot()
    video_file = tmp_path / "hindi_reel.mp4"
    video_file.write_bytes(b"video" * 100)
    script = SimpleNamespace(
        title="रोचक विज्ञान रहस्य #Shorts",
        narration="विज्ञान का अद्भुत रहस्य जानिए।",
        tags=["#Shorts", "#Science"],
    )

    now_ist = datetime.datetime.now(get_timezone("ist"))
    # Always choose an hour/minute guaranteed to be in the past on today's local date
    past_hour = max(0, now_ist.hour - 1)
    past_minute = 0 if now_ist.hour == 0 else now_ist.minute

    with patch("autotube.uploader.facebook_upload.FacebookReelsUploader.is_configured", return_value=True), \
         patch("autotube.uploader.facebook_upload.FacebookReelsUploader.load_credentials", return_value={"page_name": "CosmoChronicle"}), \
         patch("autotube.uploader.facebook_upload.FacebookReelsUploader.get_published_history", return_value=[]), \
         patch("autotube.uploader.facebook_upload.FacebookReelsUploader.upload_reel", return_value={"success": True, "video_id": "fb_123"}) as mock_upload:
        ok = pilot._publish_facebook_reel_if_needed(
            final_video=video_file,
            is_landscape=False,
            is_hindi_video=True,
            script=script,
            topic="रोचक विज्ञान रहस्य",
            schedule=True,
            upload=True,
            item_tz_key="ist",
            sched_hour=past_hour,
            sched_minute=past_minute,
            r_bridge=None,
            use_openmontage=False,
            slot_id="slot_2",
            slot_local_date="2026-12-02",
        )
        assert ok is True
        mock_upload.assert_called_once()
        kwargs = mock_upload.call_args.kwargs
        assert kwargs["scheduled_publish_time"] is None
        assert kwargs["slot_key"] == "2026-12-02::slot_2"

    # Retried slot on same local date with different title/filename must be skipped
    with patch("autotube.uploader.facebook_upload.FacebookReelsUploader.is_configured", return_value=True), \
         patch("autotube.uploader.facebook_upload.FacebookReelsUploader.load_credentials", return_value={"page_name": "CosmoChronicle"}), \
         patch("autotube.uploader.facebook_upload.FacebookReelsUploader.get_published_history", return_value=[{
             "content_type": "reel",
             "slot_key": "2026-12-02::slot_2",
             "title": "Different Earlier Title",
             "video_filename": "earlier.mp4",
             "published_at": int(time.time()) - 3600,
         }]), \
         patch("autotube.uploader.facebook_upload.FacebookReelsUploader.upload_reel") as mock_retry_upload:
        ok_retry = pilot._publish_facebook_reel_if_needed(
            final_video=video_file,
            is_landscape=False,
            is_hindi_video=True,
            script=script,
            topic="रोचक विज्ञान रहस्य",
            schedule=True,
            upload=True,
            item_tz_key="ist",
            sched_hour=past_hour,
            sched_minute=past_minute,
            r_bridge=None,
            use_openmontage=False,
            slot_id="slot_2",
            slot_local_date="2026-12-02",
        )
        assert ok_retry is True
        assert not mock_retry_upload.called


def test_trending_collector_rotates_away_from_space_streak():
    """After a Space/Science post, collector fallback rotates to India/World/Sports/Business rather than repeating NASA/Space."""
    collector = TrendingNewsCollector()
    collector.client = None
    past_records = [
        {
            "title": "SPACE & SCIENCE UPDATE: Webb Telescope discovery",
            "headline_en": "NASA Webb Telescope Reveals Distant Nebula Stars",
            "category": "SPACE & SCIENCE UPDATE",
            "subject": "NASA",
        }
    ]
    candidates = [
        {"title": "ESA Releases Another Deep Space Galaxy Image Today", "pillar": "Space & Robotics", "link": "https://space"},
        {"title": "RBI Announces Major Digital Payment Settlement Reform For India", "pillar": "Business & Markets", "link": "https://rbi"},
    ]
    picked = collector.curate_top_story(candidates=candidates, past_records=past_records)
    assert "RBI" in picked["headline_en"]


def test_news_pipeline_override_topic_fetches_live_rss_and_fails_closed():
    """DailyNewsPostPipeline.run(override_topic=...) queries live trending news for that topic and fails closed if empty."""
    from autotube.news.news_pipeline import DailyNewsPostPipeline

    pipe = DailyNewsPostPipeline()
    with patch.object(pipe.collector, "get_todays_featured_story", return_value={"error": "No real trending news found", "headline_en": ""}) as mock_get:
        res = pipe.run(publish=False, override_topic="Completely Fake Non News Query XYZ")
    mock_get.assert_called_once_with(topic_query="Completely Fake Non News Query XYZ")
    assert res["success"] is False


def test_news_post_generator_dynamic_hashtags_non_space():
    """Fallback caption for Sports/Business/India stories must adapt hashtags instead of forcing #TechAndScience."""
    gen = NewsPostGenerator()
    gen.client = None
    story = {
        "headline_en": "India Wins Thrilling Champions Match In Mumbai",
        "summary": "Team India secured a dramatic final-over victory at Wankhede.",
        "subject": "Team India",
        "category": "SPORTS TRENDING",
        "tag_hindi": "खेल की बड़ी खबर",
        "photo_credit": "PTI",
    }
    content = gen.generate_post_content(story)
    assert "#TechAndScience" not in content["post_caption"]
    assert "#SportsTrending" in content["post_caption"] or "#TeamIndia" in content["post_caption"]


def test_news_post_generator_fallback_card_is_pure_hindi_without_english():
    """Fallback Hindi news card headlines must remain pure Devanagari Hindi instead of slicing English headlines."""
    import re
    gen = NewsPostGenerator()
    gen.client = None
    story = {
        "headline_en": "RBI Announces Instant Settlement Upgrade Across National Banks",
        "summary": "The central bank introduced real-time payment rails for businesses.",
        "subject": "RBI",
        "category": "BUSINESS & MARKETS",
        "tag_hindi": "बड़ी आर्थिक खबर",
        "photo_credit": "PTI",
    }
    content = gen.generate_post_content(story)
    assert not re.search(r"[a-zA-Z]{2,}", content["card_headline_line1"])
    assert not re.search(r"[a-zA-Z]{2,}", content["card_headline_line2"])
    assert content["card_highlight_text"] in content["card_headline_line2"]


def test_youtube_harvester_skips_livestreams_and_oversized_videos(tmp_path, monkeypatch):
    """search_top_shorts filters out live/long streams and scene downloads enforce duration & filesize caps."""
    from autotube.media.youtube_harvester import YouTubeHarvester

    yh = YouTubeHarvester()
    yh.cache_dir = tmp_path

    fake_entries = [
        {"id": "live1", "title": "24/7 Ocean Live Stream", "duration": 0, "is_live": True, "view_count": 900000},
        {"id": "long1", "title": "3 Hour Ocean Documentary 4K", "duration": 10800, "view_count": 500000},
        {"id": "good1", "title": "Ocean Brine Pool 4K Clip", "duration": 22, "view_count": 40000},
    ]

    class _FakeYDL:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, q, download=False):
            return {"entries": fake_entries}

    monkeypatch.setattr("autotube.media.youtube_harvester.yt_dlp.YoutubeDL", _FakeYDL)
    monkeypatch.setattr(yh, "is_used", lambda vid: False)
    picks = yh.search_top_shorts("ocean brine pool", limit=5)
    assert [p["id"] for p in picks] == ["good1"]

    recorded_dl = {}
    def _fake_dl(url_or_id, output_path, **kwargs):
        recorded_dl.update(kwargs)
        output_path.write_bytes(b"\x00" * 30000)
        return output_path

    monkeypatch.setattr(yh, "search_top_shorts", lambda *a, **kw: [{"id": "good1", "title": "Ocean clip", "url": "https://yt/good1", "views": 100}])
    monkeypatch.setattr(yh, "download_raw_video", _fake_dl)
    monkeypatch.setattr(yh, "transform_clip_anti_copyright", lambda input_path, output_path, **kw: (output_path.write_bytes(b"mp4" * 10000), output_path)[1])
    monkeypatch.setattr(yh, "mark_as_used", lambda *a, **kw: None)

    out = yh.acquire_clip_for_scene("ocean brine pool", tmp_path / "scene.mp4")
    assert out is not None and out.exists()
    assert recorded_dl["max_duration"] == 600
    assert recorded_dl["max_filesize_bytes"] == 120 * 1024 * 1024


def test_fetch_high_res_photo_prefers_editorial_and_wikipedia_over_random_stock(tmp_path, monkeypatch):
    """Editorial og:image / Bing News and Wikipedia entity photos win over unrelated Pexels stock."""
    from io import BytesIO
    from PIL import Image
    import autotube.news.trending_collector as tc_mod

    cache_dir = tmp_path / "news_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    used_file = tmp_path / "used_news_photos.json"
    monkeypatch.setattr(tc_mod, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(tc_mod, "USED_NEWS_PHOTOS_FILE", used_file)

    collector = TrendingNewsCollector()
    collector.client = None

    # Create a real non-flat JPEG (600x400 with stripes so ImageStat stddev passes)
    buf = BytesIO()
    im = Image.new("RGB", (600, 400), (20, 40, 80))
    for y in range(0, 400, 20):
        for x in range(600):
            im.putpixel((x, y), (220, 180, 40))
    im.save(buf, format="JPEG")
    good_jpg = buf.getvalue()

    monkeypatch.setattr(
        collector,
        "_extract_og_image_from_article",
        lambda url: "https://www.indiatoday.in/images/gambhir_press.jpg",
    )
    monkeypatch.setattr(collector, "_fetch_bing_news_photo_candidates", lambda **kw: [])
    monkeypatch.setattr(
        "autotube.news.trending_collector.requests.get",
        lambda url, **kw: MagicMock(status_code=200, content=good_jpg),
    )

    out = collector.fetch_high_res_photo(
        search_query="Gautam Gambhir India coach",
        subject="Gautam Gambhir",
        category="SPORTS TRENDING",
        headline="Azharuddin comments on Gautam Gambhir coaching India",
        source_url="https://www.indiatoday.in/sports/story/gambhir-123",
    )
    assert out is not None and out.exists()
    assert out.name.startswith("news_")
    assert "indiatoday.in" in (collector.last_photo_credit or "")

    # Second run with same image bytes MUST be blocked by SHA-256 hash dedup,
    # and when Bing/editorial return nothing for a named figure, Wikipedia entity search resolves before Pexels!
    monkeypatch.setattr(collector, "_extract_og_image_from_article", lambda url: None)
    buf2 = BytesIO()
    im2 = Image.new("RGB", (600, 450), (80, 20, 30))
    for y in range(0, 450, 15):
        for x in range(600):
            im2.putpixel((x, y), (240, 240, 240))
    im2.save(buf2, format="JPEG")
    wiki_jpg = buf2.getvalue()

    def fake_get(url, **kw):
        if "en.wikipedia.org" in url:
            return MagicMock(
                status_code=200,
                json=lambda: {
                    "query": {
                        "pages": {
                            "1": {
                                "title": "Gautam Gambhir",
                                "thumbnail": {"source": "https://upload.wikimedia.org/gambhir_real.jpg"},
                            }
                        }
                    }
                },
            )
        return MagicMock(status_code=200, content=wiki_jpg)

    monkeypatch.setattr("autotube.news.trending_collector.requests.get", fake_get)
    out_wiki = collector.fetch_high_res_photo(
        search_query="Gautam Gambhir",
        subject="Gautam Gambhir",
        category="SPORTS TRENDING",
        headline="Gautam Gambhir press conference in Mumbai",
    )
    assert out_wiki is not None and out_wiki.name.startswith("wiki_")
    assert "Wikimedia" in (collector.last_photo_credit or "")


def test_fetch_high_res_photo_blocks_irrelevant_pexels_and_pipeline_blocks_future_tech_on_sports(tmp_path, monkeypatch):
    """Pexels must reject mismatched alt text/random kids; pipeline must NOT use future_tech.jpg on Sports news."""
    from io import BytesIO
    from PIL import Image
    import autotube.news.trending_collector as tc_mod
    from autotube.news.news_pipeline import DailyNewsPostPipeline

    cache_dir = tmp_path / "news_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(tc_mod, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(tc_mod, "USED_NEWS_PHOTOS_FILE", tmp_path / "used_news.json")

    collector = TrendingNewsCollector()
    collector.config.pexels_api_key = "test-pexels"
    collector.config.pixabay_api_key = ""
    # Mock Vision QA rejecting a mismatched photo (like Thai SET app or random kids)
    collector.client = MagicMock()
    collector.client.models.generate_content.return_value = MagicMock(
        text='{"relevant": false, "confidence": 15, "reason": "Random kids playing cricket, not Gautam Gambhir"}'
    )

    buf = BytesIO()
    im = Image.new("RGB", (600, 600), (30, 50, 70))
    for y in range(0, 600, 25):
        for x in range(600):
            im.putpixel((x, y), (200, 200, 200))
    im.save(buf, format="JPEG")
    sample_jpg = buf.getvalue()

    monkeypatch.setattr(collector, "_fetch_bing_news_photo_candidates", lambda **kw: [])
    monkeypatch.setattr(collector, "_extract_og_image_from_article", lambda u: None)

    def fake_get(url, **kw):
        if "en.wikipedia.org" in url:
            return MagicMock(status_code=200, json=lambda: {"query": {"pages": {}}})
        if "api.pexels.com" in url:
            return MagicMock(
                status_code=200,
                json=lambda: {
                    "photos": [
                        {
                            "id": 999,
                            "width": 1200,
                            "height": 1200,
                            "alt": "Two boys playing cricket on street",
                            "url": "https://pexels.com/photo/two-boys-cricket-999/",
                            "src": {"large2x": "https://images.pexels.com/999.jpg"},
                        }
                    ]
                },
            )
        return MagicMock(status_code=200, content=sample_jpg)

    monkeypatch.setattr("autotube.news.trending_collector.requests.get", fake_get)
    # AI tier mock returns None
    monkeypatch.setattr("autotube.media.ai_visuals.VisualGenerator.generate_image", lambda *a, **kw: None)

    # Sports story about Gautam Gambhir: must return None (NEVER wrong kids photo or future_tech.jpg!)
    img_res = collector.fetch_high_res_photo(
        search_query="Gautam Gambhir India",
        subject="Gautam Gambhir",
        category="SPORTS TRENDING",
        headline="Gautam Gambhir speaks ahead of Test match",
    )
    assert img_res is None

    # Pipeline fails closed instead of falling back to future_tech.jpg for Cricket news
    pipe = DailyNewsPostPipeline()
    pipe.collector = collector
    with patch.object(
        pipe.collector,
        "get_todays_featured_story",
        return_value={
            "headline_en": "Gautam Gambhir speaks ahead of Test match",
            "subject": "Gautam Gambhir",
            "category": "SPORTS TRENDING",
            "tag_hindi": "क्रिकेट की बड़ी खबर",
            "image_path": "",
        },
    ), patch.object(pipe.collector, "fetch_high_res_photo", return_value=None):
        pipe_res = pipe.run(publish=False)
    assert pipe_res["success"] is False
    assert "No verified news-matched image" in pipe_res["error"]


def test_news_card_generator_escapes_html_around_highlight(tmp_path):
    """NewsCardGenerator escapes '&' and special characters cleanly around highlighted text."""
    card_gen = NewsCardGenerator()
    img = PROJECT_ROOT / "assets" / "news_fallback" / "jensen_huang.jpg"
    if not img.exists():
        pytest.skip("Sample fallback image missing")
    out = tmp_path / "card_escaped.jpg"
    res = card_gen.render_card(
        image_path=img,
        content={
            "card_category": "BUSINESS & MARKETS",
            "card_tag_hindi": "बाज़ार अपडेट",
            "card_headline_line1": "सेंसेक्स & निफ्टी में बड़ी छलांग",
            "card_headline_line2": "निवेशक & बैंक में जबरदस्त रैली!",
            "card_highlight_text": "जबरदस्त रैली",
            "card_speaker": "— आरबीआई & मार्केट डेस्क",
        },
        output_path=out,
    )
    assert res.exists()
    from PIL import Image
    assert Image.open(res).size == (1080, 1080)


