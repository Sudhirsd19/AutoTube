"""Tests for 100% semantic matching and zero-repetition visual selection."""

import hashlib
import re
from pathlib import Path

from autotube.media.hindi_visual_extractor import extract_english_visual_queries
from autotube.media.multi_stock_aggregator import MultiStockAggregator


def test_egyptian_pyramids_visual_matching():
    """Verify Egyptian pyramid topics match Egypt/Pyramids, not Indian temples."""
    text = "मिस्र के महान पिरामिड के भीतर छिपी हुई वह अज्ञात और रहस्यमय गूंज"
    res = extract_english_visual_queries(text, topic="मिस्र के महान पिरामिड", scene_idx=0)
    
    subject = res.get("subject", "").lower()
    queries = [q.lower() for q in res.get("search_queries", [])]
    
    assert any(k in subject for k in ("pyramid", "egypt", "giza", "monument")), f"Unexpected subject: {subject}"
    assert not any("indian temple" in q for q in queries)
    assert not any("cambodia" in q for q in queries)
    assert any(any(k in q for k in ("pyramid", "egypt", "giza", "chamber")) for q in queries)


def test_acoustic_resonance_visual_matching():
    """Verify acoustic resonance and frequency concepts match acoustic waves."""
    text = "वैज्ञानिकों ने पाया कि इस कक्ष में गूंजने वाली आवृत्ति किसी विशेष हर्ट्ज पर कम्पन करती है"
    res = extract_english_visual_queries(text, topic="पिरामिड का रहस्य", scene_idx=1)
    
    subject = res.get("subject", "").lower()
    assert any(k in subject for k in ("acoustic", "sound", "frequency", "resonance", "chamber", "pyramid")), f"Unexpected subject: {subject}"


def test_scene_queries_are_distinct_across_scenes():
    """Verify that multi-scene extractions for the same topic generate distinct queries."""
    topic = "मिस्र के महान पिरामिड की रहस्यमय ऊर्जा"
    sentences = [
        "मिस्र का महान पिरामिड आज भी इंसानी इतिहास का सबसे बड़ा रहस्य है।",
        "इसके विशालकाय पत्थरों को बिना किसी आधुनिक क्रेन के कैसे रखा गया?",
        "वैज्ञानिकों ने जब इसके अंदर ध्वनि तरंगें भेजीं तो हैरान करने वाली गूंज मिली।",
        "कुछ शोधकर्ताओं का मानना है कि यह कोई कब्र नहीं बल्कि ऊर्जा संयंत्र था।",
        "पिरामिड के शीर्ष पर प्राचीन काल में अद्भुत चमक दिखाई देती थी।",
        "क्या यह प्राचीन विज्ञान हमारे आज के विज्ञान से भी आगे था?",
    ]
    
    seen_primary_queries = []
    for idx, sent in enumerate(sentences):
        res = extract_english_visual_queries(sent, topic=topic, scene_idx=idx)
        queries = res.get("search_queries", [])
        assert len(queries) > 0
        seen_primary_queries.append(queries[0])
    
    # Verify that not all scenes share the exact same primary query
    assert len(set(seen_primary_queries)) >= 4, f"Queries repeated too much: {seen_primary_queries}"


def test_multi_stock_aggregator_plan_visual_scene_pyramids(monkeypatch):
    """Verify MultiStockAggregator.plan_visual_scene does not classify pyramids as Indian temple."""
    ms = MultiStockAggregator()
    monkeypatch.setattr(ms, "_get_gemini_client", lambda: None)  # Force fallback deterministic rules
    
    plan = ms.plan_visual_scene(
        scene_text="The Great Pyramid of Giza resonance chamber mystery",
        title="Secrets of Egyptian Pyramids",
        idx=0,
    )
    
    subject = plan.get("subject", "").lower()
    queries = [q.lower() for q in plan.get("search_queries", [])]
    
    assert any(k in subject for k in ("pyramid", "egypt", "giza", "chamber", "acoustic")), f"Wrong subject: {subject}"
    assert not any("indian temple" in q for q in queries)
    assert not any("cambodia" in q for q in queries)


def test_rank_and_select_strictly_rejects_session_used_ids():
    """Verify candidate clips already in session_used_ids are completely excluded."""
    ms = MultiStockAggregator()
    
    ms.session_used_ids.add("pexels_101")
    
    candidates = [
        {
            "id": "pexels_101",
            "source": "Pexels",
            "title": "Great Pyramid Giza cinematic",
            "tags": ["pyramid", "egypt", "giza"],
            "download_url": "http://example.com/101.mp4",
            "is_vertical": True,
        },
        {
            "id": "pexels_102",
            "source": "Pexels",
            "title": "Ancient Egyptian desert pyramid",
            "tags": ["pyramid", "desert", "ancient"],
            "download_url": "http://example.com/102.mp4",
            "is_vertical": True,
        },
    ]
    
    winner = ms.rank_and_select(
        candidates,
        scene_text="The Great Pyramid standing in the desert.",
        queries_info={
            "scene_plan": {
                "subject": "Great Pyramid",
                "must_show": ["pyramid", "desert"],
                "avoid": ["city", "office"],
            }
        },
        orientation="portrait",
    )
    
    assert winner is not None
    assert winner["id"] == "pexels_102", f"Reused session asset was selected: {winner['id']}"


def test_remotion_safe_asset_slug():
    """Verify Remotion asset slug sanitization converts Devanagari to safe ASCII."""
    title = "पिरामिड_के_भीतर_छिपे_रहस्यमय_गूंज_का_विज्ञान"
    slug = re.sub(r"[^\w-]", "_", title)[:50]
    clean_ascii = re.sub(r"[^a-zA-Z0-9_-]", "", slug)
    safe_asset_slug = clean_ascii if len(clean_ascii) >= 3 else f"reel_{hashlib.md5(title.encode()).hexdigest()[:10]}"
    
    # Must be pure ASCII alphanumeric or underscore/dash, preventing URL 404 errors in Remotion Webpack
    assert re.match(r"^[a-zA-Z0-9_-]+$", safe_asset_slug)
    assert len(safe_asset_slug) >= 3
