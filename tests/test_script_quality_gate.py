"""Tests for pre-TTS ScriptQualityGate (Layer 1 rules, scoring, auto-heal, Studio API, UI badge)."""

import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from autotube.config import PROJECT_ROOT
from autotube.scripting.models import ShortScene, ShortScript
from autotube.scripting.script_quality_gate import ScriptQualityGate
from autotube.web.app import app


def test_script_quality_gate_rejects_nameless_animal_and_double_outro():
    """Real regression from slot_2: nameless creature + Scene N-1 outro MUST fail Clarity and Ending."""
    gate = ScriptQualityGate()

    bad_narration = (
        "प्रकृति की इस धरती पर एक ऐसा अनोखा जीव मौजूद है जो अपनी रीढ़ की हड्डी को मोड़कर शिकारियों को चकमा देता है। "
        "वैज्ञानिकों ने जब इस अनोखी प्रजाति का अध्ययन किया तो अनूठे रहस्य पता चले। "
        "यदि आप भी प्रकृति के ऐसे ही अनोखे और रोमांचक रहस्यों के बारे में जानना चाहते हैं तो इस चैनल से जुड़े रहें। "
        "ऐसे ही अद्भुत रहस्यों के लिए अभी फॉलो और सब्सक्राइब करें!"
    )
    bad_scenes = [
        {"narration": "प्रकृति की इस धरती पर एक ऐसा अनोखा जीव मौजूद है जो अपनी रीढ़ की हड्डी को मोड़कर शिकारियों को चकमा देता है।", "visual_subject": "wild animal jungle"},
        {"narration": "वैज्ञानिकों ने जब इस अनोखी प्रजाति का अध्ययन किया तो अनूठे रहस्य पता चले।", "visual_subject": "scientist microscope"},
        {"narration": "यदि आप भी प्रकृति के ऐसे ही अनोखे और रोमांचक रहस्यों के बारे में जानना चाहते हैं तो इस चैनल से जुड़े रहें।", "visual_subject": "mystical forest"},
        {"narration": "ऐसे ही अद्भुत रहस्यों के लिए अभी फॉलो और सब्सक्राइब करें!", "visual_subject": "dark piano finale"},
    ]
    report = gate.evaluate(
        bad_narration,
        scenes=bad_scenes,
        topic="शारीरिक रूप से अपनी रीढ़ की हड्डी को मोड़कर दुनिया के सबसे खतरनाक शिकारी को पल भर में चकमा देने वाला वह कौन सा रहस्यमयी जीव है?",
        language="hi",
        is_short=True,
        target_duration=55,
        niche="animal_secrets",
        use_ai=False,
    )
    assert report["passed"] is False
    assert report["score"] <= 68
    assert "missing_named_entity" in report["critical_blocks"]
    assert "premature_penultimate_outro" in report["critical_blocks"]


def test_script_quality_gate_ai_heal_rewrites_nameless_script():
    """verify_and_heal_short_script strips duplicate outro and triggers 1-pass AI rewrite when animal name is missing."""
    gate = ScriptQualityGate()

    scenes = [
        ShortScene(scene_number=1, narration="नमस्ते दोस्तों आज हम बात करेंगे एक ऐसा अनोखा जीव के बारे में जो रीढ़ मोड़ता है।", visual_subject="mystery forest"),
        ShortScene(scene_number=2, narration="इस अनोखी प्रजाति का वैज्ञानिकों ने अध्ययन किया तो कई रहस्य सामने आए।", visual_subject="scientist lab"),
        ShortScene(scene_number=3, narration="यदि आप भी प्रकृति के ऐसे ही अनोखे रहस्य जानना चाहते हैं तो इस चैनल से जुड़े रहें।", visual_subject="forest leaves"),
        ShortScene(scene_number=4, narration="ऐसे ही अद्भुत रहस्यों के लिए अभी फॉलो और सब्सक्राइब करें!", visual_subject="cinema finale"),
    ]
    broken = ShortScript(
        title="अनोखा जीव #Shorts",
        topic="वह कौन सा रहस्यमयी जीव है?",
        hook=scenes[0].narration,
        scenes=scenes,
        narration=" ".join(s.narration for s in scenes),
        call_to_action="",
        visual_keywords=[],
        tags=["#Shorts"],
    )

    healed_payload = {
        "title": "चीते की लचीली रीढ़ का चौंकाने वाला विज्ञान #Shorts",
        "topic": "चीते की लचीली रीढ़ का विज्ञान",
        "hook": "120 किमी/घंटा की रफ्तार पर भी चीता पलक झपकते दिशा कैसे बदल लेता है?",
        "scenes": [
            {"scene_number": 1, "narration": "120 किमी/घंटा की रफ्तार पर भी चीता पलक झपकते दिशा कैसे बदल लेता है?", "visual_subject": "cheetah sprinting savanna", "visual_description": "Cheetah sprinting fast", "search_keywords": ["cheetah sprinting", "fast cheetah"]},
            {"scene_number": 2, "narration": "चीते की बेहद लचीली रीढ़ की हड्डी किसी स्प्रिंग की तरह मुड़कर हर छलांग में सात मीटर की दूरी तय करती है।", "visual_subject": "cheetah leaping closeup", "visual_description": "Cheetah leaping through grass", "search_keywords": ["cheetah leap", "wild cheetah"]},
            {"scene_number": 3, "narration": "लेकिन सबसे चौंकाने वाला सच यह है कि 3 सेकंड में 100 की रफ्तार पकड़ने पर इसके पंजे जमीन में कील की तरह गड़ जाते हैं।", "visual_subject": "cheetah paws running", "visual_description": "Cheetah claws grip dirt", "search_keywords": ["cheetah claws", "predator running"]},
            {"scene_number": 4, "narration": "और दौड़ते समय इसकी भारी पूंछ रडर बनकर पूरे शरीर का संतुलन बनाए रखती है।", "visual_subject": "cheetah tail balance", "visual_description": "Cheetah turning sharp corner", "search_keywords": ["cheetah running turn", "savanna cheetah"]},
            {"scene_number": 5, "narration": "क्या आपने कभी इतनी तेज शिकार की रफ्तार देखी है? ऐसे ही अद्भुत रहस्यों के लिए अभी फॉलो और सब्सक्राइब करें!", "visual_subject": "cheetah portrait sunset", "visual_description": "Cheetah sunset portrait", "search_keywords": ["cheetah sunset", "african savanna"]},
        ],
        "narration": "",
        "call_to_action": "ऐसे ही अद्भुत रहस्यों के लिए अभी फॉलो और सब्सक्राइब करें!",
        "visual_keywords": ["cheetah sprinting", "cheetah leap"],
        "tags": ["#Shorts", "#Cheetah", "#AnimalSecrets"],
        "pinned_comment": "🔥 क्या आपने चीते को शिकार करते देखा है? Type '1' अगर हाँ, '2' अगर नहीं! 👇",
        "estimated_duration_sec": 45,
    }
    healed_payload["narration"] = " ".join(s["narration"] for s in healed_payload["scenes"])

    mock_models = SimpleNamespace(
        generate_content=lambda model, contents, config=None: SimpleNamespace(text=json.dumps(healed_payload))
    )
    mock_client = SimpleNamespace(models=mock_models)

    fixed_script, report = gate.verify_and_heal_short_script(
        broken,
        topic=broken.topic,
        language="hi",
        is_short=True,
        is_dark_mindset=False,
        target_duration=50,
        niche="animal_secrets",
        client=mock_client,
        use_ai_critic=False,
    )
    assert report["passed"] is True
    assert report["score"] >= 78
    assert "चीता" in fixed_script.narration
    assert "जुड़े रहें" not in fixed_script.narration
    assert fixed_script.narration.count("सब्सक्राइब") == 1
    assert any("AI self-heal rewrite" in fx for fx in report["fixes_applied"])


