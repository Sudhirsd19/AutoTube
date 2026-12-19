from autotube.voice.voice_director import (
    choose_subject_voice,
    detect_language,
    is_voice_language_compatible,
    resolve_voice_for_content,
)


def test_auto_voice_black_hole_hindi():
    assert choose_subject_voice("Black Hole", "यह अंतरिक्ष का सबसे रहस्यमय black hole है", "hi") == "Charon"


def test_auto_voice_history_english():
    assert choose_subject_voice("Indian History", "The empire changed the course of history.", "en") == "Fenrir"


def test_auto_voice_science_hindi():
    assert choose_subject_voice("Science Facts", "यह एक scientific experiment है", "hi") == "Charon"


def test_auto_voice_mystery_english():
    assert choose_subject_voice("Unsolved Mystery", "An unexplained case shocked investigators.", "en") == "Fenrir"


def test_language_detection():
    assert detect_language("यह एक हिंदी कहानी है", "auto") == "hi"
    assert detect_language("This is an English story.", "auto") == "en"


def test_language_compatibility():
    assert is_voice_language_compatible("Charon", "hi")
    assert not is_voice_language_compatible("en_deep_cinematic_male", "hi")
    assert is_voice_language_compatible("Puck", "en")


def test_resolve_auto_voice_uses_generated_subject():
    assert resolve_voice_for_content(
        "auto",
        "What Happens Inside a Black Hole?",
        "A black hole bends spacetime around its event horizon.",
        "en",
    ) == "Charon"


def test_resolve_incompatible_voice_fails_closed_to_language_safe_voice():
    assert resolve_voice_for_content(
        "en_deep_cinematic_male",
        "Mahabharat Mystery",
        "यह महाभारत का एक रहस्यमय प्रसंग है।",
        "hi",
    ) == "Fenrir"


def test_resolve_explicit_compatible_voice_preserves_choice():
    assert resolve_voice_for_content(
        "Charon",
        "Black Hole",
        "यह अंतरिक्ष की कहानी है।",
        "hi",
    ) == "Charon"



def test_gita_and_scripture_topics_use_dedicated_spiritual_voices():
    assert choose_subject_voice(
        "Bhagavad Gita: Krishna's Wisdom",
        "The Gita teaches selfless action and steady awareness.",
        "en",
    ) == "Charon"
    assert choose_subject_voice(
        "गीता से जीवन की सीख",
        "श्रीकृष्ण अर्जुन को निष्काम कर्म का संदेश देते हैं।",
        "hi",
    ) == "Charon"


def test_spiritual_voice_takes_priority_over_space_or_history_words():
    assert choose_subject_voice(
        "Bhagavad Gita Cosmic Wisdom",
        "Krishna explains karma yoga to Arjuna.",
        "en",
    ) == "Charon"


def test_generic_motivation_does_not_force_spiritual_voice():
    assert choose_subject_voice(
        "Daily Motivation",
        "Build a consistent routine and make progress every day.",
        "en",
    ) == "Puck"



def test_word_inside_digital_does_not_trigger_spiritual_voice():
    assert choose_subject_voice(
        "The Digital Future of Education",
        "Digital systems are changing the way people learn.",
        "en",
    ) != "Charon"


def test_openmontage_deep_voices_preserved_in_both_languages():
    deep_voices = (
        "Algenib",
        "Charon",
        "Orus",
        "Fenrir",
        "Alnilam",
        "Algieba",
        "Schedar",
        "Enceladus",
        "Umbriel",
        "Achird",
        "Puck",
        "Aoede",
        "Kore",
        "voicestudio_cosmochro",
    )
    for v in deep_voices:
        assert is_voice_language_compatible(v, "en"), f"{v} should be compatible with English"
        assert is_voice_language_compatible(v, "hi"), f"{v} should be compatible with Hindi"
        assert resolve_voice_for_content(v, "Dark Truth", "Silence reveals everything.", "en") == v
        assert resolve_voice_for_content(v, "कड़वा सच", "खामोशी सब कुछ बता देती है।", "hi") == v

    assert (
        resolve_voice_for_content(
            "auto",
            "Silent Discipline",
            "Walk away quietly and focus on stoic mindset and self respect.",
            "en",
        )
        == "Algenib"
    )

