"""Unit tests for 7-Day Day-Wise Schedule and 4-Slot Automation."""

import pytest
from autotube.scripting.trend_finder import (
    DAY_WISE_NICHES_HI,
    DAY_WISE_NICHES_EN,
    VIRAL_NICHES,
    NICHE_FALLBACKS,
    TrendFinder,
    get_day_wise_niche,
)
from autotube.scheduler.autopilot import AutoPilot


def test_all_seven_days_configured():
    """Verify all 7 days (0 to 6) have valid niches in both Hindi and English."""
    tf = TrendFinder()
    for day_idx in range(7):
        hi_data = get_day_wise_niche(day_idx, language="hi")
        en_data = get_day_wise_niche(day_idx, language="en")
        
        hi_niche = hi_data["niche"]
        en_niche = en_data["niche"]
        
        assert hi_niche in VIRAL_NICHES, f"Hindi Day {day_idx} niche '{hi_niche}' not in VIRAL_NICHES"
        assert en_niche in VIRAL_NICHES, f"English Day {day_idx} niche '{en_niche}' not in VIRAL_NICHES"
        
        canon_hi, _ = tf.resolve_niche(hi_niche, language="hi")
        canon_en, _ = tf.resolve_niche(en_niche, language="en")
        assert canon_hi == hi_niche
        assert canon_en == en_niche


def test_saturday_niche_differentiation():
    """Verify Saturday (weekday 5) is Animal Secrets for Hindi and US Secrets/Conspiracy for English."""
    hi_sat = get_day_wise_niche(5, language="hi")["niche"]
    en_sat = get_day_wise_niche(5, language="en")["niche"]
    assert hi_sat == "animal_secrets"
    assert en_sat == "conspiracy"


def test_slots_config_4_slots():
    """Verify slots_config.json contains 4 active slots (2 English + 2 Hindi)."""
    pilot = AutoPilot()
    slots = pilot.load_configured_slots()
    video_slots = [s for s in slots if s.get("format") != "fb_post"]
    assert len(video_slots) == 4, f"Expected 4 active video slots, got {len(video_slots)}"
    
    en_slots = [s for s in video_slots if (s.get("channel") == "english" or (s.get("language") or "").lower() == "english")]
    hi_slots = [s for s in video_slots if (s.get("channel") == "hindi" or (s.get("language") or "").lower() == "hindi")]
    
    assert len(en_slots) == 2, f"Expected 2 English slots, got {len(en_slots)}"
    assert len(hi_slots) == 2, f"Expected 2 Hindi slots, got {len(hi_slots)}"


def test_slots_config_uses_day_wise_rotation():
    """Verify active video slots and growth_4 preset use day-wise rotation instead of fixed historical niches."""
    import json
    from autotube.config import PROJECT_ROOT
    from autotube.scripting.trend_finder import is_day_wise_niche

    data = json.loads((PROJECT_ROOT / "config" / "slots_config.json").read_text(encoding="utf-8"))
    for slot in data.get("slots", []):
        if slot.get("format") == "fb_post":
            continue
        assert is_day_wise_niche(slot.get("niche")), f"Slot {slot.get('id')} is locked to '{slot.get('niche')}' instead of day-wise rotation"

    for slot in data.get("presets", {}).get("growth_4", []):
        if slot.get("format") == "fb_post":
            continue
        assert is_day_wise_niche(slot.get("niche")), f"growth_4 slot {slot.get('id')} is locked to '{slot.get('niche')}'"


def test_hindi_fallback_does_not_default_to_historical_for_non_historical_niches(tmp_path):
    """Verify non-historical Hindi niches (ai_future, science, unknown) do not fall back to ancient_engineering."""
    from autotube.scripting.trend_finder import NICHE_FALLBACKS_HI

    tf = TrendFinder()
    tf.cfg.gemini_api_key = None
    tf.history_file = tmp_path / "published_history.json"
    tf._ensure_history_file()

    for niche in ("ai_future", "science", "conspiracy", "animal_secrets", "unknown_niche"):
        topics = tf.get_trending_topics(count=1, niche=niche, language="hi")
        assert len(topics) == 1
        assert topics[0] not in NICHE_FALLBACKS_HI["ancient_engineering"]


