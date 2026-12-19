"""Tests for Hindi semantic visual extraction and channel upload cross-contamination protection."""

import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

from autotube.media.hindi_visual_extractor import is_hindi_text, extract_english_visual_queries
from autotube.media.stock_fetcher import StockFetcher
from autotube.media.multi_stock_aggregator import MultiStockAggregator
from autotube.media.director_engine import DirectorEngine
from autotube.uploader.youtube_upload import YouTubeUploader
from autotube.scripting.generator import ScriptGenerator


def test_is_hindi_text_detection():
    # Devanagari text
    assert is_hindi_text("समुद्र के नीचे एक भयानक रहस्य छिपा है") is True
    assert is_hindi_text("ब्लैक होल अंतरिक्ष का सबसे रहस्यमयी पिंड है") is True
    # Hinglish text
    assert is_hindi_text("kya aapko pata hai deep ocean ke andar kya hota hai") is True
    # English text
    assert is_hindi_text("Black holes are the most mysterious objects in space") is False
    assert is_hindi_text("The secret underwater brine pool discovered in the ocean") is False


def test_hindi_visual_extraction_domains():
    # 1. Toxic Lake / Ocean
    res_ocean = extract_english_visual_queries("समुद्र के नीचे वैज्ञानिकों को एक जहरीली झील मिली")
    assert any("lake" in q.lower() or "ocean" in q.lower() or "underwater" in q.lower() for q in res_ocean["search_queries"])
    assert "space" not in res_ocean["subject"].lower()

    # 2. Black Hole / Space
    res_space = extract_english_visual_queries("ब्लैक होल का गुरुत्वाकर्षण प्रकाश को भी खींच लेता है")
    assert any("black hole" in q.lower() or "space" in q.lower() for q in res_space["search_queries"])

    # 3. Ancient Temple / History
    res_temple = extract_english_visual_queries("कैलाश मंदिर को केवल एक ही चट्टान को तराश कर बनाया गया था")
    assert any("temple" in q.lower() or "ancient" in q.lower() or "stone" in q.lower() for q in res_temple["search_queries"])

    # 4. Animal / Nature
    res_animal = extract_english_visual_queries("अमेज़न के घने जंगल में विशालकाय एनाकोंडा शिकार करता है")
    assert any("snake" in q.lower() or "anaconda" in q.lower() or "jungle" in q.lower() for q in res_animal["search_queries"])


def test_stock_fetcher_clean_query_hindi():
    """Verify that clean_query converts Hindi text into valid English queries instead of empty strings."""
    raw_hi = "समुद्र के नीचे एक जहरीली झील"
    clean = StockFetcher.clean_query(raw_hi)
    assert len(clean) > 0
    # Must contain Latin characters
    assert any(c.isalpha() for c in clean)
    assert "lake" in clean.lower() or "ocean" in clean.lower() or "underwater" in clean.lower()


def test_multi_stock_aggregator_sanitize_query():
    """Verify that MultiStockAggregator._sanitize_query converts Hindi to English search keywords."""
    agg = MultiStockAggregator()
    clean = agg._sanitize_query("प्राचीन मंदिर और गुफाएं")
    assert len(clean) > 0
    assert any(c.isalpha() for c in clean)
    assert "temple" in clean.lower() or "ancient" in clean.lower()


def test_multi_stock_story_is_space_does_not_override_earth():
    """Verify that story_is_space does not force outer space onto Earth/ocean scenes."""
    agg = MultiStockAggregator()
    agg._get_gemini_client = MagicMock(return_value=None)
    plan = agg.plan_visual_scene(
        scene_text="समुद्र की गहराइयों में एक अजीब जीव तैर रहा था",
        title="Cosmic Secrets and Deep Space Discoveries",
        idx=1,
    )
    # The scene is about deep sea ocean, so queries must be ocean-related, not deep space stars
    queries_str = " ".join(plan["search_queries"]).lower()
    assert "ocean" in queries_str or "sea" in queries_str or "underwater" in queries_str or "abyss" in queries_str


def test_director_engine_extract_visual_search_query():
    """Verify DirectorEngine extracts accurate English visual queries for Hindi scenes."""
    director = DirectorEngine()
    q_hi = director._extract_visual_search_query(
        sentence="समुद्र के तल पर एक विशालकाय गड्ढा देखा गया",
        topic="Ocean Mystery",
        scene_idx=0,
    )
    assert len(q_hi) > 0
    assert any(w in q_hi.lower() for w in ("ocean", "sea", "abyss", "underwater", "trench"))


def test_generator_hindi_fallback_short():
    """Verify that ScriptGenerator fallback for Hindi produces genuine Hindi text with English keywords."""
    gen = ScriptGenerator()
    script = gen._generate_fallback_short(
        topic="Deep Ocean Secrets",
        target_duration=55,
        language="hi",
    )
    # Narration must contain Devanagari characters
    has_devanagari = any("\u0900" <= c <= "\u097f" for c in script.narration)
    assert has_devanagari is True
    # Visual keywords must be valid English
    for kw in script.visual_keywords:
        assert any(c.isalpha() for c in kw)


