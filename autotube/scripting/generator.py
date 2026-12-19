"""AI Script Generator for YouTube Shorts and Long-form content with multi-model fallback."""

import json
import os
import re
from typing import List, Optional
from google import genai
from google.genai import types

from autotube.config import get_config
from autotube.scripting.models import LongVideoScript, Scene, ShortScene, ShortScript
from autotube.scripting.prompts import LONGFORM_SYSTEM_PROMPT, SHORTS_SYSTEM_PROMPT
from autotube.utils.console import print_error, print_info, print_success, print_warning

# Recommended modern models with automatic fallback prioritized by quota stability
CANDIDATE_MODELS = [
    "gemini-flash-lite-latest",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
    "gemma-4-26b-a4b-it",
]


def _parse_model_json(raw_text: Optional[str]) -> dict:
    """Strip optional markdown code fences and parse JSON returned by Gemini/Gemma models."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE).strip()
    return json.loads(cleaned)


SPIRITUAL_TOPIC_MARKERS = (
    "bhagavad gita", "bhagwat gita", "gita", "geeta", "granth", "scripture",
    "shloka", "shlok", "upanishad", "chanakya niti", "sanatan", "spiritual",
    "adhyatmik", "karma yoga", "nishkama karma", "vedic scripture", "krishna",
    "arjuna", "mahabharat", "ramayan",
)
SPIRITUAL_DEVANAGARI_MARKERS = (
    "गीता", "श्रीमद्भगवद्गीता", "ग्रंथ", "ग्रन्थ", "शास्त्र", "श्लोक",
    "उपनिषद", "चाणक्य नीति", "सनातन", "आध्यात्म", "आध्यात्मिक",
    "कर्मयोग", "निष्काम कर्म", "कृष्ण", "अर्जुन", "महाभारत", "रामायण", "वेद",
)


def is_gita_granth_motivation_topic(topic: str) -> bool:
    """Detect a scripture topic without treating the generic word 'motivation' as scripture."""
    lowered = (topic or "").strip().lower()
    return (
        any(re.search(rf"\b{re.escape(term)}\b", lowered) for term in SPIRITUAL_TOPIC_MARKERS)
        or any(term in lowered for term in SPIRITUAL_DEVANAGARI_MARKERS)
    )


def is_bhagavad_gita_topic(topic: str) -> bool:
    """True only for titles that explicitly identify the Bhagavad Gita."""
    lowered = (topic or "").strip().lower()
    gita_terms = ("bhagavad gita", "bhagwat gita", "gita", "geeta")
    return (
        any(re.search(rf"\b{re.escape(term)}\b", lowered) for term in gita_terms)
        or "गीता" in lowered
    )


def _is_interrogative_or_sentence_hindi(text: str) -> bool:
    """Detect whether a cleaned Devanagari string is a full question/clause rather than a concise noun subject."""
    if not text:
        return False
    lowered = text.strip()
    sentence_starts = ("जब ", "अगर ", "यदि ", "क्या ", "क्यों ", "कैसे ", "किस ", "कौन ", "जहाँ ", "जितना ")
    clause_or_verb_markers = (
        ",", "|", "—", "क्या है", "क्यों है", "क्यों होता", "कैसे होता", "कैसे काम",
        "जाता है", "होता है", "होती है", "होते हैं", "सकता है", "सकती है",
        "रहा होता", "रही होती", "नहीं बचता", "बचता है", "करता है", "करती है",
        "जो ", "जिसे ", "जिसकी ", "जिसके ", "जिसमें ", "तो उसकी", "तो उसके", "तो यह",
    )
    if lowered.startswith(sentence_starts):
        return True
    if any(marker in lowered for marker in clause_or_verb_markers):
        return True
    words = lowered.split()
    return len(words) > 8 or len(lowered) > 55


def _clean_hindi_noun_tail(phrase: str) -> str:
    """Condense a long Hindi clause into a short grammatical subject phrase without dangling verbs/postpositions."""
    stripped = re.sub(r"^(?:जब|अगर|यदि|क्या आप जानते हैं कि|आखिर क्यों|आखिर कैसे|आखिर क्या)\s+", "", phrase).strip()
    stripped = re.split(r"(?:,\s*(?:तो|लेकिन|पर|मगर)|क्या है|क्यों होता|कैसे होता|जो\s+)", stripped, maxsplit=1)[0].strip()
    stop_tails = {"में", "को", "के", "का", "की", "से", "पर", "ने", "और", "या", "वह", "यह", "है", "हैं", "था", "थी", "थे", "हो", "रहा", "रही", "रहे", "होता", "होती", "बचता", "जो"}
    words = stripped.split()[:6]
    while words and words[-1] in stop_tails:
        words.pop()
    candidate = " ".join(words).strip()
    if len(candidate) >= 6 and len(candidate) <= 48 and not _is_interrogative_or_sentence_hindi(candidate):
        return candidate
    return ""


def extract_hindi_subject(topic: str) -> str:
    """Extract or map a topic to a natural, dignified Hindi subject phrase (शुद्ध देवनागरी).
    Guarantees zero raw English text or ungrammatical question sentences are injected into narration/titles.
    """
    if not topic:
        return "इस अद्भुत और अनसुलझे रहस्य"

    clean = topic.strip()
    t_lower = topic.lower()

    def _map_bilingual_domain(text_low: str) -> Optional[str]:
        if any(k in text_low for k in ("झूठ", "पॉलीग्राफ", "एफबीआई", "मांसपेश", "नाक", "सूक्ष्म कंपन", "fbi", "lie", "lying", "polygraph", "deception", "micro-expression", "interrogation")):
            return "चेहरे के सूक्ष्म संकेतों और झूठ पकड़ने के इस विज्ञान"
        if any(k in text_low for k in ("stupa", "brick", "mandir", "temple", "kailasa", "pillar", "ancient engineering", "pyramid", "architecture", "monolith", "stone", "lepakshi", "ellora", "derinkuyu", "gobekli", "dwarka", "metallurgy", "iron pillar", "मंदिर", "स्तूप", "पिरामिड", "मिस्र", "इतिहास", "प्राचीन", "किला")):
            return "प्राचीन निर्माण कला और इतिहास के इस अद्भुत रहस्य"
        if any(k in text_low for k in ("jellyfish", "falcon", "cheetah", "animal", "bird", "creature", "predator", "squid", "shrimp", "venom", "frog", "tiger", "cheetah", "badger", "crocodile", "axolotl", "tardigrade", "eel", "octopus", "जानवर", "पक्षी", "बाज़", "शेर", "सांप", "जीव", "चीता", "चीते")):
            return "प्रकृति और अनोखे जीवों के इस चौंकाने वाले जैविक चमत्कार"
        if any(k in text_low for k in ("space", "galaxy", "black hole", "cosmic", "universe", "planet", "star", "radiation", "nebula", "vacuum", "void", "stargate", "area 51", "starfish prime", "supernova", "exoplanet", "अंतरिक्ष", "ब्रह्मांड", "ब्लैक होल", "तारा", "ग्रह", "चांद", "सूर्य")):
            return "अंतरिक्ष और ब्रह्मांड के इस अनसुलझे रहस्य"
        if any(k in text_low for k in ("ocean", "sea", "trench", "mariana", "abyss", "underwater", "deep earth", "brine pool", "point nemo", "समुद्र", "महासागर", "सागर")):
            return "गहरे समुद्र और महासागर के इस रहस्यमयी रहस्य"
        if any(k in text_low for k in ("gita", "krishna", "arjuna", "karma", "upanishad", "chanakya", "scripture", "sanatan", "vedic", "गीता", "कृष्ण", "अर्जुन", "वेद", "शास्त्र", "महाभारत")):
            return "श्रीमद्भगवद्गीता और वेदों की इस दिव्य और अनमोल सीख"
        if any(k in text_low for k in ("psychology", "behavior", "body language", "habit", "personality", "emotion", "stress", "मनोविज्ञान", "बॉडी लैंग्वेज", "व्यवहार", "पलक", "आदत", "डर", "गुस्सा")):
            return "मानव मनोविज्ञान और व्यवहार के इस अनोखे रहस्य"
        if any(k in text_low for k in ("brain", "mind", "aging", "foot-first", "human", "sleep", "dream", "memory", "subconscious", "दिमाग", "मस्तिष्क", "नींद", "सपना", "इंसान", "मानव")):
            return "मानव शरीर और मस्तिष्क के इस हैरतअंगेज विज्ञान"
        if any(k in text_low for k in ("quantum", "matrix", "simulation", "time", "physics", "paradox", "boltzmann", "zeno", "speed of light", "क्वांटम", "समय")):
            return "समय और क्वांटम भौतिकी के इस हैरान कर देने वाले रहस्य"
        if any(k in text_low for k in ("history", "lost library", "alexandria", "ancient", "war", "emperor", "civilization", "सभ्यता", "युद्ध")):
            return "प्राचीन इतिहास और सभ्यताओं के इस अनसुलझे रहस्य"
        return None

    # If the topic already contains substantial Devanagari, keep short noun phrases intact,
    # while condensing full Hindi questions/sentences into grammatical subjects.
    devanagari_chars = [c for c in clean if "\u0900" <= c <= "\u097f"]
    if len(devanagari_chars) >= 4:
        clean = re.sub(r"[#!\?:].*$", "", clean).strip()
        clean = re.sub(r"\([A-Za-z0-9\s,\-_]+\)", "", clean)  # remove (Immortal Jellyfish) etc.
        clean = re.sub(r"[A-Za-z0-9]+", "", clean).strip()
        clean = re.sub(r"\s+", " ", clean).strip()
        if len(clean) >= 4 and not _is_interrogative_or_sentence_hindi(clean):
            return clean
        mapped_hi = _map_bilingual_domain(t_lower)
        if mapped_hi:
            return mapped_hi
        condensed = _clean_hindi_noun_tail(clean)
        if condensed:
            return condensed

    return _map_bilingual_domain(t_lower) or "इस अद्भुत और अनसुलझे रहस्य"


def get_subject_outro_text(topic: str, language: str = "en", is_short: bool = True, target_duration: int = 55) -> str:
    """Return a natural, subject-tailored Outro CTA.
    For Shorts under 30s, returns empty string (no spoken audio CTA, only visual VFX overlay).
    For Shorts 30s+, returns clean, dignified CTA without dramatic sensationalism.
    """
    if is_short and target_duration < 30:
        return ""

    is_hindi = language.lower() in ("hi", "hindi")
    is_spiritual = is_gita_granth_motivation_topic(topic)

    if is_short:
        if is_spiritual:
            return "ऐसे ही दिव्य ज्ञान के लिए अभी फॉलो और सब्सक्राइब करें!" if is_hindi else "Follow and subscribe for more timeless wisdom!"
        return "ऐसे ही अद्भुत ज्ञान और रहस्यों के लिए अभी फॉलो और सब्सक्राइब करें!" if is_hindi else "Follow and subscribe for more fascinating knowledge and mysteries!"

    # Longform / Documentary (is_short=False)
    if is_spiritual:
        return "ऐसे ही श्रीमद्भगवद्गीता और सनातन ज्ञान के लिए चैनल को अभी सब्सक्राइब करें!" if is_hindi else "For more wisdom from ancient scriptures, please subscribe to our channel!"
    return "ऐसे ही अद्भुत ज्ञान और अनसुलझे रहस्यों के लिए चैनल को सब्सक्राइब करें!" if is_hindi else "For more fascinating knowledge and mysteries, make sure to subscribe to our channel!"


def generate_polarizing_debate_comment(topic: str, language: str = "en") -> str:
    """Generate high-velocity, low-friction binary debate question (Type 1 or Type 2) to trigger algorithm comments."""
    t_lower = topic.lower()
    is_hindi = language.lower() in ("hi", "hindi")

    if any(k in t_lower for k in ("space", "antariksh", "galaxy", "black hole", "cosmic", "universe", "planet", "alien", "ufo")):
        if is_hindi:
            return "💥 सच क्या है? Type 1 अगर आप मानते हैं कि ब्रह्मांड में एलियंस मौजूद हैं, Type 2 अगर हम पूरे ब्रह्मांड में बिल्कुल अकेले हैं! अपनी राय नीचे कमेंट करें! 👇👽"
        else:
            return "💥 What do you believe? Type 1 if you think alien life definitely exists in the universe, Type 2 if humans are completely alone! Drop your answer below! 👇👽"

    elif is_gita_granth_motivation_topic(topic):
        if is_hindi:
            return "🚩 गीता का शाश्वत संदेश! Type 1 अगर आप मानते हैं कि कर्म ही सब कुछ तय करता है, Type 2 अगर भाग्य बड़ा है! कमेंट में 'जय श्री कृष्ण' लिखकर अपनी राय बताएं! 👇"
        else:
            return "🚩 Eternal Wisdom! Type 1 if you believe Karma determines destiny, Type 2 if Fate is predetermined! Comment your thoughts below! 👇"

    elif any(k in t_lower for k in ("bharat", "temple", "mandir", "ancient india", "vedic", "kailasa", "dwarka", "history", "itihas", "archaeology", "pyramid")):
        if is_hindi:
            return "🏛️ असली सच्चाई क्या है? Type 1 अगर आपको लगता है हमारे पूर्वजों के पास कोई एडवांस गुप्त तकनीक थी, Type 2 अगर यह सिर्फ साधारण छेनी-हथौड़े से बना था! नीचे बताएं! 👇⚡"
        else:
            return "🏛️ What's the real truth? Type 1 if you believe ancient civilizations had lost advanced technology, Type 2 if it was built strictly with primitive tools! Let's debate below! 👇⚡"

    elif any(k in t_lower for k in ("matrix", "simulation", "mandela", "time slip", "dimension")):
        if is_hindi:
            return "🤖 सिमुलेशन या हकीकत? Type 1 अगर आपको लगता है कि हम किसी कंप्यूटर सिमुलेशन में जी रहे हैं, Type 2 अगर यह दुनिया 100% असली है! नीचे कमेंट करें! 👇💻"
        else:
            return "🤖 Simulation or Reality? Type 1 if you think we're living inside a computer simulation, Type 2 if reality is 100% genuine! Drop your vote below! 👇💻"

    elif any(k in t_lower for k in ("ocean", "sea", "trench", "samundar", "marianas")):
        if is_hindi:
            return "🌊 समंदर का रहस्य! Type 1 अगर समंदर की गहराइयों में आज भी विशालकाय अज्ञात जीव छिपे हैं, Type 2 अगर ऐसा कुछ नहीं है! अपनी राय दें! 👇🦈"
        else:
            return "🌊 Deep Ocean Secret! Type 1 if you believe giant undiscovered creatures lurk in the ocean trenches, Type 2 if science already knows everything! Vote below! 👇🦈"

    dark_truth_keywords = (
        "dark mindset", "dark psychology", "stoic", "betrayal", "loyalty", "silence",
        "fake friend", "fake people", "narcissist", "manipulat", "self-respect", "respect",
        "lonely", "loneliness", "alone", "discipline", "trust", "overthink", "pain",
        "heartbreak", "toxic", "ego", "self-worth", "worth", "regret", "revenge",
        "boundaries", "detach", "emotional", "attachment", "broken", "ignore", "used",
        "outgrow", "silent", "mindset", "truth", "cold",
    )
    if any(k in t_lower for k in dark_truth_keywords):
        if is_hindi:
            return "💔 सच बताओ—क्या आपने कभी किसी गलत इंसान के लिए अपनी शांति खोई है? 'हाँ' या 'ना' लिखकर बताएं! 👇"
        variants = (
            "💔 Be honest—did you stay too long because you loved their potential, or because you ignored the red flags? Drop 'ME' if silence taught you this. 👇",
            "🖤 Silence isn't weakness—it's the moment you finally see who was only using you. Type '1' if you cut ties quietly, '2' if you confront them. 👇",
            "⚡ Who was the first person that crossed your mind in the opening 3 seconds? Drop '100%' if this hit straight in the chest. 👇",
            "🩸 Most people don't regret being loyal—they only regret who they gave that loyalty to. Agree or disagree? Tell your story below 👇",
        )
        idx = sum(ord(ch) for ch in (topic or "dark")) % len(variants)
        return variants[idx]

    elif any(k in t_lower for k in ("psychology", "brain", "mind", "dimag", "human behavior", "subconscious")):
        if is_hindi:
            return "🧠 दिमाग का खेल! Type 1 अगर आपने यह साइकोलॉजिकल स्थिति कभी अपनी जिंदगी में महसूस की है, Type 2 अगर कभी नहीं! नीचे बताएं! 👇"
        else:
            return "🧠 Be honest—have you caught yourself ignoring this exact pattern? Type '1' if YES, '2' if NEVER! 👇"

    else:
        if is_hindi:
            return "🔥 आपकी क्या राय है? Type 1 अगर आप इससे 100% सहमत हैं, Type 2 अगर आप असहमत हैं! नीचे कमेंट में अपनी राय बताएं! 👇"
        else:
            return "🔥 Honest question—what would YOU actually do if you were in that exact spot? Drop '1' or '2' and tell me why below! 👇"


def _is_outro_cta_sentence(sentence: str) -> bool:
    """Detect whether a sentence is a subscribe/follow/channel outro CTA."""
    low = (sentence or "").strip().lower()
    if not low:
        return False
    cta_markers = (
        "सब्सक्राइब", "subscribe", "फॉलो करें", "फ़ॉलो करें", "फॉलो और सब्सक्राइब",
        "फ़ॉलो और सब्सक्राइब", "follow us", "follow our", "hit follow", "hit subscribe",
        "चैनल से जुड़े", "जुड़े रहें", "पेज को फॉलो", "चैनल को लाइक", "वीडियो को लाइक",
        "यदि आप भी प्रकृति", "यदि आप भी ऐसे", "अगर आप भी उन 1%", "आने वाला कोई भी नया वीडियो",
        "कोई भी नया वीडियो आपसे", "मिस न करें", "miss part 2", "stay tuned",
        "ऐसे ही अद्भुत", "ऐसे ही अनोखे", "ऐसे ही दिव्य", "ऐसे ही रहस्यों के लिए", "ऐसे ही ज्ञान के लिए",
        "ऐसे ही रोचक", "ताकि आने वाला",
    )
    return any(m in low for m in cta_markers)


def _split_sentences_preserve_punct(text: str) -> List[str]:
    """Split Hindi/English narration into complete sentences while keeping ending punctuation."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return []
    parts = re.split(r"(?<=[।.!?])\s+", clean)
    return [p.strip() for p in parts if p.strip()]