def test_autopilot_skips_duplicate_facebook_reel_within_18h(tmp_path):
    """Verify _publish_facebook_reel_if_needed skips duplicate uploads when already posted/scheduled recently."""
    import time
    from types import SimpleNamespace
    from unittest.mock import patch

    pilot = AutoPilot()
    video_file = tmp_path / "sample_reel_hi.mp4"
    video_file.write_bytes(b"video" * 100)
    script = SimpleNamespace(
        title="अनोखा जीव रहस्य #Shorts",
        narration="अनोखा जीव रहस्य कहानी।",
        tags=["#Shorts", "#AnimalSecrets"],
    )

    with patch("autotube.uploader.facebook_upload.FacebookReelsUploader.is_configured", return_value=True), \
         patch("autotube.uploader.facebook_upload.FacebookReelsUploader.load_credentials", return_value={"page_name": "CosmoCronicle"}), \
         patch("autotube.uploader.facebook_upload.FacebookReelsUploader.get_published_history", return_value=[{
             "content_type": "reel",
             "title": "अनोखा जीव रहस्य",
             "video_filename": "sample_reel_hi.mp4",
             "published_at": int(time.time()) - 600,
         }]), \
         patch("autotube.uploader.facebook_upload.FacebookReelsUploader.upload_reel") as mock_upload:
        pilot._publish_facebook_reel_if_needed(
            final_video=video_file,
            is_landscape=False,
            is_hindi_video=True,
            script=script,
            topic="अनोखा जीव रहस्य",
            schedule=False,
            upload=True,
            item_tz_key="ist",
            sched_hour=20,
            sched_minute=30,
            r_bridge=None,
            use_openmontage=False,
        )
        assert not mock_upload.called


def test_api_autopilot_slots_reports_fixed_vs_rotating_accurately():
    """Verify /api/autopilot/slots only shows day-wise theme for rotating slots and marks fixed slots clearly."""
    import asyncio
    from unittest.mock import patch
    from autotube.web.app import get_autopilot_slots

    mock_cfg = {
        "slots": [
            {"id": "slot_hi_rot", "niche": "Daily Rotating (Day-Wise)", "language": "Hindi", "channel": "hindi", "format": "short"},
            {"id": "slot_hi_fix", "niche": "bharat_vigyan", "language": "Hindi", "channel": "hindi", "format": "short"},
        ]
    }
    with patch("autotube.web.app._load_slots_config", return_value=mock_cfg):
        res = asyncio.run(get_autopilot_slots())
        by_id = {s["id"]: s for s in res["slots"]}
        assert "Fixed" not in by_id["slot_hi_rot"]["today_niche_name"]
        assert by_id["slot_hi_fix"]["today_niche_key"] == "bharat_vigyan"
        assert by_id["slot_hi_fix"]["today_niche_name"] == "📌 Fixed: bharat_vigyan"


def test_hindi_slot2_and_slot4_never_share_daily_niche_or_overuse_history():
    """Lunch (slot_2) and Prime Time (slot_4) Hindi slots must rotate distinct themes daily with historical places capped at 1 slot/week."""
    slot_niches = []
    hist_slots = 0
    for day_idx in range(7):
        s2 = get_day_wise_niche(day_idx, language="hi", slot_id="slot_2")["niche"]
        s4 = get_day_wise_niche(day_idx, language="hi", slot_id="slot_4")["niche"]
        assert s2 != s4, f"Day {day_idx}: slot_2 and slot_4 collided on '{s2}'"
        assert s4 not in ("ancient_engineering", "history", "mythology"), f"Evening slot_4 leaked historical niche on day {day_idx}: {s4}"
        slot_niches.extend([s2, s4])
        if s2 in ("ancient_engineering", "history", "mythology"):
            hist_slots += 1
    assert hist_slots <= 1
    assert len(set(slot_niches)) >= 9


def test_trend_finder_non_historical_prompt_avoids_cappadocia_bias(tmp_path, monkeypatch):
    """Non-historical Hindi TrendFinder prompts must not inject Cappadocia/underground historical city examples."""
    from unittest.mock import MagicMock

    tf = TrendFinder()
    tf.history_file = tmp_path / "hist.json"
    tf._ensure_history_file()
    tf.cfg.gemini_api_key = "dummy-key"

    captured_prompts = []

    class _MockClient:
        class models:
            @staticmethod
            def generate_content(model, contents, config):
                captured_prompts.append(contents)
                return MagicMock(text='["न्यूट्रॉन तारे के पास समय धीमा क्यों हो जाता है?"]')

    monkeypatch.setattr("autotube.scripting.trend_finder.genai.Client", lambda *a, **kw: _MockClient())
    for niche in ("space", "psychology", "ocean"):
        res = tf.get_trending_topics(count=1, niche=niche, language="hi")
        assert len(res) == 1
        assert "कप्पाडोसिया" not in captured_prompts[-1]
        assert "STRICT DOMAIN LOCK" in captured_prompts[-1]