def test_youtube_uploader_safety_guard_blocks_or_reroutes_english_to_hindi(tmp_path):
    """Verify that YouTubeUploader refuses or reroutes uploading English videos to Hindi channel."""
    fake_video = tmp_path / "deep_ocean_secrets_en.mp4"
    fake_video.write_bytes(b"dummy video content")

    uploader = YouTubeUploader(channel="hindi")

    # Mock English auth as available, Hindi auth as available
    with patch("autotube.uploader.youtube_upload.YouTubeAuth") as mock_auth_cls:
        mock_auth_en = MagicMock()
        mock_auth_en.is_authenticated.return_value = True
        mock_auth_en.get_credentials.return_value = MagicMock()

        mock_auth_hi = MagicMock()
        mock_auth_hi.is_authenticated.return_value = True
        mock_auth_hi.get_credentials.return_value = MagicMock()

        def auth_side_effect(channel="english"):
            return mock_auth_hi if channel == "hindi" else mock_auth_en

        mock_auth_cls.side_effect = auth_side_effect

        with patch("autotube.uploader.youtube_upload.build") as mock_build:
            mock_service = MagicMock()
            mock_insert = MagicMock()
            mock_insert.next_chunk.return_value = (None, {"id": "test_id_123"})
            mock_service.videos().insert.return_value = mock_insert
            mock_build.return_value = mock_service

            # Upload purely English video to channel='hindi'
            url = uploader.upload_video(
                video_path=fake_video,
                title="The Deep Ocean Secrets Revealed #Shorts",
                description="Nobody talks about what lies beneath the surface of the ocean. Subscribe for more space facts!",
                channel="hindi",
            )
            # Should succeed via auto-reroute to English channel
            assert url == "https://youtu.be/test_id_123"


def test_youtube_uploader_safety_guard_reroutes_hindi_to_english(tmp_path):
    """Verify that YouTubeUploader refuses or reroutes uploading Hindi videos to English channel."""
    fake_video = tmp_path / "kailash_temple_secrets_hi.mp4"
    fake_video.write_bytes(b"dummy video content")

    uploader = YouTubeUploader(channel="english")

    with patch("autotube.uploader.youtube_upload.YouTubeAuth") as mock_auth_cls:
        mock_auth_en = MagicMock()
        mock_auth_en.is_authenticated.return_value = True
        mock_auth_en.get_credentials.return_value = MagicMock()

        mock_auth_hi = MagicMock()
        mock_auth_hi.is_authenticated.return_value = True
        mock_auth_hi.get_credentials.return_value = MagicMock()

        def auth_side_effect(channel="english"):
            return mock_auth_hi if channel == "hindi" else mock_auth_en

        mock_auth_cls.side_effect = auth_side_effect

        with patch("autotube.uploader.youtube_upload.build") as mock_build:
            mock_service = MagicMock()
            mock_insert = MagicMock()
            mock_insert.next_chunk.return_value = (None, {"id": "test_id_456"})
            mock_service.videos().insert.return_value = mock_insert
            mock_build.return_value = mock_service

            # Upload purely Hindi video to channel='english'
            url = uploader.upload_video(
                video_path=fake_video,
                title="कैलाश मंदिर का अनसुलझा रहस्य #Shorts",
                description="कैलाश मंदिर के नीचे वैज्ञानिकों को क्या मिला? चैनल को अभी सब्सक्राइब करें!",
                channel="english",
            )
            # Should succeed via auto-reroute to Hindi channel
            assert url == "https://youtu.be/test_id_456"


def test_autopilot_slug_naming_separation():
    """Verify that English and Hindi slots have distinct language suffixes in slugs."""
    topic = "The Hidden Secrets of Deep Ocean"
    from autotube.utils.file_utils import sanitize_filename
    
    # Slot 1: English
    lang_en = "English"
    ch_en = "english"
    lang_code_en = "hi" if (str(lang_en).lower().startswith("hi") or ch_en == "hindi") else "en"
    slug_en = f"{sanitize_filename(topic)}_{lang_code_en}"

    # Slot 2: Hindi (paired with slot 1)
    lang_hi = "Hindi"
    ch_hi = "hindi"
    lang_code_hi = "hi" if (str(lang_hi).lower().startswith("hi") or ch_hi == "hindi") else "en"
    slug_hi = f"{sanitize_filename(topic)}_{lang_code_hi}"

    assert slug_en != slug_hi
    assert slug_en.endswith("_en")
    assert slug_hi.endswith("_hi")


def test_facebook_upload_blocks_purely_english_video(tmp_path):
    """Verify FacebookReelsUploader strictly blocks English videos."""
    from autotube.uploader.facebook_upload import FacebookReelsUploader
    
    # Create dummy video file
    dummy_video = tmp_path / "speed_of_light_mystery.mp4"
    dummy_video.write_bytes(b"dummy_video_bytes")
    
    fb = FacebookReelsUploader()
    # Mock credentials so it passes configured check
    orig_load = fb.load_credentials
    fb.load_credentials = lambda: {"page_id": "12345", "access_token": "test_tok", "page_name": "CosmoCronicle"}
    try:
        res = fb.upload_reel(
            video_path=dummy_video,
            title="The Mystery of Light Speed Paradox",
            description="Scientists discovered an impossible quantum speed glitch in vacuum.",
            language="en"
        )
        assert res["success"] is False
        assert res.get("skipped") is True
        assert "strictly reserved for Hindi Reels" in res["error"]
    finally:
        fb.load_credentials = orig_load


def test_facebook_upload_caption_follow_hook_and_youtube_cleanup():
    """Verify Facebook Reel caption appends page follow hook and strips YouTube channel subscribe calls."""
    from autotube.uploader.facebook_upload import FacebookReelsUploader
    fb = FacebookReelsUploader()
    
    raw_desc = "क्या आप जानते हैं कि प्रकाश की गति स्थिर क्यों है? हमारे चैनल को सब्सक्राइब करें और वीडियो लाइक करें।"
    caption = fb._build_reel_caption(
        title="प्रकाश की गति का रहस्य",
        description=raw_desc,
        tags=["#Shorts", "#HindiFacts"]
    )
    
    assert "FOLLOW करें" in caption or "फॉलो करें" in caption
    assert "चैनल को सब्सक्राइब करें" not in caption
    assert "#FacebookReels" in caption


def test_generator_hindi_outro_has_follow_hook():
    """Verify ScriptGenerator's Hindi subject outro includes dignified subscription CTA."""
    from autotube.scripting.generator import get_subject_outro_text
    
    outro_space = get_subject_outro_text("Space Black Holes", language="hi")
    assert "सब्सक्राइब करें" in outro_space
    
    outro_gita = get_subject_outro_text("Bhagavad Gita Karma", language="hi")
    assert "सब्सक्राइब करें" in outro_gita
    
    outro_mandir = get_subject_outro_text("Kailasa Temple Mystery", language="hi")
    assert "सब्सक्राइब करें" in outro_mandir