def ensure_subject_outro_cta(
    script: ShortScript, topic: str, language: str, is_short: bool = True, target_duration: int = 55
) -> ShortScript:
    """Ensure that the final scene ends cleanly with AT MOST ONE concise outro CTA (never duplicated across final 2 scenes).
    Under 30s videos have ZERO spoken audio CTA (visual badge overlay only).
    """
    if not script or not script.scenes:
        return script

    outro_text = get_subject_outro_text(topic, language, is_short=is_short, target_duration=target_duration)

    # 1. Strip premature outro/CTA sentences from the penultimate scene (Scene N-1) so ending never has 2 outro hooks!
    if len(script.scenes) >= 2:
        penult = script.scenes[-2]
        penult_sents = _split_sentences_preserve_punct(penult.narration)
        kept_penult = [s for s in penult_sents if not _is_outro_cta_sentence(s)]
        if len(kept_penult) < len(penult_sents):
            if kept_penult:
                penult.narration = " ".join(kept_penult).strip()
            elif len(script.scenes) > 2:
                script.scenes.pop(-2)
                for idx, sc in enumerate(script.scenes, start=1):
                    sc.scene_number = idx

    last_scene = script.scenes[-1]
    last_text = last_scene.narration.strip()

    if is_short and target_duration < 30:
        # Strictly NO spoken audio CTA for shorts under 30s. Visual badge only.
        last_sents = _split_sentences_preserve_punct(last_text)
        kept_last = [s for s in last_sents if not _is_outro_cta_sentence(s)]
        cleaned = " ".join(kept_last).strip()
        cleaned = re.sub(
            r"[\s,]*(और\s+)?(अभी\s+)?(सब्सक्राइब\s*करें|चैनल\s+को\s+सब्सक्राइब|subscribe(\s+to\s+(the\s+)?channel)?|follow\s+us|पेज\s+को\s+फॉलो)[^.!?\n]*[.!?]?",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        cleaned = re.sub(r"[\s,]+(और\s+अभी|और|and\s+now|and)\s*$", "", cleaned).strip()
        if cleaned and not cleaned.endswith((".", "!", "?", "।")):
            cleaned += "।" if language.lower() in ("hi", "hindi") else "."
        last_scene.narration = cleaned
        script.call_to_action = ""
    else:
        last_sents = _split_sentences_preserve_punct(last_text)
        cta_sents = [s for s in last_sents if _is_outro_cta_sentence(s)]
        non_cta_sents = [s for s in last_sents if not _is_outro_cta_sentence(s)]

        if cta_sents:
            # Keep exactly ONE clean CTA (prefer a sentence mentioning subscribe/सब्सक्राइब, else normalize to outro_text)
            strong_cta = next(
                (s for s in cta_sents if "सब्सक्राइब" in s.lower() or "subscribe" in s.lower()),
                None,
            )
            chosen_cta = strong_cta if (strong_cta and len(strong_cta.split()) <= 20 and len(cta_sents) == 1) else outro_text
            combined_parts = non_cta_sents + ([chosen_cta] if chosen_cta else [])
            last_scene.narration = " ".join(combined_parts).strip()
        else:
            sep = "" if (not last_text or last_text.endswith((".", "!", "?", "।"))) else ("।" if language.lower() in ("hi", "hindi") else ".")
            last_scene.narration = f"{last_text}{sep} {outro_text}".strip()
        script.call_to_action = outro_text

    # ALWAYS ensure the final scene has a rich, genre-specific grand cinematic finale visual.
    # It must NEVER have an empty visual_subject or mention 'subscribe'/'bell'/'button'/'like'.
    t_low = topic.lower()
    cur_subj = getattr(last_scene, "visual_subject", "").strip()
    if not cur_subj or any(k in cur_subj.lower() for k in ("subscribe", "bell", "button", "like")):
        if any(k in t_low for k in ("space", "antariksh", "galaxy", "black hole", "cosmic", "universe", "planet")):
            last_scene.visual_subject = "deep space galaxy cosmic finale"
            last_scene.search_keywords = ["deep space galaxy", "outer space cosmos"]
        elif any(k in t_low for k in ("gita", "गीता", "krishna", "कृष्ण", "karma", "कर्म", "chanakya", "bhagwat", "bhagavad")):
            last_scene.visual_subject = "ancient sacred temple divine sunset grand finale"
            last_scene.search_keywords = ["ancient sacred temple", "hindu temple sunset"]
        elif any(k in t_low for k in ("bharat", "temple", "mandir", "ancient", "prachin", "vedic", "kailasa", "history", "itihas", "vastu", "wootz", "steel", "sword", "pillar", "metallurgy")):
            last_scene.visual_subject = "ancient Indian stone temple sunset grand finale"
            last_scene.search_keywords = ["ancient indian temple", "stone temple sunset"]
        elif any(k in t_low for k in ("ocean", "samundar", "sea", "trench", "underwater")):
            last_scene.visual_subject = "deep ocean underwater abyss finale"
            last_scene.search_keywords = ["deep ocean trench", "mysterious underwater abyss"]
        elif any(k in t_low for k in ("brain", "dimag", "psychology", "mind")):
            last_scene.visual_subject = "human brain neural networks glowing finale"
            last_scene.search_keywords = ["glowing brain neural network", "human brain neurons"]
        else:
            last_scene.visual_subject = "cinematic dramatic atmosphere finale"
            last_scene.search_keywords = ["cinematic dramatic atmosphere", "dark moody cinematic"]

    cur_desc = getattr(last_scene, "visual_description", "").strip()
    if not cur_desc or any(k in cur_desc.lower() for k in ("subscribe", "bell", "button", "like")):
        last_scene.visual_description = f"Grand cinematic finale of {last_scene.visual_subject} with dramatic atmospheric lighting"

    script.narration = " ".join(s.narration.strip() for s in script.scenes if s.narration.strip())
    script.call_to_action = outro_text

    # Ensure polarizing debate pinned comment is set
    cur_comment = getattr(script, "pinned_comment", "") or ""
    if not cur_comment or "What would you do" in cur_comment:
        script.pinned_comment = generate_polarizing_debate_comment(topic, language)

    return script


class ScriptGenerator:
    """Handles script generation using Gemini or built-in fallback presets."""

    def __init__(self, api_key: Optional[str] = None):
        cfg = get_config()
        self.api_key = api_key or cfg.gemini_api_key or os.getenv("GEMINI_API_KEY")
        self.client = None
        if self.api_key:
            try:
                self.client = genai.Client(
                    api_key=self.api_key,
                    http_options=types.HttpOptions(timeout=45000),
                )
            except Exception as e:
                print_warning(f"Could not initialize Gemini client: {e}")

    def _generate_spiritual_fallback(
        self, topic: str, target_duration: int = 45, language: str = "hi"
    ) -> ShortScript:
        """Generate structured spiritual scenes when the remote script model is unavailable."""
        is_hindi = language.lower() in ("hi", "hindi")
        is_gita = is_bhagavad_gita_topic(topic)
        if is_hindi:
            if is_gita:
                lines = [
                    "क्या परिणाम की चिंता आपको आज अपना अगला सही कदम उठाने से रोक रही है?",
                    "गीता की निष्काम कर्म की सीख कहती है, कर्तव्य पूरी निष्ठा से निभाइए, पर हर परिणाम आपके नियंत्रण में नहीं होता।",
                    "असफलता आपकी पहचान नहीं होती; वह बताती है कि अगली कोशिश में क्या सीखना और बदलना बाकी है।",
                    "दूसरों की यात्रा से अपनी तुलना छोड़िए, अपने अभ्यास पर लौटिए और छोटे काम धैर्य से पूरे कीजिए।",
                    "जब मन भटके, अगला सही काम चुनिए, पूरी मेहनत कीजिए और मिले परिणाम से सीखकर आगे बढ़िए।",
                    "ऐसी गीता-प्रेरित जीवनोपयोगी सीखों के लिए वीडियो को लाइक करें, चैनल सब्सक्राइब करें और अपना समर्थन दें।",
                ]
            else:
                lines = [
                    "क्या परिणाम की चिंता आपको आज अपना पहला सही कदम उठाने से रोक रही है, जबकि बदलाव की शुरुआत यहीं से होती है?",
                    "प्राचीन भारतीय ग्रंथ प्रयास, विवेक और जिम्मेदारी पर ध्यान देने की सीख देते हैं; हर परिणाम हमारे नियंत्रण में नहीं।",
                    "असफलता आपकी पहचान नहीं होती; वह अगली कोशिश में क्या सीखना और बदलना है, यह दिखाती है।",
                    "दूसरों की यात्रा से अपनी तुलना रोकिए, अपने अभ्यास पर लौटिए और छोटे काम रोज़ धैर्य से पूरे कीजिए।",
                    "जब मन भटके, अगला सही काम चुनिए, पूरी मेहनत कीजिए और परिणाम से सीखकर आगे बढ़िए।",
                    "ऐसी ग्रंथ-प्रेरित जीवनोपयोगी सीखों के लिए वीडियो को लाइक करें, चैनल सब्सक्राइब करें और अपना समर्थन दें।",
                ]
        else:
            if is_gita:
                lines = [
                    "Are you so worried about results that you keep delaying the next right step you can take today?",
                    "The Bhagavad Gita's teaching of selfless action asks us to work sincerely without claiming every result is under our control.",
                    "Failure is not your identity; it shows what you can learn, adjust, and improve next time.",
                    "Stop comparing your path with others, and return to practice, patience, and steady effort.",
                    "When your mind wanders, choose the next right action, finish it carefully, and learn from the outcome.",
                    "For practical Bhagavad Gita wisdom, like this video, subscribe, and support our work.",
                ]
            else:
                lines = [
                    "Are you so worried about the outcome that you keep delaying the next right step you could take today?",
                    "Ancient Indian wisdom invites us to focus on effort, discernment, and responsibility without pretending we control every result.",
                    "Failure is not your identity; it is feedback showing what you can learn, adjust, and do better next time.",
                    "Stop comparing your path with everyone else's, and return your attention to practice, patience, and steady effort.",
                    "When your mind wanders, choose the next right action, complete it carefully, and learn from what follows.",
                    "For practical ancient-scripture wisdom, like this video, subscribe, and support our work.",
                ]

        gita_scenes = [
            ("lord krishna kurukshetra chariot", "Respectful traditional depiction of Krishna guiding Arjuna on the Kurukshetra chariot at sunrise."),
            ("arjuna listening to krishna", "Arjuna listens thoughtfully to Krishna, with historically inspired Indian attire and a quiet battlefield atmosphere."),
            ("ancient palm leaf manuscript", "An ancient Indian manuscript beside a warm oil lamp, realistic handmade texture and decorative non-legible Indic calligraphy."),
            ("meditating person sunrise", "A person reflecting peacefully at sunrise in a historically grounded Indian ashram courtyard."),
            ("person walking sunrise path", "A person taking a steady step along a sunlit Indian landscape, natural light and realistic textures."),
            ("krishna chariot golden dawn", "A dignified Kurukshetra chariot silhouette at golden dawn, a calm spiritual closing scene."),
        ]
        granth_scenes = [
            ("ancient Indian manuscript", "An ancient palm-leaf manuscript with decorative non-legible Indic calligraphy, realistic handmade texture and warm oil-lamp light."),
            ("wise teacher gurukul", "An Indian teacher speaking to attentive students in a historically inspired gurukul courtyard."),
            ("meditating person sunrise", "A person reflecting peacefully at sunrise in a quiet Indian ashram setting."),
            ("scribe writing manuscript", "A traditional Indian scribe writing on a palm-leaf manuscript, close-up of hands and tools."),
            ("person walking sunrise path", "A person taking a steady step on a peaceful Indian landscape."),
            ("manuscript temple sunrise", "A sacred manuscript placed respectfully beside an oil lamp at sunrise."),
        ]
        visual_scenes = gita_scenes if is_gita else granth_scenes
        scenes = [
            ShortScene(
                scene_number=i + 1,
                narration=line,
                visual_subject=visual_scenes[i][0],
                visual_description=visual_scenes[i][1],
                search_keywords=[visual_scenes[i][0]],
            )
            for i, line in enumerate(lines)
        ]
        script = ShortScript(
            title=f"{topic}: A Practical Wisdom Lesson",
            topic=topic,
            hook=lines[0],
            scenes=scenes,
            narration=" ".join(lines),
            call_to_action=lines[-1],
            visual_keywords=[scene.visual_subject for scene in scenes],
            tags=["#Shorts", "#GitaMotivation" if is_gita else "#AncientWisdom", "#LifeLessons"],
            pinned_comment=(
                "गीता की किस सीख को आप अपनी जिंदगी में अपनाना चाहते हैं? कमेंट में बताएं।"
                if is_hindi and is_gita
                else "Which ancient wisdom lesson helps you stay steady when life gets difficult? Share below."
            ),
            estimated_duration_sec=min(max(target_duration, 35), 48),
        )
        return ensure_subject_outro_cta(script, topic, language, is_short=(target_duration < 90), target_duration=target_duration)

    def generate_short_script(
        self, topic: str, target_duration: int = 50, language: str = "en", niche_hint: Optional[str] = None
    ) -> ShortScript:
        """Generate a viral YouTube Short script for the given topic in English or Hindi."""
        is_hindi = language.lower() in ("hi", "hindi")
        from autotube.scripting.prompts import (
            DARK_MINDSET_SHORTS_PROMPT,
            ENGLISH_GITA_MOTIVATION_PROMPT,
            HINDI_GITA_MOTIVATION_PROMPT,
            HINDI_SHORTS_SYSTEM_PROMPT,
            SHORTS_SYSTEM_PROMPT,
        )

        is_dark_mindset = (not is_hindi) and (
            str(niche_hint or "").lower() in ("dark_mindset", "dark_psychology")
            or any(
                k in f"{topic} {niche_hint or ''}".lower()
                for k in (
                    "dark mindset", "dark psychology", "joker", "stoic", "sigma",
                    "self-respect", "self respect", "silence", "frame control",
                    "scarcity effect", "guilt-trip", "boundaries", "cold truth",
                    "angry", "anger", "reacting", "answering too fast", "fake respect",
                )
            )
        )
        is_gita_spiritual = is_gita_granth_motivation_topic(topic)
        if not self.client:
            print_warning(
                "No GEMINI_API_KEY found or client unavailable. Using topic-aware built-in template."
            )
            if is_gita_spiritual and target_duration < 90:
                return self._generate_spiritual_fallback(topic, target_duration, language)
            return self._generate_fallback_short(topic, target_duration, language=language)

        if is_dark_mindset and target_duration < 90:
            sys_prompt = DARK_MINDSET_SHORTS_PROMPT
            target_duration = min(target_duration, 36)
        elif is_gita_spiritual and target_duration < 90:
            sys_prompt = HINDI_GITA_MOTIVATION_PROMPT if is_hindi else ENGLISH_GITA_MOTIVATION_PROMPT
        elif is_gita_spiritual and target_duration >= 90:
            # The spiritual Shorts prompt has a hard 50-second limit. Do not reuse
            # it for documentary-length requests.
            sys_prompt = LONGFORM_SYSTEM_PROMPT
        elif is_hindi:
            sys_prompt = HINDI_SHORTS_SYSTEM_PROMPT
        else:
            sys_prompt = SHORTS_SYSTEM_PROMPT

        lang_note = "in authentic Devanagari Hindi script (शुद्ध हिंदी देवनागरी लिपि में बोले जाने वाले वाक्य, NO Roman Hinglish) with English visual search keywords" if is_hindi else "in English"

        if target_duration >= 90:
            min_words = int(target_duration * 1.9)
            max_words = int(target_duration * 2.3)
            scene_guide = "8 to 14 sequential documentary scenes in 'scenes'"
            dur_label = f"{target_duration} seconds (Full In-Depth Documentary)"
            scene_words_guide = "18 to 28 words"
        else:
            # Dynamic high-retention Shorts duration (20s, 25s, 30s, 45s, 55s)
            target_duration = max(18, min(target_duration, 58))
            min_words = max(40, int(target_duration * 2.3))
            max_words = max(50, int(target_duration * 2.65))
            num_scenes = max(3, min(int(target_duration / 4.8), 8))
            scene_guide = f"{num_scenes} to {num_scenes + 2} sequential scenes in 'scenes'"
            dur_label = (
                f"{target_duration} seconds (CRITICAL: High-retention Shorts pacing {target_duration}s, "
                f"strictly between {min_words} and {max_words} words, perfectly paced for high-energy voiceover)"
            )
            scene_words_guide = (
                f"{max(8, int(min_words / (num_scenes + 1)))} to {max(12, int(max_words / num_scenes))} words"
                if target_duration < 50
                else "14 to 20 words"
            )

        prompt = f"""Generate a high-retention viral YouTube video script about: '{topic}' {lang_note}.
Target duration: {dur_label}.

MANDATORY STRUCTURAL REQUIREMENTS:
1. Break the entire script into {scene_guide}.
2. For each scene in 'scenes':
   - 'scene_number': 1, 2, 3, 4, 5...
   - 'narration': 1 punchy spoken sentence for this scene ({'in authentic pure Hindi using Devanagari script only (शुद्ध देवनागरी लिपि केवल, absolutely ZERO English words or Roman Hinglish)' if is_hindi else 'in English'}, {scene_words_guide}).
   - 'visual_subject': The exact physical subject on screen in 1-3 simple English words (e.g. 'black hole space', 'earth from space', 'pyramid egypt', 'deep ocean storm', 'glowing brain'). MUST directly match the spoken words!
   - 'visual_description': Vivid description in English of the visual scene.
   - 'search_keywords': 2-3 clean, simple English search words (e.g. ['black hole', 'space galaxy']).
3. TOTAL SPOKEN WORDS across all scenes MUST be strictly between {min_words} and {max_words} words (hard ceiling {max_words} words). NEVER exceed {max_words} words as YouTube Shorts feed disqualifies any vertical video 60 seconds or above!
4. Set the top-level 'narration' field to the combined text of all scene narrations.
5. {"Emotional Dark-Truth & Comment-Trigger Mandate: STRICTLY DO NOT write any 'subscribe', 'follow', or 'like' begging in the spoken narration! End Scene Last with a devastating gut-punch reflection + a crisp 4-8 word viewer confession/mirror trigger (e.g. 'Be honest—who came to mind first?' or 'Drop 100% if you learned this alone.')." if is_dark_mindset else ("Under-30s Short Mandate: DO NOT write any spoken subscribe/follow CTA in the narration audio! End the story naturally with a high-impact climax." if target_duration < 30 else "Strict Single-Outro Rule: NEVER put subscribe/follow/channel-join lines ('यदि आप भी...', 'चैनल से जुड़े रहें', 'ऐसे ही...') in the second-to-last scene! Keep story facts through Scene N-1, and put AT MOST ONE concise 4-8 word CTA in the final scene (e.g. 'ऐसे ही अद्भुत रहस्यों के लिए अभी फॉलो और सब्सक्राइब करें!' / 'Follow and subscribe for more fascinating mysteries!').")}
6. Seamless infinite loop: the final line flows effortlessly right back into the opening Scene 1 hook.
7. STRICT ANTI-REPETITION & NAMED ENTITY MANDATE: Do NOT use stock opening cliches ('Did you know', 'Imagine if', 'Here are 3 things'). {"Hit immediately with second-person 'you' emotional truth and raw human vulnerability—so personal it hits straight in the chest." if is_dark_mindset else "You MUST explicitly name the exact real animal, species, person, monument, or scientific entity in Scene 1 or Scene 2 (NEVER hide behind vague phrases like 'एक अनोखा जीव', 'यह रहस्यमयी प्राणी', 'this mysterious creature') and include concrete verifiable facts/numbers!"}"""

        for model_name in CANDIDATE_MODELS:
            try:
                print_info(f"Generating AI Short script ({'Hindi' if is_hindi else 'English'}) using [{model_name}]...")
                response = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=sys_prompt,
                        response_mime_type="application/json",
                        response_schema=ShortScript,
                        temperature=0.75,
                    ),
                )
                data = _parse_model_json(response.text)
                script = ShortScript(**data)
                # Ensure spoken outro CTA matches subject (skip for short Dark Mindset punchlines)
                if not is_dark_mindset:
                    script = ensure_subject_outro_cta(script, topic, language, is_short=(target_duration < 90), target_duration=target_duration)
                if is_hindi and script.scenes:
                    import re
                    has_foreign_script = any(
                        re.search(r'[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\u0980-\u09FF]', s.narration)
                        for s in script.scenes
                    )
                    has_english_words = any(
                        len(re.findall(r'[a-zA-Z]{3,}', s.narration)) >= 3
                        for s in script.scenes
                    )
                    if has_foreign_script or has_english_words:
                        print_warning("Foreign script or English words detected in Hindi scene narration. Sanitizing to pure Devanagari...")
                        try:
                            clean_resp = self.client.models.generate_content(
                                model=model_name,
                                contents=f"Convert the following narration sentences into 100% pure Devanagari Hindi (शुद्ध देवनागरी लिपि केवल). Translate all English words into natural pure Hindi. Return ONLY a JSON list of strings, one string per scene: {[s.narration for s in script.scenes]}",
                                config=types.GenerateContentConfig(response_mime_type="application/json"),
                            )
                            cleaned_list = json.loads(clean_resp.text)
                            if isinstance(cleaned_list, list) and len(cleaned_list) == len(script.scenes):
                                for s_idx, clean_text in enumerate(cleaned_list):
                                    script.scenes[s_idx].narration = str(clean_text).strip()
                        except Exception as clean_err:
                            print_warning(f"Could not sanitize narration to pure Devanagari: {clean_err}")

                if script.scenes:
                    script.narration = " ".join(s.narration.strip() for s in script.scenes if s.narration.strip())
                from autotube.scripting.script_quality_gate import ScriptQualityGate
                script, qa_report = ScriptQualityGate().verify_and_heal_short_script(
                    script,
                    topic=topic,
                    language=language,
                    is_short=(target_duration < 90),
                    is_dark_mindset=is_dark_mindset,
                    target_duration=target_duration,
                    niche=niche_hint or "",
                    client=self.client,
                    use_ai_critic=False,
                )
                self.last_quality_report = qa_report
                print_success(f"AI Script verified & ready with {model_name} (QA: {qa_report['score']}/100)!")
                return script
            except Exception as e:
                print_warning(f"Model {model_name} attempt: {e}")
                continue

        print_error("All Gemini models busy or failed. Falling back to template.")
        if is_gita_spiritual and target_duration < 90:
            return self._generate_spiritual_fallback(topic, target_duration, language)
        return self._generate_fallback_short(topic, target_duration, language=language)

    def generate_cartoon_script(
        self, topic: str, target_duration: int = 45
    ) -> ShortScript:
        """Generate a viral, funny, or heartwarming 3D animated cartoon short script."""
        from autotube.scripting.prompts import CARTOON_SYSTEM_PROMPT

        if not self.client:
            return self._generate_fallback_short(topic, target_duration)

        prompt = f"""Generate a hilarious, heartwarming, or surprising 3D Pixar/Disney style animated cartoon short about: '{topic}'.
Target duration: {target_duration} seconds.
Rules:
1. Quirky, funny hook in the first 2 seconds.
2. Expressive characters and dialogue.
3. Funny or clever twist ending.
4. Visual keywords MUST describe cute, expressive 3D Pixar animated characters and scenes.
"""

        for model_name in CANDIDATE_MODELS:
            try:
                print_info(f"Generating Cartoon Script using [{model_name}]...")
                response = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=CARTOON_SYSTEM_PROMPT,
                        response_mime_type="application/json",
                        response_schema=ShortScript,
                        temperature=0.85,
                    ),
                )
                data = _parse_model_json(response.text)
                script = ShortScript(**data)
                if script.scenes:
                    script.narration = " ".join(s.narration.strip() for s in script.scenes if s.narration.strip())
                print_success(f"Cartoon Script generated with {model_name}!")
                return script
            except Exception as e:
                print_warning(f"Model {model_name} attempt: {e}")
                continue

        return self._generate_fallback_short(topic, target_duration)

    def generate_3d_animation_script(
        self, topic: str, target_duration: int = 45, language: str = "hi"
    ) -> ShortScript:
        """Generate a captivating 3D Pixar/Disney style animated story script (Hindi or English)."""
        is_hindi = language.lower() in ("hi", "hindi")
        from autotube.scripting.prompts import CARTOON_SYSTEM_PROMPT, HINDI_3D_ANIMATION_PROMPT

        if not self.client:
            return self._generate_fallback_short(topic, target_duration)

        sys_prompt = HINDI_3D_ANIMATION_PROMPT if is_hindi else CARTOON_SYSTEM_PROMPT
        lang_note = "in touching conversational Hindi (narration) with 4-6 detailed 3D Pixar English visual keywords" if is_hindi else "in English with 3D Pixar visual keywords"

        min_words = 125 if target_duration >= 45 else int(target_duration * 2.5)
        max_words = 145 if target_duration >= 45 else int(target_duration * 2.9)

        prompt = f"""Generate an emotional or entertaining 3D Pixar Disney style animated story about: '{topic}' {lang_note}.
Target duration: {target_duration} seconds (MANDATORY: 45 to 55 seconds).
STRICT LENGTH RULE:
The 'narration' field MUST be between {min_words} and {max_words} words long so that spoken speech comfortably takes 48-55 seconds.
Rules:
1. Emotionally gripping hook in the first 2 seconds.
2. Consistent cute 3D character described across all visual prompts (e.g. skin, clothes, expressions, details).
3. 5 to 6 detailed English visual prompts for 3D CGI rendering (Unreal Engine 5 / Pixar style).
4. Full detailed narration between {min_words} and {max_words} words.
5. High-converting climax cliffhanger CTA in the final 5 seconds."""

        for model_name in CANDIDATE_MODELS:
            try:
                print_info(f"Generating 3D Animation Script ({'Hindi' if is_hindi else 'English'}) using [{model_name}]...")
                response = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=sys_prompt,
                        response_mime_type="application/json",
                        response_schema=ShortScript,
                        temperature=0.8,
                    ),
                )
                data = _parse_model_json(response.text)
                script = ShortScript(**data)
                if script.scenes:
                    script.narration = " ".join(s.narration.strip() for s in script.scenes if s.narration.strip())
                print_success(f"3D Animation Script generated with {model_name}!")
                return script
            except Exception as e:
                print_warning(f"Model {model_name} attempt: {e}")
                continue

        return self._generate_fallback_short(topic, target_duration)

    def generate_alien_script(
        self,
        part: Optional[int] = None,
        language: str = "en",
        target_duration: int = 65,
    ) -> ShortScript:
        """Generate a viral episode for the Alien Interview book series with proof citations."""
        from autotube.scripting.alien_tracker import AlienSeriesTracker
        from autotube.scripting.prompts import ALIEN_INTERVIEW_EN_PROMPT, ALIEN_INTERVIEW_HI_PROMPT

        is_hindi = language.lower() in ("hi", "hindi")
        tracker = AlienSeriesTracker()
        chapter = tracker.get_current_chapter(part_override=part)

        part_num = chapter["part_number"]
        chapter_title = chapter["title_hi"] if is_hindi else chapter["title_en"]
        book_chapter = chapter["book_chapter"]
        core_theme = chapter["core_theme"]
        evidence = chapter["evidence_proof"]
        quote = chapter["key_quote"]

        if not self.client:
            return self._generate_fallback_short(f"Alien Interview Part {part_num} {chapter_title}", target_duration)

        sys_prompt = ALIEN_INTERVIEW_HI_PROMPT if is_hindi else ALIEN_INTERVIEW_EN_PROMPT
        lang_instruction = "in dramatic suspenseful Hindi/Hinglish" if is_hindi else "in gripping investigative English"

        prompt = f"""Write YouTube Short Episode: Part {part_num} of the 'Alien Interview' Book Series ({lang_instruction}).
Format: REAL 1947 INTERROGATION AUDIO TAPE between US Army Nurse Matilda MacElroy ('nurse') and Roswell Alien Airl ('alien').

Source Material:
- Book Chapter: {book_chapter}
- Episode Title: Part {part_num}: {chapter_title}
- Core Topic: {core_theme}
- Documented Evidence / Proof to Cite: {evidence}
- Key Quote from Alien Airl: "{quote}"

CRITICAL REQUIREMENTS:
1. TWO CHARACTERS DIALOGUE (REAL INTERVIEW):
   - Every single scene in 'scenes' MUST specify 'speaker': either 'nurse' or 'alien'!
   - Alternate between Nurse Matilda (asking intense questions into her 1947 microphone / writing in her notebook) and Alien Airl (transmitting eerie, mind-shattering telepathic answers).
   - This must feel like an authentic leaked military interrogation tape session!
2. MANDATORY DURATION: Video MUST be at least 1 minute long (65 to 75 seconds). Scripts shorter than 60 seconds are strictly unacceptable.
3. TOTAL SPOKEN WORDS: The total spoken dialogue across all scenes MUST be between 165 and 195 words (each scene MUST have 16 to 22 spoken words across 9 to 11 scenes). Ensure the total spoken words exceed 160 words so that spoken duration strictly reaches at least 65 seconds.
4. SCENES: Break the Short into 9 to 11 sequential dialogue scenes (each scene 6 to 7 seconds of spoken dialogue).
5. Hook & Evidence: Shock hook in scene 1 (Nurse opening the tape / setting date July 1947), cite documented proof '{evidence}', and explain Airl's quote '{quote}'.
6. Cliffhanger Ending (Last Scene): Tease what will be revealed in Part {part_num + 1} and tell viewers to subscribe right now so they don't miss Part {part_num + 1}!
7. Visual Requirement:
   - When speaker is 'nurse': 'visual_subject' MUST be 'nurse matilda interview' or '1947 military interrogation desk', describing the young US Army nurse in 1940s uniform at the wooden desk with vintage microphone in moody bunker lighting.
   - When speaker is 'alien': 'visual_subject' MUST be 'alien airl close up' or 'grey alien telepathic', describing the hyperrealistic extraterrestrial Airl with deep obsidian almond eyes and faint psychic blue glow.
"""

        for model_name in CANDIDATE_MODELS:
            try:
                print_info(f"Generating Alien Interview Part {part_num} ({'Hindi' if is_hindi else 'English'}) using [{model_name}]...")
                response = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=sys_prompt,
                        response_mime_type="application/json",
                        response_schema=ShortScript,
                        temperature=0.75,
                    ),
                )
                data = _parse_model_json(response.text)
                script = ShortScript(**data)
                if script.scenes:
                    script.narration = " ".join(s.narration.strip() for s in script.scenes if s.narration.strip())
                word_count = len(script.narration.split())
                if word_count < 145:
                    print_warning(f"Model {model_name} generated only {word_count} words. Retrying to guarantee >= 60s...")
                    continue
                print_success(f"Alien Interview Script (Part {part_num}) successfully generated with {model_name} ({word_count} words)!")
                return script
            except Exception as e:
                print_warning(f"Model {model_name} attempt: {e}")
                continue

        return self._generate_fallback_short(f"Alien Interview Part {part_num}", target_duration)

    def generate_long_script(
        self, topic: str, num_scenes: int = 6
    ) -> LongVideoScript:
        """Generate a multi-scene long-form YouTube script."""
        if not self.client:
            print_warning(
                "No GEMINI_API_KEY found or client unavailable. Using smart built-in template."
            )
            return self._generate_fallback_long(topic, num_scenes)

        prompt = f"""Generate a captivating YouTube documentary script about: '{topic}'.
Structure it into exactly {num_scenes} distinct visual scenes.
Provide title, description, tags, and each scene with spoken narration and visual search query."""

        for model_name in CANDIDATE_MODELS:
            try:
                print_info(f"Generating AI Long-form script using [{model_name}]...")
                response = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=LONGFORM_SYSTEM_PROMPT,
                        response_mime_type="application/json",
                        response_schema=LongVideoScript,
                        temperature=0.7,
                    ),
                )
                data = _parse_model_json(response.text)
                print_success(f"Documentary Script generated with {model_name}!")
                return LongVideoScript(**data)
            except Exception as e:
                print_warning(f"Model {model_name} attempt: {e}")
                continue

        print_error("All Gemini models busy or failed. Falling back to template.")
        return self._generate_fallback_long(topic, num_scenes)

    def _generate_fallback_short(
        self, topic: str, target_duration: int, language: str = "en"
    ) -> ShortScript:
        """Smart fallback short script when API key is not yet set - uses topic-specific scenes in target language."""
        from autotube.media.hindi_visual_extractor import extract_english_visual_queries

        clean_topic = topic.strip().capitalize()
        # Extract ASCII-only English tokens first; never leak raw Devanagari into stock search terms
        ascii_words = [
            w for w in re.findall(r"[a-zA-Z]{3,}", topic.lower())
            if w not in {"the", "and", "for", "how", "why", "what", "when", "about", "this", "that", "from", "with"}
        ]
        extracted = extract_english_visual_queries(topic, topic=topic, scene_idx=0)
        en_subject = str(extracted.get("subject") or (" ".join(ascii_words[:3]) if ascii_words else "mysterious phenomenon")).strip()
        en_queries = [q for q in extracted.get("search_queries", []) if q and any("a" <= c.lower() <= "z" for c in q)]
        search_term = " ".join(ascii_words[:3]) if ascii_words else en_subject

        is_hi = str(language).lower().startswith("hi") or any("\u0900" <= c <= "\u097f" for c in topic)
        t_lower = topic.lower()
        if is_hi:
            hi_subj = extract_hindi_subject(topic)
            hook = f"{hi_subj} के बारे में यह चौंकाने वाला सच बहुत कम लोग जानते हैं!"

            is_psych_or_human = any(
                k in t_lower
                for k in (
                    "मनोविज्ञान", "झूठ", "दिमाग", "मस्तिष्क", "बॉडी लैंग्वेज", "पलक", "आँख", "चेहर", "नाक",
                    "मांसपेश", "हावभाव", "एफबीआई", "पॉलीग्राफ", "इंसान", "व्यवहार", "नींद", "आदत", "डर", "गुस्सा",
                    "psychology", "mind", "brain", "lie", "lying", "body language", "micro", "human",
                    "sleep", "habit", "behavior", "fbi", "polygraph", "deception", "interrogation",
                )
            )
            is_lie_detection = any(
                k in t_lower
                for k in (
                    "झूठ", "पॉलीग्राफ", "एफबीआई", "fbi", "lie", "lying", "polygraph",
                    "deception", "interrogation", "micro-expression", "मांसपेश", "नाक",
                )
            )
            is_ocean = (not is_psych_or_human) and any(
                k in t_lower
                for k in (
                    "ocean", "sea", "trench", "mariana", "abyss", "point nemo", "brine pool",
                    "समुद्र", "महासागर", "सागर", "मारियाना", "पॉइंट नीमो", "खारे पानी की झील", "जलडमरूमध्य",
                )
            )
            is_animal = (not is_psych_or_human) and any(
                k in t_lower
                for k in (
                    "animal", "falcon", "cheetah", "jellyfish", "shrimp", "badger", "octopus", "eel", "shark", "predator", "wildlife",
                    "जानवर", "पक्षी", "जीव", "जेलीफ़िश", "जेलीफिश", "बाज़", "बाज", "झींगा", "हनी बैजर", "शार्क", "ऑक्टोपस", "ईल", "बीटल",
                    "चीता", "चीते", "शेर", "बाघ", "तेंदुआ", "मगरमच्छ", "कोबरा", "सांप", "शिकारी", "एक्सोलोटल", "टार्डिग्रेड",
                )
            )
            is_ai_tech = (not is_psych_or_human) and any(
                k in t_lower
                for k in (
                    "artificial intelligence", "ai ", "robot", "neuralink", "quantum computing", "dna data", "chip",
                    "एआई", "कृत्रिम बुद्धिमत्ता", "रोबोट", "क्वांटम कंप्यूटिंग", "इंटरनेट", "प्रोसेसर", "ब्रेन-कंप्यूटर", "चिप",
                )
            )
            is_quantum = (not is_psych_or_human) and (not is_ai_tech) and any(
                k in t_lower
                for k in (
                    "quantum", "time dilation", "double slit", "boltzmann", "vacuum decay", "simulation",
                    "क्वांटम", "टाइम डाइलेशन", "डबल स्लिट", "सिमुलेशन", "टॉरेड", "मंडेला इफ़ेक्ट", "डेजा वू",
                )
            )
            is_space = any(k in t_lower for k in ("space", "black hole", "galaxy", "अंतरिक्ष", "ब्रह्मांड", "ब्लैक होल", "तारा", "ग्रह", "चांद", "सूर्य"))
            is_history = (not is_psych_or_human) and (not is_ocean) and (not is_animal) and (not is_ai_tech) and (not is_quantum) and any(
                k in t_lower for k in ("history", "ancient", "temple", "stupa", "इतिहास", "प्राचीन", "मंदिर", "स्तूप", "सभ्यता", "किला")
            )

            if is_lie_detection:
                hi_lines = [
                    f"क्या आप जानते हैं कि {hi_subj} का सच चेहरा पहले दिखा देता है?",
                    "झूठ बोलते समय एक सेकंड के पांचवें हिस्से में सूक्ष्म भाव उभरता है।",
                    "तनाव बढ़ने से नाक और आंखों के आसपास रक्त प्रवाह अचानक तेज होता है।",
                    "इसी छिपे खिंचाव से इंसान अनजाने में अपनी नाक या गर्दन छूने लगता है।",
                    "आवाज की हल्की कंपन और पलकों के झपकने की रफ्तार तुरंत बदल जाती है।",
                    "अनुभवी जांच अधिकारी शब्दों से पहले आंखों की पुतलियों और हाव-भाव पढ़ते हैं।",
                    "दिमाग झूठी कहानी और शरीर के संकेत साथ में नियंत्रित नहीं रख पाता।",
                    "जुबान से झूठ बोलना आसान है, लेकिन चेहरा हमेशा सच दिखा देता है।",
                ]
            elif is_psych_or_human:
                hi_lines = [
                    f"{hi_subj} का यह मनोवैज्ञानिक सच बहुत कम लोग जानते हैं।",
                    "अक्सर हमें लगता है कि हमारे हर फैसले पूरी तरह तार्किक होते हैं।",
                    "लेकिन विज्ञान बताता है कि नब्बे प्रतिशत फैसले अवचेतन मन लेता है।",
                    "तनाव बढ़ने पर दिमाग का प्रीफ्रंटल कॉर्टेक्स धीमा और आदतें हावी होती हैं।",
                    "छोटे हाव-भाव और बोलने की गति भीतर की असली स्थिति दिखा देते हैं।",
                    "शांत दिखने वाले लोगों का दिमाग अंदर से सबसे तेज विश्लेषण करता है।",
                    "अगर आप रोजमर्रा के संकेतों को देखें, तो अनकही बातें समझ आएंगी।",
                    "क्या आपने कभी खुद में यह चौंकाने वाला पैटर्न महसूस किया है?",
                ]
            elif is_ocean:
                hi_lines = [
                    f"{hi_subj} का यह समुद्री रहस्य वैज्ञानिकों को भी हैरान करता है।",
                    "समुद्र की चार हजार मीटर गहरी खाइयों में धूप कभी नहीं पहुंचती।",
                    "यहाँ पानी का भारी दबाव मजबूत पनडुब्बी को भी पिचका सकता है।",
                    "घने अंधेरे में ऐसे जीव रहते हैं जो खुद नीली रोशनी बनाते हैं।",
                    "समुद्री रोबोट कैमरों ने तल पर उबलते हाइड्रोथर्मल झरने भी खोजे हैं।",
                    "बिना धूप के भी इन विषैले झरनों के पास जीवन तेजी से पनपता है।",
                    "इंसान ने अभी तक धरती के अस्सी प्रतिशत महासागर देखे ही नहीं हैं।",
                    "समुद्र की सबसे गहरी तली में और कौन से रहस्य छिपे होंगे?",
                ]
            elif is_animal:
                species_map = (
                    (("बाज़", "बाज", "falcon"), "पेरेग्रीन बाज़", "यह शिकारी आसमान से 390 किमी/घंटा से गोता लगाकर शिकार दबोच लेता है।", "नाक के खास कोन तेज हवा में भी इसे आसानी से सांस दिलाते हैं।"),
                    (("जेलीफ़िश", "जेलीफिश", "jellyfish"), "अमर जेलीफ़िश", "घायल होने पर यह जीव अपनी कोशिकाओं को फिर युवा बना लेता है।", "वैज्ञानिकों के अनुसार यह जेलीफ़िश बुढ़ापे से कभी नहीं मरती।"),
                    (("झींगा", "shrimp", "mantis"), "पिस्तौल झींगा", "इसका पंजा बंद होते ही पानी में 4700 डिग्री जितनी गर्मी बनती है।", "तेज ध्वनि तरंग एक सेकंड में पास के शिकार को सुन्न करती है।"),
                    (("ऑक्टोपस", "octopus"), "मिमिक ऑक्टोपस", "बिना हड्डी के यह जीव पंद्रह जहरीले शिकारियों जैसा रूप बदलता है।", "इसके तीन दिल और आठ भुजाओं में फैले न्यूरॉन्स इसे चतुर बनाते हैं।"),
                    (("बैजर", "badger"), "हनी बैजर", "मोटी त्वचा की वजह से किंग कोबरा का जहर भी इसे नहीं रोकता।", "सांप काटने के कुछ मिनट बाद यह फिर उठकर शिकार कर लेता है।"),
                    (("चीता", "चीते", "cheetah", "रीढ़"), "चीता", "चीते की लचीली रीढ़ की हड्डी हर छलांग में सात मीटर उड़ान देती है।", "सिर्फ तीन सेकंड में यह 100 किमी/घंटा की रफ्तार पकड़ लेता है।"),
                )
                matched_species = next(
                    (entry for kws, *entry in species_map if any(kw in t_lower for kw in kws)),
                    None,
                )
                if matched_species:
                    sp_name, sp_fact1, sp_fact2 = matched_species
                else:
                    sp_name = "पेरेग्रीन बाज़"
                    sp_fact1 = "पेरेग्रीन बाज़ 390 किमी/घंटा से गोता लगाकर हवा में शिकार दबोच लेता है।"
                    sp_fact2 = "इसके पंख और आंख की तीसरी झिल्ली सटीक प्राकृतिक इंजीनियरिंग हैं।"
                hi_lines = [
                    f"प्रकृति में {sp_name} के पास बेहद अनोखी जैविक सुपरपावर मौजूद है।",
                    sp_fact1,
                    sp_fact2,
                    f"हाई-स्पीड कैमरे दिखाते हैं कि {sp_name} का मस्तिष्क बिजली सा तेज है।",
                    f"घने जंगलों और खुले आकाश में {sp_name} आसानी से जीवित रहता है।",
                    f"जहाँ आधुनिक रोबोट फेल हों, वहाँ {sp_name} सटीक निशाना साधता है।",
                    f"करोड़ों सालों के विकास ने {sp_name} को अद्वितीय शिकारी बनाया है।",
                    f"प्रकृति में किस जीव के पास {sp_name} से बड़ी ताकत है?",
                ]
            elif is_ai_tech:
                hi_lines = [
                    f"{hi_subj} की यह खोज आने वाले कल की तस्वीर बदल देगी।",
                    "बड़ी रिसर्च लैब्स पलक झपकते समस्याएं सुलझाने वाली मशीनें बना रही हैं।",
                    "आधुनिक न्यूरल नेटवर्क डेटा के ऐसे पैटर्न सेकंडों में पकड़ लेते हैं।",
                    "चिकित्सा, अंतरिक्ष और रोबोटिक्स में इस तकनीक ने रफ्तार कई गुना बढ़ाई।",
                    "जो बातें कभी फिल्मों में दिखती थीं, आज लैब में सच बन रही हैं।",
                    "तकनीक की यह गति हमारे काम और सोच को नया आकार देगी।",
                    "आने वाले दशक में यह बदलाव हर इंसान के जीवन से जुड़ेगा।",
                    "क्या भविष्य में यह तकनीक पूरी तरह इंसान की मददगार बनेगी?",
                ]
            elif is_quantum:
                hi_lines = [
                    f"{hi_subj} का यह नियम वास्तविकता की हमारी समझ को झकझोर देता है।",
                    "भौतिकी के क्वांटम स्तर पर समय और ऊर्जा अलग नियमों पर चलते हैं।",
                    "डबल-स्लिट प्रयोग ने दिखाया कि एक कण कई रास्तों पर रह सकता है।",
                    "केवल मापन करने भर से कण का पूरा व्यवहार अचानक बदल जाता है।",
                    "क्वांटम उलझाव में मीलों दूर कण भी एक क्षण में जुड़ते हैं।",
                    "ब्रह्मांड की बुनियादी संरचना इन्हीं अदृश्य ऊर्जा तरंगों से जुड़ी है।",
                    "यही नियम भविष्य के सुपर-तेज क्वांटम कंप्यूटर की नींव रख रहे हैं।",
                    "क्या हमारी ठोस दिखने वाली दुनिया वास्तव में केवल ऊर्जा है?",
                ]
            elif is_space:
                hi_lines = [
                    f"{hi_subj} का यह अंतरिक्ष रहस्य बहुत कम लोग जानते हैं।",
                    "जेम्स वेब और हबल दूरबीनों ने अरबों प्रकाश वर्ष दूर सबूत भेजे हैं।",
                    "गहरे अंतरिक्ष में समय और गुरुत्वाकर्षण बिल्कुल अलग तरह चलते हैं।",
                    "ब्लैक होल के किनारे इतना खिंचाव है कि रोशनी भी मुड़ जाती है।",
                    "कई अनोखे एक्सोप्लैनेट पर कांच की बारिश या हीरे की सतह मिलती है।",
                    "हर आकाशगंगा में करोड़ों अनदेखे तारे और अनसुलझे रहस्य छिपे हैं।",
                    "मानव सभ्यता ने ब्रह्मांड का केवल छोटा हिस्सा ही अभी देखा है।",
                    "क्या अनंत ब्रह्मांड में पृथ्वी के बाहर भी जीवन मौजूद है?",
                ]
            elif is_history:
                hi_lines = [
                    f"{hi_subj} का यह ऐतिहासिक सच आज भी लोगों को हैरान करता है।",
                    "बिना आधुनिक मशीनों के सदियों पहले इतना सटीक निर्माण कैसे संभव हुआ?",
                    "प्राचीन पत्थरों की नक्काशी और खगोलीय गणनाएं अपने समय से बहुत आगे थीं।",
                    "आधुनिक स्कैनिंग ने पुरानी सभ्यताओं के भीतर गुप्त कक्ष और मार्ग खोजे हैं।",
                    "बिना क्रेन या लेज़र के विशाल चट्टानें तराशना बड़ी पहेली बना हुआ है।",
                    "प्राचीन शिलालेख दिखाते हैं कि पूर्वजों के पास प्रकृति का गहरा ज्ञान था।",
                    "इतिहास के इन पन्नों में आज भी कई वैज्ञानिक राज़ दबे हुए हैं।",
                    "प्राचीन सभ्यताओं की कौन सी खोज आपको सबसे अद्भुत लगती है?",
                ]
            else:
                hi_lines = [
                    f"{hi_subj} का यह वैज्ञानिक सच बहुत कम लोगों ने देखा है।",
                    "सामान्य दिखने वाली हर घटना के पीछे प्रकृति के जटिल नियम होते हैं।",
                    "माइक्रोस्कोप से जांच करने पर इसके बेहद चौंकाने वाले तथ्य सामने आए।",
                    "ऊर्जा और सूक्ष्म कण हर सेकंड हमारे आसपास अनदेखी दुनिया रचते हैं।",
                    "प्रकृति की हर संरचना के पीछे करोड़ों वर्षों का सटीक संतुलन छिपा है।",
                    "आधुनिक शोध साबित करता है कि संयोग के पीछे गहरा पैटर्न होता है।",
                    "विज्ञान की नजर से देखें तो हर साधारण चीज चमत्कार दिखती है।",
                    "इस चौंकाने वाले तथ्य पर आपकी क्या राय है, कमेंट में बताएं।",
                ]

            scenes = []
            for idx_s, line in enumerate(hi_lines):
                q_pack = extract_english_visual_queries(line, topic=topic, scene_idx=idx_s)
                sc_subj = str(q_pack.get("subject") or (en_queries[idx_s % len(en_queries)] if en_queries else en_subject)).strip()
                sc_kws = [
                    q for q in (q_pack.get("search_queries") or [])
                    if q and any("a" <= c.lower() <= "z" for c in q)
                ] or [sc_subj, en_subject]
                scenes.append(
                    ShortScene(
                        scene_number=idx_s + 1,
                        narration=line,
                        visual_subject=sc_subj,
                        visual_description=f"Realistic documentary visual depicting {sc_subj} aligned with: {line[:80]}",
                        search_keywords=sc_kws[:3],
                    )
                )
            title = f"{hi_subj} का चौंकाने वाला सच! #Shorts"
        else:
            dark_en_kw = (
                "dark mindset", "dark psychology", "stoic", "betrayal", "loyalty", "silence",
                "fake", "respect", "lonely", "alone", "discipline", "trust", "overthink",
                "pain", "heartbreak", "toxic", "ego", "worth", "regret", "revenge",
                "boundaries", "detach", "emotional", "broken", "ignore", "mindset",
            )
            is_dark_en_fb = any(k in f"{topic} {clean_topic}".lower() for k in dark_en_kw)
            if is_dark_en_fb:
                hook = f"Nobody warns you about the painful truth behind {clean_topic} until it breaks you."
                noir_lines = [
                    hook,
                    "You keep giving your loyalty, your sleep, and your softness to people who only loved how useful you were.",
                    "Notice who goes silent the moment you stop fixing their mess.",
                    "The coldest shift happens the night you stop begging for closure and accept what their silence already proved.",
                    "Be honest—how long did you stay silent just to keep peace for someone else?",
                ]
                noir_visuals = [
                    ("man walking rain night", "Lone figure walking through dark rain-soaked city street at night"),
                    ("silent stare dark eyes", "Close-up moody monochrome portrait staring quietly into shadow"),
                    ("joker dark smile", "Dramatic noir close-up of a bitter knowing smirk in low key light"),
                    ("shadow mirror alone", "Monochrome silhouette standing alone in front of a cracked mirror"),
                    ("empty street fog night", "Moody black and white lonely street dissolving into thick night mist"),
                ]
                scenes = [
                    ShortScene(
                        scene_number=idx_s + 1,
                        narration=line,
                        visual_subject=noir_visuals[idx_s][0],
                        visual_description=noir_visuals[idx_s][1],
                        search_keywords=[noir_visuals[idx_s][0], "dark noir cinema"],
                    )
                    for idx_s, line in enumerate(noir_lines)
                ]
                title = f"The Cold Truth About {clean_topic} #Shorts"
                narration = " ".join(s.narration for s in scenes)
                safe_tag_words = "".join(re.findall(r"[a-zA-Z0-9]+", clean_topic))[:24]
                extra_tags = [f"#{safe_tag_words}"] if safe_tag_words and len(safe_tag_words) >= 3 else []
                return ShortScript(
                    title=title,
                    topic=topic,
                    hook=hook,
                    scenes=scenes,
                    narration=narration,
                    call_to_action="Drop '100%' if silence became your loudest boundary.",
                    visual_keywords=[s.visual_subject for s in scenes],
                    tags=["#Shorts", "#DarkPsychology", "#DarkMindset", "#ColdTruth"] + extra_tags,
                    pinned_comment=generate_polarizing_debate_comment(topic, "en"),
                    estimated_duration_sec=min(max(target_duration, 28), 36),
                )

            hook = f"Stop scrolling—what you were told about {clean_topic} is only half the painful truth."
            scenes = [
                ShortScene(
                    scene_number=1,
                    narration=hook,
                    visual_subject=search_term,
                    visual_description=f"Dramatic close-up pattern-interrupt shot related to {clean_topic}",
                    search_keywords=[search_term, ascii_words[0] if ascii_words else en_subject],
                ),
                ShortScene(
                    scene_number=2,
                    narration=f"Everyone notices the surface of {clean_topic}, while ignoring the uncomfortable truth hidden underneath it.",
                    visual_subject=f"{search_term} closeup",
                    visual_description=f"High-tension close-up revealing hidden layers of {clean_topic}",
                    search_keywords=[f"{ascii_words[0] if ascii_words else en_subject} detail",
                                     ascii_words[1] if len(ascii_words) > 1 else search_term],
                ),
                ShortScene(
                    scene_number=3,
                    narration=f"And here is the darkest twist about {clean_topic}: once you finally see it, you can never unsee how deeply it shapes everything.",
                    visual_subject=f"{search_term} shadow",
                    visual_description=f"Cinematic dark-contrast perspective exposing the hidden truth of {clean_topic}",
                    search_keywords=[f"{search_term} dark truth",
                                     ascii_words[-1] if ascii_words else en_subject],
                ),
                ShortScene(
                    scene_number=4,
                    narration=f"Be honest—did you expect that twist about {clean_topic}? Type YES or NO in the comments right now!",
                    visual_subject=f"{search_term} dramatic",
                    visual_description=f"Intense finale frame inviting viewer debate on {clean_topic}",
                    search_keywords=[search_term, f"{search_term} dramatic"],
                ),
            ]
            title = f"The Unspoken Truth Behind {clean_topic} #Shorts"

        narration = " ".join(s.narration for s in scenes)
        safe_tag_words = "".join(re.findall(r"[a-zA-Z0-9\u0900-\u097f]+", clean_topic))[:24]
        extra_tags = [f"#{safe_tag_words}"] if safe_tag_words and len(safe_tag_words) >= 3 else []
        fb_script = ShortScript(
            title=title,
            topic=topic,
            hook=hook,
            scenes=scenes,
            narration=narration,
            call_to_action=get_subject_outro_text(topic, "hi" if is_hi else "en", is_short=(target_duration < 90)),
            visual_keywords=[s.visual_subject for s in scenes],
            tags=["#Shorts", "#facts", "#science"] + extra_tags,
            estimated_duration_sec=target_duration,
        )
        fb_script = ensure_subject_outro_cta(fb_script, topic, "hi" if is_hi else "en", is_short=(target_duration < 90), target_duration=target_duration)
        from autotube.scripting.script_quality_gate import ScriptQualityGate
        fb_script, fb_qa = ScriptQualityGate().verify_and_heal_short_script(
            fb_script,
            topic=topic,
            language=("hi" if is_hi else "en"),
            is_short=(target_duration < 90),
            is_dark_mindset=False,
            target_duration=target_duration,
            client=None,
            use_ai_critic=False,
        )
        self.last_quality_report = fb_qa
        return fb_script

    def _generate_fallback_long(
        self, topic: str, num_scenes: int
    ) -> LongVideoScript:
        """Smart fallback multi-scene script when API key is not yet set - uses topic-specific scenes."""
        clean_topic = topic.strip().capitalize()
        topic_lower = topic.strip().lower()
        scenes = [
            Scene(
                scene_number=1,
                narration=f"In a world driven by constant change, one phenomenon has quietly rewritten the rules: {clean_topic}.",
                visual_query=f"{topic_lower} overview introduction",
                visual_description=f"Cinematic establishing shot related to {clean_topic}",
                estimated_duration_sec=6.0,
            ),
            Scene(
                scene_number=2,
                narration=f"To truly grasp the scale of {clean_topic}, we have to look back at where it all began.",
                visual_query=f"{topic_lower} history origins",
                visual_description=f"Historical perspective on {clean_topic}",
                estimated_duration_sec=6.0,
            ),
            Scene(
                scene_number=3,
                narration=f"Breakthrough after breakthrough in {clean_topic} paved the way, accelerating progress at an unprecedented rate.",
                visual_query=f"{topic_lower} development progress",
                visual_description=f"Dynamic shots showing the evolution of {clean_topic}",
                estimated_duration_sec=6.0,
            ),
            Scene(
                scene_number=4,
                narration=f"Yet, with extraordinary power comes unforeseen dilemmas in {clean_topic} that experts are only beginning to confront.",
                visual_query=f"{topic_lower} challenges problems",
                visual_description=f"Dramatic footage showing challenges related to {clean_topic}",
                estimated_duration_sec=6.0,
            ),
            Scene(
                scene_number=5,
                narration=f"The choices made in {clean_topic} over the next five years will determine the trajectory for generations to come.",
                visual_query=f"{topic_lower} future outlook",
                visual_description=f"Forward-looking perspective on {clean_topic}",
                estimated_duration_sec=6.0,
            ),
            Scene(
                scene_number=6,
                narration=f"The future is arriving faster than anyone anticipated. {get_subject_outro_text(topic, 'en', is_short=False)}",
                visual_query=f"{topic_lower} conclusion summary",
                visual_description=f"Concluding montage related to {clean_topic}",
                estimated_duration_sec=6.0,
            ),
        ]
        return LongVideoScript(
            title=f"The Rise and Evolution of {clean_topic} | Full Documentary",
            topic=topic,
            description=f"An in-depth investigative exploration into {clean_topic}.\n\nTimestamps:\n0:00 - Introduction\n1:00 - The Origins\n2:30 - The Turning Point\n4:00 - What Lies Ahead\n\nSubscribe to AutoTube for daily documentaries!",
            tags=["documentary", topic_lower, "facts", "education", "explained"],
            scenes=scenes[:num_scenes],
            total_estimated_duration_sec=len(scenes[:num_scenes]) * 6,
        )