def test_script_quality_gate_english_noir_and_090x_budget():
    """English Dark Truth Noir scores high when crisp & emotional, and flags >96w overflow or subscribe cringe."""
    gate = ScriptQualityGate()

    strong_noir = (
        "Notice who goes quiet the exact second you stop fixing their mess. "
        "For years you traded your sleep and loyalty for people who only loved how useful you were. "
        "And here is the darkest truth: the night you stop begging is the night their real face slips out. "
        "Be honest—who came to mind in the first two seconds?"
    )
    good_rep = gate.evaluate(
        strong_noir,
        topic="Silent Betrayal",
        title="Notice Who Goes Quiet When You Stop Being Useful #Shorts",
        language="en",
        is_short=True,
        is_dark_mindset=True,
        target_duration=35,
        pinned_comment="💔 Be honest—did you learn this from betrayal or silence? Drop 'ME' below 👇",
    )
    assert good_rep["passed"] is True
    assert good_rep["score"] >= 85
    assert 50 <= good_rep["word_count"] <= 84

    bad_noir = "Did you know this? You should subscribe right now and like this video for part 2! " + ("extra filler words " * 45)
    bad_rep = gate.evaluate(
        bad_noir,
        topic="Cold Truth",
        language="en",
        is_short=True,
        is_dark_mindset=True,
        target_duration=35,
    )
    assert bad_rep["passed"] is False
    assert "weak_opening_cliche" in bad_rep["critical_blocks"]
    assert "noir_subscribe_cringe" in bad_rep["critical_blocks"]
    assert "exceeds_shorts_60s_budget" in bad_rep["critical_blocks"]


def test_studio_verify_script_endpoint_and_ui_controls():
    """/api/director/verify_script evaluates, repairs duplicate CTAs/Noir fillers, and Studio UI exposes Verify button."""
    client = TestClient(app)

    # 1. Verify script endpoint repairs Noir subscribe filler + generic pinned comment
    resp = client.post(
        "/api/director/verify_script",
        json={
            "script_text": (
                "Notice who goes quiet the moment you stop fixing their mess. "
                "You spent years giving loyalty to people who only loved how useful you were. "
                "The night you stop begging for closure, their real face shows itself. "
                "Be honest—who came to mind first? "
                "Subscribe for more dark mindset secrets!"
            ),
            "title": "Notice Who Goes Quiet #Shorts",
            "language": "en",
            "video_format": "short",
            "target_duration": 35,
            "style_mode": "dark_mindset",
            "pinned_comment": "What do you think really happened?",
            "auto_fix": True,
            "use_ai": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert "subscribe" not in data["verified_script"].lower()
    assert "What do you think really happened" not in data["pinned_comment"]
    assert data["quality_report"]["passed"] is True
    assert data["quality_report"]["score"] >= 80

    # 2. Studio HTML exposes Verify Script button & QA score box
    html = (PROJECT_ROOT / "autotube" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    assert "btn-verify-script-qa" in html
    assert "director-script-qa-box" in html
    assert "/api/director/verify_script" in html