def test_extract_hindi_subject_purity():
    """Verify that extract_hindi_subject always returns pure Devanagari Hindi with zero English words."""
    from autotube.scripting.generator import extract_hindi_subject
    import re

    # 1. English topic with stupa / brick
    subj1 = extract_hindi_subject("The 1,500-year-old 'Self-Cooling' brick chemistry of ancient stupas")
    assert any('\u0900' <= c <= '\u097f' for c in subj1)
    assert not re.search(r'[a-zA-Z]', subj1)

    # 2. English topic with animal / jellyfish
    subj2 = extract_hindi_subject("The Immortal Jellyfish biological glitch that reverses aging")
    assert any('\u0900' <= c <= '\u097f' for c in subj2)
    assert not re.search(r'[a-zA-Z]', subj2)

    # 3. English topic with space / black hole
    subj3 = extract_hindi_subject("Why You Would Age Backwards Near a Supermassive Neutron Star")
    assert any('\u0900' <= c <= '\u097f' for c in subj3)
    assert not re.search(r'[a-zA-Z]', subj3)

    # 4. Mixed Hindi topic with English parenthetical
    subj4 = extract_hindi_subject("अमर जेलीफ़िश (Immortal Jellyfish) का जैविक चमत्कार")
    assert any('\u0900' <= c <= '\u097f' for c in subj4)
    assert not re.search(r'[a-zA-Z]', subj4)


def test_generator_hindi_fallback_zero_english_in_narration():
    """Verify that ScriptGenerator fallback for Hindi produces 100% pure Devanagari with ZERO English words in spoken narration."""
    from autotube.scripting.generator import ScriptGenerator
    import re

    gen = ScriptGenerator()
    english_topic = (
        "The 1,500-year-old 'Self-Cooling' brick chemistry of ancient stupas: "
        "How did architects bake ceramic-like bricks that absorb 95% of heat while maintaining structural integrity for centuries?"
    )
    script = gen._generate_fallback_short(
        topic=english_topic,
        target_duration=25,
        language="hi",
    )

    assert script.scenes and len(script.scenes) >= 3
    for s in script.scenes:
        # Spoken narration must have Devanagari
        assert any('\u0900' <= c <= '\u097f' for c in s.narration)
        # Spoken narration must have ZERO English words (no Latin character words >= 2 chars)
        assert not re.search(r'[a-zA-Z]{2,}', s.narration), f"Found English word in narration: '{s.narration}'"

    # Title must have Devanagari and no long English phrases
    assert any('\u0900' <= c <= '\u097f' for c in script.title)
    assert "The 1,500-year-old" not in script.title


def test_trend_finder_hindi_fallback_purity():
    """Verify that TrendFinder produces pure Devanagari Hindi topics when fallback pool is used."""
    from autotube.scripting.trend_finder import TrendFinder

    tf = TrendFinder()
    # Mock client as None to test fallback
    tf.cfg.gemini_api_key = None
    topic = tf.get_single_topic(niche="ancient_engineering", language="hi")
    assert any('\u0900' <= c <= '\u097f' for c in topic)


def test_render_facebook_variant_updates_props_with_fb_follow_hook(tmp_path):
    """Verify that render_facebook_variant modifies Remotion props to use fb_follow_like_banner and follow hook text."""
    import json
    from autotube.video.remotion_bridge import RemotionBridge, REMOTION_PUBLIC_DIR

    bridge = RemotionBridge()
    test_slug = "test_jellyfish_reel"
    props_path = REMOTION_PUBLIC_DIR / "demo-props" / f"{test_slug}.json"
    props_path.parent.mkdir(parents=True, exist_ok=True)

    fake_props = {
        "cuts": [{"id": "scene-1", "out_seconds": 25.0}],
        "overlays": [
            {
                "type": "subscribe_cta",
                "text": "लाइक और सब्सक्राइब करें",
                "subtitle": "🔔 नए वीडियो के लिए सब्सक्राइब करें",
                "imageSrc": "assets/like_subscribe_bell_banner.png",
                "accentColor": "#EF4444",
            }
        ],
    }
    with open(props_path, "w", encoding="utf-8") as f:
        json.dump(fake_props, f)

    fake_video = tmp_path / f"{test_slug}.mp4"
    fake_video.write_bytes(b"dummy")
    fb_dest = tmp_path / f"{test_slug}_fb.mp4"

    def mock_render_side_effect(*args, **kwargs):
        fb_dest.write_bytes(b"dummy fb video " * 5000)
        return fb_dest

    with patch.object(bridge, "_render_remotion_cli", side_effect=mock_render_side_effect):
        res = bridge.render_facebook_variant(slug=test_slug, original_video_path=fake_video)
        assert res == fb_dest

        fb_props_path = REMOTION_PUBLIC_DIR / "demo-props" / f"{test_slug}_fb.json"
        assert fb_props_path.exists()
        with open(fb_props_path, "r", encoding="utf-8") as f:
            fb_data = json.load(f)

        cta = next(o for o in fb_data["overlays"] if o["type"] == "subscribe_cta")
        assert cta["text"] == "लाइक और फॉलो करें"
        assert "फॉलो करें" in cta["subtitle"]
        assert "fb_follow_like_banner.png" in cta["imageSrc"]

    # Clean up
    try:
        props_path.unlink()
        (REMOTION_PUBLIC_DIR / "demo-props" / f"{test_slug}_fb.json").unlink()
    except Exception:
        pass


def test_hindi_fallback_short_never_injects_ancient_history_and_has_english_visuals():
    """Psychology/human-behavior Hindi fallback must never fall back to ancient history copy or Devanagari visual subjects."""
    gen = ScriptGenerator()
    script = gen._generate_fallback_short(
        topic="जब कोई इंसान आपसे झूठ बोल रहा होता है तो उसके नाक की मांसपेशियों में होने वाले वह सूक्ष्म बदलाव",
        target_duration=50,
        language="hi",
    )
    assert "सदियों पहले ऐसी अद्भुत तकनीक" not in script.narration
    for sc in script.scenes:
        assert not any("\u0900" <= c <= "\u097f" for c in sc.visual_subject)
        assert any("a" <= c.lower() <= "z" for c in sc.visual_subject)
        assert all(not any("\u0900" <= c <= "\u097f" for c in kw) for kw in sc.search_keywords)


def test_hindi_visual_extractor_generic_does_not_default_to_space_or_temple(monkeypatch):
    """Generic Hindi narration without space/temple/ocean words must not default to deep space, temples, or ocean abyss."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    for idx in range(5):
        res = extract_english_visual_queries("यह छोटा सा बदलाव आपकी पूरी सोच बदल सकता है", topic="अनोखी आदत", scene_idx=idx)
        subj_low = res["subject"].lower()
        assert "space" not in subj_low
        assert "temple" not in subj_low
        assert "ocean" not in subj_low


def test_lie_detection_fbi_vibration_never_matches_pyramids_or_archaeologists(monkeypatch):
    """'कंपन' and 'वैज्ञानिक' in lie-detection/FBI psychology topics must NEVER pull pyramids, stone chambers, or archaeologists."""
    from types import SimpleNamespace

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("autotube.media.hindi_visual_extractor.get_config", lambda: SimpleNamespace(gemini_api_key=""))

    fbi_topic = (
        "जब कोई इंसान आपसे झूठ बोल रहा होता है, तो उसकी नाक की मांसपेशियों में "
        "होने वाला वह सूक्ष्म कंपन क्या है जो एफबीआई अधिकारियों की नजरों से कभी नहीं बचता?"
    )
    sample_narrations = [
        fbi_topic,
        "वैज्ञानिकों और शोधकर्ताओं ने पाया कि झूठ बोलते समय चेहरे की मांसपेशियों में सूक्ष्म कंपन होता है।",
        "जांच के दौरान एफबीआई अधिकारी नाक और पलकों की इस हल्की हलचल को तुरंत पकड़ लेते हैं।",
    ]
    banned = ("pyramid", "egypt", "giza", "stone chamber", "temple", "archaeolog")

    for idx, text in enumerate(sample_narrations):
        res = extract_english_visual_queries(text, topic=fbi_topic, scene_idx=idx)
        subj_low = res["subject"].lower()
        queries_low = [q.lower() for q in res["search_queries"]]
        assert not any(b in subj_low for b in banned), f"Bad pyramid/ancient subject: {subj_low}"
        assert all(not any(b in q for b in banned) for q in queries_low), f"Bad pyramid/ancient queries: {queries_low}"

    de = DirectorEngine()
    monkeypatch.setattr(
        "autotube.media.hindi_visual_extractor.extract_english_visual_queries",
        lambda *a, **kw: None,
    )
    for idx, text in enumerate(sample_narrations):
        q = de._extract_visual_search_query(text, fbi_topic, idx).lower()
        assert not any(b in q for b in banned), f"DirectorEngine heuristic leaked ancient visuals: {q}"


def test_extract_hindi_subject_condenses_long_questions_grammatically():
    """Full Hindi questions must be condensed cleanly so fallback hooks and titles stay grammatical."""
    from autotube.scripting.generator import extract_hindi_subject

    fbi_topic = (
        "जब कोई इंसान आपसे झूठ बोल रहा होता है, तो उसकी नाक की मांसपेशियों में "
        "होने वाला वह सूक्ष्म कंपन क्या है जो एफबीआई अधिकारियों की नजरों से कभी नहीं बचता?"
    )
    subj = extract_hindi_subject(fbi_topic)
    assert "नहीं बचता" not in subj
    assert "?" not in subj
    assert len(subj) <= 55
    assert any(k in subj for k in ("झूठ", "संकेत", "मनोविज्ञान"))

    gen = ScriptGenerator()
    script = gen._generate_fallback_short(topic=fbi_topic, target_duration=50, language="hi")
    assert "सदियों पहले" not in script.narration
    assert "नहीं बचता के बारे में" not in script.narration
    assert "नहीं बचता का चौंकाने वाला सच" not in script.title
    assert any(k in script.narration for k in ("झूठ", "मांसपेश", "चेहर", "नाक"))
    assert all(len(t) <= 32 for t in script.tags)


def test_visual_quality_gate_bans_burned_in_subtitles_only_on_raw_footage(tmp_path):
    """Raw candidate QA must explicitly ban burned-in subtitles, while composite QA allows AutoTube overlays."""
    from PIL import Image, ImageDraw
    from autotube.media.visual_quality_gate import VisualQualityGate

    img_path = tmp_path / "sample.png"
    img = Image.new("RGB", (640, 640), (70, 80, 95))
    draw = ImageDraw.Draw(img)
    for k in range(0, 640, 24):
        draw.line([(k, 0), (640 - k, 640)], fill=(190, 170, 120), width=3)
    img.save(img_path)

    gate = VisualQualityGate()
    captured_prompts = []
    mock_client = MagicMock()

    def _cap(model, contents, config):
        captured_prompts.append(contents[-1])
        return MagicMock(text='{"confidence": 92, "coverage": 90, "accepted": true, "reason": "ok", "violations": []}')

    mock_client.models.generate_content.side_effect = _cap
    gate._client = mock_client

    gate.verify(img_path, narration="Person during FBI interrogation", scene_plan={"subject": "detective interrogation"})
    assert "burned_in_subtitles_or_text" in captured_prompts[-1]

    gate.verify(
        img_path,
        narration="Person during FBI interrogation",
        scene_plan={"subject": "detective interrogation", "is_rendered_composite": True},
    )
    assert "IGNORE AutoTube's own rendered captions/banners" in captured_prompts[-1]


def test_remotion_bridge_vertical_skips_overlapping_hero_title_and_pads_last_cut(tmp_path, monkeypatch):
    """Vertical Reels must emit TopHookBanner without overlapping HeroTitle, and last cut must reach total_duration."""
    import json
    from types import SimpleNamespace
    from autotube.video.remotion_bridge import REMOTION_PUBLIC_DIR, RemotionBridge

    bridge = RemotionBridge()
    title = "FBI Lie Detection Vertical Overlap Test"
    clip1 = tmp_path / "clip1.mp4"
    clip2 = tmp_path / "clip2.mp4"
    clip1.write_bytes(b"ftyp" + b"\x01" * 60000)
    clip2.write_bytes(b"ftyp" + b"\x02" * 60000)

    monkeypatch.setattr(bridge.tts, "synthesize", lambda *a, **kw: SimpleNamespace(
        duration_seconds=12.4, scene_durations=[6.1, 6.2], words=[]
    ))
    monkeypatch.setattr(bridge, "_acquire_recovery_visual_clip", lambda *a, **kw: None)
    monkeypatch.setattr("autotube.media.visual_quality_gate.VisualQualityGate.verify", lambda *a, **kw: {"accepted": True, "confidence": 95, "coverage": 95})

    pick_iter = iter([clip1, clip2])
    monkeypatch.setattr(bridge.multi_stock, "get_best_scene_asset", lambda *a, **kw: next(pick_iter))
    monkeypatch.setattr(bridge, "_prepare_staged_clip", lambda src_path, dst_path, **kw: (dst_path.write_bytes(src_path.read_bytes()), dst_path)[1])
    monkeypatch.setattr("autotube.video.remotion_bridge.get_media_duration", lambda p: 12.4 if Path(p).suffix == ".mp4" else 0.0)

    captured_props = {}

    def _fake_render(composition_id, props_path, output_path, **kw):
        captured_props.update(json.loads(Path(props_path).read_text(encoding="utf-8")))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"rendered" * 5000)
        return output_path

    monkeypatch.setattr(bridge, "_render_remotion_cli", _fake_render)
    with patch("autotube.video.video_verifier.verify_rendered_video_screenshots", return_value={"scenes": [{"scene": 1, "passed": True}], "blank_scenes": 0, "mismatched_scenes": 0}):
        out = bridge.render_reel(
            title=title,
            script_text="Scene one narration. Scene two narration.",
            hook_text="झूठ पकड़ने का राज़!",
            scenes=[
                {"scene_number": 1, "narration": "Scene one narration.", "visual_subject": "interrogation", "search_keywords": ["interrogation room"]},
                {"scene_number": 2, "narration": "Scene two narration.", "visual_subject": "face closeup", "search_keywords": ["face closeup"]},
            ],
            output_dir=tmp_path,
            output_format="vertical_9x16",
            enable_subscribe_cta=True,
        )

    assert out.exists()
    overlay_types = [o["type"] for o in captured_props["overlays"]]
    assert "top_hook_banner" in overlay_types
    assert "hero_title" not in overlay_types
    assert captured_props["cuts"][-1]["out_seconds"] >= 12.4

    # Clean up generated demo-props slug
    for p in (REMOTION_PUBLIC_DIR / "demo-props").glob("fbi_lie_detection_vertical_overlap_test*.json"):
        p.unlink(missing_ok=True)


def test_hindi_fallback_short_tailors_ocean_animal_ai_quantum_without_history():
    """Non-historical Hindi topics (Ocean, Animal, AI, Quantum) must never fall back to ancient history copy."""
    gen = ScriptGenerator()
    for topic, expected_word in [
        ("मारियाना ट्रेंच और समुद्र के भीतर बनी खारे पानी की झील", "समुद्र"),
        ("पेरेग्रीन बाज़ की 390 किमी/घंटा डाइव और शिकार", "प्रकृति"),
        ("कृत्रिम बुद्धिमत्ता और रोबोटिक्स की गुप्त भाषा", "तकनीक"),
        ("क्वांटम उलझाव और टाइम डाइलेशन का सिद्धांत", "भौतिकी"),
    ]:
        sc = gen._generate_fallback_short(topic=topic, target_duration=40, language="hi")
        assert "सदियों पहले" not in sc.narration
        assert "प्राचीन इतिहास" not in sc.narration
        assert expected_word in sc.narration


def test_pexels_preserves_used_hashes_and_dedups_photos(tmp_path, monkeypatch):
    """PexelsVideoFetcher must preserve used_hashes in USED_STOCK_HISTORY and dedup photos across calls."""
    import json
    from autotube.media.pexels_video import PexelsVideoFetcher

    hist_file = tmp_path / "used_stock_history.json"
    hist_file.write_text(
        json.dumps({"used_ids": ["pexels_100"], "used_hashes": ["existing_hash_abc"]}),
        encoding="utf-8",
    )
    cache_dir = tmp_path / "pexels_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("autotube.media.multi_stock_aggregator.USED_STOCK_HISTORY", hist_file)
    monkeypatch.setattr("autotube.media.pexels_video.PEXELS_CACHE_DIR", cache_dir)

    fetcher = PexelsVideoFetcher(api_key="test-key")
    monkeypatch.setattr(
        fetcher,
        "search_videos",
        lambda **kw: [{"id": 777, "duration": 9, "width": 1080, "height": 1920, "download_url": "https://ex/777.mp4"}],
    )
    monkeypatch.setattr(
        fetcher,
        "download_video",
        lambda url, out: (Path(out).write_bytes(b"unique_pexels_bytes" * 4000), Path(out))[1],
    )
    v_path = fetcher.get_scene_video("deep ocean", scene_index=0)
    assert v_path is not None and v_path.exists()

    saved = json.loads(hist_file.read_text(encoding="utf-8"))
    assert "pexels_100" in saved["used_ids"]
    assert "pexels_777" in saved["used_ids"]
    assert "existing_hash_abc" in saved["used_hashes"]
    assert len(saved["used_hashes"]) >= 2

    # Photo dedup must avoid repeating pexels_photo_801 on next call
    monkeypatch.setattr(
        fetcher,
        "search_photos",
        lambda **kw: [
            {"id": 801, "width": 1080, "height": 1920, "download_url": "https://ex/801.jpg"},
            {"id": 802, "width": 1080, "height": 1920, "download_url": "https://ex/802.jpg"},
        ],
    )
    fake_jpg = b"\xff\xd8\xff\xe0" + b"\x11" * 15000
    monkeypatch.setattr(
        "autotube.media.pexels_video.requests.get",
        lambda *a, **kw: MagicMock(status_code=200, content=fake_jpg),
    )
    ph1 = fetcher.get_scene_photo("temple", scene_index=0)
    ph2 = fetcher.get_scene_photo("temple", scene_index=0)
    assert ph1 is not None and ph2 is not None and ph1 != ph2


def test_stock_fetcher_blocks_different_filename_with_identical_bytes(tmp_path, monkeypatch):
    """StockFetcher must block Scene 2 clip when filename differs but SHA-256 bytes match Scene 1."""
    from types import SimpleNamespace

    clip1 = tmp_path / "clip_one.mp4"
    clip2_dup = tmp_path / "clip_two_renamed.mp4"
    payload = b"ftyp" + b"ABCD" * 20000
    clip1.write_bytes(payload)
    clip2_dup.write_bytes(payload)

    sf = StockFetcher()
    scenes = [
        SimpleNamespace(visual_subject="temple", search_keywords=["temple"], narration="scene 1", visual_description="temple"),
        SimpleNamespace(visual_subject="galaxy", search_keywords=["galaxy"], narration="scene 2", visual_description="galaxy"),
    ]
    seq = iter([clip1, clip2_dup])
    monkeypatch.setattr(sf, "fetch_best_visual_for_scene", lambda *a, **kw: next(seq, clip2_dup))

    with pytest.raises(RuntimeError, match="duplicate footage"):
        sf.fetch_scene_visual_assets(scenes, tmp_path, orientation="portrait", require_video=True)


def test_remotion_universal_platform_renders_fb_twin_and_fallback3_blocks_raw_dup(tmp_path, monkeypatch):
    """target_platform='universal' renders _fb.mp4 automatically and Fallback 3 rejects raw source duplicates."""
    import json
    from types import SimpleNamespace
    from autotube.video.remotion_bridge import REMOTION_PUBLIC_DIR, RemotionBridge

    bridge = RemotionBridge()
    title = "हिन्दी यूनिवर्सल रील टेस्ट"
    clip1 = tmp_path / "source_alpha.mp4"
    clip1_copy = tmp_path / "source_alpha_renamed.mp4"
    clip2_unique = tmp_path / "source_beta.mp4"
    clip1.write_bytes(b"ftyp" + b"\x11" * 60000)
    clip1_copy.write_bytes(b"ftyp" + b"\x11" * 60000)
    clip2_unique.write_bytes(b"ftyp" + b"\x22" * 60000)

    monkeypatch.setattr(bridge.tts, "synthesize", lambda *a, **kw: SimpleNamespace(duration_seconds=10.0, scene_durations=[5.0, 5.0], words=[]))
    monkeypatch.setattr("autotube.media.youtube_harvester.YouTubeHarvester.acquire_clip_for_scene", lambda *a, **kw: None)
    monkeypatch.setattr("autotube.media.visual_quality_gate.VisualQualityGate.verify", lambda *a, **kw: {"accepted": True, "confidence": 95, "coverage": 95, "mode": "frame_qa"})
    # Staged files differ in bytes from raw clips so raw source comparison MUST be active
    monkeypatch.setattr(
        bridge,
        "_prepare_staged_clip",
        lambda src_path, dst_path, scene_idx=0, **kw: (dst_path.write_bytes(f"staged_{scene_idx}".encode() * 10000), dst_path)[1],
    )
    monkeypatch.setattr("autotube.video.remotion_bridge.get_media_duration", lambda p: 10.0 if Path(p).suffix == ".mp4" else 0.0)

    # Scene 1 gets clip1; Scene 2 MultiStock & Fallback2 return None; Fallback3 tries clip1_copy first (must reject!),
    # then _acquire_recovery_visual_clip provides clip2_unique.
    stock_seq = iter([clip1, None])
    monkeypatch.setattr(bridge.multi_stock, "get_best_scene_asset", lambda *a, **kw: next(stock_seq, None))
    pexels_seq = iter([None, clip1_copy])
    monkeypatch.setattr(bridge.multi_stock.pexels_fetcher, "get_scene_video", lambda *a, **kw: next(pexels_seq, None))
    monkeypatch.setattr(bridge, "_acquire_recovery_visual_clip", lambda *a, **kw: clip2_unique)

    rendered_props = []

    def _fake_render(composition_id, props_path, output_path, **kw):
        rendered_props.append((Path(output_path).name, json.loads(Path(props_path).read_text(encoding="utf-8"))))
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"rendered" * 8000)
        return Path(output_path)

    monkeypatch.setattr(bridge, "_render_remotion_cli", _fake_render)
    with patch("autotube.video.video_verifier.verify_rendered_video_screenshots", return_value={"passed": True, "blank_scenes": [], "mismatched_scenes": [], "scenes": [{"scene": 1, "passed": True}]}):
        out = bridge.render_reel(
            title=title,
            script_text="पहला वाक्य अंतरिक्ष के बारे में। दूसरा वाक्य आकाशगंगा के बारे में।",
            scenes=[
                {"scene_number": 1, "narration": "पहला वाक्य अंतरिक्ष के बारे में।", "visual_subject": "cosmos", "search_keywords": ["cosmos", "alt1"]},
                {"scene_number": 2, "narration": "दूसरा वाक्य आकाशगंगा के बारे में।", "visual_subject": "galaxy", "search_keywords": ["galaxy", "alt2"]},
            ],
            output_dir=tmp_path,
            output_format="vertical_9x16",
            target_platform="universal",
            render_fb_variant=False,
        )

    try:
        assert out.exists()
        assert bridge.last_fb_video is not None and Path(bridge.last_fb_video).exists()
        assert Path(bridge.last_fb_video).name.endswith("_fb.mp4")
        assert len(rendered_props) == 2
        fb_overlays = rendered_props[1][1].get("overlays", [])
        cta = [o for o in fb_overlays if o.get("type") == "subscribe_cta"]
        assert cta and "फॉलो" in cta[0]["text"]
    finally:
        for p in (REMOTION_PUBLIC_DIR / "demo-props").glob("हनद_यनवरसल_रल_टसट*.json"):
            p.unlink(missing_ok=True)


def test_app_publish_fb_prefers_fb_variant_and_reads_bom_creds(tmp_path, monkeypatch):
    """/api/facebook/publish-reel selects *_fb.mp4 when present and handles UTF-8 BOM credentials cleanly."""
    import asyncio
    from autotube.web.app import FacebookPublishRequest, publish_facebook_reel_endpoint
    from autotube.uploader.facebook_upload import FacebookReelsUploader

    creds_p = tmp_path / "facebook_credentials.json"
    creds_p.write_bytes(b"\xef\xbb\xbf" + b'{"page_id": "123", "access_token": "tok", "page_name": "CosmoChronicle"}')
    fb_direct = FacebookReelsUploader(credentials_path=creds_p)
    assert fb_direct.is_configured() is True

    shorts_dir = tmp_path / "output" / "shorts"
    shorts_dir.mkdir(parents=True, exist_ok=True)
    yt_vid = shorts_dir / "hindi_short_demo.mp4"
    fb_vid = shorts_dir / "hindi_short_demo_fb.mp4"
    yt_vid.write_bytes(b"yt" * 30000)
    fb_vid.write_bytes(b"fb" * 30000)

    monkeypatch.setattr("autotube.web.app.PROJECT_ROOT", tmp_path)
    monkeypatch.setattr("autotube.uploader.facebook_upload.FacebookReelsUploader.is_configured", lambda self: True)
    seen_paths = []
    monkeypatch.setattr(
        "autotube.uploader.facebook_upload.FacebookReelsUploader.upload_reel",
        lambda self, video_path, **kw: (seen_paths.append(Path(video_path)), {"success": True, "reel_url": "https://fb/reel/1"})[1],
    )
    res = asyncio.run(
        publish_facebook_reel_endpoint(
            FacebookPublishRequest(filename="hindi_short_demo.mp4", title="हिन्दी डेमो")
        )
    )
    assert res["success"] is True
    assert seen_paths == [fb_vid]


def test_hindi_ending_never_duplicates_outro_cta():
    """ensure_subject_outro_cta strips premature Scene N-1 outro filler and collapses double ending CTAs into 1."""
    from autotube.scripting.generator import ShortScene, ShortScript, ensure_subject_outro_cta

    # Reproduce the exact double-outro bug from slot_2 (Scene 7 'चैनल से जुड़े रहें' + Scene 8 follow+subscribe)
    scenes = [
        ShortScene(scene_number=1, narration="चीते की लचीली रीढ़ की हड्डी इसे 120 किमी/घंटा की रफ्तार देती है।", visual_subject="cheetah running sprint"),
        ShortScene(scene_number=2, narration="यह एक छलांग में करीब सात मीटर की दूरी तय करता है।", visual_subject="cheetah leap desert"),
        ShortScene(scene_number=3, narration="यदि आप भी प्रकृति के ऐसे ही अनोखे और रोमांचक रहस्यों के बारे में जानना चाहते हैं तो इस चैनल से जुड़े रहें।", visual_subject="nature mystery documentary"),
        ShortScene(scene_number=4, narration="ऐसे ही अद्भुत रहस्यों के लिए अभी फॉलो और सब्सक्राइब करें ताकि आने वाला कोई भी नया वीडियो आपसे कभी न छूटे!", visual_subject="cinematic dramatic atmosphere finale"),
    ]
    sc = ShortScript(
        title="चीते की अनोखी सुपरपावर #Shorts",
        topic="चीते की लचीली रीढ़ का रहस्य",
        hook=scenes[0].narration,
        scenes=scenes,
        narration=" ".join(s.narration for s in scenes),
        call_to_action="",
        visual_keywords=[],
        tags=["#Shorts"],
    )
    cleaned = ensure_subject_outro_cta(sc, sc.topic, "hi", is_short=True, target_duration=55)

    assert len(cleaned.scenes) == 3  # Pure-CTA penultimate scene removed!
    assert "चैनल से जुड़े रहें" not in cleaned.narration
    assert "ताकि आने वाला" not in cleaned.narration
    assert cleaned.narration.count("सब्सक्राइब") == 1
    assert cleaned.narration.count("फॉलो") == 1
    assert "रीढ़ की हड्डी" in cleaned.scenes[0].narration

    # Also test single final scene stacking factual + 2 CTAs
    stacked_scenes = [
        ShortScene(scene_number=1, narration="पेरेग्रीन बाज़ 390 किमी/घंटा से गोता लगाता है।", visual_subject="peregrine falcon diving"),
        ShortScene(scene_number=2, narration="इसकी आंख की तीसरी झिल्ली इसे हवा से बचाती है। यदि आप भी ऐसे रहस्य पसंद करते हैं तो जुड़े रहें। ऐसे ही अद्भुत रहस्यों के लिए अभी फॉलो और सब्सक्राइब करें!", visual_subject="falcon eye macro"),
    ]
    stacked = ShortScript(
        title="पेरेग्रीन बाज़ #Shorts",
        topic="पेरेग्रीन बाज़",
        hook=stacked_scenes[0].narration,
        scenes=stacked_scenes,
        narration=" ".join(s.narration for s in stacked_scenes),
        call_to_action="",
        visual_keywords=[],
        tags=["#Shorts"],
    )
    cleaned_stacked = ensure_subject_outro_cta(stacked, stacked.topic, "hi", is_short=True, target_duration=50)
    assert "जुड़े रहें" not in cleaned_stacked.narration
    assert "तीसरी झिल्ली" in cleaned_stacked.scenes[-1].narration
    assert cleaned_stacked.narration.count("सब्सक्राइब") == 1


def test_hindi_animal_topics_and_scripts_explicitly_name_species():
    """TrendFinder rejects nameless riddle topics and Animal Secrets fallback explicitly names concrete species."""
    from autotube.scripting.generator import ScriptGenerator
    from autotube.scripting.trend_finder import TrendFinder

    # 1. Exact vague riddle topic from slot_2 failure MUST be rejected
    bad_riddle = "शारीरिक रूप से अपनी रीढ़ की हड्डी को मोड़कर दुनिया के सबसे खतरनाक शिकारी को पल भर में चकमा देने वाला वह कौन सा रहस्यमयी जीव है?"
    assert TrendFinder._is_vague_riddle_topic(bad_riddle) is True

    # 2. Named animal topic MUST be accepted
    good_topic = "चीते की अत्यंत लचीली रीढ़ की हड्डी उसे 120 किमी/घंटा पर मुड़ने में कैसे मदद करती है?"
    assert TrendFinder._is_vague_riddle_topic(good_topic) is False

    # 3. Animal fallback copy MUST explicitly name the real animal (no nameless pronouns)
    gen = ScriptGenerator.__new__(ScriptGenerator)
    gen.client = None
    fb_falcon = gen._generate_fallback_short("पेरेग्रीन बाज़ की 390 किमी/घंटा डाइव और शिकार", target_duration=45, language="hi")
    assert "पेरेग्रीन बाज़" in fb_falcon.scenes[0].narration
    assert "390" in fb_falcon.narration
    assert "प्रकृति" in fb_falcon.narration

    fb_cheetah = gen._generate_fallback_short("चीते की लचीली रीढ़ की हड्डी का रहस्य", target_duration=45, language="hi")
    assert "चीता" in fb_cheetah.scenes[0].narration
    assert fb_cheetah.narration.count("सब्सक्राइब") == 1
    assert len(fb_falcon.scenes) == 8
    assert len(fb_cheetah.scenes) == 8


def test_hindi_fallback_and_remotion_preserve_classic_fast_pacing_and_defaults():
    """Hindi fallback generates 8 dynamic cuts, Remotion splits sparse vertical scripts, and AutoPilot defaults Hindi/FB to 1.0x flat."""
    from autotube.scripting.generator import ScriptGenerator
    from autotube.video.remotion_bridge import RemotionBridge
    from autotube.scheduler.autopilot import _default_slot_voice_tuning, _resolve_slot_voice_tuning

    gen = ScriptGenerator.__new__(ScriptGenerator)
    gen.client = None
    for topic in (
        "ब्लैक होल के इवेंट होराइजन का चौंकाने वाला सच",
        "क्वांटम उलझाव और समय का रहस्य",
        "प्रशांत महासागर की सबसे गहरी खाई का सच",
    ):
        fb = gen._generate_fallback_short(topic, target_duration=45, language="hi")
        assert len(fb.scenes) == 8, f"Expected 8 Hindi fallback scenes for {topic}, got {len(fb.scenes)}"

    # Sparse 4-scene vertical script with longer multi-clause sentences splits cleanly into 6-8 cuts
    sparse_scenes = [
        {"scene_number": 1, "narration": "अंतरिक्ष के ब्लैक होल का यह रहस्य वैज्ञानिकों को हैरान करता है, और इसके किनारे समय बहुत धीमा हो जाता है।"},
        {"scene_number": 2, "narration": "जेम्स वेब दूरबीन ने अरबों प्रकाश वर्ष दूर नई आकाशगंगाएं खोजी हैं, लेकिन उनके निर्माण का तरीका आज भी पहेली है।"},
        {"scene_number": 3, "narration": "इवेंट होराइजन के पास गुरुत्वाकर्षण इतना अधिक होता है कि प्रकाश भी मुड़ जाता है।"},
        {"scene_number": 4, "narration": "यह खोज दिखाती है कि ब्रह्मांड में अनगिनत रहस्य छिपे हैं, इसलिए हर नई तस्वीर हमारी समझ बदल देती है।"},
    ]
    expanded = RemotionBridge._ensure_dynamic_vertical_scenes(sparse_scenes, "", "ब्लैक होल का रहस्य", is_vertical=True)
    assert 6 <= len(expanded) <= 8
    assert [sc["scene_number"] for sc in expanded] == list(range(1, len(expanded) + 1))

    # Short unit-test mock stays untouched (1 scene)
    short_mock = [{"scene_number": 1, "narration": "Short test."}]
    assert RemotionBridge._ensure_dynamic_vertical_scenes(short_mock, "", "Mock", is_vertical=True) == short_mock

    # Autopilot tuning defaults: Hindi & Facebook -> ("off", 1.0), English -> ("cinematic", 0.90)
    assert _default_slot_voice_tuning("Hindi", "hindi") == ("off", 1.0)
    assert _default_slot_voice_tuning("hi", "facebook") == ("off", 1.0)
    assert _default_slot_voice_tuning("English", "english") == ("cinematic", 0.90)
    _, hi_dyn, hi_spd, _ = _resolve_slot_voice_tuning({"voice": "Charon"}, "Hindi", "hindi")
    assert hi_dyn == "off" and hi_spd == 1.0
    _, en_dyn, en_spd, _ = _resolve_slot_voice_tuning({"voice": "joker_clone"}, "English", "english")
    assert en_dyn == "cinematic" and en_spd == 0.90






